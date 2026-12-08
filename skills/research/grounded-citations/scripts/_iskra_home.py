"""Resolve ISKRA_HOME for standalone skill scripts.

Skill scripts may run outside the Iskra process (system Python, nix env,
CI) where ``iskra_constants`` is not importable.  This module provides the
same ``get_iskra_home()`` contract without requiring it on ``sys.path``.

When ``iskra_constants`` IS available it is used directly so profile
resolution and any future enhancements are picked up automatically.
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    from iskra_constants import get_iskra_home
except (ModuleNotFoundError, ImportError):

    def get_iskra_home() -> Path:
        """Return the Iskra home directory (default: ``~/.iskra``)."""
        val = os.environ.get("ISKRA_HOME", "").strip()
        return Path(val) if val else Path.home() / ".iskra"
