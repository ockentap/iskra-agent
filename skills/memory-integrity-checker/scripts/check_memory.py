#!/usr/bin/env python3
"""
Memory Integrity Checker — rewritten 2026-09-16.

Validates ~/.iskra/memories/MEMORY.md, which is a FLAT KEYWORD INDEX:
  a header block (# comment, provenance + absolute path, retrieval-order
  instructions, and the template line), then
  keyword keyword keyword -> file.md   (space-delimited; the template line
  itself keeps commas, because it is the header terminator)

Architecture (authoritative, 2026-09-16):
  - MEMORY.md IS the index. There is NO separate memory-index.md.
  - Targets are BARE FILENAMES in the same directory as MEMORY.md.
  - No § markers, no prose entries, no inline explanations, no parentheticals.

Exit codes: 0 = clean, 2 = errors found (1 = warnings only).

Historical note: a previous version of this script asserted MEMORY.md must use
§-separated paragraphs and skipped arrow-line validation entirely. That was the
inverse of the real format and actively rewarded drift. Removed.
"""

import sys
import re
import os
from pathlib import Path

ISKRA_HOME = Path(os.environ.get("ISKRA_HOME") or (Path.home() / ".iskra"))
MEMORY_DIR = ISKRA_HOME / "memories"
MEMORY_FILE = MEMORY_DIR / "MEMORY.md"

EXIT_OK = 0
EXIT_WARN = 1
EXIT_FAIL = 2

ARROW_RE = re.compile(r"\s(?:->|→)\s")
UNICODE_ARROW = "\u2192"

# Qualifier prefixes, user-assigned only.
#   !!! always-read — injected into context at the start of every session
#   !!  critical — must not be changed without explicit user input
#   !   pinned   — never pruned
QUALIFIER_RE = re.compile(r"^(!!!|!!|!)")


def strip_qualifier(line: str) -> tuple[str, str]:
    """Return (qualifier, rest). Qualifier is '!!', '!', or ''."""
    m = QUALIFIER_RE.match(line.lstrip())
    if not m:
        return "", line.lstrip()
    return m.group(1), line.lstrip()[len(m.group(1)):].lstrip()


def has_arrow(line: str) -> bool:
    """True if the line carries an index arrow (either style)."""
    return "->" in line or UNICODE_ARROW in line


def is_header(line: str) -> bool:
    return line.strip().startswith("#")


def split_entry(line: str):
    """Return (keywords_part, target) or None if not an index line."""
    if "->" in line:
        kw, tgt = line.split("->", 1)
    elif UNICODE_ARROW in line:
        kw, tgt = line.split(UNICODE_ARROW, 1)
    else:
        return None
    return kw.strip(), tgt.strip()


def check_index_line(lineno: int, line: str) -> tuple[list, list, str | None]:
    """Validate one index line. Returns (errors, warnings, target_or_None)."""
    errors, warnings = [], []

    parts = split_entry(line)
    if parts is None:
        return errors, warnings, None

    kw_part, target = parts

    # Strip a leading qualifier (! / !!) before validating keywords.
    _qual, kw_part = strip_qualifier(kw_part)

    # --- target validation ---
    if not target:
        errors.append(f"line {lineno}: no target after arrow")
        return errors, warnings, None

    # bare filename only
    if "/" in target or "\\" in target:
        errors.append(
            f"line {lineno}: target must be a BARE filename in this dir, "
            f"got '{target}'"
        )
    if target.startswith("~"):
        errors.append(f"line {lineno}: target must not use '~': '{target}'")

    # inline explanation / parenthetical after the filename
    if "(" in target or ")" in target:
        errors.append(
            f"line {lineno}: inline explanation/parenthetical in target: "
            f"'{target[:60]}' — detail belongs in the topic file"
        )
    if " " in target.strip() and target.strip() != "file.md":
        errors.append(f"line {lineno}: target contains spaces: '{target[:60]}'")

    # file must exist (skip the literal template placeholder)
    exists = None
    if target != "file.md":
        p = MEMORY_DIR / target
        exists = p.exists()
        if not exists:
            errors.append(f"line {lineno}: referenced file does not exist: '{target}'")

    # --- keyword validation ---
    if not kw_part:
        errors.append(f"line {lineno}: no keywords before arrow")
    else:
        kws = [k for k in re.split(r"[,\s]+", kw_part.strip()) if k]
        if len(kws) != len(set(kws)):
            dups = sorted({k for k in kws if kws.count(k) > 1})
            warnings.append(f"line {lineno}: duplicate keywords {dups}")
        empty = [i for i, k in enumerate(kws) if not k]
        if empty:
            warnings.append(f"line {lineno}: empty keyword slot(s) at {empty}")
        bad_kw = [k for k in kws if " " in k]
        if bad_kw:
            warnings.append(f"line {lineno}: keyword contains space: {bad_kw}")
        # User-set bounds (2026-09-16): floor 5, ceiling 20, aim 12+.
        if len(kws) < 5:
            errors.append(
                f"line {lineno}: only {len(kws)} keyword(s) — below the floor of 5"
            )
        elif len(kws) > 20:
            errors.append(
                f"line {lineno}: {len(kws)} keywords — above the ceiling of 20"
            )
        # NOTE: 5-11 keywords is NOT warned about. Narrow topics legitimately
        # need few keywords, and warning on them 35x per run trains the reader
        # to ignore warnings. Only the hard floor (5) is an error. The 12+ aim
        # is guidance in the header, not a validator rule.
        upper = [k for k in kws if k != k.lower()]
        if upper:
            warnings.append(f"line {lineno}: non-lowercase keywords: {upper[:5]}")

    return errors, warnings, target


