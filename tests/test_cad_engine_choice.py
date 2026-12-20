"""DANA_CAD_ENGINE override in dana.platform.factory (the Docker image sets
``real`` because Linux otherwise defaults to the trimesh mock)."""

from __future__ import annotations

import pytest

from dana.platform import factory
from dana.plugins.freecad import engine


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(factory, "IS_WINDOWS", False)
    monkeypatch.setattr(factory, "IS_HF_SPACE", False)
    monkeypatch.delenv(factory.CAD_ENGINE_ENV, raising=False)
    return monkeypatch


def test_linux_default_stays_mock(linux: pytest.MonkeyPatch) -> None:
    linux.setattr(engine, "detect_freecadcmd", lambda **_: "/opt/tolercad/bin/freecadcmd")
    assert factory.cad_engine_choice() == "mock"
    assert type(factory.get_cad_engine()).__name__ == "MockFreeCADEngine"


def test_windows_default_stays_real(linux: pytest.MonkeyPatch) -> None:
    linux.setattr(factory, "IS_WINDOWS", True)
    assert factory.cad_engine_choice() == "real"


def test_forced_real_uses_freecad_when_found(linux: pytest.MonkeyPatch) -> None:
    linux.setenv(factory.CAD_ENGINE_ENV, "real")
    linux.setattr(engine, "detect_freecadcmd", lambda **_: "/opt/tolercad/bin/freecadcmd")
    assert factory.cad_engine_choice() == "real"
    assert type(factory.get_cad_engine()).__name__ == "RealFreeCADEngine"


def test_forced_real_without_freecad_falls_back_to_mock(linux: pytest.MonkeyPatch) -> None:
    linux.setenv(factory.CAD_ENGINE_ENV, "REAL")
    linux.setattr(engine, "detect_freecadcmd", lambda **_: None)
    assert factory.cad_engine_choice() == "mock"
    assert type(factory.get_cad_engine()).__name__ == "MockFreeCADEngine"


def test_forced_mock_wins_even_on_windows(linux: pytest.MonkeyPatch) -> None:
    linux.setattr(factory, "IS_WINDOWS", True)
    linux.setenv(factory.CAD_ENGINE_ENV, "mock")
    assert factory.cad_engine_choice() == "mock"
    assert type(factory.get_cad_engine()).__name__ == "MockFreeCADEngine"


def test_unknown_value_keeps_platform_default(linux: pytest.MonkeyPatch) -> None:
    linux.setenv(factory.CAD_ENGINE_ENV, "bogus")
    assert factory.cad_engine_choice() == "mock"
