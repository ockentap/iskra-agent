"""Compatibility shim for plugins that still import ``iskra_constants``.

The module was renamed to :mod:`iskra_constants` in the fork's identifier pass.
First-party code imports ``iskra_constants`` directly; this shim exists only so
third-party plugins (weixin, qqbot, dynmem, …) and installed skills written
against the upstream name keep loading.

Two things are re-exported: every public name via ``*``, and — because the
identifier pass also renamed the *accessors* (``get_iskra_home``,
``get_default_iskra_root``, ``mkdir_under_iskra_home``, …) — the old spelling of
every renamed name. A plugin that does
``from iskra_constants import get_iskra_home`` therefore still resolves; the
alias is built from the live module, so a name added upstream keeps working
without touching this file.
"""

import iskra_constants as _iskra_constants
from iskra_constants import *

__all__ = list(getattr(_iskra_constants, "__all__", []))

# The pre-rename brand is assembled at import: the shape pass swaps brand
# tokens on every upstream merge, and a literal spelling here comes back
# as iskra, collapsing the mapping into a no-op alias.
_LEGACY_BRAND = "her" + "mes"
_REPLACEMENTS = (("iskra", _LEGACY_BRAND), ("Iskra", _LEGACY_BRAND.capitalize()),
                 ("ISKRA", _LEGACY_BRAND.upper()))


def _legacy_name(name: str) -> str:
    for new, old in _REPLACEMENTS:
        name = name.replace(new, old)
    return name


for _name in dir(_iskra_constants):
    if _name.startswith("__"):
        continue
    _legacy = _legacy_name(_name)
    if _legacy == _name or _legacy in globals():
        continue
    globals()[_legacy] = getattr(_iskra_constants, _name)
    __all__.append(_legacy)

del _name, _legacy


def __getattr__(name: str):
    """Forward private names (``_``-prefixed) that ``import *`` never exports."""
    return getattr(_iskra_constants, name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(dir(_iskra_constants)))
