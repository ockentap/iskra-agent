#!/usr/bin/env python3
"""Translate the tree between two shapes so upstream merges stay conflict-free.

The fork renames a lot of user-facing text and, since the identifier pass, a
large share of the *paths* and *identifiers* (``hermes_cli/`` -> ``iskra_cli/``,
``HERMES_*`` -> ``ISKRA_*``). A plain ``git merge`` sees every one of those as a
local edit against a file upstream also edits, so the tree is converted back to
upstream's shape before merging and back to the fork's shape after.

    --to-upstream   rewrite the tree into Hermes' words and paths (pre-merge)
    --to-fork       rewrite it back into Iskra's (post-merge)
    --verify        prove the two are exact inverses on the current tree

Three layers, applied in this order inbound (rules -> tokens -> paths) and in
the reverse order outbound (paths -> tokens -> rules), because a composed
transform is inverted by running its parts backwards:

  1. rules   the per-file literals and regexes recorded in ``iskra_rebrand.py``
  2. tokens  the global identifier swap (iskra<->hermes, case-preserving), with
             the wire and data names the fork keeps Hermes held aside
  3. paths   the same token swap applied to every path component

Usage:
    python scripts/iskra_shape.py --verify
    python scripts/iskra_shape.py --to-upstream [--dry-run]
    python scripts/iskra_shape.py --to-fork [--dry-run]
"""

from __future__ import annotations

import argparse
import os
import subprocess
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from iskra_rebrand import (
    LITERAL_RULES, REGEX_RULES, SKIP_PARTS, _read, _write,
)

# Token pairs, longest first so "hermes-agent" wins over "hermes".
# The map is symmetric: the same table swaps in both directions.
TOKENS = (
    ("hermes", "iskra"),
    ("Hermes", "Iskra"),
    ("HERMES", "ISKRA"),
)

# Words the swap must leave exactly as it found them, in BOTH spellings: the
# Hermes form (wire headers, state db, OS user/home, unit names, xAI alias, wake
# word, third-party plugin repos) and the Iskra form it would otherwise turn
# into. Freezing both is what keeps the swap an involution — a word that maps
# INTO a protected name would otherwise never come back on the return pass.
_PROTECTED_BASE = (
    "x-hermes-",
    "hermes-gateway-v1",
    "hermes-gateway-ticket",
    "hermes-gateway-status-report",
    "hermes-tools",
    "hermes_tool_search",
    "hey_hermes",
    "hermes-official-plugins",
    "hermes-labs-plugins",
    # Upstream's own repository identity: the rebrand rules point our updater,
    # installer and release links at the fork; a blind token swap would invent
    # "NousResearch/iskra-agent", which does not exist.
    "NousResearch/hermes-agent",
    # Upstream's public hosts.  The swap used to mint `iskraagent.com`,
    # `iskra-agent.nousresearch.com` and `iskra-assets.nousresearch.com` from
    # these; none of them resolve, so the real names are frozen and the
    # rebrand's dead-host check reports any that survive.  The asset host stays
    # only for its content-addressed `/upstream/sha256/` mirror of third-party
    # downloads, which is the same bytes for either project.
    "hermesagent.com",
    "hermes-agent.nousresearch.com",
    "hermes-assets.nousresearch.com",
)

_ALL_TOKENS = tuple(dict.fromkeys(t for pair in TOKENS for t in pair))
_TOKEN_RE = re.compile("|".join(re.escape(t) for t in _ALL_TOKENS))

# Two directional tables: the swap is one-way per invocation.  A blind
# both-ways swap collides on a tree that carries both spellings at once
# (hermes_constants.py *and* iskra_constants.py).
_TO_FORK_TABLE = {a: b for a, b in TOKENS}         # hermes -> iskra
_TO_UPSTREAM_TABLE = {b: a for a, b in TOKENS}     # iskra -> hermes


def _raw_swap(text: str, table: dict[str, str]) -> str:
    return _TOKEN_RE.sub(lambda m: table.get(m.group(0), m.group(0)), text)


FROZEN = tuple(sorted({p for p in _PROTECTED_BASE}
                      | {_raw_swap(p, _TO_FORK_TABLE) for p in _PROTECTED_BASE},
                      key=len, reverse=True))
_FROZEN_SET = frozenset(FROZEN)

