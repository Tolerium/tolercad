"""Contract tests for ``tolercad render`` / ``step_render`` (FreeCAD stubbed:
the HLR projection and B-rep facts are synthetic; real-FreeCAD tests are in
test_step_render_live.py)."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from dana import cli
from dana.plugins.freecad import brep_facts
from dana.plugins.manufacturing import preview_svg as P
from dana.plugins.manufacturing import process_dfm
from dana.plugins.manufacturing import step_render as R

NS = "{http://www.w3.org/2000/svg}"


def rect(x0: float, y0: float, x1: float, y1: float) -> list[float]:
    return [x0, y0, x1, y0, x1, y1, x0, y1, x0, y0]


def projection(size: tuple[float, float, float] = (60.0, 40.0, 20.0)) -> dict[str, Any]:
    """What FreeCAD returns for a plain box: each view's outline (iso as a
    rough hexagon), a hidden line in the orthographic views."""
    x, y, z = size
    views = {
        "front": {"visible": [rect(0, 0, x, z)], "smooth": [], "hidden": [[0, z / 2, x, z / 2]]},
        "top": {"visible": [rect(0, 0, x, y)], "smooth": [], "hidden": [[0, y / 2, x, y / 2]]},
        "right": {"visible": [rect(0, 0, y, z)], "smooth": [], "hidden": [[0, z / 2, y, z / 2]]},
        "iso": {"visible": [[0, 0, 30, -15, 60, 0, 60, 30, 30, 45, 0, 30, 0, 0]], "smooth": [[30, 0, 30, 30]],
                "hidden": []},
    }
    return {"ok": True, "freecad_version": "1.1.3", "views": views}


def facts(size: tuple[float, float, float] = (60.0, 40.0, 20.0)) -> dict[str, Any]:
    return {"freecad_version": "1.1.3", "axis_label": "+z",
            "summary": {"bbox": [0, 0, 0, *size], "size_mm": list(size), "volume_mm3": 41158.0354, "area_mm2": 1.0,
                        "solids": 1, "shells": 1, "void_shells": 0, "faces": 18, "edges": 39, "valid": True,
                        "closed": True},
            "faces": [], "cylinders": [], "concave_edges": [], "plane_pair_min": None,
            "mesh": {"vertices": [], "triangles": []}}


def finding(check: str, status: str, locations: list[list[float]], measured: float | None = 0.5,
            count: int | None = None) -> dict[str, Any]:
    return {"check": check, "status": status, "method": "exact_brep", "measured": measured, "unit": "mm",
            "count": count, "locations": [{"at": at} for at in locations], "detail": "", "threshold": None}


REPORT = {"process": "cnc_3axis_aluminum", "status": "fail", "counts": {"pass": 3, "warn": 1, "fail": 2},
          "findings": [finding("solid_integrity", "pass", []),
                       finding("internal_corners", "fail", [[5, 5, 12], [25, 5, 12], [5, 25, 12], [25, 25, 12]],
                               measured=0.0, count=8),
                       finding("hole_diameter", "warn", [[40, 10, 12.5]], measured=1.2),
                       finding("tool_access_3axis", "fail", [], measured=None)]}


def dfm_block() -> dict[str, Any]:
    pins, legend = R.dfm_pins(REPORT)
    return {"process": "cnc_3axis_aluminum", "status": "fail", "counts": REPORT["counts"], "pins": pins,
            "legend": legend}


# --- projection math -----------------------------------------------------------------------


@pytest.mark.parametrize("view", ["front", "top", "right", "iso"])
def test_view_bases_are_right_handed_orthonormal(view: str) -> None:
    r, u, t = R.view_basis(view)
    dot = lambda a, b: sum(x * y for x, y in zip(a, b, strict=True))  # noqa: E731
    assert math.isclose(dot(r, r), 1) and math.isclose(dot(u, u), 1) and math.isclose(dot(t, t), 1)
    assert abs(dot(r, u)) < 1e-12 and abs(dot(r, t)) < 1e-12 and abs(dot(u, t)) < 1e-12
    cross = (r[1] * u[2] - r[2] * u[1], r[2] * u[0] - r[0] * u[2], r[0] * u[1] - r[1] * u[0])
    assert all(math.isclose(a, b, abs_tol=1e-12) for a, b in zip(cross, t, strict=True))  # right x up = toward viewer


@pytest.mark.parametrize(("view", "expected"), [
    ("front", (60.0, 20.0)),  # X right, Z up (seen from -Y)
    ("top", (60.0, 40.0)),  # X right, Y up (seen from +Z)
    ("right", (40.0, 20.0)),  # Y right, Z up (seen from +X)
])
def test_ortho_projection_of_the_far_corner(view: str, expected: tuple[float, float]) -> None:
    assert R.project_point([60.0, 40.0, 20.0], view) == pytest.approx(expected)


def test_iso_projection_matches_the_shaded_renderer() -> None:
    right, up, toward = P.iso_basis()
    assert toward == pytest.approx((1 / math.sqrt(3), -1 / math.sqrt(3), 1 / math.sqrt(3)))
    assert R.project_point([1.0, 0.0, 0.0], "iso") == pytest.approx((1 / math.sqrt(2), -1 / math.sqrt(6)))
    assert R.project_point([0.0, 0.0, 1.0], "iso") == pytest.approx((0.0, math.sqrt(2 / 3)))


# --- pins and legend -----------------------------------------------------------------------


def test_dfm_pins_number_flagged_locations_and_cap_per_finding() -> None:
    pins, legend = R.dfm_pins(REPORT)
    assert [(p["number"], p["check"], p["status"]) for p in pins] == [
        (1, "internal_corners", "fail"), (2, "internal_corners", "fail"), (3, "internal_corners", "fail"),
        (4, "hole_diameter", "warn")]
    assert pins[3]["at"] == [40.0, 10.0, 12.5]
    assert [r["check"] for r in legend] == ["internal_corners", "hole_diameter", "tool_access_3axis"]
    assert [R.legend_text(r) for r in legend] == [
        "[1,2,3] FAIL internal_corners: 0 mm (8 found, 3 pinned) (exact_brep)",
        "[4] WARN hole_diameter: 1.2 mm (exact_brep)",
        "[-] FAIL tool_access_3axis: not measured (exact_brep)"]


def test_clip_text() -> None:
    assert R.clip_text("abc", 5) == "abc" and R.clip_text("abcdefgh", 6) == "abc..."


# --- blueprint sheet -----------------------------------------------------------------------


def sheet(theme_name: str = "dark", views: tuple[str, ...] = R.VIEW_SETS["quad"], dfm: dict[str, Any] | None = None,
          name: str = "part.step") -> str:
    return R.blueprint_svg(projection(), facts(), name=name, views=views, palette=P.theme(theme_name), dfm=dfm)


def coords(d: str) -> list[tuple[float, float]]:
    nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", d)]
    return list(zip(nums[0::2], nums[1::2], strict=True))


def test_quad_sheet_is_valid_svg_with_four_labelled_panels() -> None:
    svg = sheet(dfm=dfm_block())
    root = ET.fromstring(svg)
    texts = [t.text for t in root.iter(f"{NS}text")]
    assert [t for t in texts if t in ("TOP", "ISOMETRIC", "FRONT", "RIGHT")] == ["TOP", "ISOMETRIC", "FRONT", "RIGHT"]
    assert "part.step" in texts and "60 x 40 x 20 mm | volume 41158 mm^3 | 1 solid, 1 shell, 18 faces" in texts
    assert "DFM cnc_3axis_aluminum: FAIL (2 fail, 1 warn, 3 pass)" in texts
    dashed = [p for p in root.iter(f"{NS}path") if p.get("stroke-dasharray")]
    assert len(dashed) == 3  # hidden edges on the three orthographic views, none on the isometric
    assert svg.isascii() and svg.endswith("</svg>\n") and "\n\n" not in svg


def test_sheet_is_byte_deterministic() -> None:
    assert sheet(dfm=dfm_block()) == sheet(dfm=dfm_block())


def test_orthographic_views_share_one_scale_and_iso_has_its_own() -> None:
    root = ET.fromstring(sheet())
    visible = [p for p in root.iter(f"{NS}path") if p.get("stroke-width") == "1.4" and not p.get("d", "").count("M") > 3]
    widths = []
    for p in visible[:4]:  # panel order: top, iso, front, right
        pts = coords(p.get("d") or "")
        widths.append(max(x for x, _ in pts) - min(x for x, _ in pts))
    top_w, _iso_w, front_w, right_w = widths
    assert top_w == pytest.approx(front_w, abs=0.02)  # both 60 mm wide
    assert right_w == pytest.approx(front_w * 40 / 60, abs=0.02)  # 40 mm at the same scale


def test_drawings_and_pins_stay_inside_their_panels() -> None:
    root = ET.fromstring(sheet(dfm=dfm_block()))
    panels = [(float(r.get("x") or 0), float(r.get("y") or 0), float(r.get("width") or 0), float(r.get("height") or 0))
              for r in root.iter(f"{NS}rect") if r.get("rx")][:4]
    assert len(panels) == 4
    for i, (x1, y1, w1, h1) in enumerate(panels):
        for x2, y2, w2, h2 in panels[i + 1:]:
            assert x1 + w1 <= x2 or x2 + w2 <= x1 or y1 + h1 <= y2 or y2 + h2 <= y1  # panels do not overlap
    drawing = [p for p in root.iter(f"{NS}path") if p.get("fill") == "none"][:-1]  # the last is the scale bar
    for p in drawing:
        pts = coords(p.get("d") or "")
        assert any(all(x <= px <= x + w and y + 30 <= py <= y + h for px, py in pts) for x, y, w, h in panels)
    circles = [el for el in root.iter(f"{NS}circle") if el.get("r") == "8"]
    assert len(circles) == 4 * 4  # 4 pins in each of the 4 views
    for el in circles:
        cx, cy = float(el.get("cx") or 0), float(el.get("cy") or 0)
        assert any(x <= cx <= x + w and y <= cy <= y + h for x, y, w, h in panels)


def test_pin_lands_on_the_projected_corner() -> None:
    corner = {"process": "cnc_3axis_aluminum", "status": "warn", "counts": {"pass": 0, "warn": 1, "fail": 0},
              "pins": [{"number": 1, "status": "warn", "check": "x", "at": [60.0, 40.0, 20.0]}], "legend": []}
    root = ET.fromstring(sheet(views=("front",), dfm=corner))
    outline = next(p for p in root.iter(f"{NS}path") if p.get("stroke-width") == "1.4")
    pts = coords(outline.get("d") or "")
    pin = next(c for c in root.iter(f"{NS}circle") if c.get("r") == "8")
    # (x=60, z=20) is the front outline's top-right corner
    assert float(pin.get("cx") or 0) == pytest.approx(max(x for x, _ in pts), abs=0.1)
    assert float(pin.get("cy") or 0) == pytest.approx(min(y for _, y in pts), abs=0.1)


@pytest.mark.parametrize("theme_name", ["dark", "light"])
def test_theme_tokens_drive_the_colours(theme_name: str) -> None:
    palette = P.theme(theme_name)
    root = ET.fromstring(sheet(theme_name, dfm=dfm_block()))
    assert next(root.iter(f"{NS}rect")).get("fill") == palette["background"]
    fills = {c.get("fill") for c in root.iter(f"{NS}circle")}
    assert {palette["fail"], palette["warn"]} <= fills
    assert any(t.get("fill") == palette["label"] and t.text == "FRONT" for t in root.iter(f"{NS}text"))


def test_themes_are_distinct_and_light_keeps_the_batch_palette() -> None:
    assert P.THEMES["light"]["background"] == "#ffffff" and P.THEMES["light"]["shade_rgb"] == (70, 120, 180)
    assert P.THEMES["dark"]["background"] != P.THEMES["light"]["background"]
    assert set(P.THEMES["dark"]) == set(P.THEMES["light"])
    with pytest.raises(ValueError, match="theme must be one of"):
        P.theme("neon")


def test_names_are_escaped_and_single_view_scale_bar_names_its_view() -> None:
    svg = sheet(views=("front",), name="a&b<c>.step")
    root = ET.fromstring(svg)
    texts = [t.text or "" for t in root.iter(f"{NS}text")]
    assert "a&b<c>.step" in texts and any(t.endswith("mm (Front)") for t in texts)


# --- API and CLI ---------------------------------------------------------------------------


@pytest.fixture
def stubbed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    calls: dict[str, Any] = {"facts": [], "project": []}

    def extract(path: Any, *, axis: str = "+z", **_k: Any) -> dict[str, Any]:
        calls["facts"].append((Path(path).name, axis))
        return facts()

    def project(path: Any, views: tuple[str, ...], *, axis: str = "+z", **_k: Any) -> dict[str, Any]:
        calls["project"].append((Path(path).name, views, axis))
        return projection()

    monkeypatch.setattr(brep_facts, "extract_brep_facts", extract)
    monkeypatch.setattr(R, "project_views", project)
    monkeypatch.setattr(process_dfm, "evaluate_facts", lambda f, p, **_k: {**REPORT, "process": p})
    step = tmp_path / "part.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    calls["step"] = step
    return calls


def test_api_writes_svg_and_reports(stubbed: dict[str, Any], tmp_path: Path) -> None:
    out = tmp_path / "sub" / "part.svg"
    result = R.render_step_svg(stubbed["step"], out, process="cnc_3axis_aluminum", theme="light")
    assert out.read_text(encoding="utf-8") == result["svg"] and result["path"] == str(out)
    assert (result["style"], result["views"], result["theme"], result["exit_code"]) == ("blueprint", "quad", "light", 0)
    assert result["dfm"]["status"] == "fail" and len(result["dfm"]["pins"]) == 4 and result["llm_calls"] == 0
    assert stubbed["project"] == [("part.step", ("top", "iso", "front", "right"), "+z")]
    assert str(tmp_path) not in result["svg"]


def test_shaded_style_reuses_the_preview_with_pins_and_legend(stubbed: dict[str, Any], tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_render(f: dict[str, Any], title: str, **kw: Any) -> str:
        seen.update(kw, title=title)
        return "<svg/>\n"

    monkeypatch.setattr(P, "render_svg", fake_render)
    result = R.render_step_svg(stubbed["step"], tmp_path / "s.svg", style="shaded", process="cnc_3axis_aluminum")
    assert result["views"] == "iso" and stubbed["project"] == []  # no HLR run for the shaded style
    assert seen["title"] == "part" and seen["theme_name"] == "dark" and len(seen["pins"]) == 4
    assert seen["legend"][0].startswith("[1,2,3] FAIL internal_corners")


def test_cli_render_exit_codes(stubbed: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    step = str(stubbed["step"])
    assert cli.main(["render", step, "--out", str(tmp_path / "a.svg")]) == 0
    assert "wrote" in capsys.readouterr().out
    assert cli.main(["render", step, "--out", str(tmp_path / "b.svg"), "--process", "cnc_3axis_aluminum"]) == 0
    out = capsys.readouterr().out
    assert "DFM cnc_3axis_aluminum: FAIL, 4 pin(s)) -> exit 0" in out  # a failing part still renders: exit 0
    assert cli.main(["render", step, "--out", str(tmp_path / "c.svg"), "--process", "cnc_3axis_aluminum",
                     "--fail-on-dfm"]) == 1
    assert (tmp_path / "c.svg").is_file()  # written before failing
    capsys.readouterr()
    assert cli.main(["render", step, "--out", str(tmp_path / "d.svg"), "--axis", "-z"]) == 0
    assert stubbed["facts"][-1] == ("part.step", "-z")


@pytest.mark.parametrize(("extra", "message"), [
    (["--style", "shaded", "--views", "quad"], "isometric view only"),
    (["--fail-on-dfm"], "--fail-on-dfm needs --process"),
    (["--process", "fff_magic"], "unknown process"),
    (["--axis", "+w"], "axis must be one of"),
])
def test_cli_render_invalid_options_exit_2(stubbed: dict[str, Any], tmp_path: Path,
                                           capsys: pytest.CaptureFixture[str], extra: list[str], message: str) -> None:
    code = cli.main(["render", str(stubbed["step"]), "--out", str(tmp_path / "x.svg"), *extra])
    assert code == 2 and message in capsys.readouterr().err and not (tmp_path / "x.svg").exists()
    assert stubbed["facts"] == []  # rejected before FreeCAD runs


def test_cli_render_bad_paths_exit_2(stubbed: dict[str, Any], tmp_path: Path,
                                     capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["render", str(tmp_path / "nope.step"), "--out", str(tmp_path / "x.svg")]) == 2
    assert cli.main(["render", str(stubbed["step"]), "--out", str(tmp_path / "x.png")]) == 2
    (tmp_path / "m.stl").write_text("solid", encoding="utf-8")
    assert cli.main(["render", str(tmp_path / "m.stl"), "--out", str(tmp_path / "x.svg")]) == 2
    err = capsys.readouterr().err
    assert "no such file: nope.step" in err and "must be an .svg" in err and "not a STEP file" in err


def test_cli_render_without_freecad_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    from dana.plugins.freecad import engine

    monkeypatch.setattr(engine, "detect_freecadcmd", lambda: None)
    (tmp_path / "a.step").write_text("ISO-10303-21;", encoding="utf-8")
    assert cli.main(["render", str(tmp_path / "a.step"), "--out", str(tmp_path / "a.svg")]) == 2
    assert "FreeCADCmd" in capsys.readouterr().err and not (tmp_path / "a.svg").exists()
