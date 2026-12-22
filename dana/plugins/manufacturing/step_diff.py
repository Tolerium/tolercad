"""Geometric and DFM regression diff of two STEP parts (``tolercad diff``).

``diff_steps(old, new)`` reads both parts' exact FreeCAD 1.1 B-rep facts
(``dana.plugins.freecad.brep_facts``, once per file) and reports:

* **geometry**: bounding box X / Y / Z, volume, surface area and solid /
  shell / face / edge counts, each with ``old``, ``new``, ``delta`` and
  ``delta_pct``, plus the SHA-256 of both files;
* **holes**: concave full-360-degree cylinders (``brep_facts`` ``hole``)
  matched between the parts: two holes are the same hole when their axes are
  parallel and the axis lines lie within ``tol_mm`` of each other. A matched
  hole is ``unchanged`` or ``modified`` (diameter, depth and/or a shift along
  its axis); the rest are ``added`` or ``removed``. A hole whose axis moves
  sideways by more than ``tol_mm`` is reported as removed plus added, with
  both positions;
* **dfm** (with ``process``): ``process_dfm.evaluate_facts`` on both parts
  and every check's status transition, classified ``regression``
  (pass -> warn, pass -> fail, warn -> fail, or a worse measured value on a
  check that already fails), ``improvement`` (fail -> warn / pass,
  warn -> pass) or ``unchanged``.

The comparison is in the model's own coordinates, turned so ``axis`` is +Z
(the same analysis frame as ``tolercad dfm``); the parts are not re-aligned
to each other. Deterministic: 0 LLM calls, no network, no timestamps and no
machine paths in the output (files are named by their base name).
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_TOL_MM = 0.01
EXIT_OK, EXIT_REGRESSION, EXIT_INPUT = 0, 1, 2
REGRESSION, IMPROVEMENT, UNCHANGED = "regression", "improvement", "unchanged"
FORMATS = ("text", "markdown", "json")
_RANK = {"pass": 0, "warn": 1, "fail": 2}
_PARALLEL = 1.0 - 1e-6

# (key, label, unit, facts["summary"] field, index into it or None)
_METRICS: tuple[tuple[str, str, str, str, int | None], ...] = (
    ("bbox_x_mm", "Bounding box X", "mm", "size_mm", 0),
    ("bbox_y_mm", "Bounding box Y", "mm", "size_mm", 1),
    ("bbox_z_mm", "Bounding box Z", "mm", "size_mm", 2),
    ("volume_mm3", "Volume", "mm^3", "volume_mm3", None),
    ("area_mm2", "Surface area", "mm^2", "area_mm2", None),
    ("solids", "Solids", "count", "solids", None),
    ("shells", "Shells", "count", "shells", None),
    ("faces", "Faces", "count", "faces", None),
    ("edges", "Edges", "count", "edges", None),
)


class StepDiffError(ValueError):
    """Invalid input: a missing or unreadable STEP file, an unknown process
    or axis, a bad tolerance, or FreeCADCmd not installed."""


# --- geometry ------------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def file_entry(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    return {"name": p.name, "bytes": p.stat().st_size, "sha256": _sha256(p)}


def _metric_tolerance(key: str, unit: str, old_summary: dict[str, Any], tol_mm: float) -> float:
    """How far a metric may move before it counts as changed: ``tol_mm`` for
    lengths; for area and volume, what the old bounding box gains when each
    of its dimensions grows by ``tol_mm``; counts must match exactly."""
    if unit == "mm":
        return tol_mm
    x, y, z = (float(v) for v in old_summary["size_mm"])
    if key == "area_mm2":
        return 4.0 * tol_mm * (x + y + z)
    if key == "volume_mm3":
        return tol_mm * (x * y + y * z + z * x)
    return 0.0


def compare_metrics(old_summary: dict[str, Any], new_summary: dict[str, Any], tol_mm: float) -> list[dict[str, Any]]:
    rows = []
    for key, label, unit, field, index in _METRICS:
        raw_old, raw_new = old_summary.get(field), new_summary.get(field)
        if index is not None:
            raw_old = raw_old[index] if raw_old is not None else None
            raw_new = raw_new[index] if raw_new is not None else None
        if unit == "count":
            old: float | int | None = None if raw_old is None else int(raw_old)
            new: float | int | None = None if raw_new is None else int(raw_new)
        else:
            old = None if raw_old is None else round(float(raw_old), 6)
            new = None if raw_new is None else round(float(raw_new), 6)
        if old is None or new is None:
            rows.append({"metric": key, "label": label, "unit": unit, "old": old, "new": new, "delta": None,
                         "delta_pct": None, "changed": old != new})
            continue
        delta = new - old if unit == "count" else round(new - old, 6)
        pct = round(delta / old * 100.0, 4) if old else None
        tolerance = _metric_tolerance(key, unit, old_summary, tol_mm)
        rows.append({"metric": key, "label": label, "unit": unit, "old": old, "new": new, "delta": delta,
                     "delta_pct": pct, "changed": abs(delta) > tolerance + 1e-9})
    return rows


# --- holes ---------------------------------------------------------------------------------


def holes_of(facts: dict[str, Any]) -> list[dict[str, Any]]:
    """The facts' holes, in a stable order (by center, then diameter)."""
    out = []
    for c in facts.get("cylinders") or []:
        if not c.get("hole"):
            continue
        out.append({"diameter_mm": round(2 * float(c["radius"]), 6), "depth_mm": round(float(c["axial_length"]), 6),
                    "axis": [round(float(v), 6) for v in c["axis"]], "center": [round(float(v), 6) for v in c["at"]]})
    return sorted(out, key=lambda h: (h["center"], h["diameter_mm"], h["axis"]))