def check_file_integrity() -> dict:
    issues = {"error": [], "warning": []}

    if not MEMORY_FILE.exists():
        issues["error"].append(f"MEMORY.md not found at {MEMORY_FILE}")
        return issues

    content = MEMORY_FILE.read_text()
    lines = content.split("\n")

    # --- forbidden patterns anywhere in the file ---
    if UNICODE_ARROW in content and "->" in content:
        issues["warning"].append(
            "mixed arrow styles: file uses both '->' and unicode arrow"
        )

    # The header is: '#' comment lines, then a prose intro carrying provenance,
    # the absolute path, and the retrieval-order fallback instructions, then the
    # template example line. Everything after the template line must be an index
    # line. Detect the body boundary.
    body_start = 0
    for i, raw in enumerate(lines):
        if re.match(r"^keyword[,\s]+keyword[,\s]+keyword\b", raw.strip()):
            body_start = i + 1
            break
    if body_start == 0:
        issues["error"].append(
            "no template line found — the header must contain a line starting "
            "'keyword,keyword,keyword' to mark the end of the header block"
        )

    targets, orphans_checked = [], 0
    for lineno, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line:
            continue
        if is_header(line):
            continue
        if lineno <= body_start:
            # inside the header/intro/template block — permitted prose
            continue

        if not line.strip("\u00a7 \t"):
            # The store's own entry join (ENTRY_DELIMITER = "\n§\n"), not content.
            # It carries no arrow, so without this it lands in the prose error below
            # and pushes an agent to hand-strip separators it cannot safely rewrite.
            continue

        if split_entry(line) is None:
            # allow the short intro prose + template example line
            if re.match(r"^keyword[,\s]+keyword[,\s]+keyword\b", line):
                continue
            issues["error"].append(
                f"line {lineno}: prose/dead line with no arrow target — "
                f"MEMORY.md must contain only index lines: {line[:70]!r}"
            )
            continue

        errs, warns, tgt = check_index_line(lineno, line)
        issues["error"].extend(errs)
        issues["warning"].extend(warns)
        if tgt:
            targets.append(tgt)

    # --- § markers are BANNED ---
    # MEMORY.md is a flat, NEWLINE-delimited index: one 'kw,kw → file.md' line
    # per topic file. The §-paragraph model was a rejected historical experiment
    # (2026-09-16). A § anywhere in the body means an agent has written prose
    # paragraphs instead of index lines.
    body_lines = lines[body_start:] if body_start else lines
    for i, raw in enumerate(body_lines, body_start + 1):
        if "\u00a7" not in raw:
            continue
        # A line that carries nothing but the section sign is the STORE's own
        # entry join (stock Iskra: ENTRY_DELIMITER = "\n§\n"), not content.
        # Flagging it would fire on every clean stock install and push an agent
        # to hand-edit separators out of a file it cannot safely rewrite.
        if raw.strip("\u00a7 \t"):
            issues["error"].append(
                f"line {i}: § inside an entry — MEMORY.md entries are single lines; "
                f"a § in content means prose paragraphs are being written: {raw.strip()[:70]!r}"
            )

    # --- duplicate targets ---
    dupes = sorted({t for t in targets if targets.count(t) > 1})
    for d in dupes:
        issues["error"].append(f"duplicate target: '{d}' appears {targets.count(d)}x")

    # --- orphan topic files (on disk but unindexed) ---
    # Scope: TOP-LEVEL files only. The nested self-upgrade/ tree is a declared
    # historical archive, reached via self-upgrade-archive.md, and its dated
    # per-run files are deliberately not indexed individually.
    indexed = set(targets)
    # Files named in the header block count as reachable. dynmem's own documents
    # (how-to-write-memories.md, dynamic-memory-format-rules.md, the watchdog, …)
    # are pointed at from the header instead of having their own index entries.
    header_refs = set()
    for raw in lines[:body_start]:
        header_refs.update(re.findall(r"([A-Za-z0-9_.\-]+\.md)\b", raw))
    indexed |= header_refs
    on_disk = {
        p.name for p in MEMORY_DIR.glob("*.md") if p.name not in ("MEMORY.md", "USER.md")
    }
    for o in sorted(on_disk - indexed):
        issues["warning"].append(
            f"orphan topic file (on disk, not indexed): {o}"
        )
    orphans_checked = len(on_disk)

    # The archive index file must exist and be indexed, or the nested tree
    # becomes unreachable. Only when this profile actually has one: a fresh
    # install has neither, and warning there is noise.
    if (MEMORY_DIR / "self-upgrade-archive.md").exists() or (MEMORY_DIR / "self-upgrade").is_dir():
        if "self-upgrade-archive.md" not in indexed:
            issues["warning"].append(
                "self-upgrade-archive.md is not indexed — the nested self-upgrade/ "
                "archive would be unreachable from MEMORY.md"
            )

    # --- legacy artifact ---
    legacy = ISKRA_HOME / "memory-index.md"
    if legacy.exists():
        issues["warning"].append(
            f"legacy {legacy} exists — it was removed from the architecture. "
            "MEMORY.md IS the index; archive this file."
        )

    issues["stats"] = {
        "index_lines": len(targets),
        "topic_files": orphans_checked,
        "chars": len(content),
    }

    # --- qualifier summary ---
    crit, pinned, always = [], [], []
    for raw in lines[body_start:]:
        s = raw.strip()
        if not has_arrow(s):
            continue
        if s.startswith("!!!!"):
            issues["error"].append(
                f"too many markers: {'!' * (len(s) - len(s.lstrip('!')))} — the qualifiers are "
                f"! (pinned), !! (critical), !!! (always-read)"
            )
        q, _ = strip_qualifier(s)
        if q == "!!!":
            always.append(s)
        elif q == "!!":
            crit.append(s)
        elif q == "!":
            pinned.append(s)
    issues["stats"]["always_read"] = len(always)
    issues["stats"]["critical"] = len(crit)
    issues["stats"]["pinned"] = len(pinned)

    # Guard: a topic file that is !! must not also be listed untagged, and
    # vice versa (same target appearing with different qualifiers).
    seen_q = {}
    for raw in lines[body_start:]:
        s = raw.strip()
        if not has_arrow(s):
            continue
        q, rest = strip_qualifier(s)
        parts = split_entry(rest)
        if parts is None:
            continue
        tgt = parts[1]
        if tgt in seen_q and seen_q[tgt] != q:
            issues["error"].append(
                f"target '{tgt}' appears with conflicting qualifiers "
                f"('{seen_q[tgt]}' vs '{q}')"
            )
        seen_q[tgt] = q

    return issues


