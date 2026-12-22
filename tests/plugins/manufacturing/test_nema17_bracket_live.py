"""The stock 31 mm NEMA-17 faceplate (examples/nema17_bracket) on REAL
FreeCAD 1.1 (skipped only when FreeCADCmd is not installed): both variants
rebuilt from the saved session, the exported STEP measured on its exact
B-rep, CNC DFM with --strict, FFF readiness + .3MF packing on prusa_mk4s /
pla, and a dark quad blueprint. 0 LLM calls."""

from __future__ import annotations

import itertools
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from dana import cli
from dana.plugins.freecad import engine
from dana.plugins.freecad.brep_facts import extract_brep_facts
from dana.plugins.manufacturing import batch as B
from dana.plugins.manufacturing.process_dfm import evaluate_facts
from dana.plugins.manufacturing.step_render import render_step_svg

pytestmark = pytest.mark.skipif(engine.detect_freecadcmd() is None, reason="real FreeCADCmd not found")

REPO = Path(__file__).resolve().parents[3]
EXAMPLE = REPO / "examples" / "nema17_bracket"
TOL = 0.01


@pytest.fixture(scope="module")
def fff_batch(tmp_path_factory: pytest.TempPathFactory) -> B.BatchResult:
    out = tmp_path_factory.mktemp("nema17") / "fff"
    return B.run_batch(out, session=EXAMPLE / "nema17_31mm_session.json", variants=EXAMPLE / "variants.csv",
                       printer="prusa_mk4s", material="pla", pack=True, strict=True)


def _step(result: B.BatchResult, variant_id: str) -> Path:
    variant = next(v for v in result.manifest["variants"] if v["variant_id"] == variant_id)
    art = next(a for a in variant["artifacts"] if a["kind"] == "step")
    return result.out_dir / art["path"]


@pytest.mark.parametrize("variant_id, thickness", [("nema17_31mm_5mm", 5.0), ("nema17_31mm_8mm", 8.0)])
def test_exported_step_has_the_exact_stock_nema17_geometry(fff_batch: B.BatchResult, variant_id: str,
                                                           thickness: float) -> None:
    facts = extract_brep_facts(_step(fff_batch, variant_id), axis="+z")
    s = facts["summary"]
    assert s["bbox"] == pytest.approx([-22.0, -22.0, 0.0, 22.0, 22.0, thickness], abs=1e-6)
    assert (s["solids"], s["shells"], s["void_shells"], s["valid"], s["closed"]) == (1, 1, 0, True, True)
    holes = [c for c in facts["cylinders"] if c.get("hole")]
    assert len(holes) == 5
    bore = [h for h in holes if h["radius"] > 5]
    bolts = [h for h in holes if h["radius"] < 5]
    assert len(bore) == 1 and len(bolts) == 4
    assert 2 * bore[0]["radius"] == pytest.approx(22.50, abs=TOL)
    assert bore[0]["at"][:2] == pytest.approx([0.0, 0.0], abs=TOL)
    for h in holes:  # every hole is a full-depth through-hole along Z
        assert h["axis"] == pytest.approx([0.0, 0.0, 1.0], abs=1e-9)
        assert h["axial_length"] == pytest.approx(thickness, abs=TOL)
    assert all(2 * h["radius"] == pytest.approx(3.40, abs=TOL) for h in bolts)
    xs = sorted({round(h["at"][0], 3) for h in bolts})
    ys = sorted({round(h["at"][1], 3) for h in bolts})
    assert len(xs) == len(ys) == 2  # a square: two columns, two rows
    assert xs[1] - xs[0] == pytest.approx(31.00, abs=TOL) and ys[1] - ys[0] == pytest.approx(31.00, abs=TOL)
    for a, b in itertools.combinations(bolts, 2):  # 4 sides of 31.00, 2 diagonals of 31.00 * sqrt(2)
        d = ((a["at"][0] - b["at"][0]) ** 2 + (a["at"][1] - b["at"][1]) ** 2) ** 0.5
        assert d == pytest.approx(31.00, abs=TOL) or d == pytest.approx(31.00 * 2**0.5, abs=TOL)
    report = evaluate_facts(facts, "cnc_3axis_aluminum")
    assert report["counts"]["fail"] == 0 and report["counts"]["warn"] == 0, report["findings"]


def test_fff_readiness_and_3mf_pack_pass_on_mk4s_pla(fff_batch: B.BatchResult) -> None:
    m = fff_batch.manifest
    assert fff_batch.exit_code == 0 and m["summary"]["passed"] == 2 and m["summary"]["warned"] == 0, m["summary"]
    assert m["printer"]["id"] == "prusa_mk4s" and m["material"]["id"] == "pla"
    for variant in m["variants"]:
        r = variant["readiness"]
        assert variant["status"] == "pass" and r["status"] == "ready" and r["fits_bed"] is True, variant
        assert r["supports_needed"] is False and r["warnings"] == [] and r["min_wall_mm"] >= 4.0, r
        assert variant["slicer"]["print_time_min"] > 0 and variant["slicer"]["filament_g"] > 0
        packed = next(a for a in variant["artifacts"] if a["kind"] == "3mf")
        with zipfile.ZipFile(fff_batch.out_dir / packed["path"]) as z:
            assert "3D/3dmodel.model" in z.namelist()


def test_cli_dfm_strict_passes_on_the_5mm_plate(fff_batch: B.BatchResult) -> None:
    step = _step(fff_batch, "nema17_31mm_5mm")
    assert cli.main(["dfm", str(step), "--process", "cnc_3axis_aluminum", "--strict"]) == 0


def test_dark_quad_blueprint_renders_with_no_dfm_pins(fff_batch: B.BatchResult, tmp_path: Path) -> None:
    out = tmp_path / "nema17_31mm_bracket.dark.svg"
    result = render_step_svg(_step(fff_batch, "nema17_31mm_5mm"), out, style="blueprint", views="quad",
                             theme="dark", process="cnc_3axis_aluminum", fail_on_dfm=True)
    assert result["exit_code"] == 0 and result["dfm"]["status"] == "pass" and result["dfm"]["pins"] == []
    root = ET.fromstring(out.read_text(encoding="utf-8"))
    ns = "{http://www.w3.org/2000/svg}"
    visible = [p for p in root.iter(f"{ns}path") if p.get("stroke-width") == "1.4" and p.get("stroke-linejoin")]
    assert len(visible) == 4 and all((p.get("d") or "").count("M") >= 4 for p in visible)
    text = out.read_text(encoding="utf-8")
    assert "44 x 44 x 5 mm" in text and "DFM cnc_3axis_aluminum: PASS" in text
