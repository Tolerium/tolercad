"""``preview_svg`` (``tolercad batch --render``) on synthetic meshes, and the
batch wiring with B-rep extraction stubbed (no FreeCAD needed)."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from dana import cli
from dana.plugins.freecad import brep_facts
from dana.plugins.manufacturing import batch as B
from dana.plugins.manufacturing import preview_svg as P
from dana.plugins.manufacturing import process_dfm

SVG_NS = "{http://www.w3.org/2000/svg}"


def box_mesh(x: float, y: float, z: float, origin: tuple[float, float, float] = (0, 0, 0),
             inward: bool = False) -> tuple[list[float], list[int]]:
    """A box as 12 outward-wound triangles (or inward-wound with ``inward``)."""
    ox, oy, oz = origin
    v = [(ox + i * x, oy + j * y, oz + k * z) for i in (0, 1) for j in (0, 1) for k in (0, 1)]
    idx = lambda i, j, k: i * 4 + j * 2 + k  # noqa: E731
    quads = [  # each listed counter-clockwise seen from outside
        (idx(0, 0, 0), idx(0, 1, 0), idx(1, 1, 0), idx(1, 0, 0)),  # bottom (-z)
        (idx(0, 0, 1), idx(1, 0, 1), idx(1, 1, 1), idx(0, 1, 1)),  # top (+z)
        (idx(0, 0, 0), idx(1, 0, 0), idx(1, 0, 1), idx(0, 0, 1)),  # front (-y)
        (idx(0, 1, 0), idx(0, 1, 1), idx(1, 1, 1), idx(1, 1, 0)),  # back (+y)
        (idx(0, 0, 0), idx(0, 0, 1), idx(0, 1, 1), idx(0, 1, 0)),  # left (-x)
        (idx(1, 0, 0), idx(1, 1, 0), idx(1, 1, 1), idx(1, 0, 1)),  # right (+x)
    ]
    tris: list[int] = []
    for a, b, c, d in quads:
        for t in ((a, b, c), (a, c, d)):
            tris += list(reversed(t)) if inward else list(t)
    return [c for p in v for c in p], tris


def facts_for(vertices: list[float], triangles: list[int], size: tuple[float, float, float] = (40, 30, 10)
              ) -> dict[str, Any]:
    return {"freecad_version": "1.1.3", "axis_label": "+z", "deflection_mm": 0.02,
            "summary": {"bbox": [0, 0, 0, *size], "size_mm": list(size), "volume_mm3": size[0] * size[1] * size[2],
                        "area_mm2": 2.0 * (size[0] * size[1] + size[1] * size[2] + size[0] * size[2]),
                        "solids": 1, "shells": 1, "void_shells": 0, "faces": 6, "edges": 12, "valid": True,
                        "closed": True},
            "faces": [], "cylinders": [], "concave_edges": [], "plane_pair_min": None,
            "mesh": {"vertices": vertices, "triangles": triangles}}


def paths(svg: str) -> list[ET.Element]:
    return ET.fromstring(svg).findall(f".//{SVG_NS}path")


def d_of(path: ET.Element) -> str:
    return path.get("d") or ""


def test_box_preview_is_valid_svg_with_three_visible_faces() -> None:
    svg = P.render_svg(facts_for(*box_mesh(40, 30, 10)), "plate")
    root = ET.fromstring(svg)
    assert root.tag == f"{SVG_NS}svg" and root.get("viewBox") == "0 0 480 360"
    title = root.find(f"{SVG_NS}title")
    assert title is not None and title.text == "plate - 40 x 30 x 10 mm, isometric"
    # from (+X, -Y, +Z): top, front and right are visible (2 triangles each), each one shade
    found = paths(svg)
    assert sum(d_of(p).count("M") for p in found) == 6
    assert len({p.get("fill") for p in found}) == 3
    assert svg.isascii() and svg.endswith("</svg>\n")


def test_inward_winding_is_corrected_by_signed_volume() -> None:
    out = P.render_svg(facts_for(*box_mesh(40, 30, 10)), "plate")
    inward = P.render_svg(facts_for(*box_mesh(40, 30, 10, inward=True)), "plate")
    assert [p.get("fill") for p in paths(out)] == [p.get("fill") for p in paths(inward)]


def test_render_is_byte_deterministic_and_fits_the_canvas() -> None:
    facts = facts_for(*box_mesh(120, 70, 6), size=(120, 70, 6))
    first = P.render_svg(facts, "plate_large")
    assert first == P.render_svg(json.loads(json.dumps(facts)), "plate_large")
    coords = [float(c) for p in paths(first) for c in d_of(p).replace("M", " ").replace("L", " ")
              .replace("Z", " ").split()]
    xs, ys = coords[0::2], coords[1::2]
    assert P.MARGIN - 1 <= min(xs) and max(xs) <= P.WIDTH - P.MARGIN + 1
    assert P.MARGIN - 1 <= min(ys) and max(ys) <= P.HEIGHT - P.CAPTION_PX


def test_hidden_triangles_are_painted_first_not_on_top() -> None:
    """A front-facing triangle inside a closed box (where a blind hole's wall
    would be) is occluded: it goes to layer 0, painted before the box."""
    verts, tris = box_mesh(40, 30, 10)
    n = len(verts) // 3
    verts += [10.0, 5.0, 2.0, 30.0, 5.0, 2.0, 20.0, 5.0, 8.0]  # facing -Y, i.e. toward the viewer
    tris += [n, n + 1, n + 2]
    v = np.asarray(verts, dtype=float).reshape(-1, 3)
    tri = v[np.asarray(tris).reshape(-1, 3)]
    eye = P._unit(P._EYE)
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    unit_n = normals / np.linalg.norm(normals, axis=1)[:, None]
    front = unit_n @ eye > 0
    out_t, _n, layer = P._resolve_occlusion(tri, tri[front], unit_n[front], eye, lambda t: np.zeros(len(t)))
    inner = [i for i, t in enumerate(out_t) if np.allclose(t[:, 1], 5.0)]
    assert inner and all(layer[i] == 0 for i in inner)
    assert int((layer == 1).sum()) == 6  # top, front, right


def test_partly_hidden_large_triangle_is_bisected() -> None:
    tri = np.asarray([[[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0]]])
    out, normals = P._subdivide(tri, np.asarray([[0.0, 0.0, 1.0]]))
    assert out.shape == (2, 3, 3) and np.allclose(normals, [[0, 0, 1]] * 2)
    assert np.isclose(sum(0.5 * np.linalg.norm(np.cross(t[1] - t[0], t[2] - t[0])) for t in out), 50.0)
    for t in out:  # winding kept: still +Z
        assert np.cross(t[1] - t[0], t[2] - t[0])[2] > 0


def test_empty_mesh_still_writes_a_captioned_svg() -> None:
    svg = P.render_svg(facts_for([], []), "broken")
    assert "no mesh" in svg and paths(svg) == [] and ET.fromstring(svg) is not None


# --- batch --render ----------------------------------------------------------------------------


@pytest.fixture
def stub_brep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(B, "_require_freecad", lambda: "FreeCADCmd")
    monkeypatch.setattr(brep_facts, "extract_brep_facts",
                        lambda path, axis="+z", **_k: facts_for(*box_mesh(40, 30, 10)))
    monkeypatch.setattr(process_dfm, "evaluate_facts", lambda f, p, strict=False, **_k: {
        "process": p, "status": "pass", "counts": {"pass": 7, "warn": 0, "fail": 0}, "findings": [],
        "source": None, "engine": {}, "part_summary": {}})


@pytest.mark.usefixtures("stub_brep")
def test_batch_render_writes_hashed_svgs_linked_from_the_manifest(tmp_path: Path) -> None:
    steps = tmp_path / "cad"
    steps.mkdir()
    for name in ("bracket", "housing"):
        (steps / f"{name}.step").write_text(f"ISO-10303-21; {name}", encoding="utf-8")
    first = B.run_batch(tmp_path / "out1", step_dir=steps, process="cnc_3axis_aluminum", render=True)
    second = B.run_batch(tmp_path / "out2", step_dir=steps, process="cnc_3axis_aluminum", render=True)
    m = first.manifest
    assert first.exit_code == 0 and m["options"]["render"] is True
    for v in m["variants"]:
        svg = next(a for a in v["artifacts"] if a["kind"] == "svg")
        assert svg["path"] == f"variants/{v['variant_id']}/{v['variant_id']}.svg"
        data = (tmp_path / "out1" / svg["path"]).read_bytes()
        assert svg["sha256"] == hashlib.sha256(data).hexdigest() and data.startswith(b"<svg ")
        assert f"[{v['variant_id']}.svg]({svg['path']})" in first.markdown
    assert "| Variant | Preview | Parameters |" in first.markdown
    assert (tmp_path / "out1" / "manifest.json").read_bytes() == (tmp_path / "out2" / "manifest.json").read_bytes()
    assert first.markdown == second.markdown


@pytest.mark.usefixtures("stub_brep")
def test_batch_without_render_writes_no_svg_and_keeps_the_old_table(tmp_path: Path) -> None:
    (tmp_path / "a.step").write_text("ISO-10303-21;", encoding="utf-8")
    result = B.run_batch(tmp_path / "out", steps=[tmp_path / "a.step"], process="cnc_3axis_aluminum")
    assert result.manifest["options"]["render"] is False
    assert not list((tmp_path / "out").rglob("*.svg"))
    assert "| Variant | Parameters |" in result.markdown and "Preview" not in result.markdown


@pytest.mark.usefixtures("stub_brep")
def test_cli_batch_render_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "a.step").write_text("ISO-10303-21;", encoding="utf-8")
    code = cli.main(["batch", "--step", str(tmp_path / "a.step"), "--process", "cnc_3axis_aluminum",
                     "--out", str(tmp_path / "out"), "--render", "--json"])
    manifest = json.loads(capsys.readouterr().out)
    assert code == 0 and manifest["options"]["render"] is True
    assert {a["kind"] for a in manifest["variants"][0]["artifacts"]} == {"step", "dfm_report", "svg"}
