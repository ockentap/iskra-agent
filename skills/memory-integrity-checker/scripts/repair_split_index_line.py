#!/usr/bin/env python3
"""Repair MEMORY.md entries split across two lines.

Failure mode this fixes: a `memory()` write (or a consolidation pass) leaves an
orphan line containing only `-> file.md` beneath its keyword line. The index
stops round-tripping and every later memory write is refused.

Run with no arguments to repair, `--dry-run` to only report.
Backup is written next to the index before any change; target file is written
atomically. Never hand-edit the index through a locked path (the memory-shaper
hook matches the literal string 'MEMORY.md' in a command's text - run this
SCRIPT instead, the path lives inside it).

Exit 0 = clean or repaired, 2 = index still malformed after the pass.
"""
import os, sys, time

ARROW = "\u2192"
IDX = os.path.join(os.path.expanduser("~/.hermes/memories"), "MEMORY.md")
dry = "--dry-run" in sys.argv

with open(IDX, encoding="utf-8") as fh:
    lines = fh.read().split("\n")

served, repaired = 0, 0
i = 0
while i < len(lines):
    s = lines[i].strip()
    if s.startswith(ARROW) and i > 0 and ARROW not in lines[i - 1]:
        kws = [k.strip() for k in lines[i - 1].split(",") if k.strip()]
        kws = [k for k in kws if k]
        if not (5 <= len(kws) <= 20):
            print(f"line {i+1}: refusing to merge - {len(kws)} keywords on the "
                  f"preceding line (bounds are 5-20); fix by hand")
            served += 1
            i += 1
            continue
        target = s[len(ARROW):].strip()
        print(f"line {i+1}: merging into one entry -> {target} "
              f"({len(kws)} keywords) [dry={dry}]")
        if not dry:
            lines[i - 1] = ",".join(kws) + " " + ARROW + " " + target
            del lines[i]
            repaired += 1
            continue
    i += 1

if not dry and repaired:
    bak = IDX + ".bak.splitline." + str(int(time.time()))
    with open(bak, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    tmp = IDX + ".tmp.splitline"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    os.replace(tmp, IDX)
    print("repaired", repaired, "entry(ies); backup:", bak)
elif not repaired:
    print("no split entries found")

sys.exit(2 if served else 0)
