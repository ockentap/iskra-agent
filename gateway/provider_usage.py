"""Subscription usage for the footer's optional ``plan_usage`` field.

Only a provider that exposes a usage API can answer. Today that is ``opencode-go``:
its provider profile (``plugins/model-providers/opencode-zen``) implements
``fetch_account_usage`` against ``GET https://opencode.ai/zen/go/v1/usage``, which
returns percent-consumed windows (``rolling`` / ``weekly`` / ``monthly``).

The footer must never stall or break a reply, so this module is cache-first:

* a snapshot younger than ``_CACHE_TTL_S`` renders immediately (the same in-process
  cache ``/usage`` and the model picker fill, so a manual check also feeds the footer);
* otherwise the value already cached renders while a daemon thread refreshes it;
* only the first sighting of a provider in this process waits briefly (bounded) so the
  very first reply after a gateway restart still shows a number.

Every failure path returns ``""`` — the field disappears instead of the reply breaking.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

# Usage windows move in minutes, not seconds: a 5-minute-old number is still the truth.
_CACHE_TTL_S = 300.0
# First sighting only: long enough for one API round-trip, short enough not to be felt.
_FIRST_FETCH_JOIN_S = 4.0
# Providers known to implement a usage fetcher (a plugin registry miss must not hide them).
_KNOWN_USAGE_PROVIDERS = frozenset({"opencode-go", "minimax-mplan"})
# The subscription the owner tracks regardless of which model answered this turn. Tried
# only after the serving provider, so a provider with its own usage keeps its slot.
_FALLBACK_PROVIDERS: tuple[str, ...] = ("opencode-go",)


_attempted: set[tuple[str, str]] = set()


def _fresh(snapshot) -> bool:
    try:
        age = time.time() - snapshot.fetched_at.timestamp()
    except (AttributeError, TypeError, ValueError, OSError, OverflowError):
        return False
    return 0 <= age <= _CACHE_TTL_S


def _pick_percent(snapshot) -> str:
    """Percent consumed of the window that matters, else the fullest reported one.

    The monthly subscription window is the one the owner asked to see; weekly and rolling
    are fallbacks for a provider (or a plan) that reports no monthly window.
    """
    windows = {}
    for window in getattr(snapshot, "windows", ()) or ():
        label = str(getattr(window, "label", "") or "").strip().lower()
        if label and getattr(window, "used_percent", None) is not None:
            windows[label] = window
    for label in ("monthly", "weekly", "rolling window", "rolling"):
        window = windows.get(label)
        if window is not None:
            return _fmt(getattr(window, "used_percent", None))
    values = [getattr(w, "used_percent", None) for w in windows.values()]
    values = [v for v in values if v is not None]
    return _fmt(max(values)) if values else ""


def _fmt(value) -> str:
    try:
        return f"{max(0.0, min(100.0, float(value))):.0f}%"
    except (TypeError, ValueError):
        return ""


def _refresh(slug: str) -> None:
    from iskra_constants import iskra_home_key
    from agent.account_usage_cache import refresh_account_usage_async

    threads = refresh_account_usage_async([slug])
    # Snapshots are per profile home (see account_usage_cache._key), so the "first
    # sighting waits briefly" rule must be too. A process-wide set keyed by slug alone
    # let the first profile served by a multiplex gateway consume the join budget and
    # left every other profile's first reply without the gauge.
    sighting = (iskra_home_key(), slug)
    if sighting not in _attempted:
        _attempted.add(sighting)
        # First sighting in this process: wait out one bounded fetch so the reply carries data.
        deadline = time.monotonic() + _FIRST_FETCH_JOIN_S
        for thread in threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(remaining)


def _candidates(provider: Optional[str]) -> list[str]:
    """The serving provider first, then the subscriptions worth showing whatever answered."""
    if not str(provider or "").strip():
        return []
    out: list[str] = []
    for raw in (provider, *_FALLBACK_PROVIDERS):
        slug = str(raw or "").strip().lower()
        if slug and slug not in out:
            out.append(slug)
    return out


def is_minimax_lane(provider: Optional[str] = None, model: Optional[str] = None,
                    base_url: Optional[str] = None) -> bool:
    """True when the turn is served by the MiniMax M Plan lane (``custom:minimax-mplan``).

    A custom provider surfaces as provider ``custom`` with its endpoint in ``base_url``, and the
    model ``DeepSeek-Flash`` exists on that lane only, so any of the three identifies it.
    """
    blob = " ".join(str(x or "") for x in (provider, base_url)).lower()
    if "minimax" in blob:
        return True
    return str(model or "").strip().lower() == "deepseek-flash"


def plan_usage_text(provider: Optional[str], model: Optional[str] = None,
                    base_url: Optional[str] = None) -> str:
    """Percent consumed of the plan window (``"54%"``), or ``""`` when unknown.

    A serving provider with a usage API wins (MiniMax M Plan answers its weekly window). Otherwise
    the fallback subscription (OpenCode Go) answers: switching this chat to a local or
    third-party model must not blank the gauge the owner tracks.
    """
    try:
        from agent.account_usage_cache import cached_account_usage, has_account_usage
    except Exception:
        return ""
    serving = str(provider or "").strip().lower()
    minimax = is_minimax_lane(provider, model, base_url)
    candidates = ["minimax-mplan"] if minimax else _candidates(provider)
    for slug in candidates:
        try:
            if not has_account_usage(slug) and slug not in _KNOWN_USAGE_PROVIDERS:
                continue
            snapshot = cached_account_usage(slug)
            if snapshot is None or not _fresh(snapshot):
                _refresh(slug)
                snapshot = cached_account_usage(slug)
            if snapshot is not None:
                text = _pick_percent(snapshot)
                if text:
                    if minimax:
                        return text
                    # Raw number when it is the turn's own plan; "go" when another provider
                    # answered and this is the tracked subscription instead.
                    if slug == serving or slug == serving.rsplit(":", 1)[-1]:
                        return text
                    return f"go {text}"
        except Exception:
            logger.debug("plan_usage unavailable for %s", slug, exc_info=True)
    return ""
