# How to Write Memories

Rulebook for dynmem. The retrieval path lives in MEMORY.md's header.

## What it is for

Memory exists so the user rarely has to say "check past conversations". When a
topic repeats, give it an engram and an index line — that is the whole test.

## Index line

```
keyword keyword keyword → file.md
```

- bare filename in this directory; no path, no `~`, no directory prefix
- keywords separated by **spaces**; a comma line is rejected by the hook
- Unicode `→` only; ASCII `->` is rejected
- **5–20 keywords**: below 5 the validator fails, above 20 it fails; never pad
- one line per file, no duplicate targets, no prose

## Keywords

Prefer the user's own words over the file's jargon: a symptom query says "camera
won't respond", not "PTZ endpoint 500". Plain failure words for the thing
(`broken`, `won't respond`, `stopped`) are high signal — they route the
frustrated version of the question.

Never pad with generic words (`use`, `file`, `update`, `help`, `check`): they
match nearly everything. Good sources are synonyms, proper nouns, filenames,
port numbers and error signatures. Do not invent acronyms or spellings.

A topic in two languages gets two index lines pointing at one file; never mix
languages in one line.

## Topic files — engrams

One subject per file: **2–6 KB, ceiling 7 KB**. Conclusion first, evidence
after (commands, paths, values, dates) — never a chronological log.

Split by **aspect**, not by size: `<neuron>-<aspect>.md`, one route line per
sibling in the neuron, keywords unique in that table; never `-part1`/`-part2`.
Small topics (300–1500 chars) stay whole. No `keywords:` header, no
`## Related memories` block, no arrow lines inside an engram.

## Editing an existing file

Read it first; never blind-overwrite. If the edit adds a concept, add its
keywords to the index line, in the user's phrasing. If it removes one, remove
them. Then re-check the index with the validator the profile ships.

## Markers — only the user assigns them

- `!` pinned — never pruned; content may still be updated
- `!!` critical — no change without the user's explicit approval
- `!!!` always-read — injected at the first turn of every session; stronger
  markers include the weaker ones.

Tagged entries may not be deleted, moved, or downgraded — dynmem refuses the
call. With the user's approval set `DYNMEM_ALLOW_REWRITE=1` or create
`<home>/state/.dynmem_rewrite_approved`, then retry.

Never tag a fact that changes: IPs, versions, prices, enabled/disabled status.

## Dead conventions

`§` separators, `|` pipes, `a,b,c` commas, ASCII `->`, `keywords:` headers in
engrams, `## Related memories` blocks, phantom targets, orphan files, duplicate
target lines.

## User-correction rule

When the user corrects a fact, fix the skill or memory that carries it, not just
the reply.
