"""SVG engineering previews of a STEP part (``tolercad render``).

``render_step_svg(step, out)`` draws a part from its FreeCAD 1.1 B-rep:

* ``style="blueprint"`` (default): exact hidden-line-removed edges from
  ``TechDraw.projectEx`` in FreeCADCmd (pure OpenCASCADE HLR: no Qt, no
  FreeCADGui, no X server, no OpenGL). ``views="quad"`` is a 2 x 2
  third-angle sheet (Top over Front, Right beside it, Isometric) with solid
  visible edges, faint dashed hidden edges on the orthographic views, one
  scale shared by the orthographic views (with a scale bar), view labels and
  a title block; or one view (``front``, ``top``, ``right``, ``iso``).
* ``style="shaded"``: the flat-shaded isometric preview that ``tolercad batch
  --render`` writes (``preview_svg``), with the same themes and pins.

``projectEx(shape, direction)`` chooses its own in-plane axes, so each view
turns the part into a frame whose +Z points at the viewer (right -> +X,
up -> +Y) and projects along +Z, where the projection is the identity.

With ``process``, ``process_dfm`` runs once on the same B-rep facts and every
failing / warning finding location (``at``, analysis frame) is projected
onto each view as a numbered pin, with a legend naming the check and its
measured value. Deterministic: no timestamps, no paths, no random ids, so
the same part and options give the same bytes. 0 LLM calls, no network.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from dana.plugins.manufacturing import preview_svg as P

STYLES = ("blueprint", "shaded")
VIEW_SETS: dict[str, tuple[str, ...]] = {
    "quad": ("top", "iso", "front", "right"),  # row-major 2 x 2: third-angle Top over Front, Right beside Front
    "iso": ("iso",),
    "front": ("front",),
    "top": ("top",),
    "right": ("right",),
}
ORTHO_BASIS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "front": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),  # seen from -Y
    "top": ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),  # seen from +Z
    "right": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),  # seen from +X
}
LABELS = {"front": ("FRONT", "from -Y"), "top": ("TOP", "from +Z"), "right": ("RIGHT", "from +X"),
          "iso": ("ISOMETRIC", "from +X -Y +Z")}
EXIT_OK, EXIT_DFM_FAIL, EXIT_INPUT = 0, 1, 2
MAX_PINS_PER_FINDING = 3
_NICE_MM = (0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000)

# Runs inside FreeCADCmd. ASCII only; arguments come from the environment.
_SCRIPT = r'''
import json
import os

import FreeCAD as App
import Part
import TechDraw

V = App.Vector
SRC = os.environ["TOLERCAD_RENDER_IN"]
OUT = os.environ["TOLERCAD_RENDER_OUT"]
AXIS = [float(c) for c in os.environ["TOLERCAD_RENDER_AXIS"].split(",")]
VIEWS = json.loads(os.environ["TOLERCAD_RENDER_VIEWS"])

shape = Part.Shape()
shape.read(SRC)
target = V(0, 0, 1)
source = V(*AXIS)
if (source - target).Length > 1e-9:  # the same analysis frame as brep_facts
    rot = App.Rotation(source, target)
    shape = shape.copy()
    shape.transformShape(App.Placement(V(), rot).toMatrix())
deflection = max(shape.BoundBox.DiagonalLength * 5e-4, 1e-3)


def polylines(compound):
    out = []
    if compound is None:
        return out
    for edge in compound.Edges:
        pts = edge.discretize(Deflection=deflection)
        if len(pts) >= 2:
            out.append([round(c, 4) for p in pts for c in (p.x, p.y)])
    return out


views = {}
for name in sorted(VIEWS):
    b = VIEWS[name]
    r, u, t = b["right"], b["up"], b["toward"]
    m = App.Matrix(r[0], r[1], r[2], 0, u[0], u[1], u[2], 0, t[0], t[1], t[2], 0, 0, 0, 0, 1)
    s = shape.copy()
    s.transformShape(m)
    g = TechDraw.projectEx(s, V(0, 0, 1))
    # projectEx groups: 0-4 visible, 5-9 hidden; within each: hard, smooth, seam, outline, iso
    views[name] = {"visible": polylines(g[0]) + polylines(g[3]), "smooth": polylines(g[1]),
                   "hidden": polylines(g[5]) + polylines(g[8]) if b["hidden"] else []}
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump({"ok": True, "freecad_version": ".".join(App.Version()[:3]), "views": views}, fh)
print("TOLERCAD_RENDER_OK")
'''


class StepRenderError(ValueError):
    """Invalid input: a missing or unreadable STEP file, an unknown option,
    or FreeCADCmd not installed."""


# --- geometry ------------------------------------------------------------------------------


def view_basis(view: str) -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
    """(right, up, toward the viewer) unit vectors of a view, analysis frame."""
    if view == "iso":
        return P.iso_basis()
    right, up = ORTHO_BASIS[view]
    toward = (right[1] * up[2] - right[2] * up[1], right[2] * up[0] - right[0] * up[2],
              right[0] * up[1] - right[1] * up[0])
    return right, up, toward


def project_point(at: list[float] | tuple[float, ...], view: str) -> tuple[float, float]:
    """A 3D analysis-frame point in a view's 2D plane (mm, y up): the same
    mapping FreeCAD's projection uses after the part is turned into the view
    frame."""
    right, up, _toward = view_basis(view)
    return (sum(a * b for a, b in zip(at, right, strict=True)), sum(a * b for a, b in zip(at, up, strict=True)))


def project_views(step_path: str | Path, views: tuple[str, ...], *, axis: str = "+z",
                  timeout: float = 300.0) -> dict[str, Any]:
    """HLR edge polylines (mm, view plane) per view from FreeCADCmd."""
    from dana.plugins.freecad import brep_facts, engine

    key = axis.strip().lower()
    cmd = engine.detect_freecadcmd()
    if not cmd:
        raise StepRenderError("FreeCADCmd (FreeCAD 1.1) was not found; run `tolercad doctor` for install steps")
    spec = {v: {"right": list(view_basis(v)[0]), "up": list(view_basis(v)[1]), "toward": list(view_basis(v)[2]),
                "hidden": v != "iso"} for v in views}
    fd, out_name = tempfile.mkstemp(prefix="tolercad_render_", suffix=".json")
    os.close(fd)
    out = Path(out_name)
    path = Path(step_path)
    try:
        result = engine._run_freecad_script(
            _SCRIPT, timeout=timeout, require_marker=False,
            extra_env={"TOLERCAD_RENDER_IN": str(path.resolve()), "TOLERCAD_RENDER_OUT": str(out),
                       "TOLERCAD_RENDER_AXIS": ",".join(f"{c:g}" for c in brep_facts.AXES[key]),
                       "TOLERCAD_RENDER_VIEWS": json.dumps(spec, sort_keys=True)})
        text = out.read_text(encoding="utf-8") if out.is_file() else ""
        if not result.get("ok") or "TOLERCAD_RENDER_OK" not in (result.get("stdout") or "") or not text:
            detail = (result.get("error") or result.get("stderr") or "no projection written").strip().splitlines()
            raise StepRenderError(f"FreeCADCmd could not project {path.name}: {' '.join(detail[-3:])}")
        data: dict[str, Any] = json.loads(text)
    finally:
        out.unlink(missing_ok=True)
    return data


# --- DFM pins ------------------------------------------------------------------------------


def dfm_pins(report: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(pins, legend rows) for a ``process_dfm`` report: one numbered pin per
    location of each warn / fail finding (at most ``MAX_PINS_PER_FINDING``)."""
    pins: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for f in report["findings"]:
        if f["status"] not in ("warn", "fail"):
            continue
        numbers = []
        for loc in (f.get("locations") or [])[:MAX_PINS_PER_FINDING]:
            pins.append({"number": len(pins) + 1, "status": f["status"], "check": f["check"],
                         "at": [float(c) for c in loc["at"]]})
            numbers.append(len(pins))
        rows.append({"numbers": numbers, "status": f["status"], "check": f["check"], "measured": f.get("measured"),
                     "unit": f.get("unit") or "", "count": f.get("count"), "method": f.get("method")})
    return pins, rows


