"""Intent-ack continuation mode + Ember narration-only stall detection.

Sibling of ``agent.agent_runtime_helpers`` (facade) holding the stall-guard's
intent-ack helpers so the facade's line count does not grow.
"""

from __future__ import annotations

import json
import re

# Ember-specific narration-only shape (opt-in via agent.intent_ack_continuation model list):
# the whole visible reply is a short present-tense gerund / "I'll go ..." promise with no
# result. Deliberately narrower than the codex ack detector: no completion markers, no
# question, and the caller still requires tools offered + zero tool calls this turn.
_EMBER_NARRATION_ONLY_RE = re.compile(
    r"^\s*(?:[^.!?\n]{0,80}?[\u2014\-]\s*)?"
    r"(?:on it[,!.]?\s*)?"
    r"(?:i(?:['\u2019]ll| will)\s+(?:go\s+)?[^.!?\n]{0,140}"
    r"|(?:checking|looking|searching|running|reading|inspecting|fetching|pulling|locating|gathering|verifying|testing|opening|finding|implementing|adding|widening|fixing|enabling|verifying|tracing|confirming|applying|scheduling|locating|checking)\b[^.!?\n]{0,140})"
    r"[.:\u2026]?\s*$",
    re.IGNORECASE,
)
_EMBER_NARRATION_COMPLETION_RE = re.compile(
    r"\b(done|complete[d]?|finished|no changes|all tests|answer is|summary:)\b",
    re.IGNORECASE,
)


def ember_narration_only(text: str) -> bool:
    """Whether ``text`` is solely an Ember-style action promise with no result.

    Catches the shapes the narrow tail regex misses: "Checking quickly for
    external reports before I answer.", "Locating the text-only exit now.",
    "I'll go look up those files and report back". A completion marker or a
    question anywhere in the reply keeps it a final answer; the caller still
    gates on an opted-in model, tools offered, and zero tool calls this turn.
    Single-sentence only (the regex forbids ``.``/``!``/``?`` inside), so
    "Checking done. The logs are clean." never matches.
    """
    t = (text or "").strip()
    if not t or len(t) > 240 or "?" in t:
        return False
    if _EMBER_NARRATION_COMPLETION_RE.search(t):
        return False
    return bool(_EMBER_NARRATION_ONLY_RE.match(t))


_INTENT_ACK_ON = {"true", "always", "yes", "on"}
_INTENT_ACK_OFF = {"false", "never", "no", "off"}


def intent_ack_continuation_mode(agent) -> str:
    """Intent-ack continuation mode: ``"off"``, ``"codex_only"`` (workspace acks on codex_responses)
    or ``"all"``. Mirrors ``agent.tool_use_enforcement``: ``"auto"`` -> codex_only; true-ish -> all;
    false-ish -> off; ``list`` -> all when a substring matches the active model name, else off."""
    mode = getattr(agent, "_intent_ack_continuation", "auto")
    if mode is True or (isinstance(mode, str) and mode.lower() in _INTENT_ACK_ON):
        return "all"
    if mode is False or (isinstance(mode, str) and mode.lower() in _INTENT_ACK_OFF):
        return "off"
    if isinstance(mode, str) and mode.strip().startswith("["):
        # ``iskra config set`` stores this string-default key verbatim, so a
        # model list set from the CLI arrives as a JSON/YAML list literal.
        try:
            parsed = json.loads(mode)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            mode = parsed
    if isinstance(mode, list):
        model_lower = (agent.model or "").lower()
        return "all" if any(p.lower() in model_lower for p in mode if isinstance(p, str)) else "off"
    # "auto" or any unrecognised value: historical codex-only behavior.
    return "codex_only" if agent.api_mode == "codex_responses" else "off"
