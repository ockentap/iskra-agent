# Memory write discipline — write while the conversation is open

Applies to every turn. This is an instruction, not a topic summary.

## Trigger

A durable fact appears that the store does not already contain: a decision, a
preference, an identifier (IP, port, hostname, UUID, path, version, PIN), a
correction of something memory says, or a change of environment. Write it in the
SAME turn, before the reply goes out.

## Never

- Never wait for the nudge counter, the idle optimiser, or the end of the session.
- Never ask permission for a fact the user stated, and never announce the write
  ("noted", "saved") — it is housekeeping, not conversation.
- Never put prose, explanation or paragraphs in the index. One route line only.

## Chain it — one turn, not an extra round-trip

Attach the writes to the tool batch already going out, in parallel with the next
read, exec or edit:

- topic file: `write_file` (new) or `patch` (existing),
- index line: the `memory` tool, one line `kw kw → topic.md`.

A purely conversational turn with nothing else to call: those two calls together
in one assistant message, then the answer. Two `memory` operations inside one
call beat two separate calls, and a memory-only round-trip is a wasted request.

## Triage — never duplicate a subject

1. An engram's title already covers the fact → update that file. No new index line.
2. A neuron covers the subject but this aspect is new → write the engram and add
   ONE route line inside that neuron.
3. Nothing covers the subject → create the neuron: index line → neuron → engram.

Depth stays index → neuron → engram. A second neuron for a subject that already
has one, or an engram reachable from both the index and a neuron, is the defect
the validator calls DOUBLE-HOMED.

## Shape the validator enforces

- Index: 5-20 space-separated keywords, Unicode `→`, bare `topic.md`, no comma,
  and no keyword already used on another index line.
- Neuron: route lines only (`kw kw → child.md`), 5-20 keywords each, no prose.
- Engram: starts `# <title>`, then `Part of: <neuron>.md.`, 2-6 KB; split an
  aspect out before the 7 KB ceiling.
- Identifiers verbatim — they are how a later session re-checks the fact.

## Miss repair — same turn, or the miss repeats

A recall that needed step 2 or deeper (grep, archive, MCP, session_search) while the
answer already sat in an engram is a routing defect, not a success. Repair it in that
same turn: patch the owning index line with the exact nouns the user typed that were
missing — proper names, model numbers, VINs, symptom words — keeping 5-20 keywords
and the one-line shape. If the grep hit a neuron but the engram is deeper, repair the
neuron's route line instead.

- Never open a second line for a subject that already has one, and never duplicate the
  engram to make a route exist (Triage 1).
- A miss with no engram at all is a creation, not a repair: normal triage.
- Missing keywords are cheap; the next session pays for them as a blind grep.

## Cost rule

The index is paid for in every session. One line per subject, no synonyms, no
restating the header. Detail belongs in the engram, which is only read on a match.
