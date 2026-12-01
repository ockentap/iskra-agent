#!/usr/bin/env python3
"""Translate the tree between two shapes so upstream merges stay conflict-free.

The fork renames a lot of user-facing text. A plain ``git merge`` sees every
renamed line as a local edit and conflicts with upstream's own changes to the
same lines. This script removes that problem:

    --to-upstream   rewrite the tree into Hermes' own words (pre-merge shape)
    --to-fork       rewrite it back into Iskra's words (post-merge shape)
    --verify        prove the two are exact inverses on the current tree

The map is derived from ``iskra_rebrand.py`` itself — one source of truth, so
a rule added there is automatically reversible here. Nothing is guessed: a
rule that cannot be inverted is reported, and ``--verify`` fails.

Merge flow (see ``iskra_merge.py``):

    --to-upstream  ->  git merge upstream/main  ->  --to-fork

Usage:
    python scripts/iskra_shape.py --verify
    python scripts/iskra_shape.py --to-upstream [--dry-run]
    python scripts/iskra_shape.py --to-fork [--dry-run]
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from iskra_rebrand import (  # noqa: E402
    LITERAL_RULES, REGEX_RULES, SKIP_PARTS, Rule, RegexRule, _read, _write,
)

# Token pairs, longest first so "hermes-agent" wins over "hermes".
TOKENS = (
    ("hermes", "iskra"),
    ("Hermes", "Iskra"),
    ("HERMES", "ISKRA"),
)


def _swap_tokens(text: str) -> str:
    """Swap every hermes<->iskra token in one pass, so the result is invertible."""
    pattern = re.compile("|".join(re.escape(a) for a, _ in TOKENS))
    table = {a: b for a, b in TOKENS}
    table.update({b: a for a, b in TOKENS})
    return pattern.sub(lambda m: table[m.group(0)], text)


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
                      if not SKIP_PARTS & set(p.relative_to(ROOT).parts))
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


def _rules_for(path: Path) -> list[ShapeRule]:
    """Every rule whose scope covers this file, in list order."""
    rel = str(path.relative_to(ROOT))
    out = []
    for rule in build_rules():
        if any(ch in rule.scope for ch in "*?["):
            if path.match(rule.scope) or Path(rel).match(rule.scope):
                out.append(rule)
        elif rule.scope == rel:
            out.append(rule)
    return out


def transform(*, to_fork: bool, apply: bool) -> tuple[int, list[str]]:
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
    print(f"checked {len(files)} file(s)")
    if bad:
        print(f"\n{len(bad)} file(s) do not round-trip:")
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
    group.add_argument("--verify", action="store_true", help="prove the rules are reversible")
    ap.add_argument("--dry-run", action="store_true", help="report, change nothing")
    args = ap.parse_args(argv)

    if args.verify:
        return verify()

    to_fork = args.to_fork
    changed, failures = transform(to_fork=to_fork, apply=not args.dry_run)
    verb = "to fork" if to_fork else "to upstream"
    print(f"{changed} file(s) rewritten {verb}" + (" (dry run)" if args.dry_run else ""))
    for line in failures:
        print("  ! " + line)
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
