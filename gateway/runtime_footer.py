"""Gateway runtime-metadata footer (model · context % · cwd), off by default to keep replies
minimal. Config: ``display.runtime_footer: {enabled: bool, fields: [model, context_pct, cwd]}``
(order shown; drop any to hide), per-platform override ``display.platforms.<p>.runtime_footer``,
toggled by ``/footer on|off``. Fields: ``model`` (vendor prefix dropped), ``context_pct`` (last-call
occupancy), ``plan_usage`` (opt-in: the serving provider's subscription window in percent consumed,
right after ``context_pct`` behind a ``" | "`` separator; skipped for a provider with no usage API),
``demand`` (opt-in: the serving lane's published peak/off-peak clock — ``LD(39H)`` /
``HD(2H)``, low/high demand + hours left in the window; skipped for a lane with no published window),
``latency`` (turn wall-clock, opt-in — NOT in the default set so an unset ``fields``
renders exactly as before), ``served_model`` (opt-in, ``alias → served``: the deployment a routing
proxy reported via ``x-litellm-model-id`` / ``x-litellm-model-api-base``, or Iskra' own fallback
route; skipped when the served model is the requested one), ``cwd`` (home-relative). ``gateway/run.py`` appends the footer to the
final response only (never to tool-progress or streaming partials); when streaming already
delivered the text, it goes out as a trailing message via ``send_trailing_footer()``.

Photo replies (#74547): where the footer would be a message of its own (the trailing send after a
streamed reply, or a reply whose only text is the footer) it rides the last photo's caption instead,
on adapters that declare ``media_caption_limit`` (the caption length one ``send_multiple_images``
photo renders; Telegram: 1024) and only when it fits; otherwise it is sent as before.
``FooteredReply`` carries the footer next to the reply text to the adapter's send path."""

from __future__ import annotations

import dataclasses
import logging
import os
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import quote

_DEFAULT_FIELDS: tuple[str, ...] = ("model", "context_pct", "cwd")
_SEP = " · "

logger = logging.getLogger(__name__)


def _home_relative_cwd(cwd: str) -> str:
    """Return *cwd* with ``$HOME`` collapsed to ``~``.  Empty string if unset."""
    if not cwd:
        return ""
    try:
        home = os.path.expanduser("~")
        p = os.path.abspath(cwd)
        if home and (p == home or p.startswith(home + os.sep)):
            return "~" + p[len(home):]
        return p
    except Exception:
        return cwd


def _model_short(model: Optional[str]) -> str:
    """Drop ``vendor/`` prefix (``openai/gpt-5.4`` → ``gpt-5.4``)."""
    return model.rsplit("/", 1)[-1] if model else ""


def _env_cwd() -> str:
    try:
        from terminal_backends.terminal_scope import terminal_env
    except ImportError:
        return os.environ.get("TERMINAL_CWD", "")
    return terminal_env("TERMINAL_CWD", "")


def resolve_footer_config(user_config: dict[str, Any] | None, platform_key: str | None = None) -> dict[str, Any]:
    """Resolve effective footer config: defaults (enabled=False) <
    ``display.runtime_footer`` < ``display.platforms.<platform_key>.runtime_footer``."""
    resolved = {"enabled": False, "fields": list(_DEFAULT_FIELDS)}
    cfg = (user_config or {}).get("display") or {}
    plat_cfg = (cfg.get("platforms") or {}).get(platform_key) if platform_key else None
    sections = [cfg.get("runtime_footer"), plat_cfg.get("runtime_footer") if isinstance(plat_cfg, dict) else None]
    for section in sections:
        if not isinstance(section, dict):
            continue
        if "enabled" in section:
            resolved["enabled"] = bool(section.get("enabled"))
        if isinstance(section.get("fields"), list) and section["fields"]:
            resolved["fields"] = [str(f) for f in section["fields"]]
    return resolved


def _provider_display(provider: Optional[str], base_url: Optional[str] = None,
                      model: Optional[str] = None) -> str:
    """Short provider label for the footer's ``provider|model`` first section.

    Custom providers surface as ``custom`` / ``custom:<name>``: the name is restored, and for a
    bare ``custom`` the endpoint host (or the lane-only model name) identifies MiniMax M Plan.
    """
    p = str(provider or "").strip()
    if not p:
        return ""
    low = p.lower()
    if low.startswith("custom:"):
        return p.split(":", 1)[1].strip() or p
    if low == "custom":
        if "minimax" in str(base_url or "").lower():
            return "minimax-mplan"
        if str(model or "").strip().lower() == "deepseek-flash":
            return "minimax-mplan"
        return "custom"
    return _PROVIDER_DISPLAY_NAMES.get(low, p)


# Owner's footer shorthand for long provider slugs (2026-12-21): opencode-go reads ``OC``.
_PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "opencode-go": "OC",
}


