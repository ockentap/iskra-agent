"""The rebrand must never mint a hostname that does not resolve.

The identifier pass rewrote real upstream hosts into Iskra spellings
(hermesagent.com -> iskraagent.com, hermes-agent.nousresearch.com ->
iskra-agent.nousresearch.com, hermes-assets.nousresearch.com ->
iskra-assets.nousresearch.com). Iskra owns no `nousresearch.com` subdomain and
no `.com` lookalike, so each one is a dead link. Two things keep that from
coming back:

* `iskra_shape.FROZEN` holds the upstream spellings, so the token swap leaves
  them alone instead of creating the Iskra variants.
* `iskra_rebrand.FORBIDDEN_PATTERNS` fails `--check` if a dead spelling is in
  the tree anyway (a hand edit, or a merge that predates the freeze).
"""
from __future__ import annotations

import pytest

from scripts import iskra_rebrand, iskra_shape


DEAD = [
    "https://iskraagent.com/docs",
    "https://iskra-agent.com/",
    "https://iskra_agent.com/install.sh",
    "https://iskra-agent.nousresearch.com/install.sh",
    "https://iskra-assets.nousresearch.com/releases/canary/index.html",
    "https://iskra.nousresearch.com/install.ps1",
]

# Real hosts and module paths that must keep matching nothing.
ALIVE = [
    "https://ockentap.github.io/iskra-agent/docs",
    "https://github.com/ockentap/iskra-agent",
    "https://portal.nousresearch.com/",
    "https://telemetry.nousresearch.com/",
    "https://config-config.nousresearch.com/",
    "https://inference-api.nousresearch.com/",
    "https://hermes-assets.nousresearch.com/upstream/sha256/abc",
    "https://hermesagent.com/docs",
    "from iskra_agent.compat.paths import current_path",
    "import iskra_agent.compat.loaded_modules",
]


@pytest.mark.parametrize("text", DEAD)
def test_the_guard_reports_every_dead_spelling(tmp_path, monkeypatch, text):
    (tmp_path / "doc.md").write_text(f"{text}\n", encoding="utf-8")
    monkeypatch.setattr(iskra_rebrand, "ROOT", tmp_path)
    hits = iskra_rebrand._forbidden_hits()
    assert [line for _, line, _ in hits] == [1], hits


@pytest.mark.parametrize("text", ALIVE)
def test_the_guard_leaves_real_hosts_and_module_paths_alone(tmp_path, monkeypatch, text):
    (tmp_path / "doc.md").write_text(f"{text}\n", encoding="utf-8")
    monkeypatch.setattr(iskra_rebrand, "ROOT", tmp_path)
    assert iskra_rebrand._forbidden_hits() == []


@pytest.mark.parametrize("host", [
    "hermesagent.com",
    "hermes-agent.nousresearch.com",
    "hermes-assets.nousresearch.com",
])
def test_the_token_swap_freezes_upstream_hosts(host):
    for direction in (True, False):
        assert iskra_shape.swap_text(host, to_fork=direction) == host
    # ... while the identifiers around them still swap.
    assert iskra_shape.swap_text("hermes_cli/plugin_catalog.py", to_fork=True) == \
        "iskra_cli/plugin_catalog.py"
