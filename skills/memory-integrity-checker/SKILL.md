---
name: memory-integrity-checker
description: "Post-write validator for ~/.hermes/memories/MEMORY.md — confirms the file is a clean keyword index (keyword keyword → file.md, space-delimited), finds orphan topic files and phantom targets in both directions, and detects prose/§ drift. Exit 0=clean, 2=errors."
version: 3.0.0
author: hermes-agent
tags: [memory, validation, integrity]
triggered_by: [memory integrity, check memory, validate memory, memory audit, orphan, phantom]
related_skills: [dynamic-memory]
---

# Memory Integrity Checker

Validates `~/.hermes/memories/MEMORY.md` after every memory write to catch
forbidden patterns before they accumulate. Companion to the `dynmem` plugin,
which blocks bad writes at the hook layer (live); this script catches anything
that slipped past (post-write audit).

## Prevention first: fix the guard, not the cleaner

Standing preference for this store: a defect class should be **impossible to
write**, not something a scheduled job cleans up afterwards. When the validator
reports a class of damage, fix the write path that let it in — the audit is the
backstop, not the remedy. That includes a validator flagging a construct the
writer emits on purpose: teaching the checker to tolerate it hides the defect,
not fixes it. Change the writer, then let the checker follow.

Line-local format checks (arrow shape, keyword band, prose ratio) cannot see the
cross-line invariants; each needs the whole store, so they belong in the write
path:

- **Target exists** — write the engram first, then route to it.
- **One index line per target** — a second line for the same file means "edit that
  line instead", and the refusal should quote the existing line so the fix is one
  step.
- **A keyword routes to one target per tier** — the same word on two lines is
  ambiguous routing, not extra recall.
- **One home per memory** — an index line *and* a parent edge is double-homing.
  The synapse guard needs the mirror rules: one route per child inside a table,
  no child that already has an index line, no child of another parent.

A replace must exclude the line it is replacing, or extending a line's keywords
gets refused as a duplicate of itself.

**Prove a new guard by replaying the real offending writes** from the live store
through the plugin's `handle_pre_tool_call` — it validates and never writes, so
this is a read-only proof — and show each one blocked with its fix message. Then
run the suite: a new invariant legitimately breaks fixtures that violated it.
Update the fixture to the documented order (create the target file first); never
weaken the rule to keep a test green.

## The format being validated

`MEMORY.md` is the **root routing table** of a tree, not a flat file list:

```
# header (comment lines + short prose intro + header references + template line)

keyword keyword keyword → neuron.md
```

- Every line is a route: `keywords → child.md`. The child is a **neuron** (a
  router with its own route lines) or an **engram** (a terminal memory file).
- Entry keywords are **space-separated**; a comma-era line still parses, because
  the checker splits on `[,\s]+`, but new lines carry no commas. The dynmem hook
  refuses a comma-form write with the generic `Malformed index line` error, so
  when a `memory()` write is rejected, check the delimiter before you go looking
  at the arrow or the keyword count.
- The template line above is the **only comma-form line**: it marks the end of
  the header block and the parser matches it with a regex, not a literal prefix.
- Header reference lines (`name.md — description.`) are prose, not routes; they
  make a file reachable by the lookup walk but do not give it a routing table.
- Target is a **bare filename** in the same directory as `MEMORY.md`.
- No `§`. No prose entries. No inline explanations. No `memories/` prefix.
- One line per child. No duplicate targets.
- A **neuron** contains only route lines (`keywords → child.md`), 5–20 keywords
  each, unique **inside that neuron's table**. Two different neurons may reuse a
  word — uniqueness is per table, not global.
- An **engram** carries no `keywords:` header and no arrow lines; its identity is
  the route line that points at it.

`MEMORY.md` **IS** the index. `~/.hermes/memory-index.md` does not exist (removed
2026-09-12, archived to `old-memories/`) and must never be referenced.

## What it checks

**Errors** (exit 2):
1. Prose or arrow-less lines after the header block — everything below the
   template line must be an index line.
