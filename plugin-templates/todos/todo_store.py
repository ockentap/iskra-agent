"""Persistent cross-topic todo store.

One JSON file holds every item; each item carries a *scope* — the Telegram
chat/thread it was created in, or ``global`` (visible everywhere). Both the
``/todo`` plugin command and the ``todo`` CLI are thin wrappers over ``run()``.

Storage: <profile>/todos/todos.json (override with TODO_STORE for tests).
Locking: flock on todos.lock + atomic os.replace, so the gateway, the CLI and
cron jobs can write concurrently without losing items.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, UTC
from pathlib import Path

VERSION = 1
# Safety ceiling only — items are stored in full; display clips (see _clip).
MAX_TEXT = 20000
MAX_RENDER = 25
OPEN_STATUSES = ("pending", "in_progress")
MARKERS = {"pending": "[ ]", "in_progress": "[>]", "done": "[x]", "cancelled": "[-]"}
VERBS = {
    "add", "a", "ls", "list", "lists", "rmlist", "done", "d", "start", "s", "undo", "u", "rm", "del",
    "remove", "edit", "e", "note", "n", "mv", "move", "clean", "scopes", "rename",
    "config", "help", "?", "version", "done-list", "due", "snooze", "remind",
}
GLOBAL = "global"


# --- paths ---------------------------------------------------------------------


def profile_dir() -> Path:
    env = os.environ.get("TODO_PROFILE_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


def store_path() -> Path:
    env = os.environ.get("TODO_STORE")
    if env:
        return Path(env)
    return profile_dir() / "todos" / "todos.json"


def config_path() -> Path:
    env = os.environ.get("TODO_CONFIG")
    if env:
        return Path(env)
    return profile_dir() / "todos" / "config.json"


# --- small time helpers --------------------------------------------------------


def now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def _parse_iso(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(value).timestamp()
    except Exception:
        return 0.0


def age(iso: str | None) -> str:
    ts = _parse_iso(iso)
    if not ts:
        return ""
    delta = max(0, time.time() - ts)
    if delta < 3600:
        return f"{int(delta // 60)}m"
    if delta < 86400:
        return f"{int(delta // 3600)}h"
    return f"{int(delta // 86400)}d"


# --- natural-language due dates ------------------------------------------------

_WEEKDAYS = {
    "monday": 0, "mon": 0, "ponedjeljak": 0, "ponedeljak": 0, "pon": 0, "måndag": 0, "man": 0,
    "tuesday": 1, "tue": 1, "tues": 1, "utorak": 1, "uto": 1, "tisdag": 1, "tis": 1,
    "wednesday": 2, "wed": 2, "srijeda": 2, "sri": 2, "onsdag": 2, "ons": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "četvrtak": 3, "cetvrtak": 3, "cet": 3,
    "torsdag": 3, "tor": 3,
    "friday": 4, "fri": 4, "petak": 4, "pet": 4, "fredag": 4, "fre": 4,
    "saturday": 5, "sat": 5, "subota": 5, "sub": 5, "lördag": 5, "lordag": 5, "lör": 5,
    "sunday": 6, "sun": 6, "nedjelja": 6, "ned": 6, "söndag": 6, "sondag": 6, "sön": 6,
}

_UNIT_MINUTES = {
    "min": 1, "mins": 1, "minute": 1, "minutes": 1, "minuta": 1, "minut": 1, "minuter": 1,
    "h": 60, "hr": 60, "hrs": 60, "hour": 60, "hours": 60, "sat": 60, "sati": 60,
    "tim": 60, "tima": 60, "timme": 60, "timmar": 60,
    "d": 1440, "day": 1440, "days": 1440, "dan": 1440, "dana": 1440, "dag": 1440, "dagar": 1440,
    "w": 10080, "week": 10080, "weeks": 10080, "sedmica": 10080, "sedmice": 10080,
    "vecka": 10080, "veckor": 10080,
}

_TIME_RE = re.compile(r"(?:\b(?:at|u|kl|klockan|@)\s*)?\b([01]?\d|2[0-3])[:.]([0-5]\d)\s*(am|pm)?\b",
                      re.IGNORECASE)
_IN_RE = re.compile(r"\b(?:in|za|om)\s+(\d{1,3})\s*(" + "|".join(sorted(_UNIT_MINUTES, key=len, reverse=True))
                    + r")\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b")
_EU_DATE_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(20\d{2})\b")


def _local_now() -> datetime:
    return datetime.now(UTC).astimezone()


def parse_when(text: str, now: datetime | None = None) -> tuple[datetime | None, str]:
    """Parse one natural-language date/time expression out of ``text``.

    Returns ``(local datetime, human phrase)`` or ``(None, "")``. Date-only
    expressions default to 09:00 local; time-only ones roll to tomorrow when
    already past. Dependency-free on purpose — this runs inside a hook.
    """
    if not text:
        return None, ""
    now = now or _local_now()
    low = text.lower()
    day: datetime | None = None
    kind = ""
    phrase_bits: list[str] = []

    # absolute dates
    m = _ISO_DATE_RE.search(text) or _EU_DATE_RE.search(text)
    if m:
        try:
            if m.re is _ISO_DATE_RE:
                day = now.replace(year=int(m.group(1)), month=int(m.group(2)), day=int(m.group(3)))
            else:
                day = now.replace(year=int(m.group(3)), month=int(m.group(2)), day=int(m.group(1)))
            day = day.replace(hour=0, minute=0, second=0, microsecond=0)
            phrase_bits.append(day.strftime("%a %d %b"))
            kind = "date"
        except ValueError:
            day = None

    # relative offsets
    if day is None:
        m = _IN_RE.search(low)
        if m:
            minutes = int(m.group(1)) * _UNIT_MINUTES.get(m.group(2).lower(), 0)
            if minutes:
                day = now + timedelta(minutes=minutes)
                phrase_bits.append(f"in {m.group(1)} {m.group(2)}")
                kind = "rel"

    # named days
    if day is None:
        for word, offset in (("tomorrow", 1), ("sutra", 1), ("imorgon", 1), ("i morgon", 1),
                             ("today", 0), ("danas", 0), ("idag", 0), ("i dag", 0)):
            if re.search(rf"\b{re.escape(word)}\b", low):
                day = (now + timedelta(days=offset)).replace(hour=0, minute=0, second=0, microsecond=0)
                phrase_bits.append(word)
                kind = "today" if offset == 0 else "date"
                break
    if day is None:
        for word, hour in (("tonight", 20), ("večeras", 20), ("veceras", 20), ("ikväll", 20), ("ikvall", 20)):
            if re.search(rf"\b{re.escape(word)}\b", low):
                day = now.replace(hour=hour, minute=0, second=0, microsecond=0)
                phrase_bits.append(word)
                kind = "tonight"
                break
    if day is None:
        if re.search(r"\bnext week\b|\bsljedeće sedmice\b|\bsljedecu sedmicu\b|\bnästa vecka\b|\bnasta vecka\b", low):
            day = (now + timedelta(days=7)).replace(hour=0, minute=0, second=0, microsecond=0)
            phrase_bits.append("next week")
            kind = "date"
        else:
            for word, wd in _WEEKDAYS.items():
                if re.search(rf"\b{re.escape(word)}\b", low):
                    ahead = (wd - now.weekday()) % 7
                    day = (now + timedelta(days=ahead)).replace(hour=0, minute=0, second=0, microsecond=0)
                    if ahead == 0:
                        day += timedelta(days=7)  # a bare weekday means the next one
                    phrase_bits.append(word)
                    kind = "date"
                    break

    # clock time
    clock: tuple[int, int] | None = None
    m = _TIME_RE.search(low)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        ampm = (m.group(3) or "").lower()
        if ampm == "pm" and hour < 12:
            hour += 12
        if ampm == "am" and hour == 12:
            hour = 0
        clock = (hour, minute)

    if day is None and clock is None:
        return None, ""

    if day is None:
        hour, minute = clock
        day = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if day <= now:
            day += timedelta(days=1)
    elif clock is not None:
        day = day.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
    elif kind == "rel":
        pass  # exact offset, nothing to round
    elif kind == "tonight":
        if day <= now:
            day = now + timedelta(minutes=30)
    elif kind == "today":
        day = (now + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        if day.date() != now.date():
            day = now.replace(hour=23, minute=59, second=0, microsecond=0)
    else:
        # date-granularity source (tomorrow / weekday / next week / YYYY-MM-DD)
        day = day.replace(hour=9, minute=0, second=0, microsecond=0)

    phrase = " ".join(phrase_bits)
    if clock is not None:
        phrase = (phrase + " " if phrase else "") + day.strftime("%H:%M")
    return day, phrase or day.strftime("%a %d %b %H:%M")


def fmt_due(iso: str | None) -> str:
    """Compact relative label for a due timestamp: ``09:00``, ``Tue 09:00``, ``in 2h``."""
    ts = _parse_iso(iso)
    if not ts:
        return ""
    now = time.time()
    delta = ts - now
    if delta < 0:
        return f"overdue {age(iso)}"
    if delta < 3600:
        return f"in {max(1, int(delta // 60))}m"
    if delta < 6 * 3600:
        return f"in {int(delta // 3600)}h"
    dt = datetime.fromtimestamp(ts).astimezone()
    if dt.date() == _local_now().date():
        return dt.strftime("%H:%M")
    if (dt.date() - _local_now().date()).days == 1:
        return dt.strftime("tomorrow %H:%M")
    return dt.strftime("%a %d %b %H:%M")


# --- store ---------------------------------------------------------------------


def _empty() -> dict:
    return {"version": VERSION, "next_id": 1, "items": [], "scopes": {}, "lists": {}}


def _slugify(text: str, limit: int = 24) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug or "inbox")[:limit].strip("-") or "inbox"


def _derive_default_list(scope: str, label: str) -> str:
    """Default list slug for a scope: its own name, never the global bucket."""
    if scope == GLOBAL:
        return GLOBAL
    return _slugify(label or scope.split(":")[-1])


def _read(path: Path) -> dict:
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return _empty()
    data.setdefault("version", VERSION)
    data.setdefault("next_id", 1)
    data.setdefault("scopes", {})
    data.setdefault("lists", {})
    # Migrate pre-list items: the list a scope owned before lists existed.
    for item in data["items"]:
        if item.get("list"):
            continue
        scope_key = item.get("scope") or GLOBAL
        label = ((data.get("scopes") or {}).get(scope_key) or {}).get("label") or scope_key
        item["list"] = _derive_default_list(scope_key, label)
        data["lists"].setdefault(item["list"], {"title": label or item["list"],
                                                "scope": scope_key, "created": now_iso()})
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".todos-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@contextmanager
def transaction(path: Path | None = None):
    path = path or store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with lock_path.open("a+", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            data = _read(path)
            yield data
            _write(path, data)
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def read_store(path: Path | None = None) -> dict:
    return _read(path or store_path())


# --- scope ---------------------------------------------------------------------


def _session_env(name: str, default: str = "") -> str:
    """Session var by name. The gateway binds these as ContextVars, not env vars,
    so os.environ alone reads empty inside a live turn.

    ``name`` uses the fork's ``ISKRA_*`` spelling; the legacy ``HERMES_*`` spelling
    is accepted as a fallback for code that predates the rename.
    """
    legacy = name.replace("ISKRA_", "HERMES_", 1) if name.startswith("ISKRA_") else name
    try:
        from gateway.session_context import get_session_env
        value = get_session_env(name, "") or get_session_env(legacy, "")
        if value:
            return value
    except Exception:
        pass
    for candidate in (name, legacy):
        value = os.environ.get(candidate)
        if value:
            return value
    return default


def current_scope() -> tuple[str, str]:
    """(key, label) of the scope this process is running in.

    Telegram topic sessions carry chat + thread; other gateways/CLI/cron fall
    back to a platform-level or ``local`` scope.
    """
    key_env = os.environ.get("TODO_SCOPE_KEY")
    label_env = os.environ.get("TODO_SCOPE_LABEL")
    if key_env:
        return key_env, (label_env or key_env)
    platform = (_session_env("ISKRA_SESSION_PLATFORM") or "local").strip().lower()
    chat = _session_env("ISKRA_SESSION_CHAT_ID").strip()
    thread = _session_env("ISKRA_SESSION_THREAD_ID").strip()
    name = _session_env("ISKRA_SESSION_CHAT_NAME").strip()
    if not chat:
        return "local", "local"
    key = f"{platform}:{chat}" + (f":{thread}" if thread else "")
    label = name or f"{platform}:{chat}"
    if thread:
        label = f"{label} · t{thread}"
    return key, label


def _touch_scope(data: dict, key: str, label: str) -> None:
    scopes = data.setdefault("scopes", {})
    entry = scopes.setdefault(key, {"label": label})
    entry.setdefault("label", label)
    entry["seen"] = now_iso()


def scope_label(data: dict, key: str) -> str:
    if key == GLOBAL:
        return "Global"
    return ((data.get("scopes") or {}).get(key) or {}).get("label") or key


# --- lists ---------------------------------------------------------------------


def list_title(data: dict, slug: str) -> str:
    if slug == GLOBAL:
        return "Global"
    return ((data.get("lists") or {}).get(slug) or {}).get("title") or slug


def ensure_list(data: dict, slug: str, title: str | None = None, scope: str | None = None) -> str:
    """Create the list if missing. An existing title is never overwritten."""
    slug = _slugify(slug) if slug != GLOBAL else GLOBAL
    lists = data.setdefault("lists", {})
    if slug not in lists:
        lists[slug] = {"title": title or slug, "scope": scope or "", "created": now_iso()}
    elif scope and not lists[slug].get("scope"):
        lists[slug]["scope"] = scope
    return slug


def current_list(data: dict, scope: str | None = None, label: str | None = None) -> tuple[str, str]:
    """(slug, title) of the list this topic is currently working in."""
    scope = scope or current_scope()[0]
    label = label or current_scope()[1]
    entry = (data.get("scopes") or {}).get(scope) or {}
    slug = entry.get("default_list") or _derive_default_list(scope, label)
    ensure_list(data, slug, title=label if slug != GLOBAL else None, scope=scope)
    return slug, list_title(data, slug)


def set_current_list(data: dict, scope: str, label: str, slug: str) -> str:
    slug = ensure_list(data, slug, scope=scope)
    data.setdefault("scopes", {}).setdefault(scope, {"label": label})["default_list"] = slug
    return slug


def resolve_list(data: dict, token: str) -> str | None:
    """Find a list by slug or title, case-insensitive; unique prefix accepted."""
    token = (token or "").strip().lstrip("#@")
    if not token:
        return None
    if token.lower() == GLOBAL:
        return GLOBAL
    lists = data.get("lists") or {}
    slug = _slugify(token)
    if slug in lists:
        return slug
    low = token.lower()
    exact = [s for s, e in lists.items() if (e.get("title") or "").lower() == low]
    if len(exact) == 1:
        return exact[0]
    pref = [s for s, e in lists.items()
            if s.startswith(slug) or (e.get("title") or "").lower().startswith(low)]
    return pref[0] if len(pref) == 1 else None


def list_rows(data: dict) -> list[tuple[str, str, int, int, str]]:
    """(slug, title, open_count, total, owner_label) for every list, busiest first."""
    rows = []
    for slug, entry in (data.get("lists") or {}).items():
        items = [i for i in data["items"] if i.get("list") == slug]
        open_n = sum(1 for i in items if i.get("status") in OPEN_STATUSES)
        owner = scope_label(data, entry.get("scope") or "") if entry.get("scope") else ""
        rows.append((slug, entry.get("title") or slug, open_n, len(items), owner))
    rows.sort(key=lambda r: (-r[2], -r[3], r[1].lower()))
    return rows


def find_list_by_mention(data: dict, text: str) -> str | None:
    """List whose title or slug appears verbatim in a message ('the greenhouse project' -> garden)."""
    low = (text or "").lower()
    best = None
    for slug, entry in (data.get("lists") or {}).items():
        if slug == GLOBAL:
            continue
        title = (entry.get("title") or "").lower()
        for needle in {title, slug.replace("-", " ")}:
            if needle and len(needle) >= 3 and re.search(rf"\b{re.escape(needle)}\b", low):
                if best is None or len(needle) > len(best[1]):
                    best = (slug, needle)
    return best[0] if best else None


# --- item helpers --------------------------------------------------------------


def _norm_id(token: str) -> int | None:
    token = str(token).strip().lstrip("#").lstrip("t")
    try:
        value = int(token)
    except ValueError:
        return None
    return value if value > 0 else None


def _find(data: dict, item_id: int) -> dict | None:
    for item in data["items"]:
        if item.get("id") == item_id:
            return item
    return None


def visible(items: list[dict], list_slug: str, include_global: bool = True) -> list[dict]:
    """Items in one list; the global list rides along in every view."""
    out = []
    for item in items:
        item_list = item.get("list") or GLOBAL
        if item_list == list_slug or (include_global and item_list == GLOBAL and list_slug != GLOBAL):
            out.append(item)
    return out


def _sort(items: list[dict]) -> list[dict]:
    rank = {"in_progress": 0, "pending": 1, "done": 2, "cancelled": 3}
    return sorted(items, key=lambda i: (rank.get(i.get("status", "pending"), 9), i.get("id", 0)))


def _clip(text: str, limit: int = 90) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --- rendering -----------------------------------------------------------------


def render_list(items: list[dict], data: dict, view: str, title: str | None = None,
                show_scope: bool | None = None) -> str:
    items = _sort(items)
    open_items = [i for i in items if i.get("status") in OPEN_STATUSES]
    done_items = [i for i in items if i.get("status") not in OPEN_STATUSES]
    head = title or f"📋 Todo — {list_title(data, view)}"
    if open_items:
        progress = sum(1 for i in open_items if i.get("status") == "in_progress")
        head += f"\n{len(open_items)} open" + (f", {progress} in progress" if progress else "")
        if done_items:
            head += f" · {len(done_items)} closed"
    else:
        head += f"\n{len(done_items)} closed" if done_items else "\nno open items"
    lines = [head]
    if show_scope is None:
        show_scope = False
    for item in items[:MAX_RENDER]:
        marker = MARKERS.get(item.get('status'), '[ ]')
        status = item.get("status") or "pending"
        owner = list_title(data, item.get("list") or GLOBAL)
        line = f"#{item['id']} {marker} {status} · {owner} · {item.get('text', '')}"
        tail = []
        if item.get("status") == "done" and item.get("done_at"):
            tail.append(f"done {age(item['done_at'])} ago")
        elif item.get("created"):
            created_age = age(item["created"])
            if created_age and not created_age.endswith("m"):
                tail.append(f"{created_age} old")
        if item.get("note"):
            tail.append("note")
        if item.get("due_at") and item.get("status") in OPEN_STATUSES:
            tail.append(f"⏰ {fmt_due(item['due_at'])}")
        if tail:
            line += " · " + " · ".join(tail)
        lines.append(line)
    if len(items) > MAX_RENDER:
        lines.append(f"… +{len(items) - MAX_RENDER} more")
    return "\n".join(lines)


def render_help() -> str:
    return "\n".join([
        "📋 /todo — named lists, one per topic or subject",
        "/todo — open items in this topic's current list",
        "/todo lists — every list, with open counts",
        "/todo list <name> — switch/create the list this topic files into",
        "/todo add <text> [--to <list>] [--due <when>] — −g = global list",
        "/todo ls [--to <list>] | all — one list, or everything",
        "/todo done <id…> | start <id…> | undo <id…>",
        "/todo edit <id> <text> | note <id> <text>",
        "/todo rm <id…> | mv <id> <list>",
        "/todo due — items with a reminder, soonest first",
        "/todo snooze <id> <when> — set/move a reminder",
        "/todo done-list | scopes | rename <label> | clean",
        "/todo rmlist <name> — delete an empty list",
        "/todo config inject|autofile|footer on|off",
        "Bare text (/todo buy milk) is added to the current list.",
    ])


# --- command runner ------------------------------------------------------------


def _split(args: str) -> list[str]:
    text = (args or "").strip()
    if not text:
        return []
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def run(args: str = "", scope: str | None = None, scope_label_override: str | None = None) -> str:
    tokens = _split(args)
    scope = scope or current_scope()[0]
    label = scope_label_override or current_scope()[1]
    global_flag = False
    all_flag = False
    to_list: str | None = None
    kept: list[str] = []
    i = 0
    while i < len(tokens):
        low = tokens[i].lower()
        if low in ("-g", "--global"):
            global_flag = True
        elif low in ("-a", "--all"):
            all_flag = True
        elif low in ("--to", "-l", "--list") and i + 1 < len(tokens):
            to_list = tokens[i + 1]
            i += 1
        elif low.startswith("--to="):
            to_list = tokens[i][5:]
        else:
            kept.append(tokens[i])
        i += 1
    tokens = kept
    if tokens and tokens[0].lower() in ("all", "everything"):
        all_flag = True
        tokens = tokens[1:]

    verb = tokens[0].lower() if tokens else "ls"
    rest = tokens[1:] if tokens else []

    if verb in ("help", "?"):
        return render_help()
    if verb == "version":
        return "todos store v2"

    # bare text -> add
    if verb not in VERBS:
        verb, rest = "add", tokens

    with transaction() as data:
        _touch_scope(data, scope, label)
        cur_slug, cur_title = current_list(data, scope, label)

        # /todo list <name> — switch (or create) the list this topic files into
        if verb == "list" and rest:
            target = (resolve_list(data, " ".join(rest))
                      or ensure_list(data, " ".join(rest), title=" ".join(rest), scope=scope))
            set_current_list(data, scope, label, target)
            return f"now filing into '{list_title(data, target)}' ({target})"

        if global_flag:
            target_list = GLOBAL
        elif to_list:
            target_list = resolve_list(data, to_list) or ensure_list(data, to_list, title=to_list, scope=scope)
        else:
            target_list = cur_slug
        target = GLOBAL if target_list == GLOBAL else scope

        if verb == "add":
            due_at: str | None = None
            words: list[str] = []
            i = 0
            while i < len(rest):
                token = rest[i]
                if token in ("--due", "-d", "@due"):
                    # everything after the flag is the time expression
                    when, _phrase = parse_when(" ".join(rest[i + 1:]))
                    if when:
                        due_at = when.isoformat(timespec="seconds")
                    break
                words.append(token)
                i += 1
            text = " ".join(words).strip()
            if not text:
                return "usage: /todo add <text> [--due <when>]"
            item = {
                "id": int(data.get("next_id") or 1),
                "text": text[:MAX_TEXT],
                "status": "pending",
                "scope": target,
                "list": target_list,
                "created": now_iso(),
                "updated": now_iso(),
                "done_at": None,
                "note": "",
                "due_at": due_at,
                "notified_at": None,
                "source": "cli",
            }
            data["next_id"] = item["id"] + 1
            data["items"].append(item)
            if target != GLOBAL:
                _touch_scope(data, target, scope_label(data, target))
            tail = f" · due {fmt_due(due_at)}" if due_at else ""
            return f"added #{item['id']} → {list_title(data, target_list)}: {_clip(text, 120)}{tail}"

        if verb == "lists":
            rows = list_rows(data)
            if not rows:
                return "no lists yet — /todo list <name> creates one"
            lines = [f"🗂 {len(rows)} list(s) — current: {cur_title} ({cur_slug})"]
            for slug, title, open_n, total_n, owner in rows[:MAX_RENDER]:
                mark = "→" if slug == cur_slug else "·"
                bits = f"{mark} {title} [{slug}] — {open_n} open"
                if total_n != open_n:
                    bits += f", {total_n - open_n} closed"
                if owner:
                    bits += f" · {owner}"
                lines.append(bits)
            return "\n".join(lines)

        if verb == "rmlist":
            name = " ".join(rest).strip()
            slug = resolve_list(data, name)
            if not slug or slug == GLOBAL:
                return f"no list named {name!r}"
            if any(i.get("list") == slug for i in data["items"]):
                return f"'{list_title(data, slug)}' still has items — move or delete them first"
            title = list_title(data, slug)
            data.get("lists", {}).pop(slug, None)
            for entry in (data.get("scopes") or {}).values():
                if entry.get("default_list") == slug:
                    entry.pop("default_list", None)
            return f"removed list '{title}'"

        if verb == "ls" or verb == "list":
            view = target_list if (to_list or global_flag) else cur_slug
            items = data["items"] if all_flag else visible(data["items"], view)
            open_items = [i for i in items if i.get("status") in OPEN_STATUSES]
            if not open_items:
                if all_flag:
                    return "no open items anywhere"
                out = f"no open items in '{list_title(data, view)}'"
                if not to_list and not global_flag:
                    others = [(s, its) for s, its in scope_open_items(data, scope, cur_slug) if s != cur_slug]
                    if others:
                        out += "\n" + " · ".join(f"{list_title(data, s)} ({len(its)} open)"
                                                  for s, its in others) + " — /todo all"
                return out
            title = None if not all_flag else "📋 Todo — every list"
            out = render_list(open_items, data, view, title=title, show_scope=all_flag)
            if not all_flag and not to_list and not global_flag:
                others = [(s, its) for s, its in scope_open_items(data, scope, cur_slug) if s != cur_slug]
                if others:
                    out += ("\n· this topic also has open items in: "
                            + " · ".join(f"{list_title(data, s)} ({len(its)})" for s, its in others)
                            + " — /todo all")
            return out

        if verb in ("done", "d", "start", "s", "undo", "u", "rm", "del", "remove"):
            ids = [i for i in (_norm_id(t) for t in rest) if i]
            if not ids:
                return f"usage: /todo {verb} <id>"
            changed, missing = [], []
            for item_id in ids:
                item = _find(data, item_id)
                if not item:
                    missing.append(item_id)
                    continue
                if verb in ("rm", "del", "remove"):
                    data["items"].remove(item)
                    changed.append(f"removed #{item_id}")
                    continue
                if verb in ("done", "d"):
                    item["status"] = "done"
                    item["done_at"] = now_iso()
                    changed.append(f"done #{item_id}")
                elif verb in ("start", "s"):
                    item["status"] = "in_progress"
                    item["done_at"] = None
                    changed.append(f"started #{item_id}")
                else:
                    item["status"] = "pending"
                    item["done_at"] = None
                    changed.append(f"reopened #{item_id}")
                item["updated"] = now_iso()
            out = ", ".join(changed) if changed else "nothing changed"
            if missing:
                out += " · not found: " + ", ".join(f"#{m}" for m in missing)
            return out

        if verb in ("edit", "e", "note", "n"):
            if len(rest) < 2:
                return f"usage: /todo {verb} <id> <text>"
            item_id = _norm_id(rest[0])
            item = _find(data, item_id) if item_id else None
            if not item:
                return f"no item #{rest[0]}"
            text = " ".join(rest[1:]).strip()[:MAX_TEXT]
            if verb in ("edit", "e"):
                item["text"] = text
            else:
                item["note"] = (item.get("note") + " | " + text).strip(" |")[:MAX_TEXT]
            item["updated"] = now_iso()
            return f"updated #{item_id}"

        if verb in ("mv", "move"):
            if len(rest) < 2:
                return "usage: /todo mv <id> <list>"
            item_id = _norm_id(rest[0])
            item = _find(data, item_id) if item_id else None
            if not item:
                return f"no item #{rest[0]}"
            dest_token = " ".join(rest[1:]).strip()
            dest = resolve_list(data, dest_token) or ensure_list(data, dest_token, title=dest_token, scope=scope)
            item["list"] = dest
            item["scope"] = GLOBAL if dest == GLOBAL else (item.get("scope") or scope)
            item["updated"] = now_iso()
            return f"moved #{item_id} → {list_title(data, dest)}"

        if verb == "clean":
            before = len(data["items"])
            data["items"] = [i for i in data["items"] if i.get("status") in OPEN_STATUSES]
            return f"removed {before - len(data['items'])} closed items"

        if verb == "scopes":
            counts: dict[str, list[int]] = {}
            for item in data["items"]:
                if item.get("status") in OPEN_STATUSES:
                    counts.setdefault(item.get("scope", GLOBAL), []).append(item["id"])
            if not counts:
                return "no open items anywhere"
            lines = ["scopes with open items:"]
            for key, ids in sorted(counts.items(), key=lambda kv: -len(kv[1])):
                shown = ", ".join(f"#{i}" for i in ids[:6]) + ("…" if len(ids) > 6 else "")
                lines.append(f"· {scope_label(data, key)} — {len(ids)} open ({shown})")
            return "\n".join(lines)

        if verb == "rename":
            new_label = " ".join(rest).strip()
            if not new_label:
                return "usage: /todo rename <label>"
            data.setdefault("scopes", {}).setdefault(scope, {})["label"] = new_label[:80]
            return f"this topic is now '{new_label[:80]}'"

        if verb == "config":
            cfg = load_config()
            if not rest:
                return "todo config: " + ", ".join(f"{k}={str(v).lower()}" for k, v in sorted(cfg.items()))
            if len(rest) >= 2 and rest[0].lower() in cfg:
                value = rest[1].lower() in ("on", "1", "true", "yes", "enabled")
                cfg[rest[0].lower()] = value
                save_config(cfg)
                return f"{rest[0]} = {str(value).lower()}"
            return "usage: /todo config inject on|off"

        if verb in ("due",):
            view = target_list if (to_list or global_flag) else cur_slug
            items = [i for i in (data["items"] if all_flag else visible(data["items"], view))
                     if i.get("status") in OPEN_STATUSES and i.get("due_at")]
            items.sort(key=lambda i: _parse_iso(i.get("due_at")))
            if not items:
                return "nothing scheduled"
            lines = [f"⏰ {fmt_due(i['due_at'])} · #{i['id']} {_clip(i.get('text', ''), 80)}"
                     + ("" if all_flag else f" · {list_title(data, i.get('list') or GLOBAL)}")
                     + (" ✓notified" if i.get("notified_at") else "") for i in items[:MAX_RENDER]]
            if len(items) > MAX_RENDER:
                lines.append(f"… +{len(items) - MAX_RENDER} more")
            return "\n".join(lines)

        if verb in ("snooze", "remind"):
            ids = [i for i in (_norm_id(t) for t in rest) if i]
            when_expr = " ".join(t for t in rest if not _norm_id(t))
            if not ids or not when_expr:
                return f"usage: /todo {verb} <id> <when>"
            when, _phrase = parse_when(when_expr)
            if not when:
                return f"could not parse a date in: {when_expr}"
            changed = []
            for item_id in ids:
                item = _find(data, item_id)
                if not item:
                    continue
                item["due_at"] = when.isoformat(timespec="seconds")
                item["notified_at"] = None
                item["updated"] = now_iso()
                changed.append(f"#{item_id}")
            if not changed:
                return "no matching items"
            return f"reminder set for {', '.join(changed)}: {fmt_due(when.isoformat(timespec='seconds'))}"

        if verb == "done-list":
            closed = [i for i in (data["items"] if all_flag else visible(data["items"], cur_slug))
                      if i.get("status") not in OPEN_STATUSES]
            closed.sort(key=lambda i: _parse_iso(i.get("done_at") or i.get("updated")), reverse=True)
            if not closed:
                return "nothing completed yet"
            return render_list(closed[:10], data, cur_slug, title="📋 Recently closed",
                               show_scope=all_flag)

        return render_help()


# --- config --------------------------------------------------------------------


DEFAULT_CONFIG = {"inject": True, "autofile": False, "footer": False, "rules": True}

_TRUE_WORDS = {"1", "true", "yes", "on", "enabled"}
_FALSE_WORDS = {"0", "false", "no", "off", "disabled", ""}


def _as_bool(value, default: bool = False) -> bool:
    """Store booleans coherently: "false"/"off"/0 are false, not truthy strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS:
            return False
    return default


