"""question-gate — answer-only turns when the user's message ends with "?".

Contract
--------
1. ``pre_llm_call`` sees the user's message and records, per turn, whether its
   last non-whitespace character is ``?``.
2. On such a turn it returns a short context note so the model knows the turn is
   answer-only and does not burn calls on tools that will be refused.
3. ``pre_tool_call`` looks the turn up and returns ``{"action": "block", ...}``
   for every tool that is not on the read-only allowlist (default: file/web/
   session/memory reads). Anything that runs, writes, sends or changes state is
   refused for that turn.

Fail-open everywhere: no recorded turn, missing ids, a disabled config, an
unreadable config, or any exception means the tool call proceeds. State is
current-turn only: a record is valid only for the exact ``turn_id`` that
recorded it, and every new message clears this session's previous record
(including a message with no text, e.g. an image-only turn).

Config: ``<profile>/question-gate.json`` (created on first save).
Hooks:  pre_llm_call, pre_tool_call. Command: ``/qgate``.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

PLUGIN_ID = "question-gate"

_PLUGIN_DIR = Path(__file__).resolve().parent
_PROFILE_DIR = _PLUGIN_DIR.parent.parent          # <profile>/plugins/question-gate -> <profile>
CONFIG_PATH = _PROFILE_DIR / "question-gate.json"
LOG_PATH = _PROFILE_DIR / "logs" / "question-gate.log"

_LOG = logging.getLogger(PLUGIN_ID)

DEFAULTS: dict = {
    "enabled": True,
    # Tools that only read: allowed on a ? turn. Everything else is refused.
    "allow_tools": [
        "read_file",
        "search_files",
        "web_search",
        "web_extract",
        "session_search",
        "memory_lookup",
        "skills_list",
        "skill_view",
        "vision_analyze",
        "tool_search",
        "tool_describe",
        "clarify",
    ],
    # A turn should never outlive this; stale flags are ignored, not honoured.
    "turn_ttl": 3600,
    "block_message": (
        "Blocked by question-gate: your message ends with '?', so this is an "
        "answer-only turn. Running, writing, sending and state-changing tools are "
        "refused. Answer in text with what you have; if the answer truly needs live "
        "data, say exactly what you would check and ask the user to confirm."
    ),
    "context": (
        "[question-gate] This message ends with '?': it is an answer-only turn. "
        "Answer directly and do not call tools that run, write, send or change "
        "state — they will be refused. Read-only lookups are allowed."
    ),
}

# --- config -------------------------------------------------------------------


def _sanitize(raw: dict | None) -> dict:
    cfg = dict(DEFAULTS)
    if isinstance(raw, dict):
        cfg.update({k: v for k, v in raw.items() if k in DEFAULTS})
    allowed = cfg.get("allow_tools")
    if not isinstance(allowed, (list, tuple, set)):
        allowed = DEFAULTS["allow_tools"]
    cfg["allow_tools"] = {str(t).strip() for t in allowed if str(t).strip()}
    cfg["enabled"] = bool(cfg.get("enabled", True))
    try:
        cfg["turn_ttl"] = max(1, int(cfg.get("turn_ttl") or DEFAULTS["turn_ttl"]))
    except (TypeError, ValueError):
        cfg["turn_ttl"] = DEFAULTS["turn_ttl"]
    for key in ("block_message", "context"):
        if not isinstance(cfg.get(key), str) or not cfg[key].strip():
            cfg[key] = DEFAULTS[key]
    return cfg


_cfg_lock = threading.Lock()
_cfg_cache: dict = {"mtime": object(), "cfg": None}


def load_config() -> dict:
    try:
        mtime = CONFIG_PATH.stat().st_mtime
    except OSError:
        mtime = None
    with _cfg_lock:
        if _cfg_cache["mtime"] == mtime and _cfg_cache["cfg"] is not None:
            return _cfg_cache["cfg"]
    raw = None
    if mtime is not None:
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            _LOG.warning("unreadable config %s; using defaults", CONFIG_PATH)
    cfg = _sanitize(raw)
    with _cfg_lock:
        _cfg_cache["mtime"] = mtime
        _cfg_cache["cfg"] = cfg
    return cfg


def save_config(cfg: dict) -> None:
    data = {
        "enabled": bool(cfg["enabled"]),
        "allow_tools": sorted(cfg["allow_tools"]),
        "turn_ttl": int(cfg["turn_ttl"]),
        "block_message": cfg["block_message"],
        "context": cfg["context"],
    }
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(CONFIG_PATH)
    with _cfg_lock:
        _cfg_cache["mtime"] = object()
        _cfg_cache["cfg"] = None


# --- per-turn state (in-process; a turn never crosses a restart) ---------------

_STATE: dict[str, dict] = {}
_STATE_LOCK = threading.Lock()


def _keys(turn_id: str, session_id: str) -> list[str]:
    keys = []
    if turn_id:
        keys.append("turn:" + turn_id)
    if session_id:
        keys.append("sess:" + session_id)
    return keys


def _prune_locked(now: float, ttl: int) -> None:
    for key, item in list(_STATE.items()):
        if now - float(item.get("ts") or 0) > ttl:
            _STATE.pop(key, None)
    # Bounded even for a long-lived gateway with many chats: drop oldest turns.
    if len(_STATE) > 256:
        for key, _item in sorted(_STATE.items(), key=lambda kv: float(kv[1].get("ts") or 0))[:len(_STATE) - 256]:
            _STATE.pop(key, None)


def _clear_session(session_id: str) -> None:
    """Drop this session's previous turn before recording the new message.

    Called on every ``pre_llm_call``, so a "?" turn cannot survive into the
    next message even if that message has no text to classify.
    """
    if not session_id:
        return
    with _STATE_LOCK:
        for key, item in list(_STATE.items()):
            if key == "sess:" + session_id or item.get("s") == session_id:
                _STATE.pop(key, None)


def _reset_state() -> None:
    """Start a plugin load with no turns from a previous registration."""
    with _STATE_LOCK:
        _STATE.clear()


def _record_turn(turn_id: str, session_id: str, is_question: bool, ttl: int) -> None:
    now = time.time()
    with _STATE_LOCK:
        for key in _keys(turn_id, session_id):
            _STATE[key] = {"q": is_question, "ts": now, "s": session_id}
        _prune_locked(now, ttl)


def _question_turn(turn_id: str, session_id: str, ttl: int) -> bool:
    """Whether *this exact turn* was recorded as a question turn.

    A turn id this process never recorded is a different turn; never fall back
    to a session-wide flag, or a stale "?" record blocks later turns for the
    rest of the TTL. The session key is only consulted when the caller passes
    no turn id at all.
    """
    now = time.time()
    with _STATE_LOCK:
        if turn_id:
            key = "turn:" + turn_id
        elif session_id:
            key = "sess:" + session_id
        else:
            return False
        item = _STATE.get(key)
        if not item:
            return False
        if now - float(item.get("ts") or 0) > ttl:
            _STATE.pop(key, None)
            return False
        return bool(item.get("q"))


def _active_question_turns(ttl: int) -> int:
    now = time.time()
    with _STATE_LOCK:
        return sum(1 for key, item in _STATE.items()
                   if key.startswith("sess:") and item.get("q")
                   and now - float(item.get("ts") or 0) <= ttl)


# --- logging ------------------------------------------------------------------


def _log_line(line: str) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {line}\n")
    except Exception:
        pass


# --- hooks --------------------------------------------------------------------


def _text_of(message) -> str:
    """Plain text of a user message: str, or the text blocks of a multimodal payload."""
    if isinstance(message, str):
        return message
    if isinstance(message, dict):
        return message["text"] if isinstance(message.get("text"), str) else ""
    if isinstance(message, (list, tuple)):
        parts = []
        for block in message:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                if block.get("type") in (None, "text", "input_text"):
                    parts.append(block["text"])
        return "\n".join(parts)
    return ""


def handle_pre_llm_call(**kwargs):
    """Flag the turn; inject a one-paragraph note when it is answer-only."""
    try:
        cfg = load_config()
        if not cfg["enabled"]:
            return None
        message = _text_of(kwargs.get("user_message"))
        turn_id = str(kwargs.get("turn_id") or "")
        session_id = str(kwargs.get("session_id") or "")
        is_question = message.rstrip().endswith("?")
        # A new turn starts here. Clear the session's previous record first,
        # including for an empty/image-only message: that message must not
        # inherit a "?" flag from the turn before it.
        _clear_session(session_id)
        _record_turn(turn_id, session_id, is_question and bool(message.strip()), cfg["turn_ttl"])
        if not is_question or not message.strip():
            return None
        _log_line(f"question turn session={session_id or '-'} turn={turn_id or '-'}")
        return {"context": cfg["context"]}
    except Exception:
        _LOG.warning("pre_llm_call failed; not gating", exc_info=True)
        return None


def handle_pre_tool_call(**kwargs):
    """Refuse non-read-only tools on a recorded question turn."""
    try:
        cfg = load_config()
        if not cfg["enabled"]:
            return None
        tool_name = str(kwargs.get("tool_name") or "")
        if not tool_name or tool_name in cfg["allow_tools"]:
            return None
        turn_id = str(kwargs.get("turn_id") or "")
        session_id = str(kwargs.get("session_id") or "")
        if not _question_turn(turn_id, session_id, cfg["turn_ttl"]):
            return None
        _log_line(f"blocked {tool_name} session={session_id or '-'} turn={turn_id or '-'}")
        return {"action": "block", "message": cfg["block_message"]}
    except Exception:
        _LOG.warning("pre_tool_call failed; allowing tool", exc_info=True)
        return None


# --- /qgate command (zero model calls) ----------------------------------------


def qgate_command(raw_args: str = "") -> str:
    cfg = load_config()
    parts = (raw_args or "").strip().split(None, 2)
    action = parts[0].lower() if parts else "status"

    if action in ("on", "off"):
        cfg["enabled"] = action == "on"
        save_config(cfg)
        return f"question-gate: {'on' if cfg['enabled'] else 'off'}."

    if action == "allow" and len(parts) >= 2:
        sub = parts[1].lower()
        tool = parts[2].strip() if len(parts) > 2 else ""
        if sub in ("list", "ls"):
            return "question-gate allowlist: " + ", ".join(sorted(cfg["allow_tools"]))
        if not tool:
            return "usage: /qgate allow <add|rm> <tool_name>"
        if sub == "add":
            cfg["allow_tools"].add(tool)
            save_config(cfg)
            return f"question-gate: {tool} allowed on question turns."
        if sub in ("rm", "remove", "del"):
            cfg["allow_tools"].discard(tool)
            save_config(cfg)
            return f"question-gate: {tool} blocked on question turns."
        return "usage: /qgate allow <add|rm> <tool_name>"

    if action in ("reset", "defaults"):
        save_config(_sanitize(None))
        return "question-gate: config reset to defaults."

    return (
        f"question-gate: {'on' if cfg['enabled'] else 'off'} · "
        f"{_active_question_turns(cfg['turn_ttl'])} active question turn(s) · "
        f"{len(cfg['allow_tools'])} allowed tool(s)\n"
        "/qgate on | off | allow list | allow add <tool> | allow rm <tool> | reset"
    )


def register(ctx):
    _reset_state()
    ctx.register_hook("pre_llm_call", handle_pre_llm_call)
    ctx.register_hook("pre_tool_call", handle_pre_tool_call)
    ctx.register_command(
        "qgate", qgate_command,
        description="Question-gate: show/toggle blocking of non-read tools on ? turns",
        args_hint="[on|off|allow list|allow add <tool>|allow rm <tool>|reset]",
    )
