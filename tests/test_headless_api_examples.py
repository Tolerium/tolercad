"""Tests for the public rebuild_session helper and runnable headless examples."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from dana.api import server
from dana.platform.mock import MockFreeCADEngine
from dana.plugins.freecad.call_log import CadCallLog
from dana.plugins.freecad.rebuild import (
    DEFAULT_REBUILD_GEOMETRY_TOOLS,
    parameter_table,
    rebuild_session,
)
from dana.session_context import set_session_id
from workspace_isolation import snapshot_real_workspace, workspace_changes

REPO_ROOT = Path(__file__).resolve().parents[1]

# Runs an example under MockFreeCADEngine on any OS, as Linux CI (no FreeCAD)
# does; the caller also sets DANA_CAD_ENGINE=mock so a FreeCAD install on the
# host can't switch it to the real engine.
_FORCE_MOCK_BOOTSTRAP = """
import runpy, sys
import dana.platform.factory as factory
factory.IS_WINDOWS = False
factory.IS_HF_SPACE = False
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["DANA_HEADLESS"] = "true"
    env["PYTHONUTF8"] = "0"
    return env


def test_default_rebuild_geometry_tools_shared_with_server() -> None:
    assert server._REBUILD_GEOMETRY_TOOLS == DEFAULT_REBUILD_GEOMETRY_TOOLS
    assert "create_freecad_box" in DEFAULT_REBUILD_GEOMETRY_TOOLS
    assert "create_freecad_feature_on_face" in DEFAULT_REBUILD_GEOMETRY_TOOLS


def test_rebuild_session_zero_llm_box_and_face_cut() -> None:
    session_id = "test-rebuild-session-direct"
    set_session_id(session_id)
    engine = MockFreeCADEngine()
    call_log = CadCallLog()

    box_args = {"length": 80.0, "width": 50.0, "height": 5.0, "name": "Plate"}
    box = engine.create_box(**box_args)
    assert box["ok"] is True
    call_log.record("create_freecad_box", box_args, ok=True, result=box)

    hole_args = {
        "object_name": box["name"],
        "face": "top",
        "shape": "circle",
        "u": 0.0,
        "v": 0.0,
        "extent": 5.0,
        "operation": "cut",
        "radius": 5.0,
        "name": "PlateWithHole",
    }
    hole = engine.create_feature_on_face(**hole_args)
    assert hole["ok"] is True
    call_log.record("create_freecad_feature_on_face", hole_args, ok=True, result=hole)

    before = {p["id"]: p["value"] for p in parameter_table(call_log.records)["params"]}
    assert before["0.length"] == 80.0

    rebuilt = rebuild_session(
        call_log,
        {"0.length": 90.0},
        engine=engine,
        session_id=session_id,
    )
    assert rebuilt["ok"] is True
    assert rebuilt["applied"] == {"0.length": 90.0}

    after = {p["id"]: p["value"] for p in parameter_table(call_log.records)["params"]}
    assert after["0.length"] == 90.0
    bbox = rebuilt.get("bounding_box") or {}
    if "x_len" in bbox:
        assert abs(float(bbox["x_len"]) - 90.0) < 1e-3
    elif "x_max" in bbox and "x_min" in bbox:
        assert abs(float(bbox["x_max"]) - float(bbox["x_min"]) - 90.0) < 1e-3


def test_example_headless_python_pipeline_subprocess(tmp_path: Path) -> None:
    out_dir = tmp_path / "py_example_out"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "examples" / "headless_python_pipeline.py"),
            "--out-dir",
            str(out_dir),
            "--json",
        ],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["llm_calls"] == 0
    assert data["rebuild"]["ok"] is True
    assert data["rebuild"]["applied"] == {"0.length": 90.0}
    assert data["parameters_after"]["0.length"] == 90.0
    assert data["readiness"]["fits_bed"] is True
    assert data["readiness"]["status"] in {"ready", "needs_attention"}
    assert data["packing"]["plate_count"] >= 1
    plate_3mf = Path(data["packing"]["plates"][0]["file_3mf"])
    assert plate_3mf.is_file()
    assert plate_3mf.parent == out_dir.resolve()


def test_example_headless_python_pipeline_mock_engine_keeps_repo_workspace_clean(tmp_path: Path) -> None:
    """Regression: on the mock engine, rebuild_session's lazy import of
    react_dispatch re-executed dana.plugins.freecad.engine in place, undoing
    the example's path redirect, so STL/STEP exports and mock meshes landed
    in the repo's exports/ and freecad_output/ (red Linux CI on 82d52e4)."""
    out_dir = tmp_path / "py_example_mock_out"
    before = snapshot_real_workspace()
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            _FORCE_MOCK_BOOTSTRAP,
            str(REPO_ROOT / "examples" / "headless_python_pipeline.py"),
            "--out-dir",
            str(out_dir),
            "--json",
        ],
        cwd=str(REPO_ROOT),
        env={**_subprocess_env(), "PYTHONPATH": str(REPO_ROOT), "DANA_CAD_ENGINE": "mock"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    assert workspace_changes(before, snapshot_real_workspace()) == []
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["engine"] == "MockFreeCADEngine"
    resolved_out = out_dir.resolve()
    assert Path(data["exports"]["stl"]).parent == resolved_out
    assert data["exports"]["step"] is not None
    assert Path(data["exports"]["step"]).parent == resolved_out
    for plate in data["packing"]["plates"]:
        assert Path(plate["file_3mf"]).parent == resolved_out
        assert Path(plate["file_3mf"]).is_file()


def test_example_headless_rest_manufacturing_in_process_subprocess() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "examples" / "headless_rest_manufacturing.py"),
            "--in-process",
            "--json",
        ],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["health"]["ok"] is True
    assert data["profiles"]["printer_count"] == 7
    assert "prusa_mk4s_hf" in data["profiles"]["printer_ids"]
    assert data["readiness"]["ok"] is True
    assert data["readiness"]["fits_bed"] is True
    assert data["pack_plate"]["ok"] is True
    assert data["pack_plate"]["plate_count"] >= 1
    download_url = data["pack_plate"]["plates"][0]["files"]["download_url"]
    assert ".3mf/download" in download_url
