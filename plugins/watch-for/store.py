"""Persistent store + tick engine for user-hand-off watchers (watch-for plugin).

One JSON file: <profile>/watch-for/waiters.json (override WATCH_FOR_STORE; tests).
Writes take an flock on a sibling .lock and land through os.replace, so the tool
handler, the gateway's ticker thread and a CLI process never lose a record.

A record is one armed watcher:

    id            short handle ("wf_ab12cd") the tools address
    state         armed | fired | timed_out | cancelled
    what          what the user is doing / what we are waiting for (shown in the wake)
    check         shell command; exit 0 = done (any other exit = not yet)
    next          what the agent should do when it fires (the wake carries it)
    every         seconds between checks
    timeout       seconds until a "still not done" wake (0 = no timeout)
    session_key   the conversation to wake (plus platform/chat_id/thread_id/cwd)
    created_at / updated_at / next_run_at / fired_at
    checks, last_check_rc, last_output, last_error, wake_ok, wake_error, wake_attempts
"""

from __future__ import annotations

import contextlib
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
DEFAULT_EVERY = 15.0
MIN_EVERY = 5.0
MAX_EVERY = 3600.0
DEFAULT_TIMEOUT = 2 * 3600.0
MAX_TIMEOUT = 7 * 24 * 3600.0
CHECK_TIMEOUT = 30.0
MAX_WAKE_ATTEMPTS = 10
RETAIN_FINISHED = 40
OUTPUT_MAX = 1200
ERROR_MAX = 300


# --- paths ---------------------------------------------------------------------


# The profile this plugin instance serves. A bundled plugin (in-tree plugins/watch-for/)
# cannot derive the profile from __file__ (that is the repo, not the profile), so
# register(ctx) binds it from the plugin manager's home; user-dir copies fall back to
# parents[2].
_PROFILE_DIR: Optional[Path] = None


def set_profile_dir(path: Any) -> None:
    global _PROFILE_DIR
    _PROFILE_DIR = Path(path).expanduser() if path else None


def profile_dir() -> Path:
    env = os.environ.get("WATCH_FOR_PROFILE_DIR")
    if env:
        return Path(env)
    if _PROFILE_DIR is not None:
        return _PROFILE_DIR
    return Path(__file__).resolve().parents[2]


def store_path() -> Path:
    env = os.environ.get("WATCH_FOR_STORE")
    if env:
        return Path(env)
    return profile_dir() / "watch-for" / "waiters.json"


@contextmanager
def locked():
    import fcntl  # POSIX-only file lock; imported here so the module still imports on Windows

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
    return {"version": VERSION, "waiters": {}}


def _load_unlocked() -> dict:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("waiters"), dict):
        return _empty()
    return data


def _save_unlocked(data: dict) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".wf-", suffix=".tmp")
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
    waiters = data["waiters"]
    finished = sorted(
        ((w.get("finished_at") or w.get("updated_at") or 0.0, key)
         for key, w in waiters.items() if w.get("state") != "armed")
    )
    excess = len(finished) - RETAIN_FINISHED
    for _, key in finished[: max(0, excess)]:
        waiters.pop(key, None)


def new_id() -> str:
    return "wf_" + secrets.token_hex(3)


def list_all() -> list[dict]:
    with locked():
        return [dict(w) for w in _load_unlocked()["waiters"].values()]


def active() -> list[dict]:
    return [w for w in list_all() if w.get("state") == "armed"]


def get(rid: str) -> Optional[dict]:
    if not rid:
        return None
    with locked():
        rec = _load_unlocked()["waiters"].get(str(rid))
        return dict(rec) if rec is not None else None


def add(record: dict) -> dict:
    with locked():
        data = _load_unlocked()
        waiters = data["waiters"]
        rid = str(record.get("id") or "")
        while not rid or rid in waiters:
            rid = new_id()
        record["id"] = rid
        waiters[rid] = dict(record)
        _prune_unlocked(data)
        _save_unlocked(data)
    return dict(record)


def update(rid: str, **fields: Any) -> Optional[dict]:
    with locked():
        data = _load_unlocked()
        rec = data["waiters"].get(str(rid))
        if rec is None:
            return None
        rec.update(fields)
        _save_unlocked(data)
        return dict(rec)


