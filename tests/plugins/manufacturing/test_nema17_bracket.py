"""examples/nema17_bracket without FreeCAD: the saved session is the stock
31 mm NEMA-17 faceplate its generator describes, path-free, and every
column of its variant table is an editable parameter of the session."""

from __future__ import annotations

import csv
import importlib.util
import json
import math
from pathlib import Path
from types import ModuleType

from dana.plugins.freecad import rebuild as R
from dana.plugins.freecad.call_log import CadCallLog
from dana.plugins.manufacturing import batch as B

REPO = Path(__file__).resolve().parents[3]
EXAMPLE = REPO / "examples" / "nema17_bracket"
SESSION = EXAMPLE / "nema17_31mm_session.json"
VARIANTS = EXAMPLE / "variants.csv"


def _generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("nema17_build_session", EXAMPLE / "build_session.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _records() -> list:
    return CadCallLog.from_payload(B.load_session_payload(SESSION)).records


def test_session_matches_its_generator_and_has_no_machine_state() -> None:
    gen = _generator()
    records = _records()
    assert [(r.tool_id, r.arguments) for r in records] == [(t, a) for t, a in gen.CALLS]
    assert all(r.ok and r.timestamp == 0.0 for r in records)
    text = SESSION.read_text(encoding="utf-8")
    for leak in ('"path"', '"message"', "Users", "Temp", "\\\\", '"gui_shown": true'):
        assert leak not in text, leak
    assert SESSION.read_bytes()[:3] != b"\xef\xbb\xbf"


def test_session_is_the_stock_31mm_nema17_faceplate() -> None:
    gen = _generator()
    assert (gen.HALF * 2, gen.CORNER_R, gen.THICKNESS) == (44.0, 3.0, 5.0)
    assert gen.PILOT_R * 2 == 22.5 and gen.BOLT_R * 2 == 3.4 and gen.BOLT_HALF_PITCH * 2 == 31.0
    sketch, pad, bore, bolts = _records()
    arcs = [g for g in sketch.arguments["geometry"] if g["type"] == "arc"]
    assert len(arcs) == 4 and all(a["radius"] == 3.0 for a in arcs)
    assert pad.arguments["length"] == 5.0 and pad.result["bounding_box"] == [-22.0, -22.0, 0.0, 22.0, 22.0, 5.0]
    assert (bore.arguments["radius"], bore.arguments["u"], bore.arguments["v"]) == (11.25, 0.0, 0.0)
    centres = bolts.arguments["positions"]
    assert bolts.arguments["radius"] == 1.7 and len(centres) == 4
    assert {abs(c) for xy in centres for c in xy} == {15.5}
    assert sorted(map(tuple, centres)) == [(-15.5, -15.5), (-15.5, 15.5), (15.5, -15.5), (15.5, 15.5)]
    # volume recorded by FreeCAD: 44 x 44 x 5, minus the R3 corners, the bore and four M3 holes
    expected = 44 * 44 * 5 - 4 * (9 - math.pi * 9 / 4) * 5 - math.pi * 11.25**2 * 5 - 4 * math.pi * 1.7**2 * 5
    assert math.isclose(bolts.result["geometry"]["volume"], expected, abs_tol=1e-6)
    assert bolts.result["geometry"]["solids"] == 1


def test_variant_columns_are_editable_session_parameters() -> None:
    table = R.parameter_table(_records())
    assert table["unsupported"] == []
    ids = {p["id"]: p["value"] for p in table["params"]}
    assert ids["1.length"] == 5.0 and ids["2.radius"] == 11.25 and ids["3.radius"] == 1.7
    assert ids["3.spacing_u"] == ids["3.spacing_v"] == 31.0  # the bolt square is one editable number per axis
    rows = list(csv.DictReader(VARIANTS.open(encoding="utf-8")))
    assert [r["variant_id"] for r in rows] == ["nema17_31mm_5mm", "nema17_31mm_8mm"]
    for row in rows:
        thickness = row.pop("variant_id")
        assert set(row) <= set(ids), set(row) - set(ids)
        assert len(set(row.values())) == 1, thickness  # every through-cut follows the plate thickness
    variants = B.load_variants(VARIANTS)
    assert [v.variant_id for v in variants] == ["nema17_31mm_5mm", "nema17_31mm_8mm"]


def test_example_readme_documents_the_stock_pattern_and_the_34mm_demo() -> None:
    text = (EXAMPLE / "README.md").read_text(encoding="utf-8")
    for needle in ("31.00", "22.50", "3.40", "44 x 44", "34 mm", "tolercad batch", "tolercad dfm",
                   "tolercad render", "build_session.py"):
        assert needle in text, needle
    json.loads(SESSION.read_text(encoding="utf-8"))  # well-formed
