"""First-boot installs for the plugins the Iskra fork treats as part of the product.

Iskra installs catalog entries flagged ``default: true`` automatically, but that flag is
restricted to the official/verified tiers, and dynmem (catalog entry ``memory-shaper``) is a
community-tier entry maintained in this fork. This module installs the names listed in
``plugin-catalog/fork-defaults.txt`` into the default home once per home, at the catalog's
pinned sha, then enables them — the same install path a user runs by hand.

A marker under ``$ISKRA_HOME/state/fork-defaults.json`` records a settled name, so a plugin
the user later removes or disables is never reinstalled, and a failed attempt is retried on
the next boot. ``ISKRA_FORK_DEFAULTS=0`` turns the whole pass off.

Runs from the Docker stage2 hook before the gateway starts; off-image callers can run
``python -m iskra_cli.fork_defaults ensure`` themselves.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

DEFAULTS_FILE = "fork-defaults.txt"
MARKER_NAME = "fork-defaults.json"
INSTALL_TIMEOUT = 300
TEMPLATE_DIR_NAME = "plugin-templates"
TEMPLATE_SCRIPTS_DIR = "template-scripts"
MEMORY_SEED_DIR = "memory-seed"
TEMPLATE_CRON_FILE = "template-cron/jobs.json"

# Settings each fork default starts with, applied right after its install. Keys are catalog
# entry names (memory-shaper) or shipped template names; values are (config key, value)
# pairs handed to `iskra config set`.
ENTRY_SETTINGS: dict[str, tuple[tuple[str, str], ...]] = {
    "memory-shaper": (
        ("plugins.entries.dynmem.settings.profile", "tokens"),
        ("plugins.entries.dynmem.settings.memcheck.enabled", "true"),
    ),
    "memnotify": (
        ("plugins.entries.memnotify.allow_platform_actions", "true"),
    ),
    "live-message": (
        ("plugins.entries.live-message.allow_tool_override", "false"),
    ),
    "watch-for": (
        ("plugins.entries.watch-for.allow_gateway_injection", "true"),
    ),
}

# Bundled (in-tree, under `plugins/`) plugins every fresh home turns on. They are not copied
# by the template pass — the code ships with the package — only added to plugins.enabled.
BUNDLED_DEFAULTS: tuple[str, ...] = (
    "cron-hardening",
)


def catalog_dir() -> Path:
    from iskra_cli.plugin_catalog import get_catalog_dir
    return get_catalog_dir()


def names() -> list[str]:
    """Plugin names listed in ``plugin-catalog/fork-defaults.txt`` (comments/blank lines skipped)."""
    path = catalog_dir() / DEFAULTS_FILE
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return []
    out: list[str] = []
    for line in raw.splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            out.append(name)
    return out


def _marker_path(home: Path) -> Path:
    return home / "state" / MARKER_NAME


def settled(home: Path) -> dict:
    try:
        data = json.loads(_marker_path(home).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _record(home: Path, name: str, sha: str, how: str) -> None:
    data = settled(home)
    data[name] = {"at": int(time.time()), "sha": sha, "how": how}
    path = _marker_path(home)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        print(f"[fork-defaults] warning: could not write {path}: {exc}", file=sys.stderr)


def _plugin_dirname(entry) -> str:
    """Directory the install lands in under ``<home>/plugins`` (subdir basename, else the name)."""
    subdir = (getattr(entry, "subdir", "") or "").strip().rstrip("/")
    return Path(subdir).name if subdir else entry.name


def template_dir() -> Path:
    from iskra_cli._startup_fast import project_root_str
    return Path(project_root_str()) / TEMPLATE_DIR_NAME


def template_plugins() -> list[Path]:
    """Plugin directories shipped in ``plugin-templates/`` that a fresh home should get."""
    root = template_dir()
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "plugin.yaml").is_file())


def _plugins_command(args: list[str]) -> list[str]:
    exe = Path(sys.executable).with_name("iskra")
    return [str(exe) if exe.exists() else "iskra", *args]


def _run_iskra(home: Path, args: list[str], runner, timeout: int = INSTALL_TIMEOUT) -> bool:
    env = dict(os.environ)
    env["ISKRA_HOME"] = str(home)
    env.setdefault("HOME", str(home))
    try:
        proc = runner(_plugins_command(args), cwd=str(home), env=env, timeout=timeout,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[fork-defaults] {' '.join(args[:2])}: failed: {exc}", file=sys.stderr)
        return False
    if proc.returncode != 0:
        tail = (proc.stdout or "").strip().splitlines()[-3:]
        print(f"[fork-defaults] {' '.join(args[:2])}: exited {proc.returncode}: {' / '.join(tail)}",
              file=sys.stderr)
        return False
    return True


def _apply_entry_settings(home: Path, name: str, runner) -> None:
    for key, value in ENTRY_SETTINGS.get(name, ()):
        _run_iskra(home, ["config", "set", key, value], runner, timeout=120)


def _plugins_lists(home: Path) -> tuple[set[str], set[str]]:
    """(enabled, disabled) plugin names from the home's config.yaml; empty on any read error."""
    try:
        from iskra_cli.config_backend import read_config_doc
        cfg = read_config_doc(home / "config.yaml") or {}
        plugins = cfg.get("plugins") or {}
        enabled = {n for n in (plugins.get("enabled") or []) if isinstance(n, str)}
        disabled = {n for n in (plugins.get("disabled") or []) if isinstance(n, str)}
        return enabled, disabled
    except Exception:
        return set(), set()


