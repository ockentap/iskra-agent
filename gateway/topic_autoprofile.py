"""Auto-provision a per-topic profile when a Telegram forum topic is created.

Policy lives beside the root config in ``<root>/topic-auto-profiles.json``::

    {"enabled": true, "chats": ["-1001234567890"], "clone_from": "main",
     "bot_profile": "main"}

When the Telegram adapter receives a ``forum_topic_created`` service message for one of
``chats``, :func:`auto_provision_from_topic` (called from the adapter's handler) creates a
profile cloned from ``clone_from`` the same way ``iskra profile create --clone-from main``
does, copies the two gate files that live beside a profile root, appends a
``gateway.profile_routes`` entry in the root ``config.yaml`` and reloads the live runner's
route table so the first user message in the topic lands in the new profile.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

RULES_FILENAME = "topic-auto-profiles.json"
# Gate configs that live beside a profile root and are NOT part of the config clone.
# Topic-specific ones (mail-lanes.json, topic-scope.json) stay in the source profile.
_GATE_FILES = ("command-gate.json", "question-gate.json")


def _default_root() -> Path:
    from iskra_constants import get_default_iskra_root
    return Path(get_default_iskra_root())


def rules(root: Optional[Path] = None) -> dict[str, Any]:
    """The auto-profile policy for a root (empty dict = disabled)."""
    root = Path(root) if root is not None else _default_root()
    path = root / RULES_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def chat_enabled(chat_id: Any, root: Optional[Path] = None) -> bool:
    policy = rules(root)
    if not policy.get("enabled"):
        return False
    chats = policy.get("chats") or []
    return not chats or str(chat_id) in {str(c) for c in chats}


def _slug(name: Any) -> str:
    text = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return text[:28].strip("-")


def _unique_name(base: str, thread_id: str) -> str:
    """A free, valid profile id derived from the topic title."""
    from iskra_cli.profiles import profile_exists, validate_profile_name

    candidates = [base or "topic"]
    tid = str(thread_id or "").strip()
    if tid:
        candidates.append(f"{(base or 'topic-')[:24]}-{tid}"[:40])
    n = 2
    for cand in candidates:
        if not re.match(r"^[a-z0-9]", cand):
            cand = "t-" + cand
        try:
            validate_profile_name(cand)
        except ValueError:
            continue
        if not profile_exists(cand):
            return cand
    stem = re.sub(r"[^a-z0-9]+", "-", base or "topic").strip("-")[:20] or "topic"
    while True:
        cand = f"{stem}-{n}"
        try:
            validate_profile_name(cand)
        except ValueError:
            cand = f"topic-{n}"
        if not profile_exists(cand):
            return cand
        n += 1


def _find_route(raw: dict[str, Any], chat_id: Any, thread_id: Any, platform: str = "telegram") -> Optional[dict]:
    gateway = raw.get("gateway") if isinstance(raw.get("gateway"), dict) else {}
    routes = gateway.get("profile_routes") if isinstance(gateway, dict) else None
    if not isinstance(routes, list):
        return None
    for route in routes:
        if not isinstance(route, dict):
            continue
        if (str(route.get("platform") or "") == platform
                and str(route.get("chat_id") or "") == str(chat_id)
                and str(route.get("thread_id") or "") == str(thread_id)):
            return route
    return None


def provision_topic_profile(
    *, chat_id: Any, thread_id: Any, topic_name: str, root: Optional[Path] = None,
) -> dict[str, Any]:
    """Create the topic's profile + route. Blocking; run it off the event loop.

    Returns ``{"status": "disabled"|"chat-not-enabled"|"already-routed"|"created", ...}``.
    """
    root = Path(root) if root is not None else _default_root()
    policy = rules(root)
    if not policy.get("enabled"):
        return {"status": "disabled"}
    if not chat_enabled(chat_id, root):
        return {"status": "chat-not-enabled"}

    from iskra_cli.config import atomic_config_replace, read_user_config_raw

    config_path = root / "config.yaml"
    raw = read_user_config_raw(config_path)
    existing = _find_route(raw, chat_id, thread_id)
    if existing is not None:
        return {"status": "already-routed", "profile": existing.get("profile")}

    clone_from = str(policy.get("clone_from") or "main")
    bot_profile = str(policy.get("bot_profile") or clone_from)
    name = _unique_name(_slug(topic_name), str(thread_id or ""))

    from iskra_cli.profile_provision import ProfileCreateRequest, provision_profile
    from iskra_cli.profiles import get_profile_dir

    made = provision_profile(ProfileCreateRequest(
        name=name, clone_from=clone_from, clone_config=True, alias=False,
        mirror_credentials=False,
        description=f"Telegram topic {topic_name!r} (thread {thread_id}), auto-created by topic_auto_profiles.",
    ))
    profile_dir = made.path
    source_dir = get_profile_dir(clone_from)
    for gate in _GATE_FILES:
        src = source_dir / gate
        if src.is_file():
            try:
                shutil.copy2(src, profile_dir / gate)
            except OSError:
                logger.warning("topic_auto_profiles: could not copy %s to %s", gate, profile_dir, exc_info=True)

    # Re-read right before the write: a concurrent config edit must not be clobbered.
    raw = read_user_config_raw(config_path)
    gateway = raw.get("gateway")
    if not isinstance(gateway, dict):
        gateway = {}
        raw["gateway"] = gateway
    routes = gateway.get("profile_routes")
    if not isinstance(routes, list):
        routes = []
        gateway["profile_routes"] = routes
    existing = _find_route(raw, chat_id, thread_id)
    if existing is not None:
        return {"status": "already-routed", "profile": existing.get("profile")}
    route = {
        "name": f"{name}-topics",
        "platform": "telegram",
        "chat_id": str(chat_id),
        "thread_id": str(thread_id),
        "bot_profile": bot_profile,
        "profile": name,
    }
    routes.append(route)
    atomic_config_replace(config_path, raw)
    plain_routes = [dict(r) for r in routes if isinstance(r, dict)]
    logger.info(
        "topic_auto_profiles: created profile %r for topic %r (chat %s thread %s)",
        name, topic_name, chat_id, thread_id,
    )
    return {
        "status": "created", "profile": name, "home": str(profile_dir),
        "route": route, "routes": plain_routes,
    }


async def auto_provision_from_topic(
    runner: Any, *, chat_id: Any, thread_id: Any, topic_name: str,
) -> Optional[dict[str, Any]]:
    """Async entry for the Telegram adapter: provisions off-loop and primes the live runner."""
    root = _default_root()
    if not chat_enabled(chat_id, root):
        return None
    try:
        result = await asyncio.to_thread(
            provision_topic_profile, chat_id=chat_id, thread_id=thread_id,
            topic_name=topic_name, root=root,
        )
    except Exception:
        logger.warning(
            "topic_auto_profiles: provisioning failed for chat %s thread %s", chat_id, thread_id,
            exc_info=True,
        )
        return None
    if result.get("status") == "created":
        routes = result.get("routes")
        config = getattr(runner, "config", None)
        if config is not None and isinstance(routes, list):
            try:
                from gateway.profile_routing import parse_profile_routes
                config.profile_routes = parse_profile_routes(routes)
            except Exception:
                logger.warning("topic_auto_profiles: could not refresh live routes", exc_info=True)
        reconcile = getattr(runner, "reconcile_served_profiles", None)
        if callable(reconcile):
            try:
                await reconcile(reason="topic-autoprofile")
            except Exception:
                logger.debug("topic_auto_profiles: reconcile after create failed", exc_info=True)
    return result
