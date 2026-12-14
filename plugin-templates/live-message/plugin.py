"""live-message — one message per long-running thing, refreshed in place.

The `live_message` tool posts a message in the current chat and keeps editing THAT
message as the state changes, so a long install (or a build, a transfer, a queue
position, a countdown, a counter) shows live progress without spamming the chat:

    live_message(action="create", text="Installing… {output}",
                 command="tail -1 /tmp/install.log",
                 every="5s", stop_when="test ! -e /tmp/install.lock",
                 final_text="Installed ✓")

Every `every` seconds a ticker thread runs `command`, and edits the message with its
stdout (`{output}` in `text` is the hole it fills; without the hole the text becomes
the output). `stop_when` is a shell test: when it exits 0 the live message finishes
and `final_text` (or the last text) is the final edit. `max_ticks` caps the refreshes.
`action="update"` edits now (manual messages need no command), `finish` stops with a
final edit, `cancel` stops without one, `list` shows the live ones.

The ticker is a daemon thread of the process that loaded the plugin (the gateway).
Each tick re-resolves the adapter from the stored session key through
gateway.plugin_messages, so a gateway restart resumes active live messages, and an
edit the platform refuses falls back to the same fresh-message path plugin status
messages use.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import rules, store

PLUGIN_ID = "live-message"
_log = logging.getLogger("plugins.live_message")

SCHEMA = {
    "name": "live_message",
    "description": (
        "A message that updates itself in place while work runs: install/build progress, transfers, "
        "queues, countdowns, counters, any value that changes. action=create posts `text` in this "
        "chat now and starts a refresher that every `every` seconds runs `command` (shell) and edits "
        "the same message with its stdout; put {output} in `text` for a template (e.g. 'Installing… "
        "{output}'), otherwise the message text becomes the output. `stop_when` is a shell test (exit "
        "0 = done) that ends it and edits `final_text` (or the last text); `max_ticks` caps refreshes. "
        "action=update edits now (id + text; no command needed); finish stops (optional final text); "
        "cancel stops silently; list shows live messages. Use it instead of sending many progress "
        "messages — one message, edited every tick."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["create", "update", "finish", "cancel", "list"]},
            "text": {
                "type": "string",
                "description": "create: the message (may contain {output}); update: new text; finish: final text",
            },
            "command": {
                "type": "string",
                "description": "Shell command run each tick; its stdout (trimmed) is the new message text",
            },
            "every": {
                "type": "string",
                "description": "Tick interval in seconds ('10', '10s') or minutes ('2m'). Default 10s, min 2s",
            },
            "stop_when": {
                "type": "string",
                "description": "Shell test run each tick; when it exits 0 the live message finishes",
            },
            "final_text": {
                "type": "string",
                "description": "Text edited in when stop_when fires ({output} allowed). Default: last text",
            },
            "max_ticks": {
                "type": "integer",
                "description": "Stop after this many refreshes (default 300, 0 = no cap)",
            },
            "timeout": {
                "type": "integer",
                "description": "Per-command timeout in seconds (default 20, max 120)",
            },
            "id": {"type": "string", "description": "Live message id (update/finish/cancel); default: latest here"},
        },
        "required": ["action"],
    },
}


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


def _session_cwd(ctx: Any) -> Optional[str]:
    try:
        cwd = ctx.session_cwd()
        return str(cwd) if cwd else None
    except Exception:
        return None


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra}, ensure_ascii=False)


def _gateway():
    """(runner, loop) of the live gateway in this process, or (None, None)."""
    try:
        from iskra_cli.plugin_messages import _gateway_loop

        return _gateway_loop()
    except Exception:
        return None, None


# --- edit path -------------------------------------------------------------------


def _resolve_target(runner: Any, home: Path, rec: dict):
    """The PostTarget for a record: re-resolved from the stored session key, else rebuilt."""
    from gateway import plugin_messages

    session_key = str(rec.get("session_key") or "")
    if session_key:
        try:
            target, _refusal = plugin_messages.resolve(
                runner, session_key=session_key, route=None, plugin_home=home, plugin_id=PLUGIN_ID
            )
        except Exception:
            _log.debug("live_message: resolve failed for %s", rec.get("id"), exc_info=True)
            target = None
        if target is not None:
            return target

    platform = str(rec.get("platform") or "")
    chat_id = str(rec.get("chat_id") or "")
    if not (platform and chat_id):
        return None
    adapter = None
    try:
        from gateway.config import Platform
        from gateway.session import SessionSource

        source = SessionSource(
            platform=Platform(platform),
            chat_id=chat_id,
            thread_id=(str(rec["thread_id"]) if rec.get("thread_id") else None),
        )
        adapter = runner._delivery_adapter_for(source)
    except Exception:
        _log.debug("live_message: adapter rebuild failed for %s", rec.get("id"), exc_info=True)
    if adapter is None:
        return None
    return plugin_messages.PostTarget(platform=platform, chat_id=chat_id, adapter=adapter)


def _edit_message(home: Path, rec: dict, text: str) -> dict:
    """Edit the record's message in place on the gateway loop. Never raises."""
    runner, loop = _gateway()
    if loop is None or runner is None:
        return {"ok": False, "error": "gateway_unavailable"}
    target = _resolve_target(runner, home, rec)
    if target is None:
        return {"ok": False, "error": "adapter_unavailable"}
    from gateway import plugin_messages

    try:
        coro = plugin_messages.edit(
            target, str(rec.get("message_id") or ""), text, plugin_id=PLUGIN_ID
        )
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result(timeout=40)
    except Exception as exc:  # the ticker gets a result, never a raise
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