def _sub(a: list[float], b: list[float]) -> list[float]:
    return [x - y for x, y in zip(a, b, strict=True)]


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def _norm(a: list[float]) -> float:
    return math.sqrt(_dot(a, a))


def axis_offset(a: dict[str, Any], b: dict[str, Any]) -> float | None:
    """Distance between the axis lines of two holes, or None if the axes
    are not parallel."""
    ua, ub = a["axis"], b["axis"]
    la, lb = _norm(ua), _norm(ub)
    if la < 1e-12 or lb < 1e-12 or abs(_dot(ua, ub)) / (la * lb) < _PARALLEL:
        return None
    unit = [v / la for v in ua]
    d = _sub(b["center"], a["center"])
    along = _dot(d, unit)
    return _norm([d[i] - unit[i] * along for i in range(3)])


def match_holes(old: list[dict[str, Any]], new: list[dict[str, Any]], tol_mm: float) -> dict[str, Any]:
    """Pair holes whose axis lines coincide within ``tol_mm`` (closest first),
    then classify each pair as unchanged or modified."""
    candidates = []
    for i, a in enumerate(old):
        for j, b in enumerate(new):
            off = axis_offset(a, b)
            if off is None or off > tol_mm + 1e-9:
                continue
            shift = _norm(_sub(b["center"], a["center"]))
            candidates.append((round(off, 9), round(shift, 9), round(abs(b["diameter_mm"] - a["diameter_mm"]), 9),
                               i, j))
    candidates.sort()
    used_old: set[int] = set()
    used_new: set[int] = set()
    unchanged: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    for _off, shift, _dd, i, j in candidates:
        if i in used_old or j in used_new:
            continue
        used_old.add(i)
        used_new.add(j)
        a, b = old[i], new[j]
        d_diam = round(b["diameter_mm"] - a["diameter_mm"], 6)
        d_depth = round(b["depth_mm"] - a["depth_mm"], 6)
        changes = [name for name, value in (("diameter", d_diam), ("depth", d_depth), ("position", shift))
                   if abs(value) > tol_mm + 1e-9]
        entry = {"old": a, "new": b, "diameter_delta_mm": d_diam, "depth_delta_mm": d_depth,
                 "center_shift_mm": round(shift, 6), "changes": changes}
        (modified if changes else unchanged).append(entry)
    removed = [h for i, h in enumerate(old) if i not in used_old]
    added = [h for j, h in enumerate(new) if j not in used_new]
    return {
        "tol_mm": tol_mm,
        "old_count": len(old),
        "new_count": len(new),
        "counts": {"unchanged": len(unchanged), "modified": len(modified), "added": len(added),
                   "removed": len(removed)},
        "unchanged": unchanged,
        "modified": modified,
        "added": added,
        "removed": removed,
    }


