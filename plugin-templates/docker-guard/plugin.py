"""docker-guard — unconditional, fail-closed block on broad Docker deletions.

Host-wide prunes are never run by the agent: broad deletion can remove unrelated
images. This plugin blocks the prune family regardless of approval mode, yolo, or
any other gate's state.

Allowed: read-only docker commands and explicit `docker rmi <id|repo:tag>`.
Blocked: docker {image,builder,system,container,volume,network} prune, and
`docker rmi/rm` fed by a `$(docker images ...)`/`$(docker ps ...)` substitution.
"""
import re
import time
import traceback
from pathlib import Path

PROFILE = Path(__file__).resolve().parents[2]
LOG = PROFILE / "logs" / "docker-guard.log"

PRUNE_RE = re.compile(
    r"\bdocker\s+(?:image|builder|system|container|volume|network)\s+prune\b",
    re.IGNORECASE,
)
# list form in Python/JS code: ["docker", "image", "prune", ...]
LIST_PRUNE_RE = re.compile(
    r"""["']docker["']\s*,\s*["'](?:image|builder|system|container|volume|network)["']\s*,\s*["']prune["']""",
    re.IGNORECASE,
)
# mass removal: docker rmi $(docker images ...) / docker rm -f $(docker ps ...)
MASS_RM_RE = re.compile(
    r"\bdocker\s+(?:image\s+)?(?:rmi|rm)\b[^\n;|&]*(?:\$\(|`)[^\n)]*\bdocker\s+(?:images|ps)\b",
    re.IGNORECASE,
)

BLOCK_MESSAGE = (
    "docker-guard: broad Docker deletion is blocked on this host.\n"
    "Use an exact target instead: `docker rmi <image-id|repo:tag>`.\n"
    "If a real prune is genuinely needed, the owner must run it manually."
)


def _log(line: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}\n")
    except Exception:
        pass


def _match(text: str):
    m = PRUNE_RE.search(text or "")
    if m:
        return m.group(0)
    m = LIST_PRUNE_RE.search(text or "")
    if m:
        return m.group(0)
    m = MASS_RM_RE.search(text or "")
    if m:
        return m.group(0)
    return None


def handle_pre_tool_call(
    tool_name: str = "",
    args: dict | None = None,
    session_id: str = "",
    task_id: str = "",
    tool_call_id: str = "",
    turn_id: str = "",
    **_unknown,
):
    try:
        name = (tool_name or "").rsplit(".", 1)[-1]
        args = args if isinstance(args, dict) else {}
        if name == "terminal":
            text = args.get("command") or ""
        elif name == "execute_code":
            text = args.get("code") or ""
        else:
            return None

        hit = _match(text)
        if hit is None:
            return None

        _log(f"BLOCKED {name}: {hit!r} | {text[:220]!r}")
        return {"action": "block", "message": BLOCK_MESSAGE}
    except BaseException:
        _log("HOOK ERROR — failing closed\n" + traceback.format_exc())
        return {
            "action": "block",
            "message": "docker-guard crashed and is failing closed; see logs/docker-guard.log",
        }


def register(ctx):
    ctx.register_hook("pre_tool_call", handle_pre_tool_call)