def _edit_fn(home: Path):
    def edit(rec: dict, text: str) -> dict:
        return _edit_message(home, rec, text)

    return edit


# --- ticker ----------------------------------------------------------------------


_state_lock = threading.Lock()
_state: dict[str, Any] = {"thread": None, "stop": None}


def _ensure_ticker(home: Path) -> None:
    with _state_lock:
        thread = _state.get("thread")
        if thread is not None and thread.is_alive():
            return
        stop = threading.Event()
        thread = threading.Thread(
            target=_ticker_loop, args=(home, stop), name="live-message-ticker", daemon=True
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
    import fcntl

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
    import fcntl

    with contextlib.suppress(Exception):
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    with contextlib.suppress(Exception):
        handle.close()


def _ticker_loop(home: Path, stop_event: threading.Event) -> None:
    """Refresh due live messages; idles until a gateway loop exists and this process owns the
    ticker lease. Re-checks both, so a surviving process takes over after the owner exits."""
    edit = _edit_fn(home)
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
                            store.tick(rec, edit)
                        except Exception:
                            _log.warning(
                                "live_message: tick failed for %s", rec.get("id"), exc_info=True
                            )
                        delay = 0.25
                except Exception:
                    _log.warning("live_message: ticker loop error", exc_info=True)
                stop_event.wait(delay)
        finally:
            _release_tick_lease(lease)


# --- record lookup ---------------------------------------------------------------


def _here_matches(rec: dict) -> bool:
    """Is this record one of *this* conversation's? Session key wins; otherwise the chat +
    thread address (two topics in one Telegram group are different conversations)."""
    session_key = _session_env("ISKRA_SESSION_KEY")
    if session_key and rec.get("session_key"):
        return rec.get("session_key") == session_key
    chat_id = _session_env("ISKRA_SESSION_CHAT_ID")
    platform = _session_env("ISKRA_SESSION_PLATFORM")
    thread_id = _session_env("ISKRA_SESSION_THREAD_ID")
    return bool(chat_id) and str(rec.get("chat_id") or "") == str(chat_id) and (
        not platform or str(rec.get("platform") or "") == platform
    ) and str(rec.get("thread_id") or "") == str(thread_id or "")


def _pick(args: dict) -> Optional[dict]:
    rid = str(args.get("id") or "").strip()
    if rid:
        rec = store.get(rid)
        if rec is None:
            matches = [m for m in store.list_all() if str(m.get("id", "")).startswith(rid)]
            if len(matches) == 1:
                rec = matches[0]
        return rec
    recs = [m for m in store.list_all() if m.get("state") == "active" and _here_matches(m)]
    recs.sort(key=lambda r: float(r.get("created_at") or 0.0), reverse=True)
    return recs[0] if recs else None


def _row(rec: dict, *, full: bool = False) -> dict:
    row = {
        "id": rec.get("id"),
        "state": rec.get("state"),
        "every": rec.get("every"),
        "ticks": rec.get("ticks", 0),
        "max_ticks": rec.get("max_ticks"),
        "message_id": rec.get("message_id"),
        "last_text": str(rec.get("last_text") or "")[: (400 if full else 120)],
        "command": str(rec.get("command") or "")[: (200 if full else 80)] or None,
        "stop_when": str(rec.get("stop_when") or "")[:120] or None,
        "last_error": rec.get("last_error"),
        "finish_reason": rec.get("finish_reason"),
    }
    return row


# --- tool actions ----------------------------------------------------------------


def _create(ctx: Any, args: dict) -> str:
    template = str(args.get("text") or "").strip()
    if not template:
        return _err("text is required: the message to post (may contain {output})")
    try:
        every = store.parse_every(args.get("every"))
    except ValueError as exc:
        return _err(str(exc))
    timeout = store.parse_timeout(args.get("timeout"))
    command = str(args.get("command") or "").strip()
    stop_when = str(args.get("stop_when") or "").strip()
    final_text = str(args.get("final_text") or "").strip()
    try:
        max_ticks = int(args.get("max_ticks") or 0) or store.DEFAULT_MAX_TICKS
    except (TypeError, ValueError):
        max_ticks = store.DEFAULT_MAX_TICKS

    initial = store.initial_text(template)
    handle = ctx.post_message(initial)
    if not handle.ok:
        detail = f" ({handle.error})" if getattr(handle, "error", None) else ""
        return _err(
            "could not post the message" + detail,
            hint="live_message needs a live gateway conversation (a messaging chat); "
                 "in a local CLI session the message cannot be edited later",
        )
    now = time.time()
    record = {
        "id": "",
        "state": "active",
        "created_at": now,
        "updated_at": now,
        "platform": _session_env("ISKRA_SESSION_PLATFORM"),
        "chat_id": _session_env("ISKRA_SESSION_CHAT_ID"),
        "thread_id": _session_env("ISKRA_SESSION_THREAD_ID") or None,
        "session_key": _session_env("ISKRA_SESSION_KEY"),
        "message_id": str(handle.message_id or ""),
        "text": template,
        "command": command or None,
        "every": every,
        "timeout": timeout,
        "stop_when": stop_when or None,
        "final_text": final_text or None,
        "max_ticks": max_ticks,
        "ticks": 0,
        "last_text": initial,
        "last_error": None,
        "error_streak": 0,
        "next_run_at": now + every,
        "last_run_at": None,
        "cwd": _session_cwd(ctx),
        "finish_reason": None,
        "finished_at": None,
    }
    record = store.add(record)
    _ensure_ticker(_profile_home())
    return json.dumps(
        {
            "ok": True,
            "id": record["id"],
            "message_id": record["message_id"],
            "every": every,
            "refreshing": bool(command),
            "note": (
                "same message refreshes every tick; no further messages are sent"
                if command
                else "no command given: push text with live_message(action='update', id=...)"
            ),
        },
        ensure_ascii=False,
    )


def _update(args: dict) -> str:
    rec = _pick(args)
    if rec is None:
        return _err("no such live message; pass id (from create/list)")
    text = str(args.get("text") or "").strip()
    if not text:
        return _err("text is required")
    res = _edit_message(_profile_home(), rec, text)
    if not res.get("ok"):
        return _err(str(res.get("error") or "edit failed"), id=rec.get("id"))
    fields: dict[str, Any] = {
        "last_text": text,
        "last_error": None,
        "error_streak": 0,
        "updated_at": time.time(),
    }
    if res.get("message_id"):
        fields["message_id"] = str(res["message_id"])
    store.update(rec["id"], **fields)
    return json.dumps(
        {"ok": True, "id": rec["id"], "message_id": fields.get("message_id", rec.get("message_id")),
         "edited": bool(res.get("edited", True))},
        ensure_ascii=False,
    )


def _finish_action(args: dict) -> str:
    rec = _pick(args)
    if rec is None:
        return _err("no such live message; pass id (from create/list)")
    now = time.time()
    fields: dict[str, Any] = {
        "state": "done",
        "finish_reason": "manual",
        "finished_at": now,
        "updated_at": now,
    }
    text = str(args.get("text") or "").strip()
    edited = None
    if text and text != rec.get("last_text"):
        res = _edit_message(_profile_home(), rec, text)
        edited = bool(res.get("ok"))
        if res.get("ok"):
            fields["last_text"] = text
            fields["last_error"] = None
            fields["error_streak"] = 0
            if res.get("message_id"):
                fields["message_id"] = str(res["message_id"])
        else:
            fields["last_error"] = str(res.get("error") or "edit failed")[:300]
    store.update(rec["id"], **fields)
    return json.dumps({"ok": True, "id": rec["id"], "state": "done", "edited": edited}, ensure_ascii=False)


def _cancel(args: dict) -> str:
    rec = _pick(args)
    if rec is None:
        return _err("no such live message; pass id (from create/list)")
    now = time.time()
    store.update(
        rec["id"], state="cancelled", finish_reason="cancel", finished_at=now, updated_at=now
    )
    return json.dumps({"ok": True, "id": rec["id"], "state": "cancelled"}, ensure_ascii=False)


def _list(args: dict) -> str:
    recs = store.list_all()
    here = [r for r in recs if _here_matches(r)]
    rows = here or recs
    rows.sort(key=lambda r: (r.get("state") == "active", float(r.get("created_at") or 0.0)), reverse=True)
    return json.dumps(
        {"ok": True, "count": len(rows), "messages": [_row(r) for r in rows[:20]]},
        ensure_ascii=False,
    )


def handle_tool(ctx: Any, args: Optional[dict]) -> str:
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "").strip().lower()
    try:
        if action == "create":
            return _create(ctx, args)
        if action == "update":
            return _update(args)
        if action == "finish":
            return _finish_action(args)
        if action == "cancel":
            return _cancel(args)
        if action == "list":
            return _list(args)
        return _err(f"unknown action {action!r}; use create/update/finish/cancel/list")
    except Exception as exc:  # never break the turn over a live-message fault
        _log.warning("live_message action=%s failed: %s", action, exc, exc_info=True)
        return _err(f"{type(exc).__name__}: {exc}")