# --- DFM -----------------------------------------------------------------------------------


def _worse_direction(finding: dict[str, Any]) -> int:
    """+1 when a larger measured value is worse, -1 when smaller is worse,
    0 when the measured value has no severity direction."""
    keys = set((finding.get("threshold") or {}).keys())
    if keys & {"warn_below", "fail_below", "warn_below_deg", "fail_below_deg"}:
        return -1
    if keys & {"warn_above", "fail_above", "envelope_mm"}:
        return 1
    if finding.get("unit") == "faces":  # tool access: faces that a tool cannot reach
        return 1
    return 0


def classify_transition(old: dict[str, Any], new: dict[str, Any]) -> tuple[str, str]:
    """(classification, reason) for one DFM check, old report -> new report."""
    ro, rn = _RANK[old["status"]], _RANK[new["status"]]
    if rn > ro:
        return REGRESSION, f"{old['status']} -> {new['status']}"
    if rn < ro:
        return IMPROVEMENT, f"{old['status']} -> {new['status']}"
    if old["status"] == "fail" and old.get("measured") is not None and new.get("measured") is not None:
        direction = _worse_direction(new)
        change = (float(new["measured"]) - float(old["measured"])) * direction
        if direction and change > 1e-9:
            return REGRESSION, f"still failing and worse ({old['measured']:g} -> {new['measured']:g} {new['unit']})"
    return UNCHANGED, f"{old['status']} -> {new['status']}"


def compare_dfm(old_report: dict[str, Any], new_report: dict[str, Any]) -> dict[str, Any]:
    old_by = {f["check"]: f for f in old_report["findings"]}
    checks = []
    for new in new_report["findings"]:
        old = old_by.get(new["check"])
        if old is None:
            continue
        kind, reason = classify_transition(old, new)
        checks.append({
            "check": new["check"],
            "transition": kind,
            "reason": reason,
            "old_status": old["status"],
            "new_status": new["status"],
            "old_measured": old.get("measured"),
            "new_measured": new.get("measured"),
            "unit": new.get("unit"),
            "old_method": old.get("method"),
            "new_method": new.get("method"),
            "new_detail": new.get("detail"),
        })
    pick = {k: [c["check"] for c in checks if c["transition"] == k] for k in (REGRESSION, IMPROVEMENT, UNCHANGED)}
    return {
        "process": new_report["process"],
        "process_name": new_report["process_name"],
        "old_status": old_report["status"],
        "new_status": new_report["status"],
        "regressions": pick[REGRESSION],
        "improvements": pick[IMPROVEMENT],
        "unchanged": pick[UNCHANGED],
        "counts": {k: len(v) for k, v in pick.items()},
        "checks": checks,
    }


# --- report --------------------------------------------------------------------------------


