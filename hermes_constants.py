"""Compatibility shim for plugins that still import ``hermes_constants``.

The module was renamed to :mod:`iskra_constants` in the fork's identifier pass.
First-party code imports ``iskra_constants`` directly; this shim exists only so
third-party plugins (weixin, qqbot, dynmem, …) written against the upstream name
keep loading. Everything is re-exported, including private names via PEP 562.
"""

import iskra_constants as _iskra_constants
from iskra_constants import *


def __getattr__(name):
    return getattr(_iskra_constants, name)


def __dir__():
    return dir(_iskra_constants)
