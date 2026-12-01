"""Fork defaults: the first-boot plugin install the Iskra image relies on for dynmem."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import fork_defaults


@pytest.fixture()
def layout(tmp_path, monkeypatch):
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (catalog / fork_defaults.DEFAULTS_FILE).write_text(
        "# comment\n\n  memory-shaper  # trailing note\nother-plugin\n", encoding="utf-8")
    monkeypatch.setattr(fork_defaults, "catalog_dir", lambda: catalog)
    entry = SimpleNamespace(name="memory-shaper", sha="a" * 40, subdir="plugin/dynmem")
    other = SimpleNamespace(name="other-plugin", sha="b" * 40, subdir="")
    import hermes_cli.plugin_catalog as pc
    monkeypatch.setattr(pc, "find_catalog_entry_for_user",
                        lambda name: {"memory-shaper": entry, "other-plugin": other}.get(name))
    home = tmp_path / "home"
    home.mkdir()
    return home, entry, other


def test_names_skips_comments_and_blanks(layout):
    assert fork_defaults.names() == ["memory-shaper", "other-plugin"]


def test_installs_once_then_records(layout):
    home, *_ = layout
    calls = []

    def runner(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stdout="ok")

    assert fork_defaults.ensure([home], runner=runner) == 0
    assert [c[0][3] for c in calls] == ["memory-shaper", "other-plugin"]
    assert calls[0][0][4:] == ["--ref", "a" * 40, "--yes-deps", "--enable"]
    assert calls[0][1]["env"]["HERMES_HOME"] == str(home)
    recorded = fork_defaults.settled(home)
    assert set(recorded) == {"memory-shaper", "other-plugin"}
    assert recorded["memory-shaper"]["how"] == "installed"

    # Second pass: both names are settled, nothing runs.
    assert fork_defaults.ensure([home], runner=runner) == 0
    assert len(calls) == 2


def test_present_plugin_is_recorded_without_reinstalling(layout):
    home, *_ = layout
    (home / "plugins" / "dynmem").mkdir(parents=True)
    (home / "plugins" / "other-plugin").mkdir(parents=True)
    calls = []
    fork_defaults.ensure([home], runner=lambda *a, **k: calls.append(a))
    assert calls == []
    assert fork_defaults.settled(home)["memory-shaper"]["how"] == "present"


def test_failed_install_is_retried_next_boot(layout):
    home, *_ = layout

    def failing(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="clone failed")

    assert fork_defaults.ensure([home], runner=failing) == 2
    assert fork_defaults.settled(home) == {}

    calls = []
    assert fork_defaults.ensure([home], runner=lambda c, **k: (calls.append(c), SimpleNamespace(returncode=0, stdout=""))[1]) == 0
    assert len(calls) == 2


def test_kill_switch(layout, monkeypatch):
    home, *_ = layout
    monkeypatch.setenv("HERMES_FORK_DEFAULTS", "0")
    calls = []
    assert fork_defaults.ensure([home], runner=lambda *a, **k: calls.append(a)) == 0
    assert calls == []