def diff_facts(
    old_facts: dict[str, Any],
    new_facts: dict[str, Any],
    *,
    old_file: dict[str, Any],
    new_file: dict[str, Any],
    process: str | None = None,
    tol_mm: float = DEFAULT_TOL_MM,
    fail_on_regression: bool = False,
) -> dict[str, Any]:
    """The diff report for two parts' B-rep facts (pure: no FreeCAD call)."""
    metrics = compare_metrics(old_facts["summary"], new_facts["summary"], tol_mm)
    holes = match_holes(holes_of(old_facts), holes_of(new_facts), tol_mm)
    dfm = None
    if process:
        from dana.plugins.manufacturing import process_dfm

        dfm = compare_dfm(process_dfm.evaluate_facts(old_facts, process),
                          process_dfm.evaluate_facts(new_facts, process))
    changed = [m["metric"] for m in metrics if m["changed"]]
    hole_changes = holes["counts"]["modified"] + holes["counts"]["added"] + holes["counts"]["removed"]
    identical = not changed and not hole_changes
    regression = bool(dfm and dfm["regressions"])
    exit_code = EXIT_REGRESSION if fail_on_regression and regression else EXIT_OK
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": "tolercad diff",
        "llm_calls": 0,
        "network_calls": 0,
        "engine": {"name": "FreeCADCmd", "version": new_facts.get("freecad_version") or old_facts.get("freecad_version")},
        "axis": new_facts.get("axis_label") or "+z",
        "frame": "model coordinates turned so the axis is +Z; the parts are not re-aligned to each other",
        "tol_mm": tol_mm,
        "old": old_file,
        "new": new_file,
        "identical_files": old_file.get("sha256") == new_file.get("sha256"),
        "identical": identical,
        "status": "identical" if identical else "changed",
        "geometry": {"changed": changed, "metrics": metrics},
        "holes": holes,
        "dfm": dfm,
        "regression": regression,
        "fail_on_regression": fail_on_regression,
        "exit_code": exit_code,
    }


def _check_step(path: str | Path, role: str) -> Path:
    from dana.plugins.freecad.brep_facts import STEP_SUFFIXES

    p = Path(path)
    if p.suffix.lower() not in STEP_SUFFIXES:
        raise StepDiffError(f"{role} part {p.name} is not a STEP file ({', '.join(STEP_SUFFIXES)})")
    if not p.is_file():
        raise StepDiffError(f"{role} part not found: {p.name}")
    return p


def diff_steps(
    old: str | Path,
    new: str | Path,
    *,
    process: str | None = None,
    tol_mm: float = DEFAULT_TOL_MM,
    axis: str = "+z",
    fail_on_regression: bool = False,
) -> dict[str, Any]:
    """Diff two STEP parts on real FreeCAD 1.1 B-rep. Raises
    ``StepDiffError`` on invalid input or when FreeCADCmd is missing (there
    is no mock fallback)."""
    from dana.plugins.freecad import brep_facts
    from dana.plugins.manufacturing import process_dfm

    old_path, new_path = _check_step(old, "old"), _check_step(new, "new")
    if not math.isfinite(tol_mm) or tol_mm <= 0:
        raise StepDiffError(f"--tol-mm must be a positive number of millimetres, not {tol_mm!r}")
    if axis.strip().lower() not in brep_facts.AXES:
        raise StepDiffError(f"axis must be one of {', '.join(brep_facts.AXES)}, not {axis!r}")
    if process:
        try:
            process_dfm.get_process(process)
        except KeyError as exc:
            raise StepDiffError(str(exc.args[0])) from None
    elif fail_on_regression:
        raise StepDiffError("--fail-on-regression needs --process: geometry changes are reported, "
                            "DFM regressions are what fail the run")
    try:
        old_facts = brep_facts.extract_brep_facts(old_path, axis=axis)
        new_facts = brep_facts.extract_brep_facts(new_path, axis=axis)
    except brep_facts.BrepFactsError as exc:
        raise StepDiffError(str(exc).replace(str(old_path.resolve()), old_path.name)
                            .replace(str(new_path.resolve()), new_path.name)) from None
    return diff_facts(old_facts, new_facts, old_file=file_entry(old_path), new_file=file_entry(new_path),
                      process=process, tol_mm=tol_mm, fail_on_regression=fail_on_regression)


# --- formatting ----------------------------------------------------------------------------


def _n(value: Any, signed: bool = False) -> str:
    if value is None:
        return "-"
    if isinstance(value, int) and not isinstance(value, bool):
        text = str(value)
        return ("+" + text) if signed and value > 0 else text
    text = f"{float(value):.4f}".rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return ("+" + text) if signed and float(value) > 0 and text != "0" else text


def _pct(value: Any) -> str:
    return "-" if value is None else _n(round(float(value), 2), signed=True) + "%"


