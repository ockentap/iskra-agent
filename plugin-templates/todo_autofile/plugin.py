"""todo_autofile — file commitments into the todo store without asking the model.

Two deterministic hooks:
  * ``pre_llm_call``      — scans the user's message for a reminder verb, or a
    temporal expression plus an obligation verb, and files the item *before*
    the model runs. The model never gets a chance to forget.
  * ``transform_llm_output`` — scans the agent's own final reply for deferred
    work ("I'll check that tomorrow") and files it too.

Both are lexical heuristics on purpose: no model call, no token cost, no
compliance to hope for. The vague cases are left to the model via the
``todo_add`` tool and the standing rule in memory.
"""

from __future__ import annotations

import json
import logging
import os
import sys

from . import detect

PLUGIN_ID = "todo_autofile"
_log = logging.getLogger(PLUGIN_ID)
MAX_PER_TURN = 2


def _store():
    return detect._store()


def _file(hits, source: str):
    """Persist up to MAX_PER_TURN new items; returns the ones actually written."""
    store = _store()
    written = []
    for text, due in hits[:MAX_PER_TURN]:
        try:
            if store.similar_exists(text):
                continue
            item = store.add_item(text, due_at=due, source=source)
        except Exception as exc:  # never break a turn over a todo write
            _log.warning("autofile failed: %s", exc, exc_info=True)
            continue
        if item:
            written.append(item)
    return written


def _label(items) -> str:
    store = _store()
    bits = []
    for item in items:
        due = item.get("due_at")
        bits.append(f"#{item['id']} {store._clip(item.get('text', ''), 60)}"
                    + (f" (due {store.fmt_due(due)})" if due else ""))
    return " | ".join(bits)


def pre_llm_call(**kwargs):
    try:
        store = _store()
        if not store.load_config().get("autofile", True):
            return None
        # A cron run's "user message" is its own job prompt — already scheduled,
        # never a commitment to file.
        if os.environ.get("HERMES_CRON_SESSION") == "1":
            return None
        message = kwargs.get("user_message") or ""
        written = _file(detect.detect_user(message), "auto:user")
        if not written:
            return None
        return {"context": f"[todo auto-filed] {_label(written)} — do not mention unless relevant"}
    except Exception as exc:
        _log.warning("pre_llm_call autofile skipped: %s", exc, exc_info=True)
        return None


def transform_llm_output(**kwargs):
    try:
        store = _store()
        if not store.load_config().get("autofile", True):
            return None
        response = kwargs.get("response_text") or ""
        written = _file(detect.detect_assistant(response), "auto:assistant")
        if not written or not store.load_config().get("footer", False):
            return None
        return response + f"\n\n_[auto-filed] {_label(written)}_"
    except Exception as exc:
        _log.warning("transform_llm_output autofile skipped: %s", exc, exc_info=True)
        return None


# --- tools ---------------------------------------------------------------------


ADD_SCHEMA = {
    "name": "todo_add",
    "description": ("File a persistent todo/reminder that survives this session and every topic. "
                    "Use it the moment a commitment appears — future tense, a date, or unfinished "
                    "work — not at the end of the turn. Pass `due` for anything time-bound "
                    "('tomorrow 9am', 'in 2h', 'Fri 15:00')."),
    "parameters": {"type": "object", "properties": {
        "text": {"type": "string", "description": "What must happen, phrased as an action"},
        "due": {"type": "string", "description": "Optional natural-language time: tomorrow 9am, in 2h, Fri 15:00"},
    }, "required": ["text"]},
}

UPDATE_SCHEMA = {
    "name": "todo_update",
    "description": ("Change a persistent todo: mark done/start/undo, remove, or reschedule with "
                    "snooze. Mark done the same turn the work finishes."),
    "parameters": {"type": "object", "properties": {
        "id": {"type": "integer", "description": "Item id from the [todo] line"},
        "action": {"type": "string", "enum": ["done", "start", "undo", "rm", "snooze"]},
        "when": {"type": "string", "description": "For snooze: natural-language time"},
    }, "required": ["id", "action"]},
}


def _todo_add(text: str = "", due: str = "", **_kw) -> str:
    store = _store()
    due_at = None
    if due:
        parsed, _phrase = store.parse_when(due)
        if not parsed:
            return json.dumps({"error": f"could not parse due={due!r}"})
        due_at = parsed.isoformat(timespec="seconds")
    item = store.add_item(text, due_at=due_at, source="tool")
    if not item:
        return json.dumps({"error": "text is required"})
    return json.dumps({"ok": True, "id": item["id"], "due": due_at,
                       "display": f"#{item['id']} " + (store.fmt_due(due_at) if due_at else "")})


def _todo_update(id: int = 0, action: str = "", when: str = "", **_kw) -> str:
    store = _store()
    return json.dumps({"ok": True, "result": store.update_item(int(id), action, when or None)})


def register(ctx):
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("transform_llm_output", transform_llm_output)
    ctx.register_tool("todo_add", "todo", ADD_SCHEMA, _todo_add,
                      description=ADD_SCHEMA["description"], emoji="\U0001F4DD")
    ctx.register_tool("todo_update", "todo", UPDATE_SCHEMA, _todo_update,
                      description=UPDATE_SCHEMA["description"], emoji="\u2705")
    _log.info("todo_autofile registered (store: %s)", getattr(_store(), "__name__", "?"))
