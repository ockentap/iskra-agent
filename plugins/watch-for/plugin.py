"""watch-for — arm a watcher so the conversation wakes itself when the user's hand-off is done.

The agent calls ``watch_for(what=..., check=..., next=...)`` whenever it ends a
turn waiting on the user to do something a shell check can observe (tap Allow on
an ADB dialog, power a box on, connect to Wi-Fi, install an APK). A per-profile
ticker thread polls ``check`` every ``every`` seconds; the moment it exits 0 the
plugin injects an auto-wake turn into the SAME conversation (PluginContext.
inject_message), so the agent continues on its own instead of the user typing
"okay it's done". ``timeout`` (default 2h) fires a "still not done" wake.

The ticker is a daemon thread of the process that loaded the plugin (the
gateway); a flock lease keeps it to one ticker per profile across processes, and
the store survives a gateway restart.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import shlex
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import store

PLUGIN_ID = "watch-for"
_log = logging.getLogger("plugins.watch_for")

SCHEMA = {
    "name": "watch_for",
    "description": (
        "Arm a watcher on something the USER is doing, so this conversation wakes ITSELF when it is "
        "done — you do not have to end a turn with 'tell me when it's done' or wait for the user to "
        "say 'okay done'. Give `what` (what the user is doing / what you wait for), `check` (a "
        "non-destructive shell command that exits 0 the moment it is done; non-zero = not yet) and "
        "`next` (what to do when it fires). A ticker runs `check` every `every` seconds; on exit 0 "
        "it injects an auto-wake turn into THIS conversation carrying `what`, the check output and "
        "`next`. Use it whenever you hand a step to the user and the completion is observable from "
        "here (device shows up, ADB goes from unauthorized to device, file exists, service up, IP "
        "assigned). `timeout` (default 2h; 0 = none) fires a 'still not done' wake. action=list "
        "shows armed watchers here; action=cancel with id stops one (do that when the plan changes "
        "or the user reports it done himself)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["set", "list", "cancel"],
                       "description": "set (default when check is given), list, or cancel (with id)"},
            "what": {"type": "string",
                     "description": "What the user is doing / what you are waiting for, e.g. 'User taps "
                                    "Allow on the TV ADB dialog'"},
            "check": {"type": "string",
                      "description": "Shell command; exit 0 = done, anything else = not yet. Keep it quick "
                                     "and side-effect-free (a probe, not an action)."},
            "next": {"type": "string",
                     "description": "What to do when the watcher fires — the wake turn carries this text"},
            "every": {"type": "string",
                      "description": "Check interval: '15s', '30s', '2m' (default 15s, min 5s)"},
            "timeout": {"type": "string",
                        "description": "Give up (with a 'still not done' wake) after: '30m', '2h', '1h30m'; "
                                       "0 = never (default 2h)"},
            "id": {"type": "string", "description": "Watcher id (cancel; list shows armed ids here)"},
        },
        "required": [],
    },
}


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra}, ensure_ascii=False)


# --- session helpers -------------------------------------------------------------


def _session_env(name: str, default: str = "") -> str:
    """Session var by legacy name (gateway binds ContextVars; CLI/cron may use env)."""
    try:
        from gateway.session_context import get_session_env

        return get_session_env(name, default) or default
    except Exception:
        return os.environ.get(name, default) or default


def _profile_home() -> Path:
    return store.profile_dir()


def _bind_profile_dir(ctx: Any) -> None:
    """Point the store at this plugin instance's profile home.

    Bundled plugins live in the repo (plugins/watch-for/), so store.profile_dir()'s
    parents[2] fallback would be the repo, not the profile. The manager's home_path is
    the profile this instance was loaded for (each profile gets its own module).
    """
    try:
        home = getattr(getattr(ctx, "_manager", None), "home_path", None)
        if home:
            store.set_profile_dir(home)
    except Exception:
        _log.warning("watch_for: could not bind the profile home", exc_info=True)


def _session_cwd(ctx: Any) -> Optional[str]:
    try:
        cwd = ctx.session_cwd()
        return str(cwd) if cwd else None
    except Exception:
        return None


def _gateway():
    """(runner, loop) of the live gateway in this process, or (None, None)."""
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
            target=_ticker_loop, args=(ctx, home, stop), name="watch-for-ticker", daemon=True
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
    """Hold the profile's ticker lease (flock) or None: one ticker ticks a profile, even when
    several processes loaded the plugin. The kernel drops the lock if the owner dies."""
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
    import contextlib

    with contextlib.suppress(Exception):
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    with contextlib.suppress(Exception):
        handle.close()


def _ticker_loop(ctx: Any, home: Path, stop_event: threading.Event) -> None:
    """Run due checks; idles until a gateway loop exists and this process owns the lease.
    Re-checks both, so a surviving process takes over after the owner exits."""
    wake = _wake_fn(ctx)
    while not stop_event.is_set():
        if _gateway()[1] is None:  # no live gateway in this process: never hold the lease idly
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
                    due = [r for r in store.active() if float(r.get("next_run_at") or 0.0) <= now]
                    for rec in sorted(due, key=lambda r: float(r.get("next_run_at") or 0.0))[:20]:
                        if stop_event.is_set():
                            break
                        try:
                            store.tick(rec, wake)
                        except Exception:
                            _log.warning("watch_for: tick failed for %s", rec.get("id"), exc_info=True)
                        delay = 0.25
                except Exception:
                    _log.warning("watch_for: ticker loop error", exc_info=True)
                stop_event.wait(delay)
        finally:
            _release_tick_lease(lease)


# --- wake --------------------------------------------------------------------------


def _wake_fn(ctx: Any):
    def wake(rec: dict, reason: str, output: str) -> tuple[bool, Optional[str]]:
        text = store.build_wake_text(rec, reason, output)
        key = str(rec.get("session_key") or "")
        if key:
            try:
                if ctx.inject_message(text, session_key=key):
                    return True, None
            except Exception as exc:
                _log.warning("watch_for: session inject failed for %s: %s", rec.get("id"), exc)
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
                _log.warning("watch_for: origin inject failed for %s: %s", rec.get("id"), exc)
        return False, "wake not accepted (session key and origin both refused)"

    return wake


# --- record lookup -----------------------------------------------------------------


def _here_matches(rec: dict) -> bool:
    """Is this record one of *this* conversation's? Session key first; otherwise chat + thread."""
    session_key = _session_env("ISKRA_SESSION_KEY")
    if session_key and rec.get("session_key"):
        return rec.get("session_key") == session_key
    chat_id = _session_env("ISKRA_SESSION_CHAT_ID")
    platform = _session_env("ISKRA_SESSION_PLATFORM")
    thread_id = _session_env("ISKRA_SESSION_THREAD_ID")
    return bool(chat_id) and str(rec.get("chat_id") or "") == str(chat_id) and (
        not platform or str(rec.get("platform") or "") == platform
    ) and str(rec.get("thread_id") or "") == str(thread_id or "")