def _vec(v: list[float]) -> str:
    return "(" + ", ".join(_n(round(c, 4)) for c in v) + ")"


def _hole_text(h: dict[str, Any]) -> str:
    return f"d{_n(h['diameter_mm'])} x {_n(h['depth_mm'])} mm deep at {_vec(h['center'])} axis {_vec(h['axis'])}"


def _arrow(old: Any, new: Any) -> str:
    return _n(old) if old == new else f"{_n(old)} -> {_n(new)}"


def _headline(report: dict[str, Any]) -> str:
    parts = ["IDENTICAL" if report["identical"] else "CHANGED"]
    dfm = report["dfm"]
    if dfm:
        parts.append(f"DFM {dfm['process']}: {len(dfm['regressions'])} regression(s), "
                     f"{len(dfm['improvements'])} improvement(s)")
    return ", ".join(parts) + f" -> exit {report['exit_code']}"


def format_text(report: dict[str, Any]) -> str:
    """The scannable text summary ``tolercad diff`` prints by default."""
    o, n = report["old"], report["new"]
    lines = [
        f"TolerCAD STEP diff (axis {report['axis']}, tol {_n(report['tol_mm'])} mm; FreeCADCmd "
        f"{report['engine'].get('version') or '?'} B-rep, 0 LLM calls)",
        f"Old: {o['name']}  sha256 {o['sha256'][:12]}  {o['bytes']} bytes",
        f"New: {n['name']}  sha256 {n['sha256'][:12]}  {n['bytes']} bytes"
        + ("  (byte-identical)" if report["identical_files"] else ""),
        "",
        f"Geometry: {len(report['geometry']['changed'])} of {len(report['geometry']['metrics'])} metrics changed",
    ]
    for m in report["geometry"]["metrics"]:
        mark = "*" if m["changed"] else " "
        lines.append(f"  {mark} {m['label']:<15}{_n(m['old']):>14} -> {_n(m['new']):<14}"
                     f"{_n(m['delta'], signed=True):>12} {m['unit']:<6}{_pct(m['delta_pct']):>10}")
    h = report["holes"]
    c = h["counts"]
    lines += ["", f"Holes: {h['old_count']} old, {h['new_count']} new: {c['unchanged']} unchanged, "
                  f"{c['modified']} modified, {c['added']} added, {c['removed']} removed"]
    for m in h["modified"]:
        lines.append(f"  modified ({', '.join(m['changes'])}): d{_arrow(m['old']['diameter_mm'], m['new']['diameter_mm'])}"
                     f" x {_arrow(m['old']['depth_mm'], m['new']['depth_mm'])} mm at {_vec(m['new']['center'])}")
    lines += [f"  added    {_hole_text(x)}" for x in h["added"]]
    lines += [f"  removed  {_hole_text(x)}" for x in h["removed"]]
    dfm = report["dfm"]
    if dfm:
        lines += ["", f"DFM {dfm['process']}: {dfm['old_status']} -> {dfm['new_status']}: "
                      f"{len(dfm['regressions'])} regression(s), {len(dfm['improvements'])} improvement(s), "
                      f"{len(dfm['unchanged'])} unchanged"]
        for chk in dfm["checks"]:
            measured = f"{_n(chk['old_measured'])} -> {_n(chk['new_measured'])} {chk['unit']}"
            lines.append(f"  {chk['transition'].upper():<12}{chk['check']:<20}{chk['reason']:<20}{measured}")
    lines += ["", "Result: " + _headline(report)]
    return "\n".join(lines)


def _md(text: Any) -> str:
    return str(text).replace("|", "\\|")


