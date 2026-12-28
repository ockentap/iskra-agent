#!/usr/bin/env python3
"""Audit cron jobs against the hardened-cron checklist.

Reads <profile>/cron/jobs.json, resolves each enabled job's script, and flags the
mechanical violations. It cannot judge intent: "absent target exits 0" and "alert
once per outage" still need a human read. What it does catch is everything a
literal address, a missing bound or a secret on a command line looks like.

Checks
  host-literal   a private/tailnet IP with no discovery ladder in the file
  no-bound       network calls without timeout/ConnectTimeout/--max-time
  no-lock        sub-30m cadence without flock (ticks can stack)
  secret-argv    password-shaped arguments or sshpass
  abs-home       /home/<user> path that breaks when the home moves

Usage
  cron_hardening_audit.py [--profile DIR] [--json] [--verbose]
Exit code 0 always: this is a report, not a gate.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

IP_RE = re.compile(
    r"\b(?:192\.168\.\d{1,3}\.\d{1,3}"
    r"|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})\b"
)

DISCOVERY_MARKERS = (
    "lanhost", "HOST_CANDIDATES", "OCREPORT_HOSTS", "BATOCERA_HOST",
    ".local", "tailscale status", "tailscale ip", "avahi", "getent hosts",
    "resolve(", "hosts.txt",
)

NET_CALL_RE = re.compile(
    r"\b(ssh|scp|rsync|curl|wget|nc|ncat|socat|paramiko)\b|/dev/tcp/"
)
BOUND_RE = re.compile(
    r"\btimeout\s+\d|ConnectTimeout|--max-time|--timeout|alarm\(|signal\.alarm"
    r"|timeout=[0-9]|asyncio\.wait_for|settimeout\("
)
LOCK_RE = re.compile(r"\bflock\b|acquire_lock|fcntl\.flock")
SECRET_RE = re.compile(
    r"sshpass|password\s*=\s*[\"'][^\"']+|passwd\s*=\s*[\"']|-o\s+PasswordAuthentication=yes"
    r"|Authorization:\s*(Basic|Bearer)\s+\w+",
    re.IGNORECASE,
)
# A lock is only owed by a script that mutates something; a read-only poller at
# 5-minute cadence may overlap harmlessly.
MUTATE_RE = re.compile(
    r"(?:^|[^0-9&<])>\s*[^&|]|>>|: >|\brm\s|\bmv\s|\bcp\s|\binstall\s|\btee\s"
    r"|\bsystemctl\s+(?:start|stop|restart|enable|disable)\b|\bscp\s|\brsync\s.*:"
    r"|\.write_text\(|json\.dump\(|save_state\(|open\([^)]*['\"][wa]"
    r"|-X\s*POST|method\s*=\s*['\"]POST",
    re.IGNORECASE,
)



def cadence_minutes(display: str, sched: dict | None) -> float | None:
    text = (display or "").strip().lower()
    m = re.fullmatch(r"every\s+(\d+)\s*m(?:in|inute)?s?", text)
    if m:
        return float(m.group(1))
    if text.startswith("every ") and text.endswith("h"):
        try:
            return float(text.split()[1].rstrip("h")) * 60
        except ValueError:
            return None
    if sched and sched.get("kind") == "interval":
        try:
            return float(sched.get("minutes") or sched.get("every") or 0) or None
        except (TypeError, ValueError):
            return None
    return None


def audit(profile: str) -> list[dict]:
    jobs_path = os.path.join(profile, "cron/jobs.json")
    scripts_dir = os.path.join(profile, "scripts")
    with open(jobs_path, encoding="utf-8") as f:
        raw = json.load(f)
    jobs = raw if isinstance(raw, list) else raw.get("jobs", [])

    out = []
    for job in jobs:
        if not job.get("enabled"):
            continue
        script = job.get("script")
        text = ""
        resolved = None
        if script:
            resolved = script if os.path.isabs(script) else os.path.join(scripts_dir, script)
            try:
                with open(resolved, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                # Follow one hop into a python file the wrapper execs, so a lock or
                # timeout implemented in the .py is credited to the job.
                for ref in re.findall(r"python3?\s+([\w./-]+\.py)", text):
                    target = ref if os.path.isabs(ref) else os.path.join(os.path.dirname(resolved), ref)
                    try:
                        with open(target, encoding="utf-8", errors="replace") as f2:
                            text += "\n" + f2.read()
                    except OSError:
                        pass
            except OSError:
                text = ""
        prompt = job.get("prompt") or ""
        blob = text + "\n" + (prompt if not script else "")
        # Ignore comment lines and explicitly suppressed lines: history notes and
        # intentional host-local paths are not violations.
        code = "\n".join(l for l in blob.splitlines()
                         if not l.lstrip().startswith("#")
                         and "lint: allow" not in l and "cron-hardening: allow" not in l)

        flags = []
        ips = sorted(set(IP_RE.findall(blob)))
        if ips and not any(m.lower() in blob.lower() for m in DISCOVERY_MARKERS):
            flags.append("host-literal:" + ",".join(ips[:3]))

        if text and NET_CALL_RE.search(code) and not BOUND_RE.search(text):
            flags.append("no-bound")

        minutes = cadence_minutes(job.get("schedule_display") or "", job.get("schedule"))
        if (text and minutes is not None and minutes < 30
                and not LOCK_RE.search(text) and MUTATE_RE.search(code)):
            flags.append("no-lock")

        if text and SECRET_RE.search(code):
            flags.append("secret-argv")

        if text and re.search(r"/home/[a-z]+/\.(?:hermes|local|config)\b", code):
            flags.append("abs-home")

        out.append({
            "id": job.get("id"),
            "name": job.get("name"),
            "kind": "script" if script else "agent",
            "script": script,
            "schedule": job.get("schedule_display"),
            "last_status": job.get("last_status"),
            "flags": flags,
        })
    return out


def audit_file(path: str) -> list[str]:
    """Cadence-independent checks for one script — the shape the creation gate uses."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return ["unreadable"]
    code = "\n".join(l for l in text.splitlines()
                     if not l.lstrip().startswith("#")
                     and "lint: allow" not in l and "cron-hardening: allow" not in l)
    flags = []
    ips = sorted(set(IP_RE.findall(code)))
    if ips and not any(m.lower() in text.lower() for m in DISCOVERY_MARKERS):
        flags.append("host-literal:" + ",".join(ips[:3]))
    if NET_CALL_RE.search(code) and not BOUND_RE.search(text):
        flags.append("no-bound")
    if SECRET_RE.search(code):
        flags.append("secret-argv")
    return flags


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default=os.environ.get("ISKRA_PROFILE_HOME")
                    or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--file", help="audit one script and print {flags: [...]}")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--verbose", action="store_true", help="also list clean jobs")
    args = ap.parse_args(argv)

    if args.file:
        print(json.dumps({"file": args.file, "flags": audit_file(args.file)}))
        return 0

    rows = audit(args.profile)
    if args.json:
        print(json.dumps(rows, indent=1))
        return 0

    flagged = [r for r in rows if r["flags"]]
    for r in rows:
        if not r["flags"] and not args.verbose:
            continue
        mark = "FLAG" if r["flags"] else "ok  "
        print(f"{mark} {r['id']} {r['name'][:44]:44} [{r['kind']:6}] "
              f"{','.join(r['flags']) or '-'}")
    print(f"\n{len(flagged)} of {len(rows)} enabled jobs flagged; "
          f"{len(rows) - len(flagged)} clean.")
    return 0


if __name__ == "__main__":
    sys.exit(main())