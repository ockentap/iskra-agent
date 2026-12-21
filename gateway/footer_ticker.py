"""Live countdown for a runtime footer that carries the ``demand`` clock.

When the footer goes out as its own message (the streamed-reply path), the gateway hands its
message id and render arguments here: a task on the gateway loop re-renders the same footer
every few seconds and edits the message in place whenever the text changes.  The demand field
is recomputed from UTC at each render, so ``LD(1H 47M)`` counts down minute by minute.  The
task stops once the next demand boundary passes (one final edit shows the flipped state) or
when a newer footer in the same chat supersedes it.  Edits are plain finalized edits of the
short footer line only — never the reply body — and any persistent edit failure stops the
task quietly instead of retrying forever.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

TICK_SECONDS = 20.0
_MAX_ERRORS = 3

_TASKS: dict[tuple, asyncio.Task] = {}


def _now():
    from datetime import UTC, datetime
    return datetime.now(UTC)


def _key(adapter: Any, chat_id: str, metadata: Optional[dict]) -> tuple:
    thread = (metadata or {}).get("thread_id")
    return (id(adapter), str(chat_id), str(thread) if thread is not None else "")


def _demand_boundary(render_args: dict) -> Optional[Any]:
    """The demand window boundary the footer currently counts toward, or ``None``."""
    try:
        from gateway.provider_demand import demand_state
        state = demand_state(
            render_args.get("provider"), model=render_args.get("model"),
            base_url=render_args.get("base_url"),
        )
    except Exception:
        logger.debug("footer ticker demand lookup failed", exc_info=True)
        return None
    if state is None:
        return None
    return state[1]


async def _run(adapter: Any, chat_id: str, message_id: str, render_args: dict,
               metadata: Optional[dict], stop_boundary: Any) -> None:
    from gateway.runtime_footer import format_runtime_footer

    key = _key(adapter, chat_id, metadata)
    last_text = ""
    errors = 0
    try:
        while True:
            await asyncio.sleep(TICK_SECONDS)
            text = format_runtime_footer(**render_args)
            now = _now()
            done = now >= stop_boundary
            if text and text != last_text:
                try:
                    result = await adapter.edit_message(
                        chat_id, str(message_id), text, finalize=True, metadata=metadata,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.debug("footer ticker edit raised", exc_info=True)
                    result = None
                if result is not None and getattr(result, "success", False):
                    last_text = text
                    errors = 0
                else:
                    errors += 1
                    if errors >= _MAX_ERRORS:
                        logger.debug("footer ticker stopping after %d failed edits", errors)
                        return
            if done:
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("footer ticker stopped unexpectedly", exc_info=True)
    finally:
        if _TASKS.get(key) is asyncio.current_task():
            _TASKS.pop(key, None)


def start(adapter: Any, chat_id: str, message_id: Any, render_args: Optional[dict],
          metadata: Optional[dict] = None) -> Optional[asyncio.Task]:
    """Start (or replace) the live footer countdown for *message_id*.  No-op when the adapter
    cannot edit messages or the footer's demand field has no boundary to count toward."""
    if not message_id or not render_args or not callable(getattr(adapter, "edit_message", None)):
        return None
    boundary = _demand_boundary(render_args)
    if boundary is None:
        return None
    key = _key(adapter, chat_id, metadata)
    previous = _TASKS.get(key)
    if previous is not None and not previous.done():
        previous.cancel()
    try:
        task = asyncio.get_running_loop().create_task(
            _run(adapter, chat_id, str(message_id), dict(render_args), metadata, boundary)
        )
    except RuntimeError:
        logger.debug("footer ticker: no running loop")
        return None
    _TASKS[key] = task

    def _forget(done: asyncio.Task, _key=key) -> None:
        if _TASKS.get(_key) is done:
            _TASKS.pop(_key, None)

    task.add_done_callback(_forget)
    return task


def cancel_all() -> None:
    """Cancel every live footer task (used on shutdown and in tests)."""
    for task in list(_TASKS.values()):
        if not task.done():
            task.cancel()
    _TASKS.clear()
