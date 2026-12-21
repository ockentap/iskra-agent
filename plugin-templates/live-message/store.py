"""Persistent store + tick engine for live (self-updating) messages.

One JSON file: <profile>/live-messages/messages.json (override LIVE_MESSAGE_STORE; tests).
Writes take an flock on a sibling .lock and land through os.replace, so the tool
handler, the gateway's ticker thread and a CLI process never lose a record.

A record is one message plus the recipe that refreshes it:

    id            short handle ("lv_ab12cd") the tools address
    message_id    the platform message that gets edited in place
    platform/chat_id/thread_id/session_key   where it lives (re-resolved every tick)
    text          template; "{output}" is replaced by the command's stdout
    command       shell command run each tick (optional: no command = manual updates)
    every         seconds between ticks
    stop_when     shell test; exit 0 finishes the live message
    final_text    text edited in when stop_when fires (optional; "{output}" allowed)
    max_ticks     cap on refreshes (0 = no cap)
    ticks, last_text, last_error, error_streak, next_run_at, ...
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import secrets
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Optional

_log = logging.getLogger("plugins.live_message")

VERSION = 1
DEFAULT_EVERY = 10.0
MIN_EVERY = 2.0
MAX_EVERY = 6 * 3600.0
DEFAULT_TIMEOUT = 20.0
MAX_TIMEOUT = 120.0
DEFAULT_MAX_TICKS = 300
MAX_ERROR_STREAK = 10
RETAIN_FINISHED = 40
PLACEHOLDER = "{output}"
# Automatic finishes that wake the conversation when `on_finish` was given.
WAKE_REASONS = ("stop_when", "countdown", "max_ticks", "error")
MAX_WAKE_ATTEMPTS = 5
WAKE_RETRY_BASE = 15.0  # seconds; retry n is BASE*n after the first failure


# --- paths ---------------------------------------------------------------------


def profile_dir() -> Path:
    env = os.environ.get("LIVE_MESSAGE_PROFILE_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


def store_path() -> Path:
    env = os.environ.get("LIVE_MESSAGE_STORE")
    if env:
        return Path(env)
    return profile_dir() / "live-messages" / "messages.json"


@contextmanager
def locked():
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with open(lock_path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# --- store ---------------------------------------------------------------------


def _empty() -> dict:
    return {"version": VERSION, "messages": {}}


def _load_unlocked() -> dict:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("messages"), dict):
        return _empty()
    return data


def _save_unlocked(data: dict) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".live-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _prune_unlocked(data: dict) -> None:
    msgs = data["messages"]
    finished = sorted(
        ((m.get("finished_at") or 0.0, key) for key, m in msgs.items() if m.get("state") != "active")
    )
    excess = len(finished) - RETAIN_FINISHED
    for _, key in finished[: max(0, excess)]:
        msgs.pop(key, None)


def new_id() -> str:
    return "lv_" + secrets.token_hex(3)


def list_all() -> list[dict]:
    with locked():
        return [dict(m) for m in _load_unlocked()["messages"].values()]


def active() -> list[dict]:
    return [m for m in list_all() if m.get("state") == "active"]


def get(rid: str) -> Optional[dict]:
    if not rid:
        return None
    with locked():
        rec = _load_unlocked()["messages"].get(str(rid))
        return dict(rec) if rec is not None else None


def add(record: dict) -> dict:
    with locked():
        data = _load_unlocked()
        msgs = data["messages"]
        rid = str(record.get("id") or "")
        while not rid or rid in msgs:
            rid = new_id()
        record["id"] = rid
        msgs[rid] = dict(record)
        _prune_unlocked(data)
        _save_unlocked(data)
    return dict(record)


def update(rid: str, **fields: Any) -> Optional[dict]:
    with locked():
        data = _load_unlocked()
        rec = data["messages"].get(str(rid))
        if rec is None:
            return None
        rec.update(fields)
        _save_unlocked(data)
        return dict(rec)


# --- parsing -------------------------------------------------------------------


_EVERY_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds|m|min|mins|minutes)?\s*$", re.IGNORECASE
)


def parse_every(value: Any) -> float:
    """Seconds from 15, "15", "15s", "2m", "every 30s". Clamped to [MIN_EVERY, MAX_EVERY]."""
    if value in (None, ""):
        return DEFAULT_EVERY
    if isinstance(value, bool):
        raise ValueError(f"invalid every={value!r}")
    if isinstance(value, (int, float)):
        secs = float(value)
    else:
        text = str(value).strip().lower()
        if text.startswith("every "):
            text = text[6:].strip()
        match = _EVERY_RE.match(text)
        if not match:
            raise ValueError(f"invalid every={value!r}: use seconds ('15' or '15s') or '2m'")
        unit = (match.group(2) or "s").lower()
        secs = float(match.group(1)) * (60.0 if unit.startswith("m") else 1.0)
    return max(MIN_EVERY, min(MAX_EVERY, secs))


def parse_timeout(value: Any) -> float:
    if value in (None, "", 0, "0"):
        return DEFAULT_TIMEOUT
    try:
        secs = float(value)
    except (TypeError, ValueError):
        secs = DEFAULT_TIMEOUT
    return max(1.0, min(MAX_TIMEOUT, secs))


_DUR_PART_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)", re.IGNORECASE
)
_DUR_ONE_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)?\s*$", re.IGNORECASE
)


def _unit_seconds(unit: str) -> float:
    u = (unit or "").lower()
    if u.startswith("h"):
        return 3600.0
    if u.startswith("m"):
        return 60.0
    return 1.0


def parse_duration(value: Any) -> float:
    """Seconds from 90, "90", "90s", "5m", "1h30m", "1m 30s". Raises ValueError on junk."""
    if value in (None, ""):
        raise ValueError("duration is required")
    if isinstance(value, bool):
        raise ValueError(f"invalid duration={value!r}")
    if isinstance(value, (int, float)):
        secs = float(value)
    else:
        text = str(value).strip().lower()
        m = _DUR_ONE_RE.match(text)
        if m:
            secs = float(m.group(1)) * _unit_seconds(m.group(2) or "s")
        else:
            parts = _DUR_PART_RE.findall(text)
            if not parts:
                raise ValueError(f"invalid duration={value!r}: use seconds ('90' or '90s'), '5m', '1h30m'")
            secs = sum(float(n) * _unit_seconds(u) for n, u in parts)
    if secs <= 0:
        raise ValueError(f"invalid duration={value!r}: must be positive")
    return secs


def fmt_remaining(seconds: float) -> str:
    """Human time left: 40s, 1m30s, 2m, 1h05m."""
    secs = max(0, round(seconds))
    if secs >= 3600:
        h, rem = divmod(secs, 3600)
        m = rem // 60
        return f"{h}h{m:02d}m" if m else f"{h}h"
    if secs >= 60:
        m, s = divmod(secs, 60)
        return f"{m}m{s:02d}s" if s else f"{m}m"
    return f"{secs}s"


def render_bar(remaining: float, total: float, width: int = 16) -> str:
    """A progress bar for a countdown: filled = elapsed, with percent and time left."""
    total = max(float(total or 0), 0.001)
    frac = max(0.0, min(1.0, 1.0 - float(remaining or 0) / total))
    filled = round(frac * width)
    if frac > 0 and filled == 0:
        filled = 1
    bar = "\u2588" * filled + "\u2591" * (width - filled)
    pct = round(frac * 100)
    return f"{bar} {pct}% \u00b7 {fmt_remaining(remaining)} left"


def countdown_view(template: str, bar: str) -> str:
    """Message text for a countdown tick: {output} takes the bar, else the bar goes on a new line."""
    template = template or ""
    if PLACEHOLDER in template:
        return template.replace(PLACEHOLDER, bar).strip()
    return (template + "\n" + bar).strip() if template else bar


def initial_text(template: str) -> str:
    """What the first post says: the template with the output hole left empty."""
    text = (template or "").replace(PLACEHOLDER, "").strip()
    return text or "..."


def render(template: str, output: str) -> str:
    """Message text for *output*: a template substitutes {output}; otherwise the output wins."""
    template = template or ""
    out = (output or "").strip()
    if PLACEHOLDER in template:
        return template.replace(PLACEHOLDER, out).strip()
    return out or template


def render_final(template: str, output: str) -> str:
    """The closing text: a literal template stands as written; {output} is filled when present."""
    template = template or ""
    if PLACEHOLDER in template:
        return template.replace(PLACEHOLDER, (output or "").strip()).strip()
    return template.strip()


# --- tick ----------------------------------------------------------------------


def run_command(command: str, *, timeout: float, cwd: Optional[str]) -> tuple[int, str, str]:
    workdir = cwd if (cwd and os.path.isdir(cwd)) else None
    try:
        proc = subprocess.run(  # noqa: S602 -- the command is the live-message recipe the agent itself wrote, run in a shell on its behalf
            command,
            shell=True,
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            cwd=workdir,
            stdin=subprocess.DEVNULL,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:g}s"
    except OSError as exc:
        return 127, "", str(exc)


def _error_line(stderr: str, rc: int) -> str:
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    return (lines[-1] if lines else f"command exit {rc}")[:300]


def _apply_edit(rec: dict, edit: Callable[[dict, str], dict], text: str, fields: dict) -> bool:
    """Edit the message to *text*; record the outcome in *fields*. True on success."""
    res = edit(rec, text)
    if res.get("ok"):
        fields["last_text"] = text
        fields["last_error"] = None
        fields["error_streak"] = 0
        if res.get("message_id"):
            fields["message_id"] = str(res["message_id"])
        return True
    fields["error_streak"] = int(fields.get("error_streak") or rec.get("error_streak") or 0) + 1
    fields["last_error"] = str(res.get("error") or "edit failed")[:300]
    return False


def deliver_wake(rec: dict, wake, reason: str, detail: str) -> tuple[bool, Optional[str]]:
    """Call the plugin's wake callback; never raises (a wake failure must not kill the ticker)."""
    try:
        ok, err = wake(dict(rec), reason, detail or "")
        if ok:
            return True, None
        return False, str(err or "wake not accepted")[:300]
    except Exception as exc:  # health: allow BLE001 -- wake boundary: turn a callback crash into a retryable error string
        _log.exception("live_message: wake callback failed for %s", rec.get("id"))
        return False, f"{type(exc).__name__}: {exc}"[:300]


