#!/usr/bin/env python3
"""iskra-sentinel — in-container gateway deflate/inflate.

Runs as an s6 service in the iskra-owned gateway scandir (/run/iskra-service/sentinel)
inside the container. It keeps the container alive with only s6 running, stops
the per-profile gateway slot when idle, and starts it again when Telegram has a
pending update or a cron job is due. No docker socket, no host process.

Deflate  = `s6-svc -d /run/iskra-service/gateway-<profile>`: the gateway python
           process exits and its RSS is freed; s6-supervise stays (a few hundred
           KB), so the container keeps running.
Inflate  = `s6-svc -u …`: the gateway starts inside a live container, so there
           is no entrypoint/stage2 replay (roughly 10-20 s to Telegram connect
           instead of a ~30 s cold container boot).

Modes:
  (default)   run forever
  --status    print one line of state and exit
  --inflate   start the gateway slot now
  --deflate   stop the gateway slot now
"""
from __future__ import annotations

import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request

HOME = os.environ.get("ISKRA_HOME", "/opt/data")
SCANDIR = "/run/iskra-service"
LOG_PATH = os.path.join(HOME, "logs", "sentinel.log")
JOBS_PATH = os.path.join(HOME, "cron", "jobs.json")
DB_PATH = os.path.join(HOME, "state.db")
ENV_PATH = os.path.join(HOME, ".env")
PAIRING_PATH = os.path.join(HOME, "platforms", "pairing", "telegram-approved.json")
IDLE_FILE = os.path.join(HOME, "sentinel.idle")  # operator override, seconds

POLL = 5              # seconds between ticks while the gateway is down
CHECK = 10            # seconds between decisions while it is up
POST_RUN_GRACE = 60   # settle time after an inflate or a cron run before deflating
CRON_LEAD = 60        # wake this long before a job's next_run_at
CRON_LOOKAHEAD = 300  # stay up when a job is due within 5 minutes
CLAIM_TTL = 300       # a fire_claim younger than this means the job is running
CRON_STUCK = 600      # if a cron wake produced no run in 10 min, give up on catch-up
CRON_SKIP = 1800      # and don't retry that wake for 30 min


