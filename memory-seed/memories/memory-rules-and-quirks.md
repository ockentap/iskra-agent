# Memory rules + quirks

## Actions

- `add` — appends one entry. Exact duplicates are refused.
- `replace` — replaces the WHOLE matched entry. `old_text` only locates it; the
  matched span is not spliced into the new text.
- `remove` — deletes the matched entry. The substring must match exactly one entry.
- Batches are all-or-nothing and are budget-checked against the final state.

## The store is newline-delimited

- A flat index is parsed one entry per line. The preamble up to and including
  the template line stays one entry, so `replace`/`remove` on header text are
  refused: use `patch` for a single header line, or the approved rewrite path.
- The store writes entries back with newlines when that round-trips exactly. A
  legacy `§` separator line is ignored by the validator; never add one.
- The tool rewrites the whole file from parsed entries, so leading indentation
  and blank lines are dropped on the next write. Do not rely on them.

## Quirks worth knowing

- The in-prompt copy is a frozen snapshot taken at session start. A write is
  visible to the next session, not the current one.
- Content is scanned before it is accepted: prompt-injection and
  credential-exfiltration shapes are refused, not stored.
- If a write is refused for capacity, retry as one batch that removes or shortens
  stale entries AND adds the new one — the limit is checked on the final result
  only.
- Never delete on prune. Move the file to `archived memories/` and record its
  index line in `archived memories/archived-memories.md`; pruned is not deleted.
