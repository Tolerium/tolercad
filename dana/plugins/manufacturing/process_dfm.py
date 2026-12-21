"""Process DFM pre-flight for 3-axis CNC and metal LPBF (``tolercad dfm``).

Deterministic, zero-LLM design-for-manufacturing checks on a STEP solid's
real FreeCAD 1.1 B-rep (``dana.plugins.freecad.brep_facts``), for two
built-in manufacturing processes:

* ``cnc_3axis_aluminum``: 3-axis CNC milling, 6061-T6 baseline, tool axis
  +Z (a second setup flipped to -Z is considered).
* ``metal_lpbf_316l``: metal laser powder bed fusion, 316L baseline, build
  direction +Z.

These are manufacturing *processes*, not FFF printer profiles: they live
here, apart from ``profiles.BUNDLED_PRINTERS``, and are never sliced.

Every finding says how it was measured: ``"exact_brep"`` (read from the
B-rep: face types, radii, axes, edge angles, shells, planar face gaps) or
``"sampled_screen"`` (rays or normals from sample points on the faces; a
screen, not exact CAM collision or thermal analysis).

G-code: TolerCAD never writes CNC toolpaths or metal-laser build files.
``gcode_refusal`` is checked first by every G-code path
(``plate_packer.export_gcode``, the REST export route and
``slice_stl_to_gcode``), before and regardless of any machine-match
confirmation, and each report carries ``gcode_allowed: false``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
PASS, WARN, FAIL = "pass", "warn", "fail"
EXACT, SAMPLED = "exact_brep", "sampled_screen"
_RANK = {PASS: 0, WARN: 1, FAIL: 2}

# Rays start this far off the surface; hits closer than this many
# tessellation deflections are the ray's own face (chord sag), not a wall.
_RAY_OFFSET_MM = 0.05
_SELF_HIT_DEFLECTIONS = 3.0
# Ray x triangle tests per screen (about 3 s in numpy); rays are thinned
# evenly to stay under it, and a mesh too dense even for 100 rays is not
# screened at all (reported, never silently passed).
MAX_RAY_TESTS = 30_000_000
MIN_RAYS = 100
_PLATE_TOL_MM = 0.01

GCODE_BLOCKED = "BLOCKED (STEP + DFM report only)"


@dataclass(frozen=True)
class ProcessProfile:
    """A built-in manufacturing process and its DFM thresholds."""

    id: str
    display_name: str
    family: str  # "cnc_subtractive" or "metal_additive"
    material: str
    direction: str  # what --axis means for this process
    thresholds: Mapping[str, float]
    envelope_mm: tuple[float, float, float] | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "family": self.family,
            "material": self.material,
            "direction": self.direction,
            "thresholds": dict(self.thresholds),
            "envelope_mm": list(self.envelope_mm) if self.envelope_mm else None,
            "gcode_allowed": False,
            "notes": list(self.notes),
        }


PROCESSES: dict[str, ProcessProfile] = {
    "cnc_3axis_aluminum": ProcessProfile(
        id="cnc_3axis_aluminum",
        display_name="3-axis CNC milling, 6061-T6 aluminium",
        family="cnc_subtractive",
        material="6061-T6 aluminium",
        direction="tool axis",
        thresholds={
            "corner_radius_warn_mm": 1.5,
            "corner_radius_fail_mm": 0.5,
            "hole_diameter_warn_mm": 2.0,
            "hole_diameter_fail_mm": 1.0,
            "hole_depth_ratio_warn": 4.0,
            "hole_depth_ratio_fail": 8.0,
            "pocket_depth_ratio_warn": 4.0,
            "pocket_depth_ratio_fail": 6.0,
            "wall_warn_mm": 1.5,
            "wall_fail_mm": 0.8,
        },
        notes=("Sharp floor-to-wall edges are cut by a flat endmill and are not flagged.",
               "Tool access is a +/-Z ray screen, not a tool-holder collision simulation."),
    ),
    "metal_lpbf_316l": ProcessProfile(
        id="metal_lpbf_316l",
        display_name="Metal laser powder bed fusion, 316L stainless",
        family="metal_additive",
        material="316L stainless steel",
        direction="build direction",
        thresholds={
            "overhang_warn_deg": 45.0,
            "overhang_fail_deg": 30.0,
            "wall_warn_mm": 1.2,
            "wall_fail_mm": 0.8,
            "channel_warn_mm": 2.0,
            "channel_fail_mm": 1.0,
        },
        envelope_mm=(250.0, 250.0, 300.0),
        notes=("Overhang angles are measured from horizontal; faces on the build plate are skipped.",
               "Sealed internal voids trap unsintered powder and always fail."),
    ),
}

GCODE_REFUSAL_MESSAGE = (
    "TolerCAD does not generate CNC toolpaths or metal-laser G-code, and this cannot be overridden "
    "(--i-confirm-machine-match / confirm_machine_match=True does not apply). Tool selection, feeds and "
    "speeds, workholding and collision checking (CNC), and scan strategy, supports and thermal parameters "
    "(metal LPBF) belong in certified CAM or build-preparation software run by a qualified operator. "
    "TolerCAD's output for these processes is the verified B-rep .STEP plus this DFM report, for a machine "
    "shop or for software such as Mastercam, Fusion CAM, EOSPRINT or Materialise Magics."
)
# Ids that name a non-FFF process even if not built in (a custom profile
# directory could add one): refused too, the safe direction.
_REFUSED_PREFIXES = ("cnc_", "cnc-", "metal_", "metal-", "lpbf_", "slm_", "dmls_", "mill_", "laser_")


def list_processes() -> list[dict[str, Any]]:
    return [p.to_dict() for p in PROCESSES.values()]


def get_process(process_id: str) -> ProcessProfile:
    try:
        return PROCESSES[process_id]
    except KeyError:
        raise KeyError(f"unknown process {process_id!r}; built in: {', '.join(PROCESSES)}") from None


def gcode_refusal(profile_or_process_id: Any) -> dict[str, Any] | None:
    """The unconditional refusal for a CNC / metal process id, or None for
    anything else (FFF printers keep their own confirmation gate)."""
    pid = str(profile_or_process_id or "").strip().lower()
    if not pid or not (pid in PROCESSES or pid.startswith(_REFUSED_PREFIXES)):
        return None
    return {"ok": False, "code": "process_gcode_refused", "process": pid, "error": GCODE_REFUSAL_MESSAGE}


# --- helpers -----------------------------------------------------------------------------


def _finding(check: str, status: str, method: str, *, measured: float | None, unit: str,
             threshold: dict[str, Any] | None, detail: str, remediation: str = "",
             locations: list[dict[str, Any]] | None = None, count: int | None = None) -> dict[str, Any]:
    return {
        "check": check,
        "status": status,
        "method": method,
        "measured": None if measured is None else round(float(measured), 3),
        "unit": unit,
        "threshold": threshold,
        "detail": detail,
        "remediation": remediation if status != PASS else "",
        "count": count,
        "locations": (locations or [])[:5],
    }


def _below(value: float, warn: float, fail: float) -> str:
    return FAIL if value < fail else WARN if value < warn else PASS


def _above(value: float, warn: float, fail: float) -> str:
    return FAIL if value > fail else WARN if value > warn else PASS


def _loc(at: Any, value: float | None = None, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"at": [round(float(c), 3) for c in at]}
    if value is not None:
        out["value"] = round(float(value), 3)
    out.update(extra)
    return out


def _mesh(facts: dict[str, Any]) -> tuple[Any, float]:
    import numpy as np

    mesh = facts.get("mesh") or {}
    verts = np.asarray(mesh.get("vertices") or [], dtype=float).reshape(-1, 3)
    tris = np.asarray(mesh.get("triangles") or [], dtype=int).reshape(-1, 3)
    return (verts[tris] if len(tris) else np.zeros((0, 3, 3))), float(facts.get("deflection_mm") or 0.02)


def _samples(facts: dict[str, Any], keep: Any = None) -> list[tuple[int, list[float]]]:
    out = []
    for face in facts.get("faces") or []:
        if keep is not None and not keep(face):
            continue
        out += [(int(face["i"]), s) for s in face.get("samples") or []]
    return out


def _thin(items: list[Any], limit: int) -> list[Any]:
    if len(items) <= limit:
        return items
    step = len(items) / limit
    return [items[int(i * step)] for i in range(limit)]


def first_hits(triangles: Any, origins: Any, directions: Any, *, t_min: float = 1e-6) -> Any:
    """Distance from each origin along its direction to the nearest
    triangle (Moller-Trumbore, any winding); inf where nothing is hit."""
    import numpy as np

    origins = np.asarray(origins, dtype=float).reshape(-1, 3)
    directions = np.asarray(directions, dtype=float).reshape(-1, 3)
    hits = np.full(len(origins), np.inf)
    if len(triangles) == 0 or len(origins) == 0:
        return hits
    v0 = triangles[:, 0]
    e1 = triangles[:, 1] - v0
    e2 = triangles[:, 2] - v0
    chunk = max(1, int(400_000 // len(triangles)))
    for start in range(0, len(origins), chunk):
        o = origins[start:start + chunk, None, :]
        d = directions[start:start + chunk, None, :]
        p = np.cross(d, e2[None, :, :])
        det = np.einsum("rtk,tk->rt", p, e1)
        ok = np.abs(det) > 1e-12
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        s = o - v0[None, :, :]
        u = np.einsum("rtk,rtk->rt", s, p) * inv
        q = np.cross(s, e1[None, :, :])
        v = np.einsum("rk,rtk->rt", d[:, 0, :], q) * inv
        t = np.einsum("tk,rtk->rt", e2, q) * inv
        valid = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > t_min)
        hits[start:start + chunk] = np.where(valid, t, np.inf).min(axis=1)
    return hits


def _ray_budget(triangles: int) -> int:
    return 0 if triangles == 0 or MAX_RAY_TESTS // triangles < MIN_RAYS else MAX_RAY_TESTS // triangles


# --- shared checks -----------------------------------------------------------------------


def _integrity(facts: dict[str, Any]) -> dict[str, Any]:
    s = facts["summary"]
    solids = int(s.get("solids") or 0)
    problems = []
    if not s.get("valid"):
        problems.append("OpenCASCADE isValid() is False")
    if not s.get("closed"):
        problems.append("not a closed solid")
    if solids == 0:
        problems.append("no solid in the file")
    status = FAIL if problems else WARN if solids > 1 else PASS
    detail = ("; ".join(problems) if problems else
              f"{solids} solids: each is analysed together as one part" if solids > 1 else
              "one valid, closed B-rep solid")
    return _finding("solid_integrity", status, EXACT, measured=solids, unit="solids", threshold=None, detail=detail,
                    remediation="Export a single closed solid (fuse bodies, close open shells) and re-run.")


def _wall_check(facts: dict[str, Any], warn: float, fail: float) -> dict[str, Any]:
    """Thinnest wall: exact planar face pairs plus a ray screen (inward
    rays from every face sample to the tessellation) for curved walls."""
    import numpy as np

    threshold = {"warn_below": warn, "fail_below": fail}
    exact = facts.get("plane_pair_min")
    triangles, deflection = _mesh(facts)
    samples = _samples(facts)
    budget = _ray_budget(len(triangles))
    sampled_min = None
    sampled_at = None
    screened = 0
    if budget and samples:
        picks = _thin(samples, budget)
        pts = np.asarray([s[:3] for _i, s in picks], dtype=float)
        nrm = np.asarray([s[3:6] for _i, s in picks], dtype=float)
        hits = first_hits(triangles, pts - nrm * 1e-4, -nrm, t_min=_SELF_HIT_DEFLECTIONS * deflection)
        found = np.isfinite(hits)
        screened = int(found.sum())
        if found.any():
            k = int(np.argmin(np.where(found, hits, np.inf)))
            sampled_min, sampled_at = float(hits[k] + 1e-4), pts[k]
    candidates = []
    if exact:
        candidates.append((float(exact["gap"]), EXACT, exact["at"]))
    if sampled_min is not None:
        candidates.append((sampled_min, SAMPLED, sampled_at))
    if not candidates:
        return _finding("thin_walls", WARN, SAMPLED, measured=None, unit="mm", threshold=threshold,
                        detail="wall thickness could not be measured (no opposed planar faces and the mesh was "
                               "too dense to ray-screen)",
                        remediation="Check minimum wall thickness in your CAD or CAM software.")
    # Exact wins a tie: the planar gap is the true value, the ray an estimate.
    candidates.sort(key=lambda c: (round(c[0], 3), c[1] != EXACT))
    value, method, at = candidates[0]
    parts = []
    if exact:
        parts.append(f"planar face pair {float(exact['gap']):g} mm (exact)")
    if sampled_min is not None:
        parts.append(f"ray screen {sampled_min:.3f} mm from {screened} rays (sampled)")
    status = _below(value, warn, fail)
    return _finding("thin_walls", status, method, measured=value, unit="mm", threshold=threshold,
                    detail="thinnest wall: " + "; ".join(parts), locations=[_loc(at, value)],
                    remediation=f"Thicken walls to at least {warn:g} mm (minimum {fail:g} mm) or remove the feature.")


# --- CNC ---------------------------------------------------------------------------------


def _vertical(axis: list[float]) -> bool:
    return abs(float(axis[2])) > 0.99


def _cnc_corners(facts: dict[str, Any], t: Mapping[str, float]) -> dict[str, Any]:
    warn, fail = t["corner_radius_warn_mm"], t["corner_radius_fail_mm"]
    edges = facts.get("concave_edges") or []
    sharp_vertical = [e for e in edges if e["kind"] == "vertical"]
    other_sharp = [e for e in edges if e["kind"] == "other"]
    floor_wall = [e for e in edges if e["kind"] == "floor_wall"]
    fillets = [c for c in facts.get("cylinders") or [] if not c["hole"]]
    threshold = {"warn_below": warn, "fail_below": fail}
    if sharp_vertical:
        locs = [_loc(e["at"], 0.0, length_mm=e["length"]) for e in sharp_vertical]
        return _finding("internal_corners", FAIL, EXACT, measured=0.0, unit="mm radius", threshold=threshold,
                        count=len(sharp_vertical), locations=locs,
                        detail=f"{len(sharp_vertical)} sharp (radius 0) vertical internal corner(s): a round "
                               "endmill cannot cut them",
                        remediation=f"Fillet vertical internal corners to at least {warn:g} mm "
                                    "(larger than the cutter radius), or allow EDM / dog-bone reliefs.")
    worst = min((c["radius"] for c in fillets), default=None)
    status = _below(worst, warn, fail) if worst is not None else PASS
    if other_sharp and status == PASS:
        status = WARN
    tight = [c for c in fillets if c["radius"] < warn]
    notes = []
    if fillets:
        notes.append(f"{len(fillets)} internal fillet(s), smallest R{worst:g} mm")
    if other_sharp:
        notes.append(f"{len(other_sharp)} sharp inclined internal edge(s) need a ball or form tool")
    if floor_wall:
        notes.append(f"{len(floor_wall)} sharp floor-to-wall edge(s), cut by a flat endmill")
    locs = [_loc(c["at"], c["radius"]) for c in sorted(tight, key=lambda c: c["radius"])]
    locs += [_loc(e["at"], 0.0, kind="inclined") for e in other_sharp]
    return _finding("internal_corners", status, EXACT, measured=worst, unit="mm radius", threshold=threshold,
                    count=len(tight) + len(other_sharp), locations=locs,
                    detail="; ".join(notes) or "no internal corners",
                    remediation=f"Open internal corner radii to at least {warn:g} mm so a standard endmill fits.")


def _holes(facts: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in facts.get("cylinders") or [] if c["hole"]]


def _cnc_hole_diameter(facts: dict[str, Any], t: Mapping[str, float]) -> dict[str, Any]:
    warn, fail = t["hole_diameter_warn_mm"], t["hole_diameter_fail_mm"]
    holes = _holes(facts)
    threshold = {"warn_below": warn, "fail_below": fail}
    if not holes:
        return _finding("hole_diameter", PASS, EXACT, measured=None, unit="mm", threshold=threshold,
                        detail="no cylindrical holes")
    smallest = min(2 * h["radius"] for h in holes)
    small = sorted((h for h in holes if 2 * h["radius"] < warn), key=lambda h: h["radius"])
    return _finding("hole_diameter", _below(smallest, warn, fail), EXACT, measured=smallest, unit="mm",
                    threshold=threshold, count=len(small),
                    locations=[_loc(h["at"], 2 * h["radius"]) for h in small],
                    detail=f"{len(holes)} hole(s), smallest {smallest:g} mm diameter",
                    remediation=f"Use holes of at least {warn:g} mm, or specify them for EDM / micro-drilling.")


def _cnc_hole_depth(facts: dict[str, Any], t: Mapping[str, float]) -> dict[str, Any]:
    warn, fail = t["hole_depth_ratio_warn"], t["hole_depth_ratio_fail"]
    holes = _holes(facts)
    threshold = {"warn_above": warn, "fail_above": fail}
    if not holes:
        return _finding("hole_depth_ratio", PASS, EXACT, measured=None, unit="depth:diameter", threshold=threshold,
                        detail="no cylindrical holes")
    ratios = [(h["axial_length"] / (2 * h["radius"]), h) for h in holes]
    worst, hole = max(ratios, key=lambda r: r[0])
    deep = sorted((r for r in ratios if r[0] > warn), key=lambda r: -r[0])
    return _finding("hole_depth_ratio", _above(worst, warn, fail), EXACT, measured=worst, unit="depth:diameter",
                    threshold=threshold, count=len(deep),
                    locations=[_loc(h["at"], r, diameter_mm=2 * h["radius"], depth_mm=h["axial_length"])
                               for r, h in deep],
                    detail=f"deepest {hole['axial_length']:g} mm at {2 * hole['radius']:g} mm diameter "
                           f"({worst:.1f}:1)",
                    remediation="Shorten the hole, widen it, or drill from both sides; past 8:1 needs gun drilling.")


def _cnc_pocket(facts: dict[str, Any], t: Mapping[str, float]) -> dict[str, Any]:
    warn, fail = t["pocket_depth_ratio_warn"], t["pocket_depth_ratio_fail"]
    threshold = {"warn_above": warn, "fail_above": fail}
    corners = [c for c in facts.get("cylinders") or [] if not c["hole"] and _vertical(c["axis"])]
    if not corners:
        sharp = sum(1 for e in facts.get("concave_edges") or [] if e["kind"] == "vertical")
        detail = ("pocket corners are sharp (see internal_corners); no corner radius to compare depth with"
                  if sharp else "no filleted internal pocket corners")
        return _finding("pocket_depth_ratio", PASS, EXACT, measured=None, unit="depth:corner radius",
                        threshold=threshold, detail=detail)
    ratios = [(c["axial_length"] / c["radius"], c) for c in corners]
    worst, corner = max(ratios, key=lambda r: r[0])
    deep = sorted((r for r in ratios if r[0] > warn), key=lambda r: -r[0])
    return _finding("pocket_depth_ratio", _above(worst, warn, fail), EXACT, measured=worst,
                    unit="depth:corner radius", threshold=threshold, count=len(deep),
                    locations=[_loc(c["at"], r, depth_mm=c["axial_length"], radius_mm=c["radius"]) for r, c in deep],
                    detail=f"deepest corner {corner['axial_length']:g} mm at R{corner['radius']:g} mm ({worst:.1f}:1)",
                    remediation="Make the pocket shallower or its corner radii larger; long-reach tools deflect "
                                "and chatter.")


def _cnc_access(facts: dict[str, Any]) -> dict[str, Any]:
    """+Z / -Z reachability per face from sample-point rays."""
    import numpy as np

    triangles, _deflection = _mesh(facts)
    zmin = float(facts["summary"]["bbox"][2])

    def stock_bottom(face: dict[str, Any]) -> bool:
        n = face.get("normal")
        return n is not None and float(n[2]) < -0.999 and float(face["zmax"]) <= zmin + _PLATE_TOL_MM

    faces = [f for f in facts.get("faces") or [] if f.get("samples") and not stock_bottom(f)]
    samples = [(int(f["i"]), s) for f in faces for s in f["samples"]]
    budget = _ray_budget(len(triangles)) // 2
    if not budget or not samples:
        return _finding("tool_access_3axis", WARN, SAMPLED, measured=None, unit="faces", threshold=None,
                        detail="tool access not screened (mesh too dense for the ray budget)",
                        remediation="Check tool access in your CAM software.")
    samples = _thin(samples, budget)
    pts = np.asarray([s[:3] for _i, s in samples], dtype=float)
    nrm = np.asarray([s[3:6] for _i, s in samples], dtype=float)
    origins = pts + nrm * _RAY_OFFSET_MM
    up = np.tile([0.0, 0.0, 1.0], (len(pts), 1))
    plus = (nrm[:, 2] > -0.01) & ~np.isfinite(first_hits(triangles, origins, up, t_min=1e-3))
    minus = (nrm[:, 2] < 0.01) & ~np.isfinite(first_hits(triangles, origins, -up, t_min=1e-3))
    per_face: dict[int, list[tuple[bool, bool, Any]]] = {}
    for (fi, _s), p_ok, m_ok, at in zip(samples, plus, minus, pts, strict=True):
        per_face.setdefault(fi, []).append((bool(p_ok), bool(m_ok), at))
    flip: list[tuple[int, Any]] = []
    undercut: list[tuple[int, Any]] = []
    for fi, rows in per_face.items():
        if all(p for p, _m, _a in rows):
            continue
        blocked = [a for p, m, a in rows if not p and not m]
        (undercut if blocked else flip).append((fi, blocked[0] if blocked else rows[0][2]))
    count = f"{len(samples)} sample points on {len(per_face)} faces, rays along +Z and -Z"
    if undercut:
        return _finding("tool_access_3axis", FAIL, SAMPLED, measured=len(undercut), unit="faces", threshold=None,
                        count=len(undercut), locations=[_loc(at, face=fi) for fi, at in undercut],
                        detail=f"{len(undercut)} face(s) reachable from neither +Z nor -Z: a true undercut "
                               f"({count}; not a tool-holder collision simulation)",
                        remediation="Redesign the undercut, or plan a 4/5-axis setup or side-cutting tool "
                                    "(T-slot / lollipop cutter) with your machinist.")
    if flip:
        return _finding("tool_access_3axis", WARN, SAMPLED, measured=len(flip), unit="faces", threshold=None,
                        count=len(flip), locations=[_loc(at, face=fi) for fi, at in flip],
                        detail=f"{len(flip)} face(s) face away from +Z or are covered from above; a second setup "
                               f"flipped to -Z reaches them ({count})",
                        remediation="Plan two setups (+Z then -Z) or move the feature to the top side.")
    return _finding("tool_access_3axis", PASS, SAMPLED, measured=0, unit="faces", threshold=None,
                    detail=f"every face is reachable from +Z ({count}; not a tool-holder collision simulation)")


# --- metal LPBF --------------------------------------------------------------------------


def _lpbf_trapped(facts: dict[str, Any]) -> dict[str, Any]:
    voids = int(facts["summary"].get("void_shells") or 0)
    inner = [f for f in facts.get("faces") or [] if not f.get("outer") and f.get("samples")]
    locs = [_loc(f["samples"][0][:3], face=f["i"]) for f in inner[:1]] if inner else []
    if voids:
        return _finding("trapped_powder", FAIL, EXACT, measured=voids, unit="sealed voids",
                        threshold={"fail_above": 0}, count=voids, locations=locs,
                        detail=f"{voids} sealed internal cavit{'y' if voids == 1 else 'ies'} (extra B-rep shell): "
                               "unsintered powder cannot be removed",
                        remediation="Add at least two depowdering holes (2 mm or larger) into each cavity, or make "
                                    "the region solid.")
    return _finding("trapped_powder", PASS, EXACT, measured=0, unit="sealed voids", threshold={"fail_above": 0},
                    detail="no sealed internal cavities (one shell per solid)")


def _lpbf_overhang(facts: dict[str, Any], t: Mapping[str, float]) -> dict[str, Any]:
    warn, fail = t["overhang_warn_deg"], t["overhang_fail_deg"]
    threshold = {"warn_below_deg": warn, "fail_below_deg": fail}
    zmin = float(facts["summary"]["bbox"][2])
    worst: tuple[float, str, Any, int] | None = None
    flagged: list[tuple[float, Any, int]] = []
    for face in facts.get("faces") or []:
        if not face.get("outer") or float(face["zmax"]) <= zmin + _PLATE_TOL_MM:
            continue  # internal void faces are trapped_powder's; build-plate faces need no support
        candidates: list[tuple[float, Any]] = []
        if face.get("normal") is not None:  # planar: one exact angle
            nz = float(face["normal"][2])
            above = [s for s in face.get("samples") or [] if s[2] > zmin + _PLATE_TOL_MM]
            if nz < -1e-6 and above:
                candidates.append((math.degrees(math.acos(min(1.0, -nz))), above[0][:3]))
            method = EXACT
        else:
            for s in face.get("samples") or []:
                if s[5] < -1e-6 and s[2] > zmin + _PLATE_TOL_MM:
                    candidates.append((math.degrees(math.acos(min(1.0, -s[5]))), s[:3]))
            method = SAMPLED
        if not candidates:
            continue
        angle, at = min(candidates, key=lambda c: c[0])
        if angle < warn:
            flagged.append((angle, at, int(face["i"])))
        if worst is None or angle < worst[0] - 1e-9 or (abs(angle - worst[0]) <= 1e-9 and method == EXACT):
            worst = (angle, method, at, int(face["i"]))
    if worst is None:
        return _finding("overhangs", PASS, EXACT, measured=None, unit="deg from horizontal", threshold=threshold,
                        detail="no downward-facing surfaces above the build plate")
    angle, method, _at, _fi = worst
    flagged.sort(key=lambda f: f[0])
    status = _below(angle, warn, fail)
    detail = (f"steepest down-skin {angle:.1f} deg from horizontal; {len(flagged)} face(s) under {warn:g} deg"
              if flagged else f"shallowest down-skin {angle:.1f} deg from horizontal: self-supporting")
    return _finding("overhangs", status, method, measured=angle, unit="deg from horizontal", threshold=threshold,
                    count=len(flagged), locations=[_loc(at, a, face=fi) for a, at, fi in flagged], detail=detail,
                    remediation=f"Reorient the part or redesign down-facing surfaces to at least {warn:g} deg from "
                                "horizontal (chamfers instead of flat ledges); otherwise plan metal supports and "
                                "stress relief.")


def _lpbf_channels(facts: dict[str, Any], t: Mapping[str, float]) -> dict[str, Any]:
    warn, fail = t["channel_warn_mm"], t["channel_fail_mm"]
    threshold = {"warn_below": warn, "fail_below": fail}
    holes = _holes(facts)
    if not holes:
        return _finding("channels", PASS, EXACT, measured=None, unit="mm", threshold=threshold,
                        detail="no cylindrical channels or holes")
    smallest = min(2 * h["radius"] for h in holes)
    small = sorted((h for h in holes if 2 * h["radius"] < warn), key=lambda h: h["radius"])
    return _finding("channels", _below(smallest, warn, fail), EXACT, measured=smallest, unit="mm",
                    threshold=threshold, count=len(small), locations=[_loc(h["at"], 2 * h["radius"]) for h in small],
                    detail=f"{len(holes)} cylindrical channel(s) / hole(s), smallest {smallest:g} mm diameter",
                    remediation=f"Open channels and depowdering holes to at least {warn:g} mm so powder can be "
                                "evacuated and the bore does not close up.")


def _lpbf_envelope(facts: dict[str, Any], envelope: tuple[float, float, float]) -> dict[str, Any]:
    x, y, z = (float(v) for v in facts["summary"]["size_mm"])
    ex, ey, ez = envelope
    fits = z <= ez and ((x <= ex and y <= ey) or (y <= ex and x <= ey))
    detail = f"{x:g} x {y:g} x {z:g} mm in {ex:g} x {ey:g} x {ez:g} mm"
    return _finding("build_envelope", PASS if fits else FAIL, EXACT, measured=max(x, y, z), unit="mm",
                    threshold={"envelope_mm": [ex, ey, ez]}, detail=detail + ("" if fits else ": does not fit"),
                    remediation="Split the part, reorient it, or choose a larger-format machine.")


# --- report ------------------------------------------------------------------------------


def evaluate_facts(
    facts: dict[str, Any],
    process: str,
    *,
    thresholds: Mapping[str, float] | None = None,
    envelope_mm: tuple[float, float, float] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """The DFM report for B-rep ``facts`` (``brep_facts.extract_brep_facts``)."""
    profile = get_process(process)
    unknown = sorted(set(thresholds or {}) - set(profile.thresholds))
    if unknown:
        raise KeyError(f"unknown threshold(s) for {profile.id}: {', '.join(unknown)}; "
                       f"known: {', '.join(profile.thresholds)}")
    t = {**profile.thresholds, **{k: float(v) for k, v in (thresholds or {}).items()}}
    findings = [_integrity(facts)]
    if profile.family == "cnc_subtractive":
        findings += [
            _cnc_corners(facts, t),
            _cnc_hole_diameter(facts, t),
            _cnc_hole_depth(facts, t),
            _cnc_pocket(facts, t),
            _wall_check(facts, t["wall_warn_mm"], t["wall_fail_mm"]),
            _cnc_access(facts),
        ]
    else:
        envelope = envelope_mm or profile.envelope_mm or (250.0, 250.0, 300.0)
        findings += [
            _lpbf_trapped(facts),
            _lpbf_overhang(facts, t),
            _wall_check(facts, t["wall_warn_mm"], t["wall_fail_mm"]),
            _lpbf_channels(facts, t),
            _lpbf_envelope(facts, envelope),
        ]
    status = max((f["status"] for f in findings), key=_RANK.__getitem__)
    failed = status == FAIL or (strict and status == WARN)
    summary = facts["summary"]
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": "tolercad dfm",
        "process": profile.id,
        "process_name": profile.display_name,
        "axis": facts.get("axis_label", "+z"),
        "frame": f"coordinates are in the analysis frame: the {profile.direction} is +Z",
        "status": status,
        "strict": strict,
        "exit_code": 1 if failed else 0,
        "gcode_allowed": False,
        "gcode_export": GCODE_BLOCKED,
        "gcode_refusal": GCODE_REFUSAL_MESSAGE,
        "llm_calls": 0,
        "network_calls": 0,
        "engine": {"name": "FreeCADCmd", "version": facts.get("freecad_version"), "path": facts.get("freecadcmd")},
        "source": facts.get("source"),
        "thresholds": t,
        "part_summary": {
            "bbox_mm": summary["bbox"],
            "size_mm": summary["size_mm"],
            "volume_mm3": round(float(summary["volume_mm3"]), 3),
            "area_mm2": round(float(summary.get("area_mm2") or 0.0), 3),
            "solids": summary["solids"],
            "shells": summary["shells"],
            "void_shells": summary.get("void_shells", 0),
            "faces": summary["faces"],
            "edges": summary.get("edges"),
            "valid": summary["valid"],
            "closed": summary["closed"],
        },
        "counts": {s: sum(1 for f in findings if f["status"] == s) for s in (PASS, WARN, FAIL)},
        "findings": findings,
    }


def analyze_step(
    step_path: str | Path,
    process: str,
    *,
    axis: str = "+z",
    thresholds: Mapping[str, float] | None = None,
    envelope_mm: tuple[float, float, float] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Run the B-rep DFM pre-flight on a STEP file (a part exported from a
    CAD session works the same). Raises ``KeyError`` for an unknown process
    or threshold and ``brep_facts.BrepFactsError`` when FreeCAD can't read
    the file."""
    get_process(process)
    from dana.plugins.freecad.brep_facts import extract_brep_facts

    facts = extract_brep_facts(step_path, axis=axis)
    return evaluate_facts(facts, process, thresholds=thresholds, envelope_mm=envelope_mm, strict=strict)


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    return f"{value:g}" if isinstance(value, float) else str(value)


