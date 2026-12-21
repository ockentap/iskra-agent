"""Detection for the live-message watchdog: long-running shell commands and progress-shaped output.

Two questions, both answered without an LLM:

* ``long_command_reason`` — is this terminal command recognisably long-running *before* it
  starts (package installs, builds, transfers, media encodes, bulk disk/backup work)?
  The pre_tool_call gate blocks it once and tells the agent to create a live_message first.
* ``progress_symbol`` — does this tool result look like live progress ("13%", "5/10 files",
  "[####>    ]")?  The transform_tool_result nudge appends a live_message hint when it does.
"""

from __future__ import annotations

import re
from typing import Optional

_WRAPPERS = {
    "sudo", "doas", "env", "time", "nice", "nohup", "timeout", "stdbuf", "ionice",
    "setsid", "caffeinate", "snice", "unbuffer",
}
_SHELLS = {"bash", "sh", "zsh", "dash", "fish", "ksh"}

_PKG = {
    "apt", "apt-get", "aptitude", "dnf", "yum", "zypper", "apk", "pacman", "snap",
    "flatpak", "yay", "paru", "pamcan", "emerge", "nix-env",
}
_PKG_SUB = {
    "install", "upgrade", "dist-upgrade", "full-upgrade", "add", "update", "reinstall",
    "system-upgrade",
}
_BUILD = {"make", "cmake", "ninja", "mvn", "gradle", "tsc", "webpack", "scons", "bazel"}
_TRANSFER = {"wget", "rsync", "scp", "sftp", "aria2c", "yt-dlp", "axel", "lftp", "fastlcp"}
_ENCODE = {"ffmpeg", "handbrakecli", "av1an", "handbrake"}
_DISK = {
    "dd", "wipefs", "blkdiscard", "duperemove", "restic", "borg", "borgmatic", "fstrim",
    "smartctl", "badblocks", "sfdisk", "gdisk", "parted",
}
# Torrent/transfer clients that run until the queue drains.
_TORRENT = {"transmission-remote", "transmission-cli", "transmission-daemon", "qbittorrent",
            "deluged", "deluge-console", "rtorrent"}

# A bare `sleep N` long enough to be worth a countdown (seconds). Shorter waits may block.
SLEEP_GATE_SECONDS = 8.0

_SEG_RE = re.compile(r"(?:&&|\|\||[;|\n])+")


def _segments(command: str) -> list[str]:
    out = []
    for part in _SEG_RE.split(command or ""):
        chunk = part.strip()
        while chunk.startswith("$("):
            chunk = chunk[2:].strip()
        if chunk:
            out.append(chunk)
    return out


def _words(segment: str) -> list[str]:
    try:
        import shlex

        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def _base(word: str) -> str:
    return word.rsplit("/", 1)[-1].lower()


_DUR_ARG_RE = re.compile(
    r"^(\d+(?:\.\d+)?)(s|sec|secs|seconds?|m|min|mins|minutes?|h|hr|hrs|hours?)?$", re.IGNORECASE
)


def _dur_seconds(text: str) -> Optional[float]:
    m = _DUR_ARG_RE.match((text or "").strip())
    if not m:
        return None
    unit = (m.group(2) or "s").lower()
    mult = 60.0 if unit.startswith("m") else (3600.0 if unit.startswith("h") else 1.0)
    return float(m.group(1)) * mult


def fmt_secs(seconds: float) -> str:
    secs = round(seconds)
    if secs >= 3600:
        h, rem = divmod(secs, 3600)
        return f"{h}h{rem // 60:02d}m" if rem // 60 else f"{h}h"
    if secs >= 60:
        m, s = divmod(secs, 60)
        return f"{m}m{s:02d}s" if s else f"{m}m"
    return f"{secs}s"


def _sleep_total(rest: list[str]) -> Optional[float]:
    """Seconds a `sleep` command waits (coreutils accepts '90', '1m30s', '1m 30s')."""
    args = [w for w in rest if not w.startswith("-")]
    if not args:
        return None
    total = 0.0
    for arg in args:
        one = _dur_seconds(arg)
        if one is not None:
            total += one
            continue
        parts = re.findall(r"(\d+(?:\.\d+)?)\s*([smhd]?)", arg.lower())
        if not parts or "".join(n + u for n, u in parts) != arg.lower().replace(" ", ""):
            return None
        for n, u in parts:
            total += float(n) * (60.0 if u == "m" else 3600.0 if u == "h" else 86400.0 if u == "d" else 1.0)
    return total


_PY_SLEEP_RE = re.compile(r"(?:time|asyncio|trio|anyio)\.sleep\(\s*(\d+(?:\.\d+)?)\s*\)")
_CODE_LONG_RE = re.compile(
    r"\b(?:apt-get|apt|pip3?|npm|pnpm|yarn|docker|uv)\s+(?:install|ci|add|build|pull)\b"
    r"|\bgit\s+(?:clone|pull|fetch)\b|\b(?:ffmpeg|aria2c|yt-dlp|wget|rsync|transmission-remote)\b"
)