def _find(rid: str) -> Optional[dict]:
    rid = str(rid or "").strip()
    if not rid:
        return None
    rec = store.get(rid)
    if rec is not None:
        return rec
    matches = [m for m in store.list_all() if str(m.get("id", "")).startswith(rid)]
    return matches[0] if len(matches) == 1 else None


def _row(rec: dict, *, full: bool = False) -> dict:
    row: dict[str, Any] = {
        "id": rec.get("id"),
        "state": rec.get("state"),
        "what": rec.get("what"),
        "check": rec.get("check"),
        "every": rec.get("every"),
        "timeout": rec.get("timeout"),
        "checks": rec.get("checks", 0),
    }
    if rec.get("state") == "armed":
        row["next_check_in"] = max(0, round(float(rec.get("next_run_at") or 0) - time.time()))
    else:
        row["reason"] = rec.get("fire_reason")
        row["wake_ok"] = rec.get("wake_ok")
    if full:
        for k in ("next", "created_at", "fired_at", "last_check_rc", "last_output", "last_error",
                  "wake_error"):
            if rec.get(k) is not None:
                row[k] = rec[k]
    return row


# --- tool ----------------------------------------------------------------------


def _set(ctx: Any, args: dict) -> str:
    what = str(args.get("what") or "").strip()
    check = str(args.get("check") or "").strip()
    if not what:
        return _err("what is required — state what the user is doing / what you are waiting for")
    if not check:
        return _err("check is required — a shell command that exits 0 when it is done (non-zero = not yet)")
    try:
        every = store.parse_every(args.get("every"))
    except ValueError as exc:
        return _err(str(exc))
    try:
        timeout = store.parse_timeout(args.get("timeout"))
    except ValueError as exc:
        return _err(str(exc))
    nxt = str(args.get("next") or "").strip() or "Continue the task in this conversation using the result of the check."
    for existing in store.active():
        if _here_matches(existing) and existing.get("check") == check:
            return json.dumps({"ok": True, "id": existing["id"], "state": "armed", "duplicate": True,
                               "note": "already armed in this conversation for the same check"},
                              ensure_ascii=False)
    now = time.time()
    saved = store.add({
        "state": "armed",
        "what": what,
        "check": check,
        "next": nxt,
        "every": every,
        "timeout": timeout,
        "created_at": now,
        "updated_at": now,
        "next_run_at": now + every,
        "checks": 0,
        "session_key": _session_env("ISKRA_SESSION_KEY"),
        "platform": _session_env("ISKRA_SESSION_PLATFORM"),
        "chat_id": _session_env("ISKRA_SESSION_CHAT_ID"),
        "thread_id": _session_env("ISKRA_SESSION_THREAD_ID"),
        "chat_type": _session_env("ISKRA_SESSION_CHAT_TYPE"),
        "cwd": _session_cwd(ctx),
    })
    _ensure_ticker(ctx, _profile_home())
    return json.dumps({
        "ok": True,
        "id": saved["id"],
        "state": "armed",
        "what": what,
        "every": every,
        "timeout": timeout,
        "note": ("The conversation wakes itself when check exits 0"
                 + (" (or when the timeout passes)." if timeout else ".")
                 + f" Cancel with watch_for(action='cancel', id='{saved['id']}') if the plan changes."),
    }, ensure_ascii=False)