def log(msg: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if os.path.getsize(LOG_PATH) > 2 * 1024 * 1024:
            os.replace(LOG_PATH, LOG_PATH + ".1")
    except OSError:
        pass


def s6bin(name: str) -> str:
    for p in (shutil.which(name), "/command/" + name):
        if p and os.path.exists(p):
            return p
    return name


S6_SVC = s6bin("s6-svc")
S6_SVSTAT = s6bin("s6-svstat")


def slot() -> str | None:
    """The per-profile gateway service dir (gateway-default in this image)."""
    found = sorted(glob.glob(os.path.join(SCANDIR, "gateway-*")))
    return found[0] if found else None


def gw_up() -> bool:
    return gw_pid() is not None


def gw_pid() -> int | None:
    """PID of the gateway process if the slot is up, else None."""
    s = slot()
    if not s:
        return None
    try:
        out = subprocess.run([S6_SVSTAT, s], capture_output=True, text=True, timeout=10, check=False).stdout.strip()
        if not out.startswith("up"):
            return None
        m = re.search(r"up \(pid (\d+)", out)
        return int(m.group(1)) if m else 0
    except Exception:
        return None


def gw_ctl(up: bool) -> bool:
    s = slot()
    if not s:
        log("no gateway slot in " + SCANDIR)
        return False
    try:
        r = subprocess.run([S6_SVC, "-u" if up else "-d", s], capture_output=True, text=True, timeout=15, check=False)
        if r.returncode != 0:
            log(f"s6-svc {'-u' if up else '-d'} failed rc={r.returncode}: {(r.stderr or '').strip()[:200]}")
            return False
        return True
    except Exception as e:
        log(f"s6-svc error: {e!r}")
        return False


def token() -> str | None:
    try:
        with open(ENV_PATH, encoding="utf-8") as f:
            for line in f:
                if line.startswith("TELEGRAM_BOT_TOKEN="):
                    return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return os.environ.get("TELEGRAM_BOT_TOKEN")


def pending(tok: str | None) -> int:
    if not tok:
        return 0
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/getWebhookInfo", timeout=15) as r:
            return int(json.load(r)["result"].get("pending_update_count") or 0)
    except Exception:
        return 0


def send_ack(tok: str | None) -> None:
    if not tok:
        return
    try:
        with open(PAIRING_PATH, encoding="utf-8") as f:
            ids = list(json.load(f).keys())
        if not ids:
            return
        text = os.environ.get("ISKRA_SENTINEL_ACK", "⏳ waking the agent — first reply takes ~20 s")
        data = urllib.parse.urlencode({"chat_id": ids[0], "text": text}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=15)
    except Exception as e:
        log(f"ack failed: {e!r}")


def activity() -> tuple[float, int]:
    """(last message in a telegram session, active turn leases) from state.db."""
    try:
        c = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
        last = c.execute(
            "select max(m.timestamp) from messages m join sessions s on m.session_id = s.id "
            "where s.source = 'telegram'"
        ).fetchone()[0] or 0
        leases = c.execute("select count(*) from session_turn_leases where expires_at > ?", (time.time(),)).fetchone()[0]
        c.close()
        return float(last), int(leases)
    except Exception:
        return 0.0, 0


def _jobs() -> list[dict]:
    try:
        d = json.load(open(JOBS_PATH, encoding="utf-8"))
        jobs = d.get("jobs", d)
        return jobs if isinstance(jobs, list) else list(jobs.values())
    except Exception:
        return []


def _parse(ts: str | None) -> float:
    if not ts:
        return 0.0
    try:
        return datetime.datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return 0.0


def next_due() -> float | None:
    best = None
    for j in _jobs():
        if not j.get("enabled"):
            continue
        ts = _parse(j.get("next_run_at"))
        if ts and (best is None or ts < best):
            best = ts
    return best


def last_cron_run() -> float:
    return max((_parse(j.get("last_run_at")) for j in _jobs()), default=0.0)


def job_running() -> bool:
    """True while any enabled job holds a live fire claim — the scheduler's run promise."""
    now = time.time()
    for j in _jobs():
        if not j.get("enabled"):
            continue
        claim = j.get("fire_claim")
        if isinstance(claim, dict) and claim.get("at"):
            ts = _parse(claim["at"])
            if ts and 0 <= now - ts < CLAIM_TTL:
                return True
    return False


def idle_seconds() -> int:
    try:
        v = int(open(IDLE_FILE, encoding="utf-8").read().strip())
        if v > 0:
            return v
    except Exception:
        pass
    try:
        return max(60, int(os.environ.get("ISKRA_SENTINEL_IDLE", "3600")))
    except ValueError:
        return 3600


def main() -> int:
    if "--status" in sys.argv:
        print(json.dumps({"slot": slot(), "up": gw_up(), "pending": pending(token()),
                          "next_due": next_due(), "last_cron": last_cron_run(),
                          "idle_seconds": idle_seconds()}, default=str))
        return 0
    if "--inflate" in sys.argv:
        return 0 if gw_ctl(True) else 1
    if "--deflate" in sys.argv:
        return 0 if gw_ctl(False) else 1

    log(f"sentinel start: slot={slot()} idle={idle_seconds()}s")
    inflate_ts = time.time()
    last_check = 0.0
    skip_cron_until = 0.0
    last_pid = 0
    expect_start = False
    cron_wake_ts = 0.0

    while True:
        try:
            now = time.time()
            pid = gw_pid()
            if pid is not None and pid != last_pid:
                last_pid = pid
                if expect_start:
                    expect_start = False  # our own inflate
                elif now - inflate_ts > 5:
                    # Start we did not initiate (manual s6-svc -u, crash restart).
                    inflate_ts = now
                    log(f"gateway appeared (pid {pid}); idle clock reset")
            elif pid is None:
                last_pid = 0

            tok = token()

            if pid is None:
                p = pending(tok)
                nd = next_due()
                due = nd is not None and nd <= now + CRON_LEAD and now >= skip_cron_until
                if p > 0 or due:
                    if gw_ctl(True):
                        inflate_ts = now
                        expect_start = True
                        cron_wake_ts = now if p == 0 else 0.0
                        if p > 0:
                            send_ack(tok)
                        log(f"inflate: {'pending=' + str(p) if p > 0 else 'cron due'}")
            elif now - last_check >= CHECK:
                last_check = now
                p = pending(tok)
                last_tele, leases = activity()
                running = job_running()
                nd = next_due()
                lc = last_cron_run()

                # A cron wake that never produced a run means catch-up failed; stop retrying.
                if cron_wake_ts and now - cron_wake_ts > CRON_STUCK and lc < cron_wake_ts:
                    log("WARNING: cron job did not run after wake; skipping cron wakes for 30 min")
                    skip_cron_until = now + CRON_SKIP
                    cron_wake_ts = 0.0

                busy = p > 0 or leases > 0 or running
                soon = nd is not None and nd <= now + CRON_LOOKAHEAD
                settling = now - inflate_ts < POST_RUN_GRACE or now - lc < POST_RUN_GRACE
                if not busy and not soon and not settling and now - last_tele >= idle_seconds():
                    if gw_ctl(False):
                        cron_wake_ts = 0.0
                        age = f"{int((now - last_tele) / 60)}m" if last_tele else "none"
                        nxt = f"{max(0, int((nd - now) / 60))}m" if nd else "none"
                        log(f"deflate: last telegram activity {age}, next job {nxt}")
        except Exception as e:
            log(f"tick error: {e!r}")
        time.sleep(POLL)
    return 0


if __name__ == "__main__":
    sys.exit(main())
