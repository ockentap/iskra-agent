#!/usr/bin/env python3
"""Merge upstream into the fork through the shape pass.

Plain ``git merge`` sees every rebranded line as a local edit, so upstream's
own changes to those lines conflict. This driver removes that class of
conflict:

    1. copy the tip into a scratch worktree
    2. --to-upstream      (tree now speaks Hermes' words)
    3. git merge upstream (rebranded lines are back to their base text)
    4. --to-fork          (tree speaks Iskra's words again)
    5. verify the rebrand has 0 drift, then build ONE merge commit whose
       parents are the old tip and upstream — the shape commits never reach
       the branch history.

Usage:
    python scripts/iskra_merge.py --dry-run      # fetch + report, change nothing
    python scripts/iskra_merge.py --apply        # move the branch (no push)

Conflicts that survive step 3 are real local-vs-upstream code overlaps, not
rebrand noise; the worktree is left in place for a human.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHAPE = ROOT / "scripts" / "iskra_shape.py"
REBRAND = ROOT / "scripts" / "iskra_rebrand.py"

# Surfaces the fork owns outright. A conflict here is resolved by keeping our
# copy — these are the prose the fork deliberately rewrote (site, docs, desktop
# app, packaging). Everything else must merge by hand.
KEEP_OURS = (
    "website/",
    "apps/",
    "skills/",
    ".github/",
    "docker/",
    "plugin-catalog/",
    "AGENTS.md",
    "CONTRIBUTING.md",
    "README.md",
    "LICENSE",
    "LICENSING.md",
    "FORK.md",
)


def _set_root(path: str | None) -> None:
    global ROOT, SHAPE, REBRAND
    if path:
        ROOT = Path(path).resolve()
        SHAPE = ROOT / "scripts" / "iskra_shape.py"
        REBRAND = ROOT / "scripts" / "iskra_rebrand.py"


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], text=True, encoding="utf-8",
                          capture_output=True, check=check, timeout=600)


def out(*args: str) -> str:
    return git(*args).stdout.strip()


def run(cmd: list[str], *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd or ROOT), text=True, encoding="utf-8",
                          capture_output=True, check=check, timeout=3600)


def preflight() -> int:
    dirty = [p for p in out("status", "--porcelain").splitlines() if not p.startswith("??")]
    if dirty:
        print("Working tree is dirty; commit or stash first:", file=sys.stderr)
        for line in dirty:
            print("  " + line, file=sys.stderr)
        return 2
    print("verifying the shape map round-trips …")
    verdict = run([sys.executable, str(SHAPE), "--verify"])
    if verdict.returncode != 0:
        print(verdict.stdout[-2000:], file=sys.stderr)
        print("shape map is not invertible — refusing to merge", file=sys.stderr)
        return 1
    return 0


def merge_in(worktree: Path, upstream_ref: str) -> tuple[int, list[str]]:
    """to-upstream -> merge -> to-fork inside the worktree. Returns (conflicts, files)."""
    step = run([sys.executable, str(worktree / "scripts" / "iskra_shape.py"), "--to-upstream"])
    print(step.stdout.strip())
    run(["git", "-C", str(worktree), "add", "-A"])
    run(["git", "-C", str(worktree), "commit", "-q", "--no-verify", "-m", "shape: upstream"])

    merge = run(["git", "-C", str(worktree), "merge", "--no-commit", "--no-ff", upstream_ref],
                check=False)
    if merge.returncode not in (0, 1):
        raise SystemExit(f"merge did not run: {merge.stderr.strip()}")
    conflicted = [p for p in run(["git", "-C", str(worktree), "diff", "--name-only",
                                  "--diff-filter=U"]).stdout.split() if p]

    # Surfaces the fork owns outright: our copy wins, upstream's edit is dropped
    # on purpose. They are prose the fork rewrote (site, docs, apps, packaging)
    # and dropping upstream's wording there is the documented policy.
    ours = [p for p in conflicted if p.startswith(KEEP_OURS)]
    if ours:
        run(["git", "-C", str(worktree), "checkout", "--ours", "--", *ours])
        # -f: a fork-owned path can still be caught by our own .gitignore
        # (website/src/data is ignored in the fork), and an explicit
        # conflict resolution must win over the ignore rules.
        run(["git", "-C", str(worktree), "add", "-f", "--", *ours])
        print(f"kept our copy of {len(ours)} fork-owned path(s):")
        for path in ours:
            print("  = " + path)
    conflicted = [p for p in conflicted if p not in ours]

    if conflicted:
        return len(conflicted), conflicted

    step = run([sys.executable, str(worktree / "scripts" / "iskra_shape.py"), "--to-fork"])
    print(step.stdout.strip())
    run(["git", "-C", str(worktree), "add", "-A"])
    run(["git", "-C", str(worktree), "commit", "-q", "--no-verify", "-m", "shape: fork"])
    return 0, []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Shape-preserving upstream merge.")
    ap.add_argument("--remote", default="upstream")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--apply", action="store_true", help="move the branch (no push)")
    ap.add_argument("--dry-run", action="store_true", help="report only (default)")
    ap.add_argument("--repo", default="", help="operate on another checkout (testing)")
    ap.add_argument("--target", default="", help="merge this commit instead of fetching (testing)")
    args = ap.parse_args(argv)
    _set_root(args.repo)
    apply = args.apply and not args.dry_run

    if preflight() != 0:
        return 1

    if args.target:
        target = out("rev-parse", args.target)
        upstream_ref = target
        print(f"merging explicit target {target[:12]} …")
    else:
        print(f"fetching {args.remote}/{args.branch} …")
        git("fetch", args.remote, args.branch)
        upstream_ref = f"{args.remote}/{args.branch}"
        target = out("rev-parse", upstream_ref)
    if git("merge-base", "--is-ancestor", target, "HEAD", check=False).returncode == 0:
        print("already up to date.")
        return 0

    old_head = out("rev-parse", "HEAD")
    branch = out("rev-parse", "--abbrev-ref", "HEAD")
    behind = out("rev-list", "--count", f"HEAD..{upstream_ref}")
    print(f"{behind} commit(s) behind {args.remote}/{args.branch} ({target[:12]}); "
          f"branch {branch} at {old_head[:12]}")

    worktree = Path(tempfile.mkdtemp(prefix="iskra-merge-"))
    keep = False
    try:
        run(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(worktree), old_head])
        # The shape scripts may be untracked in this checkout; make sure the
        # scratch tree can run them.
        for src in (SHAPE, REBRAND):
            dst = worktree / "scripts" / src.name
            if src.exists() and not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        conflicts, files = merge_in(worktree, upstream_ref)

        if conflicts:
            print(f"\n{conflicts} conflict(s) after the shape pass — real overlaps, not rebrand noise:")
            for path in files[:30]:
                print("  - " + path)
            keep = True
            print(f"\nworktree kept for resolution: {worktree}")
            return 1

        check = run([sys.executable, str(worktree / "scripts" / "iskra_rebrand.py"), "--check"])
        if check.returncode != 0:
            print("rebrand drift after the merge — the rule list needs a new entry:", file=sys.stderr)
            print(check.stdout[-2000:], file=sys.stderr)
            keep = True
            print(f"\nworktree kept for inspection: {worktree}")
            return 1

        tree = run(["git", "-C", str(worktree), "rev-parse", "HEAD^{tree}"]).stdout.strip()
        message = f"merge {args.remote}/{args.branch} ({target[:12]}) through the shape pass"
        commit = run(["git", "-C", str(ROOT), "commit-tree", tree,
                      "-p", old_head, "-p", target, "-m", message]).stdout.strip()
        print(f"\nmerge commit ready: {commit[:12]} (parents {old_head[:12]}, {target[:12]})")

        if not apply:
            print("dry run — branch not moved. Re-run with --apply to move it.")
            return 0

        git("update-ref", f"refs/heads/{branch}", commit, old_head)
        git("reset", "--hard", commit, check=False)
        print(f"moved {branch} to {commit[:12]}. Push when ready.")
        return 0
    finally:
        if not keep:
            run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(worktree)], check=False)
            shutil.rmtree(worktree, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
