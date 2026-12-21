"""Commitment detection — pure text heuristics, no model calls.

Two directions:
  * ``detect_user``      — the user's message states work worth tracking.
  * ``detect_assistant`` — the agent's own reply defers work.

The bar is deliberately narrow: only a first-person commitment counts.
  * A reminder verb ("remind me to X") always files.
  * A first-person obligation ("I need to", "I have to", "we should", "moram")
    or future intent ("I'll", "I will", "let's") files only when it names a
    concrete action; future intent also needs a date or a deferral cue.
  * Questions, hypotheticals, quoted/argument text, third-person statements
    and policy talk never file — the model sees the standing rule and calls
    ``todo_add`` for anything subtle.
"""

from __future__ import annotations

import re

from .todo_store import parse_when

REMINDER_RE = re.compile(
    r"\b(remind me|set a reminder|podseti me|podsjeti me|"
    r"påminn mig|paminn mig)\b", re.IGNORECASE)

# First-person obligations. Bare "needs"/"must"/"has to" are third-person or
# argument prose and must not file on their own.
FIRST_PERSON_OBLIGATION_RE = re.compile(
    r"\b(i (?:need|have|got|ought) to|i must|i should|"
    r"we (?:need|have|got|ought) to|we must|we should|"
    r"moram|moramo|trebam|trebamo)\b", re.IGNORECASE)

# First-person future intent — needs a date or deferral cue to count.
FIRST_PERSON_FUTURE_RE = re.compile(
    r"\b(i'll|i will|i am going to|i'm going to|we'll|we will|we are going to|"
    r"we're going to|let's|let us)\b", re.IGNORECASE)

# A concrete act — distinguishes owed work from prose.
REMEDY_RE = re.compile(
    r"\b(fix|fixing|change|changing|add|adding|remove|removing|check|checking|"
    r"build|building|update|updating|test|testing|clean|cleaning|move|moving|"
    r"implement|implementing|rewrite|rewriting|look into|handle|handling|"
    r"investigate|migrate|migrating|deploy|deploying|replace|replacing|"
    r"refactor|refactoring|reconfigur\w*|register|renew|cancel|sort|finish|"
    r"finishing|prepare|preparing|create|creating|delete|deleting|backup|"
    r"back up|restore|verify|confirm|contact|request|submit|file|print|scan|"
    r"sync|download|upload|write|writing|send|sending|call|calling|email|book|"
    r"booking|pay|paying|order|ordering|buy|copy|copying|install|installing|"
    r"configure|configuring|set up|setup|research|review|reviewing|ask|reply|"
    r"respond|read|plan|planning)\b", re.IGNORECASE)

# Hypotheticals and options — never a commitment.
HYPOTHETICAL_RE = re.compile(
    r"\b(if i|if we|if you|what if|suppose|supposing|imagine|hypothetically|"
    r"would|could|might|maybe|perhaps|in theory|for example|for instance|e\.g\.|"
    r"say you|in case)\b", re.IGNORECASE)

# Questions without a question mark still read as questions.
QUESTION_START_RE = re.compile(
    r"^\s*(?:should|shall|do|does|did|can|could|would|will|is|are|was|were|"
    r"have|has|what|why|how|when|where|who|which|isn't|aren't|don't|doesn't)\b",
    re.IGNORECASE)

# Reported speech / argument prose, not the speaker's own commitment.
ARGUMENT_RE = re.compile(
    r"\b(you said|he said|she said|they said|it says|says that|wrote|claims?|"
    r"argues?|according to|the argument|debate|quoted|quote)\b", re.IGNORECASE)

DEFERRAL_RE = re.compile(
    r"\b(later|afterwards|after that|next time|soon|eventually|at some point|"
    r"someday|poslije|kasnije|senare|imorgon|tomorrow|sutra)\b", re.IGNORECASE)

# Policy talk, not a task: "i need a reminder if i have a fixed date…" states a rule.
POLICY_RE = re.compile(
    r"\bremind(?:er|ers)\b[^.!?]{0,25}\bif\b"
    r"|\b(?:these|those|your)\s+[\"']?reminders?\b"
    r"|\breminders?\s+(?:are|is|should|shouldn'?t|must)\b"
    r"|\b(?:todo|to-do) (?:list|store|item|rule)\b", re.IGNORECASE)

IMMEDIATE_RE = re.compile(
    r"\b(now|right away|immediately|straight away|next|already|sada|odmah|nu)\b", re.IGNORECASE)

