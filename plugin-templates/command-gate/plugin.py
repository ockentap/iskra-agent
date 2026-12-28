"""command-gate — ask before running gated shell commands.

Iskra' built-in approval gate is bypassed once approvals are off (`/yolo`,
`approvals.mode: off`). This plugin is deliberately NOT bypassed by that: it
blocks the tool call and only re-allows it after the user answers the question.

Flow
----
1. `pre_tool_call` sees a `terminal` / `execute_code` call that invokes a gated
   command (default: gh, git push, git reset --hard, git clean, rm -rf).
2. It records the rule as *pending* and BLOCKS the call with a message that
   tells the agent to ask, in one line, and not to work around it.
3. the user replies "go" (or yes / ok / approve / ...). `pre_llm_call` sees the
   approval and grants the pending rules for `grant_ttl` seconds.
4. The retried command runs. The grant is time-boxed, not per-call, so a burst
   of gh commands inside the approved task does not re-ask every time.

State lives in `<profile>/state/command-gate-state.json`, rules in
`<profile>/command-gate.json`. `/gate` shows and edits the rules with no model
call.
"""

from __future__ import annotations

import fcntl
import json
import logging
import re
import time
from pathlib import Path

PLUGIN_ID = "command-gate"

_PLUGIN_DIR = Path(__file__).resolve().parent
_PROFILE_DIR = _PLUGIN_DIR.parent.parent          # <profile>/plugins/command-gate -> <profile>
CONFIG_PATH = _PROFILE_DIR / "command-gate.json"
STATE_DIR = _PROFILE_DIR / "state"
STATE_PATH = STATE_DIR / "command-gate-state.json"
LOG_PATH = _PROFILE_DIR / "logs" / "command-gate.log"

_log = logging.getLogger(PLUGIN_ID)

DEFAULTS: dict = {
    "enabled": True,
    # Rules are command prefixes, matched as whole tokens at a command position:
    #   "gh"            -> gh, /usr/bin/gh, sudo gh, cd x && gh
    #   "git push"      -> git push, git -C repo push
    #   "rm -rf"        -> rm -rf, sudo rm -rf
    "rules": ["gh", "git push", "git reset --hard", "git clean", "rm -rf"],
    # A reply whose first word is one of these, and which is short, counts as
    # permission for whatever is pending.
    "approval_words": [
        "go", "yes", "y", "yep", "yeah", "ok", "okay", "sure",
        "approve", "approved", "proceed", "confirm", "confirmed", "da",
    ],
    # How long a "go" stays valid, seconds.
    "grant_ttl": 900,
    # How long a blocked request stays answerable, seconds.
    "pending_ttl": 1800,
}

# --- tiny JSON store with a cross-process lock ---------------------------------


def _read_json(path: Path, default):
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, type(default)) else default
    except Exception:
        return default


def _atomic_write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
        fh.flush()
    tmp.replace(path)


class _Locked:
    """Read-modify-write state under an advisory lock (gateway threads + cron)."""

    def __init__(self):
        self.path = STATE_PATH

    def __enter__(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.lock = STATE_PATH.with_name(STATE_PATH.name + ".lock").open("a+")
        fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX)
        self.state = _read_json(STATE_PATH, {})
        if not isinstance(self.state, dict):
            self.state = {}
        self.state.setdefault("pending", {})
        self.state.setdefault("grants", {})
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                _atomic_write(self.path, self.state)
        finally:
            fcntl.flock(self.lock.fileno(), fcntl.LOCK_UN)
            self.lock.close()


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    data = _read_json(CONFIG_PATH, {})
    if isinstance(data, dict):
        cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    if not CONFIG_PATH.exists():
        try:
            _atomic_write(CONFIG_PATH, cfg)
        except Exception:
            pass
    rules = [str(r).strip() for r in (cfg.get("rules") or []) if str(r).strip()]
    cfg["rules"] = rules
    words = [str(w).strip().casefold() for w in (cfg.get("approval_words") or []) if str(w).strip()]
    cfg["approval_words"] = words or [w.casefold() for w in DEFAULTS["approval_words"]]
    return cfg


