"""``tolercad diff`` on REAL FreeCAD 1.1 B-rep (skipped only when FreeCADCmd
is not installed). The CNC parts are the ones scripts/ci/make_dfm_fixtures.py
builds for the Docker CI smoke test; the plates are built here."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from dana import cli
from dana.plugins.freecad import engine
from dana.plugins.manufacturing.step_diff import diff_steps

pytestmark = pytest.mark.skipif(engine.detect_freecadcmd() is None, reason="real FreeCADCmd not found")

REPO = Path(__file__).resolve().parents[3]
CNC = "cnc_3axis_aluminum"

# An 80 x 50 x 5 plate with an R5 through-hole, and the same plate 90 mm
# long with an R6 hole on the same axis (the plate grows in +X).
_PLATES = r'''
import os
import FreeCAD as App
import Part
V = App.Vector
OUT = os.environ["TOLERCAD_FIXTURE_DIR"]
for name, length, radius in (("plate_80_r5", 80, 5), ("plate_90_r6", 90, 6)):
    plate = Part.makeBox(length, 50, 5).cut(Part.makeCylinder(radius, 5, V(20, 25, 0)))
    plate.removeSplitter().exportStep(os.path.join(OUT, name + ".step"))
print("TOLERCAD_FIXTURES_OK")
'''


def _ci_fixture_script() -> str:
    spec = importlib.util.spec_from_file_location("make_dfm_fixtures", REPO / "scripts" / "ci" / "make_dfm_fixtures.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.FIXTURES)


@pytest.fixture(scope="module")
def steps(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("diff_steps")
    for script in (_ci_fixture_script(), _PLATES):
        result = engine._run_freecad_script(script, timeout=300, require_marker=False,
                                            extra_env={"TOLERCAD_FIXTURE_DIR": str(folder)})
        assert result["ok"] and "TOLERCAD_FIXTURES_OK" in result["stdout"], result.get("error")
    return folder


def metric(report: dict[str, Any], key: str) -> dict[str, Any]:
    return next(m for m in report["geometry"]["metrics"] if m["metric"] == key)


def test_identical_step_against_itself(steps: Path, capsys: pytest.CaptureFixture[str]) -> None:
    part = str(steps / "cnc_clean.step")
    code = cli.main(["diff", part, part, "--format", "json"])
    report = json.loads(capsys.readouterr().out)
    assert code == 0 and report["exit_code"] == 0
    assert report["identical"] is True and report["identical_files"] is True and report["status"] == "identical"
    assert all(m["delta"] == 0 and not m["changed"] for m in report["geometry"]["metrics"])
    assert report["holes"]["counts"] == {"unchanged": 1, "modified": 0, "added": 0, "removed": 0}
    assert report["engine"]["version"].startswith("1.1.")


def test_plate_length_and_hole_radius_change(steps: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = diff_steps(steps / "plate_80_r5.step", steps / "plate_90_r6.step")
    x = metric(report, "bbox_x_mm")
    assert (x["old"], x["new"], x["delta"], x["delta_pct"]) == (80.0, 90.0, 10.0, 12.5)
    assert metric(report, "bbox_y_mm")["delta"] == 0 and metric(report, "bbox_z_mm")["delta"] == 0
    assert report["holes"]["counts"] == {"unchanged": 0, "modified": 1, "added": 0, "removed": 0}
    hole = report["holes"]["modified"][0]
    assert hole["changes"] == ["diameter"]
    assert (hole["old"]["diameter_mm"], hole["new"]["diameter_mm"], hole["diameter_delta_mm"]) == (10.0, 12.0, 2.0)
    assert hole["old"]["depth_mm"] == hole["new"]["depth_mm"] == 5.0
    assert hole["new"]["center"][:2] == [20.0, 25.0]
    # exact B-rep volume: 90*50*5 - pi*6^2*5 vs 80*50*5 - pi*5^2*5
    vol = metric(report, "volume_mm3")
    assert vol["old"] == pytest.approx(20000 - 125 * 3.141592653589793, abs=1e-3)
    assert vol["new"] == pytest.approx(22500 - 180 * 3.141592653589793, abs=1e-3)
    code = cli.main(["diff", str(steps / "plate_80_r5.step"), str(steps / "plate_90_r6.step"), "--format", "markdown"])
    md = capsys.readouterr().out
    assert code == 0
    assert "| **Bounding box X (mm)** | 80 | 90 | **+10** | **+12.5%** |" in md
    assert "| modified: diameter | (20, 25, 2.5) | (0, 0, 1) | 10 -> 12 | 5 |" in md


def test_cnc_regression_is_caught_and_fails(steps: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["diff", str(steps / "cnc_clean.step"), str(steps / "cnc_unmachinable.step"), "--process", CNC,
            "--fail-on-regression"]
    code = cli.main([*argv, "--format", "json"])
    first = capsys.readouterr().out
    report = json.loads(first)
    dfm = report["dfm"]
    assert code == 1 and report["exit_code"] == 1 and report["regression"] is True
    assert {"internal_corners", "thin_walls"} <= set(dfm["regressions"])
    assert (dfm["old_status"], dfm["new_status"]) == ("pass", "fail")
    by = {c["check"]: c for c in dfm["checks"]}
    assert (by["internal_corners"]["old_status"], by["internal_corners"]["new_status"]) == ("pass", "fail")
    assert by["thin_walls"]["new_measured"] == pytest.approx(0.5, abs=1e-3)
    assert dfm["improvements"] == []
    # byte-reproducible
    assert cli.main([*argv, "--format", "json"]) == 1
    assert capsys.readouterr().out == first
    # the PR-ready Markdown
    assert cli.main([*argv, "--format", "markdown"]) == 1
    md = capsys.readouterr().out
    assert "| `internal_corners` | pass | fail | 3 mm radius | 0 mm radius | **REGRESSION** |" in md
    assert "| `thin_walls` | pass | fail | 4 mm | 0.5 mm | **REGRESSION** |" in md
    assert str(steps) not in md and str(steps) not in first
