"""Fork defaults: the first-boot plugin install the Hermes image relies on for dynmem."""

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
    monkeypatch.setattr(fork_defaults, "template_dir", lambda: tmp_path / "templates")
    monkeypatch.setattr(fork_defaults, "template_cron_jobs", list)
    monkeypatch.setattr(fork_defaults, "template_scripts", list)
    monkeypatch.setattr(fork_defaults, "template_memory_files", list)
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
    installs = [c for c in calls if c[0][1:3] == ["plugins", "install"]]
    assert [c[0][3] for c in installs] == ["memory-shaper", "other-plugin"]
    assert installs[0][0][4:] == ["--ref", "a" * 40, "--yes-deps", "--enable"]
    assert installs[0][1]["env"]["HERMES_HOME"] == str(home)
    # dynmem starts on the tiered profile with memcheck on.
    settings = [(c[0][-2], c[0][-1]) for c in calls if c[0][1:3] == ["config", "set"]]
    assert ("plugins.entries.dynmem.settings.profile", "tokens") in settings
    assert ("plugins.entries.dynmem.settings.memcheck.enabled", "true") in settings
    recorded = fork_defaults.settled(home)
    assert set(recorded) >= {"memory-shaper", "other-plugin"}
    assert recorded["memory-shaper"]["how"] == "installed"

    # Second pass: both names are settled, nothing installs again.
    calls.clear()
    assert fork_defaults.ensure([home], runner=runner) == 0
    assert [c for c in calls if c[0][1:3] == ["plugins", "install"]] == []


def test_present_plugin_is_recorded_without_reinstalling(layout):
    home, *_ = layout
    (home / "plugins" / "dynmem").mkdir(parents=True)
    (home / "plugins" / "other-plugin").mkdir(parents=True)
    calls = []
    fork_defaults.ensure([home], runner=lambda *a, **k: (calls.append(a), SimpleNamespace(returncode=0, stdout=""))[1])
    assert [c for c in calls if c[1:3] == ["plugins", "install"]] == []
    assert fork_defaults.settled(home)["memory-shaper"]["how"] == "present"


def test_failed_install_is_retried_next_boot(layout):
    home, *_ = layout

    def failing(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="clone failed")

    assert fork_defaults.ensure([home], runner=failing) == 2
    assert fork_defaults.settled(home) == {}

    calls = []
    assert fork_defaults.ensure([home], runner=lambda c, **k: (calls.append(c), SimpleNamespace(returncode=0, stdout=""))[1]) == 0
    assert len([c for c in calls if c[1:3] == ["plugins", "install"]]) == 2


def test_kill_switch(layout, monkeypatch):
    home, *_ = layout
    monkeypatch.setenv("HERMES_FORK_DEFAULTS", "0")
    calls = []
    assert fork_defaults.ensure([home], runner=lambda *a, **k: calls.append(a)) == 0
    assert calls == []