# --- /live command ---------------------------------------------------------------


def live_command(raw_args: str = "") -> str:
    parts = (raw_args or "").split()
    if not parts or parts[0] in ("list", "ls"):
        recs = [r for r in store.active() if _here_matches(r)] or store.active()
        if not recs:
            return "no live messages"
        lines = []
        for rec in recs[:15]:
            text = str(rec.get("last_text") or "").replace("\n", " ")[:70]
            lines.append(f"{rec['id']}  every {rec.get('every'):g}s  ticks {rec.get('ticks', 0)}  {text}")
        return "\n".join(lines)
    if parts[0] in ("stop", "cancel") and len(parts) > 1:
        rec = store.get(parts[1])
        if rec is None:
            return f"live message {parts[1]}: not found"
        now = time.time()
        store.update(rec["id"], state="cancelled", finish_reason="cancel", finished_at=now, updated_at=now)
        return f"live message {rec['id']} stopped"
    return "usage: /live [list | stop <id>]"


# --- watchdog hooks (layer 3) ----------------------------------------------------
#
# pre_tool_call      — a recognisably long-running terminal command is blocked ONCE per
#                      session (TTL grant) with instructions to create a live_message.
# transform_tool_result — a result that shows progress symbols (%, x/y, bars) or ran long
#                      gets a one-line live_message hint appended.

