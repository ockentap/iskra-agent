"""Credential-pool selection policies contributed by plugins.

A plugin's :class:`CredentialPoolPolicy` decides which pooled credential serves when more than one
is available, before the pool's own ``credential_pool_strategies`` pick. The pool calls
``prepare(provider, strategy, entries)`` outside its lock (network reads, cached by the policy) and
then ``pick(provider, strategy, available)`` on the hot path; returning ``None`` defers to the
built-in strategy. Registered via ``PluginContext.register_credential_pool_policy`` (profile-scoped,
removed on plugin unload) so a policy can read subscription usage per key and lease one key at a time.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from agent.provider_registry import ProviderRegistry, lower_key

logger = logging.getLogger(__name__)


class CredentialPoolPolicy:
    """Base for a plugin-contributed pool selection policy.

    ``name`` is the registry key (plugin-scoped); ``prepare`` must never raise (the pool guards it
    anyway); ``pick`` returns an entry from *available* or None to defer to the built-in strategy.
    """

    name: str = ""

    def prepare(self, provider: str, strategy: str, entries: list[Any]) -> None:
        """Warm whatever ``pick`` reads (usage snapshots); runs before the pool lock is taken."""

    def pick(self, provider: str, strategy: str, available: list[Any]) -> Optional[Any]:
        """Choose one of *available*, or None to let the pool's configured strategy decide."""
        return None


_registry: ProviderRegistry[CredentialPoolPolicy] = ProviderRegistry(
    label="Credential pool policy", provider_cls=CredentialPoolPolicy, logger=logger, normalize=lower_key,
)
_registry.export(globals())


_discovered = False


def _policies() -> list[CredentialPoolPolicy]:
    """Policies visible to the active profile, plus every scoped policy when the scope is unbound.

    A multiplexed gateway selects for a pool whose home is bound as the active profile; a process
    that reaches selection with no scoped home still honours the plugin loaded by the owning home.
    A fresh one-shot process selects credentials before its agent loads tools, so discovery is
    triggered here once: plugins registering a policy are found before the first pick.
    """
    global _discovered
    policies = list(_registry.merged().values())
    if policies or _discovered:
        return policies or _all_scoped()
    _discovered = True
    try:
        from iskra_cli.plugins import discover_plugins
        discover_plugins()
    except Exception as exc:  # health: allow BLE001 -- policy discovery is optional
        logger.debug("credential pool policy discovery failed: %s", exc)
    policies = list(_registry.merged().values())
    return policies or _all_scoped()


def _all_scoped() -> list[CredentialPoolPolicy]:
    seen: dict[int, CredentialPoolPolicy] = {}
    with _registry._lock:
        for scoped in _registry._scoped_providers.values():
            for policy in scoped.values():
                seen[id(policy)] = policy
    return list(seen.values())


def prepare_pool_policies(provider: str, strategy: str, entries: list[Any]) -> None:
    """Let every active policy warm its data for a pick. Never raises."""
    for policy in _policies():
        try:
            policy.prepare(provider, strategy, entries)
        except Exception as exc:  # health: allow BLE001 -- a policy is an optimization, never a gate
            logger.debug("credential pool policy %s prepare failed for %s: %s", policy.name, provider, exc)


def pick_with_pool_policies(provider: str, strategy: str, available: list[Any]) -> Optional[Any]:
    """First policy answer that is one of *available*; None defers to the pool's strategy."""
    for policy in _policies():
        try:
            picked = policy.pick(provider, strategy, available)
        except Exception as exc:  # health: allow BLE001 -- a broken policy must not break selection
            logger.debug("credential pool policy %s pick failed for %s: %s", policy.name, provider, exc)
            continue
        if picked is not None and any(picked is entry for entry in available):
            return picked
    return None
