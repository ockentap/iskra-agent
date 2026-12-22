"""question-gate — answer-only turns when the user's message ends with "?".

Contract
--------
1. ``pre_llm_call`` sees the user's message and records, per turn, whether its
   last non-whitespace character is ``?``.
2. On such a turn it returns a short context note so the model knows the turn is
   answer-only and does not burn calls on tools that will be refused.
3. ``pre_tool_call`` looks the turn up and returns ``{"action": "block", ...}``
   for every tool that is not on the read-only allowlist (default: file/web/
   session/memory reads). ``terminal`` and ``execute_code`` calls that only
   read state (a read-only shell command, or Python that only uses read helpers)
   are allowed too; anything that writes, sends or changes state is refused.

Fail-open everywhere: no recorded turn, missing ids, a disabled config, an
unreadable config, or any exception means the tool call proceeds. State is
current-turn only: a record is valid only for the exact ``turn_id`` that
recorded it, and every new message clears this session's previous record
(including a message with no text, e.g. an image-only turn).

Only a *feature / change question* ("can we…?", "what if we…?", "would it…?",
"should we…?", "how hard would it be…?", "is it worth…?", "any new ideas…?")
opens a question turn; a genuine information question ("how much do we have
now?", "why did it fail?") passes through as an ordinary turn. Toggle:
``only_feature_questions`` (default true) / ``/qgate featureonly on|off``.

A question turn is a quick-answer turn: the context tells the model to answer
now with only the minimum read-only tool calls needed, and a call budget
(``max_question_tool_calls``, 0 = off) blocks further calls once it is spent.

On a gateway platform (Telegram, ...) the answer is its own turn: the reply must
be the answer text only. ``post_llm_call`` then injects a short follow-up turn
into the same session (``PluginContext.inject_message``) that calls ``clarify``
with the question "Should I just plan it, or plan then execute?" and choices
["Plan it", "Plan then execute", "Nothing"], so the answer arrives first and the button card
after it. That follow-up turn is not a question turn, so "Plan then execute" can
write. On a non-gateway platform (CLI/TUI) the context keeps the inline flow: the
model calls ``clarify`` at the end of the answer, and a ``post_tool_call`` hook on
``clarify`` lifts the answer-only guard for the rest of that turn when the tool
result carries a real answer (outcome=submitted).

Config: ``<profile>/question-gate.json`` (created on first save).
Hooks:  pre_llm_call, pre_tool_call, post_tool_call, post_llm_call. Command: ``/qgate``.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import shlex
import threading
import time
from pathlib import Path

PLUGIN_ID = "question-gate"

_PLUGIN_DIR = Path(__file__).resolve().parent
_PROFILE_DIR = _PLUGIN_DIR.parent.parent          # <profile>/plugins/question-gate -> <profile>
CONFIG_PATH = _PROFILE_DIR / "question-gate.json"
LOG_PATH = _PROFILE_DIR / "logs" / "question-gate.log"

_LOG = logging.getLogger(PLUGIN_ID)

# Platforms without gateway session injection (no follow-up turn; inline clarify flow).
_NON_GATEWAY_PLATFORMS = frozenset({
    "", "local", "cli", "tui", "desktop", "api", "subagent", "cron", "batch", "webhook",
})
# Seconds to wait before injecting the follow-up ask, so the answer message is delivered first.
_FOLLOWUP_DELAY = 1.0
# Captured in register(); used by post_llm_call to inject the follow-up turn.
_PLUGIN_CTX: list = []

# A message ending in "?" is a *feature / change* question (the plan prompt fires) when it
# matches one of these shapes. Everything else — an ordinary information question — passes
# through as a normal turn. Deliberately deterministic and free (no classifier model call).
_FEATURE_QUESTION_RE = re.compile(
    r"(?:"
    r"\b(?:can|could|should|shall|would|will|might|may)\s+(?:we|i|you|it|this|that|they|he|she)\b"
    r"|\b(?:we|i|you|it|this|that|they|he|she)\s+(?:should|can|could|would|might|may|will)\b"
    r"|\bwhat\s+if\b"
    r"|\bhow\s+about\b"
    r"|\bwhy\s+don'?t\s+we\b"
    r"|\bhow\s+hard\s+(?:would|is|will)\s+it\b"
    r"|\bwhat\s+would\s+happen\s+if\b"
    r"|\b(?:is\s+it|would\s+it|will\s+it|are\s+we)\s+(?:be\s+)?"
    r"(?:possible|worth|worthwhile|better|feasible|make\s+sense|help|work|able)\b"
    r"|\b(?:is|are)\s+there\s+(?:a|any)\s+(?:way|chance)\s+to\b"
    r"|\bdo\s+(?:we|you)\s+(?:need|want)\b|\bdo\s+you\s+think\s+(?:we|i)\b"
    r"|\bany\s+(?:new\s+)?(?:ideas?|bet(?:s)?|features?|suggestions?|plans?|thoughts?)\b"
    r"|\bworth\s+(?:building|doing|having|trying|the\s+effort)\b"
    r")",
    re.IGNORECASE,
)

# An ordinary diagnostic question that merely contains a modal ("Could it be the DNS?")
# must not be read as a proposal.
_GENUINE_QUESTION_RE = re.compile(
    r"^\s*(?:could|can|might|may|would)\s+it\s+(?:be|just\s+be)\b", re.IGNORECASE
)


def _is_feature_question(message: str) -> bool:
    """True when a '?' message proposes a change/idea (gate it); False for a genuine question."""
    text = (message or "").strip()
    if _GENUINE_QUESTION_RE.match(text):
        return False
    return bool(_FEATURE_QUESTION_RE.search(text))

DEFAULTS: dict = {
    "enabled": True,
    # Tools that only read: allowed on a ? turn. Everything else is refused.
    "allow_tools": [
        "read_file",
        "search_files",
        "web_search",
        "web_extract",
        "session_search",
        "memory_lookup",
        "skills_list",
        "skill_view",
        "vision_analyze",
        "tool_search",
        "tool_describe",
        "clarify",
    ],
    # Read-only shell commands / read-only execute_code are allowed on a ? turn.
    "allow_read_only_shell": True,
    # Tool-call budget for a ? turn: answer fast, only what the answer needs (0 = no budget).
    "max_question_tool_calls": 6,
    # Only a feature/change question opens a question turn; a genuine question passes through.
    "only_feature_questions": True,
    # A turn should never outlive this; stale flags are ignored, not honoured.
    "turn_ttl": 3600,
    "block_message": (
        "Blocked by question-gate: your message ends with '?', so this is an "
        "answer-only turn. Running, writing, sending and state-changing tools are "
        "refused. Read-only lookups (read tools, read-only shell commands, read-only "
        "execute_code) are allowed. Answer in text with what you have; if the answer "
        "truly needs a state change, say exactly what you would run and ask the user to confirm."
    ),
    "budget_message": (
        "Blocked by question-gate: this '?' turn has spent its tool-call budget. "
        "Stop inspecting and answer now from what you already have, then offer the "
        "plan choices with clarify (clarify is always allowed)."
    ),
    "context": (
        "[question-gate] This message ends with '?': an answer-only, answer-same-turn "
        "question. Answer NOW as your final reply — concise and direct — and make only the "
        "minimum read-only tool calls needed for a correct answer (usually none — do not "
        "explore; write/send/state-changing tools are refused). Do NOT call clarify and do "
        "NOT ask what to do next in this reply: the follow-up asking whether to plan it or "
        "plan then execute is sent automatically as buttons after your answer is delivered."
    ),
    "context_inline": (
        "[question-gate] This message ends with '?': an answer-only, answer-same-turn "
        "question. Answer NOW, concise and direct, and make only the minimum read-only "
        "tool calls needed for a correct answer (usually none — do not explore; write/"
        "send/state-changing tools are refused). When the answer is done, end by asking "
        "whether to plan the feature or plan then execute: call clarify with question "
        "\"Should I just plan it, or plan then execute?\" and choices "
        "[\"Plan it\", \"Plan then execute\", \"Nothing\"]. If they pick 'Plan it', give a "
        "concise plan and stop; if 'Plan then execute', plan and carry it out — the guard "
        "lifts once the clarify answer arrives; if 'Nothing', do nothing and stop."
    ),
    "followup_text": (
        "[question-gate] Your answer to the user's '?' message has been delivered. Now ask "
        "the follow-up with the clarify tool — ONE call, nothing else: question "
        "\"Should I just plan it, or plan then execute?\" with choices "
        "[\"Plan it\", \"Plan then execute\", \"Nothing\"]. Do not repeat the answer and "
        "call no other tool. If the user picks 'Plan it', give a concise plan and stop; if "
        "'Plan then execute', plan and carry it out; if 'Nothing', do nothing — no plan, no "
        "execution, just acknowledge in one line."
    ),
}

# --- config -------------------------------------------------------------------


def _sanitize(raw: dict | None) -> dict:
    cfg = dict(DEFAULTS)
    if isinstance(raw, dict):
        cfg.update({k: v for k, v in raw.items() if k in DEFAULTS})
    allowed = cfg.get("allow_tools")
    if not isinstance(allowed, (list, tuple, set)):
        allowed = DEFAULTS["allow_tools"]
    cfg["allow_tools"] = {str(t).strip() for t in allowed if str(t).strip()}
    cfg["enabled"] = bool(cfg.get("enabled", True))
    cfg["allow_read_only_shell"] = bool(cfg.get("allow_read_only_shell", True))
    cfg["only_feature_questions"] = bool(cfg.get("only_feature_questions", True))
    try:
        cfg["max_question_tool_calls"] = max(0, min(50, int(cfg.get("max_question_tool_calls", 6))))
    except (TypeError, ValueError):
        cfg["max_question_tool_calls"] = DEFAULTS["max_question_tool_calls"]
    try:
        cfg["turn_ttl"] = max(1, int(cfg.get("turn_ttl") or DEFAULTS["turn_ttl"]))
    except (TypeError, ValueError):
        cfg["turn_ttl"] = DEFAULTS["turn_ttl"]
    for key in ("block_message", "budget_message", "context", "context_inline", "followup_text"):
        if not isinstance(cfg.get(key), str) or not cfg[key].strip():
            cfg[key] = DEFAULTS[key]
    return cfg


_cfg_lock = threading.Lock()
_cfg_cache: dict = {"mtime": object(), "cfg": None}


def load_config() -> dict:
    try:
        mtime = CONFIG_PATH.stat().st_mtime
    except OSError:
        mtime = None
    with _cfg_lock:
        if _cfg_cache["mtime"] == mtime and _cfg_cache["cfg"] is not None:
            return _cfg_cache["cfg"]
    raw = None
    if mtime is not None:
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            _LOG.warning("unreadable config %s; using defaults", CONFIG_PATH)
    cfg = _sanitize(raw)
    with _cfg_lock:
        _cfg_cache["mtime"] = mtime
        _cfg_cache["cfg"] = cfg
    return cfg


def save_config(cfg: dict) -> None:
    data = {
        "enabled": bool(cfg["enabled"]),
        "allow_read_only_shell": bool(cfg["allow_read_only_shell"]),
        "only_feature_questions": bool(cfg["only_feature_questions"]),
        "max_question_tool_calls": int(cfg["max_question_tool_calls"]),
        "allow_tools": sorted(cfg["allow_tools"]),
        "turn_ttl": int(cfg["turn_ttl"]),
        "block_message": cfg["block_message"],
        "budget_message": cfg["budget_message"],
        "context": cfg["context"],
        "context_inline": cfg["context_inline"],
        "followup_text": cfg["followup_text"],
    }
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(CONFIG_PATH)
    with _cfg_lock:
        _cfg_cache["mtime"] = object()
        _cfg_cache["cfg"] = None




# --- read-only call classification ---------------------------------------------

_READ_ONLY_BINARIES = frozenset({
    "ls", "dir", "cat", "tac", "head", "tail", "wc", "file", "stat", "pwd",
    "date", "echo", "printf", "grep", "egrep", "fgrep", "rg", "find", "sort",
    "uniq", "cut", "tr", "paste", "comm", "diff", "cmp", "basename", "dirname",
    "realpath", "readlink", "md5sum", "sha1sum", "sha256sum", "sha512sum",
    "cksum", "du", "df", "free", "uptime", "uname", "whoami", "id", "groups",
    "hostname", "ps", "pgrep", "pidof", "lsblk", "blkid", "findmnt", "lscpu",
    "lsusb", "lspci", "dmesg", "ss", "netstat", "which", "type", "printenv",
    "env", "true", "false", "test", "[", "column", "nl", "fold", "fmt", "rev",
    "seq", "locale", "getent", "dig", "nslookup", "ping", "jq", "base64",
    "strings", "zcat", "zgrep", "bzcat", "xzcat", "iconv", "lsb_release",
    "nproc", "vmstat", "journalctl", "systemctl", "docker", "curl", "git", "ssh",
    "w", "who", "last",
})

_SYSTEMCTL_READ = frozenset({
    "status", "is-active", "is-enabled", "is-failed", "show", "cat", "list-units",
    "list-unit-files", "list-timers", "list-sockets", "list-dependencies",
    "get-default", "show-environment", "list-jobs", "is-system-running",
})

_GIT_READ_SUBCOMMANDS = frozenset({
    "status", "log", "diff", "show", "rev-parse", "ls-files", "ls-remote",
    "describe", "blame", "grep", "shortlog", "cat-file", "rev-list", "for-each-ref",
    "name-rev", "merge-base", "check-ignore", "count-objects", "help",
})

_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Harmless output suppressions: stderr to /dev/null, fd duplication.
_SAFE_REDIRECT_RE = re.compile(r"[12]?>\s*/dev/null|[12]?>&\d?")
_SEPARATORS = frozenset({";", "&&", "||", "|"})
_BAD_TOKENS = frozenset({"&", "|&", "(", ")", "<", ">", ">>", "<<", "<<<", "<>", ">|", "&>", "&>>", ">&"})


def _tokens(line: str) -> list[str] | None:
    try:
        lexer = shlex.shlex(line, posix=True, punctuation_chars="();<>|&")
        lexer.whitespace_split = True
        lexer.commenters = ""
        return list(lexer)
    except ValueError:
        return None


def _git_read_only(args: list[str]) -> bool:
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-C", "-c", "--git-dir", "--work-tree") and i + 1 < len(args):
            i += 2
            continue
        if a in ("--no-pager", "--no-optional-locks", "--bare", "--paginate"):
            i += 1
            continue
        if a.startswith("-C") and len(a) > 2:
            i += 1
            continue
        break
    if i >= len(args):
        return True
    sub, rest = args[i], args[i + 1:]
    if sub in _GIT_READ_SUBCOMMANDS:
        return True
    if sub == "branch":
        mut = {"-d", "-D", "-m", "-M", "-c", "-C", "-u", "--delete", "--move", "--copy",
               "--edit-description", "--set-upstream-to", "--unset-upstream"}
        return not any(a in mut for a in rest) and not any(not a.startswith("-") for a in rest)
    if sub == "remote":
        if not rest or (len(rest) == 1 and rest[0] in ("-v", "--verbose")):
            return True
        return rest[0] in ("show", "get-url")
    if sub == "config":
        return any(a in ("--get", "--get-all", "--get-regexp", "--list", "-l") for a in rest)
    if sub == "tag":
        if not rest:
            return True
        return any(a in ("-l", "--list", "-v", "--verify") for a in rest)
    if sub == "reflog":
        return not rest or rest[0] in ("show", "list")
    if sub == "stash":
        return bool(rest) and rest[0] in ("list", "show")
    return False


def _docker_read_only(args: list[str]) -> bool:
    sub = next((a for a in args if not a.startswith("-")), "")
    if sub in ("ps", "images", "inspect", "logs", "info", "version", "stats",
               "top", "port", "history", "diff"):
        return True
    if sub == "system":
        after = args[args.index(sub) + 1:]
        return any(a == "df" for a in after)
    if sub in ("image", "container"):
        after = args[args.index(sub) + 1:]
        return any(a in ("ls", "inspect", "history", "logs", "top", "port", "diff") for a in after)
    return False


def _curl_read_only(args: list[str]) -> bool:
    bad_prefixes = ("-d", "-F", "-T", "-o", "-O", "-X", "-c", "-K",
                    "--data", "--form", "--upload", "--output", "--request",
                    "--json", "--config", "--cookie-jar", "--remote-name")
    for a in args:
        if a in ("--",):
            continue
        if a.startswith(bad_prefixes):
            return False
    return True


_SSH_VALUE_FLAGS = frozenset({
    "-o", "-p", "-i", "-l", "-F", "-L", "-R", "-D", "-J", "-b", "-c", "-E",
    "-e", "-m", "-O", "-Q", "-S", "-W", "-w", "-I", "-B",
})


def _ssh_read_only(args: list[str]) -> bool:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] in _SSH_VALUE_FLAGS:
            if i + 1 >= len(args):
                return False
            i += 2
        else:
            i += 1
    if i + 1 >= len(args):
        return False  # no remote command -> interactive shell
    remote = " ".join(args[i + 1:])
    return is_read_only_command(remote)


def _binary_read_only(base: str, args: list[str]) -> bool:
    if base == "ssh":
        return _ssh_read_only(args)
    if base == "find":
        return not any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir",
                             "-fprint", "-fprintf", "-fls") for a in args)
    if base == "tail":
        return not any(a in ("-f", "-F", "--follow") or a.startswith("--follow=") for a in args)
    if base == "sort":
        return not any(a in ("-o", "--output") or a.startswith("--output=")
                       or (a.startswith("-o") and len(a) > 2) for a in args)
    if base == "uniq":
        return sum(1 for a in args if not a.startswith("-")) <= 1
    if base == "date":
        return not any(a in ("-s", "--set") or a.startswith("--set=") for a in args)
    if base == "hostname":
        allowed = {"-f", "--fqdn", "-s", "--short", "-d", "--domain", "-i",
                   "--ip-address", "-I", "--all-ip-addresses", "-a", "--alias"}
        return all(a in allowed for a in args)
    if base == "journalctl":
        return not any(a in ("-f", "--follow") or a.startswith("--follow=") for a in args)
    if base == "rg":
        return not any(a in ("--pre", "--pre-glob") or a.startswith("--pre=") for a in args)
    if base == "ping":
        return any(a in ("-c", "-w", "-W", "--count") or a.startswith("-c") for a in args)
    if base == "env":
        return all(_ASSIGN_RE.match(a) for a in args)
    if base == "systemctl":
        verb = next((a for a in args if not a.startswith("-")), "")
        return verb == "" or verb in _SYSTEMCTL_READ
    if base == "docker":
        return _docker_read_only(args)
    if base == "curl":
        return _curl_read_only(args)
    if base == "git":
        return _git_read_only(args)
    return base in _READ_ONLY_BINARIES


def _segment_read_only(seg: list[str]) -> bool:
    while seg and _ASSIGN_RE.match(seg[0]):
        seg = seg[1:]
    if not seg:
        return True
    if seg[0] == "cd":
        return len(seg) <= 2
    base = os.path.basename(seg[0])
    return _binary_read_only(base, seg[1:])


def is_read_only_command(command: str) -> bool:
    if not isinstance(command, str) or not command.strip():
        return False
    if "`" in command or "$(" in command:
        return False
    for line in command.splitlines():
        line = _SAFE_REDIRECT_RE.sub(" ", line)
        tokens = _tokens(line)
        if tokens is None:
            return False
        if any(t in _BAD_TOKENS or any(ch in t for ch in "<>") for t in tokens):
            return False
        segments: list[list[str]] = [[]]
        for t in tokens:
            if t in _SEPARATORS:
                segments.append([])
            elif t in ("&", "|&"):
                return False
            else:
                segments[-1].append(t)
        for seg in segments:
            if seg and not _segment_read_only(seg):
                return False
    return True


# --- execute_code -----------------------------------------------------------------

_SAFE_MODULES = frozenset({
    "json", "re", "math", "statistics", "datetime", "time", "hashlib", "base64",
    "textwrap", "string", "itertools", "functools", "collections", "unicodedata",
    "difflib", "decimal", "fractions", "random", "typing", "dataclasses", "shlex",
})
_READ_HELPERS = frozenset({"read_file", "search_files", "terminal", "web_search", "web_extract"})
_BLOCKED_NAMES = frozenset({
    "open", "exec", "eval", "compile", "__import__", "input", "breakpoint",
    "getattr", "setattr", "delattr", "globals", "locals", "vars", "__builtins__",
})
_BLOCKED_ATTRS = frozenset({
    "write", "write_text", "write_bytes", "writelines", "unlink", "mkdir", "makedirs",
    "rmdir", "remove", "rename", "replace", "touch", "chmod", "chown", "symlink",
    "hardlink", "truncate", "system", "popen", "spawn", "spawnv", "send",
    "sendall", "put", "post", "delete", "request", "urlopen", "socket", "connect",
    "upload", "dump", "save", "savefig",
})


def _const_str(node) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                return None
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _const_str(node.left), _const_str(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _call_command_arg(call: ast.Call):
    if call.args:
        return call.args[0]
    for kw in call.keywords:
        if kw.arg == "command":
            return kw.value
    return None


def _import_allowed(node) -> bool:
    if isinstance(node, ast.Import):
        return all(alias.name in _SAFE_MODULES for alias in node.names)
    if node.level or not node.module:
        return False
    if node.module == "iskra_tools":
        return all(alias.name in _READ_HELPERS and not alias.asname for alias in node.names)
    return node.module in _SAFE_MODULES


def _call_allowed(node: ast.Call) -> bool:
    f = node.func
    if isinstance(f, (ast.Subscript, ast.Lambda)):
        return False
    if isinstance(f, ast.Name) and f.id == "terminal":
        arg = _call_command_arg(node)
        cmd = _const_str(arg) if arg is not None else None
        return cmd is not None and is_read_only_command(cmd)
    return True


def _node_allowed(node, func_ids: set[int]) -> bool:
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return _import_allowed(node)
    if isinstance(node, ast.Name):
        if node.id in _BLOCKED_NAMES:
            return False
        return not (node.id in _READ_HELPERS and id(node) not in func_ids)
    if isinstance(node, ast.Attribute):
        return not (node.attr.startswith("_") or node.attr in _BLOCKED_ATTRS)
    if isinstance(node, ast.Call):
        return _call_allowed(node)
    return True


def is_read_only_code(code: str) -> bool:
    if not isinstance(code, str) or not code.strip():
        return False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    func_ids = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    return all(_node_allowed(node, func_ids) for node in ast.walk(tree))


# --- per-turn state (in-process; a turn never crosses a restart) ---------------

_STATE: dict[str, dict] = {}
_STATE_LOCK = threading.Lock()


def _keys(turn_id: str, session_id: str) -> list[str]:
    keys = []
    if turn_id:
        keys.append("turn:" + turn_id)
    if session_id:
        keys.append("sess:" + session_id)
    return keys


def _prune_locked(now: float, ttl: int) -> None:
    for key, item in list(_STATE.items()):
        if now - float(item.get("ts") or 0) > ttl:
            _STATE.pop(key, None)
    # Bounded even for a long-lived gateway with many chats: drop oldest turns.
    if len(_STATE) > 256:
        for key, _item in sorted(_STATE.items(), key=lambda kv: float(kv[1].get("ts") or 0))[:len(_STATE) - 256]:
            _STATE.pop(key, None)


def _clear_session(session_id: str) -> None:
    """Drop this session's previous turn before recording the new message.

    Called on every ``pre_llm_call``, so a "?" turn cannot survive into the
    next message even if that message has no text to classify.
    """
    if not session_id:
        return
    with _STATE_LOCK:
        for key, item in list(_STATE.items()):
            if key == "sess:" + session_id or item.get("s") == session_id:
                _STATE.pop(key, None)


def _reset_state() -> None:
    """Start a plugin load with no turns from a previous registration."""
    with _STATE_LOCK:
        _STATE.clear()


def _record_turn(turn_id: str, session_id: str, is_question: bool, ttl: int,
                 meta: dict | None = None) -> None:
    now = time.time()
    base = {"q": is_question, "ts": now, "s": session_id}
    if meta:
        base.update(meta)
    with _STATE_LOCK:
        for key in _keys(turn_id, session_id):
            _STATE[key] = dict(base)
        _prune_locked(now, ttl)


def _turn_meta(turn_id: str, session_id: str) -> dict:
    """A snapshot of the recorded turn's routing metadata (session key, platform, chat)."""
    key = _entry_key(turn_id, session_id)
    if not key:
        return {}
    with _STATE_LOCK:
        item = _STATE.get(key)
        return dict(item) if item else {}


