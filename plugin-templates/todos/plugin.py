"""todos — global + per-topic todo list with auto-filing and reminders.

`/todo` is a zero-model command: it reads and writes <profile>/todos/todos.json
directly. Two things then happen without asking the model:

  * `pre_llm_call` injects one compact line of open items for this topic
    (all lists that belong to the topic, grouped by list) so the agent sees
    the list unprompted (toggle: /todo config inject off), and — only when
    `autofile` is on in todos/config.json — files a first-person commitment
    the user just stated.
  * `transform_llm_output` files work the agent itself explicitly promised
    for later in its reply ("I'll check that tomorrow") when `autofile` is on.

`autofile` defaults to OFF; the config is re-read on every hook call.
`due_at` on an item is what makes a reminder: the `todo-reminder-dispatch`
cron job (no_agent) prints due items and stamps `notified_at`.
"""

from __future__ import annotations

import json
import logging
import os

from . import detect, todo_store

PLUGIN_ID = "todos"
_log = logging.getLogger(PLUGIN_ID)
INJECT_MAX_CHARS = 400
INJECT_MAX_ITEMS = 6
MAX_AUTOFILE_PER_TURN = 2

TODO_RULE = (
    "rule: file commitments the moment they appear with todo_add(text, due, list) — "
    "a vague \"that should be fixed\" counts, and work goes in the list it belongs to, "
    "never one dumping ground; mark done the same turn it finishes. "
    "`due` only for a date someone else fixed (deadline, appointment, signing, document "
    "return, payment), set a few days ahead so there is time to act — never on the deadline "
    "day; open-ended backlog (\"register X\", \"look into Y\") is filed undated."
)


def todo_command(raw_args: str = "") -> str:
    try:
        return todo_store.run(raw_args or "")
    except Exception as exc:  # never let a store fault kill the command path
        _log.warning("todo command failed: %s", exc, exc_info=True)
        return f"todo failed: {exc}"


def inject_context(**kwargs):
    """One line of open items for this topic (every list in scope, grouped), or None."""
    try:
        cfg = todo_store.load_config()
        if not cfg.get("inject", True):
            return None
        data = todo_store.read_store()
        scope_key, label = todo_store.current_scope()
        slug, title = todo_store.current_list(data, scope_key, label)
        groups = todo_store.scope_open_items(data, scope_key, slug)
        total = sum(len(items) for _group, items in groups)
        if not groups:
            line = f"[todo:{title}] no open items"
        else:
            shown = 0
            multi = len(groups) > 1 or groups[0][0] != slug
            parts = []
            for group_slug, items in groups:
                bits = []
                for item in items:
                    if shown >= INJECT_MAX_ITEMS:
                        break
                    marker = ">" if item.get("status") == "in_progress" else ""
                    tag = " [global]" if item.get("list") == todo_store.GLOBAL else ""
                    due = f" ⏰{todo_store.fmt_due(item['due_at'])}" if item.get("due_at") else ""
                    bits.append(f"#{item['id']}{marker} "
                                f"{todo_store._clip(item.get('text', ''), 44)}{due}{tag}")
                    shown += 1
                if not bits:
                    continue
                group_name = todo_store.list_title(data, group_slug)
                parts.append((f"[{group_name}] " if multi else "") + " | ".join(bits))
                if shown >= INJECT_MAX_ITEMS:
                    break
            line = f"[todo:{title}] open: " + " · ".join(parts)
            if total > shown:
                line += f" · +{total - shown} more (/todo all)"
            if len(line) > INJECT_MAX_CHARS:
                line = line[: INJECT_MAX_CHARS - 1] + "…"
        if cfg.get("rules", True):
            line += "\n" + TODO_RULE
        return {"context": line}
    except Exception as exc:
        _log.debug("todo inject skipped: %s", exc)
        return None


# --- auto-filing ---------------------------------------------------------------


def _file(hits, source: str, list_slug: str | None = None):
    """Persist up to MAX_AUTOFILE_PER_TURN new items; returns the ones written."""
    written = []
    for text, due in hits[:MAX_AUTOFILE_PER_TURN]:
        try:
            if todo_store.similar_exists(text):
                continue
            item = todo_store.add_item(text, due_at=due, source=source, list_slug=list_slug)
        except Exception as exc:  # never break a turn over a todo write
            _log.warning("autofile failed: %s", exc, exc_info=True)
            continue
        if item:
            written.append(item)
    return written


def _target_list(text: str) -> str | None:
    """Route a message to a list whose name it mentions ('the greenhouse project' -> garden)."""
    try:
        return todo_store.find_list_by_mention(todo_store.read_store(), text)
    except Exception:
        return None


def _label(items) -> str:
    bits = []
    for item in items:
        due = item.get("due_at")
        where = f"[{item.get('list')}] " if item.get("list") else ""
        bits.append(f"#{item['id']} {where}{todo_store._clip(item.get('text', ''), 60)}"
                    + (f" (due {todo_store.fmt_due(due)})" if due else ""))
    return " | ".join(bits)


def _is_cron() -> bool:
    return (todo_store._session_env("ISKRA_CRON_SESSION") == "1"
            or todo_store._session_env("HERMES_CRON_SESSION") == "1"
            or os.environ.get("HERMES_CRON_SESSION") == "1"
            or os.environ.get("ISKRA_CRON_SESSION") == "1")


