# Validator implementation notes

Design notes for `scripts/check_memory.py` (rewritten 2026-09-16).

## The format

`MEMORY.md` is a flat keyword index:

```
# Dynamic Memory Index            ← comment/prose header block

<prose intro, 4 lines>
keyword,keyword,keyword -> file.md   ← template example line, marks end of header

keyword,keyword -> foo.md        ← body: index lines ONLY, from here down
```

## Header vs body boundary

The header is permitted prose. The body is permitted **only** index lines. The
boundary is found by scanning for the first line that starts with
`keyword,keyword,keyword` (the template example), and treating everything up to
and including it as header.

Everything after that line must contain an arrow and a valid target. Anything
else is an error.

This is what lets the file carry a short explanation of itself — which the user
explicitly wanted ("a very short explanation at the top of how dynamic memory
works and what template for new memory entries need to be followed") — without
opening a door for prose entries.

## Target validation

For each index line, target is everything after `->` (or the Unicode arrow):

- **Non-empty.**
- **No `/` or `\`** — must be a bare filename in the same directory. This is the
  rule the user stated: *"file.md (this being in the same dir as MEMORY.md)"*.
- **No leading `~`.**
- **No parentheses** — an inline explanation means the detail is in the wrong
  place.
- **No spaces** (except the literal `file.md` template placeholder).
- **Must exist** on disk at `MEMORY_DIR / target`, unless it's the template
  placeholder.

## Keyword validation

- Split on `,`.
- Duplicates within a line → warning (usually means two lines were merged badly).
- Empty slots → warning.
- Keywords containing spaces → warning (a keyword with a space is a phrase, not a
  keyword).
- Non-lowercase → warning.
- Count < 3 or > 25 → warning. Target range is 5–20.

## Bidirectional invariant check

```python
indexed = {target for each index line}
on_disk = {p.name for p in MEMORY_DIR.glob("*.md")} - {"MEMORY.md", "USER.md"}
orphans = on_disk - indexed
```

Any orphan is a warning. It's a warning rather than an error because archiving
topic files is a legitimate action — but it should always be investigated,
because an orphaned file is invisible to recall.

## Banned: `§`

Any `§` in the file is an **error**. It was meant as a paragraph separator and
instead caused agents to write paragraphs of prose into the index. Zero
tolerance.

## Legacy artifact check

If `~/.hermes/memory-index.md` exists, warn. It's a removed design artifact; its
reappearance means an agent is following stale docs. Archive it.

## Exit codes

- `0` — clean
- `1` — warnings only (orphans, keyword hygiene)
- `2` — errors (structural violations)

## Prior versions and why they were replaced

**v1 (2026-06-09 → 2026-07-13):** looked for a `## Memories` section header and
applied arrow-entry validation to MEMORY.md.

**v2 (2026-07-13 → 2026-09-16):** inverted the model — asserted MEMORY.md uses
`§`-separated paragraphs, required `§` to be present (warning if absent!), and
deliberately skipped arrow validation as "belonging to memory-index.md". It
would have flagged the correct file as broken and passed a file full of prose
paragraphs as clean.

**v3 (2026-09-16):** validates the actual flat keyword-index format.

The failure mode across v1 and v2 was encoding the architecture from the skill
docs instead of from the file and the runtime source. Verify against the
artifact, never against the documentation about the artifact.