def _claim_followup(turn_id: str, session_id: str) -> bool:
    """True the first time: mark this question turn's follow-up as injected."""
    key = _entry_key(turn_id, session_id)
    if not key:
        return False
    with _STATE_LOCK:
        item = _STATE.get(key)
        if not item or item.get("fu"):
            return False
        item["fu"] = True
        return True


def _question_turn(turn_id: str, session_id: str, ttl: int) -> bool:
    """Whether *this exact turn* was recorded as a question turn.

    A turn id this process never recorded is a different turn; never fall back
    to a session-wide flag, or a stale "?" record blocks later turns for the
    rest of the TTL. The session key is only consulted when the caller passes
    no turn id at all.
    """
    now = time.time()
    with _STATE_LOCK:
        if turn_id:
            key = "turn:" + turn_id
        elif session_id:
            key = "sess:" + session_id
        else:
            return False
        item = _STATE.get(key)
        if not item:
            return False
        if now - float(item.get("ts") or 0) > ttl:
            _STATE.pop(key, None)
            return False
        return bool(item.get("q"))


def _active_question_turns(ttl: int) -> int:
    now = time.time()
    with _STATE_LOCK:
        return sum(1 for key, item in _STATE.items()
                   if key.startswith("sess:") and item.get("q")
                   and now - float(item.get("ts") or 0) <= ttl)


