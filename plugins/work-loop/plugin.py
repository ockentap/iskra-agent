"""work-loop — keep open work moving across turns, like a person who notices a stall.

Two halves:

1. ``pre_llm_call`` injects the work contract: every turn ends DONE, ARMED
   (live_message/watch_for/cron will wake you), HANDOFF (one concrete question
   for the user), or WORKING (continue now). A snag is not a stop.
2. ``post_llm_call`` is a zero-token turn-end guard. When a reply leaves work
   open (a promise/next step, an in-progress todo, or a reply that stopped on
   a snag) and no wake is armed for this conversation, it arms ONE hidden
   self-wake ~45 s later. The wake carries the person-like self-check: look at
   the state, do the next concrete step, close the task, or hand off with one
   clear ask. No timer polling.

The per-profile ticker and flock lease mirror watch-for; records survive a
gateway restart in <profile>/work-loop/loops.json.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import store

PLUGIN_ID = "work-loop"
_log = logging.getLogger("plugins.work_loop")

INITIAL_DELAY = 45.0
BACKOFF_DELAY = 900.0  # 15 min when a wake turn made no tool progress
FALLBACK_DELAY = 1200.0  # 20 min: no post_llm_call arrived after a delivered wake
DELIVERY_RETRY = 60.0
MAX_WAKE_ATTEMPTS = 5
CRON_SOON = 900.0
RECENT_WAKE_WINDOW = 120.0  # a live_message/watch_for wake this fresh may still be queued for delivery
OTHER_WAKE_FRESH = 900.0  # an active live_message / armed watch_for counts as covering the turn only this long
EMPTY_TURN_TASK = "Turn ended with no reply after tool calls (interrupted or tool timeout)"
TASK_CHARS = 320
MAX_TASK_CHARS = 500
WORK_LOOP_TAG = "[work-loop]"
WAKE_MARK = "AUTO-WAKE"

_NON_MESSAGING = frozenset({"local", "cron", "oneshot", "cli", "tui", "acp", "subagent"})

WORK_RULE = (
    "[work-loop] WORK RULE: every turn must end DONE, ARMED (live_message / watch_for / cron "
    "will wake you), HANDOFF (one concrete question or choice for the user, with what you tried), "
    "or WORKING (continue now). Never stop with a task still open and none of those — the guard "
    "wakes you automatically. On a snag, try 2–3 genuinely different routes before handing off; "
    "never just stop. Keep a todo in_progress only while you are actively on it; mark it done "
    "the turn you finish."
)

# Future-step commitments a final reply can leave behind. Deliberately narrow but
# covers the phrasings an in-progress reply actually ends on (a "Next: <verb>…" line,
# "I'll keep digging/locate…", "the live message will update…", "still running").
_PROMISE_RE = re.compile(
    r"""(?ix)
    \bnext\s+in\s+the\s+queue\b
    | \bnext\b[^.\n]{0,40}[:\-\u2014]\s*\S
    | \bnext(?:\s+[\w-]+){0,2}\s+(?:step|lead|move|item|task|thing)\b
    | \bnext\s+(?:i['\u2019]ll|i['\u2019]d|i\s+will|we['\u2019]ll)\b
    | \bnext\s+on\s+the\s+list\b
    | (?:^|[\n.!?])\s*(?:looking|checking|investigating|digging|working|testing
        |profiling|measuring|patching|rebuilding|trying)\b[^\n]{0,200}\bnow\b
    | \b(?:i['\u2019]ll|i\s+will|we['\u2019]ll)\s+(?:now\s+)?
        (?:continue|proceed|keep\s+going|go\s+on|carry\s+on|work\s+on|look\s+into
        |keep\s+\w+ing|keep\s+working|dig\b|locate\b|investigate\b|profile\b
        |measure\b|re-?measure\b|patch\b|rebuild\b|test\b|try\b|verify\b|use\b
        |grab\b|inspect\b|dump\b|capture\b|trace\b|reproduce\b|compare\b|study\b
        |probe\b|instrument\b|switch\b|unlock\b|compile\b|launch\b|relaunch\b
        |retry\b|revert\b|reboot\b
        |apply|build|run|check|start|finish|prepare|send|set\s+up|write|update|fix|create)\b
    | \b(?:will|i['\u2019]ll|we['\u2019]ll|it['\u2019]ll)\s+
        (?:update\b|do\b|wake\s+(?:me|you|us|this)|report\s+(?:back|here|when)
        |post\s+(?:its\s+report|when)|notify\s+(?:me|you|here)
        |message\s+(?:you|me|here)|come\s+back)\b
    | \b(?:when|once|until|as\s+soon\s+as)\b[^\n]{0,60}\b
        (?:lands?|finishes?|completes?|arrives?|wakes?|compiles?|unlocks?|succeeds?
        |is\s+(?:done|active|ready|back))\b
    | \bwhen\s+(?:it'?s\s+|it\s+is\s+)?done\b
    | \bthen\s+i(?:\s+will|['\u2019]ll)?\s+
        (?:check|unlock|compile|launch|relaunch|run|try|test|verify|measure|re-?measure
        |rebuild|patch|fix|revert|write|update|install|flash|reboot|restart|boot
        |kill|pull|profile|dump|grab|inspect|trace|compare|study|probe|use)\b
    | \blet\s+me\s+(?:see|check|look|test|try)\b
    | \bstill\s+(?:running|working|going|building|downloading|in\s+progress|pending)\b
    | \bstill\s+not\s+fixed\b
    | \b(?:live\s+message|ticker|watcher)\b[^\n]{0,120}\b
        (?:tracks?|is\s+(?:still\s+)?running|will\s+(?:wake|report|update))\b
      """
    )

_ASK_RE = re.compile(
    r"""(?ix)\b(
      say\s+["'\u201c\u2018]?(?:go|the\s+word)|on\s+your\s+go|your\s+go|if\s+you\s+say|when\s+you\s+say
      |say\s+so|tell\s+me|let\s+me\s+know|should\s+i|want\s+me\s+to|would\s+you\s+like
      |shall\s+i|reply|confirm|ok\?|if\s+you\s+want|give\s+me\s+the|need\s+you
      |go\s+ahead|up\s+to\s+you|your\s+call|awaiting|waiting\s+for\s+you
    )\b"""
)

# The closing sentence ends with a question: `... ready to test?` (+ optional trailing emoji/punct).
_CLOSING_QUESTION_RE = re.compile(r"(?:^|[\n.!?]\s*)[^.!?\n]*\?\s*[\W_]*$")

_SNAG_RE = re.compile(
    r"""(?ix)
    \b(?:i['\u2019]?m\s+(?:blocked|stuck|unable|not\s+able)
       |i\s+am\s+(?:blocked|stuck|unable|not\s+able)
       |i\s+(?:couldn['\u2019]?t|could\s+not|can['\u2019]?t|cannot|was\s+unable
             |am\s+unable|was\s+blocked|got\s+blocked))\b
  | \b(?:it|that|this|the\s+\w+)\s+
      (?:failed|is\s+blocked|got\s+blocked
       |won['\u2019]?t\s+(?:start|run|connect|open|install|work))\b
  | \bhit\s+(?:a|the)\s+(?:snag|wall|blocker)\b
  | \bpermission\s+denied\b
  | \bblocked\s+by\b
    """
)

_SNAG_DONE_RE = re.compile(
    r"""(?ix)\b(fixed|resolved|done|finished|completed|works\s+now|working\s+now
    |all\s+\d+\s+tests?\s+pass|all\s+green|succeeded)\b"""
)


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra}, ensure_ascii=False)


# --- session helpers -------------------------------------------------------------


def _session_env(name: str, default: str = "") -> str:
    try:
        from gateway.session_context import get_session_env

        return get_session_env(name, default) or default
    except Exception:
        return os.environ.get(name, default) or default


def _session_facts() -> dict:
    return {
        "session_key": _session_env("ISKRA_SESSION_KEY").strip(),
        "platform": _session_env("ISKRA_SESSION_PLATFORM").strip().lower(),
        "chat_id": _session_env("ISKRA_SESSION_CHAT_ID").strip(),
        "thread_id": _session_env("ISKRA_SESSION_THREAD_ID").strip(),
        "chat_type": _session_env("ISKRA_SESSION_CHAT_TYPE").strip(),
    }


def _profile_home() -> Path:
    return store.profile_dir()


def _bind_profile_dir(ctx: Any) -> None:
    try:
        home = getattr(getattr(ctx, "_manager", None), "home_path", None)
        if home:
            store.set_profile_dir(home)
    except Exception:
        _log.warning("work_loop: could not bind the profile home", exc_info=True)


def _session_cwd(ctx: Any) -> Optional[str]:
    try:
        cwd = ctx.session_cwd()
        return str(cwd) if cwd else None
    except Exception:
        return None


def _gateway():
    try:
        from iskra_cli.plugin_messages import _gateway_loop

        return _gateway_loop()
    except Exception:
        return None, None


# --- ticker ------------------------------------------------------------------------

_state_lock = threading.Lock()
_state: dict[str, Any] = {"thread": None, "stop": None}


def _ensure_ticker(ctx: Any, home: Path) -> None:
    with _state_lock:
        thread = _state.get("thread")
        if thread is not None and thread.is_alive():
            return
        stop = threading.Event()
        thread = threading.Thread(
            target=_ticker_loop, args=(ctx, home, stop), name="work-loop-ticker", daemon=True
        )
        _state["stop"] = stop
        _state["thread"] = thread
        thread.start()


def _stop_ticker() -> None:
    with _state_lock:
        stop = _state.get("stop")
        _state["thread"] = None
        _state["stop"] = None
    if stop is not None:
        stop.set()


def _acquire_tick_lease():
    import fcntl  # POSIX-only file lock; imported here so the module still imports on Windows

    try:
        lock_path = store.store_path().with_name("ticker.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lock_path, "a+", encoding="utf-8")
    except OSError:
        return None
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    except BaseException:
        handle.close()
        raise
    return handle


def _release_tick_lease(handle) -> None:
    import fcntl  # POSIX-only file lock; imported here so the module still imports on Windows

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        handle.close()
    except Exception:
        pass


def _ticker_loop(ctx: Any, home: Path, stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        if _gateway()[1] is None:
            stop_event.wait(2.0)
            continue
        lease = _acquire_tick_lease()
        if lease is None:
            stop_event.wait(5.0)
            continue
        try:
            while not stop_event.is_set() and _gateway()[1] is not None:
                delay = 2.0
                try:
                    now = time.time()
                    for rec in sorted(
                        store.due(now), key=lambda r: float(r.get("next_run_at") or 0.0)
                    )[:20]:
                        if stop_event.is_set():
                            break
                        try:
                            _fire_record(ctx, rec)
                        except Exception:
                            _log.warning(
                                "work_loop: fire failed for %s", rec.get("id"), exc_info=True
                            )
                        delay = 0.2
                except Exception:
                    _log.warning("work_loop: ticker loop error", exc_info=True)
                stop_event.wait(delay)
        finally:
            _release_tick_lease(lease)


# --- conversation matching --------------------------------------------------------


def _record_matches(rec: dict, facts: dict) -> bool:
    sk = str(rec.get("session_key") or "")
    if facts.get("session_key") and sk and sk == facts["session_key"]:
        return True
    chat = facts.get("chat_id") or ""
    if not chat or str(rec.get("chat_id") or "") != chat:
        return False
    if str(rec.get("thread_id") or "") != (facts.get("thread_id") or ""):
        return False
    plat = facts.get("platform") or ""
    rplat = str(rec.get("platform") or "").lower()
    return not (plat and rplat) or rplat == plat


def _same_conversation(rec: dict) -> bool:
    return _record_matches(rec, _session_facts())


def _active_record(facts: dict) -> Optional[dict]:
    matches = [r for r in store.active() if _record_matches(r, facts)]
    if not matches:
        return None
    return max(matches, key=lambda r: float(r.get("updated_at") or 0.0))


def _find(rid: str) -> Optional[dict]:
    rid = str(rid or "").strip()
    if not rid:
        return None
    rec = store.get(rid)
    if rec is not None:
        return rec
    matches = [m for m in store.list_all() if str(m.get("id", "")).startswith(rid)]
    return matches[0] if len(matches) == 1 else None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _parse_iso(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _cron_soon(facts: dict) -> bool:
    data = _read_json(_profile_home() / "cron" / "jobs.json")
    jobs = data.get("jobs") if isinstance(data, dict) else data
    if isinstance(jobs, dict):
        jobs = list(jobs.values())
    if not isinstance(jobs, list):
        return False
    now = time.time()
    for job in jobs:
        if not isinstance(job, dict) or not job.get("enabled"):
            continue
        origin = job.get("origin") if isinstance(job.get("origin"), dict) else {}
        if str(origin.get("platform") or "").lower() != facts.get("platform", ""):
            continue
        if str(origin.get("chat_id") or "") != facts.get("chat_id", ""):
            continue
        if str(origin.get("thread_id") or "") != facts.get("thread_id", ""):
            continue
        ts = _parse_iso(job.get("next_run_at"))
        if ts is None:
            continue
        if -60.0 <= ts - now <= CRON_SOON:
            return True
    return False


def _wake_just_went_out(rec: dict, now: float) -> bool:
    """A live_message/watch_for record that woke this conversation within the window.

    Its AUTO-WAKE turn can still be queued behind a busy session: the record is already
    "done"/"fired", so only the wake time tells it apart from an old one.
    """
    if rec.get("wake_ok") is not True and not int(rec.get("wake_attempts") or 0):
        return False
    fired = rec.get("finished_at") or rec.get("fired_at") or rec.get("updated_at") or 0.0
    try:
        return 0.0 <= now - float(fired) <= RECENT_WAKE_WINDOW
    except (TypeError, ValueError):
        return False


def _wake_fresh(rec: dict, now: float) -> bool:
    """True when an active live_message / armed watch_for was created recently.

    A long-lived waiter (a battery-discharge watch armed days ago) or an ancient live
    message is NOT a wake for the work the agent just left open — it must not silence
    the turn-end guard. Missing timestamps count as fresh (legacy records, tests).
    """
    raw = rec.get("created_at")
    if raw is None:
        return True
    try:
        return now - float(raw) <= OTHER_WAKE_FRESH
    except (TypeError, ValueError):
        return True


def _other_wake_armed(facts: dict, *, include_recent: bool = False) -> bool:
    """True when this conversation already has a fresh live_message, watch_for, or soon cron wake.

    ``include_recent`` (turn-end hook) also counts a wake that went out in the last
    RECENT_WAKE_WINDOW seconds: its wake turn may still be queued, and arming a work-loop
    wake on top of it wakes the conversation twice for the same event.
    """
    now = time.time()
    base = _profile_home()
    live = _read_json(base / "live-messages" / "messages.json")
    lmsgs = live.get("messages") if isinstance(live, dict) else None
    if isinstance(lmsgs, dict):
        lmsgs = list(lmsgs.values())
    for rec in lmsgs if isinstance(lmsgs, list) else []:
        if not isinstance(rec, dict) or not _record_matches(rec, facts):
            continue
        if rec.get("state") == "active" and _wake_fresh(rec, now):
            return True
        if include_recent and _wake_just_went_out(rec, now):
            return True
    waiters = _read_json(base / "watch-for" / "waiters.json")
    wlist = waiters.get("waiters") if isinstance(waiters, dict) else None
    if isinstance(wlist, dict):
        wlist = list(wlist.values())
    for rec in wlist if isinstance(wlist, list) else []:
        if not isinstance(rec, dict) or not _record_matches(rec, facts):
            continue
        if rec.get("state") == "armed" and _wake_fresh(rec, now):
            return True
        if include_recent and _wake_just_went_out(rec, now):
            return True
    return _cron_soon(facts)


# --- text checks ------------------------------------------------------------------


def _clip(text: str, limit: int = TASK_CHARS) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _strip_quotes(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"`[^`\n]{0,300}`", " ", text)
    text = re.sub(r'"[^"\n]{0,400}"', " ", text)
    text = re.sub(r"“[^”\n]{0,400}”", " ", text)
    return text


def _asks_user(text: str) -> bool:
    """Does the reply ASK the user something (handoff), not just mention a question mark?"""
    tail = (text or "").strip()[-300:]
    if not tail:
        return False
    # Only a question that closes the reply counts: a rhetorical `?` mid-sentence
    # (parentheticals like "(which plugin? — check lsof)") is not a handoff.
    if _ASK_RE.search(tail):
        return True
    return bool(_CLOSING_QUESTION_RE.search(tail))


def _is_wake_message(text: Any) -> bool:
    """An auto-wake notice (work-loop, live-message, watch_for) — not a human message."""
    head = str(text or "")[:400]
    return WAKE_MARK in head and (
        "not a message from the user" in head or WORK_LOOP_TAG in head
    )


def _last_user_text(history: Any) -> str:
    if not isinstance(history, list):
        return ""
    for msg in reversed(history):
        if isinstance(msg, dict):
            role, content = msg.get("role"), msg.get("content")
        else:
            role, content = getattr(msg, "role", None), getattr(msg, "content", None)
        if role == "user":
            return str(content or "")
    return ""


def _turn_used_tools(history: Any) -> bool:
    if not isinstance(history, list):
        return False
    for msg in reversed(history):
        if isinstance(msg, dict):
            role = msg.get("role")
            calls = msg.get("tool_calls")
        else:
            role = getattr(msg, "role", None)
            calls = getattr(msg, "tool_calls", None)
        if role == "user":
            break
        if role == "tool" or (role == "assistant" and calls):
            return True
    return False


def _in_progress_todo(facts: dict) -> Optional[str]:
    data = _read_json(_profile_home() / "todos" / "todos.json")
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    chat = facts.get("chat_id") or ""
    thread = facts.get("thread_id") or ""
    if not chat:
        return None
    scope = f"{facts.get('platform', '')}:{chat}" + (f":{thread}" if thread else "")
    found = [
        it
        for it in items
        if isinstance(it, dict)
        and it.get("status") == "in_progress"
        and str(it.get("scope") or "") == scope
    ]
    if not found:
        return None
    item = max(found, key=lambda it: str(it.get("updated") or ""))
    return f"Todo in progress: {item.get('text') or 'open task'}"


def _snippet(text: str, match: re.Match) -> str:
    return text[max(0, match.start() - 40) : match.end() + 120]


def _detect_open_loop(ctx: Any, response: str, history: Any, facts: dict) -> Optional[dict]:
    text = (response or "").strip()
    if text and _asks_user(text):
        return None
    todo = _in_progress_todo(facts)
    if todo:
        return {"source": "todo", "task": _clip(todo)}
    if not text:
        # An interrupted turn (tool timeout, aborted loop) persists a hidden assistant row
        # with no content: the guard must still notice the work was left open.
        if _turn_used_tools(history):
            return {"source": "snag", "task": _clip(EMPTY_TURN_TASK)}
        return None
    work = _strip_quotes(text[-1600:] if len(text) > 1600 else text)
    match = _PROMISE_RE.search(work)
    if match:
        return {
            "source": "promise",
            "task": _clip("Final reply promises a next step: " + _snippet(work, match)),
        }
    if ctx.get_config("snag", True):
        match = _SNAG_RE.search(work)
        if match and not _SNAG_DONE_RE.search(work):
            return {
                "source": "snag",
                "task": _clip("Reply stopped on: " + _snippet(work, match)),
            }
    return None


def _coerce_max(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return store.DEFAULT_MAX_AUTO
    return max(1, min(store.MAX_AUTO_CAP, n))


# --- wake delivery ----------------------------------------------------------------


def build_wake_text(rec: dict) -> str:
    task = _clip(str(rec.get("task") or ""), MAX_TASK_CHARS) or "the work left open"
    wakes = int(rec.get("wakes") or 0) + 1
    max_auto = _coerce_max(rec.get("max_auto"))
    lines = [
        "[work-loop] AUTO-WAKE — your previous turn ended with work still open; "
        "this is not a message from the user."
    ]
    if rec.get("source") == "snag":
        lines.append(f"Snag: {task}")
        lines.append(
            "A snag is not a stop. Check the actual state and try a genuinely different route "
            "now; if that also fails, tell the user in one line what blocks you and what you need."
        )
    else:
        lines.append(f"Open loop: {task}")
        lines.append(
            "Act like a person who just noticed this is still sitting: check the actual state, "
            "then do the next concrete step now. If it is actually finished, close it (mark the "
            "todo done). If the user's input is truly required, send ONE concise question or "
            'choice. Do not ask the user to say "continue".'
        )
    tail = f"Auto-continue {wakes}/{max_auto}."
    if wakes >= max_auto:
        tail += " If it is still open after this turn, say plainly what remains and why."
    lines.append(tail)
    return "\n".join(lines)


def _wake(ctx: Any, rec: dict, text: str) -> tuple[bool, Optional[str]]:
    key = str(rec.get("session_key") or "")
    if key:
        try:
            if ctx.inject_message(text, session_key=key):
                return True, None
        except Exception as exc:
            _log.warning("work_loop: session inject failed for %s: %s", rec.get("id"), exc)
    origin: dict[str, Any] = {}
    if rec.get("platform") and rec.get("chat_id"):
        origin = {
            "platform": rec["platform"],
            "chat_id": str(rec["chat_id"]),
            "chat_type": rec.get("chat_type") or "dm",
        }
        if rec.get("thread_id"):
            origin["thread_id"] = str(rec["thread_id"])
    if origin:
        try:
            if ctx.inject_message(text, origin=origin):
                return True, None
        except Exception as exc:
            _log.warning("work_loop: origin inject failed for %s: %s", rec.get("id"), exc)
    return False, "wake not accepted (session key and origin both refused)"


def _facts_from_record(rec: dict) -> dict:
    return {
        "session_key": str(rec.get("session_key") or ""),
        "platform": str(rec.get("platform") or "").lower(),
        "chat_id": str(rec.get("chat_id") or ""),
        "thread_id": str(rec.get("thread_id") or ""),
        "chat_type": str(rec.get("chat_type") or ""),
    }


def _fire_record(ctx: Any, rec: dict) -> str:
    rid = str(rec["id"])
    now = time.time()
    max_auto = _coerce_max(rec.get("max_auto"))
    wakes = int(rec.get("wakes") or 0)
    if wakes >= max_auto:
        store.update(
            rid,
            state="closed",
            finish_reason="capped",
            finished_at=now,
            updated_at=now,
            next_run_at=None,
        )
        _log.info("work_loop capped id=%s wakes=%s/%s", rid, wakes, max_auto)
        return "capped"
    if _other_wake_armed(_facts_from_record(rec)):
        store.close(rid, "cancelled")
        _log.info("work_loop cancelled id=%s (another wake is armed)", rid)
        return "cancelled"
    text = build_wake_text(rec)
    ok, err = _wake(ctx, rec, text)
    attempts = int(rec.get("wake_attempts") or 0) + 1
    if ok:
        store.update(
            rid,
            state="woke",
            wakes=wakes + 1,
            last_wake_at=now,
            wake_attempts=0,
            wake_ok=True,
            wake_error=None,
            updated_at=now,
            next_run_at=now + FALLBACK_DELAY,
        )
        _log.info(
            "work_loop wake delivered id=%s source=%s wakes=%s/%s session=%s",
            rid,
            rec.get("source"),
            wakes + 1,
            max_auto,
            str(rec.get("session_key") or "")[:60],
        )
        return "woke"
    if attempts >= MAX_WAKE_ATTEMPTS:
        store.update(
            rid,
            state="closed",
            finish_reason="max_delivery",
            finished_at=now,
            updated_at=now,
            wake_attempts=attempts,
            wake_ok=False,
            wake_error=err,
            next_run_at=None,
        )
        _log.warning("work_loop wake gave up id=%s err=%s", rid, err)
        return "closed"
    store.update(
        rid,
        wake_attempts=attempts,
        wake_ok=False,
        wake_error=err,
        updated_at=now,
        next_run_at=now + DELIVERY_RETRY * attempts,
    )
    _log.warning("work_loop wake refused id=%s err=%s (attempt %s)", rid, err, attempts)
    return "retry"


# --- turn-end hook ----------------------------------------------------------------


def _arm(
    ctx: Any, facts: dict, candidate: dict, *, wakes: int, now: float, delay: float
) -> dict:
    return store.add(
        {
            "state": "armed",
            "source": candidate.get("source") or "promise",
            "task": _clip(str(candidate.get("task") or "")),
            "session_key": facts.get("session_key") or "",
            "platform": facts.get("platform") or "",
            "chat_id": facts.get("chat_id") or "",
            "thread_id": facts.get("thread_id") or "",
            "chat_type": facts.get("chat_type") or "",
            "cwd": _session_cwd(ctx),
            "created_at": now,
            "updated_at": now,
            "next_run_at": now + delay,
            "wakes": wakes,
            "max_auto": _coerce_max(ctx.get_config("max_auto", store.DEFAULT_MAX_AUTO)),
            "wake_attempts": 0,
            "wake_ok": None,
            "wake_error": None,
            "last_wake_at": None,
        }
    )


def _after_wake(
    ctx: Any, rec: dict, response: str, history: Any, facts: dict, now: float
) -> None:
    rid = str(rec["id"])
    wakes = int(rec.get("wakes") or 0)
    max_auto = _coerce_max(rec.get("max_auto"))
    if _asks_user(response):
        store.update(
            rid,
            state="closed",
            finish_reason="handoff",
            finished_at=now,
            updated_at=now,
            next_run_at=None,
        )
        _log.info("work_loop closed id=%s reason=handoff wakes=%s", rid, wakes)
        return
    candidate = _detect_open_loop(ctx, response, history, facts)
    if candidate:
        if wakes >= max_auto:
            store.update(
                rid,
                state="closed",
                finish_reason="capped",
                finished_at=now,
                updated_at=now,
                next_run_at=None,
            )
            _log.info("work_loop capped id=%s after %s wakes", rid, wakes)
            return
        delay = INITIAL_DELAY if _turn_used_tools(history) else BACKOFF_DELAY
        store.update(
            rid,
            state="armed",
            source=candidate.get("source") or rec.get("source"),
            task=_clip(str(candidate.get("task") or rec.get("task") or "")),
            next_run_at=now + delay,
            wake_attempts=0,
            updated_at=now,
        )
        _log.info(
            "work_loop re-armed id=%s source=%s wakes=%s/%s delay=%ss",
            rid,
            candidate.get("source"),
            wakes,
            max_auto,
            int(delay),
        )
        return
    store.update(
        rid,
        state="closed",
        finish_reason="done",
        finished_at=now,
        updated_at=now,
        next_run_at=None,
    )
    _log.info("work_loop closed id=%s reason=done wakes=%s", rid, wakes)


def handle_post_llm_call(ctx: Any, kwargs: Optional[dict] = None) -> None:
    kwargs = kwargs if isinstance(kwargs, dict) else {}
    try:
        if _session_env("ISKRA_CRON_SESSION") == "1":
            return
        if not ctx.get_config("auto", True):
            return
        facts = _session_facts()
        if (
            not facts["session_key"]
            or not facts["platform"]
            or not facts["chat_id"]
            or facts["platform"] in _NON_MESSAGING
        ):
            return
        user_message = str(kwargs.get("user_message") or "")
        response = str(kwargs.get("assistant_response") or "")
        history = kwargs.get("conversation_history") or []
        is_wake = _is_wake_message(user_message) or _is_wake_message(
            _last_user_text(history)
        )
        rec = _active_record(facts)
        now = time.time()
        if is_wake:
            if rec is not None:
                _after_wake(ctx, rec, response, history, facts, now)
                return
            _log.info(
                "work_loop wake turn arrived with no record session=%s",
                facts["session_key"][:60],
            )
        elif rec is not None:
            store.close(rec["id"], "cancelled")
            _log.info("work_loop cancelled id=%s (user turn)", rec["id"])
        candidate = _detect_open_loop(ctx, response, history, facts)
        if not candidate:
            return
        # On a wake turn the wake that just fired is THIS turn; it must not count as
        # "another wake went out" or the agent could promise more and go silent.
        if _other_wake_armed(facts, include_recent=not is_wake):
            _log.info(
                "work_loop skip source=%s (another wake is armed or just went out) session=%s",
                candidate.get("source"),
                facts["session_key"][:60],
            )
            return
        saved = _arm(ctx, facts, candidate, wakes=0, now=now, delay=INITIAL_DELAY)
        _log.info(
            "work_loop armed id=%s source=%s delay=%ss session=%s task=%s",
            saved["id"],
            saved.get("source"),
            int(INITIAL_DELAY),
            facts["session_key"][:60],
            _clip(str(saved.get("task") or ""), 100),
        )
    except Exception:
        _log.warning("work_loop post_llm hook failed", exc_info=True)


def make_post_hook(ctx: Any):
    def hook(**kwargs: Any):
        handle_post_llm_call(ctx, kwargs)

    return hook


# --- rule hook --------------------------------------------------------------------


def make_rule_hook(ctx: Any):
    def hook(**_kwargs: Any):
        try:
            if _session_env("ISKRA_CRON_SESSION") == "1":
                return None
            lines = []
            facts = _session_facts()
            if facts.get("session_key"):
                active = [r for r in store.active() if _record_matches(r, facts)]
                for rec in active[:3]:
                    remaining = max(
                        0, int((rec.get("next_run_at") or 0) - time.time())
                    )
                    lines.append(
                        f"[work-loop] open here: {rec.get('id')} "
                        f"«{_clip(str(rec.get('task') or ''), 64)}» "
                        f"({rec.get('source')}, wake {rec.get('wakes', 0)}/"
                        f"{_coerce_max(rec.get('max_auto'))} in {remaining}s)"
                    )
            if ctx.get_config("rule", True):
                lines.append(WORK_RULE)
            return {"context": "\n".join(lines)} if lines else None
        except Exception:
            return None

    return hook


# --- command ----------------------------------------------------------------------


def workloop_command(raw_args: str = "") -> str:
    try:
        parts = shlex.split(raw_args or "")
        sub = parts[0].lower() if parts else "list"
        if sub in ("close", "cancel", "stop", "rm") and len(parts) >= 2:
            rec = _find(parts[1])
            if rec is None:
                return f"no work-loop record {parts[1]!r}"
            if rec.get("state") not in ("armed", "woke"):
                return f"{rec['id']} is already {rec.get('state')}"
            store.close(rec["id"], "cancelled")
            return f"closed {rec['id']} — {_clip(str(rec.get('task') or ''), 80)}"
        facts = _session_facts()
        recs = [r for r in store.list_all() if _record_matches(r, facts)]
        active = sorted(
            (r for r in recs if r.get("state") in ("armed", "woke")),
            key=lambda r: float(r.get("created_at") or 0.0),
        )
        recent = sorted(
            (r for r in recs if r.get("state") not in ("armed", "woke")),
            key=lambda r: float(r.get("finished_at") or 0.0),
            reverse=True,
        )[:3]
        if not active and not recent:
            return "no work-loop records here"
        lines = ["work-loop records here:"]
        for r in active:
            left = max(0, int((r.get("next_run_at") or 0) - time.time()))
            lines.append(
                f"{r['id']} · {r.get('state')} · {r.get('source')} · wakes "
                f"{r.get('wakes', 0)}/{_coerce_max(r.get('max_auto'))} · in {left}s · "
                f"{_clip(str(r.get('task') or ''), 76)}"
            )
        for r in recent:
            lines.append(
                f"{r['id']} · {r.get('state')} ({r.get('finish_reason')}) · "
                f"{_clip(str(r.get('task') or ''), 76)}"
            )
        return "\n".join(lines)
    except Exception as exc:
        return f"workloop failed: {exc}"


# --- registration ------------------------------------------------------------------


def register(ctx: Any) -> None:
    _bind_profile_dir(ctx)
    ctx.register_command(
        "workloop",
        workloop_command,
        description="Show or close this conversation's open work-loop records",
        args_hint="[list | close <id>]",
    )
    ctx.on_unload(_stop_ticker)
    _ensure_ticker(ctx, _profile_home())
    ctx.register_hook("pre_llm_call", make_rule_hook(ctx))
    ctx.register_hook("post_llm_call", make_post_hook(ctx))
