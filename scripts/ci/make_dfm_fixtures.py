"""Write the four process-DFM STEP fixtures into a folder, on real FreeCAD.

    python scripts/ci/make_dfm_fixtures.py OUT_DIR

The same parts as tests/plugins/manufacturing/test_process_dfm_live.py:
``cnc_clean`` (passes 3-axis CNC), ``cnc_unmachinable`` (fails it),
``lpbf_chamfered`` (passes metal LPBF) and ``lpbf_sealed_overhang`` (fails
it). The Docker CI workflow mounts this script into the image and runs it
with the image's Python, so FreeCADCmd goes through dana's launcher (which
preloads nss_wrapper for a ``--user`` uid the image does not know)."""

from __future__ import annotations

import sys
from pathlib import Path

FIXTURES = r'''
import math
import os

import FreeCAD as App
import Part

V = App.Vector
OUT = os.environ["TOLERCAD_FIXTURE_DIR"]


def save(shape, name):
    shape.exportStep(os.path.join(OUT, name + ".step"))


plate = Part.makeBox(48, 38, 10)
pocket = Part.makeBox(40, 30, 6, V(4, 4, 4))
vertical = [e for e in pocket.Edges if abs(e.tangentAt(e.FirstParameter).z) > 0.99]
pocket = pocket.makeFillet(3.0, vertical)
save(plate.cut(pocket).cut(Part.makeCylinder(2.5, 10, V(24, 19, 0))).removeSplitter(), "cnc_clean")

block = Part.makeBox(60, 40, 20)
block = block.cut(Part.makeBox(20, 20, 8, V(5, 5, 12)))
block = block.cut(Part.makeCylinder(0.6, 15, V(40, 10, 5)))
block = block.cut(Part.makeBox(25, 14.5, 10, V(30, 25, 10)))
save(block.removeSplitter(), "cnc_unmachinable")

hollow = Part.makeBox(40, 40, 30).cut(Part.makeBox(36, 36, 26, V(2, 2, 2)))
rise = 15 * math.tan(math.radians(25))
profile = Part.makePolygon([V(40, 10, 10), V(55, 10, 10 + rise), V(55, 10, 20), V(40, 10, 20), V(40, 10, 10)])
save(hollow.fuse(Part.Face(profile).extrude(V(0, 20, 0))).removeSplitter(), "lpbf_sealed_overhang")

inset = 5.0
h = inset * math.tan(math.radians(55))
xz = Part.Face(Part.makePolygon([V(inset, 0, 0), V(50 - inset, 0, 0), V(50, 0, h), V(50, 0, 30), V(0, 0, 30),
                                 V(0, 0, h), V(inset, 0, 0)])).extrude(V(0, 50, 0))
yz = Part.Face(Part.makePolygon([V(0, inset, 0), V(0, 50 - inset, 0), V(0, 50, h), V(0, 50, 30), V(0, 0, 30),
                                 V(0, 0, h), V(0, inset, 0)])).extrude(V(50, 0, 0))
save(xz.common(yz).removeSplitter(), "lpbf_chamfered")
print("TOLERCAD_FIXTURES_OK")
'''
NAMES = ("cnc_clean", "cnc_unmachinable", "lpbf_chamfered", "lpbf_sealed_overhang")


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: make_dfm_fixtures.py OUT_DIR", file=sys.stderr)
        return 2
    from dana.plugins.freecad import engine

    out = Path(argv[0])
    out.mkdir(parents=True, exist_ok=True)
    result = engine._run_freecad_script(FIXTURES, timeout=300, require_marker=False,
                                        extra_env={"TOLERCAD_FIXTURE_DIR": str(out)})
    missing = [name for name in NAMES if not (out / f"{name}.step").is_file()]
    if not result.get("ok") or "TOLERCAD_FIXTURES_OK" not in str(result.get("stdout")) or missing:
        print(f"fixture build failed: {result.get('error')} (missing: {missing})", file=sys.stderr)
        return 1
    for name in NAMES:
        print(f"{name}.step {(out / f'{name}.step').stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