def _code_reason(code: str) -> Optional[str]:
    """Recognise a long-running thing inside a python snippet (execute_code)."""
    if not code:
        return None
    best = 0.0
    for m in _PY_SLEEP_RE.finditer(code):
        best = max(best, float(m.group(1)))
    if best >= SLEEP_GATE_SECONDS:
        return f"sleep {fmt_secs(best)}"
    looks_like_code = any(tok in code for tok in ("import ", "subprocess", "os.system", "Popen"))
    if looks_like_code:
        flat = re.sub(r"['\"]\s*,\s*['\"]", " ", code)
        m = _CODE_LONG_RE.search(flat)
        if m:
            return m.group(0)
    return None


def _match_lang_tools(head: str, lowered: list[str], sub: str) -> Optional[str]:
    """Package managers and container builds (pip/uv/npm/docker families)."""
    if head in {"pip", "pip3"} and sub == "install":
        return "pip install"
    if head in {"python", "python3"} and "pip" in lowered and "install" in lowered:
        return "pip install"
    if head == "uv" and (sub in {"sync", "add"} or (sub == "pip" and "install" in lowered)):
        return f"uv {sub}"
    if head in {"npm", "yarn", "pnpm", "bun"}:
        if sub in {"install", "ci", "add", "i"}:
            return f"{head} {sub}"
        if sub == "run" and "build" in lowered:
            return f"{head} run build"
    if head in {"docker", "podman", "buildah", "nerdctl"}:
        if sub in {"build", "pull", "push", "load", "save"}:
            return f"{head} {sub}"
        if sub == "compose" and "build" in lowered:
            return "docker compose build"
    return None


def _match_head(head: str, rest: list[str]) -> Optional[str]:
    lowered = [w.lower() for w in rest]
    sub = next((w for w in lowered if not w.startswith("-") and "=" not in w), "")
    if head in _PKG:
        if head == "nix-env":
            return "nix-env" if any(w in {"-i", "--install"} for w in lowered) else None
        return f"{head} {sub}" if sub in _PKG_SUB else None
    lang = _match_lang_tools(head, lowered, sub)
    if lang:
        return lang
    if head in _BUILD:
        return None if any(w in {"--version", "-v", "--help", "-h"} for w in lowered) else head
    if head in {"cargo", "go", "dotnet"} and sub == "build":
        return f"{head} build"
    if head in _TRANSFER or head in _TORRENT:
        return head
    if head == "sleep":
        total = _sleep_total(rest)
        if total is not None and total >= SLEEP_GATE_SECONDS:
            return f"sleep {fmt_secs(total)}"
        return None
    if head == "rclone":
        return f"rclone {sub}" if sub in {"copy", "sync", "move", "mount"} else None
    if head == "curl":
        if any(w in {"-o", "-O", "--output", "--remote-name"} for w in rest):
            return "curl download"
    if head == "git" and sub in {"clone", "fetch", "pull"}:
        return f"git {sub}"
    if head in _ENCODE:
        return None if any(w in {"-version", "--version", "-h", "--help"} for w in lowered) else head
    if head in _DISK or head.startswith("mkfs"):
        if head == "smartctl" and not any(w in {"-t", "--test"} for w in lowered):
            return None
        return head
    if head == "btrfs" and sub in {"balance", "scrub", "defrag", "check", "replace"}:
        return f"btrfs {sub}"
    if head == "tar" and any(w.startswith("-") and ("x" in w[1:] or "c" in w[1:]) for w in lowered):
        return "tar extract"
    return None


def _command_head(words: list[str]) -> int:
    """Index of the first word that is not a wrapper flag/assignment."""
    i = 0
    while i < len(words):
        word = words[i]
        head = _base(word)
        if head in _WRAPPERS:
            i += 1
            # skip the wrapper's own options and the values that follow them
            while i < len(words) and (words[i].startswith("-") or "=" in words[i] or words[i].isdigit()):
                i += 1
            if head == "timeout":  # `timeout 300 cmd`
                if i < len(words) and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", words[i]):
                    i += 1
            continue
        if "=" in word and not word.startswith("-"):
            i += 1
            continue
        return i
    return i


def long_command_reason(command: str) -> Optional[str]:
    """A short family name when *command* is recognisably long-running, else None."""
    code = _code_reason(command or "")
    if code:
        return code
    for segment in _segments(command):
        words = _words(segment)
        if not words:
            continue
        i = _command_head(words)
        if i >= len(words):
            continue
        head = _base(words[i])
        rest = words[i + 1:]
        if head in _SHELLS:
            for j, w in enumerate(rest):
                if w in {"-c", "-lc", "-ec"} and j + 1 < len(rest):
                    inner = long_command_reason(rest[j + 1])
                    if inner:
                        return inner
                    break
            continue
        reason = _match_head(head, rest)
        if reason:
            return reason
    return None