def _entry_key(turn_id: str, session_id: str) -> str:
    if turn_id:
        return "turn:" + turn_id
    if session_id:
        return "sess:" + session_id
    return ""


def _bump_question_calls(turn_id: str, session_id: str) -> int:
    """Count one tool call against the question turn's budget; return the running total."""
    key = _entry_key(turn_id, session_id)
    if not key:
        return 0
    with _STATE_LOCK:
        item = _STATE.get(key)
        if not item:
            return 0
        item["n"] = int(item.get("n") or 0) + 1
        return item["n"]


def _lift_question_turn(turn_id: str, session_id: str) -> None:
    """End the answer-only phase of a question turn (a clarify answer chose the next step)."""
    with _STATE_LOCK:
        for key in _keys(turn_id, session_id):
            item = _STATE.get(key)
            if item:
                item["q"] = False


# --- logging ------------------------------------------------------------------


def _log_line(line: str) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {line}\n")
    except Exception:
        pass


def _session_env(name: str, default: str = "") -> str:
    """Gateway session var (ContextVar-bound) with an os.environ fallback."""
    try:
        from gateway.session_context import get_session_env
        return get_session_env(name, default) or default
    except (ImportError, LookupError, TypeError, ValueError, AttributeError):
        return os.environ.get(name, default) or default


