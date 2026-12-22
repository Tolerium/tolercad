"""``tolercad batch`` on REAL FreeCAD 1.1 (skipped only when FreeCADCmd is
not installed): the examples/cad_ci plate session rebuilt across its 3-row
variant table, and a 2-part CNC STEP batch through the CLI. 0 LLM calls."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest
import trimesh

from dana import cli
from dana.plugins.freecad import engine
from dana.plugins.manufacturing import batch as B

pytestmark = pytest.mark.skipif(engine.detect_freecadcmd() is None, reason="real FreeCADCmd not found")

REPO = Path(__file__).resolve().parents[3]
EXAMPLES = REPO / "examples" / "cad_ci"
# variants.csv: (length, width, height, hole radius); the hole goes through.
EXPECTED = {"plate_small": (60.0, 40.0, 4.0, 3.0), "plate_medium": (80.0, 50.0, 5.0, 5.0),
            "plate_large": (120.0, 70.0, 6.0, 6.0)}

_CNC_PARTS = r'''
import os
import FreeCAD as App
import Part
V = App.Vector
OUT = os.environ["TOLERCAD_FIXTURE_DIR"]
plate = Part.makeBox(48, 38, 10)
pocket = Part.makeBox(40, 30, 6, V(4, 4, 4))
vertical = [e for e in pocket.Edges if abs(e.tangentAt(e.FirstParameter).z) > 0.99]
plate = plate.cut(pocket.makeFillet(3.0, vertical)).cut(Part.makeCylinder(2.5, 10, V(24, 19, 0)))
plate.removeSplitter().exportStep(os.path.join(OUT, "bracket_ok.step"))
block = Part.makeBox(60, 40, 20).cut(Part.makeBox(20, 20, 8, V(5, 5, 12)))
block = block.cut(Part.makeCylinder(0.6, 15, V(40, 10, 5))).cut(Part.makeBox(25, 14.5, 10, V(30, 25, 10)))
block.removeSplitter().exportStep(os.path.join(OUT, "housing_bad.step"))
print("TOLERCAD_FIXTURES_OK")
'''


def _check_hashes(out: Path, manifest: dict) -> int:
    count = 0
    for variant in manifest["variants"]:
        for art in variant["artifacts"]:
            data = (out / art["path"]).read_bytes()
            assert art["sha256"] == hashlib.sha256(data).hexdigest(), art["path"]
            assert art["bytes"] == len(data) > 0, art["path"]
            count += 1
    return count


def test_three_variant_parametric_batch_is_real_and_reproducible(tmp_path: Path) -> None:
    out = tmp_path / "run1"
    result = B.run_batch(out, session=EXAMPLES / "plate_session.json", variants=EXAMPLES / "variants.csv", pack=True)
    m = result.manifest
    assert result.exit_code == 0, json.dumps(m["variants"], indent=1)
    assert m["llm_calls"] == 0 and m["network_calls"] == 0 and m["engine"]["version"].startswith("1.1.")
    assert m["summary"] == {"total": 3, "passed": 3, "warned": 0, "failed": 0, "errored": 0}

    sizes = set()
    for v in m["variants"]:
        length, width, height, radius = EXPECTED[v["variant_id"]]
        vdir = out / "variants" / v["variant_id"]
        step = vdir / f"{v['variant_id']}.step"
        assert step.is_file() and (vdir / f"{v['variant_id']}.stl").is_file() and (vdir / f"{v['variant_id']}.3mf").is_file()
        # exact B-rep size and volume of the rebuilt STEP
        assert v["size_mm"] == pytest.approx([length, width, height], abs=1e-6)
        assert v["volume_mm3"] == pytest.approx(length * width * height - math.pi * radius**2 * height, abs=0.01)
        assert v["parameters"]["0.length"] == length and v["parameters"]["1.radius"] == radius
        # independently: the exported STL's mesh extents
        assert trimesh.load(vdir / f"{v['variant_id']}.stl", force="mesh").extents == pytest.approx(
            [length, width, height], abs=1e-3)
        assert "'1970-01-01T00:00:00'" in step.read_text(encoding="latin-1")[:600]
        assert v["slicer"]["print_time_min"] > 0 and v["readiness"]["status"] == "ready"
        sizes.add(tuple(v["size_mm"]))
    assert len(sizes) == 3
    assert _check_hashes(out, m) == 9
    assert m["inputs"][0]["sha256"] == hashlib.sha256((EXAMPLES / "plate_session.json").read_bytes()).hexdigest()

    again = B.run_batch(tmp_path / "run2", session=EXAMPLES / "plate_session.json",
                        variants=EXAMPLES / "variants.csv", pack=True)
    assert (tmp_path / "run2" / "manifest.json").read_bytes() == (out / "manifest.json").read_bytes()
    assert again.markdown == result.markdown == (out / "manifest.md").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def cnc_steps(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("cnc_steps")
    result = engine._run_freecad_script(_CNC_PARTS, timeout=300, require_marker=False,
                                        extra_env={"TOLERCAD_FIXTURE_DIR": str(folder)})
    assert result["ok"] and "TOLERCAD_FIXTURES_OK" in result["stdout"], result.get("error")
    return folder


def test_two_part_cnc_step_dir_batch_via_cli(tmp_path: Path, cnc_steps: Path,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "cnc"
    code = cli.main(["batch", "--step-dir", str(cnc_steps), "--process", "cnc_3axis_aluminum", "--out", str(out),
                     "--render", "--json"])
    m = json.loads(capsys.readouterr().out)
    assert code == 1 and m["exit_code"] == 1
    assert m["summary"] == {"total": 2, "passed": 1, "warned": 0, "failed": 1, "errored": 0}
    by_id = {v["variant_id"]: v for v in m["variants"]}
    assert by_id["bracket_ok"]["status"] == "pass" and by_id["bracket_ok"]["size_mm"] == pytest.approx([48, 38, 10])
    bad = by_id["housing_bad"]
    assert bad["status"] == "fail" and {"internal_corners", "thin_walls"} <= {i["check"] for i in bad["dfm"]["issues"]}
    assert all(i["method"] in ("exact_brep", "sampled_screen") for i in bad["dfm"]["issues"])
    report = json.loads((out / "variants" / "housing_bad" / "dfm_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "fail" and report["gcode_allowed"] is False and "path" not in report["engine"]
    assert _check_hashes(out, m) == 6 and not list(out.rglob("*.gcode"))
    # --render: one isometric SVG per part, from the real B-rep tessellation, linked from manifest.md
    md = (out / "manifest.md").read_text(encoding="utf-8")
    for vid in ("bracket_ok", "housing_bad"):
        svg = (out / "variants" / vid / f"{vid}.svg").read_text(encoding="utf-8")
        assert svg.startswith("<svg ") and svg.count("<path ") >= 3 and f"<title>{vid} - " in svg
        assert f"[{vid}.svg](variants/{vid}/{vid}.svg)" in md
    assert (out / "variants" / "bracket_ok" / "bracket_ok.step").read_bytes() == (cnc_steps / "bracket_ok.step").read_bytes()

    code = cli.main(["batch", "--step", str(cnc_steps / "bracket_ok.step"), "--process", "cnc_3axis_aluminum",
                     "--out", str(tmp_path / "refused"), "--gcode", "--i-confirm-machine-match"])
    text = capsys.readouterr().out
    assert code == 1 and "[PASS ] bracket_ok" in text and "G-code REFUSED" in text
    assert not list((tmp_path / "refused").rglob("*.gcode"))
