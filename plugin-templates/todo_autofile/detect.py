"""Commitment detection — pure text heuristics, no model calls.

Two directions:
  * ``detect_user``      — the user's message states a future obligation.
  * ``detect_assistant`` — the agent's own reply defers work.

The bar is deliberately narrow: a reminder verb, or a temporal expression
together with an obligation verb. Anything vaguer is left to the model (the
list rots if every musing becomes an item).
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

_MOD = None


def _store():
    """The todos store module, whichever namespace the loader gave it."""
    global _MOD
    if _MOD is not None:
        return _MOD
    for name in list(sys.modules):
        if name.endswith("todos.todo_store"):
            _MOD = sys.modules[name]
            return _MOD
    path = Path(__file__).resolve().parents[1] / "todos" / "todo_store.py"
    spec = importlib.util.spec_from_file_location("_todos_store_shared", path)
    _MOD = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(_MOD)  # type: ignore[union-attr]
    return _MOD


def parse_when(text: str, now=None):
    return _store().parse_when(text, now)

REMINDER_RE = re.compile(
    r"\b(remind me|reminder|set a reminder|podseti me|podsjeti me|podsjetnik|"
    r"påminn mig|paminn mig|påminnelse|paminnelse)\b", re.IGNORECASE)

OBLIGATION_RE = re.compile(
    r"\b(need to|have to|has to|must|should|gotta|ought to|i'll|i will|we'll|we will|"
    r"let's|let us|"
    r"moram|moramo|trebam|trebamo|treba|trebalo bi|"
    r"måste|maste|borde|ska|skulle)\b", re.IGNORECASE)

ASSISTANT_FUTURE_RE = re.compile(
    r"\b(i'll|i will|we'll|we will|i can|we can|let's|next time|later|afterwards|tomorrow|"
    r"ću|cu|ćemo|cemo|ska|senare|imorgon)\b", re.IGNORECASE)

# Sentences that are about work already finished, not owed.
DONE_RE = re.compile(
    r"\b(done|finished|completed|fixed|shipped|deployed|završeno|zavrseno|gotovo|klart)\b",
    re.IGNORECASE)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_MAX_TEXT = 200


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text or "") if s and s.strip()]


def _clean(sentence: str) -> str:
    text = sentence.strip(" \t-•*_\"'")
    text = re.sub(r"^(?:and|also|btw|oh|ok|okay|so)\b[,\s]*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^(?:please\s+)?remind me (?:to|about|that)\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^(?:podseti me|podsjeti me|påminn mig|paminn mig)\s+(?:da\s+)?", "", text,
                  flags=re.IGNORECASE)
    text = " ".join(text.split())
    return text[:_MAX_TEXT]


def detect_user(message: str) -> list[tuple[str, str | None]]:
    """[(text, due_iso|None)] for commitments found in a user message."""
    if not message or len(message.strip()) < 8:
        return []
    out: list[tuple[str, str | None]] = []
    for sentence in _sentences(message):
        reminder = REMINDER_RE.search(sentence)
        when, _phrase = parse_when(sentence)
        if not reminder:
            if not (when and OBLIGATION_RE.search(sentence)):
                continue
            if sentence.rstrip().endswith("?") and not reminder:
                continue
        text = _clean(sentence)
        if len(text) < 8:
            continue
        due = when.isoformat(timespec="seconds") if when else None
        out.append((text, due))
    return out


def detect_assistant(response: str) -> list[tuple[str, str | None]]:
    """[(text, due_iso)] for work the agent itself deferred to later."""
    if not response or len(response.strip()) < 12:
        return []
    out: list[tuple[str, str | None]] = []
    for sentence in _sentences(response):
        when, _phrase = parse_when(sentence)
        if not when:
            continue
        if not ASSISTANT_FUTURE_RE.search(sentence):
            continue
        if DONE_RE.search(sentence):
            continue
        if sentence.rstrip().endswith("?"):
            continue
        text = _clean(sentence)
        if len(text) < 12:
            continue
        out.append((text, when.isoformat(timespec="seconds")))
    return out
