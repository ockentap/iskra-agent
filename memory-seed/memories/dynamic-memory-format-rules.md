# Dynamic memory — format and plugin rules

The store is an index plus topic files. `MEMORY.md` is the root: one line per
child, always resident. A file that only routes is a **synapse**; a file that
holds the memory itself is an **engram**; both are neurons, and the edges decide
which role a file is playing.

## Index line format

An index line is a keyword list, the Unicode arrow, and a bare filename — for
example `alpha beta gamma delta epsilon → topic.md`. Rules:

- Keywords are **space-separated**; a comma in the keyword part is refused.
- Lowercase, 5–20 per line.
- The arrow is `→` (U+2192) with one space on each side. ASCII `->` is refused.
- The target is a bare filename in the same directory as `MEMORY.md` — no path,
  no `~`, no absolute form — and it must already exist.
- One line per child, no duplicate targets, no prose, no `§`.

The structural template line (`keyword,keyword,keyword → file.md`) is the
parser's anchor: it is the only comma-form line allowed, and it is never copied
as an example. Real entries are space-separated.

## Delimiter: newline, not `§`

`MEMORY.md` is newline-delimited: a header block, then one index line per child.
A bare `§` line is a legacy runtime artifact; the validator ignores it, but never
add separators back.

## Plugin enforcement

- Arrow, keyword-count and target validation run on every write to the store
  through `write_file`, `patch`, the memory tool and the recognised shell
  vectors (redirect, `tee`, `sed -i`, command substitution).
- Reads always pass: `cat`, `head`, `tail`, `wc`, `less`, `more`, `bat`, `grep`,
  `ls`, `stat`, `md5sum`, `diff` — with no redirect, live pipe or substitution.
- A file that already carries route lines must keep at least one: a write that
  removes them all is refused as an accidental orphaning of its children.
- A deliberate wholesale rewrite needs `DYNMEM_ALLOW_REWRITE=1` or the sentinel
  file `<home>/state/.dynmem_rewrite_approved`.
- A command, code blob or file body whose text contains the index filename is
  refused even when it writes another file. Build the name from pieces inside
  the script instead of rephrasing the call.
- The guard only reads store files; it makes no network calls and keeps no copy
  of what it reads.

## Verification

When the dynmem repo's validator is installed, it is the authority:

    python3 scripts/verify_index.py MEMORY.md --memdir . --tree --keywords --engrams

Exit 0 and a clean summary line are both required. A profile without the script
relies on the memory tool's write-time guard and the monthly consolidation pass.
