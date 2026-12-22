"""``tolercad batch``: deterministic batch builds and a reproducible
manufacturing manifest (0 LLM calls, no network).

Two modes, one manifest:

* **Session variants** - a saved parametric session (its CAD call log) is
  rebuilt once per row of a variant table (CSV or JSON: ``variant_id`` plus
  parameter ids such as ``0.length``) through ``rebuild.rebuild_session`` on
  real FreeCAD, exported to STEP (and STL / .3MF / machine-gated G-code for
  FFF), and checked: FFF print readiness, or the Slice 2A B-rep DFM profile
  for ``cnc_3axis_aluminum`` / ``metal_lpbf_316l``.
* **STEP files** - every ``.step`` / ``.stp`` in a directory (or a list) is
  run through the B-rep DFM profile: CAD CI for repositories that already
  keep STEP files.

Everything lands under ``--out``: ``variants/<id>/`` per variant, then
``manifest.json`` (``schema_version`` 1; SHA-256 and byte size of every
artifact) and ``manifest.md`` (a PR-ready table). The manifest holds no
timestamps and no absolute paths, and STEP headers get a fixed timestamp
(``SOURCE_DATE_EPOCH``, default 0), so the same inputs give the same STEP
bytes and the same manifest. G-code keeps the slicer's own header.

Safety gates are the single-part ones, unchanged: CNC / metal G-code is
always refused (``process_dfm.gcode_refusal``), and FFF G-code needs
``confirm_machine_match`` and goes through ``plate_packer.export_gcode``,
which refuses mismatched machines itself. A failing variant is recorded and
the batch moves on.

Exit codes: 0 all pass (warn allowed unless strict); 1 a variant failed or
errored, warned under strict, or G-code was requested for CNC / metal;
2 invalid input or configuration, or FreeCAD not found (nothing is built).
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
TOOL = "tolercad batch"
FFF = "fff"
EXIT_OK, EXIT_FAILED, EXIT_INPUT = 0, 1, 2
PASS, WARN, FAIL, ERROR = "pass", "warn", "fail", "error"
_RANK = {PASS: 0, WARN: 1, FAIL: 2, ERROR: 3}
VARIANT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ID_COLUMNS = ("variant_id", "id")
STEP_SUFFIXES = (".step", ".stp")
MANIFEST_JSON, MANIFEST_MD, VARIANTS_DIR = "manifest.json", "manifest.md", "variants"
_READINESS_STATUS = {"ready": PASS, "needs_attention": WARN, "not_printable": FAIL}
_STEP_TIMESTAMP_RE = re.compile(r"(FILE_NAME\(\s*'(?:[^']|'')*'\s*,\s*')(\d{4}-\d\d-\d\dT[\d:]+)(')")


class BatchInputError(ValueError):
    """Bad input or configuration: exit 2, nothing built."""


@dataclass(frozen=True)
class Variant:
    variant_id: str
    overrides: dict[str, float]


@dataclass
class BatchResult:
    manifest: dict[str, Any]
    exit_code: int
    out_dir: Path
    markdown: str = ""
    files: dict[str, str] = field(default_factory=dict)


# --- inputs --------------------------------------------------------------------------------


def _check_id(raw: Any, where: str, seen: set[str]) -> str:
    variant_id = str(raw if raw is not None else "").strip()
    if not variant_id:
        raise BatchInputError(f"{where}: variant_id is empty")
    if not VARIANT_ID_RE.fullmatch(variant_id):
        raise BatchInputError(f"{where}: variant_id {variant_id!r} must be 1-64 letters, digits, '.', '_' or '-' "
                              "and start with a letter or digit (it names a folder)")
    if variant_id.lower() in seen:
        raise BatchInputError(f"{where}: duplicate variant_id {variant_id!r}")
    seen.add(variant_id.lower())
    return variant_id


def _number(raw: Any, where: str, param: str) -> float:
    if isinstance(raw, bool):
        raise BatchInputError(f"{where}: {param} = {raw!r} is not a number")
    try:
        value = float(str(raw).strip()) if isinstance(raw, str) else float(raw)
    except (TypeError, ValueError):
        raise BatchInputError(f"{where}: {param} = {raw!r} is not a number") from None
    if not math.isfinite(value):
        raise BatchInputError(f"{where}: {param} = {raw!r} is not a finite number")
    return value


def _row_variant(row: dict[str, Any], where: str, seen: set[str]) -> Variant:
    id_key = next((k for k in ID_COLUMNS if k in row), None)
    if id_key is None:
        raise BatchInputError(f"{where}: no variant_id")
    variant_id = _check_id(row[id_key], where, seen)
    nested = row.get("overrides")
    params: dict[str, Any] = nested if isinstance(nested, dict) else {
        k: v for k, v in row.items() if k != id_key and k != "overrides"}
    overrides: dict[str, float] = {}
    for key, raw in params.items():
        param = str(key or "").strip()
        if not param:
            raise BatchInputError(f"{where}: a value has no parameter name (blank column header?)")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue  # blank cell: keep the session's own value
        overrides[param] = _number(raw, where, param)
    return Variant(variant_id, overrides)


def load_variants(path: str | Path) -> list[Variant]:
    """Variants from a ``.csv`` (header ``variant_id,<param id>,...``; a blank
    cell keeps the session's value) or ``.json`` (a list, or ``{"variants":
    [...]}``, of ``{"variant_id": ..., "<param id>": value}`` or ``{"variant_id":
    ..., "overrides": {...}}``). Raises ``BatchInputError`` naming the row."""
    path = Path(path)
    if not path.is_file():
        raise BatchInputError(f"variants file not found: {path}")
    suffix = path.suffix.lower()
    seen: set[str] = set()
    variants: list[Variant] = []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise BatchInputError(f"cannot read {path.name}: {exc}") from None
    if suffix == ".csv":
        reader = csv.DictReader(text.splitlines())
        header = [h.strip() for h in reader.fieldnames or []]
        if not any(h in ID_COLUMNS for h in header):
            raise BatchInputError(f"{path.name}: the header needs a variant_id column (got {', '.join(header) or 'none'})")
        for line, row in enumerate(reader, start=2):
            if None in row:
                raise BatchInputError(f"{path.name} line {line}: more cells than header columns")
            cleaned = {str(k).strip(): v for k, v in row.items()}
            if not any(str(v or "").strip() for v in cleaned.values()):
                continue  # blank line
            variants.append(_row_variant(cleaned, f"{path.name} line {line}", seen))
    elif suffix == ".json":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise BatchInputError(f"{path.name} is not valid JSON: {exc}") from None
        rows = data.get("variants") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise BatchInputError(f"{path.name}: expected a list of variants or {{\"variants\": [...]}}")
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                raise BatchInputError(f"{path.name} variant #{i + 1}: expected an object")
            variants.append(_row_variant(row, f"{path.name} variant #{i + 1}", seen))
    else:
        raise BatchInputError(f"{path.name}: variants must be .csv or .json")
    if not variants:
        raise BatchInputError(f"{path.name} has no variants")
    return variants


def load_session_payload(path: str | Path) -> list[dict[str, Any]]:
    """The CAD call log of a saved TolerCAD session (``state.call_log``, as
    ``dana.api.sessions`` stores it), of ``{"call_log": [...]}``, or of a bare
    call-log list, as plain dicts."""
    from dana.api.session_state import decode
    from dana.plugins.freecad.call_log import CadCallLog

    path = Path(path)
    if not path.is_file():
        raise BatchInputError(f"session file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise BatchInputError(f"cannot read session {path.name}: {exc}") from None
    if isinstance(data, dict) and isinstance(data.get("state"), dict):
        data = data["state"]
    raw = data.get("call_log") if isinstance(data, dict) else data
    payload = CadCallLog.from_payload(decode(raw)).to_payload()
    if not payload:
        raise BatchInputError(f"{path.name} has no CAD call log to rebuild")
    return payload


def find_step_files(step_dir: str | Path | None = None, steps: list[str | Path] | None = None) -> list[tuple[str, Path]]:
    """``(variant_id, path)`` for every STEP file under ``step_dir``
    (recursive) and in ``steps``, sorted; the id is the path relative to the
    folder without its suffix, ``/`` written as ``__``."""
    found: list[tuple[str, Path]] = []
    if step_dir is not None:
        root = Path(step_dir)
        if not root.is_dir():
            raise BatchInputError(f"--step-dir is not a directory: {root}")
        for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix().lower()):
            if path.is_file() and path.suffix.lower() in STEP_SUFFIXES:
                rel = path.relative_to(root).with_suffix("").as_posix()
                found.append((re.sub(r"[^A-Za-z0-9._-]+", "_", rel.replace("/", "__")).strip("._-") or "part", path))
    for raw in steps or []:
        path = Path(raw)
        if not path.is_file() or path.suffix.lower() not in STEP_SUFFIXES:
            raise BatchInputError(f"not a STEP file: {path}")
        found.append((re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem).strip("._-") or "part", path))
    if not found:
        raise BatchInputError("no .step / .stp files found")
    seen: set[str] = set()
    for variant_id, path in found:
        _check_id(variant_id[:64], f"STEP file {path}", seen)
    return [(variant_id[:64], path) for variant_id, path in found]


# --- artifacts -----------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _epoch_stamp() -> str:
    try:
        epoch = int(os.environ.get("SOURCE_DATE_EPOCH") or 0)
    except ValueError:
        epoch = 0
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(max(epoch, 0)))


def normalize_step_header(path: Path) -> bool:
    """Set the STEP ``FILE_NAME`` timestamp (the only per-run byte FreeCAD
    writes) to ``SOURCE_DATE_EPOCH`` (default 1970-01-01T00:00:00). Only the
    HEADER section is touched; geometry is never rewritten."""
    data = path.read_bytes()
    end = data.find(b"ENDSEC;")
    if not data.startswith(b"ISO-10303-21;") or end < 0:
        return False
    header = data[:end].decode("latin-1")
    fixed, count = _STEP_TIMESTAMP_RE.subn(lambda m: m.group(1) + _epoch_stamp() + m.group(3), header, count=1)
    if count:
        path.write_bytes(fixed.encode("latin-1") + data[end:])
    return bool(count)


def normalize_zip_timestamps(path: Path) -> None:
    """Rewrite a zip container (.3mf) with every member's timestamp set to
    ``SOURCE_DATE_EPOCH`` (zip cannot go below 1980-01-01); member names,
    order, bytes and compression are kept."""
    import zipfile

    try:
        epoch = int(os.environ.get("SOURCE_DATE_EPOCH") or 0)
    except ValueError:
        epoch = 0
    stamp = time.gmtime(max(epoch, 315532800))[:6]  # 315532800 = 1980-01-01T00:00:00Z
    tmp = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w") as dst:
        for info in src.infolist():
            fixed = zipfile.ZipInfo(info.filename, date_time=stamp)  # type: ignore[arg-type]
            fixed.compress_type, fixed.external_attr = info.compress_type, info.external_attr
            dst.writestr(fixed, src.read(info.filename))
    os.replace(tmp, path)


def artifact_entry(path: Path, out_dir: Path, kind: str) -> dict[str, Any]:
    return {"kind": kind, "path": path.relative_to(out_dir).as_posix(), "bytes": path.stat().st_size,
            "sha256": sha256_file(path)}


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8",
                    newline="\n")


def _r(value: Any, digits: int = 3) -> Any:
    if isinstance(value, float):
        return round(value, digits) + 0.0  # no "-0.0"
    if isinstance(value, (list, tuple)):
        return [_r(v, digits) for v in value]
    return value


def _input_entry(role: str, path: Path, name: str | None = None) -> dict[str, Any]:
    return {"role": role, "name": name or path.name, "bytes": path.stat().st_size, "sha256": sha256_file(path)}


# --- FreeCAD -------------------------------------------------------------------------------


@contextlib.contextmanager
def scratch_cad_dirs(root: Path) -> Iterator[None]:
    """Point the FreeCAD engine's session documents and exports at ``root``
    for the batch, so a batch never writes into the workspace's
    ``freecad_output/`` or ``exports/``; restored afterwards."""
    from dana.plugins.freecad import engine

    saved = (engine._OUTPUT_DIR, engine._EXPORT_DIR)
    engine._OUTPUT_DIR, engine._EXPORT_DIR = root / "freecad_output", root / "exports"
    try:
        yield
    finally:
        engine._OUTPUT_DIR, engine._EXPORT_DIR = saved


def _require_freecad() -> str:
    from dana.plugins.freecad.engine import detect_freecadcmd

    path = detect_freecadcmd()
    if not path:
        raise BatchInputError("FreeCADCmd (FreeCAD 1.1) was not found; run `tolercad doctor` for install steps")
    return path


def _brep_summary(facts: dict[str, Any]) -> dict[str, Any]:
    s = facts["summary"]
    return {"bbox_mm": _r([float(v) for v in s["bbox"]]), "size_mm": _r([float(v) for v in s["size_mm"]]),
            "volume_mm3": _r(float(s["volume_mm3"])), "solids": s.get("solids"), "valid": s.get("valid"),
            "closed": s.get("closed"), "geometry_method": "exact_brep"}


def _dfm_summary(report: dict[str, Any]) -> dict[str, Any]:
    issues = [{"check": f["check"], "status": f["status"], "method": f["method"], "detail": f["detail"]}
              for f in report["findings"] if f["status"] != PASS]
    return {"process": report["process"], "status": report["status"], "counts": report["counts"], "issues": issues}


def _portable_report(report: dict[str, Any], step_rel: str) -> dict[str, Any]:
    """The DFM report without machine-specific absolute paths."""
    out = dict(report)
    out["source"] = step_rel
    out["engine"] = {k: v for k, v in dict(report.get("engine") or {}).items() if k != "path"}
    return out


# --- the batch -----------------------------------------------------------------------------


def _status_of(counts: dict[str, int], strict: bool, gcode_refused: bool) -> int:
    if counts["failed"] or counts["errored"] or gcode_refused or (strict and counts["warned"]):
        return EXIT_FAILED
    return EXIT_OK


def _prepare_out(out_dir: Path) -> None:
    """``out_dir`` empty, missing, or a previous batch output (whose
    ``variants/`` and manifests are replaced); anything else is refused."""
    if out_dir.exists() and not out_dir.is_dir():
        raise BatchInputError(f"--out is not a directory: {out_dir}")
    if out_dir.is_dir() and any(out_dir.iterdir()):
        previous = out_dir / MANIFEST_JSON
        try:
            ours = json.loads(previous.read_text(encoding="utf-8")).get("tool") == TOOL
        except (OSError, ValueError, AttributeError):
            ours = False
        if not ours:
            raise BatchInputError(f"--out {out_dir} is not empty and is not a previous `tolercad batch` output")
        shutil.rmtree(out_dir / VARIANTS_DIR, ignore_errors=True)
        for name in (MANIFEST_JSON, MANIFEST_MD):
            (out_dir / name).unlink(missing_ok=True)
    (out_dir / VARIANTS_DIR).mkdir(parents=True, exist_ok=True)


def _scrub(text: str, *roots: Path) -> str:
    for root in roots:
        for form in {str(root), str(root.resolve()), root.as_posix()}:
            text = text.replace(form, f"<{root.name}>")
    return text


def run_batch(
    out_dir: str | Path,
    *,
    session: str | Path | None = None,
    variants: str | Path | None = None,
    step_dir: str | Path | None = None,
    steps: list[str | Path] | None = None,
    process: str | None = None,
    printer: str | None = None,
    material: str | None = None,
    layer_height_mm: float = 0.2,
    pack: bool = False,
    gcode: bool = False,
    confirm_machine_match: bool = False,
    strict: bool = False,
    axis: str = "+z",
    render: bool = False,
) -> BatchResult:
    """Run a batch and write its outputs and manifests under ``out_dir``.
    Raises ``BatchInputError`` (exit 2) before building anything when the
    input or configuration is invalid or FreeCAD is missing."""
    from dana.plugins.manufacturing import process_dfm

    out = Path(out_dir)
    session_mode = session is not None or variants is not None
    if session_mode == (step_dir is not None or bool(steps)):
        raise BatchInputError("give either --session with --variants, or --step-dir / --step")
    if session_mode and (session is None or variants is None):
        raise BatchInputError("--session and --variants go together")
    process = (process or (FFF if session_mode else "")).strip()
    if process != FFF and process not in process_dfm.PROCESSES:
        known = ", ".join([FFF, *process_dfm.PROCESSES]) if session_mode else ", ".join(process_dfm.PROCESSES)
        raise BatchInputError(f"--process must be one of {known}" + (f" (got {process!r})" if process else ""))
    if not session_mode and process == FFF:
        raise BatchInputError("--step-dir / --step run B-rep DFM: use --process cnc_3axis_aluminum or metal_lpbf_316l")
    if axis not in ("+z", "-z", "+x", "-x", "+y", "-y"):
        raise BatchInputError(f"--axis must be one of +z, -z, +x, -x, +y, -y (got {axis!r})")

    printer_profile = material_profile = None
    gcode_refusal = None
    if process == FFF:
        from dana.plugins.manufacturing.profiles import get_material, get_printer

        for value in (printer, material):
            refusal = process_dfm.gcode_refusal(value) if value else None
            if refusal:
                raise BatchInputError(f"{value!r} is a CNC / metal process, not an FFF printer or material: "
                                      "use --process instead")
        try:
            printer_profile = get_printer(printer or "prusa_mk4s")
            material_profile = get_material(material or "pla")
        except (KeyError, ValueError) as exc:
            raise BatchInputError(str(exc.args[0] if exc.args else exc)) from None
        if not 0.04 < float(layer_height_mm) <= 0.6:
            raise BatchInputError(f"--layer-height must be > 0.04 and <= 0.6 mm (got {layer_height_mm:g})")
        if gcode and not confirm_machine_match:
            raise BatchInputError("--gcode needs --i-confirm-machine-match: confirm the printer, nozzle and "
                                  "material match your physical machine")
    else:
        if pack or printer or material:
            raise BatchInputError(f"--pack, --printer and --material are FFF options; {process} produces "
                                  "STEP + DFM report only")
        if gcode:
            gcode_refusal = process_dfm.gcode_refusal(process) or {"code": "process_gcode_refused"}

    inputs: list[dict[str, Any]] = []
    jobs: list[tuple[str, dict[str, float], Path | None]] = []
    parameter_info: dict[str, Any] = {}
    payload: list[dict[str, Any]] = []
    if session_mode:
        from dana.plugins.freecad.call_log import CadCallLog
        from dana.plugins.freecad.rebuild import parameter_table, validate_overrides

        assert session is not None and variants is not None
        payload = load_session_payload(session)
        rows = load_variants(variants)
        records = CadCallLog.from_payload(payload).records
        table = parameter_table(records)
        if table["unsupported"]:
            raise BatchInputError(str(table["reason"]))
        parameter_info = {p["id"]: {"label": p["label"], "unit": p["unit"], "value": _r(p["value"], 6)}
                          for p in table["params"]}
        problems = [f"{row.variant_id}: {err}" for row in rows if (err := validate_overrides(records, row.overrides))]
        if problems:
            raise BatchInputError("invalid variant(s): " + "; ".join(problems)
                                  + f" (editable parameters: {', '.join(parameter_info) or 'none'})")
        inputs += [_input_entry("session", Path(session)), _input_entry("variants", Path(variants))]
        jobs = [(row.variant_id, row.overrides, None) for row in rows]
    else:
        found = find_step_files(step_dir, steps)
        base = Path(step_dir) if step_dir is not None else None
        for _variant_id, path in found:
            name = path.relative_to(base).as_posix() if base is not None and path.is_relative_to(base) else path.name
            inputs.append(_input_entry("step", path, name))
        jobs = [(variant_id, {}, path) for variant_id, path in found]

    _require_freecad()
    _prepare_out(out)
    variants_out: list[dict[str, Any]] = []
    engine_version: str | None = None
    with tempfile.TemporaryDirectory(prefix="tolercad_batch_") as tmp:
        scratch = Path(tmp)
        with scratch_cad_dirs(scratch):
            for index, (variant_id, overrides, step_src) in enumerate(jobs):
                vdir = out / VARIANTS_DIR / variant_id
                vdir.mkdir(parents=True, exist_ok=True)
                entry: dict[str, Any] = {"variant_id": variant_id, "parameters": dict(sorted(overrides.items())),
                                         "status": ERROR, "error": None, "artifacts": [], "notes": []}
                try:
                    facts = _run_variant(entry, index, vdir, out, overrides, step_src, payload, process,
                                         printer_profile, material_profile, layer_height_mm, pack, gcode,
                                         strict, axis, render)
                    engine_version = engine_version or facts.get("freecad_version")
                except Exception as exc:  # noqa: BLE001 - one variant's failure never stops the batch
                    entry["status"] = ERROR
                    entry["error"] = _scrub(f"{type(exc).__name__}: {exc}" if not isinstance(exc, RuntimeError)
                                            else str(exc), scratch, out)
                entry["artifacts"] = sorted(
                    (artifact_entry(p, out, _kind(p)) for p in sorted(vdir.rglob("*")) if p.is_file()),
                    key=lambda a: a["path"])
                variants_out.append(entry)

    counts = {"total": len(variants_out),
              "passed": sum(v["status"] == PASS for v in variants_out),
              "warned": sum(v["status"] == WARN for v in variants_out),
              "failed": sum(v["status"] == FAIL for v in variants_out),
              "errored": sum(v["status"] == ERROR for v in variants_out)}
    exit_code = _status_of(counts, strict, gcode_refusal is not None)
    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL,
        "llm_calls": 0,
        "network_calls": 0,
        "mode": "session_variants" if session_mode else "step_files",
        "engine": {"name": "FreeCADCmd", "version": engine_version, "geometry": "exact_brep"},
        "process": process,
        "process_name": "FFF 3D printing" if process == FFF else process_dfm.get_process(process).display_name,
        "options": {"strict": strict, "pack": pack, "render": render, "gcode_requested": gcode,
                    "confirm_machine_match": confirm_machine_match, "axis": axis,
                    "reproducible_timestamp": _epoch_stamp()},
        "gcode": _gcode_policy(process, gcode, gcode_refusal),
        "inputs": inputs,
        "parameters": parameter_info,
        "summary": counts,
        "status": "pass" if exit_code == EXIT_OK and not counts["warned"] else (
            "warn" if exit_code == EXIT_OK else "fail"),
        "exit_code": exit_code,
        "variants": variants_out,
    }
    if process == FFF:
        assert printer_profile is not None and material_profile is not None
        manifest["printer"] = {"id": printer_profile.id, "name": printer_profile.display_name,
                               "nozzle_mm": printer_profile.nozzle_diameter_mm}
        manifest["material"] = {"id": material_profile.id, "name": material_profile.display_name}
        manifest["layer_height_mm"] = float(layer_height_mm)
    markdown = format_markdown(manifest)
    _write_json(out / MANIFEST_JSON, manifest)
    (out / MANIFEST_MD).write_text(markdown, encoding="utf-8", newline="\n")
    return BatchResult(manifest, exit_code, out, markdown,
                       {"manifest_json": str(out / MANIFEST_JSON), "manifest_md": str(out / MANIFEST_MD)})


def _kind(path: Path) -> str:
    name = path.name.lower()
    if name.endswith("dfm_report.json"):
        return "dfm_report"
    return {".step": "step", ".stp": "step", ".stl": "stl", ".3mf": "3mf", ".gcode": "gcode",
            ".json": "json", ".svg": "svg"}.get(path.suffix.lower(), "file")


def _gcode_policy(process: str, requested: bool, refusal: dict[str, Any] | None) -> dict[str, Any]:
    from dana.plugins.manufacturing import process_dfm

    if process != FFF:
        return {"allowed": False, "requested": requested, "refused": requested,
                "code": (refusal or {}).get("code", "process_gcode_refused") if requested else None,
                "export": process_dfm.GCODE_BLOCKED, "reason": process_dfm.GCODE_REFUSAL_MESSAGE}
    return {"allowed": True, "requested": requested, "refused": False,
            "gate": "machine-gated: confirm_machine_match + slicer header verification (plate_packer.export_gcode)"}


def _run_variant(
    entry: dict[str, Any], index: int, vdir: Path, out: Path, overrides: dict[str, float], step_src: Path | None,
    payload: list[dict[str, Any]], process: str, printer: Any, material: Any, layer_height_mm: float,
    pack: bool, gcode: bool, strict: bool, axis: str, render: bool = False,
) -> dict[str, Any]:
    from dana.plugins.freecad.brep_facts import extract_brep_facts
    from dana.plugins.manufacturing import process_dfm

    variant_id = entry["variant_id"]
    step_path = vdir / f"{variant_id}.step"
    stl_path: Path | None = None
    if step_src is not None:
        shutil.copyfile(step_src, step_path)
    else:
        stl_path = _rebuild_and_export(entry, index, vdir, overrides, payload, want_stl=process == FFF)
        normalize_step_header(step_path)
    facts = extract_brep_facts(step_path, axis=axis)
    entry.update(_brep_summary(facts))
    if render:
        from dana.plugins.manufacturing.preview_svg import write_svg

        write_svg(facts, vdir / f"{variant_id}.svg", variant_id)
    if process != FFF:
        report = process_dfm.evaluate_facts(facts, process, strict=strict)
        report_path = vdir / "dfm_report.json"
        _write_json(report_path, _portable_report(report, step_path.relative_to(out).as_posix()))
        entry["dfm"] = _dfm_summary(report)
        entry["status"] = report["status"]
        return facts
    assert stl_path is not None
    entry["status"] = _fff_checks(entry, vdir, stl_path, printer, material, layer_height_mm, pack, gcode)
    return facts


def _rebuild_and_export(entry: dict[str, Any], index: int, vdir: Path, overrides: dict[str, float],
                        payload: list[dict[str, Any]], *, want_stl: bool) -> Path | None:
    from dana.platform.win32 import RealFreeCADEngine
    from dana.plugins.freecad.call_log import CadCallLog
    from dana.plugins.freecad.rebuild import rebuild_session
    from dana.session_context import get_session_id, set_session_id

    variant_id = entry["variant_id"]
    session_id = f"batch_{index:04d}_{variant_id}"
    engine = RealFreeCADEngine()
    previous = get_session_id()
    set_session_id(session_id)
    try:
        log = CadCallLog.from_payload(payload)  # a fresh log per variant: rows never leak into each other
        rebuilt = rebuild_session(log, overrides, engine=engine, session_id=session_id)
        if not rebuilt.get("ok"):
            raise RuntimeError(str(rebuilt.get("error") or "rebuild failed"))
        entry["parameters"] = dict(sorted(rebuilt.get("applied", {}).items()))
        name = str(rebuilt.get("name") or variant_id)
        stl_path: Path | None = None
        for fmt in ("step", "stl") if want_stl else ("step",):
            result = engine.export_model([rebuilt["path"]], fmt, variant_id, target_objects=[name])
            if not result.get("ok") or not result.get("path"):
                raise RuntimeError(f"{fmt.upper()} export failed: {result.get('error')}")
            target = vdir / f"{variant_id}.{fmt}"
            shutil.copyfile(result["path"], target)
            if fmt == "stl":
                stl_path = target
        return stl_path
    finally:
        set_session_id(previous)


def _fff_checks(entry: dict[str, Any], vdir: Path, stl_path: Path, printer: Any, material: Any,
                layer_height_mm: float, pack: bool, gcode: bool) -> str:
    from dana.plugins.manufacturing.plate_packer import (
        PlatePartSpec,
        export_gcode,
        export_plate_3mf,
        pack_plates,
    )
    from dana.plugins.manufacturing.readiness import evaluate_readiness

    variant_id = entry["variant_id"]
    report = evaluate_readiness(stl_path, printer, material, layer_height_mm, estimate_mode="auto", name=variant_id)
    status = _READINESS_STATUS.get(report.status, FAIL)
    entry["readiness"] = {"status": report.status, "fits_bed": report.fits_bed,
                          "supports_needed": bool(report.supports.get("needed")),
                          "brim_recommended": bool(report.brim.get("recommended")),
                          "min_wall_mm": report.walls.get("min_mm"), "warnings": list(report.warnings)}
    entry["slicer"] = {"estimate_source": report.estimate_source, "backend": report.backend_name,
                       "print_time_min": report.print_time_min, "filament_g": report.filament_grams,
                       "filament_m": report.filament_meters}
    if pack:
        packed = pack_plates([PlatePartSpec(path=str(stl_path), name=variant_id, quantity=1)], printer, material,
                             layer_height_mm=layer_height_mm)
        for plate in packed.plates:
            suffix = "" if len(packed.plates) == 1 else f"_plate{plate.index}"
            plate_path = export_plate_3mf(plate, vdir / f"{variant_id}{suffix}.3mf", printer=printer,
                                          material=material, layer_height_mm=layer_height_mm, title=variant_id)
            normalize_zip_timestamps(Path(plate_path))
    if gcode:
        result = export_gcode(stl_path, vdir / f"{variant_id}.gcode", printer_profile_id=printer.id,
                              material_id=material.id, layer_height_mm=layer_height_mm, confirm_machine_match=True)
        entry["gcode"] = {"ok": bool(result.get("ok")), "code": result.get("code"),
                          "backend": result.get("backend_name"), "estimate_source": result.get("estimate_source"),
                          "printer_settings_id": (result.get("machine") or {}).get("printer_settings_id")}
        if not result.get("ok"):
            entry["error"] = f"G-code not written ({result.get('code')}): {result.get('error')}"
            return ERROR
    return status


# --- reports -------------------------------------------------------------------------------

_BADGE = {PASS: "✅ pass", WARN: "⚠️ warn", FAIL: "❌ fail", ERROR: "💥 error"}


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _num(value: Any) -> str:
    return "-" if value is None else (f"{value:g}" if isinstance(value, (int, float)) else str(value))


def _findings(v: dict[str, Any]) -> str:
    if v.get("error"):
        return _cell(v["error"])[:300]
    items = [f"{i['check']} ({i['status']})" for i in (v.get("dfm") or {}).get("issues", [])]
    items += (v.get("readiness") or {}).get("warnings", [])
    return _cell("; ".join(items)) if items else "-"


def format_markdown(manifest: dict[str, Any]) -> str:
    """The PR-ready summary of a batch manifest."""
    s = manifest["summary"]
    process = manifest["process"]
    lines = [
        "## TolerCAD batch manifest",
        "",
        f"**Process:** `{process}` ({manifest['process_name']})"
        + (f" on `{manifest['printer']['id']}` / `{manifest['material']['id']}` at {manifest['layer_height_mm']:g} mm"
           if process == FFF else "")
        + f" | **Engine:** FreeCADCmd {manifest['engine']['version'] or '?'} (exact B-rep) | **LLM calls:** 0",
        "",
        f"**Result:** {_BADGE.get(manifest['status'], manifest['status'])} - {s['total']} variant(s): {s['passed']} "
        f"passed, {s['warned']} warned, {s['failed']} failed, {s['errored']} errored -> exit {manifest['exit_code']}"
        + (" (strict)" if manifest["options"]["strict"] else ""),
        "",
    ]
    render = bool(manifest["options"].get("render"))
    if render:
        lines += ["| Variant | Preview | Parameters | Size X x Y x Z (mm) | Volume (mm³) | Status | "
                  "Key warnings / failures | Artifacts (SHA-256) |", "|---|---|---|---|---|---|---|---|"]
    else:
        lines += ["| Variant | Parameters | Size X x Y x Z (mm) | Volume (mm³) | Status | Key warnings / failures | "
                  "Artifacts (SHA-256) |", "|---|---|---|---|---|---|---|"]
    for v in manifest["variants"]:
        params = ", ".join(f"`{k}`={_num(val)}" for k, val in v["parameters"].items()) or "-"
        size = " x ".join(_num(x) for x in v["size_mm"]) if v.get("size_mm") else "-"
        extra = ""
        if v.get("slicer"):
            sl = v["slicer"]
            extra = f" ({_num(sl['print_time_min'])} min, {_num(sl['filament_g'])} g, {sl['estimate_source']})"
        arts = "<br>".join(f"`{a['path']}` `{a['sha256'][:12]}`" for a in v["artifacts"]) or "-"
        svg = next((a["path"] for a in v["artifacts"] if a["kind"] == "svg"), None)
        preview = (f" [{Path(svg).name}]({svg}) |" if svg else " - |") if render else ""
        lines.append(f"| `{v['variant_id']}` |{preview} {params} | {size} | {_num(v.get('volume_mm3'))} | "
                     f"{_BADGE.get(v['status'], v['status'])}{extra} | {_findings(v)} | {arts} |")
    g = manifest["gcode"]
    if process != FFF:
        lines += ["", f"**G-code:** {g['export']}" + (" - the requested G-code was **refused**." if g["refused"] else ".")]
    elif g["requested"]:
        lines += ["", "**G-code:** written per variant through the machine-gated slicer path (`--i-confirm-machine-match`)."]
    lines += ["", f"<sub>`manifest.json` schema v{manifest['schema_version']}; STEP header and .3mf entry timestamps "
              f"fixed to {manifest['options']['reproducible_timestamp']} (SOURCE_DATE_EPOCH; .3mf >= 1980) for "
              "reproducible hashes.</sub>", ""]
    return "\n".join(lines)


def format_text(result: BatchResult) -> str:
    """What ``tolercad batch`` prints (ASCII)."""
    m = result.manifest
    lines = [f"TolerCAD batch - {m['process']} ({m['mode']}), FreeCADCmd {m['engine']['version'] or '?'}, 0 LLM calls"]
    for v in m["variants"]:
        size = " x ".join(_num(x) for x in v["size_mm"]) + " mm" if v.get("size_mm") else "-"
        lines.append(f"  [{v['status'].upper():<5}] {v['variant_id']:<24} {size:<26} "
                     + (v["error"] or ", ".join(f"{i['check']}={i['status']}" for i in (v.get("dfm") or {}).get("issues", []))
                        or "; ".join((v.get("readiness") or {}).get("warnings", []))))
    s = m["summary"]
    if m["gcode"]["refused"]:
        lines.append(f"  G-code REFUSED: {m['gcode']['reason']}")
    lines += [f"Manifest: {result.files['manifest_json']}", f"          {result.files['manifest_md']}",
              f"Result: {m['status'].upper()} ({s['passed']} pass, {s['warned']} warn, {s['failed']} fail, "
              f"{s['errored']} error){' [strict]' if m['options']['strict'] else ''} -> exit {result.exit_code}"]
    return "\n".join(lines)


__all__ = (
    "EXIT_FAILED",
    "EXIT_INPUT",
    "EXIT_OK",
    "SCHEMA_VERSION",
    "BatchInputError",
    "BatchResult",
    "Variant",
    "artifact_entry",
    "find_step_files",
    "format_markdown",
    "format_text",
    "load_session_payload",
    "load_variants",
    "normalize_step_header",
    "run_batch",
    "scratch_cad_dirs",
    "sha256_file",
)
