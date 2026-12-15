"""Zero-LLM headless Python CAD + manufacturing pipeline example.

Builds a deterministic mounting plate (80 x 50 x 5 mm with a centered R=5 mm
through-hole), inspects editable parameters, runs a zero-token parametric
rebuild (0.length -> 90.0 mm) via ``rebuild_session``, exports STL/STEP,
evaluates print readiness, packs a .3MF build plate, and optionally runs
machine-gated ASCII .gcode export.

Usage:
    .venv\\Scripts\\python.exe examples/headless_python_pipeline.py --json
    .venv\\Scripts\\python.exe examples/headless_python_pipeline.py --out-dir ./out --quantity 2
    .venv\\Scripts\\python.exe examples/headless_python_pipeline.py --out-dir ./out --gcode --confirm-machine-match
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sys
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

os.environ.setdefault("DANA_HEADLESS", "true")

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


_ISOLATED_ROOTS = tuple(REPO_ROOT / name for name in ("freecad_output", "exports", "agent_workspace"))
_PATH_MODULES = (
    # First: importing react_dispatch runs refresh_plugin_tools(), which
    # re-executes plugin entry modules (dana.plugins.freecad.engine included)
    # in place, resetting their Path globals to the real repo directories.
    # Imported after the redirect below (rebuild_session does so lazily), it
    # silently undid it, and the mock engine wrote into the repo.
    "dana.core.react_dispatch",
    "dana.api.artifacts_registry",
    "dana.api.cad",
    "dana.api.sessions",
    "dana.api.workspace",
    "dana.platform.mock",
    "dana.plugins.freecad.engine",
    "dana.plugins.freecad.printability",
    "dana.plugins.freecad.py_export",
    "dana.plugins.manufacturing.bom_exporter",
    "dana.plugins.memory.core_memory",
)


@contextlib.contextmanager
def _isolated_runtime_dirs(scratch_root: Path) -> Iterator[None]:
    """Redirect dana workspace Path globals into scratch_root so this example
    never mutates the repository's freecad_output/ or exports/ directories."""
    for mod_name in _PATH_MODULES:
        try:
            __import__(mod_name)
        except Exception:  # noqa: BLE001 — optional plugin modules
            continue

    saved: list[tuple[Any, str, Path]] = []
    for name, module in list(sys.modules.items()):
        if module is None or not (name == "dana" or name.startswith("dana.")):
            continue
        for attr, value in list(vars(module).items()):
            if isinstance(value, Path) and any(value == root or value.is_relative_to(root) for root in _ISOLATED_ROOTS):
                saved.append((module, attr, value))
                setattr(module, attr, scratch_root / value.relative_to(REPO_ROOT))
    try:
        yield
    finally:
        for module, attr, original in reversed(saved):
            setattr(module, attr, original)