def save_config(cfg: dict) -> None:
    _atomic_write(CONFIG_PATH, {k: cfg[k] for k in DEFAULTS if k in cfg})


def _log_line(line: str) -> None:
    _log.warning("[command-gate] %s", line)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except Exception:
        pass


# --- command matching ----------------------------------------------------------

_START_TOKENS = {";", "\n", "&", "&&", "|", "||", "|&", "(", ")", "$(", "`", "{"}
_WRAPPERS = {
    "sudo", "doas", "env", "command", "exec", "nohup", "time", "nice", "ionice",
    "stdbuf", "timeout", "xargs", "busybox", "then", "do", "else", "elif", "!",
}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
# Words that may accompany an approval without changing its meaning.
_FILLER = {"ahead", "then", "now", "please", "do", "it", "for", "that", "is", "fine"}
# Flags that consume the following token as their value (so it must not be
# mistaken for the command or the subcommand).
_FLAGS_WITH_VALUE = {
    "-u", "-g", "-p", "-C", "-c", "-h", "-r", "-t", "-U", "-n", "--user", "--group",
    "--host", "--prompt", "--chdir", "--role", "--type", "--git-dir", "--work-tree",
    "--namespace", "--exec-path", "--repo",
}
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_NUM_RE = re.compile(r"^\d+[smhd]?$")
# A bare command name can be too coarse. `find` alone is read-only, but
# -delete / -exec / -ok (and their -dir variants) can remove files, so the
# "find" rule matches only when one of these appears in its own arguments.
_DANGEROUS_ARGS = {
    "find": {"-delete", "-exec", "-execdir", "-ok", "-okdir"},
}
# Tokens that end one simple command. Parentheses are handled as nesting.
_SHELL_SEPARATORS = {";", "\n", "&", "&&", "|", "||", "|&", "`"}


