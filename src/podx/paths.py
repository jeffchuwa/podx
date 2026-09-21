"""Where podx writes its output.

Resolved in this order, so an installed copy never tries to write inside its own
package directory:

1. an explicit ``--out`` directory (handled by the caller)
2. the ``PODX_OUTPUT_ROOT`` environment variable
3. ``output_root`` in ``~/.config/podx/config.json``
4. ``~/Documents/Podx``
"""

from __future__ import annotations

import os
from pathlib import Path

from . import config

ENV_VAR = "PODX_OUTPUT_ROOT"
FALLBACK = Path.home() / "Documents" / "Podx"


def default_output_root() -> Path:
    """The configured output root, expanded but not created."""
    env = os.environ.get(ENV_VAR, "").strip()
    if env:
        return Path(env).expanduser()
    configured = (config.load().get("output_root") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return FALLBACK


def output_root() -> Path:
    """The output root, created if missing, fully resolved."""
    root = default_output_root()
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()