def _list(ctx: Any, args: dict) -> str:
    rid = str(args.get("id") or "").strip()
    if rid:
        rec = _find(rid)
        if rec is None:
            return _err(f"no watcher {rid!r}")
        return json.dumps({"ok": True, "watcher": _row(rec, full=True)}, ensure_ascii=False)
    all_recs = store.list_all()
    mine = [r for r in all_recs if _here_matches(r)]
    armed = sorted((r for r in mine if r.get("state") == "armed"),
                   key=lambda r: float(r.get("created_at") or 0.0))
    finished = sorted((r for r in mine if r.get("state") != "armed"),
                      key=lambda r: float(r.get("finished_at") or 0.0), reverse=True)[:5]
    return json.dumps({"ok": True, "armed": [_row(r) for r in armed],
                       "recent": [_row(r) for r in finished]}, ensure_ascii=False)


def _cancel(ctx: Any, args: dict) -> str:
    rid = str(args.get("id") or "").strip()
    if not rid:
        return _err("id is required (watch_for(action='list') shows armed ids here)")
    rec = _find(rid)
    if rec is None:
        return _err(f"no watcher {rid!r}")
    if rec.get("state") != "armed":
        return _err(f"watcher {rec['id']} is already {rec.get('state')}")
    out = store.cancel(rec["id"])
    return json.dumps({"ok": True, "id": rec["id"], "state": (out or {}).get("state", "cancelled")},
                      ensure_ascii=False)


