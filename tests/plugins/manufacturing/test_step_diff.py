"""Contract tests for ``tolercad diff`` / ``step_diff`` (no FreeCAD: B-rep
facts are synthetic; the real-FreeCAD tests are in test_step_diff_live.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dana import cli
from dana.plugins.freecad import brep_facts
from dana.plugins.manufacturing import process_dfm
from dana.plugins.manufacturing import step_diff as D

Z = [0.0, 0.0, 1.0]


def hole(x: float, y: float, z: float, diameter: float, depth: float, axis: list[float] = Z) -> dict[str, Any]:
    return {"radius": diameter / 2, "axial_length": depth, "axis": axis, "at": [x, y, z], "hole": True,
            "span_deg": 360.0}


def facts(size: tuple[float, float, float] = (80.0, 50.0, 5.0), *, volume: float = 19607.0, area: float = 9000.0,
          faces: int = 7, holes: list[dict[str, Any]] | None = None, fillets: int = 0) -> dict[str, Any]:
    cylinders = list(holes or [])
    cylinders += [{"radius": 3.0, "axial_length": 6.0, "axis": Z, "at": [5, 5, 7], "hole": False}] * fillets
    return {
        "freecad_version": "1.1.3",
        "axis_label": "+z",
        "source": "C:/secret/machine/path/part.step",
        "freecadcmd": "C:/Program Files/FreeCAD 1.1/bin/FreeCADCmd.exe",
        "summary": {"bbox": [0, 0, 0, *size], "size_mm": list(size), "volume_mm3": volume, "area_mm2": area,
                    "solids": 1, "shells": 1, "void_shells": 0, "faces": faces, "edges": 15, "valid": True,
                    "closed": True},
        "cylinders": cylinders,
    }


FILE_A = {"name": "old.step", "bytes": 100, "sha256": "a" * 64}
FILE_B = {"name": "new.step", "bytes": 101, "sha256": "b" * 64}


def finding(check: str, status: str, measured: float | None, threshold: dict[str, Any] | None,
            unit: str = "mm") -> dict[str, Any]:
    return {"check": check, "status": status, "measured": measured, "threshold": threshold, "unit": unit,
            "method": "exact_brep", "detail": f"{check} detail"}


def report(status: str, *findings: dict[str, Any]) -> dict[str, Any]:
    return {"process": "cnc_3axis_aluminum", "process_name": "3-axis CNC", "status": status,
            "findings": list(findings)}


BELOW = {"warn_below": 1.5, "fail_below": 0.8}
ABOVE = {"warn_above": 4.0, "fail_above": 8.0}


# --- geometry ------------------------------------------------------------------------------


def test_identical_facts_give_identical_and_zero_deltas() -> None:
    f = facts(holes=[hole(20, 25, 2.5, 10, 5)])
    r = D.diff_facts(f, f, old_file=FILE_A, new_file=FILE_A)
    assert r["identical"] is True and r["identical_files"] is True and r["status"] == "identical"
    assert r["geometry"]["changed"] == []
    assert all(m["delta"] == 0 and m["delta_pct"] == 0 for m in r["geometry"]["metrics"])
    assert r["holes"]["counts"] == {"unchanged": 1, "modified": 0, "added": 0, "removed": 0}
    assert r["dfm"] is None and r["regression"] is False and r["exit_code"] == 0
    assert r["llm_calls"] == 0 and r["network_calls"] == 0


def test_length_change_is_an_exact_x_delta_with_percent() -> None:
    r = D.diff_facts(facts((80, 50, 5)), facts((90, 50, 5)), old_file=FILE_A, new_file=FILE_B)
    x = next(m for m in r["geometry"]["metrics"] if m["metric"] == "bbox_x_mm")
    assert (x["old"], x["new"], x["delta"], x["delta_pct"], x["changed"]) == (80.0, 90.0, 10.0, 12.5, True)
    assert r["geometry"]["changed"] == ["bbox_x_mm"] and r["identical"] is False and r["exit_code"] == 0


def test_metric_keys_and_order() -> None:
    rows = D.compare_metrics(facts()["summary"], facts()["summary"], 0.01)
    assert [m["metric"] for m in rows] == ["bbox_x_mm", "bbox_y_mm", "bbox_z_mm", "volume_mm3", "area_mm2",
                                           "solids", "shells", "faces", "edges"]
    assert {k for m in rows for k in m} == {"metric", "label", "unit", "old", "new", "delta", "delta_pct", "changed"}


def test_sub_tolerance_noise_is_not_a_change() -> None:
    old = facts((80, 50, 5), volume=19607.0, area=9000.0)
    new = facts((80.004, 50, 5), volume=19607.5, area=9000.2)
    r = D.diff_facts(old, new, old_file=FILE_A, new_file=FILE_B)
    assert r["geometry"]["changed"] == [] and r["identical"] is True
    assert r["identical_files"] is False  # bytes differ, geometry does not


def test_count_change_is_always_a_change() -> None:
    r = D.diff_facts(facts(faces=7), facts(faces=8), old_file=FILE_A, new_file=FILE_B)
    assert r["geometry"]["changed"] == ["faces"]


def test_zero_old_value_has_no_percent() -> None:
    old, new = facts(), facts()
    old["summary"]["solids"], new["summary"]["solids"] = 0, 1
    row = next(m for m in D.compare_metrics(old["summary"], new["summary"], 0.01) if m["metric"] == "solids")
    assert row["delta"] == 1 and row["delta_pct"] is None


# --- holes ---------------------------------------------------------------------------------


def test_hole_diameter_change_is_modified_not_added_removed() -> None:
    m = D.match_holes([D.holes_of(facts(holes=[hole(20, 25, 2.5, 10, 5)]))[0]],
                      D.holes_of(facts(holes=[hole(20, 25, 2.5, 12, 5)])), 0.01)
    assert m["counts"] == {"unchanged": 0, "modified": 1, "added": 0, "removed": 0}
    mod = m["modified"][0]
    assert mod["changes"] == ["diameter"] and mod["diameter_delta_mm"] == 2.0
    assert (mod["old"]["diameter_mm"], mod["new"]["diameter_mm"]) == (10.0, 12.0)


def test_hole_depth_change_moves_its_midpoint_along_the_axis() -> None:
    m = D.match_holes(D.holes_of(facts(holes=[hole(20, 25, 2.5, 10, 5)])),
                      D.holes_of(facts(holes=[hole(20, 25, 3.0, 10, 6)])), 0.01)
    assert m["modified"][0]["changes"] == ["depth", "position"]
    assert m["modified"][0]["depth_delta_mm"] == 1.0 and m["modified"][0]["center_shift_mm"] == 0.5


def test_sideways_move_beyond_tolerance_is_removed_plus_added() -> None:
    m = D.match_holes(D.holes_of(facts(holes=[hole(20, 25, 2.5, 10, 5)])),
                      D.holes_of(facts(holes=[hole(20.02, 25, 2.5, 10, 5)])), 0.01)
    assert m["counts"] == {"unchanged": 0, "modified": 0, "added": 1, "removed": 1}
    assert D.match_holes(D.holes_of(facts(holes=[hole(20, 25, 2.5, 10, 5)])),
                         D.holes_of(facts(holes=[hole(20.005, 25, 2.5, 10, 5)])), 0.01)["counts"]["unchanged"] == 1


def test_non_parallel_axes_never_match() -> None:
    m = D.match_holes(D.holes_of(facts(holes=[hole(20, 25, 2.5, 10, 5)])),
                      D.holes_of(facts(holes=[hole(20, 25, 2.5, 10, 5, axis=[1.0, 0.0, 0.0])])), 0.01)
    assert m["counts"]["added"] == 1 and m["counts"]["removed"] == 1


def test_matching_pairs_each_hole_with_its_own_axis() -> None:
    old = D.holes_of(facts(holes=[hole(10, 10, 2.5, 5, 5), hole(30, 10, 2.5, 5, 5)]))
    new = D.holes_of(facts(holes=[hole(30, 10, 2.5, 6, 5), hole(10, 10, 2.5, 5, 5)]))
    m = D.match_holes(old, new, 0.01)
    assert m["counts"] == {"unchanged": 1, "modified": 1, "added": 0, "removed": 0}
    assert m["modified"][0]["old"]["center"] == [30.0, 10.0, 2.5]


def test_fillets_are_not_holes() -> None:
    assert D.holes_of(facts(holes=[hole(1, 1, 1, 2, 2)], fillets=3)) == [
        {"diameter_mm": 2.0, "depth_mm": 2.0, "axis": Z, "center": [1.0, 1.0, 1.0]}]


# --- DFM -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("old", "new", "expected"), [
    ("pass", "warn", D.REGRESSION), ("pass", "fail", D.REGRESSION), ("warn", "fail", D.REGRESSION),
    ("fail", "warn", D.IMPROVEMENT), ("fail", "pass", D.IMPROVEMENT), ("warn", "pass", D.IMPROVEMENT),
    ("pass", "pass", D.UNCHANGED), ("warn", "warn", D.UNCHANGED), ("fail", "fail", D.UNCHANGED),
])
def test_status_transitions(old: str, new: str, expected: str) -> None:
    kind, reason = D.classify_transition(finding("thin_walls", old, 1.0, BELOW), finding("thin_walls", new, 1.0, BELOW))
    assert kind == expected and reason == f"{old} -> {new}"


@pytest.mark.parametrize(("threshold", "unit", "old", "new", "expected"), [
    (BELOW, "mm", 0.7, 0.5, D.REGRESSION),  # thinner wall, still failing
    (BELOW, "mm", 0.5, 0.7, D.UNCHANGED),  # better but still failing
    (ABOVE, "depth:diameter", 9.0, 12.5, D.REGRESSION),  # deeper hole, still failing
    ({"warn_below_deg": 45, "fail_below_deg": 30}, "deg", 25.0, 20.0, D.REGRESSION),
    (None, "faces", 1, 3, D.REGRESSION),  # more unreachable faces
    (None, "solids", 2, 3, D.UNCHANGED),  # no severity direction
])
def test_worse_measured_value_on_a_failing_check_is_a_regression(threshold: Any, unit: str, old: float, new: float,
                                                                 expected: str) -> None:
    kind, _ = D.classify_transition(finding("x", "fail", old, threshold, unit), finding("x", "fail", new, threshold, unit))
    assert kind == expected


def test_worse_measured_value_while_only_warning_is_unchanged() -> None:
    kind, _ = D.classify_transition(finding("x", "warn", 1.4, BELOW), finding("x", "warn", 0.9, BELOW))
    assert kind == D.UNCHANGED


def test_failing_check_without_a_measurement_is_unchanged() -> None:
    assert D.classify_transition(finding("x", "fail", None, BELOW), finding("x", "fail", 0.5, BELOW))[0] == D.UNCHANGED


def test_compare_dfm_groups_checks() -> None:
    old = report("warn", finding("internal_corners", "pass", 3.0, BELOW), finding("thin_walls", "pass", 4.0, BELOW),
                 finding("hole_diameter", "warn", 1.2, BELOW))
    new = report("fail", finding("internal_corners", "fail", 0.0, BELOW), finding("thin_walls", "fail", 0.5, BELOW),
                 finding("hole_diameter", "pass", 5.0, BELOW))
    d = D.compare_dfm(old, new)
    assert d["regressions"] == ["internal_corners", "thin_walls"] and d["improvements"] == ["hole_diameter"]
    assert d["counts"] == {"regression": 2, "improvement": 1, "unchanged": 0}
    assert (d["old_status"], d["new_status"]) == ("warn", "fail")


@pytest.fixture
def fake_dfm(monkeypatch: pytest.MonkeyPatch) -> None:
    """evaluate_facts on synthetic facts: a part with fillets passes, one
    without fails internal_corners."""
    def evaluate(f: dict[str, Any], process: str, **_kw: Any) -> dict[str, Any]:
        good = any(not c.get("hole") for c in f["cylinders"])
        return report("pass" if good else "fail", finding("internal_corners", "pass" if good else "fail",
                                                          3.0 if good else 0.0, BELOW, "mm radius"))
    monkeypatch.setattr(process_dfm, "evaluate_facts", evaluate)


@pytest.mark.usefixtures("fake_dfm")
@pytest.mark.parametrize(("fail_on_regression", "exit_code"), [(False, 0), (True, 1)])
def test_regression_exit_code_only_under_fail_on_regression(fail_on_regression: bool, exit_code: int) -> None:
    r = D.diff_facts(facts(fillets=4), facts(), old_file=FILE_A, new_file=FILE_B, process="cnc_3axis_aluminum",
                     fail_on_regression=fail_on_regression)
    assert r["regression"] is True and r["dfm"]["regressions"] == ["internal_corners"]
    assert r["exit_code"] == exit_code


@pytest.mark.usefixtures("fake_dfm")
def test_improvement_never_fails() -> None:
    r = D.diff_facts(facts(), facts(fillets=4), old_file=FILE_A, new_file=FILE_B, process="cnc_3axis_aluminum",
                     fail_on_regression=True)
    assert r["regression"] is False and r["dfm"]["improvements"] == ["internal_corners"] and r["exit_code"] == 0


# --- formats -------------------------------------------------------------------------------


@pytest.mark.usefixtures("fake_dfm")
def test_report_schema_and_no_machine_paths() -> None:
    r = D.diff_facts(facts(holes=[hole(20, 25, 2.5, 10, 5)], fillets=4), facts((90, 50, 5), holes=[hole(20, 25, 2.5, 12, 5)]),
                     old_file=FILE_A, new_file=FILE_B, process="cnc_3axis_aluminum")
    assert set(r) == {"schema_version", "tool", "llm_calls", "network_calls", "engine", "axis", "frame", "tol_mm",
                      "old", "new", "identical_files", "identical", "status", "geometry", "holes", "dfm",
                      "regression", "fail_on_regression", "exit_code"}
    assert r["engine"] == {"name": "FreeCADCmd", "version": "1.1.3"}
    text = json.dumps(r) + D.format_text(r) + D.format_markdown(r)
    assert "secret" not in text and "Program Files" not in text and "FreeCADCmd.exe" not in text


@pytest.mark.usefixtures("fake_dfm")
def test_markdown_is_github_ready() -> None:
    r = D.diff_facts(facts(holes=[hole(20, 25, 2.5, 10, 5)], fillets=4), facts((90, 50, 5), holes=[hole(20, 25, 2.5, 12, 5)]),
                     old_file=FILE_A, new_file={**FILE_B, "name": "new|part.step"}, process="cnc_3axis_aluminum",
                     fail_on_regression=True)
    md = D.format_markdown(r)
    assert md.startswith("## TolerCAD STEP diff: `old.step` -> `new\\|part.step`\n")
    assert "**Result: CHANGED, DFM cnc_3axis_aluminum: 1 regression(s), 0 improvement(s) -> exit 1**" in md
    assert "| **Bounding box X (mm)** | 80 | 90 | **+10** | **+12.5%** |" in md
    assert "| modified: diameter | (20, 25, 2.5) | (0, 0, 1) | 10 -> 12 | 5 |" in md
    assert "| `internal_corners` | pass | fail | 3 mm radius | 0 mm radius | **REGRESSION** |" in md
    assert md.isascii() and md.endswith("\n") and "\n\n\n" not in md


def test_text_format_headline() -> None:
    r = D.diff_facts(facts(), facts(), old_file=FILE_A, new_file=FILE_A)
    text = D.format_text(r)
    assert text.splitlines()[-1] == "Result: IDENTICAL -> exit 0" and "(byte-identical)" in text and text.isascii()


@pytest.mark.parametrize(("value", "signed", "expected"), [
    (10.0, True, "+10"), (-2.5, True, "-2.5"), (0.0, True, "0"), (-0.00001, False, "0"), (11007.81424, False, "11007.8142"),
    (3, True, "+3"), (None, False, "-"),
])
def test_number_format(value: Any, signed: bool, expected: str) -> None:
    assert D._n(value, signed=signed) == expected


# --- CLI -----------------------------------------------------------------------------------


@pytest.fixture
def parts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """STEP placeholders whose B-rep facts come from FAKE (keyed by stem)."""
    fake = {
        "plate80": facts((80, 50, 5), holes=[hole(20, 25, 2.5, 10, 5)], fillets=4),
        "plate90": facts((90, 50, 5), holes=[hole(20, 25, 2.5, 12, 5)], fillets=4),
        "sharp": facts((80, 50, 5)),
    }
    calls: list[tuple[str, str]] = []

    def extract(path: Any, *, axis: str = "+z", **_kw: Any) -> dict[str, Any]:
        calls.append((Path(path).name, axis))
        return json.loads(json.dumps({**fake[Path(path).stem], "axis_label": axis}))

    monkeypatch.setattr(brep_facts, "extract_brep_facts", extract)
    out = {}
    for stem in fake:
        p = tmp_path / f"{stem}.step"
        p.write_text(f"ISO-10303-21; {stem}", encoding="utf-8")
        out[stem] = p
    out["calls"] = calls  # type: ignore[assignment]
    return out


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_cli_json_is_deterministic_and_path_free(parts: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    first = run(capsys, "diff", str(parts["plate80"]), str(parts["plate90"]), "--format", "json")
    second = run(capsys, "diff", str(parts["plate80"]), str(parts["plate90"]), "--format", "json")
    assert first == second and first[0] == 0
    data = json.loads(first[1])
    assert data["holes"]["modified"][0]["changes"] == ["diameter"] and data["dfm"] is None
    assert str(parts["plate80"].parent) not in first[1] and data["old"]["name"] == "plate80.step"


def test_cli_each_file_is_read_once(parts: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "diff", str(parts["plate80"]), str(parts["sharp"]), "--process", "cnc_3axis_aluminum", "--axis", "-z")
    assert parts["calls"] == [("plate80.step", "-z"), ("sharp.step", "-z")]  # type: ignore[comparison-overlap]


def test_cli_real_dfm_regression_exits_1(parts: dict[str, Path], capsys: pytest.CaptureFixture[str],
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process_dfm, "evaluate_facts", lambda f, p, **_k: report(
        "pass" if f["cylinders"] and any(not c["hole"] for c in f["cylinders"]) else "fail",
        finding("internal_corners", "pass" if any(not c["hole"] for c in f["cylinders"]) else "fail", 0.0, BELOW)))
    code, out, _ = run(capsys, "diff", str(parts["plate80"]), str(parts["sharp"]), "--process", "cnc_3axis_aluminum",
                       "--fail-on-regression", "--format", "markdown")
    assert code == 1 and "**REGRESSION**" in out
    code, _, _ = run(capsys, "diff", str(parts["plate80"]), str(parts["sharp"]), "--process", "cnc_3axis_aluminum")
    assert code == 0  # reported, not failed, without --fail-on-regression


def test_cli_text_is_default(parts: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "diff", str(parts["plate80"]), str(parts["plate80"]))
    assert code == 0 and out.startswith("TolerCAD STEP diff") and "Result: IDENTICAL -> exit 0" in out


@pytest.mark.parametrize("case", ["missing", "not_step", "bad_process", "bad_tol", "bad_axis", "regression_no_process"])
def test_cli_invalid_input_exits_2(parts: dict[str, Path], capsys: pytest.CaptureFixture[str], tmp_path: Path,
                                   case: str) -> None:
    a, b = str(parts["plate80"]), str(parts["plate90"])
    txt = tmp_path / "part.stl"
    txt.write_text("solid", encoding="utf-8")
    argv = {
        "missing": [a, str(tmp_path / "nope.step")],
        "not_step": [a, str(txt)],
        "bad_process": [a, b, "--process", "fff_magic"],
        "bad_tol": [a, b, "--tol-mm", "0"],
        "bad_axis": [a, b, "--axis", "+w"],
        "regression_no_process": [a, b, "--fail-on-regression"],
    }[case]
    code, out, err = run(capsys, "diff", *argv, "--format", "json")
    data = json.loads(out)
    assert code == 2 and data["status"] == "error" and data["exit_code"] == 2 and data["llm_calls"] == 0
    assert parts["calls"] == []  # rejected before FreeCAD is started
    code, out, err = run(capsys, "diff", *argv)
    assert code == 2 and out == "" and err.startswith("tolercad diff: error: ")


def test_cli_missing_freecad_exits_2_without_mock_fallback(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    from dana.plugins.freecad import engine

    monkeypatch.setattr(engine, "detect_freecadcmd", lambda: None)
    for name in ("a.step", "b.step"):
        (tmp_path / name).write_text("ISO-10303-21;", encoding="utf-8")
    code, out, _ = run(capsys, "diff", str(tmp_path / "a.step"), str(tmp_path / "b.step"), "--format", "json")
    assert code == 2 and "FreeCADCmd" in json.loads(out)["error"]