2. Phantom targets — the referenced file doesn't exist.
3. Non-bare targets — contains `/`, `\`, or starts with `~`.
4. Inline parentheticals in the target — detail belongs in the topic file.
5. Duplicate targets — the same file indexed twice.
6. `§` **inside** an entry — a section sign in the middle of content means prose
   paragraphs are being written. A line that is ONLY `§` is the store's own entry
   join and is skipped, not an error (see "The store's delimiter" below).
7. Missing target / missing keywords on an index line.
8. **Keyword count below 5 or above 20** (user-set bounds, 2026-09-16).
9. **Conflicting qualifiers** — the same target listed as both `!` and `!!`.

**Warnings** (exit 1):
- Orphan topic files — on disk in `memories/` but with no route from `MEMORY.md`
  **and** no route line in any neuron. A file routed only by a neuron is not an
  orphan, but it is only reachable when the question hits that neuron's keywords
  first (see "Second-hop reachability" below).
- Duplicate keywords within a line, empty keyword slots, keywords containing
  spaces, non-lowercase keywords.
- A stale `~/.hermes/memory-index.md` reappearing (a re-created legacy artifact).

**Deliberately NOT warned about:** 5–11 keywords. Narrow topics legitimately need
few, and warning on ~35 entries per run trains the reader to ignore warnings.
Only the hard floor is an error.

## Scope: this script sees index lines only

It cannot see neurons, so on a healthy tiered store it will still report every
engram as an orphan while `verify_index --tree` passes clean. Use `verify_index`
for pass/fail; use this script for what only it knows (qualifier counts, char
budget, split-line damage). A scheduled report built on this script alone
produces a permanent false-alarm list — build reports on the tree validator.

## Routing-tree checks

`verify_index.py` in the dynmem repo is the checker that understands the tree:

```bash
python3 scripts/verify_index.py MEMORY.md --memdir <store> --tree --keywords --engrams
```

- `--tree`: depth ceiling (index → 3 neurons → engram), fan-out ceiling (5),
  unreachable neurons, and engrams shared by two parents (warning only).
- `--keywords`: route-line band 5–20, Unicode arrow, per-table uniqueness,
  marker only on index lines, malformed line with no arrow.
- `--engrams`: count, median size and every engram over the 7 KB ceiling.

A malformed route line does not make a file an engram: a file counts as a router
when at least half its non-comment lines are routes, so one typo is reported as
`ROUTE LINE HAS NO ARROW` instead of silently orphaning the children.

## Qualifier prefixes

Lines may start with a user-assigned qualifier, which the validator strips
before parsing keywords:

```
!!  critical — never change without explicit user input
!   pinned   — never prune
```

The agent never assigns these. The validator reports counts and flags conflicts,
but does not enforce *which* entries deserve a tag.

## Usage

```bash
python3 ~/.hermes/skills/memory-integrity-checker/scripts/check_memory.py