def _finish(rid: str, rec: dict, fields: dict, edit, *, text: Optional[str], reason: str,
            wake=None) -> str:
    now = time.time()
    fields["state"] = "done"
    fields["finish_reason"] = reason
    fields["finished_at"] = now
    fields["updated_at"] = now
    if text is not None and text != rec.get("last_text"):
        _apply_edit(rec, edit, text, fields)
    updated = update(rid, **fields) or {**rec, **fields}
    if wake is not None and updated.get("on_finish") and reason in WAKE_REASONS:
        attempts = int(updated.get("wake_attempts") or 0) + 1
        ok, err = deliver_wake(updated, wake, reason, str(updated.get("last_text") or ""))
        update(
            rid,
            wake_attempts=attempts,
            wake_ok=bool(ok),
            wake_error=err,
            next_wake_at=(0.0 if ok else now + WAKE_RETRY_BASE * attempts),
        )
    return "done"


def pending_wakes() -> list[dict]:
    """Finished records whose on_finish wake was not yet accepted (retried by the ticker)."""
    now = time.time()
    out = []
    for rec in list_all():
        if rec.get("state") == "active" or not rec.get("on_finish"):
            continue
        if rec.get("finish_reason") not in WAKE_REASONS or rec.get("wake_ok"):
            continue
        if int(rec.get("wake_attempts") or 0) >= MAX_WAKE_ATTEMPTS:
            continue
        if float(rec.get("next_wake_at") or 0.0) > now:
            continue
        out.append(rec)
    return out