def cancel(rid: str) -> Optional[dict]:
    rec = get(rid)
    if rec is None or rec.get("state") != "armed":
        return None
    now = time.time()
    return update(rid, state="cancelled", fire_reason="cancelled", finished_at=now,
                  fired_at=now, updated_at=now)


# --- parsing -------------------------------------------------------------------


_EVERY_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds|m|min|mins|minutes|h|hr|hrs|hours?)?\s*$", re.IGNORECASE
)
_DUR_PART_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)", re.IGNORECASE
)


def _unit_seconds(unit: str) -> float:
    u = unit.lower()
    if u.startswith("h"):
        return 3600.0
    if u.startswith("m"):
        return 60.0
    return 1.0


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
            raise ValueError(f"invalid every={value!r}: use seconds ('15' or '15s'), '2m' or '1h'")
        secs = float(match.group(1)) * _unit_seconds(match.group(2) or "s")
    return max(MIN_EVERY, min(MAX_EVERY, secs))


def parse_timeout(value: Any) -> float:
    """Seconds from "2h", "30m", "1h30m", "90s", 90; 0 / "0" / "none" = no timeout.

    Default (missing) is DEFAULT_TIMEOUT; everything else is capped at MAX_TIMEOUT.
    """
    if value in (None, ""):
        return DEFAULT_TIMEOUT
    if isinstance(value, bool):
        raise ValueError(f"invalid timeout={value!r}")
    if isinstance(value, (int, float)):
        secs = float(value)
    else:
        text = str(value).strip().lower()
        if text in ("0", "none", "off", "never", "no"):
            return 0.0
        m = _EVERY_RE.match(text)
        if m:
            secs = float(m.group(1)) * _unit_seconds(m.group(2) or "s")
        else:
            parts = _DUR_PART_RE.findall(text)
            if not parts:
                raise ValueError(f"invalid timeout={value!r}: use '30m', '2h', '1h30m' or seconds")
            secs = sum(float(n) * _unit_seconds(u) for n, u in parts)
    if secs <= 0:
        return 0.0
    return min(MAX_TIMEOUT, secs)


# --- check runner --------------------------------------------------------------


def check_env() -> dict:
    """Environment for a check command: the gateway's env plus usual tool dirs.

    The gateway runs under systemd with a minimal PATH — adb, the profile's own
    bin dir and ~/.local/bin are usually not in it, while an agent writing the
    check naturally assumes they are.
    """
    env = dict(os.environ)
    home = str(profile_dir())
    extra = [
        os.path.join(home, "bin"),
        os.path.join(os.path.expanduser("~"), ".local", "bin"),
        os.path.join(os.environ.get("ANDROID_HOME") or os.path.expanduser("~/Android/Sdk"), "platform-tools"),
        "/usr/local/bin",
    ]
    seen = env.get("PATH", "").split(":")
    env["PATH"] = ":".join([p for p in extra if p and p not in seen] + seen)
    return env


def run_command(command: str, *, timeout: float, cwd: Optional[str]) -> tuple[int, str, str]:
    workdir = cwd if (cwd and os.path.isdir(cwd)) else None
    try:
        proc = subprocess.run(  # the check is the watcher recipe the agent itself wrote, run on its behalf
            ["bash", "-c", command],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            cwd=workdir,
            env=check_env(),
            stdin=subprocess.DEVNULL,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:g}s"
    except OSError as exc:
        return 127, "", str(exc)


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else ""


# --- wake text -----------------------------------------------------------------


def _human_timeout(seconds: float) -> str:
    if seconds <= 0:
        return "no timeout"
    if seconds % 3600 == 0:
        return f"{int(seconds // 3600)}h"
    if seconds % 60 == 0:
        return f"{int(seconds // 60)}m"
    return f"{seconds:g}s"


