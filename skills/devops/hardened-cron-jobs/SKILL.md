---
name: hardened-cron-jobs
description: Use when authoring or auditing a scheduled job.
version: 1.0.0
author: Iskra
license: MIT
tags: [cron, hardening, reliability, lan, discovery]
triggered_by: [new cron job, cron audit, job spams chat, hardcoded ip, cron hardening, scheduled job design]
metadata:
  hermes:
    tags: [cron, reliability, devops]
    related_skills: [cron-failure-triage, silent-watchdog-cron, agent-goal-loops]
  iskra:
    tags: [cron, reliability, devops]
    related_skills: [cron-failure-triage, silent-watchdog-cron]
---

# Hardened cron jobs

In a home setup the environment is dynamic. Addresses come from DHCP, machines are
powered off overnight, disks get unplugged, services restart, the tailnet gets re-keyed.
A job that assumes a fixed address or 100% uptime is broken by default — it simply has
not failed yet. **Hardcoding a LAN IP is an amateur failure, not bad luck.**

Every job that reaches outside its own process must survive two cases without an edit:
the target is **absent** (it must not lie or shout) and the target is **present at a
different address** (it must find it). This skill is the standard for authoring and
auditing those jobs.

## When to Use

- Creating, reviewing, or debugging any `no_agent` job or script-driven scheduled job.
- A job spams chat, reports a target as failed while it was merely off, or went quiet
  after an address changed.
- Auditing the whole cron set after a host move, a DHCP change, or a restore.
- Not for post-mortem triage of an alert already firing — that is `cron-failure-triage`.

## Rules

1. **Discover the host; never pin it.** Resolve in this order and stop at the first
   host that answers *and authenticates*: env override → mDNS/DNS name → tailnet node
   name → last-known addresses → cached last-good → LAN sweep for the service's protocol
   banner. A literal IP may appear only as a *candidate* in the known list, never as the
   only address. Use `scripts/lanhost.py`; do not hand-roll a second ladder.
2. **Absence is a state, not an error.** Target powered off, unplugged, or off-LAN →
   exit 0 with **no output**. Only a target that is reachable but misbehaving is a
   failure. A dead address and a sleeping machine produce the same symptom; the job must
   not report both as faults.
3. **Escalate absence by duration, not by tick.** Keep a consecutive-absence counter in
   a state file; print one line when the threshold for the job's cadence is crossed, then
   reset. `lanhost.py pick` records the streak and `lanhost.py absent --threshold N`
   prints the escalation exactly once. A backup target that has been unreachable for two
   nights is news; one that is off at 3 a.m. is not.
4. **Silence is the success signal.** `no_agent` stdout **is** the message: empty stdout
   plus exit 0 means "nothing to say". Print only transitions — a delivery completed, a
   threshold crossed, a repair performed — never a per-run heart-beat.
5. **Bound the wall clock below the schedule interval.** Every network call needs a
   connect timeout; every script needs an overall `timeout N` (shell) or an internal
   deadline, with N comfortably under the cadence. Take a `flock` so a slow tick and the
   next tick cannot stack; the scheduler's own kill (default 3600 s) is a backstop, not
   the plan. Persist work per unit so a killed run resumes instead of restarting.
6. **Put state where the data lives, and make actions idempotent.** A job that mutates a
   remote box keeps its state on that box (seen/installed markers, watermarks). A retry
   after a half-finished run must dedupe, not duplicate. Local state files are for the
   absence counters and delivery markers only.
7. **No secret in argv, stdout, or logs.** Key files (`0600`) plus
   `BatchMode=yes -o IdentitiesOnly=yes`; credentials read from env or a file, never
   passed as `-p`, never echoed, never included in an error string. Log the host and the
   reason, not the command line that carried the credential.
8. **A job that swallows its own fault is worse than one that fails.** The scheduler
   judges the exit code only: a script that prints an error and exits 0 reads as healthy
   forever. Three outcomes, three shapes:
   - success / nothing to do → exit 0, empty stdout;
   - absent or blocked → exit 0, counter, one line when the threshold is crossed;
   - present-but-broken → **non-zero** with a one-line reason, so the retry net sees it.