def format_markdown(report: dict[str, Any]) -> str:
    """GitHub-flavoured Markdown for ``$GITHUB_STEP_SUMMARY`` or a PR comment."""
    o, n = report["old"], report["new"]
    lines = [
        f"## TolerCAD STEP diff: `{_md(o['name'])}` -> `{_md(n['name'])}`",
        "",
        f"**Result: {_headline(report)}**",
        "",
        "| | Old | New |",
        "|---|---|---|",
        f"| File | `{_md(o['name'])}` | `{_md(n['name'])}` |",
        f"| SHA-256 | `{o['sha256'][:16]}` | `{n['sha256'][:16]}` |",
        f"| Bytes | {o['bytes']} | {n['bytes']} |",
        "",
        "### Geometry",
        "",
        "| Metric | Old | New | Delta | Delta % |",
        "|---|---:|---:|---:|---:|",
    ]
    for m in report["geometry"]["metrics"]:
        label = f"{m['label']} ({m['unit']})" if m["unit"] != "count" else m["label"]
        delta, pct = _n(m["delta"], signed=True), _pct(m["delta_pct"])
        if m["changed"]:
            label, delta, pct = f"**{label}**", f"**{delta}**", f"**{pct}**"
        lines.append(f"| {label} | {_n(m['old'])} | {_n(m['new'])} | {delta} | {pct} |")
    h = report["holes"]
    c = h["counts"]
    lines += ["", f"### Holes (matched on axis within {_n(report['tol_mm'])} mm)", "",
              f"{h['old_count']} old, {h['new_count']} new: {c['unchanged']} unchanged, {c['modified']} modified, "
              f"{c['added']} added, {c['removed']} removed"]
    rows = [("modified: " + ", ".join(m["changes"]), m["new"]["center"], m["new"]["axis"],
             _arrow(m["old"]["diameter_mm"], m["new"]["diameter_mm"]), _arrow(m["old"]["depth_mm"], m["new"]["depth_mm"]))
            for m in h["modified"]]
    rows += [("added", x["center"], x["axis"], _n(x["diameter_mm"]), _n(x["depth_mm"])) for x in h["added"]]
    rows += [("removed", x["center"], x["axis"], _n(x["diameter_mm"]), _n(x["depth_mm"])) for x in h["removed"]]
    if rows:
        lines += ["", "| Change | Center (mm) | Axis | Diameter (mm) | Depth (mm) |", "|---|---|---|---:|---:|"]
        lines += [f"| {kind} | {_vec(at)} | {_vec(ax)} | {d} | {dep} |" for kind, at, ax, d, dep in rows]
    dfm = report["dfm"]
    if dfm:
        lines += ["", f"### DFM regression check: `{dfm['process']}` ({_md(dfm['process_name'])})", "",
                  f"Overall {dfm['old_status']} -> **{dfm['new_status']}**: {len(dfm['regressions'])} regression(s), "
                  f"{len(dfm['improvements'])} improvement(s), {len(dfm['unchanged'])} unchanged", "",
                  "| Check | Old | New | Old measured | New measured | Transition |", "|---|---|---|---:|---:|---|"]
        for chk in dfm["checks"]:
            unit = f" {chk['unit']}" if chk["unit"] else ""
            kind = {REGRESSION: "**REGRESSION**", IMPROVEMENT: "improvement"}.get(chk["transition"], "unchanged")
            lines.append(f"| `{chk['check']}` | {chk['old_status']} | {chk['new_status']} | "
                         f"{_n(chk['old_measured'])}{unit if chk['old_measured'] is not None else ''} | "
                         f"{_n(chk['new_measured'])}{unit if chk['new_measured'] is not None else ''} | {kind} |")
    lines += ["", f"<sub>tolercad diff: FreeCADCmd {report['engine'].get('version') or '?'} exact B-rep, axis "
                  f"{report['axis']} (parts not re-aligned), 0 LLM calls, no network.</sub>"]
    return "\n".join(lines) + "\n"


__all__ = (
    "DEFAULT_TOL_MM",
    "EXIT_INPUT",
    "EXIT_OK",
    "EXIT_REGRESSION",
    "FORMATS",
    "SCHEMA_VERSION",
    "StepDiffError",
    "classify_transition",
    "compare_dfm",
    "compare_metrics",
    "diff_facts",
    "diff_steps",
    "format_markdown",
    "format_text",
    "holes_of",
    "match_holes",
)