# Footer display label for known model ids (owner's shorthand: DeepSeek Flash reads ``DS-F``,
# not the version-less alias or the long catalogue name). Keyed lowercase; unlisted ids keep
# their own text.
_MODEL_DISPLAY_NAMES: dict[str, str] = {
    "deepseek-flash": "DS-F",
    "deepseek-v4.1-flash": "DS-F",
}


def _model_section(model: Optional[str], provider: Optional[str], base_url: Optional[str]) -> str:
    """``provider|model`` — changes with whichever provider/model served the turn."""
    m = _model_short(model)
    m = _MODEL_DISPLAY_NAMES.get(m.strip().lower(), m)
    p = _provider_display(provider, base_url, model)
    if p and m:
        return f"{p}|{m}"
    return p or m


def _format_latency(seconds: float) -> str:
    """Humanize a turn duration: ``<1s``, ``22s``, ``1m05s``."""
    if seconds < 1:
        return "<1s"
    total = round(seconds)
    if total < 60:
        return f"{total}s"
    m, sec = divmod(total, 60)
    return f"{m}m{sec:02d}s"


def format_runtime_footer(*, model: Optional[str], context_tokens: int,
                          context_length: Optional[int], cwd: Optional[str] = None,
                          turn_seconds: Optional[float] = None,
                          requested_model: Optional[str] = None, served_model: Optional[str] = None,
                          provider: Optional[str] = None, base_url: Optional[str] = None,
                          fields: Iterable[str] = _DEFAULT_FIELDS) -> str:
    """Render the footer line, or "" if no fields have data. Fields whose data is missing (and
    unknown field names) are skipped silently — a partial footer beats ``?%`` or empty slots."""
    try:
        from gateway.provider_usage import is_minimax_lane
        minimax = is_minimax_lane(provider, model, base_url)
    except Exception:
        logger.debug("is_minimax_lane check failed", exc_info=True)
        minimax = False

    def context_pct() -> str:
        if context_length and context_length > 0 and context_tokens >= 0:
            return f"{max(0, min(100, round((context_tokens / context_length) * 100)))}%"
        return ""

    def plan_usage() -> str:
        # Cache-first, bounded on the first sighting, and never raises: an unknown or
        # usage-less provider yields "" and the field simply disappears. Keyed off the provider
        # (plus model/base_url, which identify a custom provider route) that actually served the
        # turn, so a fallback route reports its own window.
        try:
            from gateway.provider_usage import plan_usage_text
            try:
                return plan_usage_text(provider, model=model, base_url=base_url)
            except TypeError:
                # A monkeypatched/injected one-argument reader (tests, plugins).
                return plan_usage_text(provider)
        except Exception:
            return ""

    def served() -> str:
        requested = requested_model or model
        alias = _model_short(requested)
        if served_model and served_model not in (alias, requested):
            return f"{alias} → {served_model}"
        return ""

    def demand() -> str:
        # Fixed published peak/off-peak clocks: pure UTC arithmetic at render time, no
        # network and no cache; a lane with no published window yields "" and disappears.
        try:
            from gateway.provider_demand import demand_text
            return demand_text(provider, model=model, base_url=base_url)
        except Exception:
            logger.debug("demand footer unavailable", exc_info=True)
            return ""

    renderers = {
        "model": lambda: _model_section(model, provider, base_url),
        "served_model": served,
        "context_pct": context_pct,
        "plan_usage": plan_usage,
        "demand": demand,
        # Skipped when the caller did not measure (None) or the value is negative.
        "latency": lambda: _format_latency(turn_seconds) if turn_seconds is not None and turn_seconds >= 0 else "",
        "cwd": lambda: _home_relative_cwd(cwd or _env_cwd()),
    }
    parts: list[tuple[str, str]] = []
    for field in fields:
        render = renderers.get(field)
        value = render() if render else ""
        if value:
            parts.append((field, value))
    # ``plan_usage`` is a second gauge of the same kind, so it hugs ``context_pct`` behind a pipe:
    # ``model · 12% | 54%``. Without context data it keeps the normal separator (no stranded pipe).
    out = ""
    for index, (field, value) in enumerate(parts):
        if not out:
            out = value
            continue
        previous = parts[index - 1][0]
        if field == "plan_usage" and previous == "context_pct":
            # Both gauges sit behind a pipe with spaces on both sides: ``provider|model | 12% | 1%``.
            sep = " | "
        elif minimax and field == "context_pct" and previous == "model":
            sep = " | "
        else:
            sep = _SEP
        out += sep + value
    return out