# --- progress-shaped output ------------------------------------------------------

_PERCENT_RE = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d+)?\s?%")
_COUNTER_RE = re.compile(r"\b\d{1,6}\s*/\s*\d{1,6}\b")
_BAR_RE = re.compile(r"\[[#=>\-.]{5,}\s*\]|\b\d{1,3}%\s*[|│]")
_PROGRESS_WORD_RE = re.compile(
    r"(?i)\b(?:downloading|installing|unpacking|fetching|extracting|building|compiling|"
    r"resolving|collecting|preparing|verifying|upgrading|copying|syncing|uploading|"
    r"processing|scanning|encoding|transferring|downloaded|installed|seeding|"
    r"waiting|polling|retrying|sleeping|queueing|queued|remaining)\b"
)
_ETA_RE = re.compile(r"(?i)\beta\s*:?\s*\d{1,2}[hms]?\d{0,2}[hms]?|\beta\s*\d{1,2}:\d{2}")
_SPEED_RE = re.compile(r"\d+(?:\.\d+)?\s*[KMGT]i?B/s\b")


def progress_symbol(text: str) -> Optional[str]:
    """The progress marker found in *text* ("13%", "5/10", "[###>  ]", "ETA 20m"), or None."""
    if not text:
        return None
    match = _PERCENT_RE.search(text)
    if match:
        return match.group(0).strip()
    match = _BAR_RE.search(text)
    if match:
        return match.group(0)[:24]
    match = _ETA_RE.search(text)
    if match:
        return match.group(0).strip()[:24]
    match = _SPEED_RE.search(text)
    if match:
        return match.group(0)[:24]
    if _PROGRESS_WORD_RE.search(text):
        match = _COUNTER_RE.search(text)
        if match:
            return match.group(0)
    return None


# --- messages -------------------------------------------------------------------


def gate_message(reason: str, command: str) -> str:
    shown = " ".join(command.strip().split())
    if len(shown) > 180:
        shown = shown[:177] + "..."
    if reason.startswith("sleep "):
        dur = reason.split(" ", 1)[1]
        return (
            f"[live-message gate] This is a {reason} wait — it did NOT run. Do not block the turn on a wait.\n"
            "Post a live countdown and END YOUR TURN; the bar animates in place and this conversation wakes "
            "itself with a new turn when the wait is over:\n"
            f'  live_message(action="create", text="Waiting {dur}…", countdown="{dur}", '
            'on_finish="<what to do next: retry the request, continue the task, …>")\n'
            "Then stop — no sleep, no polling. (Waits under 10s may just run.) If live_message is not in your "
            "tools, just run the command."
        )
    return (
        f"[live-message gate] This command looks long-running ({reason}); it did NOT run.\n"
        f"Command: {shown}\n"
        "Run it the live way: start the work in the background so its progress can be read "
        "(e.g. `cmd ... > /tmp/job.log 2>&1 &` or terminal(background=true)), then post ONE self-updating message:\n"
        '  live_message(action="create", text="<what>… {output}", '
        'command="tail -c 400 /tmp/job.log | tr \'\\r\' \'\\n\' | tail -1", '
        'every="5s", stop_when="<shell test true when the job is done>", '
        'final_text="<done text>", on_finish="<what to do when it finishes>")\n'
        "Then run this command again — one retry is granted — and END YOUR TURN: the live message ticks by "
        "itself and the on_finish wake brings you back when the job is done. If live_message is not in your "
        "tools, just run it."
    )


def nudge_message(symbol: Optional[str], duration_ms: int, reason: Optional[str] = None) -> str:
    if reason and reason.startswith("sleep "):
        dur = reason.split(" ", 1)[1]
        return (
            f"\n\n[live-message hint] You blocked the turn on a {reason} wait. Next time post a countdown and "
            f'end your turn: live_message(action="create", text="Waiting…", countdown="{dur}", '
            'on_finish="<what to do when it ends>") — the bar animates in place and this conversation wakes '
            "itself when the wait is over."
        )
    bits = []
    if symbol:
        bits.append(f'saw "{symbol}"')
    if duration_ms and duration_ms >= 20_000:
        bits.append(f"took {round(duration_ms / 1000)}s")
    detail = ", ".join(bits) or "ran long"
    return (
        f"\n\n[live-message hint] This looked like long-running progress work ({detail}). "
        "Use live_message so ONE message refreshes in place instead of progress chatter: "
        'live_message(action="create", text="<what>… {output}", command="<prints current '
        'progress>", every="5s", stop_when="<true when finished>", final_text="<done text>", '
        'on_finish="<what to do when it finishes>"). '
        "Start the work in the background, then END YOUR TURN — the message keeps itself updated and the "
        "on_finish wake brings this conversation back. If the job is still running, create it now with a "
        "command that prints its current progress."
    )
