"""Exact B-rep facts for process DFM (CNC / metal LPBF), read in FreeCADCmd.

``extract_brep_facts(step_path, axis)`` loads a STEP file headlessly in
FreeCADCmd (through ``engine._run_freecad_script``, so it gets the same
throwaway HOME / nss_wrapper handling on Linux and in Docker) and returns
plain JSON facts. Nothing is written next to the STEP file or into the
workspace: the facts go to a temporary file that is deleted after reading.

The part is first turned so that ``axis`` (the CNC tool axis or the LPBF
build direction) points along +Z; every coordinate in the facts is in that
analysis frame.

Facts, and how each is measured:

* ``summary``: bounding box, volume, area, solid / shell / face / edge
  counts, ``isValid()`` / ``isClosed()`` and ``void_shells`` (shells other
  than each solid's ``OuterShell``: sealed internal cavities). Exact.
* ``faces``: per face the surface type, area, z range, whether it is on an
  outer shell, the exact normal of a planar face, and up to 25 sample points
  with their exact surface normals (a 5 x 5 grid in the face's parameter
  range, kept only where the point lies on the trimmed face).
* ``cylinders``: concave cylindrical faces (normal points at the axis:
  holes and internal fillets) grouped by coaxial surface. A group whose
  angular spans add up to 360 degrees is a hole. Radius, axis and axial
  length are exact.
* ``concave_edges``: edges whose two faces meet at a non-tangent internal
  (concave) angle, classified ``vertical`` (along the axis: wall to wall),
  ``floor_wall`` or ``other``. Exact.
* ``plane_pair_min``: the thinnest material between two anti-parallel
  planar faces that face away from each other, overlap, and have material
  at the midpoint (``isInside``). Exact for planar walls.
* ``mesh``: a tessellation (linear deflection ``deflection`` mm) that the
  caller ray-casts for the sampled wall-thickness and tool-access screens.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

AXES: dict[str, tuple[float, float, float]] = {
    "+z": (0.0, 0.0, 1.0),
    "-z": (0.0, 0.0, -1.0),
    "+x": (1.0, 0.0, 0.0),
    "-x": (-1.0, 0.0, 0.0),
    "+y": (0.0, 1.0, 0.0),
    "-y": (0.0, -1.0, 0.0),
}
DEFAULT_DEFLECTION_MM = 0.02
DEFAULT_TIMEOUT_S = 300.0
STEP_SUFFIXES = (".step", ".stp")

# Runs inside FreeCADCmd. ASCII only; reads its arguments from the
# environment and writes one JSON document to TOLERCAD_DFM_OUT.
_SCRIPT = r'''
import json
import math
import os

import FreeCAD as App
import Part

V = App.Vector
SRC = os.environ["TOLERCAD_DFM_IN"]
OUT = os.environ["TOLERCAD_DFM_OUT"]
AXIS = [float(c) for c in os.environ["TOLERCAD_DFM_AXIS"].split(",")]
DEFLECTION = float(os.environ.get("TOLERCAD_DFM_DEFLECTION") or "0.02")
GRID = 5
ON_FACE_TOL = 1e-4


def vec(v):
    return [round(v.x, 6), round(v.y, 6), round(v.z, 6)]


def unit(v):
    length = v.Length
    return V(v.x / length, v.y / length, v.z / length) if length > 1e-12 else V(0, 0, 0)


shape = Part.Shape()
shape.read(SRC)
target = V(0, 0, 1)
source = V(*AXIS)
if (source - target).Length > 1e-9:
    rot = App.Rotation(source, target)
    shape = shape.copy()
    shape.transformShape(App.Placement(V(), rot).toMatrix())

solids = list(shape.Solids)
bb = shape.BoundBox
faces = list(shape.Faces)
face_index = {}
for i, f in enumerate(faces):
    face_index.setdefault(f.hashCode(), []).append(i)


def index_of(f):
    for i in face_index.get(f.hashCode(), []):
        if faces[i].isSame(f):
            return i
    return -1


outer = set()
void_shells = 0
for solid in solids:
    outer_shell = solid.OuterShell
    for f in outer_shell.Faces:
        outer.add(index_of(f))
    void_shells += sum(1 for sh in solid.Shells if not sh.isSame(outer_shell))
if not solids:
    outer = set(range(len(faces)))


def on_face(f, p):
    return f.distToShape(Part.Vertex(p))[0] <= ON_FACE_TOL


def samples_of(f):
    u0, u1, v0, v1 = f.ParameterRange
    out = []
    grid = GRID if len(faces) <= 300 else 3
    for a in range(grid):
        for b in range(grid):
            u = u0 + (u1 - u0) * (a + 0.5) / grid
            v = v0 + (v1 - v0) * (b + 0.5) / grid
            p = f.valueAt(u, v)
            if not on_face(f, p):
                continue
            n = f.normalAt(u, v)
            out.append(vec(p) + vec(n))
    if not out:
        p = f.CenterOfMass
        u, v = f.Surface.parameter(p)
        q = f.valueAt(u, v)
        if on_face(f, q):
            out.append(vec(q) + vec(f.normalAt(u, v)))
    return out


face_facts = []
cyl_faces = []
for i, f in enumerate(faces):
    surface = f.Surface
    kind = type(surface).__name__
    fb = f.BoundBox
    info = {"i": i, "type": kind, "area": round(f.Area, 6), "zmin": round(fb.ZMin, 6),
            "zmax": round(fb.ZMax, 6), "outer": i in outer, "samples": samples_of(f)}
    u0, u1, v0, v1 = f.ParameterRange
    if kind == "Plane":
        info["normal"] = vec(f.normalAt((u0 + u1) / 2, (v0 + v1) / 2))
    elif kind == "Cylinder":
        axis = unit(surface.Axis)
        center = surface.Center
        um = (u0 + u1) / 2
        p = f.valueAt(um, (v0 + v1) / 2)
        n = f.normalAt(um, (v0 + v1) / 2)
        rel = p - center
        radial = rel - axis * rel.dot(axis)
        concave = n.dot(radial) < 0
        info["radius"] = round(surface.Radius, 6)
        info["concave"] = bool(concave)
        if concave:
            # A canonical axis line: direction with a positive leading
            # component, and its foot point nearest the origin.
            comps = [axis.x, axis.y, axis.z]
            lead = next(c for c in comps if abs(c) > 1e-9)
            if lead < 0:
                axis = axis * -1
            foot = center - axis * center.dot(axis)
            ends = [(f.valueAt(um, v) - foot).dot(axis) for v in (v0, v1)]
            cyl_faces.append({"i": i, "radius": surface.Radius, "axis": axis, "foot": foot,
                              "span": abs(u1 - u0), "lo": min(ends), "hi": max(ends)})
    face_facts.append(info)

groups = {}
for c in cyl_faces:
    a, ft = c["axis"], c["foot"]
    key = (round(c["radius"], 4), round(a.x, 4), round(a.y, 4), round(a.z, 4),
           round(ft.x, 3), round(ft.y, 3), round(ft.z, 3))
    groups.setdefault(key, []).append(c)
cylinders = []
for members in groups.values():
    first = members[0]
    span = sum(m["span"] for m in members)
    lo = min(m["lo"] for m in members)
    hi = max(m["hi"] for m in members)
    a, ft = first["axis"], first["foot"]
    mid = ft + a * ((lo + hi) / 2)
    zs = [faces[m["i"]].BoundBox for m in members]
    cylinders.append({
        "faces": [m["i"] for m in members],
        "radius": round(first["radius"], 6),
        "axis": vec(a),
        "span_deg": round(math.degrees(span), 3),
        "hole": span >= 2 * math.pi - 1e-3,
        "axial_length": round(hi - lo, 6),
        "at": vec(mid),
        "zmin": round(min(z.ZMin for z in zs), 6),
        "zmax": round(max(z.ZMax for z in zs), 6),
    })

edge_faces = {}
for fi, f in enumerate(faces):
    for e in f.Edges:
        bucket = edge_faces.setdefault(e.hashCode(), [])
        for entry in bucket:
            if entry[0].isSame(e):
                if fi not in entry[1]:
                    entry[1].append(fi)
                break
        else:
            bucket.append((e, [fi]))


def normal_at(f, p):
    u, v = f.Surface.parameter(p)
    return unit(f.normalAt(u, v))


concave_edges = []
for bucket in edge_faces.values():
    for e, owners in bucket:
        if len(owners) != 2 or e.Length < 1e-6:
            continue
        f1, f2 = faces[owners[0]], faces[owners[1]]
        tm = (e.FirstParameter + e.LastParameter) / 2
        p = e.valueAt(tm)
        try:
            t = unit(e.tangentAt(tm))
            n1, n2 = normal_at(f1, p), normal_at(f2, p)
        except Exception:
            continue
        if n1.dot(n2) > math.cos(math.radians(5)):
            continue  # tangent (a fillet running into a face)
        d1 = unit(n1.cross(t))
        if f1.distToShape(Part.Vertex(p + d1 * 0.01))[0] > 0.002:
            d1 = d1 * -1
        if n2.dot(d1) <= 0.05:
            continue  # convex
        air_angle = 180.0 - math.degrees(math.acos(max(-1.0, min(1.0, n1.dot(n2)))))
        if abs(t.z) > 0.98:
            kind = "vertical"
        elif (n1.z > 0.98 and abs(n2.z) < 0.05) or (n2.z > 0.98 and abs(n1.z) < 0.05):
            kind = "floor_wall"
        else:
            kind = "other"
        concave_edges.append({"faces": owners, "kind": kind, "length": round(e.Length, 6),
                              "at": vec(p), "air_angle_deg": round(air_angle, 3)})

planes = []
for info in face_facts:
    if info["type"] == "Plane" and info["samples"]:
        pts = [V(s[0], s[1], s[2]) for s in info["samples"]]
        planes.append((info["i"], V(*info["normal"]), pts))


def material_between(ia, na, pts_a, ib, pts_b, gap):
    """A point halfway across the gap, over both faces, inside the solid:
    from interior sample points of either face projected across, so a
    contact that only touches along a boundary edge is not taken."""
    for src, dst, normal in ((pts_a, faces[ib], na), (pts_b, faces[ia], na * -1)):
        for p in src:
            q = p - normal * gap
            if dst.distToShape(Part.Vertex(q))[0] <= ON_FACE_TOL:
                mid = p - normal * (gap / 2)
                if shape.isInside(mid, 1e-6, False):
                    return mid
    return None


best = None
for a in range(len(planes)):
    ia, na, pts_a = planes[a]
    for b in range(a + 1, len(planes)):
        ib, nb, pts_b = planes[b]
        if na.dot(nb) > -0.9999:
            continue
        gap = -(pts_b[0] - pts_a[0]).dot(na)
        if gap <= 1e-6 or (best is not None and gap >= best["gap"]):
            continue
        dist = faces[ia].distToShape(faces[ib])[0]
        if abs(dist - gap) > 1e-4:
            continue
        mid = material_between(ia, na, pts_a, ib, pts_b, gap)
        if mid is None:
            continue
        best = {"gap": round(gap, 6), "at": vec(mid), "faces": [ia, ib]}

points, triangles = shape.tessellate(DEFLECTION)
mesh = {"vertices": [round(c, 6) for p in points for c in (p.x, p.y, p.z)],
        "triangles": [k for t in triangles for k in t]}

facts = {
    "ok": True,
    "freecad_version": ".".join(App.Version()[:3]),
    "axis": AXIS,
    "deflection_mm": DEFLECTION,
    "summary": {
        "bbox": [round(bb.XMin, 6), round(bb.YMin, 6), round(bb.ZMin, 6),
                 round(bb.XMax, 6), round(bb.YMax, 6), round(bb.ZMax, 6)],
        "size_mm": [round(bb.XLength, 6), round(bb.YLength, 6), round(bb.ZLength, 6)],
        "volume_mm3": round(shape.Volume, 6),
        "area_mm2": round(shape.Area, 6),
        "solids": len(solids),
        "shells": len(shape.Shells),
        "void_shells": void_shells,
        "faces": len(faces),
        "edges": len(shape.Edges),
        "valid": bool(shape.isValid()),
        "closed": bool(solids) and all(s.isClosed() for s in solids),
    },
    "faces": face_facts,
    "cylinders": cylinders,
    "concave_edges": concave_edges,
    "plane_pair_min": best,
    "mesh": mesh,
}
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump(facts, fh)
print("TOLERCAD_BREP_FACTS_OK")
'''


class BrepFactsError(RuntimeError):
    """The STEP file could not be analysed (no FreeCAD, unreadable file, ...)."""


def extract_brep_facts(
    step_path: str | Path,
    *,
    axis: str = "+z",
    deflection_mm: float = DEFAULT_DEFLECTION_MM,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    """The B-rep facts of ``step_path`` with ``axis`` turned to +Z. Raises
    ``BrepFactsError`` when FreeCADCmd is missing or the file can't be read."""
    from dana.plugins.freecad import engine

    path = Path(step_path)
    if path.suffix.lower() not in STEP_SUFFIXES:
        raise BrepFactsError(f"{path.name} is not a STEP file ({', '.join(STEP_SUFFIXES)})")
    if not path.is_file():
        raise BrepFactsError(f"no such file: {path}")
    key = axis.strip().lower()
    if key not in AXES:
        raise BrepFactsError(f"axis must be one of {', '.join(AXES)}, not {axis!r}")
    cmd = engine.detect_freecadcmd()
    if not cmd:
        raise BrepFactsError("FreeCADCmd (FreeCAD 1.1) was not found; run `tolercad doctor` for install steps")
    fd, out_name = tempfile.mkstemp(prefix="tolercad_dfm_", suffix=".json")
    os.close(fd)
    out = Path(out_name)
    try:
        result = engine._run_freecad_script(
            _SCRIPT,
            timeout=timeout,
            require_marker=False,
            extra_env={
                "TOLERCAD_DFM_IN": str(path.resolve()),
                "TOLERCAD_DFM_OUT": str(out),
                "TOLERCAD_DFM_AXIS": ",".join(f"{c:g}" for c in AXES[key]),
                "TOLERCAD_DFM_DEFLECTION": f"{deflection_mm:g}",
            },
        )
        text = out.read_text(encoding="utf-8") if out.is_file() else ""
        if not result.get("ok") or "TOLERCAD_BREP_FACTS_OK" not in (result.get("stdout") or "") or not text:
            detail = (result.get("error") or result.get("stderr") or "no facts written").strip().splitlines()
            raise BrepFactsError(f"FreeCADCmd could not analyse {path.name}: {' '.join(detail[-3:])}")
        facts: dict[str, Any] = json.loads(text)
    finally:
        out.unlink(missing_ok=True)
    facts["source"] = str(path)
    facts["freecadcmd"] = str(cmd)
    facts["axis_label"] = key
    return facts


__all__ = ("AXES", "BrepFactsError", "DEFAULT_DEFLECTION_MM", "STEP_SUFFIXES", "extract_brep_facts")
