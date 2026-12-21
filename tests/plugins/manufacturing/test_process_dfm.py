"""Process DFM (3-axis CNC / metal LPBF) without FreeCAD: the evaluator on
synthetic B-rep facts, the report schema, the ``tolercad dfm`` CLI, and the
unconditional CNC / metal G-code refusal in every G-code path."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from dana import cli
from dana.plugins.freecad import brep_facts
from dana.plugins.manufacturing import plate_packer, process_dfm
from dana.plugins.manufacturing import profiles as fff_profiles

CNC, LPBF = "cnc_3axis_aluminum", "metal_lpbf_316l"


# --- synthetic facts ------------------------------------------------------------------------


def _box_mesh(sx: float, sy: float, sz: float) -> dict[str, list[float]]:
    v = [(0, 0, 0), (sx, 0, 0), (sx, sy, 0), (0, sy, 0), (0, 0, sz), (sx, 0, sz), (sx, sy, sz), (0, sy, sz)]
    t = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
         (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return {"vertices": [float(c) for p in v for c in p], "triangles": [k for tri in t for k in tri]}


def box_facts(sx: float = 40.0, sy: float = 30.0, sz: float = 20.0) -> dict[str, Any]:
    """A plain box: six planar faces with 3 x 3 samples each and its mesh."""
    planes = [((0, 0, -1), 2, 0.0), ((0, 0, 1), 2, sz), ((-1, 0, 0), 0, 0.0), ((1, 0, 0), 0, sx),
              ((0, -1, 0), 1, 0.0), ((0, 1, 0), 1, sy)]
    size = (sx, sy, sz)
    faces = []
    for i, (normal, ax, pos) in enumerate(planes):
        others = [k for k in range(3) if k != ax]
        samples = []
        for a in (0.25, 0.5, 0.75):
            for b in (0.25, 0.5, 0.75):
                p = [0.0, 0.0, 0.0]
                p[ax] = pos
                p[others[0]] = size[others[0]] * a
                p[others[1]] = size[others[1]] * b
                samples.append(p + [float(c) for c in normal])
        zs = [s[2] for s in samples]
        faces.append({"i": i, "type": "Plane", "area": 1.0, "zmin": 0.0 if ax != 2 else pos,
                      "zmax": sz if ax != 2 else pos, "outer": True, "normal": [float(c) for c in normal],
                      "samples": samples, "_z": zs})
    for f in faces:
        f.pop("_z")
    return {
        "ok": True, "freecad_version": "1.1.3", "axis": [0, 0, 1], "axis_label": "+z", "deflection_mm": 0.02,
        "source": "synthetic.step", "freecadcmd": "FreeCADCmd",
        "summary": {"bbox": [0.0, 0.0, 0.0, sx, sy, sz], "size_mm": [sx, sy, sz], "volume_mm3": sx * sy * sz,
                    "area_mm2": 2 * (sx * sy + sy * sz + sx * sz), "solids": 1, "shells": 1, "void_shells": 0,
                    "faces": 6, "edges": 12, "valid": True, "closed": True},
        "faces": faces,
        "cylinders": [],
        "concave_edges": [],
        "plane_pair_min": {"gap": min(sx, sy, sz), "at": [sx / 2, sy / 2, sz / 2], "faces": [0, 1]},
        "mesh": _box_mesh(sx, sy, sz),
    }


def finding(report: dict[str, Any], check: str) -> dict[str, Any]:
    return next(f for f in report["findings"] if f["check"] == check)


def hole(d: float, depth: float, at=(10.0, 10.0, 10.0), axis=(0.0, 0.0, 1.0)) -> dict[str, Any]:
    return {"faces": [9], "radius": d / 2, "axis": list(axis), "span_deg": 360.0, "hole": True,
            "axial_length": depth, "at": list(at), "zmin": 0.0, "zmax": depth}


def fillet(r: float, depth: float, axis=(0.0, 0.0, 1.0)) -> dict[str, Any]:
    return {"faces": [8], "radius": r, "axis": list(axis), "span_deg": 90.0, "hole": False,
            "axial_length": depth, "at": [5.0, 5.0, 15.0], "zmin": 10.0, "zmax": 10.0 + depth}


# --- profiles and schema --------------------------------------------------------------------


def test_processes_are_separate_from_fff_printer_profiles() -> None:
    assert set(process_dfm.PROCESSES) == {CNC, LPBF}
    printer_ids = {p.id for p in fff_profiles.BUNDLED_PRINTERS}
    material_ids = {m.id for m in fff_profiles.BUNDLED_MATERIALS}
    assert len(printer_ids) == 7 and len(material_ids) == 5
    assert not (set(process_dfm.PROCESSES) & (printer_ids | material_ids))
    for p in process_dfm.list_processes():
        assert p["gcode_allowed"] is False and p["thresholds"]
    assert process_dfm.get_process(LPBF).envelope_mm == (250.0, 250.0, 300.0)
    with pytest.raises(KeyError, match="unknown process"):
        process_dfm.get_process("sla_resin")


@pytest.mark.parametrize("process", [CNC, LPBF])
def test_clean_box_passes_with_a_stable_schema(process: str) -> None:
    report = process_dfm.evaluate_facts(box_facts(), process)
    assert report["status"] == "pass" and report["exit_code"] == 0
    for key in ("schema_version", "process", "status", "gcode_allowed", "llm_calls", "engine", "part_summary",
                "findings", "network_calls", "gcode_export", "gcode_refusal", "counts", "thresholds"):
        assert key in report
    assert report["schema_version"] == 1 and report["process"] == process
    assert report["gcode_allowed"] is False and report["gcode_export"] == "BLOCKED (STEP + DFM report only)"
    assert report["llm_calls"] == 0 and report["network_calls"] == 0
    assert report["engine"]["name"] == "FreeCADCmd" and report["engine"]["version"] == "1.1.3"
    assert set(report["part_summary"]) >= {"bbox_mm", "size_mm", "volume_mm3", "shells", "faces", "solids"}
    for f in report["findings"]:
        assert f["method"] in {"exact_brep", "sampled_screen"}
        assert f["status"] in {"pass", "warn", "fail"}
        assert set(f) >= {"check", "measured", "unit", "threshold", "detail", "remediation", "locations"}
    json.dumps(report)  # JSON-safe


def test_every_check_is_labelled_with_its_measuring_method() -> None:
    cnc = {f["check"]: f["method"] for f in process_dfm.evaluate_facts(box_facts(), CNC)["findings"]}
    assert cnc == {"solid_integrity": "exact_brep", "internal_corners": "exact_brep", "hole_diameter": "exact_brep",
                   "hole_depth_ratio": "exact_brep", "pocket_depth_ratio": "exact_brep",
                   "thin_walls": "exact_brep", "tool_access_3axis": "sampled_screen"}
    lpbf = {f["check"]: f["method"] for f in process_dfm.evaluate_facts(box_facts(), LPBF)["findings"]}
    assert lpbf["trapped_powder"] == "exact_brep" and lpbf["build_envelope"] == "exact_brep"


# --- CNC checks ------------------------------------------------------------------------------


def test_sharp_vertical_internal_corner_fails() -> None:
    facts = box_facts()
    facts["concave_edges"] = [{"faces": [1, 2], "kind": "vertical", "length": 8.0, "at": [5, 5, 16],
                               "air_angle_deg": 90.0}]
    f = finding(process_dfm.evaluate_facts(facts, CNC), "internal_corners")
    assert f["status"] == "fail" and f["measured"] == 0.0 and f["count"] == 1 and f["remediation"]


def test_floor_to_wall_sharp_edges_are_not_flagged() -> None:
    facts = box_facts()
    facts["concave_edges"] = [{"faces": [1, 2], "kind": "floor_wall", "length": 20.0, "at": [5, 5, 10],
                               "air_angle_deg": 90.0}]
    f = finding(process_dfm.evaluate_facts(facts, CNC), "internal_corners")
    assert f["status"] == "pass" and "flat endmill" in f["detail"]


def test_inclined_sharp_internal_edge_warns() -> None:
    facts = box_facts()
    facts["concave_edges"] = [{"faces": [1, 2], "kind": "other", "length": 5.0, "at": [5, 5, 10],
                               "air_angle_deg": 120.0}]
    assert finding(process_dfm.evaluate_facts(facts, CNC), "internal_corners")["status"] == "warn"


@pytest.mark.parametrize(("radius", "status"), [(3.0, "pass"), (1.0, "warn"), (0.4, "fail")])
def test_internal_fillet_radius_bands(radius: float, status: str) -> None:
    facts = box_facts()
    facts["cylinders"] = [fillet(radius, 1.0)]
    f = finding(process_dfm.evaluate_facts(facts, CNC), "internal_corners")
    assert f["status"] == status and f["measured"] == radius


@pytest.mark.parametrize(("diameter", "status"), [(5.0, "pass"), (1.5, "warn"), (0.8, "fail")])
def test_hole_diameter_bands(diameter: float, status: str) -> None:
    facts = box_facts()
    facts["cylinders"] = [hole(diameter, 2.0)]
    assert finding(process_dfm.evaluate_facts(facts, CNC), "hole_diameter")["status"] == status


@pytest.mark.parametrize(("depth", "status"), [(10.0, "pass"), (25.0, "warn"), (45.0, "fail")])
def test_hole_depth_ratio_bands(depth: float, status: str) -> None:
    facts = box_facts()
    facts["cylinders"] = [hole(5.0, depth)]
    f = finding(process_dfm.evaluate_facts(facts, CNC), "hole_depth_ratio")
    assert f["status"] == status and f["measured"] == pytest.approx(depth / 5.0)


@pytest.mark.parametrize(("depth", "status"), [(6.0, "pass"), (15.0, "warn"), (20.0, "fail")])
def test_pocket_depth_to_corner_radius_bands(depth: float, status: str) -> None:
    facts = box_facts()
    facts["cylinders"] = [fillet(3.0, depth)]
    f = finding(process_dfm.evaluate_facts(facts, CNC), "pocket_depth_ratio")
    assert f["status"] == status and f["measured"] == pytest.approx(depth / 3.0, abs=1e-3)


def test_horizontal_fillets_do_not_count_as_pocket_corners() -> None:
    facts = box_facts()
    facts["cylinders"] = [fillet(1.0, 30.0, axis=(1.0, 0.0, 0.0))]
    assert finding(process_dfm.evaluate_facts(facts, CNC), "pocket_depth_ratio")["status"] == "pass"


@pytest.mark.parametrize(("gap", "status"), [(4.0, "pass"), (1.0, "warn"), (0.5, "fail")])
def test_exact_planar_wall_bands(gap: float, status: str) -> None:
    facts = box_facts()
    facts["plane_pair_min"] = {"gap": gap, "at": [1, 1, 1], "faces": [2, 3]}
    f = finding(process_dfm.evaluate_facts(facts, CNC), "thin_walls")
    assert f["status"] == status and f["method"] == "exact_brep" and f["measured"] == gap


def test_ray_screen_catches_a_thin_wall_the_planar_pairs_missed() -> None:
    facts = box_facts(40.0, 30.0, 0.6)  # a 0.6 mm plate, but no planar pair reported
    facts["plane_pair_min"] = None
    f = finding(process_dfm.evaluate_facts(facts, CNC), "thin_walls")
    assert f["method"] == "sampled_screen" and f["status"] == "fail"
    assert f["measured"] == pytest.approx(0.6, abs=0.01)


def test_unmeasurable_walls_warn_rather_than_pass() -> None:
    facts = box_facts()
    facts["plane_pair_min"] = None
    facts["mesh"] = {"vertices": [], "triangles": []}
    f = finding(process_dfm.evaluate_facts(facts, CNC), "thin_walls")
    assert f["status"] == "warn" and f["measured"] is None


def test_tool_access_flags_a_flip_and_a_true_undercut() -> None:
    facts = box_facts()
    # A downward-facing face hanging 5 mm under the box top, outside it: free below -> 2nd setup.
    facts["faces"].append({"i": 6, "type": "Plane", "area": 1.0, "zmin": 25.0, "zmax": 25.0, "outer": True,
                           "normal": [0.0, 0.0, -1.0], "samples": [[50.0, 15.0, 25.0, 0.0, 0.0, -1.0]]})
    f = finding(process_dfm.evaluate_facts(facts, CNC), "tool_access_3axis")
    assert f["status"] == "warn" and f["method"] == "sampled_screen" and "-Z" in f["detail"]
    # The same face directly above the box: the box blocks -Z, it faces away from +Z: undercut.
    facts["faces"][-1]["samples"] = [[20.0, 15.0, 25.0, 0.0, 0.0, -1.0]]
    f = finding(process_dfm.evaluate_facts(facts, CNC), "tool_access_3axis")
    assert f["status"] == "fail" and "undercut" in f["detail"] and "not a tool-holder" in f["detail"]


def test_stock_bottom_face_is_not_an_undercut() -> None:
    f = finding(process_dfm.evaluate_facts(box_facts(), CNC), "tool_access_3axis")
    assert f["status"] == "pass"


# --- LPBF checks -----------------------------------------------------------------------------


def test_sealed_void_shell_is_trapped_powder_fail() -> None:
    facts = box_facts()
    facts["summary"].update(shells=2, void_shells=1)
    f = finding(process_dfm.evaluate_facts(facts, LPBF), "trapped_powder")
    assert f["status"] == "fail" and f["measured"] == 1 and f["method"] == "exact_brep"


def _ledge(nz: float, *, outer: bool = True, planar: bool = True) -> dict[str, Any]:
    nx = (1 - nz * nz) ** 0.5
    face = {"i": 6, "type": "Plane" if planar else "BSplineSurface", "area": 1.0, "zmin": 10.0, "zmax": 15.0,
            "outer": outer, "samples": [[45.0, 15.0, 12.0, nx, 0.0, nz]]}
    if planar:
        face["normal"] = [nx, 0.0, nz]
    return face


@pytest.mark.parametrize(("angle", "status"), [(55.0, "pass"), (40.0, "warn"), (25.0, "fail")])
def test_overhang_bands_from_horizontal(angle: float, status: str) -> None:
    import math

    facts = box_facts()
    facts["faces"].append(_ledge(-math.cos(math.radians(angle))))
    f = finding(process_dfm.evaluate_facts(facts, LPBF), "overhangs")
    assert f["status"] == status and f["measured"] == pytest.approx(angle, abs=0.01)
    assert f["method"] == "exact_brep"


def test_curved_overhang_is_a_sampled_screen() -> None:
    facts = box_facts()
    facts["faces"].append(_ledge(-0.95, planar=False))
    f = finding(process_dfm.evaluate_facts(facts, LPBF), "overhangs")
    assert f["method"] == "sampled_screen" and f["status"] == "fail"


def test_build_plate_and_void_faces_are_not_overhangs() -> None:
    facts = box_facts()  # its bottom face is on the plate
    facts["faces"].append(_ledge(-1.0, outer=False))  # a void ceiling: trapped_powder's job
    assert finding(process_dfm.evaluate_facts(facts, LPBF), "overhangs")["status"] == "pass"


@pytest.mark.parametrize(("diameter", "status"), [(3.0, "pass"), (1.5, "warn"), (0.8, "fail")])
def test_lpbf_channel_bands(diameter: float, status: str) -> None:
    facts = box_facts()
    facts["cylinders"] = [hole(diameter, 10.0)]
    assert finding(process_dfm.evaluate_facts(facts, LPBF), "channels")["status"] == status


@pytest.mark.parametrize(("wall", "status"), [(1.5, "pass"), (1.0, "warn"), (0.6, "fail")])
def test_lpbf_wall_bands(wall: float, status: str) -> None:
    facts = box_facts()
    facts["plane_pair_min"] = {"gap": wall, "at": [1, 1, 1], "faces": [2, 3]}
    assert finding(process_dfm.evaluate_facts(facts, LPBF), "thin_walls")["status"] == status


def test_build_envelope_allows_a_90_degree_turn_and_is_configurable() -> None:
    turned = process_dfm.evaluate_facts(box_facts(240, 190, 20), LPBF, envelope_mm=(200.0, 250.0, 300.0))
    assert finding(turned, "build_envelope")["status"] == "pass"
    assert finding(process_dfm.evaluate_facts(box_facts(240, 260, 20), LPBF), "build_envelope")["status"] == "fail"
    assert finding(process_dfm.evaluate_facts(box_facts(40, 30, 320), LPBF), "build_envelope")["status"] == "fail"
    small = process_dfm.evaluate_facts(box_facts(), LPBF, envelope_mm=(30.0, 30.0, 30.0))
    assert finding(small, "build_envelope")["status"] == "fail"


def test_invalid_or_open_solid_fails_integrity() -> None:
    facts = box_facts()
    facts["summary"]["valid"] = False
    assert finding(process_dfm.evaluate_facts(facts, CNC), "solid_integrity")["status"] == "fail"


# --- strict, thresholds ----------------------------------------------------------------------


def test_strict_turns_warn_into_exit_1() -> None:
    facts = box_facts()
    facts["cylinders"] = [hole(1.5, 2.0)]
    assert process_dfm.evaluate_facts(facts, CNC)["exit_code"] == 0
    strict = process_dfm.evaluate_facts(facts, CNC, strict=True)
    assert strict["status"] == "warn" and strict["exit_code"] == 1 and strict["strict"] is True


def test_threshold_overrides_and_unknown_keys() -> None:
    facts = box_facts()
    facts["cylinders"] = [hole(1.5, 2.0)]
    report = process_dfm.evaluate_facts(facts, CNC, thresholds={"hole_diameter_warn_mm": 1.2})
    assert finding(report, "hole_diameter")["status"] == "pass"
    assert report["thresholds"]["hole_diameter_warn_mm"] == 1.2
    with pytest.raises(KeyError, match="unknown threshold"):
        process_dfm.evaluate_facts(facts, CNC, thresholds={"overhang_warn_deg": 40})


def test_first_hits_measures_a_box_and_misses_open_space() -> None:
    tris = np.asarray(_box_mesh(10, 10, 10)["vertices"], dtype=float).reshape(-1, 3)[
        np.asarray(_box_mesh(10, 10, 10)["triangles"]).reshape(-1, 3)]
    hits = process_dfm.first_hits(tris, [[5, 5, 0.001], [5, 5, 20]], [[0, 0, 1], [0, 0, 1]])
    assert hits[0] == pytest.approx(9.999) and np.isinf(hits[1])


def test_text_report_shows_methods_and_blocked_gcode() -> None:
    facts = box_facts()
    facts["concave_edges"] = [{"faces": [1, 2], "kind": "vertical", "length": 8.0, "at": [5, 5, 16],
                               "air_angle_deg": 90.0}]
    text = process_dfm.format_report(process_dfm.evaluate_facts(facts, CNC))
    assert "[FAIL]" in text and "[PASS]" in text and "exact_brep" in text and "sampled_screen" in text
    assert "G-code export: BLOCKED (STEP + DFM report only)" in text
    assert "Result: FAIL" in text and "exit 1" in text
    assert text.isascii()


# --- G-code refusal ---------------------------------------------------------------------------


@pytest.mark.parametrize("pid", [CNC, LPBF, "CNC_3AXIS_ALUMINUM", "metal_lpbf_ti64", "cnc_5axis_steel"])
def test_gcode_refusal_for_cnc_and_metal(pid: str) -> None:
    refused = process_dfm.gcode_refusal(pid)
    assert refused and refused["ok"] is False and refused["code"] == "process_gcode_refused"
    assert "Mastercam" in refused["error"] and "EOSPRINT" in refused["error"]


@pytest.mark.parametrize("pid", ["prusa_mk4s", "bambu_a1_mini", "pla", "mk4_default", "", None])
def test_fff_ids_are_not_refused(pid: Any) -> None:
    assert process_dfm.gcode_refusal(pid) is None


@pytest.mark.parametrize("process", [CNC, LPBF])
def test_plate_packer_refuses_even_when_confirmed(process: str, tmp_path: Path, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise AssertionError("no slicer may be consulted for a CNC / metal process")

    monkeypatch.setattr("dana.plugins.manufacturing.slicer_backends.verified_backend_for", boom)
    out = tmp_path / "part.gcode"
    for kwargs in ({"printer_profile_id": process, "material_id": "pla"},
                   {"printer_profile_id": "prusa_mk4s", "material_id": process}):
        result = plate_packer.export_gcode(tmp_path / "part.stl", out, layer_height_mm=0.2,
                                           confirm_machine_match=True, **kwargs)
        assert result["ok"] is False and result["code"] == "process_gcode_refused"
    assert not out.exists()


def test_fff_export_still_needs_confirmation(tmp_path: Path) -> None:
    result = plate_packer.export_gcode(tmp_path / "part.stl", tmp_path / "p.gcode", printer_profile_id="prusa_mk4s",
                                       material_id="pla", layer_height_mm=0.2, confirm_machine_match=False)
    assert result["code"] == "unconfirmed"


@pytest.mark.parametrize("confirm", [True, False])
def test_rest_export_route_refuses_cnc_and_metal(confirm: bool) -> None:
    from fastapi.testclient import TestClient

    from dana.api import server

    client = TestClient(server.app)
    for printer in (CNC, LPBF):
        r = client.post("/api/manufacturing/export-gcode", json={
            "filename": "part.stl", "printer_id": printer, "material_id": "pla", "layer_height_mm": 0.2,
            "confirm_machine_match": confirm})
        assert r.status_code == 422 and "CNC toolpaths" in r.json()["detail"]


def test_legacy_slicer_tool_refuses_cnc_and_metal(tmp_path: Path) -> None:
    from dana.plugins.hardware import slicer

    for profile in (CNC, LPBF):
        result = slicer.slice_stl_to_gcode(str(tmp_path / "part.stl"), profile)
        assert result["ok"] is False and result["code"] == "process_gcode_refused"
        assert result["error"].startswith("slice_stl_to_gcode:")


# --- CLI ---------------------------------------------------------------------------------------


@pytest.fixture
def fake_facts(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"facts": box_facts(), "calls": []}

    def fake(path, *, axis="+z", **_kw):
        state["calls"].append((str(path), axis))
        facts = copy.deepcopy(state["facts"])
        facts["axis_label"] = axis
        facts["source"] = str(path)
        return facts

    monkeypatch.setattr(brep_facts, "extract_brep_facts", fake)
    return state


@pytest.mark.parametrize("process", [CNC, LPBF])
def test_cli_pass_json(process: str, fake_facts, capsys) -> None:
    assert cli.main(["dfm", "part.step", "--process", process, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "pass" and report["gcode_allowed"] is False and report["llm_calls"] == 0
    assert fake_facts["calls"] == [("part.step", "+z")]


def test_cli_fail_exits_1_and_prints_table(fake_facts, capsys) -> None:
    fake_facts["facts"]["summary"].update(shells=2, void_shells=1)
    assert cli.main(["dfm", "part.step", "--process", LPBF]) == 1
    out = capsys.readouterr().out
    assert "[FAIL]" in out and "trapped_powder" in out and "G-code export: BLOCKED" in out


def test_cli_strict_warn_exit_codes(fake_facts, capsys) -> None:
    fake_facts["facts"]["cylinders"] = [hole(1.5, 2.0)]
    assert cli.main(["dfm", "part.step", "--process", CNC]) == 0
    assert cli.main(["dfm", "part.step", "--process", CNC, "--strict"]) == 1
    capsys.readouterr()


def test_cli_axis_and_threshold_are_passed_through(fake_facts, capsys) -> None:
    fake_facts["facts"]["cylinders"] = [hole(1.5, 2.0)]
    code = cli.main(["dfm", "part.step", "--process", CNC, "--axis", "-z", "--strict", "--json",
                     "--threshold", "hole_diameter_warn_mm=1.0"])
    report = json.loads(capsys.readouterr().out)
    assert code == 0 and report["axis"] == "-z" and fake_facts["calls"][-1][1] == "-z"


@pytest.mark.parametrize("process", [CNC, LPBF])
@pytest.mark.parametrize("confirm", [[], ["--i-confirm-machine-match"]])
def test_cli_gcode_request_is_always_refused(process: str, confirm: list[str], fake_facts, capsys) -> None:
    code = cli.main(["dfm", "part.step", "--process", process, "--gcode", "--json", *confirm])
    report = json.loads(capsys.readouterr().out)
    assert code == 1 and report["status"] == "pass"  # the part is fine; the G-code request is not
    assert report["gcode_allowed"] is False and report["gcode_request"]["refused"] is True
    assert report["gcode_request"]["confirm_machine_match"] is bool(confirm)


def test_cli_list_processes(capsys) -> None:
    assert cli.main(["dfm", "--list-processes"]) == 0
    text = capsys.readouterr().out
    assert CNC in text and LPBF in text and "corner_radius_fail_mm = 0.5" in text and "BLOCKED" in text
    assert cli.main(["dfm", "--list-processes", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {p["id"] for p in data["processes"]} == {CNC, LPBF}


def test_cli_errors_exit_2(fake_facts, capsys, monkeypatch) -> None:
    assert cli.main(["dfm", "part.step", "--process", "sla_resin", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"
    assert cli.main(["dfm", "part.step", "--process", CNC, "--threshold", "nope"]) == 2
    assert "KEY=VALUE" in capsys.readouterr().err

    def missing(*_a, **_k):
        raise brep_facts.BrepFactsError("FreeCADCmd (FreeCAD 1.1) was not found")

    monkeypatch.setattr(brep_facts, "extract_brep_facts", missing)
    assert cli.main(["dfm", "part.step", "--process", CNC]) == 2
    assert "not found" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        cli.main(["dfm", "part.step"])
    assert exc.value.code == 2


def test_extract_rejects_bad_inputs_before_running_freecad(tmp_path: Path) -> None:
    with pytest.raises(brep_facts.BrepFactsError, match="not a STEP"):
        brep_facts.extract_brep_facts(tmp_path / "part.stl")
    with pytest.raises(brep_facts.BrepFactsError, match="no such file"):
        brep_facts.extract_brep_facts(tmp_path / "missing.step")
    step = tmp_path / "part.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    with pytest.raises(brep_facts.BrepFactsError, match="axis must be"):
        brep_facts.extract_brep_facts(step, axis="+w")


def test_extract_reports_missing_freecad(tmp_path: Path, monkeypatch) -> None:
    step = tmp_path / "part.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    monkeypatch.setattr("dana.plugins.freecad.engine.detect_freecadcmd", lambda *a, **k: None)
    with pytest.raises(brep_facts.BrepFactsError, match="tolercad doctor"):
        brep_facts.extract_brep_facts(step)