def _inject_followup(text: str, meta: dict) -> None:
    """Inject the follow-up ask turn into the same conversation (answer already delivered)."""
    ctx = _PLUGIN_CTX[0] if _PLUGIN_CTX else None
    if ctx is None:
        return
    key = str(meta.get("sk") or "")
    try:
        ok = bool(ctx.inject_message(text, session_key=key)) if key else False
        if not ok:
            platform, chat_id = str(meta.get("pf") or ""), str(meta.get("cid") or "")
            if platform and chat_id:
                origin = {"platform": platform, "chat_id": chat_id,
                          "chat_type": str(meta.get("ct") or "dm")}
                if meta.get("tid"):
                    origin["thread_id"] = str(meta.get("tid"))
                ok = bool(ctx.inject_message(text, origin=origin))
        _log_line(f"followup injected={ok} session={key or '-'}")
    except (TypeError, ValueError, AttributeError, RuntimeError):
        _LOG.warning("followup inject failed", exc_info=True)


def _schedule_followup(text: str, meta: dict) -> None:
    """Inject after a short delay so the answer message is delivered before the question."""
    timer = threading.Timer(max(0.0, float(_FOLLOWUP_DELAY)), _inject_followup, args=(text, meta))
    timer.daemon = True
    timer.start()


# --- hooks --------------------------------------------------------------------


