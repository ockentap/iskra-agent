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
import os
import re
import secrets
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Optional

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


def _finish(rid: str, rec: dict, fields: dict, edit, *, text: Optional[str], reason: str) -> str:
    now = time.time()
    fields["state"] = "done"
    fields["finish_reason"] = reason
    fields["finished_at"] = now
    fields["updated_at"] = now
    if text is not None and text != rec.get("last_text"):
        _apply_edit(rec, edit, text, fields)
    update(rid, **fields)
    return "done"


def tick(rec: dict, edit: Callable[[dict, str], dict]) -> str:
    """Advance one active record a single tick.

    Returns "edited" (message text changed), "idle" (no change), "error" (this tick
    failed, will retry) or "done" (state finished: stop_when, max_ticks, or error cap).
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
                return _finish(rid, rec, fields, edit, text=stop_text, reason="error")
            update(rid, **fields)
            return "error"

    changed = False
    if out:
        text = render(str(rec.get("text") or ""), out)
        if text and text != rec.get("last_text"):
            changed = _apply_edit(rec, edit, text, fields)
            if not changed and fields.get("error_streak", 0) >= MAX_ERROR_STREAK:
                return _finish(rid, rec, fields, edit, text=None, reason="error")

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
                reason="stop_when",
            )

    max_ticks = int(rec.get("max_ticks") or 0)
    if max_ticks and fields["ticks"] >= max_ticks:
        return _finish(rid, rec, fields, edit, text=None, reason="max_ticks")

    update(rid, **fields)
    return "edited" if changed else "idle"