def retry_wake(rec: dict, wake) -> Optional[dict]:
    """One more wake attempt for a finished record."""
    rid = str(rec.get("id") or "")
    if not rid:
        return None
    now = time.time()
    attempts = int(rec.get("wake_attempts") or 0) + 1
    ok, err = deliver_wake(rec, wake, str(rec.get("finish_reason") or "stop_when"),
                           str(rec.get("last_text") or ""))
    fields: dict[str, Any] = {
        "wake_attempts": attempts,
        "wake_ok": bool(ok),
        "wake_error": err,
        "updated_at": now,
    }
    if not ok:
        fields["next_wake_at"] = now + WAKE_RETRY_BASE * attempts
    return update(rid, **fields)


def build_wake_text(rec: dict, reason: str, detail: str) -> str:
    """The auto-wake turn injected into the conversation: finish report or progress check-in."""
    rid = str(rec.get("id") or "?")
    nxt = str(rec.get("on_finish") or "").strip()
    last = str(rec.get("last_text") or "").strip()
    detail = str(detail or "").strip()
    ticks = int(rec.get("ticks") or 0)
    if reason == "check_in":
        lines = [
            "[live-message] AUTO-WAKE — progress check-in on your own live message; this is not a message from the user.",
            f"Live message {rid} is still running (every {float(rec.get('every') or 0):g}s, {ticks} ticks so far).",
        ]
        if last:
            lines.append(f"Current text:\n{last[:1200]}")
        command = str(rec.get("command") or "").strip()
        if command:
            lines.append(f"Its monitor command (run it again to look closer): {command[:300]}")
        if nxt:
            lines.append(f"Planned when it finishes: {nxt}")
        lines.append(
            "Look at the state and act like a person would: if something notable is happening "
            "(stalled, dead, most done, an error), tell the user concisely and suggest the next step; "
            "otherwise let it keep running. Do not stop the live message unless it is done or pointless."
        )
        return "\n".join(lines)

    why = {
        "stop_when": "its stop_when test matched",
        "countdown": "the countdown ended",
        "max_ticks": "it hit max_ticks",
        "error": "it stopped after repeated command errors",
    }.get(reason, reason)
    lines = ["[live-message] AUTO-WAKE — your own live message finished; this is not a message from the user."]
    started = float(rec.get("created_at") or 0.0)
    after = f", after {fmt_remaining(max(0.0, time.time() - started))}" if started else ""
    lines.append(f"Live message {rid} finished ({why}{after}, {ticks} ticks).")
    if last:
        lines.append(f"Final text:\n{last[:1200]}")
    if detail and detail.strip() != last:
        lines.append(f"Last output:\n{detail[:1200]}")
    if reason == "error" and rec.get("last_error"):
        lines.append(f"Error: {rec.get('last_error')}")
    if nxt:
        lines.append(f"Next: {nxt}")
    lines.append(
        "Continue now: do the next step above (verify with a check if useful), then reply to the user with "
        "what you found — the job finishing is already confirmed by the live message."
    )
    return "\n".join(lines)