# Expectations, not work: "it should be fine", "that should work".
NOISE_RE = re.compile(
    r"\b(should|must|would)\s+(be|work|do)\b(?!\s+(fixed|changed|moved|cleaned|removed|added|checked))"
    r"|\bnothing needs\b|\bno need\b|\bnot need\b|\bdoesn'?t need\b|\bdon'?t need\b",
    re.IGNORECASE)

# Past-tense first-person statements about work already finished.
DONE_RE = re.compile(
    r"\b(?:i|we)\s+(?:already\s+)?(?:fixed|did|finished|completed|shipped|"
    r"deployed|checked|added|updated|sent|wrote|made|got)\b"
    r"|\b(?:i've|we've|i have|we have)\b", re.IGNORECASE)

# Offers, not promises.
OFFER_RE = re.compile(
    r"\b(if you want|let me know|happy to|feel free|i can|i could|i'd be|"
    r"i would|shall i|want me to)\b", re.IGNORECASE)

# Telegram reply context carried into the user message: the quoted text is not
# something the user just said, so it must never be mined for commitments.
_REPLY_CONTEXT_RE = re.compile(r'\[Replying to:.*?\]\s*', re.DOTALL)
_CRON_HEADER_RE = re.compile(r'^\s*\[Cron delivery:[^\]]*\]\s*', re.MULTILINE)

# Quoted debate lines / quoted snippets — never the speaker's own commitment.
_QUOTED_RES = (
    re.compile(r'"[^"\n]*"'),
    re.compile(r'“[^”\n]*”'),
    re.compile(r'„[^“”\n]*[“”]'),
    re.compile(r'«[^»\n]*»'),
)
_QUOTE_LINE_RE = re.compile(r"^\s*(?:>|»|„).*$")

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text or "") if s and s.strip()]


def _strip_quoted(sentence: str) -> str:
    out = sentence
    for rx in _QUOTED_RES:
        out = rx.sub(" ", out)
    return out


# Gateway-generated turns that are NOT a human speaking: delegation completions,
# cron results, system notes. Filing from these is pure noise.
_INTERNAL_MARKERS = (
    "[ASYNC DELEGATION COMPLETE",
    "INTERNAL NOTIFICATION — generated by the Iskra gateway",
    "INTERNAL NOTIFICATION — generated by the Hermes gateway",
    "[OUT-OF-BAND USER MESSAGE",
    "[System note",
    "--- RESULT ---",
    "Role: cron_run",
    "[Cron delivery:",
)

# Machine status lines inside such a block, even when a marker slipped through.
_META_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:result|delivery target|next scheduled run|duration|"
    r"original goal|context you provided|role|dispatched|job|prompt preview)\s*:",
    re.IGNORECASE)