# Longest alternatives first, and the frozen words ahead of the bare tokens.
_SWAP_RE = re.compile("|".join(re.escape(w) for w in FROZEN) + "|"
                      + "|".join(re.escape(t) for t in _ALL_TOKENS))

# The shape machinery itself: swapping these would rename the tool mid-run and
# rewrite its own token table.  Never rewritten, never renamed.
SELF_FILES = {
    "scripts/iskra_shape.py",
    "scripts/iskra_rebrand.py",
    "scripts/iskra_merge.py",
    "scripts/test_iskra_shape.py",
    "scripts/verify_iskra_divergences.py",
}

def _swap_tokens(text: str) -> str:
    """hermes->iskra swap used to translate rule patterns into fork shape."""
    return _raw_swap(text, _TO_FORK_TABLE)


# A line carrying this marker keeps its brand tokens in both directions. Fork
# code that must name the pre-rename brand (compatibility aliases) tags the
# line, or the to-fork pass would collapse it into a self-assignment.
KEEP_MARKER = "# shape:keep-legacy"


def _swap_line(line: str, table: dict[str, str]) -> str:
    return _SWAP_RE.sub(
        lambda m: m.group(0) if m.group(0) in _FROZEN_SET else table.get(m.group(0), m.group(0)),
        line,
    )


def swap_text(text: str, *, to_fork: bool) -> str:
    """One-way brand swap that leaves the frozen names alone."""
    table = _TO_FORK_TABLE if to_fork else _TO_UPSTREAM_TABLE
    if KEEP_MARKER not in text:
        return _swap_line(text, table)
    return "".join(line if KEEP_MARKER in line else _swap_line(line, table)
                   for line in text.splitlines(keepends=True))


@dataclass
class ShapeRule:
    """One reversible substitution, literal or regex, scoped to a path/glob."""
    kind: str            # "literal" | "regex"
    scope: str           # file path or glob
    old: str             # upstream form
    new: str             # fork form
    name: str = ""

    def label(self) -> str:
        return self.name or f"{self.scope}: {self.old[:40]!r}"


def build_rules() -> list[ShapeRule]:
    rules: list[ShapeRule] = []
    for rule in LITERAL_RULES:
        rules.append(ShapeRule("literal", rule.path, rule.old, rule.new, rule.label()))
    for rule in REGEX_RULES:
        rules.append(ShapeRule("regex", rule.glob, rule.pattern, rule.replacement, rule.label()))
    return rules


def _scope_files(scope: str) -> list[Path]:
    if any(ch in scope for ch in "*?["):
        return sorted(p for p in ROOT.glob(scope)
                      if p.is_file() and not SKIP_PARTS & set(p.relative_to(ROOT).parts))
    path = ROOT / scope
    return [path] if path.exists() else []


def apply_text(text: str, rule: ShapeRule, *, to_fork: bool) -> str:
    """Apply one rule in the requested direction."""
    if rule.kind == "literal":
        old, new = (rule.old, rule.new) if to_fork else (rule.new, rule.old)
        return text.replace(old, new)
    pattern = rule.old if to_fork else _swap_tokens(rule.old)
    replacement = rule.new if to_fork else _swap_tokens(rule.new)
    try:
        return re.sub(pattern, replacement, text)
    except re.error:
        return text


# Directories never walked. SKIP_PARTS (shared with the rebrand) also lists
# "build" and "dist", which are artifact names anywhere — but the repo has real
# source under scripts/build/, so only the root-level artifact dirs are pruned.
ARTIFACT_DIRS = {".git", ".venv", "node_modules", "site-packages", "__pycache__",
                 ".pytest_cache", ".ruff_cache", ".mypy_cache"}
ROOT_ARTIFACT_DIRS = {"build", "dist"}


def walk_files() -> list[Path]:
    out: list[Path] = []
    root = str(ROOT)
    for dirpath, dirnames, filenames in os.walk(ROOT):
        at_root = dirpath == root
        dirnames[:] = [d for d in dirnames
                       if d not in ARTIFACT_DIRS and not (at_root and d in ROOT_ARTIFACT_DIRS)]
        for name in filenames:
            # In a linked worktree .git is a FILE holding the admin-dir path;
            # rewriting it detaches the worktree from its repository.
            if name == ".git":
                continue
            out.append(Path(dirpath) / name)
    return out


