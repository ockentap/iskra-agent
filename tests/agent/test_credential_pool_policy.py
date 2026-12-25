"""Credential pool policy extension: a plugin policy picks before the strategy, after prepare."""
import pytest

from agent import credential_pool_policy as policy_mod
from agent.credential_pool import CredentialPool, PooledCredential
from agent.credential_pool_policy import CredentialPoolPolicy


@pytest.fixture(autouse=True)
def _clean_policies():
    policy_mod._registry.reset_for_tests()
    policy_mod._discovered = True  # unit tests never trigger plugin discovery
    yield
    policy_mod._registry.reset_for_tests()


def _entry(i, provider="acme"):
    return PooledCredential(provider=provider, id=f"row{i}", label=f"k{i}", source="manual",
                            auth_type="api_key", access_token=f"key-{i}", priority=i)


class Choosing(CredentialPoolPolicy):
    name = "choosing"

    def __init__(self, pick_id, calls):
        self.pick_id, self.calls = pick_id, calls

    def prepare(self, provider, strategy, entries):
        self.calls.append(("prepare", provider, strategy, len(entries)))

    def pick(self, provider, strategy, available):
        self.calls.append(("pick", provider, strategy))
        return next(entry for entry in available if entry.id == self.pick_id)


class Deferring(CredentialPoolPolicy):
    name = "deferring"

    def pick(self, provider, strategy, available):
        return None


class Broken(CredentialPoolPolicy):
    name = "broken"

    def prepare(self, provider, strategy, entries):
        raise RuntimeError("prepare boom")

    def pick(self, provider, strategy, available):
        raise RuntimeError("pick boom")


def test_policy_picks_before_strategy_and_prepare_runs_first():
    calls = []
    policy_mod._registry.register(Choosing("row1", calls))
    pool = CredentialPool("acme", [_entry(0), _entry(1)])
    pool._strategy = "round_robin"
    picks = []
    for _ in range(2):
        entry = pool.select()
        assert entry is not None
        picks.append(entry.id)
    assert picks == ["row1", "row1"]  # the policy overrides rotation
    assert calls[0] == ("prepare", "acme", "round_robin", 2)
    assert ("pick", "acme", "round_robin") in calls


def test_deferring_and_broken_policies_leave_the_strategy_in_charge():
    policy_mod._registry.register(Broken())
    policy_mod._registry.register(Deferring())
    pool = CredentialPool("acme", [_entry(0), _entry(1)])
    pool._strategy = "round_robin"
    picks = []
    for _ in range(2):
        entry = pool.select()
        assert entry is not None
        picks.append(entry.id)
    assert picks == ["row0", "row1"]  # plain round robin
    policy_mod.prepare_pool_policies("acme", "round_robin", list(pool.entries()))


def test_policy_not_consulted_with_a_single_available_entry():
    calls = []
    policy_mod._registry.register(Choosing("row0", calls))
    pool = CredentialPool("acme", [_entry(0)])
    entry = pool.select()
    assert entry is not None and entry.id == "row0"
    assert [call for call in calls if call[0] == "pick"] == []
