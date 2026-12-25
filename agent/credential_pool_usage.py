"""Usage-aware key rotation for ``round_robin`` pools.

Some subscription providers meter usage per key as percent-of-window (for OpenCode Go:
``rolling`` / ``weekly`` / ``monthly``) and cap the weekly window at a share of the monthly
quota (Go: 50%). A pool that alternates keys per *request* splits traffic evenly but not
usage — a model mix, a free SKU, or one key benched for a window leaves one key at 80%
and the other at 0%. Under ``round_robin`` Iskra therefore fills the key with the most
usable allowance left (measured from the provider's own usage endpoint), so the keys stay
level, hit their weekly caps together, and both are burned before the billing cycle ends.

The endpoint is read per key, cached in-process and refreshed in the background:
a pick never blocks on more than a first-sight bounded join. Unknown usage (fetch failed,
unsupported provider) falls back to the plain pool order, which still rotates on ties.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Any, Optional

logger = logging.getLogger("agent.credential_pool")

USAGE_URL = "https://opencode.ai/zen/go/v1/usage"
# A snapshot younger than this is used as-is; older starts a background refresh.
USAGE_TTL_S = 120.0
# A snapshot older than this is not trusted for a pick (plain order decides instead).
USAGE_STALE_S = 900.0
# First sight of a key in this process: how long a pick waits for its usage.
FIRST_FETCH_WAIT_S = 1.5
HTTP_TIMEOUT_S = 5.0
# OpenCode Go's weekly window holds 50% of the monthly quota (docs: 5h = 20%, weekly = 50%).
WEEKLY_SHARE_OF_MONTHLY = 0.5
SUPPORTED_USAGE_PROVIDERS = frozenset({"opencode-go"})

_cache: dict[str, tuple[float, dict[str, float]]] = {}
_lock = threading.Lock()
_inflight: set[str] = set()


def _cache_key(provider: str, api_key: str) -> str:
    return f"{provider}:{hashlib.sha256(api_key.encode('utf-8')).hexdigest()[:16]}"


def _fetch(provider: str, api_key: str) -> Optional[dict[str, float]]:
    """Window percents for one key, or None. Never raises."""
    if provider not in SUPPORTED_USAGE_PROVIDERS or not api_key:
        return None
    try:
        import httpx
        from iskra_cli.version_info import iskra_user_agent
        headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json",
                   "User-Agent": iskra_user_agent("IskraAgent")}
        with httpx.Client(timeout=HTTP_TIMEOUT_S) as client:
            response = client.get(USAGE_URL, headers=headers)
            response.raise_for_status()
            usage = (response.json() or {}).get("usage") or {}
    except Exception as exc:  # health: allow BLE001 -- a failed usage read degrades to the plain order
        logger.debug("%s usage fetch failed: %s", provider, exc)
        return None
    windows: dict[str, float] = {}
    for name in ("rolling", "weekly", "monthly"):
        window = usage.get(name)
        if isinstance(window, dict) and window.get("percent") is not None:
            try:
                windows[name] = float(window["percent"])
            except (TypeError, ValueError):
                continue
    return windows or None


def _snapshot(provider: str, key: str) -> Optional[tuple[float, dict[str, float]]]:
    """(age seconds, windows) for one key from the cache, or None."""
    record = _cache.get(_cache_key(provider, key))
    if record is None:
        return None
    fetched_at, windows = record
    return time.monotonic() - fetched_at, windows


def remaining_monthly_percent(windows: dict[str, float]) -> float:
    """Usable allowance left for a key, in monthly-percent units.

    The next cap the key would hit is whichever is closer: its own monthly quota, or its
    weekly allowance converted to monthly units (a weekly 100% is half the monthly quota).
    """
    monthly = windows.get("monthly")
    weekly = windows.get("weekly")
    left = 100.0 if monthly is None else max(0.0, 100.0 - monthly)
    if weekly is not None:
        left = min(left, max(0.0, 100.0 - weekly) * WEEKLY_SHARE_OF_MONTHLY)
    return left


def _refresh_one(provider: str, key: str) -> None:
    ck = _cache_key(provider, key)
    with _lock:
        if ck in _inflight:
            return
        _inflight.add(ck)
    try:
        windows = _fetch(provider, key)
    finally:
        with _lock:
            _inflight.discard(ck)
    if windows is not None:
        with _lock:
            _cache[ck] = (time.monotonic(), windows)


def prewarm(provider: str, keys: list[str], *, wait_missing_s: float = 0.0) -> None:
    """Refresh usage snapshots that are missing or older than ``USAGE_TTL_S`` in the background.

    ``wait_missing_s`` bounds how long the caller waits for a key seen for the first time in
    this process (joined on every missing key together, not one after another).
    """
    if provider not in SUPPORTED_USAGE_PROVIDERS or not keys:
        return
    started: list[threading.Thread] = []
    missing = False
    for key in keys:
        if not key:
            continue
        snap = _snapshot(provider, key)
        if snap is not None and snap[0] <= USAGE_TTL_S:
            continue
        if snap is None:
            missing = True
        from agent.memory_provider import spawn_context_thread
        thread = spawn_context_thread(_refresh_one, name="credential-pool-usage", args=(provider, key))
        thread.start()
        started.append(thread)
    if wait_missing_s > 0 and missing:
        deadline = time.monotonic() + wait_missing_s
        for thread in started:
            thread.join(max(0.0, deadline - time.monotonic()))


def pick_best(provider: str, available: list[Any]) -> Optional[Any]:
    """The available entry with the most usable allowance left, or None when usage is unknown.

    Equal headroom keeps ``available`` order, which the pool's rotation alternates on ties.
    """
    if provider not in SUPPORTED_USAGE_PROVIDERS or len(available) < 2:
        return None
    scored: list[tuple[float, Any]] = []
    for entry in available:
        key = str(getattr(entry, "runtime_api_key", "") or "")
        snap = _snapshot(provider, key) if key else None
        if snap is None or snap[0] > USAGE_STALE_S:
            return None
        scored.append((remaining_monthly_percent(snap[1]), entry))
    return max(scored, key=lambda pair: pair[0])[1]