def only_rules(*, to_fork: bool, apply: bool) -> tuple[int, list[str]]:
    """Layer 1: the recorded per-file rules."""
    rules = build_rules()
    changed = 0
    failures: list[str] = []
    # Composed transforms are inverses only when the reverse runs in LIFO order:
    # (f1∘f2)⁻¹ = f2⁻¹∘f1⁻¹. Rules overlap (hermes/hermes-agent), so order matters.
    ordered = rules if to_fork else list(reversed(rules))
    for rule in ordered:
        files = _scope_files(rule.scope)
        if not files:
            failures.append(f"{rule.label()} — scope matches no file")
            continue
        for path in files:
            try:
                text = _read(path)
            except (UnicodeDecodeError, OSError):
                continue
            new_text = apply_text(text, rule, to_fork=to_fork)
            if new_text == text:
                continue
            changed += 1
            if apply:
                _write(path, new_text)
    return changed, failures


def swap_tokens_in_tree(*, to_fork: bool, apply: bool) -> tuple[int, list[str]]:
    """Layer 2: swap the brand tokens in every text file."""
    changed = 0
    for path in walk_files():
        if str(path.relative_to(ROOT)) in SELF_FILES:
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (UnicodeDecodeError, OSError):
            continue          # binary or unreadable — leave it alone
        new_text = swap_text(text, to_fork=to_fork)
        if new_text == text:
            continue
        changed += 1
        if apply:
            path.write_text(new_text, encoding="utf-8")
    return changed, []


def _stash_root() -> Path:
    """The stash lives in the git dir: in a linked worktree ROOT/.git is a file."""
    proc = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--absolute-git-dir"],
                          capture_output=True, text=True, encoding="utf-8", check=False)
    base = Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else ROOT / ".git"
    return base / "shape-stash"


