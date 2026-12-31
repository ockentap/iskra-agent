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


def _monthly_window(snapshot):
    """The snapshot's ``Monthly`` window, or ``None`` when it reports none."""
    for window in getattr(snapshot, "windows", ()) or ():
        label = str(getattr(window, "label", "") or "").strip().lower()
        if label == "monthly":
            return window
    return None


def _days_until_reset(window) -> str:
    """Whole days left until *window* resets as ``21D`` / ``2D`` / ``1D``; ``""`` when unknown/past.

    Full 24 h periods (floor), never below ``1D`` while time remains, so the last day still reads
    ``1D`` and a past/absent reset drops the suffix silently.
    """
    reset_at = getattr(window, "reset_at", None)
    if reset_at is None:
        return ""
    try:
        remaining = reset_at.timestamp() - time.time()
    except (AttributeError, TypeError, ValueError, OSError):
        return ""
    if remaining <= 0:
        return ""
    days = max(1, int(remaining // 86400))
    return f"{days}D"


def _plan_usage_label(slug: str, snapshot, text: str) -> str:
    """OpenCode Go shows the days left until the monthly window resets: ``18% 21D``.

    Other lanes (and a snapshot without a monthly window/reset) keep the bare percent *text*.
    """
    if str(slug).strip().lower() != "opencode-go" or not text:
        return text
    monthly = _monthly_window(snapshot)
    if monthly is None or getattr(monthly, "used_percent", None) is None:
        return text
    days = _days_until_reset(monthly)
    return f"{_fmt(monthly.used_percent)} {days}" if days else text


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

    Only the provider that served the turn answers (MiniMax M Plan its weekly window, OpenCode Go
    its monthly one): a turn on a provider with no usage API leaves the field empty rather than
    showing another subscription's gauge under this provider's model name. OpenCode Go also gets
    the days left until its monthly window resets as a bare suffix: ``18% 21D``.
    """
    try:
        from agent.account_usage_cache import cached_account_usage, has_account_usage
    except Exception:
        return ""
    minimax = is_minimax_lane(provider, model, base_url)
    serving = str(provider or "").strip().lower()
    candidates = ["minimax-mplan"] if minimax else ([serving] if serving else [])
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
                    return _plan_usage_label(slug, snapshot, text)
        except Exception:
            logger.debug("plan_usage unavailable for %s", slug, exc_info=True)
    return ""