def _tokens(command: str) -> list[str]:
    """Split a shell command into words and operator tokens, quote-aware."""
    out: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i, n = 0, len(command)

    def flush() -> None:
        if buf:
            out.append("".join(buf))
            buf.clear()

    while i < n:
        ch = command[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                backslashes = 0
                j = i - 1
                while j >= 0 and command[j] == "\\":
                    backslashes += 1
                    j -= 1
                if backslashes % 2 == 0:
                    quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in " \t\r":
            flush()
            i += 1
            continue
        two = command[i:i + 2]
        if two in ("&&", "||", "$(", "|&"):
            flush()
            out.append(two)
            i += 2
            continue
        if ch in ";\n|&()`{}":
            flush()
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(command[i + 1])
            i += 2
            continue
        buf.append(ch)
        i += 1
    flush()
    return out


def _clean(token: str) -> str:
    return token.strip().strip("'\"")


def _basename(word: str) -> str:
    return _clean(word).rsplit("/", 1)[-1]


def _danger_word(token: str) -> str:
    """Shell-equivalent word for predicate checks (quotes split a flag but the
    shell glues it back together: -del"ete" runs as -delete)."""
    return _clean(token).replace('"', "").replace("'", "")


def _find_args_dangerous(tokens: list[str], start: int) -> bool:
    """True if this `find`'s own arguments carry a deleting predicate.

    Walks past the command word until the end of that simple command (a shell
    operator at nesting depth 0), so `find . | xargs rm` stays the `rm` rule's
    job while `find . \\( ... \\) -delete` is still caught.
    """
    danger = _DANGEROUS_ARGS["find"]
    depth = 0
    for tok in tokens[start + 1:]:
        if tok in ("(", "$("):
            depth += 1
            continue
        if tok == ")":
            depth = max(0, depth - 1)
            continue
        if depth:
            continue
        if tok in _SHELL_SEPARATORS:
            return False
        if _danger_word(tok) in danger:
            return True
    return False


def _command_starts(tokens: list[str]) -> list[int]:
    """Indexes of tokens that sit at a command position (after ; && | $( ...)."""
    starts: list[int] = []
    i = 0
    at_start = True
    while i < len(tokens):
        raw = tokens[i]
        tok = _clean(raw)
        if raw in _START_TOKENS:
            at_start = True
            i += 1
            continue
        if not at_start:
            i += 1
            continue
        if _ASSIGN_RE.match(tok):          # FOO=1 gh ...
            i += 1
            continue
        if tok in _WRAPPERS:               # sudo -u x gh ...
            i += 1
            if tok == "command" and i < len(tokens) and _clean(tokens[i]) in ("-v", "-V"):
                at_start = False           # `command -v gh` only looks the binary up
                continue
            while i < len(tokens):
                t = _clean(tokens[i])
                if t.startswith("-"):
                    i += 2 if t in _FLAGS_WITH_VALUE else 1
                    continue
                if _NUM_RE.match(t):
                    i += 1
                    continue
                break
            continue
        starts.append(i)
        at_start = False
        i += 1
    return starts


def _match_at(tokens: list[str], start: int, words: list[str]) -> bool:
    if not words or start >= len(tokens):
        return False
    if _basename(tokens[start]) != _basename(words[0]):
        return False
    if len(words) == 1:
        return True

    j = start + 1
    for word in words[1:]:
        if word.startswith("-"):
            # A flag part such as "rm -rf": exact match among the flags that follow.
            while j < len(tokens) and _clean(tokens[j]).startswith("-"):
                tok = _clean(tokens[j])
                j += 2 if tok in _FLAGS_WITH_VALUE else 1
                if tok == word:
                    break
            else:
                return False
            continue

        # A subcommand part ("git push"): skip flags (and their values) first, then
        # require the subcommand to be the first plain word.
        while j < len(tokens):
            tok = _clean(tokens[j])
            if tokens[j] in _START_TOKENS:
                return False
            if tok.startswith("-"):
                j += 2 if tok in _FLAGS_WITH_VALUE else 1
                continue
            break
        if j >= len(tokens) or _clean(tokens[j]) != word:
            return False
        j += 1
    return True


def _scan_tokens(tokens: list[str], rules: list[list[str]], hits: list[str], depth: int = 0) -> None:
    for start in _command_starts(tokens):
        for words in rules:
            if _match_at(tokens, start, words):
                rule = " ".join(words)
                if rule in _DANGEROUS_ARGS and not _find_args_dangerous(tokens, start):
                    continue
                if rule not in hits:
                    hits.append(rule)
        # bash -c "<script>" / sh -c '...' — look inside.
        if depth < 3 and _basename(tokens[start]) in _SHELLS:
            window = [_clean(t) for t in tokens[start + 1:start + 5]]
            if "-c" in window:
                k = window.index("-c")
                if k + 1 < len(window):
                    _scan_tokens(_tokens(window[k + 1]), rules, hits, depth + 1)


_STRING_RE = re.compile(r"""(?P<q>'|")(?P<body>[^'"\n]{1,600})(?P=q)""")
_PYTHONS = {"python", "python3"}
_MAX_SCRIPT_BYTES = 262_144
# Only process-spawning calls can actually run a gated command; a file that
# merely mentions "gh" in a string is not a reason to stop the user.
_SPAWN_RE = re.compile(
    r"(?:\bsubprocess\.\w+|\bos\.system|\bos\.popen|\bos\.spawn\w*|\bpty\.spawn"
    r"|\bcommands\.\w+|\bPopen|\bcheck_output|\bcheck_call)\s*\("
)
_HEREDOC_RE = re.compile(
    r"<<-?\s*(?P<q>['\"]?)(?P<tag>[A-Za-z_][A-Za-z0-9_]*)(?P=q)[^\n]*\n(?P<body>.*?)(?:\n(?P=tag)\b)",
    re.DOTALL,
)


def _literal_list(code: str, start: int) -> list[str]:
    """String literals inside the call whose '(' is just before *start*."""
    depth = 1
    i, n = start, len(code)
    while i < n and depth:
        ch = code[i]
        if ch in "'\"":
            j = i + 1
            while j < n and code[j] != ch:
                j += 2 if code[j] == "\\" else 1
            i = j + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        i += 1
    return [m.group("body") for m in _STRING_RE.finditer(code[start:i])]


def scan_code(code: str, rule_strings: list[str], _depth: int = 0) -> list[str]:
    """Python source: only arguments of process-spawning calls count."""
    if not code:
        return []
    rules = [r.split() for r in rule_strings if r.strip()]
    hits: list[str] = []
    for spawn in _SPAWN_RE.finditer(code):
        literals = _literal_list(code, spawn.end())
        for literal in literals:
            for rule in scan_command(literal, rule_strings, _depth + 1):
                if rule not in hits:
                    hits.append(rule)
        # ["git", "push"] list form
        for i in range(len(literals)):
            for words in rules:
                window = [_basename(w) for w in literals[i:i + len(words)]]
                if window and window == [_basename(w) for w in words]:
                    rule = " ".join(words)
                    if rule in _DANGEROUS_ARGS and not any(
                        _danger_word(w) in _DANGEROUS_ARGS[rule]
                        for w in literals[i + len(words):]
                    ):
                        continue
                    if rule not in hits:
                        hits.append(rule)
    return hits


def _script_arg(tokens: list[str], start: int) -> str | None:
    """Path argument of `bash script.sh` / `python3 tool.py` (None for -c or no file)."""
    j = start + 1
    while j < len(tokens):
        if tokens[j] in _START_TOKENS:
            return None
        tok = _clean(tokens[j])
        if tok.startswith("-"):
            j += 2 if tok in _FLAGS_WITH_VALUE else 1
            continue
        return tok
    return None


def _heredoc_interpreter(prefix: str) -> str:
    last_line = prefix.rsplit("\n", 1)[-1]
    words = [_clean(t) for t in _tokens(last_line) if t not in _START_TOKENS]
    while words and (words[-1].startswith("-") or not words[-1]):
        words.pop()
    return words[-1].rsplit("/", 1)[-1] if words else ""


def scan_command(command: str, rule_strings: list[str], _depth: int = 0) -> list[str]:
    if not command:
        return []
    rules = [r.split() for r in rule_strings if r.strip()]
    hits: list[str] = []

    # Heredoc bodies are code, not shell words: `python3 - <<'EOF' ... EOF`.
    bodies: list[tuple[str, str]] = []
    if _depth < 2:
        for match in _HEREDOC_RE.finditer(command):
            bodies.append((_heredoc_interpreter(command[:match.start()]), match.group("body")))
        command = _HEREDOC_RE.sub(" HEREDOC ", command)

    tokens = _tokens(command)
    _scan_tokens(tokens, rules, hits)

    for interp, body in bodies:
        found = (scan_code(body, rule_strings, _depth + 1) if interp in _PYTHONS
                 else scan_command(body, rule_strings, _depth + 1))
        for rule in found:
            if rule not in hits:
                hits.append(rule)

    # `bash deploy.sh` / `python3 push.py` — look inside the script it runs.
    if _depth < 2:
        for start in _command_starts(tokens):
            base = _basename(tokens[start])
            if base not in _SHELLS and base not in _PYTHONS:
                continue
            path = _script_arg(tokens, start)
            if not path:
                continue
            try:
                f = Path(path).expanduser()
                if not f.is_file() or f.stat().st_size > _MAX_SCRIPT_BYTES:
                    continue
                text = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            found = (scan_code(text, rule_strings, _depth + 1) if base in _PYTHONS
                     else scan_command(text, rule_strings, _depth + 1))
            for rule in found:
                if rule not in hits:
                    hits.append(rule)
    return hits


# --- hooks ---------------------------------------------------------------------


def _block_message(rules: list[str], command: str) -> str:
    shown = command.strip().replace("\n", " ⏎ ")
    if len(shown) > 300:
        shown = shown[:297] + "..."
    rule_list = ", ".join(rules)
    return (
        f"APPROVAL REQUIRED (command-gate): this call invokes {rule_list}. It did NOT run.\n"
        f"Command: {shown}\n"
        "Do not retry it in this turn, and do not work around the gate (no alternate command "
        "shape, no execute_code, no background job, no wrapper script).\n"
        "Ask the user in ONE short line what you want to run and why, then stop. "
        "When he replies \"go\" in THIS chat, retry the command once — the grant is "
        "session-bound and valid for a few minutes."
    )


def _prune_grants(raw, now: float) -> dict:
    """Session-bound grants: {session_id: {rule: expiry}}. Legacy flat entries are dropped."""
    out: dict = {}
    if isinstance(raw, dict):
        for sid, rules in raw.items():
            if not isinstance(rules, dict):
                continue
            keep = {}
            for rule, exp in rules.items():
                try:
                    if float(exp) > now:
                        keep[str(rule)] = float(exp)
                except (TypeError, ValueError):
                    continue
            if keep:
                out[str(sid)] = keep
    return out


def _prune_pending(raw, now: float, ttl: float) -> dict:
    """Session-bound pending requests: {session_id: {rule: info}}. Legacy flat entries are dropped."""
    out: dict = {}
    if isinstance(raw, dict):
        for sid, rules in raw.items():
            if not isinstance(rules, dict):
                continue
            keep = {}
            for rule, info in rules.items():
                if isinstance(info, dict) and now - float(info.get("ts") or 0) <= ttl:
                    keep[str(rule)] = info
            if keep:
                out[str(sid)] = keep
    return out


def handle_pre_tool_call(
    tool_name: str = "",
    args: dict | None = None,
    session_id: str = "",
    task_id: str = "",
    tool_call_id: str = "",
    turn_id: str = "",
    **_unknown,  # tolerate dispatcher-injected kwargs
):
    cfg = load_config()
    if not cfg.get("enabled", True):
        return None

    name = (tool_name or "").rsplit(".", 1)[-1]
    args = args if isinstance(args, dict) else {}
    if name == "terminal":
        command = args.get("command") or ""
        hits = scan_command(command, cfg["rules"])
    elif name == "execute_code":
        command = args.get("code") or ""
        hits = scan_code(command, cfg["rules"])
    else:
        return None
    if not hits:
        return None

    sid = str(session_id or "")
    now = time.time()
    with _Locked() as locked:
        state = locked.state
        grants = _prune_grants(state.get("grants"), now)
        state["grants"] = grants
        mine = grants.get(sid) or {}
        missing = [r for r in hits if r not in mine]
        if not missing:
            _log_line(f"allowed by active grant (session={sid}): {', '.join(hits)} | {command[:160]!r}")
            return None
        pending = _prune_pending(state.get("pending"), now, cfg["pending_ttl"])
        pending.setdefault(sid, {})
        for rule in missing:
            pending[sid][rule] = {"command": command[:800], "ts": now, "tool": name}
        state["pending"] = pending
        _log_line(f"BLOCKED {name} (session={sid}): {', '.join(missing)} | {command[:200]!r}")
    return {"action": "block", "message": _block_message(missing, command)}


def _strip_reply_decorations(text: str) -> str:
    """Normalize a reply before approval checking: drop one leading '[Sender]'
    prefix (multi-user threads) and any trailing '[plugin] ...' status lines
    appended by other plugins (e.g. mailgate's 'no staged drafts' note).
    Only decorations are removed — the user's own words are still checked in
    full, and anything left over must still be approval words + filler."""
    text = (text or "").strip()
    text = re.sub(r"^\[[^\]\n]{1,40}\]\s*", "", text)
    lines = text.rstrip().splitlines()
    while lines and re.match(r"^\s*\[[\w-]+\]\s", lines[-1]):
        lines.pop()
    return "\n".join(lines).strip()


def _is_approval(message: str, words: list[str]) -> bool:
    """True only for a short reply made entirely of approval words + filler.

    "go", "go ahead", "ok do it", "yes please" count. "ok thanks" does not —
    a stray courtesy word must never silently arm a grant. A leading sender
    prefix and trailing plugin-status footers are ignored (see
    _strip_reply_decorations); they are not the user's words.
    """
    text = _strip_reply_decorations(message).strip().casefold()
    if not text:
        return False
    text = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", " ", text)
    text = re.sub(r"[^\w\s'-]", " ", text)
    parts = [p.strip("'-").casefold() for p in text.split() if p.strip("'-")]
    if not parts or len(parts) > 5:
        return False
    words = [str(w).strip().casefold() for w in words]
    filler = {w.casefold() for w in _FILLER}
    if not any(p in words for p in parts):
        return False
    return all(p in words or p in filler for p in parts)


def handle_pre_llm_call(**kwargs):
    cfg = load_config()
    if not cfg.get("enabled", True):
        return None
    message = kwargs.get("user_message") or ""
    if not message:
        return None

    sid = str(kwargs.get("session_id") or "")
    now = time.time()
    with _Locked() as locked:
        state = locked.state
        pending = _prune_pending(state.get("pending"), now, cfg["pending_ttl"])
        state["pending"] = pending
        mine = pending.get(sid) or {}
        if not mine:
            return None                       # nothing pending in THIS session: "go" approves nothing
        if not _is_approval(message, cfg["approval_words"]):
            return None
        granted = sorted(mine)
        pending.pop(sid, None)
        grants = _prune_grants(state.get("grants"), now)
        g = grants.setdefault(sid, {})
        for rule in granted:
            g[rule] = now + cfg["grant_ttl"]
        state["grants"] = grants
        _log_line(f"the user approved (session={sid}): {', '.join(granted)} | reply={message.strip()[:80]!r}")
    return {"context": (
        f"[command-gate] the user approved (this session only): {', '.join(granted)}. "
        "The blocked command is allowed now — retry it exactly as it was."
    )}


# --- /gate command (zero model calls) ------------------------------------------


def _fmt_ts(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts))


