"""Rebuild ``nema17_31mm_session.json`` from scratch on real FreeCAD 1.1.

Runs the same four tool handlers the TolerCAD agent calls (0 LLM calls) and
saves their call log the way a TolerCAD session stores it, minus machine
paths and wall-clock timestamps, so the file is reproducible:

    python examples/nema17_bracket/build_session.py [out.json]

Geometry (all mm, origin at the pilot bore's centre, Z up):
  call 0  create_freecad_sketch   44 x 44 outline, R3 outer corners (XY plane)
  call 1  create_freecad_pad      5.0 thick
  call 2  feature_on_face (top)   pilot bore R11.25 (D22.50), through
  call 3  feature_on_face (top)   4 x R1.70 (D3.40, M3 clearance) on a
                                  31.00 x 31.00 square, through
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

HALF = 22.0  # 44 x 44 mm outer frame
CORNER_R = 3.0
THICKNESS = 5.0
PILOT_R = 11.25  # 22.0 mm NEMA-17 boss + 0.25 mm per side
BOLT_R = 1.7  # M3 clearance, D3.40
BOLT_HALF_PITCH = 15.5  # 31.00 mm square

DESCRIPTION = (
    "Stock NEMA-17 faceplate: 44 x 44 x 5 mm, R3 corners, D22.50 pilot bore and four D3.40 M3 "
    "clearance holes on the standard 31.00 mm square (built on FreeCAD 1.1)"
)


def outline() -> list[dict[str, Any]]:
    """A 44 x 44 square with R3 corners, centred on the origin: 4 lines + 4 arcs."""
    a, s = HALF, HALF - CORNER_R
    lines = [((-s, -a), (s, -a)), ((a, -s), (a, s)), ((s, a), (-s, a)), ((-a, s), (-a, -s))]
    arcs = [((s, -s), -90.0, 0.0), ((s, s), 0.0, 90.0), ((-s, s), 90.0, 180.0), ((-s, -s), 180.0, 270.0)]
    geometry: list[dict[str, Any]] = [{"type": "line", "start": list(p), "end": list(q)} for p, q in lines]
    geometry += [{"type": "arc", "center": list(c), "radius": CORNER_R, "start_angle": a1, "end_angle": a2}
                 for c, a1, a2 in arcs]
    return geometry


CALLS: list[tuple[str, dict[str, Any]]] = [
    ("create_freecad_sketch", {"name": "Outline", "plane": "XY", "geometry": outline()}),
    ("create_freecad_pad", {"sketch_name": "Outline", "length": THICKNESS}),
    ("create_freecad_feature_on_face", {
        "object_name": "Pad", "name": "PilotBore", "face": "top", "operation": "cut", "shape": "circle",
        "radius": PILOT_R, "extent": THICKNESS, "u": 0.0, "v": 0.0}),
    ("create_freecad_feature_on_face", {
        "object_name": "PilotBore", "name": "Nema17Plate", "face": "top", "operation": "cut", "shape": "circle",
        "radius": BOLT_R, "extent": THICKNESS,
        "positions": [[-BOLT_HALF_PITCH, -BOLT_HALF_PITCH], [BOLT_HALF_PITCH, -BOLT_HALF_PITCH],
                      [BOLT_HALF_PITCH, BOLT_HALF_PITCH], [-BOLT_HALF_PITCH, BOLT_HALF_PITCH]]}),
]


_DROPPED = frozenset({"path", "message"})  # machine paths; the agent's plan-progress chatter


def _scrub(value: Any) -> Any:
    """A recorded result without machine paths or plan-progress messages."""
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items() if k not in _DROPPED}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def build() -> dict[str, Any]:
    # Headless: never open (or flash) the FreeCAD GUI after each call.
    os.environ["DANA_HEADLESS"] = "true"
    from dana.core.react_dispatch import ToolCall, dispatch_tool_call
    from dana.platform.factory import get_cad_engine
    from dana.plugins.freecad.call_log import CadCallLog
    from dana.plugins.manufacturing.batch import scratch_cad_dirs
    from dana.session_context import set_session_id

    engine = get_cad_engine()
    log = CadCallLog()
    with tempfile.TemporaryDirectory(prefix="tolercad-nema17-") as tmp, scratch_cad_dirs(Path(tmp)):
        set_session_id("nema17-31mm-build")
        # The agent's plan gate wants a plan before any geometry, as in a chat session.
        plan = {"objective": "Stock NEMA-17 faceplate",
                "tasks": [{"description": f"Call {i}", "expected_tools": [tool_id]} for i, (tool_id, _) in
                          enumerate(CALLS)]}
        for tool_id, arguments in [("create_plan", plan), *CALLS]:
            result = dispatch_tool_call(ToolCall(tool_id, dict(arguments)), engine, None, call_log=log)
            if not result.ok:
                raise SystemExit(f"{tool_id} failed: {result.message}")
    geometry = {tool_id for tool_id, _ in CALLS}
    records = [{**rec, "timestamp": 0.0, "result": _scrub(rec["result"])} for rec in log.to_payload()
               if rec["tool_id"] in geometry]
    return {"call_log": records, "description": DESCRIPTION, "format": "tolercad-call-log", "version": 1}


def main(argv: list[str]) -> int:
    out = Path(argv[0]) if argv else Path(__file__).with_name("nema17_31mm_session.json")
    out.write_text(json.dumps(build(), indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                   encoding="utf-8", newline="\n")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
