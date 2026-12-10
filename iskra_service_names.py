"""Gateway unit/label names in both brand spellings.

Iskra's own units are ``iskra-gateway[-<profile>]``.  An installation that
predates the rename still has ``hermes-gateway[-<profile>]`` units; the gateway
installs the new name and an alias for the old one, and every prefix-matching
path (update pause, journal hint, health check, fleet restart) accepts both.
"""

from __future__ import annotations

SERVICE_BASE = "iskra-gateway"
LEGACY_SERVICE_BASE = "hermes-gateway"  # shape:keep-legacy
PREFIXES = (SERVICE_BASE, LEGACY_SERVICE_BASE)
GLOBS = ("iskra-gateway*", "hermes-gateway*")  # shape:keep-legacy


def service_name(suffix: str = "") -> str:
    """``iskra-gateway`` or ``iskra-gateway-<suffix>`` (no ``.service``)."""
    return f"{SERVICE_BASE}-{suffix}" if suffix else SERVICE_BASE


def legacy_service_name(suffix: str = "") -> str:
    """The pre-rename counterpart of :func:`service_name`."""
    return f"{LEGACY_SERVICE_BASE}-{suffix}" if suffix else LEGACY_SERVICE_BASE


def unit_basename(name: object) -> str:
    """A unit/label name without a scope prefix or the ``.service`` suffix."""
    text = str(name).removesuffix(".service")
    return text.rsplit("/", 1)[-1]


def is_gateway_unit(name: object) -> bool:
    """True when *name* is a gateway unit under either brand spelling.

    Exact-prefix match with a boundary: ``iskra-gateway-foo`` and
    ``hermes-gateway`` match; ``iskra-gatewayd`` and
    ``iskra-gateway-health-export`` do not (the latter is a metric, not a unit).
    """
    base = unit_basename(name)
    return any(base == prefix or base.startswith(prefix + "-") for prefix in PREFIXES)


def gateway_name_for(profile: str = "default") -> str:
    """The current-brand unit name for *profile* (``default`` = the bare name)."""
    return service_name("" if profile == "default" else profile)


def all_names_for(profile: str = "default") -> tuple[str, str]:
    """``(current, legacy)`` unit names for *profile*."""
    suffix = "" if profile == "default" else profile
    return service_name(suffix), legacy_service_name(suffix)


__all__ = [
    "GLOBS",
    "LEGACY_SERVICE_BASE",
    "PREFIXES",
    "SERVICE_BASE",
    "all_names_for",
    "gateway_name_for",
    "is_gateway_unit",
    "legacy_service_name",
    "service_name",
    "unit_basename",
]