def _repair_enablement(home: Path, pairs: list[tuple[str, str]], runner,
                       say: Callable[[str], None]) -> None:
    """Re-enable a fork default that sits on disk but fell out of plugins.enabled.

    The stock default-plugin installer child can write the config from a snapshot taken
    before our writes, dropping a name we just enabled. A name in ``plugins.disabled`` is
    the user's choice and is left alone.
    """
    enabled, disabled = _plugins_lists(home)
    for name, dirname in pairs:
        if name in enabled or name in disabled:
            continue
        if not (home / "plugins" / dirname).is_dir():
            continue
        if _run_iskra(home, ["plugins", "enable", name, "--no-allow-tool-override"], runner, timeout=120):
            say(f"[fork-defaults] {name}: re-enabled (was missing from plugins.enabled)")


def template_scripts() -> list[Path]:
    """Cron helper scripts shipped in ``template-scripts/`` (copied into ``<home>/scripts``)."""
    from iskra_cli._startup_fast import project_root_str
    root = Path(project_root_str()) / TEMPLATE_SCRIPTS_DIR
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_file() and p.suffix in (".py", ".sh"))


def _settle_scripts(home: Path, done: dict, runner, say: Callable[[str], None]) -> None:
    import shutil
    for source in template_scripts():
        key = f"script:{source.name}"
        if key in done:
            continue
        dest = home / "scripts" / source.name
        if dest.exists():
            _record(home, key, "template", "present")
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
            dest.chmod(0o755)
        except OSError as exc:
            say(f"[fork-defaults] script {source.name}: copy failed: {exc}")
            continue
        _record(home, key, "template", "copied")
        say(f"[fork-defaults] script {source.name}: copied to {dest}")


def template_memory_files() -> list[Path]:
    """Every ``memory-seed/memories`` file: the routing index plus the dynmem guides."""
    from iskra_cli._startup_fast import project_root_str
    root = Path(project_root_str()) / MEMORY_SEED_DIR / "memories"
    if not root.is_dir():
        return []
    return sorted(p for p in root.rglob("*.md") if p.is_file())


def _settle_memory(home: Path, done: dict, say: Callable[[str], None]) -> None:
    """Seed dynmem into a home that has no index yet; never overwrite an existing one."""
    import shutil

    from iskra_cli._startup_fast import project_root_str

    if (home / "memories" / "MEMORY.md").exists():
        _record(home, "memory:index", "template", "present")
        return
    root = Path(project_root_str()) / MEMORY_SEED_DIR / "memories"
    for source in template_memory_files():
        try:
            rel = source.relative_to(root)
        except ValueError:
            # Tests and callers may hand in files from another root.
            rel = Path("archived memories") / source.name if source.parent.name == "archived memories" else Path(source.name)
        key = f"memory:{rel.as_posix()}"
        if key in done:
            continue
        target = home / "memories" / rel
        if target.exists():
            _record(home, key, "template", "present")
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.name == "MEMORY.md":
                # The seed ships a per-profile placeholder; resolve it at copy
                # time so a fresh home has a usable path even before the dynmem
                # plugin's first-run repair. The plugin rewrites the same line
                # if the profile later moves.
                text = source.read_text(encoding="utf-8-sig")
                target.write_text(
                    text.replace("<MEMORIES_DIR>", str(target.parent.resolve())),
                    encoding="utf-8",
                )
            else:
                shutil.copy2(source, target)
            target.chmod(0o600)
        except (OSError, UnicodeError) as exc:
            say(f"[fork-defaults] memory seed {rel}: copy failed: {exc}")
            continue
        _record(home, key, "template", "seeded")
        say(f"[fork-defaults] memory seed {rel}: written")


