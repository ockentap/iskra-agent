"""Iskra wire-header compatibility: canonical ``X-Iskra-*``, legacy ``X-Hermes-*``.

Every Iskra process emits both spellings of its own headers (the Iskra name is
canonical, the Hermes name is the compatibility shim for clients built before
the rename) and accepts either spelling on read.  On a conflicting pair the
Iskra value wins: a modern client that sets both is expressing a newer intent
than the legacy client the Hermes pair was kept for.

The helpers are deliberately framework-agnostic.  ``headers`` may be a plain
dict, an aiohttp ``CIMultiDict``, a Starlette/``requests`` mapping, or any
object with a ``get`` method; lookups fall back to a case-insensitive scan so a
plain dict keyed ``X-Hermes-...`` is still found by an ``x-iskra-...`` probe.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, MutableMapping

ISKRA_PREFIX = "X-Iskra-"
LEGACY_PREFIX = "X-Hermes-"

_LOWER_ISKRA = ISKRA_PREFIX.lower()
_LOWER_LEGACY = LEGACY_PREFIX.lower()


def header_suffix(name: str) -> str:
    """The part after either brand prefix, else *name* unchanged."""
    lower = name.lower()
    for prefix in (_LOWER_ISKRA, _LOWER_LEGACY):
        if lower.startswith(prefix):
            return name[len(prefix):]
    return name


def iskra_header(name: str) -> str:
    """The canonical Iskra spelling of *name* (already-canonical names pass through)."""
    return ISKRA_PREFIX + header_suffix(name)


def legacy_header(name: str) -> str:
    """The Hermes compatibility spelling of *name*."""
    return LEGACY_PREFIX + header_suffix(name)


def is_compat_header(name: str) -> bool:
    """True when *name* carries one of the two brand prefixes."""
    lower = name.lower()
    return lower.startswith(_LOWER_ISKRA) or lower.startswith(_LOWER_LEGACY)


def _plain_lookup(headers: Any, name: str) -> Any:
    """``headers.get(name)`` without an accidental ``KeyError`` on odd mappings."""
    get = getattr(headers, "get", None)
    if get is None:
        return None
    try:
        return get(name)
    except (KeyError, TypeError, AttributeError):
        return None


def get(headers: Any, name: str, default: Any = None) -> Any:
    """Read a dual-spelled header, preferring the Iskra spelling on conflict."""
    suffix = header_suffix(name)
    for candidate in (ISKRA_PREFIX + suffix, LEGACY_PREFIX + suffix):
        value = _plain_lookup(headers, candidate)
        if value is not None:
            return value
    # Plain dicts written by older call sites may use either case.
    wanted = {(_LOWER_ISKRA + suffix).lower(), (_LOWER_LEGACY + suffix).lower()}
    items = getattr(headers, "items", None)
    if items is not None:
        try:
            for key, value in items():
                if str(key).lower() in wanted:
                    if str(key).lower().startswith(_LOWER_ISKRA):
                        return value
                    default = value
        except (TypeError, AttributeError):
            pass
    return default


def getlist(headers: Any, name: str) -> list[str]:
    """Every value for a dual-spelled header; Iskra values first, then legacy ones."""
    suffix = header_suffix(name)
    values: list[str] = []

    def _collect(source: Any) -> None:
        getall = getattr(source, "getall", None)
        if getall is not None:
            try:
                values.extend(str(v) for v in getall(ISKRA_PREFIX + suffix) or [])
                values.extend(str(v) for v in getall(LEGACY_PREFIX + suffix) or [])
                return
            except (KeyError, TypeError, AttributeError):
                pass
        single = get(source, ISKRA_PREFIX + suffix)
        if single is not None:
            values.append(str(single))
            return
        single = get(source, LEGACY_PREFIX + suffix)
        if single is not None:
            values.append(str(single))

    _collect(headers)
    return values


def both(name: str, value: Any) -> dict[str, Any]:
    """A two-entry dict with the Iskra and Hermes spellings of one header."""
    return {iskra_header(name): value, legacy_header(name): value}


def set_pair(target: MutableMapping[str, Any], name: str, value: Any) -> None:
    """Set both spellings on *target* (a response/outbound header mapping)."""
    target[iskra_header(name)] = value
    target[legacy_header(name)] = value


def dual(headers: Mapping[str, Any]) -> dict[str, Any]:
    """Copy *headers*, adding the missing brand spelling for every compat header.

    A header already carrying both spellings keeps its Iskra value in both
    slots (Iskra wins on conflict, regardless of dict insertion order).
    Non-brand headers pass through untouched.
    """
    out: dict[str, Any] = {}
    try:
        items = list(headers.items())
    except AttributeError:
        return dict(headers)
    for key, value in items:
        if not is_compat_header(str(key)):
            out[key] = value
    # Canonical values first: the legacy pass below only fills gaps.
    for key, value in items:
        key = str(key)
        if key.lower().startswith(_LOWER_ISKRA):
            out[key] = value
            out[legacy_header(key)] = value
    for key, value in items:
        key = str(key)
        if key.lower().startswith(_LOWER_LEGACY):
            canonical = iskra_header(key)
            out.setdefault(canonical, value)
            out.setdefault(key, value)
    return out


def mirror(target: Any) -> Any:
    """Add the missing counterpart of every compat header on a live mapping.

    Returns *target* so a response header object can be passed straight back.
    Used by the server middlewares as a backstop for any emission site a later
    upstream merge introduces without the helper.
    """
    items = getattr(target, "items", None)
    if items is None:
        return target
    try:
        snapshot = list(items())
    except (TypeError, AttributeError):
        return target
    for key, value in snapshot:
        key = str(key)
        if not is_compat_header(key):
            continue
        canonical = iskra_header(key)
        legacy = legacy_header(key)
        if canonical.lower().startswith(_LOWER_ISKRA) and _plain_lookup(target, canonical) is None:
            target[canonical] = value
        if _plain_lookup(target, legacy) is None:
            target[legacy] = value
    return target


__all__ = [
    "ISKRA_PREFIX",
    "LEGACY_PREFIX",
    "both",
    "dual",
    "get",
    "getlist",
    "header_suffix",
    "is_compat_header",
    "iskra_header",
    "legacy_header",
    "mirror",
    "set_pair",
]