def handle_tool(ctx: Any, args: Optional[dict] = None) -> str:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "").strip().lower()
    if not action:
        action = "set" if str(args.get("check") or "").strip() else "list"
    try:
        if action in ("set", "arm", "add"):
            return _set(ctx, args)
        if action in ("list", "ls"):
            return _list(ctx, args)
        if action in ("cancel", "stop", "rm"):
            return _cancel(ctx, args)
        return _err(f"unknown action {action!r} (use set, list or cancel)")
    except Exception as exc:  # never let a store fault escape the tool
        _log.warning("watch_for tool failed: %s", exc, exc_info=True)
        return _err(f"{type(exc).__name__}: {exc}")


def watch_command(raw_args: str = "") -> str:
    """The /watch slash command: list armed watchers or cancel one."""
    try:
        parts = shlex.split(raw_args or "")
        sub = parts[0].lower() if parts else "list"
        if sub in ("cancel", "stop", "rm") and len(parts) >= 2:
            rec = _find(parts[1])
            if rec is None:
                return f"no watcher {parts[1]!r}"
            if rec.get("state") != "armed":
                return f"{rec['id']} is already {rec.get('state')}"
            store.cancel(rec["id"])
            return f"cancelled {rec['id']} — {rec.get('what')}"
        armed = [r for r in store.active()]
        if not armed:
            return "no armed watchers"
        lines = ["armed watchers:"]
        for r in armed[:20]:
            lines.append(f"{r['id']} · {r.get('what')} · every {r.get('every'):g}s · checks {r.get('checks', 0)}")
        return "\n".join(lines)
    except Exception as exc:
        return f"watch failed: {exc}"


# --- rule injection ----------------------------------------------------------------


WAIT_RULE = (
    "[watch_for] WAIT RULE: when you end a turn waiting on the user to do something a shell check can see "
    "(device appears, ADB authorized, file exists, service up, IP assigned), call watch_for(what=..., "
    "check='<command, exit 0 = done>', next='<what you do when it fires>') instead of asking them to report "
    "back — the watcher wakes this conversation itself. Cancel it with watch_for(action='cancel', id=...) if "
    "the plan changes or the user says it's done."
)


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def make_rule_hook(ctx: Any):
    def hook(**_kwargs: Any):
        try:
            if _session_env("ISKRA_CRON_SESSION") == "1":
                return None  # cron runs are one-shot turns, not a conversation to wake
            lines = []
            armed = [r for r in store.active() if _here_matches(r)]
            if armed:
                bits = [f"{r['id']} «{_clip(r.get('what') or '', 48)}» (every {float(r.get('every') or 0):g}s, "
                        f"checks {r.get('checks', 0)})" for r in armed[:4]]
                lines.append("[watch_for] armed here: " + " | ".join(bits))
            if ctx.get_config("rule", True):
                lines.append(WAIT_RULE)
            return {"context": "\n".join(lines)} if lines else None
        except Exception:
            return None

    return hook


# --- registration ------------------------------------------------------------------


def register(ctx: Any) -> None:
    ctx.register_tool(
        "watch_for",
        "watch_for",
        SCHEMA,
        lambda args=None, **kw: handle_tool(ctx, args if isinstance(args, dict) else {}),
        description=SCHEMA["description"],
        emoji="\u23f1\ufe0f",
    )
    ctx.register_command(
        "watch",
        watch_command,
        description="User-hand-off watchers: list armed ones or cancel one",
        args_hint="[list | cancel <id>]",
    )
    _bind_profile_dir(ctx)
    ctx.on_unload(_stop_ticker)
    _ensure_ticker(ctx, _profile_home())
    ctx.register_hook("pre_llm_call", make_rule_hook(ctx))