def _text_of(message) -> str:
    """Plain text of a user message: str, or the text blocks of a multimodal payload."""
    if isinstance(message, str):
        return message
    if isinstance(message, dict):
        return message["text"] if isinstance(message.get("text"), str) else ""
    if isinstance(message, (list, tuple)):
        parts = []
        for block in message:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                if block.get("type") in (None, "text", "input_text"):
                    parts.append(block["text"])
        return "\n".join(parts)
    return ""


def handle_pre_llm_call(**kwargs):
    """Flag the turn; inject a one-paragraph note when it is answer-only."""
    try:
        cfg = load_config()
        if not cfg["enabled"]:
            return None
        message = _text_of(kwargs.get("user_message"))
        turn_id = str(kwargs.get("turn_id") or "")
        session_id = str(kwargs.get("session_id") or "")
        platform = str(kwargs.get("platform") or "").lower()
        gateway = platform not in _NON_GATEWAY_PLATFORMS
        meta = {}
        if gateway:
            meta = {
                "sk": _session_env("ISKRA_SESSION_KEY"),
                "pf": platform,
                "cid": _session_env("ISKRA_SESSION_CHAT_ID"),
                "tid": _session_env("ISKRA_SESSION_THREAD_ID"),
                "ct": _session_env("ISKRA_SESSION_CHAT_TYPE"),
            }
        is_question = message.rstrip().endswith("?")
        if is_question and cfg["only_feature_questions"] and not _is_feature_question(message):
            is_question = False  # genuine information question: ordinary turn
        # A new turn starts here. Clear the session's previous record first,
        # including for an empty/image-only message: that message must not
        # inherit a "?" flag from the turn before it.
        _clear_session(session_id)
        _record_turn(turn_id, session_id, is_question and bool(message.strip()), cfg["turn_ttl"], meta)
        if not is_question or not message.strip():
            return None
        _log_line(f"question turn session={session_id or '-'} turn={turn_id or '-'} platform={platform or '-'}")
        return {"context": cfg["context"] if gateway else cfg["context_inline"]}
    except Exception:
        _LOG.warning("pre_llm_call failed; not gating", exc_info=True)
        return None


