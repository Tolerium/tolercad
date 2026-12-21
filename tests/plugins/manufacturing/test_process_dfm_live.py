"""Process DFM on real FreeCAD 1.1 B-rep: STEP fixtures are built in
FreeCADCmd, then analysed through ``analyze_step`` and the ``tolercad dfm``
CLI. Skipped only when FreeCADCmd is not installed."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from dana.plugins.freecad import engine
from dana.plugins.manufacturing.process_dfm import analyze_step

pytestmark = pytest.mark.skipif(engine.detect_freecadcmd() is None, reason="real FreeCADCmd not found")

CNC, LPBF = "cnc_3axis_aluminum", "metal_lpbf_316l"
REPO_ROOT = Path(__file__).resolve().parents[3]

_FIXTURES = r'''
import math
import os

import FreeCAD as App
import Part

V = App.Vector
OUT = os.environ["TOLERCAD_FIXTURE_DIR"]


def save(shape, name):
    shape.exportStep(os.path.join(OUT, name + ".step"))


# 1. Clean CNC pocket plate: 48 x 38 x 10, a 40 x 30 x 6 pocket with R3
#    vertical corners (4 mm walls), a 5 mm through-hole in the 4 mm floor.
plate = Part.makeBox(48, 38, 10)
pocket = Part.makeBox(40, 30, 6, V(4, 4, 4))
vertical = [e for e in pocket.Edges if abs(e.tangentAt(e.FirstParameter).z) > 0.99]
pocket = pocket.makeFillet(3.0, vertical)
save(plate.cut(pocket).cut(Part.makeCylinder(2.5, 10, V(24, 19, 0))).removeSplitter(), "cnc_clean")

# 2. Unmachinable block: sharp 90-degree pocket, 1.2 mm hole 15 mm deep,
#    and a slot that leaves a 0.5 mm wall.
block = Part.makeBox(60, 40, 20)
block = block.cut(Part.makeBox(20, 20, 8, V(5, 5, 12)))
block = block.cut(Part.makeCylinder(0.6, 15, V(40, 10, 5)))
block = block.cut(Part.makeBox(25, 14.5, 10, V(30, 25, 10)))
save(block.removeSplitter(), "cnc_unmachinable")

# 3. Sealed hollow box (2 mm walls) with a 25-degree overhang ledge.
hollow = Part.makeBox(40, 40, 30).cut(Part.makeBox(36, 36, 26, V(2, 2, 2)))
rise = 15 * math.tan(math.radians(25))
profile = Part.makePolygon([V(40, 10, 10), V(55, 10, 10 + rise), V(55, 10, 20), V(40, 10, 20), V(40, 10, 10)])
save(hollow.fuse(Part.Face(profile).extrude(V(0, 20, 0))).removeSplitter(), "lpbf_sealed_overhang")

# 4. Self-supporting 50 x 50 x 30 block, bottom edges chamfered 55 degrees
#    from horizontal (planar faces: two extruded profiles intersected).
inset = 5.0
h = inset * math.tan(math.radians(55))
xz = Part.Face(Part.makePolygon([V(inset, 0, 0), V(50 - inset, 0, 0), V(50, 0, h), V(50, 0, 30), V(0, 0, 30),
                                 V(0, 0, h), V(inset, 0, 0)])).extrude(V(0, 50, 0))
yz = Part.Face(Part.makePolygon([V(0, inset, 0), V(0, 50 - inset, 0), V(0, 50, h), V(0, 50, 30), V(0, 0, 30),
                                 V(0, 0, h), V(0, inset, 0)])).extrude(V(50, 0, 0))
save(xz.common(yz).removeSplitter(), "lpbf_chamfered")
print("TOLERCAD_FIXTURES_OK")
'''


@pytest.fixture(scope="module")
def steps(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("dfm_steps")
    result = engine._run_freecad_script(_FIXTURES, timeout=300, require_marker=False,
                                        extra_env={"TOLERCAD_FIXTURE_DIR": str(folder)})
    assert result["ok"] and "TOLERCAD_FIXTURES_OK" in result["stdout"], result.get("error")
    return folder


def by_check(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["check"]: f for f in report["findings"]}


def test_clean_cnc_pocket_plate_passes(steps: Path) -> None:
    report = analyze_step(steps / "cnc_clean.step", CNC)
    f = by_check(report)
    assert report["status"] == "pass", [(k, v["status"], v["detail"]) for k, v in f.items()]
    assert report["engine"]["version"].startswith("1.1") and report["gcode_allowed"] is False
    assert f["internal_corners"]["measured"] == pytest.approx(3.0) and f["internal_corners"]["method"] == "exact_brep"
    assert f["hole_diameter"]["measured"] == pytest.approx(5.0)
    assert f["pocket_depth_ratio"]["measured"] == pytest.approx(2.0)
    assert f["thin_walls"]["measured"] == pytest.approx(4.0) and f["thin_walls"]["method"] == "exact_brep"
    assert f["tool_access_3axis"]["status"] == "pass" and f["tool_access_3axis"]["method"] == "sampled_screen"
    assert report["part_summary"]["size_mm"] == pytest.approx([48, 38, 10])


def test_unmachinable_block_is_caught(steps: Path) -> None:
    report = analyze_step(steps / "cnc_unmachinable.step", CNC)
    f = by_check(report)
    assert report["status"] == "fail" and report["exit_code"] == 1
    corners = f["internal_corners"]
    assert corners["status"] == "fail" and corners["measured"] == 0.0 and corners["count"] == 8
    assert f["hole_depth_ratio"]["status"] == "fail" and f["hole_depth_ratio"]["measured"] == pytest.approx(12.5)
    assert f["hole_diameter"]["status"] == "warn" and f["hole_diameter"]["measured"] == pytest.approx(1.2)
    walls = f["thin_walls"]
    assert walls["status"] == "fail" and walls["measured"] == pytest.approx(0.5) and walls["method"] == "exact_brep"


def test_sealed_box_with_steep_ledge_fails_lpbf(steps: Path) -> None:
    report = analyze_step(steps / "lpbf_sealed_overhang.step", LPBF)
    f = by_check(report)
    assert report["status"] == "fail" and report["part_summary"]["shells"] == 2
    assert f["trapped_powder"]["status"] == "fail" and f["trapped_powder"]["measured"] == 1
    over = f["overhangs"]
    assert over["status"] == "fail" and over["measured"] == pytest.approx(25.0, abs=0.01)
    assert over["method"] == "exact_brep"
    assert f["thin_walls"]["status"] == "pass" and f["thin_walls"]["measured"] == pytest.approx(2.0)


def test_chamfered_block_is_self_supporting(steps: Path) -> None:
    report = analyze_step(steps / "lpbf_chamfered.step", LPBF)
    f = by_check(report)
    assert report["status"] == "pass", [(k, v["status"], v["detail"]) for k, v in f.items()]
    assert f["overhangs"]["measured"] == pytest.approx(55.0, abs=0.01) and f["overhangs"]["method"] == "exact_brep"
    assert f["trapped_powder"]["measured"] == 0 and f["build_envelope"]["status"] == "pass"


def test_axis_turns_the_part_before_analysis(steps: Path) -> None:
    report = analyze_step(steps / "lpbf_chamfered.step", LPBF, axis="+x")
    assert report["axis"] == "+x"
    assert report["part_summary"]["size_mm"][2] == pytest.approx(50.0)
    # Lying on its side, the 55-degree chamfers no longer face the plate the same way.
    assert by_check(report)["overhangs"]["measured"] != pytest.approx(55.0, abs=0.01)


def test_cli_end_to_end_with_real_freecad(steps: Path) -> None:
    env = dict(os.environ, PYTHONUTF8="0")
    bad = subprocess.run([sys.executable, "-m", "dana", "dfm", str(steps / "cnc_unmachinable.step"), "--process", CNC,
                          "--json", "--gcode", "--i-confirm-machine-match"],
                         capture_output=True, text=True, timeout=600, cwd=REPO_ROOT, env=env, check=False)
    report = json.loads(bad.stdout)
    assert bad.returncode == 1 and report["status"] == "fail" and report["gcode_request"]["refused"] is True
    good = subprocess.run([sys.executable, "-m", "dana", "dfm", str(steps / "lpbf_chamfered.step"), "--process", LPBF],
                          capture_output=True, text=True, timeout=600, cwd=REPO_ROOT, env=env, check=False)
    assert good.returncode == 0, good.stdout + good.stderr
    assert "[PASS]" in good.stdout and "G-code export: BLOCKED (STEP + DFM report only)" in good.stdout