def tick(rec: dict, edit: Callable[[dict, str], dict], wake=None) -> str:
    """Advance one active record a single tick.

    Returns "edited" (message text changed), "idle" (no change), "error" (this tick
    failed, will retry) or "done" (state finished: stop_when, countdown, max_ticks,
    or error cap). With *wake* given and `on_finish` set, an automatic finish wakes
    the conversation (and a `check_every` interval wakes it for a progress check-in).
    """
    rid = str(rec["id"])
    now = time.time()
    every = float(rec.get("every") or DEFAULT_EVERY)
    timeout = float(rec.get("timeout") or DEFAULT_TIMEOUT)
    fields: dict[str, Any] = {
        "ticks": int(rec.get("ticks") or 0) + 1,
        "last_run_at": now,
        "next_run_at": now + every,
        "updated_at": now,
    }
    out = ""
    if rec.get("command"):
        rc, stdout, stderr = run_command(str(rec["command"]), timeout=timeout, cwd=rec.get("cwd"))
        out = stdout.strip()
        if rc != 0 and not out:
            streak = int(rec.get("error_streak") or 0) + 1
            fields["error_streak"] = streak
            fields["last_error"] = _error_line(stderr, rc)
            if streak >= MAX_ERROR_STREAK:
                stop_text = f"\u26a0\ufe0f live update stopped: {fields['last_error']}"
                return _finish(rid, rec, fields, edit, text=stop_text, reason="error", wake=wake)
            update(rid, **fields)
            return "error"

    changed = False
    countdown_until = float(rec.get("countdown_until") or 0.0)
    if countdown_until:
        remaining = countdown_until - now
        if remaining <= 0:
            final_template = rec.get("final_text")
            if final_template:
                final = render_final(str(final_template), out)
            else:
                final = initial_text(str(rec.get("text") or ""))
            return _finish(
                rid, rec, fields, edit,
                text=(final if final and final != rec.get("last_text") else None),
                reason="countdown", wake=wake,
            )
        total = float(rec.get("countdown_total") or 0.0) or max(
            countdown_until - float(rec.get("created_at") or now), 0.001
        )
        text = countdown_view(str(rec.get("text") or ""), render_bar(remaining, total))
        if text and text != rec.get("last_text"):
            changed = _apply_edit(rec, edit, text, fields)
    elif out:
        text = render(str(rec.get("text") or ""), out)
        if text and text != rec.get("last_text"):
            changed = _apply_edit(rec, edit, text, fields)
            if not changed and fields.get("error_streak", 0) >= MAX_ERROR_STREAK:
                return _finish(rid, rec, fields, edit, text=None, reason="error", wake=wake)

    if rec.get("stop_when"):
        rc, _, _ = run_command(str(rec["stop_when"]), timeout=timeout, cwd=rec.get("cwd"))
        if rc == 0:
            final_template = rec.get("final_text")
            if final_template:
                final = render_final(str(final_template), out)
            else:
                final = fields.get("last_text") or rec.get("last_text") or ""
            return _finish(
                rid, rec, fields, edit,
                text=(final if final and final != rec.get("last_text") else None),
                reason="stop_when", wake=wake,
            )

    max_ticks = int(rec.get("max_ticks") or 0)
    if max_ticks and fields["ticks"] >= max_ticks:
        return _finish(rid, rec, fields, edit, text=None, reason="max_ticks", wake=wake)

    check_every = float(rec.get("check_every") or 0.0)
    if check_every and wake is not None and now >= float(rec.get("next_check_at") or 0.0):
        fields["next_check_at"] = now + check_every
        current = fields.get("last_text") or rec.get("last_text") or ""
        deliver_wake({**rec, **fields}, wake, "check_in", current)

    update(rid, **fields)
    return "edited" if changed else "idle"
