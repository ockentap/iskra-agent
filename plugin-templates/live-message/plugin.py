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
import contextvars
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
        "ONE chat message that updates itself in place while work runs — downloads/torrents, installs, "
        "builds, encodes, polls, waits/sleeps, queues, counters — instead of progress snapshots as text. "
        "action=create posts `text` in this chat and starts a BACKGROUND refresher: every `every` seconds it "
        "runs `command` (shell) and edits the same message with its stdout; put {output} in `text` where "
        "that goes (otherwise the message text becomes the output). create returns at once and the work keeps "
        "running without you: AFTER creating, END YOUR TURN — never run the long command or the wait in the "
        "foreground yourself. Pass `on_finish` (what to do when it ends, e.g. 'check which torrents are dead "
        "and ask the user whether to move the completed ones or remove the dead ones') and this conversation "
        "WAKES ITSELF with a new turn when the live message ends (stop_when matched, countdown over, tick cap, "
        "error). For downloads/torrents wake ONCE on completion (`stop_when`) — do NOT add a `check_every` "
        "polling loop; if a stall guard is needed, count out ETA+buffer with `max_ticks` for a single "
        "deadline check. For a wait/sleep use `countdown` ('90s', '5m') instead of sleep — the plugin draws the "
        "progress bar + time left itself and wakes you when it ends. `stop_when` is a shell test (exit 0 = "
        "done) that ends it and edits `final_text` (or the last text); `max_ticks` caps refreshes. "
        "action=update edits now (id + text; no command needed); finish stops without a wake (optional final "
        "text); cancel stops silently; list shows live messages. The message carries a progress bar pinned "
        "at the BOTTOM — e.g. '████████░░░░░░░░ 76% · 537M/690M · 12.3MB/s · 14s left' — built from what is "
        "known: percent, done/total size, speed and ETA parsed out of the command output ('45%', "
        "'537M/690M', '12.3MB/s', 'ETA 14s', '17s left', '690M') and from a watched `file` (+ `total`). "
        "The bubble stays the bottom-most message of the chat: when a newer message lands below it "
        "(streamed reply, working heartbeat, user message) the next tick re-posts it underneath and "
        "deletes the old one."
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
            "file": {
                "type": "string",
                "description": (
                    "Path of the file (or directory) whose growth IS the progress: the plugin stats it every "
                    "tick for size done, %, speed and ETA. Use it for a download/transfer (the file being "
                    "written) together with `total`."
                ),
            },
            "total": {
                "type": "string",
                "description": (
                    "Total size for percent/ETA: bytes or a human size ('690M', '1.4G'). With `file` it "
                    "makes the bar show done/total; with a % in the output it fills done/total in."
                ),
            },
            "every": {
                "type": "string",
                "description": "Tick interval in seconds ('10', '10s') or minutes ('2m'). Default 10s (countdown 3s), min 2s",
            },
            "stop_when": {
                "type": "string",
                "description": "Shell test run each tick; when it exits 0 the live message finishes",
            },
            "final_text": {
                "type": "string",
                "description": "Text edited in when it finishes ({output} allowed). Default: last text",
            },
            "on_finish": {
                "type": "string",
                "description": (
                    "What to do when the live message finishes — the auto-wake turn carries this text into "
                    "this conversation. Set it whenever you end your turn; without it nobody is woken."
                ),
            },
            "countdown": {
                "type": "string",
                "description": (
                    "A wait/sleep duration ('90s', '5m', '1h30m') rendered as a live progress bar with time "
                    "left. Use this instead of sleep: it ticks in the background and wakes you when done."
                ),
            },
            "check_every": {
                "type": "string",
                "description": (
                    "Optional progress check-in interval ('20m') that wakes the conversation while running. "
                    "Do NOT set it on downloads/torrents — arm stop_when on completion (plus a max_ticks "
                    "deadline) instead; periodic check-in wakes burn tokens."
                ),
            },
            "max_ticks": {
                "type": "integer",
                "description": "Stop after this many refreshes (default 300; 0 also uses 300)",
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


def _newer_message_below(target: Any, rec: dict) -> bool:
    """True when another message sits below the record's bubble.

    Adapters that track the newest message id per (chat, thread) answer this (Telegram does);
    an adapter without the probe keeps the plain edit-in-place behaviour.
    """
    probe = getattr(getattr(target, "adapter", None), "newer_message_below", None)
    if not callable(probe):
        return False
    try:
        return bool(probe(str(rec.get("chat_id") or ""), rec.get("thread_id"), rec.get("message_id")))
    except Exception:
        _log.debug("live_message: newer_message_below failed for %s", rec.get("id"), exc_info=True)
        return False


async def _move_message(target: Any, rec: dict, text: str) -> dict:
    """Re-post the bubble below the newest message of the thread, then delete the old one.

    The live message has to stay the bottom-most message of the conversation: once a reply, a
    working heartbeat or a user message landed below it, editing the old bubble would leave the
    progress up in the scrollback where nobody looks.
    """
    from gateway import plugin_messages

    result = await plugin_messages.post(target, text, plugin_id=PLUGIN_ID)
    if not (result.get("ok") and result.get("message_id")):
        return result
    old = str(rec.get("message_id") or "")
    delete = getattr(getattr(target, "adapter", None), "delete_message", None)
    if old and old != str(result["message_id"]) and callable(delete):
        try:
            await delete(str(rec.get("chat_id") or ""), old)
        except Exception:  # best-effort: a refused delete leaves an old bubble, the new one still works
            _log.debug("live_message: could not delete old bubble %s", old, exc_info=True)
    return {**result, "edited": True, "moved": True}


def _edit_message(home: Path, rec: dict, text: str) -> dict:
    """Edit the record's message in place on the gateway loop (re-posting it at the bottom when a
    newer message landed below it). Never raises."""
    runner, loop = _gateway()
    if loop is None or runner is None:
        return {"ok": False, "error": "gateway_unavailable"}
    target = _resolve_target(runner, home, rec)
    if target is None:
        return {"ok": False, "error": "adapter_unavailable"}
    from gateway import plugin_messages

    try:
        if _newer_message_below(target, rec):
            coro = _move_message(target, rec, text)
        else:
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


def _move_fn(home: Path):
    """Probe for the ticker: does this record's bubble need re-posting at the bottom of the chat?"""

    def check(rec: dict) -> bool:
        runner, _loop = _gateway()
        if runner is None:
            return False
        try:
            target = _resolve_target(runner, home, rec)
            return bool(target is not None and _newer_message_below(target, rec))
        except Exception:
            return False

    return check


# --- ticker ----------------------------------------------------------------------


_state_lock = threading.Lock()
_state: dict[str, Any] = {"thread": None, "stop": None, "ctx": None}


def _wake_fn(ctx: Any):
    """Wake turn injector: ctx.inject_message into this session (or rebuilt origin), like watch-for.

    Returns ``callback(rec, reason, detail) -> (ok, error)``. Never raises.
    """
    def wake(rec: dict, reason: str, detail: str) -> tuple[bool, Optional[str]]:
        if ctx is None:
            return False, "no plugin context to wake with"
        text = store.build_wake_text(rec, reason, detail)
        key = str(rec.get("session_key") or "")
        if key:
            try:
                if ctx.inject_message(text, session_key=key):
                    return True, None
            except Exception:  # health: allow BLE001 -- wake boundary: fall through to the origin path, never kill the ticker
                _log.exception("live_message: session inject failed for %s", rec.get("id"))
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
            except Exception:  # health: allow BLE001 -- wake boundary: report the refusal as a retryable wake error
                _log.exception("live_message: origin inject failed for %s", rec.get("id"))
        return False, "wake not accepted (session key and origin both refused)"

    return wake


def _ensure_ticker(ctx: Any, home: Path) -> None:
    with _state_lock:
        if ctx is not None:
            _state["ctx"] = ctx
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


_inflight: set[str] = set()
_inflight_lock = threading.Lock()


def _spawn_tick(rec: dict, edit, wake, *, wake_retry: bool = False, move=None) -> None:
    """Run one record's tick in its own thread so a slow monitor command never stalls the
    other live messages (a 20s command used to freeze every countdown on the profile)."""
    rid = str(rec.get("id") or "")
    with _inflight_lock:
        if not rid or rid in _inflight:
            return
        _inflight.add(rid)

    def run() -> None:
        try:
            if wake_retry:
                store.retry_wake(rec, wake)
            else:
                store.tick(rec, edit, wake, needs_move=move)
        except Exception:  # health: allow BLE001 -- per-record tick boundary: one bad record must not kill the ticker
            _log.exception("live_message: tick failed for %s", rid)
        finally:
            with _inflight_lock:
                _inflight.discard(rid)

    ctx = contextvars.copy_context()
    threading.Thread(target=ctx.run, args=(run,), name=f"live-tick-{rid}", daemon=True).start()


def _ticker_loop(home: Path, stop_event: threading.Event) -> None:
    """Refresh due live messages; idles until a gateway loop exists and this process owns the
    ticker lease. Re-checks both, so a surviving process takes over after the owner exits.
    With an active live message that has `on_finish`, a finish (or `check_every` tick) injects
    an auto-wake turn into the conversation: the agent ended its turn and resumes on its own."""
    edit = _edit_fn(home)
    move = _move_fn(home)
    wake = _wake_fn(_state.get("ctx"))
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
                try:
                    now = time.time()
                    due = [r for r in store.active() if float(r.get("next_run_at") or 0.0) <= now]
                    due.sort(key=lambda r: float(r.get("next_run_at") or 0.0))
                    for rec in due[:20]:
                        if stop_event.is_set():
                            break
                        _spawn_tick(rec, edit, wake, move=move)
                    for rec in store.pending_wakes():
                        if stop_event.is_set():
                            break
                        _spawn_tick(rec, edit, wake, wake_retry=True)
                except Exception:
                    _log.warning("live_message: ticker loop error", exc_info=True)
                stop_event.wait(1.0)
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
        "file": rec.get("file"),
        "total": rec.get("total"),
        "last_error": rec.get("last_error"),
        "finish_reason": rec.get("finish_reason"),
    }
    return row


