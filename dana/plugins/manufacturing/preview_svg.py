"""Deterministic isometric SVG preview of a part (``tolercad batch --render``).

``render_svg(facts, title)`` draws the triangle mesh that
``brep_facts.extract_brep_facts`` already returns (FreeCAD's tessellation of
the exact B-rep, in the analysis frame) as a flat-shaded isometric view:
back faces culled, one fixed light, triangles painted far to near, with
triangles that ray tests (``process_dfm.first_hits``) find hidden painted
first and large partly hidden ones bisected so painter's ordering holds. No
FreeCAD call, no matplotlib, no timestamps or random ids: the same mesh
always gives the same bytes. It is a visual preview for a PR, not a drawing:
it has no hidden lines or dimensions, and a few-pixel misdraw is possible at
occlusion boundaries.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

WIDTH, HEIGHT, MARGIN = 480, 360, 18
CAPTION_PX = 22
_EYE = (1.0, -1.0, 1.0)  # looking from front-right-top (+X, -Y, +Z)
_LIGHT = (0.35, -0.6, 1.0)
_BASE_RGB = (70, 120, 180)
_SHADES = 48  # quantized shade levels, so neighbouring triangles share one <path>
_MIN_AREA_PX2 = 0.01
_SPLIT_PX = 8.0  # partly hidden triangles are split until no edge is longer than this on screen
_MAX_SPLITS = 12


def _unit(v: Any) -> Any:
    import numpy as np

    v = np.asarray(v, dtype=float)
    return v / np.linalg.norm(v)


def _fmt(value: float) -> str:
    text = f"{value:.1f}"
    return "0" if text in ("-0.0", "0.0") else text.removesuffix(".0")


def _visible_samples(all_tri: Any, tri: Any, unit_n: Any, eye: Any) -> Any:
    """How many of 4 points per triangle (centroid and 3 points inset 90 %
    toward the corners) see the eye unobstructed."""
    import numpy as np

    from dana.plugins.manufacturing.process_dfm import first_hits

    centroid = tri.mean(axis=1)
    count = np.zeros(len(tri), dtype=int)
    for p in [centroid] + [centroid + 0.9 * (tri[:, k] - centroid) for k in range(3)]:
        hits = first_hits(all_tri, p + unit_n * 1e-4, np.tile(eye, (len(tri), 1)), t_min=1e-3)
        count += ~np.isfinite(hits)
    return count


def _subdivide(tri: Any, unit_n: Any) -> tuple[Any, Any]:
    """Bisect each triangle across its longest edge (in 3D): two children
    with the parent's winding."""
    import numpy as np

    lengths = np.stack([np.linalg.norm(tri[:, (k + 1) % 3] - tri[:, k], axis=1) for k in range(3)], axis=1)
    k = np.argmax(lengths, axis=1)  # edge k runs from corner k to corner k+1
    idx = np.arange(len(tri))
    p, q, r = tri[idx, k], tri[idx, (k + 1) % 3], tri[idx, (k + 2) % 3]
    m = (p + q) / 2
    return (np.concatenate([np.stack((p, m, r), axis=1), np.stack((m, q, r), axis=1)]),
            np.concatenate([unit_n, unit_n]))


def _resolve_occlusion(all_tri: Any, tri: Any, unit_n: Any, eye: Any,
                       edge_px: Any) -> tuple[Any, Any, Any]:
    """(triangles, normals, layer): painter's ordering alone misdraws a large
    near triangle against small far ones (a blind hole's wall showing through
    a face). A front-facing triangle seen from none of its sample points goes
    to layer 0, painted before everything else, so a truly hidden one is
    covered and a partly visible one still fills its gap; one seen from all of
    them, or a small one (``_SPLIT_PX`` on screen) seen from some, goes to
    layer 1; a large partly hidden one is bisected and tested again. Without
    ray tests (a mesh too dense for the budget) everything is layer 1."""
    import numpy as np

    from dana.plugins.manufacturing.process_dfm import MAX_RAY_TESTS

    out_t, out_n, out_l = [], [], []

    def emit(t: Any, n: Any, layer: int) -> None:
        out_t.append(t)
        out_n.append(n)
        out_l.append(np.full(len(t), layer, dtype=int))

    for level in range(_MAX_SPLITS + 1):
        if len(tri) == 0:
            break
        if len(tri) * 4 * len(all_tri) > MAX_RAY_TESTS or level == _MAX_SPLITS:
            emit(tri, unit_n, 1)
            break
        seen = _visible_samples(all_tri, tri, unit_n, eye)
        big = edge_px(tri) > _SPLIT_PX
        back = seen == 0
        front = (seen == 4) | (~big & (seen > 0))
        emit(tri[back], unit_n[back], 0)
        emit(tri[front], unit_n[front], 1)
        split = ~back & ~front
        tri, unit_n = _subdivide(tri[split], unit_n[split])
    if not out_t:
        return tri, unit_n, np.ones(len(tri), dtype=int)
    return np.concatenate(out_t), np.concatenate(out_n), np.concatenate(out_l)