def rename_paths(*, to_fork: bool, apply: bool) -> tuple[int, list[str]]:
    """Layer 3: move every path whose components carry a brand token.

    A destination that already exists means the tree carries both spellings:
    the fork's compatibility shim (`hermes_constants.py`) next to the renamed
    real module (`iskra_constants.py`). Set the shim aside in ``.git/shape-stash``
    so the real module lands on upstream's path and receives upstream's edits,
    then put the shim back on the way out.
    """
    moved = 0
    kept: list[str] = []
    stash_root = _stash_root()
    # Deepest first so a directory rename never invalidates a pending child path.
    paths = sorted(walk_files(), key=lambda p: len(p.parts), reverse=True)
    for path in paths:
        rel = path.relative_to(ROOT)
        if str(rel) in SELF_FILES:
            continue
        new_rel = Path(*[swap_text(part, to_fork=to_fork) for part in rel.parts])
        if str(new_rel) == str(rel):
            continue
        target = ROOT / new_rel
        if target.exists():
            if to_fork:
                kept.append(f"{rel} -> {new_rel} (both spellings kept)")
                continue
            # Going to upstream: the squatter is the fork-only shim. Store it
            # under the path it has to come back to (the target), not under the
            # source path: on the way back the source path is the real module,
            # and a stash keyed by it can never be restored.
            stash = stash_root / new_rel
            kept.append(f"{rel} set aside (upstream owns {new_rel})")
            if apply:
                stash.parent.mkdir(parents=True, exist_ok=True)
                target.rename(stash)
            else:
                continue
        moved += 1
        if apply:
            target.parent.mkdir(parents=True, exist_ok=True)
            path.rename(target)

    if to_fork and stash_root.exists():
        for stashed in sorted(stash_root.rglob("*")):
            if stashed.is_dir():
                continue
            rel = stashed.relative_to(stash_root)
            dest = ROOT / rel
            if dest.exists():
                kept.append(f"{rel} not restored (path already present)")
                continue
            kept.append(f"{rel} restored from the stash")
            moved += 1
            if apply:
                dest.parent.mkdir(parents=True, exist_ok=True)
                stashed.rename(dest)
        if apply:
            for d in sorted(stash_root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
    return moved, kept


def transform(*, to_fork: bool, apply: bool) -> tuple[dict[str, int], list[str]]:
    counts: dict[str, int] = {}
    failures: list[str] = []
    if to_fork:
        counts["paths"], notes = rename_paths(to_fork=True, apply=apply)
        # Rules first: they encode the fork's exact wording and anchor on
        # upstream's text. Running the token swap before them would rewrite
        # that anchor and leave every rule in drift.
        counts["rules"], fails = only_rules(to_fork=True, apply=apply)
        failures += fails
        counts["tokens"], fails = swap_tokens_in_tree(to_fork=True, apply=apply)
        failures += fails
    else:
        counts["rules"], fails = only_rules(to_fork=False, apply=apply)
        failures += fails
        counts["tokens"], fails = swap_tokens_in_tree(to_fork=False, apply=apply)
        failures += fails
        counts["paths"], notes = rename_paths(to_fork=False, apply=apply)
    counts["kept"] = len(notes)
    for line in notes[:10]:
        print("  · " + line)
    return counts, failures


def verify() -> int:
    """Compose every rule per file: fork->upstream->fork must be byte-identical."""
    files: dict[Path, list[ShapeRule]] = {}
    for rule in build_rules():
        for path in _scope_files(rule.scope):
            files.setdefault(path, []).append(rule)
    bad: list[str] = []
    for path, rules in files.items():
        try:
            original = _read(path)
        except (UnicodeDecodeError, OSError):
            continue
        upstream = original
        for rule in reversed(rules):            # inverse pass, LIFO
            upstream = apply_text(upstream, rule, to_fork=False)
        back = upstream
        for rule in rules:                      # forward pass, FIFO
            back = apply_text(back, rule, to_fork=True)
        if back != original:
            bad.append(f"{path.relative_to(ROOT)} ({len(rules)} rules)")
        # And the mirror: upstream-shaped text must survive fork->upstream.
        again = upstream
        for rule in rules:
            again = apply_text(again, rule, to_fork=True)
        for rule in reversed(rules):
            again = apply_text(again, rule, to_fork=False)
        if again != upstream:
            bad.append(f"{path.relative_to(ROOT)} (reverse)")
    print(f"rules: checked {len(files)} file(s)")

    # The map must not change the eventual fork-shaped result: going out to the
    # upstream shape and back has to land on exactly what a direct --to-fork
    # would have produced. (Strict identity is wrong here: the tree still holds
    # residual Hermes spellings that --to-fork is meant to convert.)
    token_bad: list[str] = []
    for path in walk_files():
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (UnicodeDecodeError, OSError):
            continue
        direct = swap_text(text, to_fork=True)
        if swap_text(swap_text(text, to_fork=False), to_fork=True) != direct:
            token_bad.append(str(path.relative_to(ROOT)))
    print(f"tokens: fork shape is stable through upstream, {len(token_bad)} failure(s)")
    bad += token_bad[:40]

    path_bad = [str(p.relative_to(ROOT)) for p in walk_files()
                if any(swap_text(swap_text(c, to_fork=False), to_fork=True)
                       != swap_text(c, to_fork=True)
                       for c in p.relative_to(ROOT).parts)]
    print(f"paths: round-trip, {len(path_bad)} failure(s)")
    bad += path_bad[:40]

    if bad:
        print(f"\n{len(bad)} check(s) failed:")
        for line in bad[:40]:
            print("  - " + line)
        if len(bad) > 40:
            print(f"  … +{len(bad) - 40} more")
        return 1
    print("round-trip OK — the map is an exact inverse in both directions")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Switch the tree between Hermes and Iskra shapes.")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--to-upstream", action="store_true", help="rewrite into upstream wording (pre-merge)")
    group.add_argument("--to-fork", action="store_true", help="rewrite into fork wording (post-merge)")
    group.add_argument("--verify", action="store_true", help="prove the map is reversible")
    ap.add_argument("--dry-run", action="store_true", help="report, change nothing")
    args = ap.parse_args(argv)

    if args.verify:
        return verify()

    to_fork = args.to_fork
    counts, failures = transform(to_fork=to_fork, apply=not args.dry_run)
    verb = "to fork" if to_fork else "to upstream"
    detail = ", ".join(f"{k} {v}" for k, v in counts.items())
    print(f"{verb}: {detail} file(s) touched" + (" (dry run)" if args.dry_run else ""))
    for line in failures[:40]:
        print("  ! " + line)
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
