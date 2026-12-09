#!/usr/bin/env python3
"""Prove the shape pass removes rebrand-caused merge conflicts.

Builds a throwaway repo with one rebranded line and an upstream edit to that
same line, then merges twice: once with the fork's wording in place, once
after ``--to-upstream``. The first must conflict; the second must not.

    .venv/bin/python scripts/test_iskra_shape.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import iskra_shape as shape


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], text=True, encoding="utf-8", timeout=120,
                          capture_output=True, check=check)


def commit(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--no-verify",
        "-m", message)


def build(base: Path) -> Path:
    """base -> fork branch (rebrand + real edit) and upstream branch (same-line edit)."""
    repo = base / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "shape-test")
    git(repo, "config", "user.email", "shape@test")
    body = 'prog="hermes"\na = 1\nb = 2\nc = 3\nd = 4\ne = 5\nkeep = 1\n'
    (repo / "cli.py").write_text(body, encoding="utf-8")
    commit(repo, "base")

    git(repo, "checkout", "-q", "-b", "fork")
    (repo / "cli.py").write_text(body.replace('prog="hermes"', 'prog="iskra"')
                                   .replace("keep = 1", "keep = 2"))  # rebrand + real edit
    commit(repo, "fork: rebrand")

    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "upstream")
    (repo / "cli.py").write_text(body.replace('prog="hermes"', 'prog="hermes", argv0=True'), encoding="utf-8")
    commit(repo, "upstream: same-line change")
    git(repo, "checkout", "-q", "fork")
    return repo


def conflicts(repo: Path) -> int:
    return len([p for p in git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split() if p])


def merge(repo: Path, branch: str) -> int:
    result = git(repo, "merge", "--no-commit", "--no-ff", branch, check=False)
    if result.returncode not in (0, 1):
        raise SystemExit(f"merge did not run ({result.returncode}): {result.stderr.strip()}")
    return conflicts(repo)


def collision_round_trip(base: Path) -> int:
    """A fork-only shim on upstream's path must survive to-upstream -> to-fork.

    This is the 2026-12-08 regression: the stash keyed the squatter by its
    *source* path, so on the way back the real module occupied that path, the
    restore was skipped, and the shim was silently dropped from the tree.
    """
    repo = base / "collision"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "iskra_constants.py").write_text("real module\n", encoding="utf-8")
    (repo / "hermes_constants.py").write_text("fork-only shim\n", encoding="utf-8")
    commit(repo, "fork shape")

    original_root = shape.ROOT
    shape.ROOT = repo

    def read(name: str) -> str:
        path = repo / name
        return path.read_text(encoding="utf-8-sig") if path.exists() else ""

    try:
        shape.rename_paths(to_fork=False, apply=True)
        after_upstream = {
            "hermes_constants.py": read("hermes_constants.py"),
            "iskra_constants.py": (repo / "iskra_constants.py").exists(),
        }
        shape.rename_paths(to_fork=True, apply=True)
        after_fork = {
            "real": read("iskra_constants.py"),
            "shim": read("hermes_constants.py"),
        }
    finally:
        shape.ROOT = original_root

    problems = []
    if after_upstream["hermes_constants.py"] != "real module\n":
        problems.append("to-upstream did not put the real module on upstream's path")
    if after_upstream["iskra_constants.py"]:
        problems.append("to-upstream left the fork path behind")
    if after_fork["real"] != "real module\n":
        problems.append("to-fork did not restore the real module")
    if after_fork["shim"] != "fork-only shim\n":
        problems.append("to-fork dropped the fork-only shim")
    print(f"collision round-trip keeps both files: {'yes' if not problems else 'NO'}")
    for problem in problems:
        print(f"  - {problem}")
    return 0 if not problems else 1


def main() -> int:
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        failures += collision_round_trip(Path(tmp))
        repo = build(Path(tmp))
        naive = merge(repo, "upstream")
        print(f"merge without shape pass: {naive} conflict(s) — expected 1")
        failures += naive != 1

        git(repo, "merge", "--abort", check=False)

        # Invert the fork tree the same way the merge driver does, then merge.
        text = (repo / "cli.py").read_text(encoding="utf-8-sig")
        rule = shape.ShapeRule("literal", "cli.py", 'prog="hermes"', 'prog="iskra"', "test")
        (repo / "cli.py").write_text(shape.apply_text(text, rule, to_fork=False), encoding="utf-8")
        commit(repo, "shape: upstream")
        shaped = merge(repo, "upstream")
        print(f"merge after --to-upstream:  {shaped} conflict(s) — expected 0")
        failures += shaped != 0

        merged = (repo / "cli.py").read_text(encoding="utf-8-sig")
        restored = shape.apply_text(merged, rule, to_fork=True)
        ok = 'prog="iskra"' in restored and "keep = 2" in restored
        print(f"post-merge --to-fork keeps both sides: {'yes' if ok else 'NO'}")
        failures += 0 if ok else 1

    print("\nPASS" if failures == 0 else f"\nFAIL ({failures})")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