def template_cron_jobs() -> list[dict]:
    """Cron jobs a fresh home starts with, from ``template-cron/jobs.json``."""
    from iskra_cli._startup_fast import project_root_str
    path = Path(project_root_str()) / TEMPLATE_CRON_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [job for job in data if isinstance(job, dict) and job.get("name") and job.get("schedule")]


def _cron_job_names(home: Path) -> set[str]:
    try:
        data = json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return set()
    jobs = data if isinstance(data, list) else data.get("jobs") or []
    return {str(j.get("name")) for j in jobs if isinstance(j, dict) and j.get("name")}


def _settle_cron(home: Path, done: dict, runner, say: Callable[[str], None]) -> int:
    """Create the template cron jobs in one home, once per job. Returns pending count."""
    pending = 0
    existing = _cron_job_names(home)
    for job in template_cron_jobs():
        name = str(job["name"])
        key = f"cron:{name}"
        if key in done:
            continue
        if name in existing:
            _record(home, key, "template", "present")
            say(f"[fork-defaults] cron {name}: already present in {home}; recorded")
            continue
        cmd = ["cron", "create", str(job["schedule"]), str(job.get("prompt") or ""),
               "--name", name, "--deliver", str(job.get("deliver") or "local"), "--no-wrap-response"]
        if job.get("script"):
            cmd += ["--script", str(job["script"])]
        if job.get("no_agent"):
            cmd.append("--no-agent")
        for skill in job.get("skills") or []:
            cmd += ["--skill", str(skill)]
        say(f"[fork-defaults] cron {name}: creating in {home}")
        if _run_iskra(home, cmd, runner, timeout=120):
            _record(home, key, "template", "created")
            say(f"[fork-defaults] cron {name}: created")
        else:
            pending += 1
    return pending


def _settle_templates(home: Path, done: dict, runner, say: Callable[[str], None]) -> int:
    """Copy the shipped plugin templates into one home and enable them. Returns pending count.

    Copy every template first, then enable: one template can import another's module
    (todo_autofile reads todos/todo_store.py), so enabling during the copy loop would load
    a plugin whose sibling has not landed yet.
    """
    import shutil
    pending = 0
    copied: list[tuple[str, Path]] = []
    for source in template_plugins():
        name = source.name
        if name in done:
            continue
        dest = home / "plugins" / name
        if dest.is_dir():
            _record(home, name, "template", "present")
            say(f"[fork-defaults] {name}: plugin template already present in {home}; recorded")
            continue
        say(f"[fork-defaults] {name}: copying shipped plugin template into {home}")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.bak*"))
        except OSError as exc:
            say(f"[fork-defaults] {name}: copy failed: {exc}")
            pending += 1
            continue
        copied.append((name, dest))
    for name, dest in copied:
        if _run_iskra(home, ["plugins", "enable", name, "--no-allow-tool-override"], runner, timeout=120):
            _record(home, name, "template", "copied")
            _apply_entry_settings(home, name, runner)
            say(f"[fork-defaults] {name}: copied and enabled in {home}")
        else:
            shutil.rmtree(dest, ignore_errors=True)
            pending += 1
    return pending


def _settle_bundled(home: Path, runner, say: Callable[[str], None]) -> None:
    """Enable the bundled plugins a fresh home is expected to run (once; a user choice sticks)."""
    enabled, disabled = _plugins_lists(home)
    for name in BUNDLED_DEFAULTS:
        if name in enabled or name in disabled:
            continue
        if _run_iskra(home, ["plugins", "enable", name, "--no-allow-tool-override"], runner, timeout=120):
            say(f"[fork-defaults] {name}: enabled (bundled default)")