def gate_command(raw_args: str = "") -> str:
    cfg = load_config()
    parts = (raw_args or "").strip().split(None, 1)
    action = parts[0].lower() if parts else "status"
    arg = parts[1].strip() if len(parts) > 1 else ""

    if action in ("on", "off"):
        cfg["enabled"] = action == "on"
        save_config(cfg)
        return f"command-gate: {'ON' if cfg['enabled'] else 'OFF'}"

    if action in ("add", "rm", "remove", "del"):
        rule = " ".join(arg.split())
        if not rule:
            return f"usage: /gate {action} <command>"
        rules = list(cfg["rules"])
        if action == "add":
            if rule not in rules:
                rules.append(rule)
        else:
            rules = [r for r in rules if r != rule]
        cfg["rules"] = rules
        save_config(cfg)
        return f"command-gate rules: {', '.join(rules) or '(none)'}"

    if action == "clear":
        with _Locked() as locked:
            locked.state["pending"] = {}
            locked.state["grants"] = {}
        return "command-gate: pending requests and grants cleared"

    now = time.time()
    with _Locked() as locked:
        state = locked.state
        pending = _prune_pending(state.get("pending"), now, cfg["pending_ttl"])
        grants = _prune_grants(state.get("grants"), now)

    lines = [f"command-gate: {'ON' if cfg.get('enabled', True) else 'OFF'}",
             f"rules: {', '.join(cfg['rules']) or '(none)'}"]
    for sid, rules in sorted(pending.items()):
        lines.append("pending: " + ", ".join(
            f"{r} ({_fmt_ts(float(v.get('ts') or 0))}) @ {sid}" for r, v in sorted(rules.items())))
    for sid, rules in sorted(grants.items()):
        lines.append("grants: " + ", ".join(
            f"{r} until {_fmt_ts(exp)} @ {sid}" for r, exp in sorted(rules.items())))
    if not pending and not grants:
        lines.append("nothing pending")
    lines.append("usage: /gate on|off | /gate add <cmd> | /gate rm <cmd> | /gate clear")
    return "\n".join(lines)


# --- registration --------------------------------------------------------------


def register(ctx):
    ctx.register_hook("pre_tool_call", handle_pre_tool_call)
    ctx.register_hook("pre_llm_call", handle_pre_llm_call)
    ctx.register_command(
        "gate", gate_command,
        description="Show or edit command-gate rules (on/off/add/rm/clear)",
        args_hint="[on|off|add <cmd>|rm <cmd>|clear]",
    )
