"""Persistent store for work-loop open-task records.

One JSON file: <profile>/work-loop/loops.json (override WORK_LOOP_STORE; tests).
Writes take an flock on a sibling .lock and land through os.replace, so the
turn-end hook, the ticker thread and a CLI process never lose a record.

A record is one open loop the guard noticed at turn end:

    id            short handle ("wl_ab12cd"); /workloop lists and closes them
    state         armed | woke | closed | cancelled
    source        promise | snag | todo
    task          short description carried in the wake text
    session_key / platform / chat_id / thread_id / chat_type / cwd
    wakes         auto-wake turns delivered for this record
    max_auto      ceiling from the profile setting (default 2)
    created_at / updated_at / next_run_at / last_wake_at
    wake_attempts / wake_ok / wake_error   delivery retry bookkeeping
    finish_reason done | handoff | capped | cancelled | max_delivery
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

VERSION = 1
DEFAULT_MAX_AUTO = 2
MAX_AUTO_CAP = 8
RETAIN_FINISHED = 40

_PROFILE_DIR: Optional[Path] = None


def set_profile_dir(path: Any) -> None:
    global _PROFILE_DIR
    _PROFILE_DIR = Path(path).expanduser() if path else None


def profile_dir() -> Path:
    env = os.environ.get("WORK_LOOP_PROFILE_DIR")
    if env:
        return Path(env)
    if _PROFILE_DIR is not None:
        return _PROFILE_DIR
    return Path(__file__).resolve().parents[2]


def store_path() -> Path:
    env = os.environ.get("WORK_LOOP_STORE")
    if env:
        return Path(env)
    return profile_dir() / "work-loop" / "loops.json"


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
    return {"version": VERSION, "loops": {}}


def _load_unlocked() -> dict:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("loops"), dict):
        return _empty()
    return data


def _save_unlocked(data: dict) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".wl-", suffix=".tmp")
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
    loops = data["loops"]
    finished = sorted(
        (
            (r.get("finished_at") or r.get("updated_at") or 0.0, key)
            for key, r in loops.items()
            if r.get("state") not in ("armed", "woke")
        )
    )
    excess = len(finished) - RETAIN_FINISHED
    for _, key in finished[: max(0, excess)]:
        loops.pop(key, None)


def new_id() -> str:
    return "wl_" + secrets.token_hex(3)


def list_all() -> list[dict]:
    with locked():
        return [dict(r) for r in _load_unlocked()["loops"].values()]


def active() -> list[dict]:
    """Records that still own a wake or can still wake (armed/woke)."""
    return [r for r in list_all() if r.get("state") in ("armed", "woke")]


def due(now: Optional[float] = None) -> list[dict]:
    now = time.time() if now is None else now
    out = []
    for r in active():
        try:
            nxt = float(r.get("next_run_at") or 0.0)
        except (TypeError, ValueError):
            nxt = 0.0
        if nxt <= now:
            out.append(r)
    return out


def get(rid: str) -> Optional[dict]:
    if not rid:
        return None
    with locked():
        rec = _load_unlocked()["loops"].get(str(rid))
        return dict(rec) if rec is not None else None


def add(record: dict) -> dict:
    with locked():
        data = _load_unlocked()
        loops = data["loops"]
        rid = str(record.get("id") or "")
        while not rid or rid in loops:
            rid = new_id()
        record["id"] = rid
        loops[rid] = dict(record)
        _prune_unlocked(data)
        _save_unlocked(data)
    return dict(record)


def update(rid: str, **fields: Any) -> Optional[dict]:
    with locked():
        data = _load_unlocked()
        rec = data["loops"].get(str(rid))
        if rec is None:
            return None
        rec.update(fields)
        _save_unlocked(data)
        return dict(rec)


def close(rid: str, reason: str) -> Optional[dict]:
    rec = get(rid)
    if rec is None:
        return None
    if rec.get("state") not in ("armed", "woke"):
        return rec
    now = time.time()
    state = "capped" if reason == "capped" else (
        "cancelled" if reason == "cancelled" else "closed"
    )
    return update(
        rid,
        state=state,
        finish_reason=reason,
        finished_at=now,
        updated_at=now,
        next_run_at=None,
    )