def _threshold_text(threshold: dict[str, Any] | None, unit: str) -> str:
    if not threshold:
        return ""
    names = {"warn_below": "warn <", "fail_below": "fail <", "warn_above": "warn >", "fail_above": "fail >",
             "warn_below_deg": "warn <", "fail_below_deg": "fail <"}
    parts = [f"{names[k]} {v:g}" for k, v in threshold.items() if k in names]
    if "envelope_mm" in threshold:
        parts.append("envelope " + " x ".join(f"{v:g}" for v in threshold["envelope_mm"]) + " mm")
    return ", ".join(parts)


def format_report(report: dict[str, Any]) -> str:
    """The scannable text summary ``tolercad dfm`` prints."""
    s = report["part_summary"]
    size = " x ".join(f"{v:g}" for v in s["size_mm"])
    lines = [
        f"TolerCAD DFM - {report['process']} ({report['process_name']}; axis {report['axis']})",
        f"Part:   {report.get('source') or '-'}",
        f"        {size} mm, {s['volume_mm3']:g} mm^3, {s['solids']} solid(s), {s['shells']} shell(s), "
        f"{s['faces']} faces",
        f"Engine: FreeCADCmd {report['engine'].get('version') or '?'} B-rep, 0 LLM calls, no network",
        "",
    ]
    for f in report["findings"]:
        tag = f"[{f['status'].upper()}]"
        measured = f"{_fmt(f['measured'])} {f['unit']}" if f["measured"] is not None else "-"
        lines.append(f"{tag:<7}{f['check']:<20}{measured:<26}{_threshold_text(f['threshold'], f['unit']):<30} "
                     f"{f['method']}")
        lines.append(f"{'':27}{f['detail']}")
        for loc in f["locations"][:3]:
            extra = ", ".join(f"{k}={_fmt(v)}" for k, v in loc.items() if k != "at")
            lines.append(f"{'':27}at ({', '.join(f'{c:g}' for c in loc['at'])})" + (f"  {extra}" if extra else ""))
        if f["remediation"]:
            lines.append(f"{'':27}-> {f['remediation']}")
    c = report["counts"]
    lines += [
        "",
        f"G-code export: {report['gcode_export']}",
        "  TolerCAD never writes CNC toolpaths or metal-laser G-code; hand the .STEP and this report to a",
        "  machine shop or certified CAM / build-prep software (Mastercam, Fusion CAM, EOSPRINT, Magics).",
    ]
    if report.get("gcode_request"):
        lines.append(f"  Requested G-code was REFUSED: {report['gcode_request']['reason']}")
    lines.append(
        f"Result: {report['status'].upper()} ({c[PASS]} pass, {c[WARN]} warn, {c[FAIL]} fail)"
        f"{' [strict]' if report['strict'] else ''} -> exit {report['exit_code']}"
    )
    return "\n".join(lines)


def format_processes() -> str:
    lines = []
    for p in PROCESSES.values():
        lines.append(f"{p.id}: {p.display_name} ({p.direction} +Z by default)")
        for key, value in p.thresholds.items():
            lines.append(f"    {key} = {value:g}")
        if p.envelope_mm:
            lines.append(f"    envelope_mm = {' x '.join(f'{v:g}' for v in p.envelope_mm)}")
        lines += [f"    note: {n}" for n in p.notes]
        lines.append("    G-code: BLOCKED (STEP + DFM report only)")
    return "\n".join(lines)


__all__ = (
    "EXACT",
    "GCODE_BLOCKED",
    "GCODE_REFUSAL_MESSAGE",
    "PROCESSES",
    "SAMPLED",
    "SCHEMA_VERSION",
    "ProcessProfile",
    "analyze_step",
    "evaluate_facts",
    "first_hits",
    "format_processes",
    "format_report",
    "gcode_refusal",
    "get_process",
    "list_processes",
)