# --- tool actions ----------------------------------------------------------------


def _create(ctx: Any, args: dict) -> str:
    template = str(args.get("text") or "").strip()
    if not template:
        return _err("text is required: the message to post (may contain {output})")
    command = str(args.get("command") or "").strip()
    stop_when = str(args.get("stop_when") or "").strip()
    final_text = str(args.get("final_text") or "").strip()
    on_finish = str(args.get("on_finish") or "").strip()
    countdown_total = 0.0
    if args.get("countdown") not in (None, ""):
        try:
            countdown_total = store.parse_duration(args.get("countdown"))
        except ValueError as exc:
            return _err(str(exc))
    check_every = 0.0
    if args.get("check_every") not in (None, ""):
        try:
            check_every = store.parse_duration(args.get("check_every"))
        except ValueError as exc:
            return _err(str(exc))
    if args.get("every") not in (None, ""):
        try:
            every = store.parse_every(args.get("every"))
        except ValueError as exc:
            return _err(str(exc))
    else:
        every = store.parse_every(None)
        if countdown_total:
            every = 3.0 if countdown_total >= 15 else 2.0
    timeout = store.parse_timeout(args.get("timeout"))
    file_path = os.path.expanduser(str(args.get("file") or "").strip()) if args.get("file") else ""
    total_size = None
    if args.get("total") not in (None, ""):
        total_size = store.parse_size(args.get("total"))
        if total_size is None:
            return _err(f"invalid total={args.get('total')!r}: use bytes or a size like '690M', '1.4G'")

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
    countdown_until = 0.0
    if countdown_total:
        countdown_until = now + countdown_total
        if not final_text:
            final_text = (initial if initial != "..." else "Done") + " ✓"
    try:
        max_ticks = int(args.get("max_ticks") or 0)
    except (TypeError, ValueError):
        max_ticks = 0
    if not max_ticks:
        max_ticks = store.DEFAULT_MAX_TICKS
        if countdown_total:
            max_ticks = int(countdown_total / every) + 6
    record = {
        "id": "",
        "state": "active",
        "created_at": now,
        "updated_at": now,
        "platform": _session_env("ISKRA_SESSION_PLATFORM"),
        "chat_id": _session_env("ISKRA_SESSION_CHAT_ID"),
        "thread_id": _session_env("ISKRA_SESSION_THREAD_ID") or None,
        "chat_type": _session_env("ISKRA_SESSION_CHAT_TYPE") or None,
        "session_key": _session_env("ISKRA_SESSION_KEY"),
        "message_id": str(handle.message_id or ""),
        "text": template,
        "command": command or None,
        "file": file_path or None,
        "total": total_size,
        "sample_bytes": (store.path_bytes(file_path) if file_path else None),
        "sample_at": now if file_path else None,
        "sample_rate": None,
        "every": every,
        "timeout": timeout,
        "stop_when": stop_when or None,
        "final_text": final_text or None,
        "on_finish": on_finish or None,
        "countdown_until": countdown_until or None,
        "countdown_total": countdown_total or None,
        "check_every": check_every or None,
        "next_check_at": (now + check_every) if check_every else None,
        "max_ticks": max_ticks,
        "ticks": 0,
        "last_text": initial,
        "last_error": None,
        "error_streak": 0,
        "wake_attempts": 0,
        "wake_ok": None,
        "wake_error": None,
        "next_wake_at": None,
        "next_run_at": now + every,
        "last_run_at": None,
        "cwd": _session_cwd(ctx),
        "finish_reason": None,
        "finished_at": None,
    }
    record = store.add(record)
    _ensure_ticker(ctx, _profile_home())
    wakes = bool(on_finish) and bool(command or stop_when or countdown_total)
    if wakes:
        note = (
            "END YOUR TURN now: this message keeps updating in the background and the conversation "
            "wakes itself with a new turn when it finishes (on_finish). Do not wait or poll in the "
            "foreground."
        )
    elif command or countdown_total or stop_when:
        note = (
            "END YOUR TURN now: the message keeps updating in the background. No on_finish was given, "
            "so nobody is woken when it ends — pass on_finish next time if you need to act on the result."
        )
    else:
        note = "no command given: push text with live_message(action='update', id=...)"
    return json.dumps(
        {
            "ok": True,
            "id": record["id"],
            "message_id": record["message_id"],
            "every": every,
            "refreshing": bool(command or countdown_total),
            "countdown": countdown_total or None,
            "wake": wakes,
            "note": note,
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
        "last_change_at": time.time(),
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
            if args.get("background"):
                return None  # already backgrounded: the tool returns at once, nothing to block
            command = str((args.get("command") if name == "terminal" else args.get("code")) or "")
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
            args = args if isinstance(args, dict) else {}
            command = str((args.get("command") if name == "terminal" else args.get("code")) or "")
            reason = rules.long_command_reason(command) if command else None
            slept = bool(reason and reason.startswith("sleep "))
            if not symbol and not slept and duration < _LONG_DURATION_MS:
                return None
            if _has_active_live():
                return None
            sid = _hook_session(session_id=session_id)
            now = time.time()
            if now - _last_nudge.get(sid, 0.0) < _NUDGE_INTERVAL:
                return None
            _last_nudge[sid] = now
            return text + rules.nudge_message(symbol, duration, reason)
        except Exception:
            _log.warning("live_message nudge error", exc_info=True)
            return None

    return nudge


# --- rule injection ----------------------------------------------------------------
#
# pre_llm_call — the standing rule (pervasive, not optional) plus the live messages active in
# THIS conversation, so a woken turn knows what is still ticking.

RULE_TEXT = (
    "[live-message] RULE: anything that changes while it runs — downloads/torrents, installs, builds, "
    "encodes, polls, retry waits, sleeps/countdowns (≥10s), queues — gets ONE live_message: never a "
    "blocking foreground wait, never progress snapshots as text. action=create returns at once: call it, "
    "END YOUR TURN, and the message keeps itself updated in the background. Always pass on_finish (what "
    "to do when it ends) so this conversation wakes itself with a new turn. Wake ONCE on completion "
    "(stop_when); never add check_every polling to downloads/torrents — if a stall guard is needed, "
    "size max_ticks to ETA+buffer for one deadline check. For a wait: "
    "live_message(action='create', text='Waiting …', countdown='90s', on_finish='…') — not sleep 90. "
    "Feed the bottom progress bar: for a file/transfer pass file='<path being written>' and "
    "total='690M'; or have the monitor command print '45% 537M/690M 12.3MB/s ETA 14s'. "
    "ONE completion channel: start the job background WITHOUT notify_on_complete/watch_patterns "
    "when this live_message already watches it — stop_when is the single wake (both firing wakes "
    "you twice for the same event)."
)


def make_rule_hook(ctx: Any):
    def hook(**_kwargs: Any):
        try:
            if _session_env("ISKRA_CRON_SESSION") == "1":
                return None  # cron runs are one-shot turns, not a conversation to wake
            lines = []
            active = [r for r in store.active() if _here_matches(r)]
            if active:
                bits = []
                for rec in active[:4]:
                    text = " ".join(str(rec.get("last_text") or "").split())[:48]
                    bits.append(
                        f"{rec['id']} «{text}» (every {float(rec.get('every') or 0):g}s, "
                        f"ticks {rec.get('ticks', 0)})"
                    )
                lines.append("[live-message] active here: " + " | ".join(bits))
            if ctx.get_config("rule", True):
                lines.append(RULE_TEXT)
            return {"context": "\n".join(lines)} if lines else None
        except Exception:  # health: allow BLE001 -- hook boundary: a rule-injection fault must never break the turn
            _log.exception("live_message: rule hook failed")
            return None

    return hook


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
    _ensure_ticker(ctx, _profile_home())
    ctx.register_hook("pre_tool_call", make_long_command_gate(ctx))
    ctx.register_hook("transform_tool_result", make_progress_nudge(ctx))
    ctx.register_hook("pre_llm_call", make_rule_hook(ctx))
