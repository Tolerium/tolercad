"""Dana — AI desktop assistant package (Tauri/React frontend + FastAPI/
WebSocket backend, see dana.api.server / dana.core.react_dispatch).

Submodules are importable as::

    from dana.paths import PROJECT_ROOT
    from dana.core import react_dispatch, model_provider
"""

from __future__ import annotations

# Harden pythonw stdio before any submodule prints / tqdm / sounddevice.
try:
    from dana.stdio_boot import ensure_stdio

    ensure_stdio()
except Exception:
    pass

from dana.paths import DANA_WORKSPACE, PROJECT_ROOT

# The one place the version lives: pyproject.toml reads it (setuptools dynamic
# attr), `tolercad doctor` prints it. Flip to "1.3.0" at the final release.
__version__ = "1.3.0-rc1"

__all__ = ["PROJECT_ROOT", "DANA_WORKSPACE", "__version__"]