def _is_read_only_call(tool_name: str, args) -> bool:
    """True when a terminal / execute_code call only reads state."""
    if not isinstance(args, dict):
        return False
    try:
        if tool_name == "terminal":
            return is_read_only_command(str(args.get("command") or ""))
        if tool_name == "execute_code":
            return is_read_only_code(str(args.get("code") or ""))
    except (TypeError, ValueError, AttributeError, RecursionError):
        return False
    return False


def handle_pre_tool_call(**kwargs):
    """Refuse non-read-only tools on a recorded question turn; cap its tool calls."""
    try:
        cfg = load_config()
        if not cfg["enabled"]:
            return None
        tool_name = str(kwargs.get("tool_name") or "")
        if not tool_name:
            return None
        turn_id = str(kwargs.get("turn_id") or "")
        session_id = str(kwargs.get("session_id") or "")
        if not _question_turn(turn_id, session_id, cfg["turn_ttl"]):
            return None
        if tool_name == "clarify":
            return None  # the button card ends the answer; exempt from the budget
        budget = int(cfg["max_question_tool_calls"])
        if budget > 0 and _bump_question_calls(turn_id, session_id) > budget:
            _log_line(f"budget blocked {tool_name} session={session_id or '-'} turn={turn_id or '-'}")
            return {"action": "block", "message": cfg["budget_message"]}
        if tool_name in cfg["allow_tools"]:
            return None
        if cfg["allow_read_only_shell"] and _is_read_only_call(tool_name, kwargs.get("args")):
            _log_line(f"allowed read-only {tool_name} session={session_id or '-'} turn={turn_id or '-'}")
            return None
        _log_line(f"blocked {tool_name} session={session_id or '-'} turn={turn_id or '-'}")
        return {"action": "block", "message": cfg["block_message"]}
    except Exception:
        _LOG.warning("pre_tool_call failed; allowing tool", exc_info=True)
        return None


