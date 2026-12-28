"""cron-hardening — gate scheduled-job creation on the hardened-cron checks.

Why: a job that dials a literal address, has no bound on its network calls, or carries a
secret on a command line is broken by default in a home setup. The failure is silent for
days and then spams the chat. The check belongs where the job is created, not in a
post-mortem.

Flow
----
`pre_tool_call` sees `cronjob_manage create|update` with a `script`. It resolves the
script under the profile's `scripts/` dir, runs the shared linter in single-file mode
(`cron_hardening_audit.py --file`), and BLOCKS the call when a hard flag is present:

  host-literal  a private/tailnet IP with no discovery ladder in the file
  no-bound      a network call with no timeout/ConnectTimeout/--max-time
  secret-argv   a password-shaped argument or sshpass

The block message names the flag and the fix, and points at the `hardened-cron-jobs`
skill, so the agent rewrites the script instead of creating a fragile job.

Deliberate escapes
------------------
- A line containing `cron-hardening: allow <flag>` suppresses that flag for the file.
- The linter lives in the profile (`scripts/cron_hardening_audit.py`, or the copy under
  `skills/devops/hardened-cron-jobs/scripts/`). No linter -> the gate allows the call:
  a missing checker must never wedge job creation.
- Every decision is appended to `<profile>/logs/cron-hardening.log`.

Config: `<profile>/cron-hardening.json` (`enabled`, `block`). Absent means enabled with
the three flags above.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

PLUGIN_ID = "cron-hardening"
TOOL_NAMES = {"cronjob_manage", "cronjob"}
ACTIONS = {"create", "update"}
HARD_FLAGS = ("host-literal", "no-bound", "secret-argv")
SKILL = "hardened-cron-jobs"

_log = logging.getLogger(PLUGIN_ID)


def _profile_home() -> Path:
    """The profile that owns the job — the process home when it is a profile, else
    `profiles/main` (or the newest profile with a jobs.json) under it. Only public
    surfaces: a bundled plugin cannot use `__file__` for this and must not reach into CLI
    internals that may move."""
    try:
        from iskra_constants import get_iskra_home

        home = Path(get_iskra_home())
    except Exception:
        home = Path(os.environ.get("ISKRA_HOME") or Path.home() / ".iskra")
    if (home / "cron" / "jobs.json").is_file():
        return home
    main = home / "profiles" / "main"
    if (main / "cron" / "jobs.json").is_file():
        return main
    try:
        cands = [p for p in (home / "profiles").glob("*/cron/jobs.json") if p.is_file()]
        if cands:
            return max(cands, key=lambda p: p.stat().st_mtime).parent.parent
    except Exception:
        pass
    return home


def _config(profile: Path) -> dict:
    cfg = {"enabled": True, "block": list(HARD_FLAGS)}
    try:
        data = json.loads((profile / "cron-hardening.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in cfg})
    except Exception:
        pass
    return cfg


def _linter(profile: Path) -> Path | None:
    for cand in (
        profile / "scripts" / "cron_hardening_audit.py",
        profile / "skills" / "devops" / SKILL / "scripts" / "cron_hardening_audit.py",
    ):
        if cand.is_file():
            return cand
    return None


def _script_path(profile: Path, script: str) -> Path | None:
    script = (script or "").strip()
    if not script:
        return None
    path = Path(script)
    if not path.is_absolute():
        path = profile / "scripts" / script
    return path if path.is_file() else None


def _audit(linter: Path, script: Path) -> list[str]:
    try:
        out = subprocess.run(
            [sys.executable, str(linter), "--file", str(script)],
            capture_output=True, text=True, timeout=8, check=False,
        )
        data = json.loads((out.stdout or "").strip() or "{}")
        return [str(f) for f in (data.get("flags") or [])]
    except Exception:
        return []


def _log_line(profile: Path, line: str) -> None:
    _log.warning("[%s] %s", PLUGIN_ID, line)
    try:
        path = profile / "logs" / "cron-hardening.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def _message(script: Path, flags: list[str]) -> str:
    fixes = {
        "host-literal": (
            "Resolve the host at run time instead of pinning it: env override -> mDNS/DNS "
            "name -> tailnet node name -> known addresses -> LAN sweep for the service "
            "banner. The `lanhost.py` helper ships with the skill "
            "(skills/devops/hardened-cron-jobs/scripts/); copy it next to the job's "
            "script. A literal IP may only be a candidate, never the only address."
        ),
        "no-bound": (
            "Bound every network call: ConnectTimeout/--max-time on the call and an "
            "overall `timeout N` (shell) or deadline shorter than the schedule interval, "
            "plus a lock so a slow tick cannot stack with the next."
        ),
        "secret-argv": (
            "Move the secret out of argv/stdout: a 0600 file or an env var, read by the "
            "script; never `-p <password>`, never echoed into an error string."
        ),
    }
    names = ["host-literal", "no-bound", "secret-argv"]
    why = [fixes[n] for n in names if any(f.startswith(n) for f in flags)]
    return (
        f"BLOCKED by cron-hardening: {script.name} fails the hardened-cron checklist "
        f"({', '.join(flags)}).\n\n"
        + "\n".join(f"- {w}" for w in why)
        + "\n\nAlso check: absent target must exit 0 with no output (not an error), state "
        "lives with the target, and N consecutive absences escalate once.\n"
        f"Load the `{SKILL}` skill, fix the script, then retry the call. "
        "A deliberate exception goes on its own line in the script: "
        "`# cron-hardening: allow no-lock` (flag name as reported)."
    )


def handle_pre_tool_call(
    tool_name: str = "",
    args: dict | None = None,
    session_id: str = "",
    task_id: str = "",
    tool_call_id: str = "",
    turn_id: str = "",
    **_unknown,
):
    profile = _profile_home()
    cfg = _config(profile)
    if not cfg.get("enabled", True):
        return None

    name = (tool_name or "").rsplit(".", 1)[-1]
    if name not in TOOL_NAMES:
        return None
    args = args if isinstance(args, dict) else {}
    if str(args.get("action") or "").lower() not in ACTIONS:
        return None
    script = _script_path(profile, args.get("script") or "")
    if script is None:
        return None

    linter = _linter(profile)
    if linter is None:
        return None

    flags = _audit(linter, script)
    blocked = [f for f in flags if f.split(":", 1)[0] in set(cfg.get("block") or ())]
    if not blocked:
        return None

    _log_line(profile, f"BLOCKED {name} {args.get('job_id') or '-'} {script}: {', '.join(blocked)}")
    return {"action": "block", "message": _message(script, blocked)}


def register(ctx):
    ctx.register_hook("pre_tool_call", handle_pre_tool_call)