def render_svg(facts: dict[str, Any], title: str) -> str:
    """The SVG document for ``facts['mesh']``, captioned with ``title`` and
    the part's bounding-box size."""
    import numpy as np

    mesh = facts.get("mesh") or {}
    verts = np.asarray(mesh.get("vertices") or [], dtype=float).reshape(-1, 3)
    tris = np.asarray(mesh.get("triangles") or [], dtype=int).reshape(-1, 3)
    size = (facts.get("summary") or {}).get("size_mm") or []
    caption = title + (" - " + " x ".join(f"{float(s):g}" for s in size) + " mm" if size else "") + ", isometric"
    head = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}">',
        f"<title>{escape(caption)}</title>",
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="#ffffff"/>',
    ]
    tail = [
        f'<text x="{WIDTH // 2}" y="{HEIGHT - 7}" font-family="sans-serif" font-size="12" fill="#333333" '
        f'text-anchor="middle">{escape(caption)}</text>',
        "</svg>",
        "",
    ]
    if len(tris) == 0:
        return "\n".join(head + [f'<text x="{WIDTH // 2}" y="{HEIGHT // 2}" font-family="sans-serif" font-size="12" '
                                 'text-anchor="middle">no mesh</text>'] + tail)
    tri = verts[tris]  # (n, 3, 3)
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    # Outward winding: flip everything if the mesh's signed volume is negative.
    if float(np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum()) < 0:
        normals = -normals
    lengths = np.linalg.norm(normals, axis=1)
    keep = lengths > 1e-12
    eye = _unit(_EYE)
    right = _unit(np.cross([0.0, 0.0, 1.0], eye))
    up = np.cross(eye, right)
    unit_n = np.zeros_like(normals)
    unit_n[keep] = normals[keep] / lengths[keep, None]
    visible = keep & (unit_n @ eye > 1e-9)
    all_tri = verts[tris]
    tri, unit_n = tri[visible], unit_n[visible]
    all_x, all_y = verts @ right, -(verts @ up)
    x0, x1, y0, y1 = all_x.min(), all_x.max(), all_y.min(), all_y.max()
    span = max(x1 - x0, y1 - y0, 1e-9)
    scale = min((WIDTH - 2 * MARGIN) / max(x1 - x0, span * 1e-3),
                (HEIGHT - 2 * MARGIN - CAPTION_PX) / max(y1 - y0, span * 1e-3))
    ox = (WIDTH - (x1 - x0) * scale) / 2 - x0 * scale
    oy = (HEIGHT - CAPTION_PX - (y1 - y0) * scale) / 2 - y0 * scale

    def edge_px(t: Any) -> Any:
        sxy = np.stack([t @ right, t @ up], axis=-1) * scale
        return np.max(np.linalg.norm(sxy - np.roll(sxy, 1, axis=1), axis=-1), axis=1)

    tri, unit_n, layer = _resolve_occlusion(all_tri, tri, unit_n, eye, edge_px)
    sx = tri @ right
    sy = -(tri @ up)
    depth = (tri @ eye).mean(axis=1)
    px, py = sx * scale + ox, sy * scale + oy
    area = np.abs((px[:, 1] - px[:, 0]) * (py[:, 2] - py[:, 0]) - (px[:, 2] - px[:, 0]) * (py[:, 1] - py[:, 0])) / 2
    light = np.clip(unit_n @ _unit(_LIGHT), 0.0, 1.0)
    shade = np.round((0.35 + 0.65 * light) * (_SHADES - 1)).astype(int)
    order = np.lexsort((np.arange(len(tri)), np.round(depth, 6), layer))  # hidden layer first, then far to near
    body = ['<g stroke-linejoin="round" stroke-width="1.2">']
    current = -1
    parts: list[str] = []

    def flush() -> None:
        if parts:
            r, g, b = (int(round(c * current / (_SHADES - 1))) for c in _BASE_RGB)
            color = f"#{min(r, 255):02x}{min(g, 255):02x}{min(b, 255):02x}"
            body.append(f'<path fill="{color}" stroke="{color}" d="{"".join(parts)}"/>')

    for k in order:
        if area[k] < _MIN_AREA_PX2:
            continue
        if shade[k] != current:
            flush()
            current, parts = int(shade[k]), []
        parts.append("M{} {}L{} {}L{} {}Z".format(*(_fmt(v) for pair in zip(px[k], py[k], strict=True) for v in pair)))
    flush()
    body.append("</g>")
    return "\n".join(head + body + tail)


def write_svg(facts: dict[str, Any], path: str | Path, title: str) -> Path:
    target = Path(path)
    target.write_text(render_svg(facts, title), encoding="utf-8", newline="\n")
    return target


__all__ = ("render_svg", "write_svg")