def _clarify_answered(result) -> bool:
    """True when a clarify tool result carries a real user answer (outcome submitted)."""
    data = result
    if isinstance(data, (str, bytes)):
        try:
            data = json.loads(data)
        except (TypeError, ValueError):
            return False
    if not isinstance(data, dict) or str(data.get("outcome") or "") != "submitted":
        return False
    responses = data.get("responses")
    if not isinstance(responses, list):
        return False
    return any(isinstance(r, dict) and r.get("status") == "answered" for r in responses)


def handle_post_tool_call(**kwargs):
    """Lift the answer-only guard once a clarify on a question turn got an answer."""
    try:
        if str(kwargs.get("tool_name") or "") != "clarify":
            return
        turn_id = str(kwargs.get("turn_id") or "")
        session_id = str(kwargs.get("session_id") or "")
        cfg = load_config()
        if not _question_turn(turn_id, session_id, cfg["turn_ttl"]):
            return
        if not _clarify_answered(kwargs.get("result")):
            return
        _lift_question_turn(turn_id, session_id)
        _log_line(f"lifted after clarify session={session_id or '-'} turn={turn_id or '-'}")
    except (TypeError, ValueError, AttributeError, KeyError, RecursionError):
        _LOG.warning("post_tool_call failed; leaving the question turn armed", exc_info=True)