def build_footer_line(*, user_config: dict[str, Any] | None, platform_key: str | None,
                      model: Optional[str], context_tokens: int, context_length: Optional[int],
                      cwd: Optional[str] = None, turn_seconds: Optional[float] = None,
                      requested_model: Optional[str] = None, served_model: Optional[str] = None,
                      provider: Optional[str] = None, base_url: Optional[str] = None) -> str:
    """Entry point for gateway/run.py: footer text, or "" when disabled / no data. Callers append it
    to the final response themselves, preserving a single blank line of separation.
    ``turn_seconds`` is the caller-measured (``time.monotonic()``) run duration; ``None`` skips the
    ``latency`` field. ``provider`` (the provider that served the turn) feeds ``plan_usage``."""
    cfg = resolve_footer_config(user_config, platform_key)
    if not cfg.get("enabled"):
        return ""
    return format_runtime_footer(model=model, context_tokens=context_tokens,
                                 context_length=context_length, cwd=cwd, turn_seconds=turn_seconds,
                                 requested_model=requested_model, served_model=served_model,
                                 provider=provider, base_url=base_url,
                                 fields=cfg.get("fields") or _DEFAULT_FIELDS)


class FooteredReply(str):
    """A final reply built as ``text + "\n\n" + runtime_footer``. Plain text everywhere; any
    rewrite yields a plain ``str`` again, so the footer then simply stays in the text."""
    runtime_footer: str
    _text_len: int

    def __new__(cls, text: str, footer: str):
        instance = super().__new__(cls, f"{text}\n\n{footer}")
        instance.runtime_footer = footer
        instance._text_len = len(text)
        return instance

    def __getnewargs_ex__(self) -> tuple[tuple[str, str], dict[str, Any]]:
        # copy/pickle rebuild via __new__ (``SessionEvents.publish`` deep-copies the reply). Split at
        # the stored length: ``runtime_footer`` is a plain attribute that may no longer match the text.
        return (self[:self._text_len], self[self._text_len + 2:]), {}


class _FooterCaption(str):
    """A photo caption that carries the runtime footer (``caption_with_footer``)."""
    runtime_footer: str


def caption_with_footer(adapter: Any, images: list, footer: str) -> tuple[list, bool]:
    """``(images, True)`` with ``footer`` on the last ``(url, alt)`` photo's caption when the
    adapter declares ``media_caption_limit`` and the caption fits it (UTF-16 units). Never on an
    animation: a GIF goes out on its own path, whose failure the batch result does not list."""
    limit = int(getattr(adapter, "media_caption_limit", 0) or 0)
    target = next((i for i in range(len(images) - 1, -1, -1)
                   if not adapter._is_animation_url(images[i][0])), None) if footer and limit > 0 else None
    if target is None:
        return images, False
    url, alt = images[target]
    caption = _FooterCaption(f"{alt}\n\n{footer}" if alt else footer)
    if len(caption.encode("utf-16-le")) // 2 > limit:
        return images, False
    caption.runtime_footer = footer
    return [*images[:target], (url, caption), *images[target + 1:]], True


def caption_landed(result: Any, images: list) -> bool:
    """The photo whose caption carries the footer was delivered, or is queued for a re-upload that
    carries it (``raw_response["deferred"]``: flood control; a separate footer would repeat it), or
    went out as its URL with the caption in text (``raw_response["linked"]``).
    ``success`` means at least one photo landed, so that photo listed in ``raw_response["failed"]``
    (``(path_or_url, error)``) took the footer with it. False when no caption carries it."""
    url = next((u for u, alt in images if getattr(alt, "runtime_footer", "")), None)
    raw = getattr(result, "raw_response", None)
    raw = raw if isinstance(raw, dict) else {}
    if url is None or url in (raw.get("deferred") or ()) or url in (raw.get("linked") or ()):
        return url is not None
    if not getattr(result, "success", False):
        return False
    from urllib.parse import unquote
    lost = {str(item[0]) for item in raw.get("failed") or () if item}
    return url not in lost and unquote(url.removeprefix("file://")) not in lost


async def send_footer_unless_captioned(adapter: Any, chat_id: str, images: list, result: Any,
                                       metadata: Any, record_delivery: Any) -> None:
    """Non-streamed send path: the footer a photo caption carried, sent as its own message (as
    before #74547) when that photo did not land."""
    footer = next((alt.runtime_footer for _u, alt in images if getattr(alt, "runtime_footer", "")), "")
    if footer and not caption_landed(result, images):
        record_delivery(await adapter._send_with_retry(chat_id=chat_id, content=footer, metadata=metadata))


def footer_onto_photo_caption(adapter: Any, extracted: Any, image_exts: Iterable[str]) -> Any:
    """The adapter send path's ``_ExtractedResponse``, with a footer-only text moved onto the last
    photo's caption (MEDIA photos join the photo batch): otherwise the footer is its own message."""
    footer = getattr(extracted.pre_extract, "runtime_footer", "")
    if not footer or extracted.force_document_attachments or extracted.text_content.strip() != footer.strip():
        return extracted
    photos = [p for p, voice in extracted.media_files if not voice and Path(p).suffix.lower() in image_exts]
    images, attached = caption_with_footer(
        adapter, [*extracted.images, *((f"file://{quote(p)}", "") for p in photos)], footer)
    if not attached:
        return extracted
    return dataclasses.replace(extracted, text_content="", images=images,
                               media_files=[m for m in extracted.media_files if m[0] not in photos])