def build_wake_text(rec: dict, reason: str, output: str) -> str:
    """The text injected into the conversation when a watcher fires."""
    what = (rec.get("what") or "").strip() or "the thing you were waiting for"
    nxt = (rec.get("next") or "").strip()
    out = _clip(output, OUTPUT_MAX)
    lines = ["[watch_for] AUTO-WAKE — your own watcher fired; this is not a message from the user."]
    if reason == "check":
        lines.append(f"Condition met: {what}")
        tail = "check exited 0"
        if out:
            tail += f" — output: {out}"
        lines.append(tail[0].upper() + tail[1:])
        if nxt:
            lines.append(f"Next: {nxt}")
        lines.append("Continue the task now (verify first if useful). Do not ask the user to confirm it is "
                     "done — the check is the confirmation.")
    else:
        lines.append(f"Still not done after {_human_timeout(float(rec.get('timeout') or 0))}: {what}")
        detail = f"check last exited {rec.get('last_check_rc')}"
        if rec.get("last_error"):
            detail += f" ({_clip(str(rec.get('last_error')), ERROR_MAX)})"
        lines.append(detail[0].upper() + detail[1:] + ".")
        if out:
            lines.append(f"Last output: {out}")
        if nxt:
            lines.append(f"Next: {nxt}")
        lines.append("Decide now: re-arm with a better check, ask the user one concrete question, or drop it.")
    return "\n".join(lines)


# --- tick ----------------------------------------------------------------------


def tick(rec: dict, wake: Callable[[dict, str, str], tuple[bool, Optional[str]]]) -> str:
    """Advance one armed record a single check.

    Returns "fired", "timed_out", "waiting", "wake_failed" (condition met or timed
    out, but the wake turn could not be queued — it retries next tick).
    """
    rid = str(rec["id"])
    now = time.time()
    every = float(rec.get("every") or DEFAULT_EVERY)
    timeout = float(rec.get("timeout") or 0.0)
    fields: dict[str, Any] = {
        "checks": int(rec.get("checks") or 0) + 1,
        "last_check_at": now,
        "updated_at": now,
    }
    rc, stdout, stderr = run_command(str(rec.get("check") or ""), timeout=CHECK_TIMEOUT,
                                     cwd=rec.get("cwd"))
    fields["last_check_rc"] = rc
    if rc == 0:
        output = _clip(stdout, OUTPUT_MAX)
        ok, err = _safe_wake(wake, rec, "check", output)
        fields["wake_attempts"] = int(rec.get("wake_attempts") or 0) + 1
        fields["wake_ok"] = bool(ok)
        fields["wake_error"] = err
        if ok:
            fields.update({"state": "fired", "fire_reason": "check", "fired_at": now,
                           "finished_at": now, "last_output": output, "last_error": None})
            update(rid, **fields)
            return "fired"
        if fields["wake_attempts"] >= MAX_WAKE_ATTEMPTS:
            fields.update({"state": "fired", "fire_reason": "check", "fired_at": now,
                           "finished_at": now, "last_output": output})
            update(rid, **fields)
            return "fired"
        fields["next_run_at"] = now + every
        update(rid, **fields)
        return "wake_failed"

    # not done yet
    fields["last_output"] = _clip(stdout, 400)
    fields["last_error"] = _clip(_last_line(stderr), ERROR_MAX) or None
    deadline = (float(rec.get("created_at") or now) + timeout) if timeout > 0 else 0.0
    if deadline and now >= deadline:
        output = fields["last_output"] or ""
        ok, err = _safe_wake(wake, rec, "timeout", output)
        fields["wake_attempts"] = int(rec.get("wake_attempts") or 0) + 1
        fields["wake_ok"] = bool(ok)
        fields["wake_error"] = err
        if ok or fields["wake_attempts"] >= MAX_WAKE_ATTEMPTS:
            fields.update({"state": "timed_out", "fire_reason": "timeout", "fired_at": now,
                           "finished_at": now})
            update(rid, **fields)
            return "timed_out"
        fields["next_run_at"] = now + every
        update(rid, **fields)
        return "wake_failed"

    fields["next_run_at"] = now + every
    update(rid, **fields)
    return "waiting"


def _safe_wake(wake, rec: dict, reason: str, output: str) -> tuple[bool, Optional[str]]:
    try:
        ok, err = wake(rec, reason, output)
        return bool(ok), (None if ok else (err or "wake not accepted"))
    except Exception as exc:  # a wake failure must never kill the ticker
        return False, f"{type(exc).__name__}: {exc}"[:ERROR_MAX]