def _num(value: Any) -> str:
    if value is None:
        return "-"
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def legend_text(row: dict[str, Any]) -> str:
    nums = ",".join(str(n) for n in row["numbers"]) or "-"
    measured = f"{_num(row['measured'])} {row['unit']}".strip() if row["measured"] is not None else "not measured"
    extra = ""
    if row["count"] and row["count"] > len(row["numbers"]):
        extra = f" ({row['count']} found, {len(row['numbers'])} pinned)"
    return f"[{nums}] {row['status'].upper()} {row['check']}: {measured}{extra} ({row['method']})"


# --- blueprint sheet -----------------------------------------------------------------------


def _c(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _extent(view: dict[str, Any]) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for group in ("visible", "smooth", "hidden"):
        for line in view.get(group) or []:
            xs += line[0::2]
            ys += line[1::2]
    if not xs:
        return 0.0, 0.0, 0.0, 0.0
    return min(xs), min(ys), max(xs), max(ys)


def _path(lines: list[list[float]], tx: Any) -> str:
    parts = []
    for line in lines:
        pts = [tx(line[i], line[i + 1]) for i in range(0, len(line) - 1, 2)]
        parts.append("M" + "L".join(f"{_c(x)} {_c(y)}" for x, y in pts))
    return "".join(parts)


def _scale_bar_mm(px_per_mm: float) -> float:
    for length in _NICE_MM:
        if length * px_per_mm >= 50:
            return float(length)
    return float(_NICE_MM[-1])


def blueprint_svg(projection: dict[str, Any], facts: dict[str, Any], *, name: str, views: tuple[str, ...],
                  palette: dict[str, Any], dfm: dict[str, Any] | None = None, axis: str = "+z") -> str:
    """The blueprint sheet: one panel per view, title block, DFM legend."""
    m = 20
    quad = len(views) == 4
    width = 1200 if quad else 800
    cols = 2 if quad else 1
    rows_n = 2 if quad else 1
    panel_w = (width - (cols + 1) * m) / cols
    panel_h = 380.0 if quad else 520.0
    label_h, pad = 34.0, 22.0
    legend_rows = (dfm or {}).get("legend") or []
    footer_top = m + rows_n * panel_h + (rows_n - 1) * m + m
    title_h = 74.0
    height = int(footer_top + title_h + (16 * len(legend_rows) + 14 if legend_rows else 0) + m)
    data = projection["views"]
    ext = {v: _extent(data[v]) for v in views}
    inner_w, inner_h = panel_w - 2 * pad, panel_h - label_h - pad

    def fit(v: str) -> float:
        x0, y0, x1, y1 = ext[v]
        return min(inner_w / max(x1 - x0, 1e-6), inner_h / max(y1 - y0, 1e-6))

    ortho = [v for v in views if v != "iso"]
    ortho_scale = min((fit(v) for v in ortho), default=1.0)
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f"<title>{escape(name)} - TolerCAD blueprint</title>",
        f'<rect width="{width}" height="{height}" fill="{palette["background"]}"/>',
    ]
    pins = (dfm or {}).get("pins") or []
    for index, v in enumerate(views):
        px = m + (index % cols) * (panel_w + m)
        py = m + (index // cols) * (panel_h + m)
        scale = ortho_scale if v != "iso" else fit(v)
        x0, y0, x1, y1 = ext[v]
        cx, cy = px + panel_w / 2, py + label_h + inner_h / 2
        xm, ym = (x0 + x1) / 2, (y0 + y1) / 2

        def tx(x: float, y: float, cx: float = cx, cy: float = cy, xm: float = xm, ym: float = ym,
               scale: float = scale) -> tuple[float, float]:
            return cx + (x - xm) * scale, cy - (y - ym) * scale

        title, note = LABELS[v]
        out += [
            f'<rect x="{_c(px)}" y="{_c(py)}" width="{_c(panel_w)}" height="{_c(panel_h)}" rx="6" '
            f'fill="{palette["panel"]}" stroke="{palette["frame"]}" stroke-width="1"/>',
            f'<text x="{_c(px + 12)}" y="{_c(py + 22)}" font-family="{P.FONT}" font-size="13" font-weight="bold" '
            f'letter-spacing="1" fill="{palette["label"]}">{title}</text>',
            f'<text x="{_c(px + panel_w - 12)}" y="{_c(py + 22)}" font-family="{P.FONT}" font-size="11" '
            f'fill="{palette["muted"]}" text-anchor="end">{note}{"" if v != "iso" else ", own scale"}</text>',
        ]
        view = data[v]
        if view.get("hidden"):
            out.append(f'<path fill="none" stroke="{palette["hidden"]}" stroke-width="0.8" stroke-dasharray="4 3" '
                       f'stroke-linecap="round" opacity="0.8" d="{_path(view["hidden"], tx)}"/>')
        if view.get("smooth"):
            out.append(f'<path fill="none" stroke="{palette["smooth"]}" stroke-width="0.8" stroke-linecap="round" '
                       f'opacity="0.7" d="{_path(view["smooth"], tx)}"/>')
        if view.get("visible"):
            out.append(f'<path fill="none" stroke="{palette["ink"]}" stroke-width="1.4" stroke-linecap="round" '
                       f'stroke-linejoin="round" d="{_path(view["visible"], tx)}"/>')
        placed: list[tuple[float, float]] = []
        for pin in pins:
            x, y = tx(*project_point(pin["at"], v))
            for _ in range(8):  # nudge pins that would sit on top of each other
                if all(math.hypot(x - a, y - b) >= 15 for a, b in placed):
                    break
                y -= 15
            placed.append((x, y))
            out.append(P.pin_svg(x, y, pin["number"], pin["status"], palette))
    out += _title_block(facts, name=name, palette=palette, dfm=dfm, axis=axis, x=m, y=footer_top,
                        width=width - 2 * m, height=title_h, ortho_scale=ortho_scale if ortho else None,
                        ortho_names=" / ".join(LABELS[v][0].title() for v in ortho),
                        engine=projection.get("freecad_version"))
    max_chars = int((width - 2 * m - 24) / 6.7)
    for i, row in enumerate(legend_rows):
        y = footer_top + title_h + 14 + 16 * i
        color = palette["fail"] if row["status"] == "fail" else palette["warn"]
        out += [f'<circle cx="{m + 8}" cy="{_c(y - 4)}" r="5" fill="{color}"/>',
                f'<text x="{m + 20}" y="{_c(y)}" font-family="{P.FONT}" font-size="11" fill="{palette["ink"]}">'
                f"{escape(clip_text(legend_text(row), max_chars))}</text>"]
    out += ["</svg>", ""]
    return "\n".join(out)


def clip_text(text: str, max_chars: int) -> str:
    return text if len(text) <= max_chars else text[: max(max_chars - 3, 1)] + "..."


def _title_block(facts: dict[str, Any], *, name: str, palette: dict[str, Any], dfm: dict[str, Any] | None, axis: str,
                 x: float, y: float, width: float, height: float, ortho_scale: float | None, ortho_names: str,
                 engine: str | None) -> list[str]:
    s = facts["summary"]
    size = " x ".join(_num(v) for v in s["size_mm"])
    solids, shells, faces = s["solids"], s["shells"], s["faces"]
    lines = [
        f'<rect x="{_c(x)}" y="{_c(y)}" width="{_c(width)}" height="{_c(height)}" rx="6" fill="{palette["panel"]}" '
        f'stroke="{palette["frame"]}" stroke-width="1"/>',
        f'<text x="{_c(x + 14)}" y="{_c(y + 24)}" font-family="{P.FONT}" font-size="15" font-weight="bold" '
        f'fill="{palette["ink"]}">{escape(clip_text(name, 32))}</text>',
        f'<text x="{_c(x + 14)}" y="{_c(y + 44)}" font-family="{P.FONT}" font-size="12" fill="{palette["ink"]}">'
        f"{size} mm | volume {_num(round(float(s['volume_mm3']), 1))} mm^3 | {solids} solid{'s' * (solids != 1)}, "
        f"{shells} shell{'s' * (shells != 1)}, {faces} faces</text>",
    ]
    if dfm:
        c = dfm["counts"]
        color = palette["fail"] if dfm["status"] == "fail" else palette["warn"] if dfm["status"] == "warn" else palette["ink"]
        lines.append(f'<text x="{_c(x + 14)}" y="{_c(y + 63)}" font-family="{P.FONT}" font-size="12" '
                     f'fill="{color}">DFM {escape(dfm["process"])}: {dfm["status"].upper()} ({c["fail"]} fail, '
                     f'{c["warn"]} warn, {c["pass"]} pass)</text>')
    else:
        lines.append(f'<text x="{_c(x + 14)}" y="{_c(y + 63)}" font-family="{P.FONT}" font-size="12" '
                     f'fill="{palette["muted"]}">DFM: not checked (add --process)</text>')
    right = x + width - 14
    lines.append(f'<text x="{_c(right)}" y="{_c(y + 22)}" font-family="{P.FONT}" font-size="11" '
                 f'fill="{palette["muted"]}" text-anchor="end">third-angle | axis {escape(axis)} | FreeCADCmd '
                 f"{escape(engine or '?')} exact B-rep HLR | 0 LLM calls</text>")
    if ortho_scale:
        bar_mm = _scale_bar_mm(ortho_scale)
        bar_px = bar_mm * ortho_scale
        bx, by = right - bar_px, y + 48
        lines += [
            f'<path fill="none" stroke="{palette["ink"]}" stroke-width="1.4" d="M{_c(bx)} {_c(by)}L{_c(right)} '
            f'{_c(by)}M{_c(bx)} {_c(by - 5)}L{_c(bx)} {_c(by + 5)}M{_c(right)} {_c(by - 5)}L{_c(right)} {_c(by + 5)}"/>',
            f'<text x="{_c(bx - 8)}" y="{_c(by + 4)}" font-family="{P.FONT}" font-size="11" fill="{palette["muted"]}" '
            f'text-anchor="end">{_num(bar_mm)} mm ({escape(ortho_names)})</text>',
        ]
    return lines


# --- API -----------------------------------------------------------------------------------


def render_step_svg(
    step_path: str | Path,
    out_path: str | Path | None = None,
    *,
    style: str = "blueprint",
    views: str | None = None,
    process: str | None = None,
    theme: str = "dark",
    axis: str = "+z",
    fail_on_dfm: bool = False,
) -> dict[str, Any]:
    """Render ``step_path`` to SVG (written to ``out_path`` when given).
    Returns ``{"svg", "path", "style", "views", "theme", "dfm", "exit_code"}``;
    ``exit_code`` is 1 only with ``fail_on_dfm`` and a failing DFM status.
    Raises ``StepRenderError`` on invalid input or a FreeCAD problem."""
    from dana.plugins.freecad import brep_facts
    from dana.plugins.manufacturing import process_dfm

    path = Path(step_path)
    if path.suffix.lower() not in brep_facts.STEP_SUFFIXES:
        raise StepRenderError(f"{path.name} is not a STEP file ({', '.join(brep_facts.STEP_SUFFIXES)})")
    if not path.is_file():
        raise StepRenderError(f"no such file: {path.name}")
    if style not in STYLES:
        raise StepRenderError(f"--style must be one of {', '.join(STYLES)}, not {style!r}")
    views = views or ("quad" if style == "blueprint" else "iso")
    if views not in VIEW_SETS:
        raise StepRenderError(f"--views must be one of {', '.join(VIEW_SETS)}, not {views!r}")
    if style == "shaded" and views != "iso":
        raise StepRenderError("--style shaded draws the isometric view only (use --views iso, or --style blueprint)")
    try:
        palette = P.theme(theme)
    except ValueError as exc:
        raise StepRenderError(str(exc)) from None
    if axis.strip().lower() not in brep_facts.AXES:
        raise StepRenderError(f"axis must be one of {', '.join(brep_facts.AXES)}, not {axis!r}")
    if process:
        try:
            process_dfm.get_process(process)
        except KeyError as exc:
            raise StepRenderError(str(exc.args[0])) from None
    elif fail_on_dfm:
        raise StepRenderError("--fail-on-dfm needs --process")
    if out_path is not None and Path(out_path).suffix.lower() != ".svg":
        raise StepRenderError(f"--out must be an .svg file, not {Path(out_path).name}")

    try:
        facts = brep_facts.extract_brep_facts(path, axis=axis)
    except brep_facts.BrepFactsError as exc:
        raise StepRenderError(str(exc).replace(str(path.resolve()), path.name)) from None
    dfm = None
    if process:
        report = process_dfm.evaluate_facts(facts, process)
        pins, legend = dfm_pins(report)
        dfm = {"process": report["process"], "status": report["status"], "counts": report["counts"], "pins": pins,
               "legend": legend}
    name = path.name
    if style == "shaded":
        svg = P.render_svg(facts, path.stem, theme_name=theme, pins=(dfm or {}).get("pins"),
                           legend=[clip_text(legend_text(r), 72) for r in (dfm or {}).get("legend", [])])
    else:
        projection = project_views(path, VIEW_SETS[views], axis=axis)
        svg = blueprint_svg(projection, facts, name=name, views=VIEW_SETS[views], palette=palette, dfm=dfm,
                            axis=axis.strip().lower())
    written = None
    if out_path is not None:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(svg, encoding="utf-8", newline="\n")
        written = str(target)
    failed = bool(fail_on_dfm and dfm and dfm["status"] == "fail")
    return {"svg": svg, "path": written, "style": style, "views": views, "theme": theme,
            "engine": {"name": "FreeCADCmd", "version": facts.get("freecad_version")},
            "dfm": None if dfm is None else {k: dfm[k] for k in ("process", "status", "counts", "pins")},
            "llm_calls": 0, "exit_code": EXIT_DFM_FAIL if failed else EXIT_OK}


__all__ = (
    "EXIT_DFM_FAIL",
    "EXIT_INPUT",
    "EXIT_OK",
    "STYLES",
    "VIEW_SETS",
    "StepRenderError",
    "blueprint_svg",
    "dfm_pins",
    "legend_text",
    "project_point",
    "project_views",
    "render_step_svg",
    "view_basis",
)
