"""Dynamic platform driver selection — the single place that decides which
concrete ``BaseControlPlane``/``BaseCADEngine`` implementation runs.

Call sites should use ``get_control_plane()``/``get_cad_engine()`` and never
import ``dana.platform.win32``/``dana.platform.mock``/``dana.platform.darwin``
directly — that keeps the "which driver am I on" decision in exactly one
place instead of scattered ``if IS_HF_SPACE`` checks throughout the app.
"""

from __future__ import annotations

import os
import sys

from dana.platform.base import BaseCADEngine, BaseControlPlane

IS_HF_SPACE = os.getenv("SPACE_ID") is not None
IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


def get_control_plane() -> BaseControlPlane:
    if IS_HF_SPACE:
        from dana.platform.mock import MockControlPlane

        return MockControlPlane()
    if IS_WINDOWS:
        from dana.platform.win32 import Win32ControlPlane

        return Win32ControlPlane()
    if IS_MAC:
        from dana.platform.darwin import MacOSControlPlane

        return MacOSControlPlane()
    from dana.platform.mock import MockControlPlane

    return MockControlPlane()


CAD_ENGINE_ENV = "DANA_CAD_ENGINE"


def _freecadcmd_found() -> bool:
    from dana.plugins.freecad.engine import detect_freecadcmd

    return bool(detect_freecadcmd())


def cad_engine_choice() -> str:
    """``"real"`` (FreeCADCmd B-rep) or ``"mock"`` (trimesh): the one place
    ``get_cad_engine`` (and ``tolercad doctor``) decide it.

    1. ``DANA_CAD_ENGINE=mock`` -> mock; ``=real`` -> real if a FreeCADCmd is
       found, else mock.
    2. HF Space and native Linux -> real exactly when ``detect_freecadcmd()``
       finds a binary (apt/conda/AppImage installs land on PATH or in its
       Linux globs), else the honest mock. RealFreeCADEngine only shells out
       to that binary; nothing Win32-only is imported at its module scope.
    3. Windows -> real (a missing binary surfaces as a FreeCADNotFoundError).
    4. macOS -> mock: the Linux/Windows FreeCADCmd path is untested there.
    """
    forced = (os.getenv(CAD_ENGINE_ENV) or "").strip().lower()
    if forced == "mock":
        return "mock"
    if forced == "real" or IS_HF_SPACE or not (IS_WINDOWS or IS_MAC):
        return "real" if _freecadcmd_found() else "mock"
    return "real" if IS_WINDOWS else "mock"


def get_cad_engine() -> BaseCADEngine:
    if cad_engine_choice() == "real":
        from dana.platform.win32 import RealFreeCADEngine

        return RealFreeCADEngine()
    from dana.platform.mock import MockFreeCADEngine

    return MockFreeCADEngine()


__all__ = (
    "CAD_ENGINE_ENV",
    "IS_HF_SPACE",
    "IS_MAC",
    "IS_WINDOWS",
    "cad_engine_choice",
    "get_cad_engine",
    "get_control_plane",
)