def memory_char_limit() -> int:
    """Live cap, read from config.yaml `memory.memory_char_limit` (else 20000).

    This used to be hardcoded as /20000 while config.yaml said 30000, so the
    report claimed "near cap" at ~19k chars — a false alarm that reached the user
    in the 2026-10-13 backup report.
    """
    cfg = ISKRA_HOME / "config.yaml"
    try:
        m = re.search(r"^\s*memory_char_limit:\s*(\d+)", cfg.read_text(), re.MULTILINE)
        if m:
            return int(m.group(1))
    except OSError:
        pass
    return 20000


def main():
    issues = check_file_integrity()

    print("=== Memory Integrity Check ===")
    print(f"File: {MEMORY_FILE}")
    stats = issues.get("stats")
    if stats:
        limit = memory_char_limit()
        pct = 100.0 * stats["chars"] / limit if limit else 0.0
        print(
            f"Index lines: {stats['index_lines']} | "
            f"Topic files: {stats['topic_files']} | "
            f"Chars: {stats['chars']}/{limit} ({pct:.0f}%)"
        )
        if limit and stats["chars"] > limit:
            issues["warning"].append(
                f"MEMORY.md is {stats['chars'] - limit} chars over the "
                f"configured cap ({limit}) — the memory tool will refuse writes"
            )
        if "critical" in stats:
            print(
                f"Qualifiers : !!!={stats.get('always_read', 0)} always-read | "
                f"!!={stats['critical']} critical | "
                f"!={stats['pinned']} pinned"
            )
    print()

    if issues["error"]:
        print(f"❌ {len(issues['error'])} ERROR(S):")
        for e in issues["error"]:
            print(f"   {e}")
        print()

    if issues["warning"]:
        print(f"⚠️  {len(issues['warning'])} WARNING(S):")
        for w in issues["warning"]:
            print(f"   {w}")
        print()

    if not issues["error"] and not issues["warning"]:
        print("✅ MEMORY.md is clean")
        return EXIT_OK
    if issues["error"]:
        print("❌ Fix errors before this gets worse")
        return EXIT_FAIL
    print("⚠️  Warnings are non-blocking but should be addressed")
    return EXIT_WARN


if __name__ == "__main__":
    sys.exit(main())
