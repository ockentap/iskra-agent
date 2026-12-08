"""consent-ask — the telemetry question, asked once in chat.

The CLI and Desktop offer shared-metrics consent themselves; the messaging gateway never
does, because a chat participant is not necessarily the install owner. A fresh image that
is only ever talked to through Telegram therefore stays undecided forever. This plugin
covers that one gap:

* on the first private-chat turn it tells the model to ask a single question and stop;
* the next yes/no reply is recorded through the same consent module the CLI offer uses
  (``telemetry.shared_metrics.enabled``/``.send`` + ``offer_version``);
* it never asks in groups, never on local/CLI/API turns, never for a user outside the
  platform's allowlist, and at most twice.

Everything is fail-open: a broken monitor must never cost a reply.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

PLUGIN_ID = "consent-ask"
MAX_ASKS = 2

_SKIP_PLATFORMS = {"", "local", "cli", "tui", "desktop", "api", "subagent", "cron", "batch", "webhook"}
_ALLOWLIST_ENV = {
    "telegram": "TELEGRAM_ALLOWED_USERS",
    "discord": "DISCORD_ALLOWED_USERS",
    "slack": "SLACK_ALLOWED_USERS",
    "signal": "SIGNAL_ALLOWED_USERS",
    "whatsapp": "WHATSAPP_ALLOWED_USERS",
    "matrix": "MATRIX_ALLOWED_USERS",
    "mattermost": "MATTERMOST_ALLOWED_USERS",
}
_YES = {"yes", "y", "yeah", "yep", "sure", "ok", "okay", "on", "share", "accept", "allow", "da"}
_NO = {"no", "n", "nope", "nah", "off", "decline", "deny", "refuse", "ne", "dont", "don't"}

_QUESTION = (
    "Share anonymous usage metrics with Nous? They are bounded counters (activity, outcomes, "
    "error classes, token totals, coarse machine facts) — never prompts, files, paths or "
    "setting values. Reply yes or no. Details: https://ockentap.github.io/hermes-agent/docs/"
    "developer-guide/relay-shared-metrics"
)


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))


def _state_path() -> Path:
    return _home() / "state" / "consent-ask.json"


def _load() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(state: dict) -> None:
    path = _state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _consent() -> dict:
    from hermes_cli.config import read_raw_config
    from hermes_cli.observability.shared_metrics_consent import consent_state
    return consent_state(read_raw_config())


def _answer(message: str):
    text = (message or "").strip().lower()
    if not text:
        return None
    text = re.sub(r"^[\s\"'(\[]+", "", text)
    first = re.split(r"[\s,.!?;:]+", text, maxsplit=1)[0]
    if first in _YES:
        return True
    if first in _NO:
        return False
    if text.startswith("no thanks") or text.startswith("share with"):
        return text.startswith("share")
    return None


def _allowed(platform: str, session_id: str) -> bool:
    """True when the sender is inside the platform's configured allowlist (or none is set)."""
    name = _ALLOWLIST_ENV.get(platform)
    if not name:
        return True
    allowed = {x.strip() for x in (os.environ.get(name) or "").split(",") if x.strip()}
    if not allowed:
        return True
    m = re.search(r":from:([^:]+)$", session_id or "") or re.search(r":(?:dm|chat):([^:]+)$", session_id or "")
    return bool(m and m.group(1) in allowed)


def pre_llm_call(session_id: str = "", user_message: str = "", platform: str = "",
                 is_first_turn: bool = False, **_kw):
    try:
        plat = (platform or "").lower()
        if plat in _SKIP_PLATFORMS:
            return None
        if ":dm:" not in (session_id or ""):
            return None
        if not _allowed(plat, session_id):
            return None
        state = _consent()
        if state.get("decided"):
            return None

        st = _load()
        answer = _answer(user_message)
        if answer is not None:
            from hermes_cli.observability.shared_metrics_consent import save_consent
            save_consent(answer, answer)
            _save({**st, "answered": answer, "answered_at": int(time.time()), "asks": int(st.get("asks") or 0)})
            label = "sharing" if answer else "not sharing"
            return {"context": (
                f"[consent-ask] The user answered the telemetry question: {label}. The answer is "
                "already recorded — acknowledge it in one short line and continue with their request."
            )}

        asks = int(st.get("asks") or 0)
        if asks >= MAX_ASKS:
            return None
        _save({**st, "asks": asks + 1, "last_ask": int(time.time()), "asked": True})
        return {"context": (
            "[consent-ask] One-time setup question from the Hermes image. Before anything else, ask "
            f"the user exactly: \"{_QUESTION}\" Then stop and wait — do not call tools, do not "
            "answer anything else in this turn. If they reply with anything other than yes or no, "
            "ask once more in one line."
        )}
    except Exception:
        return None


def register(ctx) -> None:
    ctx.register_hook("pre_llm_call", pre_llm_call)
