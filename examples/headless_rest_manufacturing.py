"""Zero-LLM headless REST manufacturing workflow example.

Exercises:
  1. GET  /api/health
  2. GET  /api/manufacturing/profiles
  3. POST /api/manufacturing/readiness
  4. POST /api/manufacturing/pack-plate
  5. POST /api/manufacturing/export-gcode (optional, with --gcode)

Run against either a live headless server (``--base-url http://127.0.0.1:8000``)
or in-process via FastAPI ``TestClient(app)`` (``--in-process``), which generates
a scratch STL inside an isolated temp workspace so no running daemon or repo
mutation is required.

Usage:
    .venv\\Scripts\\python.exe examples/headless_rest_manufacturing.py --in-process --json
    .venv\\Scripts\\python.exe examples/headless_rest_manufacturing.py --base-url http://127.0.0.1:8000 --session-id my-session --json
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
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
    # First: importing react_dispatch re-executes plugin entry modules in
    # place, resetting their Path globals; it must happen before the redirect.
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
    for mod_name in _PATH_MODULES:
        try:
            __import__(mod_name)
        except Exception:  # noqa: BLE001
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


class _HttpClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def get(self, path: str) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(f"{self.base_url}{path}", method="GET")
        return self._send(req)

    def post(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return self._send(req)

    @staticmethod
    def _send(req: urllib.request.Request) -> tuple[int, dict[str, Any]]:
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return int(resp.status), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = {"detail": raw}
            return int(exc.code), body


class _InProcessClient:
    def __init__(self, client: Any) -> None:
        self._client = client

    def get(self, path: str) -> tuple[int, dict[str, Any]]:
        resp = self._client.get(path)
        return resp.status_code, resp.json()

    def post(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        resp = self._client.post(path, json=payload)
        return resp.status_code, resp.json()


def _seed_scratch_mesh(session_id: str, scratch_root: Path) -> str:
    """Create a deterministic watertight sample STL inside the isolated session
    exports directory so the in-process REST flow has a valid artifact."""
    import trimesh

    from dana.api import artifacts_registry
    from dana.session_context import sanitize_session_id, session_scoped_dir

    exports_dir = session_scoped_dir(scratch_root / "exports", sanitize_session_id(session_id))
    exports_dir.mkdir(parents=True, exist_ok=True)
    mesh_path = exports_dir / "sample_mounting_plate.stl"
    mesh = trimesh.creation.box(extents=(80.0, 50.0, 5.0))
    mesh.export(mesh_path)
    artifacts_registry.register_artifact(
        str(mesh_path),
        format="stl",
        source="generated",
        session_id=session_id,
    )
    return mesh_path.name


def _execute_rest_flow(client: Any, args: argparse.Namespace, *, session_id: str, filename: str | None) -> dict[str, Any]:
    health_status, health = client.get("/api/health")
    if health_status != 200 or not health.get("ok"):
        raise RuntimeError(f"GET /api/health failed ({health_status}): {health}")

    profiles_status, profiles = client.get("/api/manufacturing/profiles")
    if profiles_status != 200 or not profiles.get("ok"):
        raise RuntimeError(f"GET /api/manufacturing/profiles failed ({profiles_status}): {profiles}")

    readiness_payload: dict[str, Any] = {
        "session_id": session_id,
        "printer_id": args.printer,
        "material_id": args.material,
        "layer_height_mm": args.layer_height,
        "estimate_mode": args.estimate_mode,
    }
    if filename:
        readiness_payload["filename"] = filename

    readiness_status, readiness = client.post("/api/manufacturing/readiness", readiness_payload)
    if readiness_status != 200 or not readiness.get("ok"):
        raise RuntimeError(f"POST /api/manufacturing/readiness failed ({readiness_status}): {readiness}")

    pack_payload: dict[str, Any] = {
        "session_id": session_id,
        "quantity": args.quantity,
        "printer_id": args.printer,
        "material_id": args.material,
        "layer_height_mm": args.layer_height,
        "max_plate_time_min": args.max_plate_time,
    }
    if filename:
        pack_payload["items"] = [{"filename": filename, "quantity": args.quantity}]

    pack_status, packed = client.post("/api/manufacturing/pack-plate", pack_payload)
    if pack_status != 200 or not packed.get("ok"):
        raise RuntimeError(f"POST /api/manufacturing/pack-plate failed ({pack_status}): {packed}")

    gcode_summary: dict[str, Any] | None = None
    if args.gcode:
        first_plate_file = packed["plates"][0]["files"]["3mf"]
        gcode_status, gcode_body = client.post(
            "/api/manufacturing/export-gcode",
            {
                "session_id": session_id,
                "filename": first_plate_file,
                "printer_id": args.printer,
                "material_id": args.material,
                "layer_height_mm": args.layer_height,
                "confirm_machine_match": bool(args.confirm_machine_match),
            },
        )
        gcode_summary = {"status_code": gcode_status, "response": gcode_body}

    printer_ids = [p["id"] for p in profiles.get("printers", [])]
    report = readiness["report"]
    return {
        "ok": True,
        "mode": "in-process" if args.in_process else "http",
        "session_id": session_id,
        "health": {
            "status_code": health_status,
            "ok": health.get("ok"),
            "provider": health.get("provider"),
            "cad_driver": health.get("cad_driver"),
        },
        "profiles": {
            "status_code": profiles_status,
            "printer_count": len(printer_ids),
            "printer_ids": printer_ids,
            "material_ids": [m["id"] for m in profiles.get("materials", [])],
            "default_printer_id": profiles.get("default_printer_id"),
            "default_material_id": profiles.get("default_material_id"),
        },
        "readiness": {
            "status_code": readiness_status,
            "ok": readiness.get("ok"),
            "model": readiness.get("model"),
            "status": report.get("status"),
            "fits_bed": report.get("fits_bed"),
            "print_time_min": report.get("print_time_min"),
            "print_time_label": report.get("print_time_label"),
            "filament_grams": report.get("filament_grams"),
            "estimate_source": report.get("estimate_source"),
            "recommendation_count": len(readiness.get("recommendations") or []),
        },
        "pack_plate": {
            "status_code": pack_status,
            "ok": packed.get("ok"),
            "plate_count": len(packed.get("plates") or []),
            "plates": [
                {
                    "index": p["index"],
                    "parts": len(p["placements"]),
                    "print_time_min": p["print_time_min"],
                    "filament_g": p["filament_g"],
                    "files": p["files"],
                }
                for p in packed.get("plates") or []
            ],
        },
        "export_gcode": gcode_summary,
    }


def run_rest_example(args: argparse.Namespace) -> dict[str, Any]:
    if args.in_process:
        from fastapi.testclient import TestClient

        from dana.api.server import app

        session_id = args.session_id or f"rest-example-{uuid.uuid4().hex[:8]}"
        with tempfile.TemporaryDirectory(prefix="tolercad-rest-example-") as tmp:
            scratch_root = Path(tmp)
            with _isolated_runtime_dirs(scratch_root):
                filename = _seed_scratch_mesh(session_id, scratch_root)
                client = _InProcessClient(TestClient(app))
                return _execute_rest_flow(client, args, session_id=session_id, filename=filename)

    session_id = args.session_id or "default"
    client = _HttpClient(args.base_url)
    return _execute_rest_flow(client, args, session_id=session_id, filename=args.filename)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Running TolerCAD API base URL.")
    parser.add_argument(
        "--in-process",
        action="store_true",
        help="Run against FastAPI TestClient(app) with a generated scratch STL (no running server required).",
    )
    parser.add_argument("--session-id", default=None, help="Session id to query (default: scratch id in --in-process, else 'default').")
    parser.add_argument("--filename", default=None, help="Optional existing session mesh filename (HTTP mode).")
    parser.add_argument("--printer", default="prusa_mk4s", help="Printer profile id (default: prusa_mk4s).")
    parser.add_argument("--material", default="pla", help="Material profile id (default: pla).")
    parser.add_argument("--layer-height", type=float, default=0.20, help="Layer height in mm (default: 0.20).")
    parser.add_argument("--estimate-mode", choices=["analytical", "auto", "slicer"], default="analytical")
    parser.add_argument("--quantity", type=int, default=2, help="Number of part copies to pack (default: 2).")
    parser.add_argument("--max-plate-time", type=float, default=120.0, help="Per-plate time cap in minutes (default: 120).")
    parser.add_argument("--gcode", action="store_true", help="Also call POST /api/manufacturing/export-gcode.")
    parser.add_argument(
        "--confirm-machine-match",
        action="store_true",
        help="Send confirm_machine_match=true with --gcode.",
    )
    parser.add_argument("--json", action="store_true", help="Print compact JSON summary.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = run_rest_example(args)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"REST mode={summary['mode']} session={summary['session_id']} health_ok={summary['health']['ok']}")
        print(f"Profiles: {summary['profiles']['printer_count']} printers ({', '.join(summary['profiles']['printer_ids'])})")
        r = summary["readiness"]
        print(
            f"Readiness ({r['model']}): {str(r['status']).upper()} - {r['print_time_label']}, "
            f"{r['filament_grams']} g ({r['estimate_source']})"
        )
        for plate in summary["pack_plate"]["plates"]:
            print(f"Plate {plate['index']}: {plate['parts']} part(s) -> {plate['files']['download_url']}")
        if summary["export_gcode"] is not None:
            print(f"G-code HTTP {summary['export_gcode']['status_code']}: {summary['export_gcode']['response']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