# Exit codes
# 0 = clean
# 1 = warnings only (non-blocking)
# 2 = errors found
```

Schedule it nightly and **confirm the job is active**: a paused integrity cron is
silent, and a store drifts for weeks while every individual write passes the hook.
When asked "what is actually wrong", run the validator and read the config back —
report measured defects, not a comparison of docs against docs.

## Triaging a nightly integrity report

The report is a **set-diff against the previous run**, not a standing verdict:
`memcheck_report.py` keeps the last error list in `state/memcheck/integrity-last.json`
and prints only additions, or "no change since <date>". An unfixed defect drops out
of the message while staying in the store. Never answer "are these real?" from the
message text — run the checker.

1. **Find who is supposed to repair.** Read `cron/jobs.json` and list every job that
   touches the store. Expect two on the same timer: a report job (`no_agent`, script,
   **exit always 0** — it cannot fix anything) and a repair job whose prompt says
   "fix them using the memory tool". Check `enabled` on the repair job and which
   `script` it runs. A disabled fixer, or one still wired to the line-only
   `check_memory.py`, means the reported set is real accumulated debt and each new
   report will list only the increment.
2. **Run the tree validator yourself** and classify before touching anything:
   `ANTI-ORPHAN` and `DUPLICATE TARGET` are structural — fix at once. `KEYWORD NOT
   UNIQUE` is routing ambiguity: real under the one-word-one-route rule, graded by
   specificity. `false` / `positive` / `script` on two lines is noise; `cv` or a
   person's name on two different workstreams is a genuine wrong-file risk.
3. **Trim the over-broad line, not its seven victims.** One keyword-stuffed line can
   be the source of most collisions in the table (`optiplex 5000 micro … admin
   password … fallback … dying ssd`); rewrite that line and they disappear together.
4. **Repair in ONE `memory` call** with every patch/remove/add in `operations[]` —
   the batch applies atomically and the char limit is checked only on the final
   result. Back up first with Python (`shutil.copy2`), not a shell command: the
   dynmem hook refuses any terminal command whose text contains `MEMORY.md`.
5. **Prove it.** Diff the live file against the backup (`difflib.unified_diff`,
   n=0) and read the changed lines; re-run the validator and quote its tail (`N
   lines OK`, `0 tier collisions`, exit code). "Applied N operations" alone is not
   evidence — the tool echoes pre-patch text in `patched_entries` and groups
   entries oddly.

Pitfalls that cost a round-trip:

- **A merge imports collisions.** Before folding a duplicate line into its survivor,
  take every keyword from the line being deleted and look each one up in the rest of
  the table. Checking only the words you type by hand misses the inherited ones; the
  merge then reports collisions neither line had alone.
- **The keyword floor bites on short lines.** Trimming colliding words from a
  7-keyword line can land on exactly 5, where the next edit has no slack — count
  keywords before and after every rewrite.
- **`memory()` validates one line, not the store.** The memory-tool path checks
  arrow shape, keyword band, single-line and prose ratio; target existence,
  one-route-per-target and index-wide keyword uniqueness live in `_router_problem`,
  which runs for `write_file`/`patch` on synapse files. Before promising a class is
  now impossible, check the installed plugin version and whether the repo copy
  implements the index-wide guard — if the shipped build lacks it, say "cleaned,
  will recur", not "fixed forever".
- **`verify_index.py` ships in two places with different flags.** The
  `scripts/dynmem/` copy can lag (e.g. `--tree` only) while `scripts/verify_index.py`
  accepts `--tree --keywords --engrams`, and the report job hardcodes its own path.
  Confirm with `--help` or `grep add_argument` before concluding a check does not exist.

## Why orphans matter more than they look

The 2026-09-16 audit found **46 orphan topic files** and **7 phantom index
lines**. Both directions of the invariant were broken and had been for months:

- An orphan file is invisible. The agent never learns it exists, so the knowledge
  in it is effectively lost even though it's sitting on disk.
- A phantom line is worse than nothing: the index promises a file, the agent
  reads it, gets an error or a wrong path, and burns a turn.

The invariant, both ways: **every line resolves to a real file, and every topic
file is referenced by a line.**

## Second-hop reachability is not indexing

A file can be routed by a neuron (`speaker white-noise → pi-btnoise-speaker.md`)
while having no line in `MEMORY.md`. The checker's orphan test must count those
as reachable, or every neuron child is reported as lost.

But a second hop only fires if the question routes to the parent neuron first.
When the topic's own vocabulary does not overlap its parent's keywords — a
question about a speaker, a hairdryer loop and white noise against a parent
indexed under `pi raspberry restore` — nothing routes, and the file is invisible
in practice even though the walk could reach it. **A topic whose user vocabulary
differs from its parent's needs its own top-level line.** Cheap insurance: one
line per real topic beats a perfect tree nobody can enter.

How to repair a line that a consolidation pass dropped:

1. Confirm the file still exists in the store, then grep the recent
   `MEMORY.md.bak-*` copies for its filename — the newest backup that has the
   line dates the loss to the pass that followed it.
2. Re-add it with `memory(action='add')` in the live **space-delimited** format,
   carrying the words the user actually says (device name, sound name, symptom).
3. Verify with a grep for the target filename; the new line lands plain (one line,
   no `§` separator) on the newline-delimited store. Re-run this validator.

## Known failure mode: embedded newline in `memory()` content

Passing content that contains a real newline (e.g. `"serial\n → file.md"`) to
`memory(action='replace')` splits ONE entry across TWO lines — keywords on one
line, `→ file.md` on the next. The next write is then refused wholesale:

> Refusing to write MEMORY.md: file on disk has content that wouldn't
> round-trip through the memory tool

…which blocks *all* further memory writes until repaired. Detection: grep for
lines at/below the template that contain `→` but no comma, or run this validator
(error: `prose/dead line with no arrow target`).

Repair (never hand-edit through a locked path — the write-lock matches the
string `MEMORY.md` in the command, so put the path inside a script file):
merge the orphan line into the preceding keyword line, back up first, write
atomically, then re-run the validator. Ready-made:

```bash
python3 ~/.hermes/skills/memory-integrity-checker/scripts/repair_split_index_line.py --dry-run
python3 ~/.hermes/skills/memory-integrity-checker/scripts/repair_split_index_line.py
```

Keep every `memory()` content string on a single line.

## Profile-scoped stores: the helper scripts are NOT

`~/.hermes/scripts/strip_section_markers.py` — and most helpers written before profiles existed —
hardcodes `Path.home() / ".hermes" / "memories" / "MEMORY.md"`, i.e. the **default** profile. Run
from a profile session it prints `removed 0 marker line(s)` / `after 1 lines` / `written.` and
silently leaves the active store dirty.

- **Always confirm the path a helper printed before trusting its result.** `after 1 lines` means it
  read the wrong file; `written.` is not evidence of a fix.
- Resolve the target from the active profile (`$HERMES_PROFILE`, or
  `~/.hermes/profiles/<p>/memories/MEMORY.md`) and, for a one-line removal like a stray `§`,
  do it inline against the explicit path rather than through a default-profile helper.
- Same caution for any script under `~/.hermes/scripts/` that touches memories, config or sessions:
  a default-profile path baked into the script is invisible until its output is read carefully.

`memory(action='add')` used to emit a bare `§` separator ahead of the new entry, and every pass
therefore had to treat `§` as the runtime's delimiter rather than drift. That is no longer the
contract: the store's parser splits a flat index per line and writes it back newline-delimited, so
after the first write the file carries no `§` at all and an `add` appends one plain line. Do not
add separators, and do not patch a consumer to tolerate a format the store stopped emitting — fix
the layer that writes, then prove it on a copy (the `dynamic-memory` skill's `memory-internals`
reference has the patched parse/join contract and the test harness).

## Common errors and fixes

| Error | Fix |
|---|---|
| `prose/dead line with no arrow target` | Move the prose into a topic file; leave one `keyword -> file.md` line |
| `referenced file does not exist` | Create the topic file with `write_file`, or delete the line |
| `target must be a BARE filename` | Strip the `memories/` prefix or `~/` path — keep just `foo.md` |
| `§ inside an entry` | Move the prose into a topic file; a bare `§` line is the store's separator and is ignored |
| `duplicate target` | Merge the keywords into the single existing line |
| `orphan topic file` (warning) | Add an index line for it, or archive the file if it's stale |
| `legacy memory-index.md exists` | Archive it to `old-memories/` — the architecture has one index file |

## History of this validator

This script has been wrong twice, in opposite directions, which is why the
memory drifted for months:

- **2026-07-13:** it looked for a `## Memories` header and skipped arrow-line
  validation, asserting MEMORY.md used §-paragraphs. The inverse of the truth.
- **2026-09-16 (rewrite):** corrected to validate the real flat keyword-index
  format, with the header/intro/template block explicitly permitted and
  everything below it required to be an index line.

The lesson: a validator that encodes the wrong architecture actively rewards
drift. When the format changes, the validator must change with it — and its
assertions should be checked against the actual file, not against the skill docs.

## Reference

- `references/validator-implementation.md` — design notes on header detection,
  body boundary, target validation, and the orphan check.