def is_internal(message: str) -> bool:
    text = message or ""
    if any(marker in text for marker in _INTERNAL_MARKERS):
        return True
    lines = [ln for ln in text.splitlines() if ln.strip()]
    meta = sum(1 for ln in lines if _META_LINE_RE.match(ln))
    return bool(lines) and meta >= max(2, len(lines) // 3)


def _strip_meta(text: str) -> str:
    return "\n".join(ln for ln in (text or "").splitlines() if not _META_LINE_RE.match(ln))


def _strip_context(text: str) -> str:
    """Remove quoted reply context and delivery headers from a message.

    A Telegram reply carries the quoted message inline; those words were not
    just said by the user and must not be mined for commitments (that produced
    a todo whose text was the reminder it was replying to).
    """
    text = _REPLY_CONTEXT_RE.sub(" ", text or "")
    return _CRON_HEADER_RE.sub(" ", text)


def _phrase_index(sentence: str, phrase: str) -> int:
    """Position of a parsed time phrase in the sentence, or -1."""
    low, low_phrase = sentence.lower(), (phrase or "").lower()
    if low_phrase and low_phrase in low:
        return low.find(low_phrase)
    for token in low_phrase.split():
        if len(token) > 2 and token.strip(".,") and token not in ("the", "and", "for"):
            idx = low.find(token)
            if idx >= 0:
                return idx
    return -1


def _due_near_cue(sentence: str, cue_start: int, phrase: str, explicit: bool) -> bool:
    """A clock phrase becomes a due time only when it sits next to the cue.

    "remind me to test it tomorrow" carries a reminder. A passing "it could
    happen next week or next year" inside a longer remark does not — that is
    how an open-ended task got an invented deadline.
    """
    if not explicit:
        return False                      # only an explicit reminder verb carries a clock
    idx = _phrase_index(sentence, phrase)
    if idx < 0:
        return len(sentence) <= 120
    return abs(idx - cue_start) <= 60


def _clean(sentence: str) -> str:
    """Normalized task text. The full sentence is kept — display clips it."""
    text = sentence.strip(" \t-•*_\"'")
    text = re.sub(r"^(?:and|also|btw|oh|ok|okay|so)\b[,\s]*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^(?:please\s+)?remind me (?:to|about|that)\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^(?:podseti me|podsjeti me|påminn mig|paminn mig)\s+(?:da\s+)?", "", text,
                  flags=re.IGNORECASE)
    return " ".join(text.split())


def detect_user(message: str) -> list[tuple[str, str | None]]:
    """[(text, due_iso|None)] for work worth tracking, found in a user message.

    Only a first-person commitment counts. A due time is set only for an
    explicit reminder ("remind me to X tomorrow") and only when the clock
    phrase sits next to that verb. Everything else is captured undated: a date
    mentioned in passing is not a deadline.
    """
    if not message or len(message.strip()) < 8:
        return []
    message = _strip_context(message)
    if not message.strip() or is_internal(message):
        return []
    message = _strip_meta(message)
    out: list[tuple[str, str | None]] = []
    for sentence in _sentences(message):
        raw = sentence.strip()
        if not raw or _QUOTE_LINE_RE.match(raw):
            continue
        if raw.endswith("?") or POLICY_RE.search(raw):
            continue
        reminder = REMINDER_RE.search(raw)
        # A quoted line is somebody else's words, never the speaker's promise.
        body = raw if reminder else _strip_quoted(raw)
        if len(body.strip()) < 8:
            continue
        obligation = future = None
        if not reminder:
            if QUESTION_START_RE.match(body):
                continue      # "should I…" is a question, not a commitment
            if ARGUMENT_RE.search(body) or HYPOTHETICAL_RE.search(body):
                continue      # argument prose, reported speech, hypotheticals
            if NOISE_RE.search(body) or DONE_RE.search(body):
                continue
            obligation = FIRST_PERSON_OBLIGATION_RE.search(body)
            future = FIRST_PERSON_FUTURE_RE.search(body)
            if not (obligation or future):
                continue      # third-person "needs"/"must" is not the speaker's task
            if not REMEDY_RE.search(body):
                continue      # no concrete act named
            when, _phrase = parse_when(body)
            if future and not obligation and not (when or DEFERRAL_RE.search(body)):
                continue      # "I'll try X" without a date is chat about this turn
        text = _clean(body)
        if len(text) < 8:
            continue
        cue = reminder or obligation or future
        due = None
        when, phrase = parse_when(raw)
        if reminder and when and cue and _due_near_cue(raw, cue.start(), phrase, True):
            due = when.isoformat(timespec="seconds")
        out.append((text, due))
    return out


def detect_assistant(response: str) -> list[tuple[str, str | None]]:
    """[(text, due_iso|None)] for work the agent itself deferred.

    Needs a first-person future promise ("I'll …", "I will …") about a concrete
    act, plus a deferral cue (a parsed date, "later", "at some point"). Offers
    ("if you want, I can…"), questions, hypotheticals and explanatory prose are
    skipped. The second tuple element is always None: my own aside never
    schedules a reminder — that is a deliberate todo_add.
    """
    if not response or len(response.strip()) < 12:
        return []
    response = _strip_meta(response)
    out: list[tuple[str, str | None]] = []
    for sentence in _sentences(response):
        raw = sentence.strip()
        if not raw or raw.endswith("?") or POLICY_RE.search(raw):
            continue
        body = _strip_quoted(raw)
        if len(body.strip()) < 12:
            continue
        if QUESTION_START_RE.match(body) or ARGUMENT_RE.search(body):
            continue
        if HYPOTHETICAL_RE.search(body) or NOISE_RE.search(body):
            continue
        if OFFER_RE.search(body) or DONE_RE.search(body):
            continue
        if not FIRST_PERSON_FUTURE_RE.search(body):
            continue
        if not REMEDY_RE.search(body):
            continue
        when, _phrase = parse_when(body)
        if not when and not DEFERRAL_RE.search(body):
            continue
        if not when and IMMEDIATE_RE.search(body):
            continue
        text = _clean(body)
        if len(text) < 12:
            continue
        # Auto-filing never sets a clock: a deferred aside is captured undated.
        # Reminders are created deliberately (todo_add with a real deadline).
        out.append((text, None))
    return out
