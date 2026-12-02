# Monthly consolidation

Cron job `memory-consolidate-monthly` (04:00 on the 1st) is an LLM pass that
keeps the index structurally clean so the watchdog's arithmetic stays honest.

## What a pass checks

- **Duplicate targets** — two lines pointing to one file: merge the keywords.
- **Orphans** — files on disk with no line, and lines whose file is gone.
- **Prose** — any non-entry line below the template line.
- **Keyword bounds** — a line under 5 or over 20 keywords.
- **Stale pointers** — the topic changed enough that its keywords no longer
  describe it.

## Rules

- Never delete content to fix a count. Move detail into the topic file, or archive
  the whole topic.
- Archive before remove: move the file to `archived memories/` and record its
  index line in `archived memories/archived-memories.md`.
- Never touch `!!!` / `!!` / `!` lines except a keyword-union merge.
- Mutate `MEMORY.md` only through the memory tool — never with shell or file
  tools.
- If nothing needs changing, reply nothing.