def test_template_plugins_are_copied_and_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(fork_defaults, "template_cron_jobs", list)
    monkeypatch.setattr(fork_defaults, "template_scripts", list)
    monkeypatch.setattr(fork_defaults, "template_memory_files", list)
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (catalog / fork_defaults.DEFAULTS_FILE).write_text("", encoding="utf-8")
    source = tmp_path / "templates" / "command-gate"
    source.mkdir(parents=True)
    (source / "plugin.yaml").write_text("name: command-gate\n", encoding="utf-8")
    (source / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(fork_defaults, "catalog_dir", lambda: catalog)
    monkeypatch.setattr(fork_defaults, "template_dir", lambda: tmp_path / "templates")

    home = tmp_path / "home"
    home.mkdir()
    calls = []

    def runner(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="")

    assert fork_defaults.ensure([home], runner=runner) == 0
    assert (home / "plugins" / "command-gate" / "plugin.yaml").is_file()
    assert calls and calls[0][1:3] == ["plugins", "enable"]
    assert fork_defaults.settled(home)["command-gate"]["how"] == "copied"

    calls.clear()
    assert fork_defaults.ensure([home], runner=runner) == 0
    assert [c for c in calls if c[1:3] in (["plugins", "install"],)] == []


def test_template_copy_failure_is_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(fork_defaults, "template_cron_jobs", list)
    monkeypatch.setattr(fork_defaults, "template_scripts", list)
    monkeypatch.setattr(fork_defaults, "template_memory_files", list)
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (catalog / fork_defaults.DEFAULTS_FILE).write_text("", encoding="utf-8")
    source = tmp_path / "templates" / "todos"
    source.mkdir(parents=True)
    (source / "plugin.yaml").write_text("name: todos\n", encoding="utf-8")
    monkeypatch.setattr(fork_defaults, "catalog_dir", lambda: catalog)
    monkeypatch.setattr(fork_defaults, "template_dir", lambda: tmp_path / "templates")

    home = tmp_path / "home"
    home.mkdir()

    def failing(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="enable refused")

    assert fork_defaults.ensure([home], runner=failing) == 1
    assert not (home / "plugins" / "todos").exists(), "a failed enable must not leave a disabled copy"
    assert fork_defaults.settled(home) == {}


def test_template_cron_jobs_are_created(tmp_path, monkeypatch):
    monkeypatch.setattr(fork_defaults, "template_dir", lambda: tmp_path / "templates")
    monkeypatch.setattr(fork_defaults, "template_scripts", list)
    monkeypatch.setattr(fork_defaults, "template_memory_files", list)
    monkeypatch.setattr(fork_defaults, "template_cron_jobs", lambda: [{
        "name": "memory-integrity-nightly",
        "schedule": "0 3 * * *",
        "prompt": "run the checker",
        "skills": ["memory-integrity-checker"],
    }])
    home = tmp_path / "home"
    home.mkdir()
    calls = []

    def runner(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="")

    assert fork_defaults.ensure([home], runner=runner) == 0
    cron_calls = [c for c in calls if c[1:3] == ["cron", "create"]]
    assert len(cron_calls) == 1
    assert cron_calls[0][3] == "0 3 * * *" and "--name" in cron_calls[0]
    assert fork_defaults.settled(home)["cron:memory-integrity-nightly"]["how"] == "created"

    calls.clear()
    assert fork_defaults.ensure([home], runner=runner) == 0
    assert [c for c in calls if c[1:3] == ["cron", "create"]] == []


def test_memory_seed_is_written_once(tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    (seed / "memories").mkdir(parents=True)
    (seed / "memories" / "MEMORY.md").write_text("# index\n")
    (seed / "memories" / "how-to-write-memories.md").write_text("guide\n")
    monkeypatch.setattr(fork_defaults, "template_dir", lambda: tmp_path / "templates")
    monkeypatch.setattr(fork_defaults, "template_scripts", list)
    monkeypatch.setattr(fork_defaults, "template_cron_jobs", list)
    monkeypatch.setattr(fork_defaults, "template_memory_files",
                        lambda: sorted((seed / "memories").rglob("*.md")))
    home = tmp_path / "home"
    home.mkdir()
    calls = []
    fork_defaults.ensure([home], runner=lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(returncode=0, stdout=""))
    assert (home / "memories" / "MEMORY.md").is_file()
    assert (home / "memories" / "how-to-write-memories.md").is_file()
    assert fork_defaults.settled(home)["memory:how-to-write-memories.md"]["how"] == "seeded"

    # A home that already has an index is left alone; the seed must not overwrite it.
    (home / "memories" / "MEMORY.md").write_text("user index\n")
    fork_defaults.ensure([home], runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=""))
    assert (home / "memories" / "MEMORY.md").read_text() == "user index\n"


def test_memory_seed_resolves_the_memories_path(tmp_path, monkeypatch):
    seed = tmp_path / "seed" / "memories"
    seed.mkdir(parents=True)
    (seed / "MEMORY.md").write_text(
        "# Dynamic Memory Index — dynmem\n"
        "# All memories are located in: <MEMORIES_DIR>\n"
        "keyword,keyword,keyword → file.md\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(fork_defaults, "template_dir", lambda: tmp_path / "templates")
    monkeypatch.setattr(fork_defaults, "template_scripts", list)
    monkeypatch.setattr(fork_defaults, "template_cron_jobs", list)
    monkeypatch.setattr(fork_defaults, "template_memory_files",
                        lambda: sorted(seed.rglob("*.md")))
    home = tmp_path / "home"
    home.mkdir()
    assert fork_defaults.ensure(
        [home], runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="")) == 0
    text = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    assert "<MEMORIES_DIR>" not in text
    assert f"# All memories are located in: {home / 'memories'}" in text


def test_shipped_memory_seed_is_a_clean_index():
    """The seed must not ship the retired Related-edge convention, a dead
    example route, or a header that predates the !!! marker."""
    memdir = Path(__file__).resolve().parents[2] / "memory-seed" / "memories"
    text = (memdir / "MEMORY.md").read_text(encoding="utf-8")
    assert "Related memories" not in text
    assert "!!!" in text and "standing rule" in text
    assert "TEMPLATE —" not in text

    lines = text.splitlines()
    template = next(
        i for i, line in enumerate(lines)
        if line.strip().startswith("keyword,keyword,keyword")
    )
    for line in lines[template + 1:]:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        assert " → " in s, f"seed body line is not a route: {s}"
        target = s.rsplit(" → ", 1)[1].strip()
        assert (memdir / target).is_file(), f"seed index points at missing {target}"

    archive = (memdir / "archived memories" / "archived-memories.md").read_text(encoding="utf-8")
    in_index = False
    for line in archive.splitlines():
        s = line.strip()
        if s.startswith("## "):
            in_index = s == "## Archive index"
            continue
        if not in_index or not s or s.startswith("#"):
            continue
        assert " → " in s, f"archive body line is not a route: {s}"
        target = s.rsplit(" → ", 1)[1].strip()
        assert (memdir / "archived memories" / target).is_file(), \
            f"archive index points at missing {target}"