_GATE_GRANT_TTL = 900.0
_NUDGE_INTERVAL = 120.0
_LONG_DURATION_MS = 20_000

_gate_grants: dict[str, float] = {}
_last_nudge: dict[str, float] = {}


def _is_messaging() -> bool:
    platform = _session_env("ISKRA_SESSION_PLATFORM").strip().lower()
    return bool(platform) and platform != "local"


def _has_active_live() -> bool:
    try:
        return any(_here_matches(rec) for rec in store.active())
    except Exception:
        return False


def _hook_session(**kwargs: Any) -> str:
    return str(_session_env("ISKRA_SESSION_KEY") or kwargs.get("session_id") or
               kwargs.get("conversation_id") or "")


def make_long_command_gate(ctx: Any):
    def gate(tool_name: str = "", args: Optional[dict] = None, session_id: str = "", **_kw: Any):
        try:
            if not ctx.get_config("gate", True):
                return None
            name = str(tool_name or "").rsplit(".", 1)[-1]
            if name not in ("terminal", "execute_code"):
                return None
            if not _is_messaging():
                return None
            args = args if isinstance(args, dict) else {}
            command = str(args.get("command") if name == "terminal" else args.get("code") or "")
            if not command:
                return None
            reason = rules.long_command_reason(command)
            if not reason or _has_active_live():
                return None
            sid = _hook_session(session_id=session_id)
            now = time.time()
            if _gate_grants.get(sid, 0.0) > now:
                return None  # the one retry after the block (and its burst) passes
            _gate_grants[sid] = now + _GATE_GRANT_TTL
            if len(_gate_grants) > 200:
                _gate_grants.clear()
                _gate_grants[sid] = now + _GATE_GRANT_TTL
            _log.info("live_message gate: blocked %s (%s) session=%s", name, reason, sid[:60])
            return {"action": "block", "message": rules.gate_message(reason, command)}
        except Exception:
            _log.warning("live_message gate error", exc_info=True)
            return None

    return gate


