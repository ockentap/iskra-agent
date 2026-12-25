"""Usage-aware round_robin: fill the key with the most usable allowance left."""
import time

import pytest

from agent import credential_pool_usage as usage
from agent.credential_pool import CredentialPool, PooledCredential


def _entry(i, key):
    return PooledCredential(
        provider="opencode-go", id=f"row{i}", label=f"key{i}", source="manual",
        auth_type="api_key", access_token=key, priority=i,
    )


@pytest.fixture(autouse=True)
def _clean_cache():
    usage._cache.clear()
    usage._inflight.clear()
    yield
    usage._cache.clear()
    usage._inflight.clear()


def _seed(key, *, weekly, monthly, age=0.0):
    usage._cache[usage._cache_key("opencode-go", key)] = (
        time.monotonic() - age, {"weekly": weekly, "monthly": monthly})


def test_remaining_takes_the_tighter_of_weekly_and_monthly():
    assert usage.remaining_monthly_percent({"weekly": 20, "monthly": 10}) == 40.0
    assert usage.remaining_monthly_percent({"weekly": 0, "monthly": 80}) == 20.0
    assert usage.remaining_monthly_percent({"weekly": 100, "monthly": 50}) == 0.0
    assert usage.remaining_monthly_percent({"monthly": 30}) == 70.0


def test_pick_prefers_the_emptier_key():
    a, b = _entry(0, "keyA"), _entry(1, "keyB")
    _seed("keyA", weekly=80, monthly=40)   # 10 monthly-units left
    _seed("keyB", weekly=5, monthly=2)     # ~47.5 left
    assert usage.pick_best("opencode-go", [a, b]) is b
    assert usage.pick_best("opencode-go", [b, a]) is b


def test_equal_headroom_keeps_pool_order_so_rotation_alternates():
    a, b = _entry(0, "keyA"), _entry(1, "keyB")
    _seed("keyA", weekly=20, monthly=10)
    _seed("keyB", weekly=20, monthly=10)
    assert usage.pick_best("opencode-go", [a, b]) is a
    assert usage.pick_best("opencode-go", [b, a]) is b


def test_unknown_or_stale_usage_falls_back_to_pool_order():
    a, b = _entry(0, "keyA"), _entry(1, "keyB")
    _seed("keyA", weekly=80, monthly=40)
    assert usage.pick_best("opencode-go", [a, b]) is None          # keyB never fetched
    _seed("keyA", weekly=80, monthly=40, age=usage.USAGE_STALE_S + 5)
    _seed("keyB", weekly=5, monthly=2, age=usage.USAGE_STALE_S + 5)
    assert usage.pick_best("opencode-go", [a, b]) is None
    assert usage.pick_best("openrouter", [a, b]) is None            # unsupported provider


def test_round_robin_select_uses_usage_and_alternates_on_ties(tmp_path, monkeypatch):
    a, b = _entry(0, "keyA"), _entry(1, "keyB")
    pool = CredentialPool("opencode-go", [a, b])
    pool._strategy = "round_robin"
    monkeypatch.setattr(usage, "prewarm", lambda *args, **kwargs: None)
    _seed("keyA", weekly=90, monthly=45)   # 5 monthly-units left
    _seed("keyB", weekly=10, monthly=5)    # 45 left
    picks = []
    for _ in range(3):
        entry = pool.select()
        assert entry is not None
        picks.append(entry.id)
    assert picks == ["row1", "row1", "row1"]  # same headroom every time: the emptier key wins
    _seed("keyA", weekly=10, monthly=5)
    pool2 = CredentialPool("opencode-go", [a, b])
    pool2._strategy = "round_robin"
    ties = []
    for _ in range(4):
        entry = pool2.select()
        assert entry is not None
        ties.append(entry.id)
    assert ties == ["row0", "row1", "row0", "row1"]