def run_pipeline(args: argparse.Namespace) -> dict[str, Any]:
    from dana.platform.factory import get_cad_engine
    from dana.plugins.freecad.call_log import CadCallLog
    from dana.plugins.freecad.rebuild import parameter_table, rebuild_session
    from dana.plugins.manufacturing.plate_packer import (
        PlatePartSpec,
        export_gcode,
        export_plate_3mf,
        pack_plates,
    )
    from dana.plugins.manufacturing.profiles import get_material, get_printer
    from dana.plugins.manufacturing.readiness import evaluate_readiness
    from dana.session_context import get_session_id, set_session_id

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    session_id = f"example-py-{uuid.uuid4().hex[:8]}"
    previous_sid = get_session_id()

    with tempfile.TemporaryDirectory(prefix="tolercad-py-example-") as tmp:
        scratch_root = Path(tmp)
        with _isolated_runtime_dirs(scratch_root):
            set_session_id(session_id)
            try:
                engine = get_cad_engine()
                call_log = CadCallLog()

                box_args = {"length": 80.0, "width": 50.0, "height": 5.0, "name": "Plate"}
                box = engine.create_box(**box_args)
                if not box.get("ok"):
                    raise RuntimeError(f"create_box failed: {box.get('error')}")
                call_log.record("create_freecad_box", box_args, ok=True, result=box)

                hole_args = {
                    "object_name": box.get("name", "Plate"),
                    "face": "top",
                    "shape": "circle",
                    "u": 0.0,
                    "v": 0.0,
                    "extent": 5.0,
                    "operation": "cut",
                    "radius": 5.0,
                    "name": "PlateWithHole",
                }
                hole = engine.create_feature_on_face(**hole_args)
                if not hole.get("ok"):
                    raise RuntimeError(f"create_feature_on_face failed: {hole.get('error')}")
                call_log.record("create_freecad_feature_on_face", hole_args, ok=True, result=hole)

                params_before = parameter_table(call_log.records)
                rebuilt = rebuild_session(
                    call_log,
                    {"0.length": 90.0},
                    engine=engine,
                    session_id=session_id,
                )
                if not rebuilt.get("ok"):
                    raise RuntimeError(f"rebuild_session failed: {rebuilt.get('error')}")
                params_after = parameter_table(call_log.records)

                part_name = str(rebuilt.get("name") or "PlateWithHole")
                stl_res = engine.export_model(
                    [rebuilt["path"]],
                    "stl",
                    part_name,
                    target_objects=[part_name],
                )
                if not stl_res.get("ok") or not stl_res.get("path"):
                    raise RuntimeError(f"STL export failed: {stl_res.get('error')}")
                stl_out = out_dir / f"{part_name}.stl"
                shutil.copy2(stl_res["path"], stl_out)
                stl_dfm = stl_res.get("dfm") if isinstance(stl_res.get("dfm"), dict) else None

                step_out: Path | None = None
                step_dfm: dict[str, Any] | None = None
                try:
                    step_res = engine.export_model(
                        [rebuilt["path"]],
                        "step",
                        part_name,
                        target_objects=[part_name],
                    )
                    if step_res.get("ok") and step_res.get("path"):
                        step_out = out_dir / f"{part_name}.step"
                        shutil.copy2(step_res["path"], step_out)
                        if isinstance(step_res.get("dfm"), dict):
                            step_dfm = step_res["dfm"]
                except Exception:  # noqa: BLE001 — STEP export is best-effort
                    step_out = None

                printer = get_printer(args.printer)
                material = get_material(args.material)
                readiness = evaluate_readiness(
                    stl_out,
                    printer,
                    material,
                    layer_height_mm=args.layer_height,
                    estimate_mode="auto",
                    name=part_name,
                )

                packed = pack_plates(
                    [PlatePartSpec(path=str(stl_out), name=part_name, quantity=args.quantity)],
                    printer,
                    material,
                    layer_height_mm=args.layer_height,
                    max_plate_time_min=args.max_plate_time,
                )
                plate_files: list[str] = []
                for plate in packed.plates:
                    plate_path = export_plate_3mf(
                        plate,
                        out_dir / f"plate{plate.index}.3mf",
                        printer=printer,
                        material=material,
                        layer_height_mm=args.layer_height,
                    )
                    plate.files["3mf"] = str(plate_path)
                    plate_files.append(str(plate_path))

                gcode_result: dict[str, Any] | None = None
                if args.gcode:
                    first_plate = Path(plate_files[0])
                    gcode_result = export_gcode(
                        first_plate,
                        first_plate.with_suffix(".gcode"),
                        printer_profile_id=printer.id,
                        material_id=material.id,
                        layer_height_mm=args.layer_height,
                        confirm_machine_match=bool(args.confirm_machine_match),
                    )

                return {
                    "ok": True,
                    "llm_calls": 0,
                    "engine": type(engine).__name__,
                    "session_id": session_id,
                    "out_dir": str(out_dir),
                    "parameters_before": {p["id"]: p["value"] for p in params_before["params"]},
                    "rebuild": {
                        "ok": rebuilt["ok"],
                        "name": part_name,
                        "applied": rebuilt.get("applied", {}),
                        "bounding_box": rebuilt.get("bounding_box"),
                    },
                    "parameters_after": {p["id"]: p["value"] for p in params_after["params"]},
                    "exports": {
                        "stl": str(stl_out),
                        "stl_dfm_status": stl_dfm.get("status") if isinstance(stl_dfm, dict) else None,
                        "step": str(step_out) if step_out else None,
                        "step_dfm_status": step_dfm.get("status") if isinstance(step_dfm, dict) else None,
                    },
                    "readiness": {
                        "status": readiness.status,
                        "printer_id": readiness.printer_id,
                        "material_id": readiness.material_id,
                        "layer_height_mm": readiness.layer_height_mm,
                        "fits_bed": readiness.fits_bed,
                        "print_time_min": readiness.print_time_min,
                        "print_time_label": readiness.print_time_label,
                        "filament_grams": readiness.filament_grams,
                        "estimate_source": readiness.estimate_source,
                        "part": readiness.part,
                    },
                    "packing": {
                        "plate_count": len(packed.plates),
                        "estimate_source": packed.estimate_source,
                        "plates": [
                            {
                                "index": plate.index,
                                "parts": len(plate.placements),
                                "print_time_min": plate.print_time_min,
                                "filament_g": plate.filament_g,
                                "min_clearance_mm": plate.min_clearance_mm,
                                "file_3mf": plate.files.get("3mf"),
                            }
                            for plate in packed.plates
                        ],
                    },
                    "gcode": gcode_result,
                }
            finally:
                set_session_id(previous_sid)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--out-dir",
        default=str(Path(tempfile.gettempdir()) / "tolercad_python_pipeline_example"),
        help="Output directory for exported STL/STEP/.3MF/.gcode files (default: temp dir).",
    )
    parser.add_argument("--printer", default="prusa_mk4s", help="Printer profile id (default: prusa_mk4s).")
    parser.add_argument("--material", default="pla", help="Material profile id (default: pla).")
    parser.add_argument("--layer-height", type=float, default=0.20, help="Layer height in mm (default: 0.20).")
    parser.add_argument("--quantity", type=int, default=2, help="Number of part copies to pack (default: 2).")
    parser.add_argument("--max-plate-time", type=float, default=120.0, help="Per-plate time cap in minutes (default: 120).")
    parser.add_argument("--gcode", action="store_true", help="Also attempt machine-gated ASCII .gcode export.")
    parser.add_argument(
        "--confirm-machine-match",
        action="store_true",
        help="Required with --gcode: confirm printer/nozzle/material match your physical machine.",
    )
    parser.add_argument("--json", action="store_true", help="Print structured JSON summary.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = run_pipeline(args)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        r = summary["readiness"]
        p = summary["packing"]
        print(f"Engine: {summary['engine']} (0 LLM calls)")
        print(f"Rebuilt {summary['rebuild']['name']}: applied {summary['rebuild']['applied']}")
        print(f"Exports: STL={summary['exports']['stl']} STEP={summary['exports']['step']}")
        print(
            f"Readiness: {r['status'].upper()} on {r['printer_id']} ({r['material_id']} @ {r['layer_height_mm']} mm) "
            f"- {r['print_time_label']}, {r['filament_grams']} g ({r['estimate_source']})"
        )
        for plate in p["plates"]:
            print(
                f"Plate {plate['index']}: {plate['parts']} part(s), {plate['print_time_min']} min, "
                f"{plate['filament_g']} g -> {plate['file_3mf']}"
            )
        if summary["gcode"] is not None:
            g = summary["gcode"]
            if g.get("ok"):
                print(f"G-code: {g['gcode_path']} ({g['backend_name']}, {g['machine']['printer_settings_id']})")
            else:
                print(f"G-code refused ({g.get('code')}): {g.get('error')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
