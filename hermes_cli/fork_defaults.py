"""First-boot installs for the plugins the Iskra fork treats as part of the product.

Hermes installs catalog entries flagged ``default: true`` automatically, but that flag is
restricted to the official/verified tiers, and dynmem (catalog entry ``memory-shaper``) is a
community-tier entry maintained in this fork. This module installs the names listed in
``plugin-catalog/fork-defaults.txt`` into the default home once per home, at the catalog's
pinned sha, then enables them — the same install path a user runs by hand.

A marker under ``$HERMES_HOME/state/fork-defaults.json`` records a settled name, so a plugin
the user later removes or disables is never reinstalled, and a failed attempt is retried on
the next boot. ``HERMES_FORK_DEFAULTS=0`` turns the whole pass off.

Runs from the Docker stage2 hook before the gateway starts; off-image callers can run
``python -m hermes_cli.fork_defaults ensure`` themselves.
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


def catalog_dir() -> Path:
    from hermes_cli.plugin_catalog import get_catalog_dir
    return get_catalog_dir()


def names() -> list[str]:
    """Plugin names listed in ``plugin-catalog/fork-defaults.txt`` (comments/blank lines skipped)."""
    path = catalog_dir() / DEFAULTS_FILE
    try:
        raw = path.read_text(encoding="utf-8")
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
        data = json.loads(_marker_path(home).read_text(encoding="utf-8"))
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


def _installer_command(entry) -> list[str]:
    exe = Path(sys.executable).with_name("iskra")
    launcher = str(exe) if exe.exists() else "iskra"
    return [launcher, "plugins", "install", entry.name, "--ref", entry.sha, "--yes-deps", "--enable"]


def _install(home: Path, entry, runner: Callable[..., subprocess.CompletedProcess]) -> bool:
    env = dict(os.environ)
    env["HERMES_HOME"] = str(home)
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
    if os.environ.get("HERMES_FORK_DEFAULTS", "1") == "0":
        say("[fork-defaults] disabled by HERMES_FORK_DEFAULTS=0")
        return 0
    wanted = names()
    if not wanted:
        return 0
    if homes is None:
        root = Path(os.environ.get("HERMES_HOME", "/opt/data"))
        homes = [root] + sorted(p.parent for p in root.glob("profiles/*/config.yaml"))
    runner = runner or subprocess.run
    pending = 0
    from hermes_cli.plugin_catalog import find_catalog_entry_for_user
    for home in homes:
        home = Path(home)
        if not home.is_dir():
            continue
        done = settled(home)
        for name in wanted:
            if name in done:
                continue
            entry = find_catalog_entry_for_user(name)
            if entry is None:
                say(f"[fork-defaults] {name}: not in the plugin catalog; skipped")
                continue
            if (home / "plugins" / _plugin_dirname(entry)).is_dir():
                # Already present: keep whatever enabled/disabled state the user chose.
                _record(home, name, entry.sha, "present")
                say(f"[fork-defaults] {name}: already installed in {home}; recorded")
                continue
            say(f"[fork-defaults] {name}: installing at {entry.sha[:12]} into {home}")
            if _install(home, entry, runner):
                _record(home, name, entry.sha, "installed")
                say(f"[fork-defaults] {name}: installed and enabled in {home}")
            else:
                pending += 1
    return pending


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m hermes_cli.fork_defaults")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("ensure", help="Install pending fork default plugins")
    p.add_argument("--home", action="append", default=[], help="Home to settle (repeatable; default HERMES_HOME)")
    p.add_argument("--dry-run", action="store_true", help="List what would be installed and exit")
    args = parser.parse_args(argv)
    if args.command == "ensure":
        if args.dry_run:
            homes = [Path(h) for h in args.home] or [Path(os.environ.get("HERMES_HOME", "/opt/data"))]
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