def _installer_command(entry) -> list[str]:
    exe = Path(sys.executable).with_name("iskra")
    launcher = str(exe) if exe.exists() else "iskra"
    return [launcher, "plugins", "install", entry.name, "--ref", entry.sha, "--yes-deps", "--enable"]


def _install(home: Path, entry, runner: Callable[..., subprocess.CompletedProcess]) -> bool:
    env = dict(os.environ)
    env["ISKRA_HOME"] = str(home)
    env.setdefault("HOME", str(home))
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = runner(_installer_command(entry), cwd=str(home), env=env, timeout=INSTALL_TIMEOUT,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[fork-defaults] {entry.name}: install failed: {exc}", file=sys.stderr)
        return False
    if proc.returncode != 0:
        tail = (proc.stdout or "").strip().splitlines()[-3:]
        print(f"[fork-defaults] {entry.name}: install exited {proc.returncode}: {' / '.join(tail)}",
              file=sys.stderr)
        return False
    return True


def ensure(homes: Optional[Iterable[Path]] = None, *, runner=None, say: Callable[[str], None] = print) -> int:
    """Install + enable every fork default in *homes* that has not settled it yet.

    Returns the number of homes that still have a pending name (a failed install is retried
    on the next boot, so a non-zero return is a warning, not a fatal error).
    """
    if os.environ.get("ISKRA_FORK_DEFAULTS", "1") == "0":
        say("[fork-defaults] disabled by ISKRA_FORK_DEFAULTS=0")
        return 0
    wanted = names()
    if homes is None:
        root = Path(os.environ.get("ISKRA_HOME", "/opt/data"))
        homes = [root] + sorted(p.parent for p in root.glob("profiles/*/config.yaml"))
    runner = runner or subprocess.run
    pending = 0
    from iskra_cli.plugin_catalog import find_catalog_entry_for_user
    for home in homes:
        home = Path(home)
        if not home.is_dir():
            continue
        done = settled(home)
        pairs: list[tuple[str, str]] = [(p.name, p.name) for p in template_plugins()]
        for name in wanted:
            entry = find_catalog_entry_for_user(name)
            if entry is None:
                say(f"[fork-defaults] {name}: not in the plugin catalog; skipped")
                continue
            pairs.append((name, _plugin_dirname(entry)))
            if name in done:
                continue
            if (home / "plugins" / _plugin_dirname(entry)).is_dir():
                # Already present: keep whatever enabled/disabled state the user chose.
                _record(home, name, entry.sha, "present")
                say(f"[fork-defaults] {name}: already installed in {home}; recorded")
                continue
            say(f"[fork-defaults] {name}: installing at {entry.sha[:12]} into {home}")
            if _install(home, entry, runner):
                _apply_entry_settings(home, name, runner)
                _record(home, name, entry.sha, "installed")
                say(f"[fork-defaults] {name}: installed and enabled in {home}")
            else:
                pending += 1
        pending += _settle_templates(home, done, runner, say)
        _settle_bundled(home, runner, say)
        _settle_scripts(home, done, runner, say)
        pending += _settle_cron(home, done, runner, say)
        _settle_memory(home, done, say)
        _repair_enablement(home, pairs, runner, say)
    return pending


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m iskra_cli.fork_defaults")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("ensure", help="Install pending fork default plugins")
    p.add_argument("--home", action="append", default=[], help="Home to settle (repeatable; default ISKRA_HOME)")
    p.add_argument("--dry-run", action="store_true", help="List what would be installed and exit")
    args = parser.parse_args(argv)
    if args.command == "ensure":
        if args.dry_run:
            homes = [Path(h) for h in args.home] or [Path(os.environ.get("ISKRA_HOME", "/opt/data"))]
            for home in homes:
                done = settled(home)
                for name in names():
                    state = "settled" if name in done else "pending"
                    print(f"{home}: {name}: {state}")
            return 0
        pending = ensure([Path(h) for h in args.home] or None)
        return 0 if pending == 0 else 1
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