def handle_post_llm_call(**kwargs):
    """After a gateway question turn's answer: inject the clarify follow-up turn."""
    try:
        cfg = load_config()
        if not cfg["enabled"]:
            return
        platform = str(kwargs.get("platform") or "").lower()
        if platform in _NON_GATEWAY_PLATFORMS:
            return
        turn_id = str(kwargs.get("turn_id") or "")
        session_id = str(kwargs.get("session_id") or "")
        if not _question_turn(turn_id, session_id, cfg["turn_ttl"]):
            return
        if not str(kwargs.get("assistant_response") or "").strip():
            return
        meta = _turn_meta(turn_id, session_id)
        if not _claim_followup(turn_id, session_id):
            return
        _schedule_followup(cfg["followup_text"], meta)
    except (TypeError, ValueError, AttributeError, KeyError, RecursionError):
        _LOG.warning("post_llm_call failed; no follow-up question injected", exc_info=True)


# --- /qgate command (zero model calls) ----------------------------------------


def qgate_command(raw_args: str = "") -> str:
    cfg = load_config()
    parts = (raw_args or "").strip().split(None, 2)
    action = parts[0].lower() if parts else "status"

    if action in ("on", "off"):
        cfg["enabled"] = action == "on"
        save_config(cfg)
        return f"question-gate: {'on' if cfg['enabled'] else 'off'}."

    if action in ("featureonly", "feature-only"):
        sub = parts[1].lower() if len(parts) > 1 else ""
        if sub in ("on", "off"):
            cfg["only_feature_questions"] = sub == "on"
            save_config(cfg)
            return f"question-gate: only feature/change questions gate = {cfg['only_feature_questions']}."
        return (
            f"question-gate: only feature/change questions gate = {cfg['only_feature_questions']}\n"
            "/qgate featureonly on | off"
        )

    if action == "budget":
        sub = parts[1].lower() if len(parts) > 1 else ""
        if sub:
            try:
                cfg["max_question_tool_calls"] = max(0, min(50, int(sub)))
            except ValueError:
                return "usage: /qgate budget <0-50>  (0 = no budget)"
            save_config(cfg)
        n = cfg["max_question_tool_calls"]
        return f"question-gate: question-turn tool budget = {n}{' (off)' if n == 0 else ' calls'}."

    if action in ("readonly", "read-only", "ro"):
        sub = parts[1].lower() if len(parts) > 1 else ""
        if sub in ("on", "off"):
            cfg["allow_read_only_shell"] = sub == "on"
            save_config(cfg)
            return f"question-gate: read-only terminal/execute_code {'allowed' if cfg['allow_read_only_shell'] else 'blocked'} on question turns."
        return (
            f"question-gate: read-only terminal/execute_code "
            f"{'allowed' if cfg['allow_read_only_shell'] else 'blocked'} on question turns\n"
            "/qgate readonly on | off"
        )

    if action == "allow" and len(parts) >= 2:
        sub = parts[1].lower()
        tool = parts[2].strip() if len(parts) > 2 else ""
        if sub in ("list", "ls"):
            return "question-gate allowlist: " + ", ".join(sorted(cfg["allow_tools"]))
        if not tool:
            return "usage: /qgate allow <add|rm> <tool_name>"
        if sub == "add":
            cfg["allow_tools"].add(tool)
            save_config(cfg)
            return f"question-gate: {tool} allowed on question turns."
        if sub in ("rm", "remove", "del"):
            cfg["allow_tools"].discard(tool)
            save_config(cfg)
            return f"question-gate: {tool} blocked on question turns."
        return "usage: /qgate allow <add|rm> <tool_name>"

    if action in ("reset", "defaults"):
        save_config(_sanitize(None))
        return "question-gate: config reset to defaults."

    return (
        f"question-gate: {'on' if cfg['enabled'] else 'off'} · "
        f"{_active_question_turns(cfg['turn_ttl'])} active question turn(s) · "
        f"{len(cfg['allow_tools'])} allowed tool(s) · read-only shell "
        f"{'allowed' if cfg['allow_read_only_shell'] else 'blocked'} · budget "
        f"{cfg['max_question_tool_calls'] or 'off'} · feature-only "
        f"{'on' if cfg['only_feature_questions'] else 'off'}\n"
        "/qgate on | off | readonly on|off | budget <n> | featureonly on|off | allow list | "
        "allow add <tool> | allow rm <tool> | reset"
    )


def register(ctx):
    _reset_state()
    _PLUGIN_CTX[:] = [ctx]
    ctx.register_hook("pre_llm_call", handle_pre_llm_call)
    ctx.register_hook("pre_tool_call", handle_pre_tool_call)
    ctx.register_hook("post_tool_call", handle_post_tool_call)
    ctx.register_hook("post_llm_call", handle_post_llm_call)
    ctx.register_command(
        "qgate", qgate_command,
        description="Question-gate: show/toggle blocking of non-read tools on ? turns",
        args_hint="[on|off|readonly on|off|budget <n>|featureonly on|off|allow list|allow add <tool>|allow rm <tool>|reset]",
    )