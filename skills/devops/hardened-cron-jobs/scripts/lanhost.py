#!/usr/bin/env python3
"""Resolve a LAN/tailnet host without a literal address.

The ladder, in order:
  1. environment override          --env VAR
  2. mDNS / DNS name               --mdns name.local
  3. Tailscale node name           --tailscale node
  4. known addresses               --known 192.168.0.10,192.168.0.16
  5. last-good address (cache)     state-dir/lanhost-<name>.json
  6. LAN sweep for a protocol banner  --sweep auto|<cidr>

Absence is a normal state, not an error: `pick` prints nothing and exits 0 when
nothing answers. Callers treat an empty result as "target off, try next tick".

Credential rule: this helper never handles passwords. Authentication is done by
ssh itself (key files, BatchMode), so no secret can appear in argv or output.

CLI:
  lanhost.py pick  --name nas --mdns nas.local --tailscale nas-node \
                   --known 192.168.1.50 --ssh-user backup --ssh-key ~/.ssh/backup_key
  lanhost.py absent --name nas --label "Backup target" --threshold 2
  lanhost.py self  [--iface tailscale0] [--json]

Python:
  from lanhost import resolve, absence
  host = resolve(name="nas", mdns=("nas.local",), tailscale="nas-node",
                 known=("192.168.1.50",), ssh_user="backup", ssh_key="/path/key")
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime

DEFAULT_STATE_DIR = os.environ.get("LANHOST_STATE_DIR") or os.path.join(
    os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes"), "state")

SSH_BANNER = r"^SSH-"


def _now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def _dedupe(items):
    seen, out = set(), []
    for item in items:
        item = (item or "").strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


# ---------------------------------------------------------------- state files

def _state_path(name: str, state_dir: str | None = None) -> str:
    d = state_dir or DEFAULT_STATE_DIR
    os.makedirs(d, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    return os.path.join(d, f"lanhost-{safe}.json")


def _load(name: str, state_dir: str | None = None) -> dict:
    try:
        with open(_state_path(name, state_dir), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(name: str, data: dict, state_dir: str | None = None) -> None:
    path = _state_path(name, state_dir)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


# ------------------------------------------------------------------- probing

def _probe(host: str, port: int, banner: str | None, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            if not banner:
                return True
            s.settimeout(timeout + 0.5)
            data = s.recv(256).decode("latin1", "replace")
            return bool(re.search(banner, data, re.IGNORECASE | re.MULTILINE))
    except OSError:
        return False


def _ssh_ok(host: str, user: str, key: str | None, known: str | None,
            timeout: float) -> bool:
    cmd = ["ssh"]
    if key:
        cmd += ["-i", key, "-o", "IdentitiesOnly=yes"]
    cmd += ["-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(max(1, timeout))}",
            "-o", "StrictHostKeyChecking=accept-new"]
    if known:
        cmd += ["-o", f"UserKnownHostsFile={known}"]
    cmd += [f"{user}@{host}", "true"]
    try:
        return subprocess.run(cmd, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, check=False,
                              timeout=timeout + 4).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# ------------------------------------------------------------------ discovery

def _mdns_lookup(names, deadline: float, timeout: float) -> list[str]:
    out = []
    for name in names:
        if time.monotonic() >= deadline:
            break
        try:
            infos = socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_STREAM)
            out += [i[4][0] for i in infos]
        except OSError:
            pass
        if not out:  # avahi-resolve is more reliable for .local than libc here
            try:
                res = subprocess.run(["avahi-resolve", "-n", name], capture_output=True,
                                     text=True, timeout=max(1.0, timeout), check=False)
                for line in res.stdout.splitlines():
                    parts = line.split()
                    if len(parts) >= 2 and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", parts[1]):
                        out.append(parts[1])
            except (OSError, subprocess.TimeoutExpired):
                pass
    return _dedupe(out)


def _tailscale_ip(node: str) -> str | None:
    try:
        raw = subprocess.check_output(["tailscale", "status", "--json"],
                                      stderr=subprocess.DEVNULL, timeout=6)
        status = json.loads(raw)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    peers = status.get("Peer") or {}
    candidates = list(peers.values()) if isinstance(peers, dict) else list(peers)
    self_ = status.get("Self")
    if isinstance(self_, dict):
        candidates.append(self_)
    want = node.lower()
    for peer in candidates:
        names = {
            str(peer.get("HostName", "")).lower(),
            str(peer.get("DNSName", "")).split(".")[0].lower(),
        }
        if want in names:
            ips = [ip for ip in peer.get("TailscaleIPs", []) if ":" not in ip]
            if ips:
                return ips[0]
    return None


def _default_iface() -> str | None:
    try:
        out = subprocess.check_output(["ip", "-4", "route", "show", "default"],
                                      text=True, stderr=subprocess.DEVNULL, timeout=4)
        m = re.search(r"\bdev\s+(\S+)", out)
        if m:
            return m.group(1)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _iface_cidr(iface: str) -> str | None:
    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show", "dev", iface],
                                      text=True, stderr=subprocess.DEVNULL, timeout=4)
        m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", out)
        if not m:
            return None
        ip, prefix = m.group(1), int(m.group(2))
        if prefix >= 24:
            base = ip.rsplit(".", 1)[0]
            return f"{base}.0/24"
        return f"{ip}/{prefix}"
    except (OSError, subprocess.TimeoutExpired):
        return None


def _sweep_cidr(spec: str | None) -> str | None:
    if not spec:
        return None
    if spec != "auto":
        return spec
    iface = _default_iface()
    if iface and iface not in ("tailscale0",) and not iface.startswith(("br-", "docker", "veth")):
        cidr = _iface_cidr(iface)
        if cidr:
            return cidr
    return None


def _sweep(cidr: str, port: int, banner: str | None, timeout: float,
           deadline: float) -> list[str]:
    try:
        import ipaddress
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return []
    hosts = [str(h) for h in net.hosts()]
    if len(hosts) > 1024:
        return []

    def one(host):
        if time.monotonic() >= deadline:
            return None
        return host if _probe(host, port, banner, timeout) else None

    found = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(128, len(hosts) or 1)) as ex:
        for hit in ex.map(one, hosts):
            if hit:
                found.append(hit)
    return found


# --------------------------------------------------------------------- public

def resolve(name: str, env=(), mdns=(), tailscale=None, known=(), port=22,
            banner=SSH_BANNER, sweep=None, sweep_timeout=0.4, probe_timeout=1.5,
            deadline_s=30.0, ssh_user=None, ssh_key=None, ssh_known_hosts=None,
            state_dir=None, verbose=False) -> str | None:
    """Return the first reachable (and authenticating, when ssh_user is set) host."""
    started = time.monotonic()
    deadline = started + deadline_s
    state = _load(name, state_dir)

    env_values = []
    for var in env:
        v = os.environ.get(var, "").strip()
        if v:
            env_values.append(v)

    known_values = []
    for item in known:
        known_values += [p.strip() for p in str(item).split(",") if p.strip()]

    mdns_values = _mdns_lookup(mdns, deadline, max(1.0, probe_timeout))
    ts_value = _tailscale_ip(tailscale) if tailscale else None
    cached = state.get("last_good")

    candidates = _dedupe(
        env_values + mdns_values + ([ts_value] if ts_value else [])
        + known_values + ([cached] if cached else [])
    )

    def try_host(host: str) -> bool:
        if time.monotonic() >= deadline:
            return False
        if ssh_user:
            return _ssh_ok(host, ssh_user, ssh_key, ssh_known_hosts, probe_timeout)
        return _probe(host, port, banner, probe_timeout)

    order = [c for c in candidates if c]
    for host in order:
        if try_host(host):
            state.update(last_good=host, last_seen=_now_iso(),
                         absent_streak=0, absent_since=None)
            _save(name, state, state_dir)
            if verbose:
                print(f"resolved {name} -> {host} (candidate)", file=sys.stderr)
            return host

    cidr = _sweep_cidr(sweep)
    if cidr:
        for host in _sweep(cidr, port, banner, sweep_timeout, deadline):
            if time.monotonic() >= deadline:
                break
            if host in order:
                continue
            if try_host(host):
                state.update(last_good=host, last_seen=_now_iso(),
                             absent_streak=0, absent_since=None)
                _save(name, state, state_dir)
                if verbose:
                    print(f"resolved {name} -> {host} (sweep {cidr})", file=sys.stderr)
                return host

    # Nothing answered: record the absence, keep the last-good address as history.
    state["absent_streak"] = int(state.get("absent_streak", 0)) + 1
    if not state.get("absent_since"):
        state["absent_since"] = _now_iso()
    _save(name, state, state_dir)
    if verbose:
        print(f"{name} absent (streak {state['absent_streak']})", file=sys.stderr)
    return None


def absence(name: str, label: str, threshold: int = 3, state_dir=None) -> str | None:
    """Return a one-line escalation on the Nth consecutive absence, else None.

    The counter is reset by `resolve()` on the next success, and after firing so
    the same outage is announced once per threshold window, not every tick.
    """
    state = _load(name, state_dir)
    streak = int(state.get("absent_streak", 0))
    if threshold <= 0 or streak < threshold:
        return None
    last_seen = state.get("last_seen") or "never"
    since = state.get("absent_since") or "unknown"
    state["absent_streak"] = 0
    state["absent_since"] = None
    state["last_absence_alert"] = _now_iso()
    _save(name, state, state_dir)
    return (f"⚠️ {label} unreachable for {streak} consecutive runs "
            f"(absent since {since}, last seen {last_seen}).")


def self_address(iface: str = "tailscale0") -> str | None:
    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show", "dev", iface],
                                      text=True, stderr=subprocess.DEVNULL, timeout=4)
        m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", out)
        return m.group(1) if m else None
    except (OSError, subprocess.TimeoutExpired):
        return None


# ------------------------------------------------------------------------ CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--name", required=True, help="state key, e.g. nas")
        p.add_argument("--env", action="append", default=[], metavar="VAR")
        p.add_argument("--mdns", action="append", default=[], metavar="NAME")
        p.add_argument("--tailscale", metavar="NODE")
        p.add_argument("--known", action="append", default=[], metavar="IP[,IP]")
        p.add_argument("--port", type=int, default=22)
        p.add_argument("--banner", default=SSH_BANNER,
                       help="regex the service sends on connect ('' disables)")
        p.add_argument("--sweep", nargs="?", const="auto", default=None, metavar="CIDR|auto")
        p.add_argument("--probe-timeout", type=float, default=1.5)
        p.add_argument("--sweep-timeout", type=float, default=0.4)
        p.add_argument("--deadline", type=float, default=30.0, dest="deadline_s")
        p.add_argument("--ssh-user")
        p.add_argument("--ssh-key")
        p.add_argument("--ssh-known-hosts")
        p.add_argument("--state-dir")
        p.add_argument("--json", action="store_true")
        p.add_argument("--verbose", action="store_true")

    pick = sub.add_parser("pick", help="print a reachable host, or nothing")
    common(pick)
    absent = sub.add_parser("absent", help="print an escalation once per N absences")
    absent.add_argument("--name", required=True)
    absent.add_argument("--label", default=None)
    absent.add_argument("--threshold", type=int, default=3)
    absent.add_argument("--state-dir")
    selfp = sub.add_parser("self", help="print a local interface address")
    selfp.add_argument("--iface", default="tailscale0")
    selfp.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)

    if args.cmd == "pick":
        host = resolve(
            args.name, env=args.env, mdns=args.mdns, tailscale=args.tailscale,
            known=args.known, port=args.port,
            banner=args.banner or None, sweep=args.sweep,
            sweep_timeout=args.sweep_timeout, probe_timeout=args.probe_timeout,
            deadline_s=args.deadline_s, ssh_user=args.ssh_user, ssh_key=args.ssh_key,
            ssh_known_hosts=args.ssh_known_hosts, state_dir=args.state_dir,
            verbose=args.verbose,
        )
        if args.json:
            print(json.dumps({"name": args.name, "host": host}))
        elif host:
            print(host)
        return 0

    if args.cmd == "absent":
        msg = absence(args.name, args.label or args.name, args.threshold, args.state_dir)
        if msg:
            print(msg)
        return 0

    if args.cmd == "self":
        ip = self_address(args.iface)
        if args.json:
            print(json.dumps({"iface": args.iface, "ip": ip}))
        elif ip:
            print(ip)
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
