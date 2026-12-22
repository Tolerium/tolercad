"""``tolercad render`` on REAL FreeCAD 1.1 (skipped only when FreeCADCmd is not
installed): headless TechDraw.projectEx hidden-line removal on the parts
scripts/ci/make_dfm_fixtures.py builds for the Docker CI smoke test, plus a
box whose three different side lengths pin down each view's orientation."""

from __future__ import annotations

import importlib.util
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from dana import cli
from dana.plugins.freecad import engine
from dana.plugins.manufacturing import step_render as R

pytestmark = pytest.mark.skipif(engine.detect_freecadcmd() is None, reason="real FreeCADCmd not found")

REPO = Path(__file__).resolve().parents[3]
NS = "{http://www.w3.org/2000/svg}"
_BOX = r'''
import os
import Part
Part.makeBox(10, 20, 30).exportStep(os.path.join(os.environ["TOLERCAD_FIXTURE_DIR"], "box_10x20x30.step"))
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
    folder = tmp_path_factory.mktemp("render_steps")
    for script in (_ci_fixture_script(), _BOX):
        result = engine._run_freecad_script(script, timeout=300, require_marker=False,
                                            extra_env={"TOLERCAD_FIXTURE_DIR": str(folder)})
        assert result["ok"] and "TOLERCAD_FIXTURES_OK" in result["stdout"], result.get("error")
    return folder


def extent(lines: list[list[float]]) -> tuple[float, float]:
    xs = [v for line in lines for v in line[0::2]]
    ys = [v for line in lines for v in line[1::2]]
    return round(max(xs) - min(xs), 6), round(max(ys) - min(ys), 6)


def test_headless_hlr_view_frames_on_a_box(steps: Path) -> None:
    data = R.project_views(steps / "box_10x20x30.step", ("front", "top", "right", "iso"))
    assert data["freecad_version"].startswith("1.1.")
    views = data["views"]
    assert extent(views["front"]["visible"]) == (10.0, 30.0)  # X across, Z up
    assert extent(views["top"]["visible"]) == (10.0, 20.0)  # X across, Y up
    assert extent(views["right"]["visible"]) == (20.0, 30.0)  # Y across, Z up
    assert views["iso"]["hidden"] == [] and len(views["iso"]["visible"]) == 9  # 9 visible box edges
    assert len(views["front"]["hidden"]) == 4  # the back face, behind the front one


def test_quad_blueprint_with_dfm_pins_is_complete_and_reproducible(steps: Path, tmp_path: Path,
                                                                    capsys: pytest.CaptureFixture[str]) -> None:
    part = str(steps / "cnc_unmachinable.step")
    args = ["render", part, "--process", "cnc_3axis_aluminum"]
    assert cli.main([*args, "--out", str(tmp_path / "a.svg")]) == 0
    assert cli.main([*args, "--out", str(tmp_path / "b.svg")]) == 0
    assert "DFM cnc_3axis_aluminum: FAIL" in capsys.readouterr().out
    svg = (tmp_path / "a.svg").read_bytes()
    assert svg == (tmp_path / "b.svg").read_bytes()  # byte-identical across runs
    text = svg.decode("utf-8")
    assert str(steps) not in text and str(tmp_path) not in text
    root = ET.fromstring(text)
    visible = [p for p in root.iter(f"{NS}path") if p.get("stroke-width") == "1.4" and p.get("stroke-linejoin")]
    assert len(visible) == 4 and all((p.get("d") or "").count("M") >= 4 for p in visible)  # every panel has edges
    hidden = [p for p in root.iter(f"{NS}path") if p.get("stroke-dasharray")]
    assert len(hidden) == 3  # pocket, slot and hole behind the faces in Front / Top / Right
    pins = [c for c in root.iter(f"{NS}circle") if c.get("r") == "8"]
    assert len(pins) >= 4 * 4 and len(pins) % 4 == 0
    legend = [t.text or "" for t in root.iter(f"{NS}text") if (t.text or "").startswith("[")]
    assert any("FAIL internal_corners" in t for t in legend) and any("FAIL thin_walls: 0.5 mm" in t for t in legend)
    assert cli.main([*args, "--out", str(tmp_path / "c.svg"), "--fail-on-dfm"]) == 1


@pytest.mark.parametrize("theme_name", ["dark", "light"])
@pytest.mark.parametrize(("part", "process"), [("cnc_unmachinable", "cnc_3axis_aluminum"),
                                               ("lpbf_sealed_overhang", "metal_lpbf_316l")])
def test_layout_has_no_clipped_views_or_overlaps(steps: Path, tmp_path: Path, theme_name: str, part: str,
                                                  process: str) -> None:
    """The automated half of the visual check: every drawn edge and pin sits
    inside its panel, panels and the title block do not overlap, and the
    legend fits the sheet."""
    result = R.render_step_svg(steps / f"{part}.step", tmp_path / "x.svg", process=process, theme=theme_name)
    root = ET.fromstring(result["svg"])
    width, height = float(root.get("width") or 0), float(root.get("height") or 0)
    boxes = [(float(r.get("x") or 0), float(r.get("y") or 0), float(r.get("width") or 0), float(r.get("height") or 0))
             for r in root.iter(f"{NS}rect") if r.get("rx")]
    assert len(boxes) == 5  # 4 panels + the title block
    for i, a in enumerate(boxes):
        assert a[2] > 100 and a[3] > 50 and a[0] + a[2] <= width and a[1] + a[3] <= height
        for b in boxes[i + 1:]:
            assert a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1]
    panels = boxes[:4]
    for p in [p for p in root.iter(f"{NS}path") if p.get("fill") == "none"][:-1]:
        nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", p.get("d") or "")]
        pts = list(zip(nums[0::2], nums[1::2], strict=True))
        assert any(all(x + 4 <= px <= x + w - 4 and y + 30 <= py <= y + h - 4 for px, py in pts)
                   for x, y, w, h in panels)
    for c in root.iter(f"{NS}circle"):
        if c.get("r") == "8":
            cx, cy = float(c.get("cx") or 0), float(c.get("cy") or 0)
            assert any(x <= cx <= x + w and y <= cy <= y + h for x, y, w, h in panels)
    last_text = max(float(t.get("y") or 0) for t in root.iter(f"{NS}text"))
    assert last_text < height - 4