def make_progress_nudge(ctx: Any):
    def nudge(tool_name: str = "", args: Optional[dict] = None, result: Any = None,
              duration_ms: Any = 0, session_id: str = "", **_kw: Any):
        try:
            if not ctx.get_config("nudge", True):
                return None
            name = str(tool_name or "").rsplit(".", 1)[-1]
            if name not in ("terminal", "execute_code"):
                return None
            if not _is_messaging():
                return None
            text = result if isinstance(result, str) else ("" if result is None else str(result))
            symbol = rules.progress_symbol(text)
            try:
                duration = int(duration_ms or 0)
            except (TypeError, ValueError):
                duration = 0
            if not symbol and duration < _LONG_DURATION_MS:
                return None
            if _has_active_live():
                return None
            sid = _hook_session(session_id=session_id)
            now = time.time()
            if now - _last_nudge.get(sid, 0.0) < _NUDGE_INTERVAL:
                return None
            _last_nudge[sid] = now
            return text + rules.nudge_message(symbol, duration)
        except Exception:
            _log.warning("live_message nudge error", exc_info=True)
            return None

    return nudge


# --- registration ----------------------------------------------------------------


def register(ctx) -> None:
    ctx.register_tool(
        "live_message",
        "live_message",
        SCHEMA,
        lambda args=None, **kw: handle_tool(ctx, args if isinstance(args, dict) else {}),
        description=SCHEMA["description"],
        emoji="\U0001F504",
    )
    ctx.register_command(
        "live",
        live_command,
        description="Live-updating messages: list active ones or stop one",
        args_hint="[list | stop <id>]",
    )
    ctx.on_unload(_stop_ticker)
    _ensure_ticker(_profile_home())
    ctx.register_hook("pre_tool_call", make_long_command_gate(ctx))
    ctx.register_hook("transform_tool_result", make_progress_nudge(ctx))