def load_config() -> dict:
    """Read todos/config.json fresh on every call.

    Missing or unreadable config falls back to safe defaults — autofile OFF, so
    a broken config can never silently switch the auto-filer back on.
    """
    path = config_path()
    cfg = dict(DEFAULT_CONFIG)
    try:
        with path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            for key, default in DEFAULT_CONFIG.items():
                if key in raw:
                    cfg[key] = _as_bool(raw[key], default)
    except FileNotFoundError:
        pass
    except (json.JSONDecodeError, OSError, ValueError, TypeError):
        pass
    return cfg


def save_config(cfg: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump({k: cfg[k] for k in DEFAULT_CONFIG if k in cfg}, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def open_items(list_slug: str | None = None, limit: int | None = None) -> list[dict]:
    data = read_store()
    if list_slug is None:
        list_slug, _title = current_list(data)
    items = [i for i in visible(data["items"], list_slug) if i.get("status") in OPEN_STATUSES]
    items = _sort(items)
    return items[:limit] if limit else items


def scope_open_items(data: dict, scope: str, cur_slug: str) -> list[tuple[str, list[dict]]]:
    """Open items that belong to this topic, grouped by list.

    A topic owns its current list, every list whose scope is the same topic,
    every item filed under this scope, and the global list. The current list
    comes first, then the other lists alphabetically, global last.
    """
    lists = data.get("lists") or {}
    owned = {slug for slug, entry in lists.items()
             if entry.get("scope") == scope or slug == cur_slug}
    buckets: dict[str, list[dict]] = {}
    for item in data.get("items") or []:
        if item.get("status") not in OPEN_STATUSES:
            continue
        slug = item.get("list") or GLOBAL
        if slug in owned or slug == GLOBAL or item.get("scope") == scope:
            buckets.setdefault(slug, []).append(item)
    order = ([cur_slug] if cur_slug in buckets else [])
    order += sorted(s for s in buckets if s != cur_slug and s != GLOBAL)
    if GLOBAL in buckets and GLOBAL != cur_slug:
        order.append(GLOBAL)
    return [(slug, _sort(buckets[slug])) for slug in order]


# --- programmatic API (hooks, tools, dispatcher) -------------------------------


def add_item(text: str, *, scope: str | None = None, label: str | None = None,
             due_at: str | None = None, source: str = "auto",
             list_slug: str | None = None) -> dict | None:
    """Add an item without going through the command parser. Returns the new item."""
    text = " ".join((text or "").split())[:MAX_TEXT]
    if not text:
        return None
    scope_key, scope_label_str = current_scope()
    scope = scope or scope_key
    label = label or scope_label_str
    with transaction() as data:
        _touch_scope(data, scope, label)
        if list_slug:
            target_list = resolve_list(data, list_slug) or ensure_list(
                data, list_slug, title=list_slug, scope=scope)
        else:
            target_list, _title = current_list(data, scope, label)
        item = {
            "id": int(data.get("next_id") or 1),
            "text": text,
            "status": "pending",
            "scope": GLOBAL if target_list == GLOBAL else scope,
            "list": target_list,
            "created": now_iso(),
            "updated": now_iso(),
            "done_at": None,
            "note": "",
            "due_at": due_at,
            "notified_at": None,
            "source": source,
        }
        data["next_id"] = item["id"] + 1
        data["items"].append(item)
        return dict(item)


def similar_exists(text: str, *, hours: int = 48) -> bool:
    """True when an open/closed item with the same normalized text was filed recently."""
    norm = "".join(ch for ch in (text or "").lower() if ch.isalnum())[:60]
    if not norm:
        return False
    cutoff = time.time() - hours * 3600
    for item in read_store()["items"]:
        if _parse_iso(item.get("created")) < cutoff:
            continue
        other = "".join(ch for ch in (item.get("text") or "").lower() if ch.isalnum())[:60]
        if other == norm:
            return True
    return False


def due_items(now: float | None = None, include_notified: bool = False) -> list[dict]:
    """Open items whose due time has passed and that have not been announced yet."""
    now = time.time() if now is None else now
    out = []
    for item in read_store()["items"]:
        if item.get("status") not in OPEN_STATUSES or not item.get("due_at"):
            continue
        if _parse_iso(item["due_at"]) > now:
            continue
        if item.get("notified_at") and not include_notified:
            continue
        out.append(item)
    out.sort(key=lambda i: _parse_iso(i.get("due_at")))
    return out


def mark_notified(item_ids: list[int]) -> int:
    ids = set(item_ids)
    if not ids:
        return 0
    count = 0
    with transaction() as data:
        for item in data["items"]:
            if item.get("id") in ids:
                item["notified_at"] = now_iso()
                count += 1
    return count


def update_item(item_id: int, action: str, when: str | None = None) -> str:
    """Tool-facing single-item mutation: done|start|undo|rm|snooze|move|note."""
    with transaction() as data:
        item = _find(data, item_id)
        if not item:
            return f"no item #{item_id}"
        if action == "rm":
            data["items"].remove(item)
            return f"removed #{item_id}"
        if action == "done":
            item["status"], item["done_at"] = "done", now_iso()
        elif action == "start":
            item["status"], item["done_at"] = "in_progress", None
        elif action == "undo":
            item["status"], item["done_at"] = "pending", None
        elif action == "snooze":
            parsed, _phrase = parse_when(when or "")
            if not parsed:
                return f"could not parse a date in: {when!r}"
            item["due_at"], item["notified_at"] = parsed.isoformat(timespec="seconds"), None
        elif action == "move":
            dest = resolve_list(data, when or "") or ensure_list(data, when or "", title=when or "")
            item["list"] = dest
            item["updated"] = now_iso()
            return f"moved #{item_id} → {list_title(data, dest)}"
        elif action == "note":
            note = (when or "").strip()
            if not note:
                return "note text is required"
            item["note"] = (item.get("note", "") + " | " + note).strip(" |")[:MAX_TEXT]
        else:
            return f"unknown action {action!r}"
        item["updated"] = now_iso()
        return f"{action} #{item_id}" + (f" · due {fmt_due(item.get('due_at'))}" if item.get("due_at") else "")