9. **Alert fatigue is a failure mode.** N consecutive failures with the same reason must
   escalate once, not every tick. Cap the repeats inside the job (streak counter) and let
   `cron_failwatch.py` own transient retries. A channel that cries every 15 minutes has
   no signal left when something real happens.
10. **Prove it with a run, not with a reading.** Drive the job with the target **off** →
    expect rc 0 and empty stdout. Then drive it with the target reachable at an address
    the job was not told about (stale known list, changed lease) → expect it to find and
    act on the target by itself. A fix that was only code-reviewed is unproven.

## Checklist (apply to every job)

- [ ] No literal IP is the *only* address; a discovery ladder exists (pass a bogus
      `--env` value and confirm the job still finds the target).
- [ ] Target absent → rc 0, empty stdout, no retry storm.
- [ ] Nothing to do → rc 0, empty stdout.
- [ ] Absence/failure streaks are capped; one escalation per threshold window.
- [ ] `timeout` (or internal deadline) is shorter than the cadence; `flock` present for
      anything under ~30 minutes or anything that mutates shared state.
- [ ] Mutable state lives on the target; a rerun dedupes.
- [ ] No password, token, or key material in argv, stdout, or log lines.
- [ ] A genuine fault exits non-zero with a useful one-liner.
- [ ] Demonstrated both ways (target off; target at a new address).

## Implementation

`scripts/lanhost.py` — stdlib-only resolver usable from shell and Python. It probes
bounded, authenticates with ssh keys (never a password), caches last-good, and keeps the
absence counter.

```sh
HOST=$(python3 "$(dirname "$0")/lanhost.py" pick --name nas \
        --env HERMES_BACKUP_HOST --mdns nas.local --tailscale nas-node \
        --known 192.168.1.50 --ssh-user backup --ssh-key "$KEY" \
        --ssh-known-hosts "$KNOWN" --state-dir "$STATE")
if [ -z "$HOST" ]; then
  python3 "$(dirname "$0")/lanhost.py" absent --name nas \
    --label "Backup target" --threshold 2 --state-dir "$STATE"
  exit 0                       # absent: silent, counted, retried next tick
fi
REMOTE="backup@$HOST"
```

Banner sweep is the last rung and the slowest (~2 s for a /24): enable it only for LAN
hosts whose lease can move (`--sweep auto`), not for tailnet nodes.

`scripts/cron_hardening_audit.py` — scans `cron/jobs.json` and the scripts it points at
for literal hosts without a ladder, network calls without a bound, missing locks,
password-shaped argv, and host-specific absolute paths. Run it after adding a job and
when reviewing the set.

```sh
./cron_hardening_audit.py --profile <profile-dir>
```

The linter cannot judge intent. "Absence exits 0", "one alert per outage" and "state on
the target" still need a read of the script; the checklist above is that read.

## Audit procedure

1. Run the linter over enabled jobs. Every `host-literal`, `no-bound`, `no-lock`,
   `secret-argv` row is a defect until fixed or justified in the job record.
2. For each flagged script, apply the ladder and split absence from fault per rule 8.
3. Prove it: run with the target off (rc 0, empty), then with the target reachable at an
   address the job did not know (or a bogus override in front of the real address).
4. Only then mark the job hardened. Reading the code is not evidence.

## Why each rule exists

- A DHCP lease moves and a literal address dials a dead host every tick until someone
  notices — the job never reports "wrong address", only "connection refused", forever.
- A machine powered off by design produced ~8 hours of identical alerts in one night;
  the real fault, when it comes, is buried in that noise.
- A sweep without a deadline turns every tick into a 30-second hang, and overlapping
  ticks turn one slow run into several.
- An action repeated on retry duplicates data (installed games, sent reminders, copied
  backups) and the duplicate is discovered later than the missing one.
- A password in argv is visible in `ps` to every user on the box and lands in shell
  history; a password in stdout lands in the cron run file and the chat.