def autofile_user(**kwargs):
    """File commitments from the user's message before the model runs."""
    try:
        if not todo_store.load_config().get("autofile", False):
            return None
        # A cron run's "user message" is its own job prompt — already scheduled.
        if _is_cron():
            return None
        message = kwargs.get("user_message") or ""
        written = _file(detect.detect_user(message), "auto:user", _target_list(message))
        if not written:
            return None
        return {"context": f"[todo auto-filed] {_label(written)} — do not mention unless relevant"}
    except Exception as exc:
        _log.warning("autofile_user skipped: %s", exc, exc_info=True)
        return None


def autofile_assistant(**kwargs):
    """File work the agent deferred in its own reply."""
    try:
        cfg = todo_store.load_config()
        if not cfg.get("autofile", False):
            return None
        response = kwargs.get("response_text") or ""
        written = _file(detect.detect_assistant(response), "auto:assistant", _target_list(response))
        if not written or not cfg.get("footer", False):
            return None
        return response + f"\n\n_[auto-filed] {_label(written)}_"
    except Exception as exc:
        _log.warning("autofile_assistant skipped: %s", exc, exc_info=True)
        return None


# --- tools ---------------------------------------------------------------------


ADD_SCHEMA = {
    "name": "todo_add",
    "description": ("File a persistent todo/reminder that survives this session. Use it the moment a "
                    "commitment appears — a suggestion ('that should be fixed'), a date, or unfinished "
                    "work — not at the end of the turn. Lists are named buckets: pick or create the "
                    "one the work belongs to (e.g. 'work', 'home'), never dump everything in one. "
                    "The full text is stored; put the whole task in text."),
    "parameters": {"type": "object", "properties": {
        "text": {"type": "string", "description": "What must happen, phrased as an action"},
        "due": {"type": "string", "description": (
            "Only for a date fixed by someone else — a deadline, appointment, signing or "
            "document return — and set a few days ahead of it. Natural language "
            "('tomorrow 9am', 'in 2h', '2026-12-24'). Omit for open-ended tasks.")},
        "list": {"type": "string", "description": (
            "Target list name (e.g. work, home); creates the list if it does not exist. "
            "Omit for this topic's current list.")},
    }, "required": ["text"]},
}

UPDATE_SCHEMA = {
    "name": "todo_update",
    "description": ("Change a persistent todo by id: done, start (in progress), undo (reopen), "
                    "rm (delete), snooze (set/move the reminder), move (to another list), "
                    "note (append a note). Mark done the same turn the work finishes."),
    "parameters": {"type": "object", "properties": {
        "id": {"type": "integer", "description": "Item id from the [todo] line or /todo"},
        "action": {"type": "string",
                   "enum": ["done", "start", "undo", "rm", "snooze", "move", "note"]},
        "when": {"type": "string", "description": (
            "snooze: natural-language time ('tomorrow 9am', 'in 2h', 'friday'). "
            "move: target list name. note: note text. Not used by done/start/undo/rm.")},
    }, "required": ["id", "action"]},
}


def _todo_add(args: dict | None = None, text: str = "", due: str = "", list: str = "", **_kw) -> str:
    """Tool contract: the registry dispatches ``handler(args_dict)`` positionally, so the
    schema args arrive as one dict; the keyword form stays for direct callers."""
    if isinstance(args, dict):
        text = str(args.get("text") or text or "")
        due = str(args.get("due") or due or "")
        list = str(args.get("list") or list or "")
    due_at = None
    if due:
        parsed, _phrase = todo_store.parse_when(due)
        if not parsed:
            return json.dumps({"error": f"could not parse due={due!r}"})
        due_at = parsed.isoformat(timespec="seconds")
    item = todo_store.add_item(text, due_at=due_at, source="tool", list_slug=list or None)
    if not item:
        return json.dumps({"error": "text is required"})
    return json.dumps({"ok": True, "id": item["id"], "list": item["list"], "due": due_at,
                       "display": f"#{item['id']} [{item['list']}] "
                                  + (todo_store.fmt_due(due_at) if due_at else "")})


def _todo_update(args: dict | None = None, id: int = 0, action: str = "", when: str = "", **_kw) -> str:
    """Tool contract: dispatch passes the args dict positionally (see _todo_add)."""
    if isinstance(args, dict):
        try:
            id = int(args.get("id") or id or 0)
        except (TypeError, ValueError):
            id = 0
        action = str(args.get("action") or action or "")
        when = str(args.get("when") or when or "")
    return json.dumps({"ok": True, "result": todo_store.update_item(int(id), action, when or None)})


def register(ctx):
    ctx.register_command(
        "todo", todo_command,
        description="Global + per-topic todo list (add, ls, lists, done, rm, move, snooze, config)",
        args_hint=("[add <text> [--to <list>] [--due <when>]|ls [--to <list>]|all|lists|"
                   "list <name>|done <id>|start <id>|undo <id>|rm <id>|mv <id> <list>|"
                   "snooze <id> <when>|edit <id> <text>|note <id> <text>|due|help]"),
    )
    ctx.register_hook("pre_llm_call", inject_context)
    ctx.register_hook("pre_llm_call", autofile_user)
    ctx.register_hook("transform_llm_output", autofile_assistant)
    ctx.register_tool("todo_add", "todo", ADD_SCHEMA, _todo_add,
                      description=ADD_SCHEMA["description"], emoji="\U0001F4DD")
    ctx.register_tool("todo_update", "todo", UPDATE_SCHEMA, _todo_update,
                      description=UPDATE_SCHEMA["description"], emoji="\u2705")
