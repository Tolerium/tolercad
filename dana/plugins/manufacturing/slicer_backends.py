"""Pluggable print-time / filament estimators with an honest source label.

Three backends:

* ``PrusaSlicerBackend`` - the PrusaSlicer CLI, found the way
  ``dana.plugins.hardware.slicer`` finds it. The printer's
  ``slicer_hints["prusaslicer"]`` names vendor presets; their ``inherits``
  chains are flattened into one ``--load``-able .ini because the CLI's
  ``--printer-profile`` falls back to "- default FFF -" (a 200 mm bed) without
  saying so. A slice only counts as verified when the G-code header names the
  expected printer.
* ``OrcaSlicerBackend`` - the OrcaSlicer CLI for printers whose
  ``slicer_hints["orcaslicer"]`` name system presets (Bambu P1S, A1 mini,
  Voron 2.4). The vendor index JSON locates each preset, its ``inherits``
  chain is flattened, compatibility and the nozzle/bed are checked before the
  run, and the G-code config block must name the same machine, presets,
  nozzle and layer height afterwards. Contract-tested against scripted
  OrcaSlicer output, and run live against the OrcaSlicer 2.5.4 Windows binary
  (P1S and Voron 2.4, PLA) with the v2.5.4 source profiles, since release
  installers ship the presets only as packed ``.opc`` caches.
* ``AnalyticalBackend`` - no binary at all. Extruded volume = shell
  (surface area x wall thickness) + infill share of the interior; time =
  volume / effective flow + layers x per-layer overhead. The effective flow is
  half the printer's flow ceiling at 0.20 mm layers, scaled by layer height
  and the material's flow factor. On a Prusa MK4 (15 mm³/s, 7 s per layer) it
  matched real PrusaSlicer 2.9.7 slices of the four print-pack parts within
  about 5 % (see tests); for other printers it is an estimate, not a
  calibration.

Every result says ``estimate_source`` ("slicer_verified" or
"analytical_estimate") and ``backend_name``.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from dana.plugins.manufacturing.profiles import MaterialProfile, PrinterProfile, PrintQualityPreset

SLICER_VERIFIED = "slicer_verified"
ANALYTICAL = "analytical_estimate"

ANALYTICAL_FLOW_EFFICIENCY = 0.5  # share of the flow ceiling held on average at 0.20 mm
ANALYTICAL_MAX_EFFICIENCY = 0.8
REFERENCE_LAYER_MM = 0.20
SLICE_TIMEOUT_S = 300.0
PRUSA_VENDOR_INI_ENV = "DANA_PRUSA_VENDOR_INI"
ORCA_PATH_ENV = "DANA_ORCA_PATH"
ORCA_PROFILES_ENV = "DANA_ORCA_PROFILES_DIR"


@dataclass
class SliceEstimate:
    estimate_source: str
    backend_name: str
    print_time_s: float
    filament_g: float
    filament_mm3: float
    filament_m: float
    material_cost_usd: float
    layer_height_mm: float
    notes: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def print_time_min(self) -> float:
        return self.print_time_s / 60.0

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["print_time_min"] = round(self.print_time_min, 1)
        out["print_time_label"] = time_label(self.print_time_s)
        return out


def time_label(seconds: float) -> str:
    minutes = int(round(seconds / 60.0))
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins:02d}m" if hours else f"{mins} min"


def _filament_numbers(mm3: float, printer: PrinterProfile, material: MaterialProfile) -> dict[str, float]:
    grams = mm3 * material.density_g_cm3 / 1000.0
    cross_section = math.pi * (printer.filament_diameter_mm / 2) ** 2
    return {
        "filament_g": round(grams, 2),
        "filament_mm3": round(mm3, 1),
        "filament_m": round(mm3 / cross_section / 1000.0, 2),
        "material_cost_usd": round(grams / 1000.0 * material.cost_per_kg_usd, 2),
    }


class SlicerUnavailable(RuntimeError):
    """This backend can't serve this printer/material on this host."""


# --- analytical --------------------------------------------------------------------


def mesh_stats(mesh: Any) -> dict[str, float]:
    bounds = mesh.bounds
    return {
        "volume_mm3": float(abs(mesh.volume)),
        "area_mm2": float(mesh.area),
        "height_mm": float(bounds[1][2] - bounds[0][2]),
    }


class AnalyticalBackend:
    name = "analytical"

    def available_for(self, printer: PrinterProfile, material: MaterialProfile) -> bool:  # noqa: ARG002
        return True

    def estimate_stats(self, stats: dict[str, float], printer: PrinterProfile, material: MaterialProfile,
                       quality: PrintQualityPreset) -> SliceEstimate:
        h = quality.layer_height_mm
        shell_t = quality.perimeters * 1.125 * printer.nozzle_diameter_mm
        volume = stats["volume_mm3"]
        shell = min(volume, stats["area_mm2"] * shell_t)
        extruded = shell + (volume - shell) * quality.infill_fraction
        efficiency = min(ANALYTICAL_FLOW_EFFICIENCY * h / REFERENCE_LAYER_MM, ANALYTICAL_MAX_EFFICIENCY)
        flow = printer.max_volumetric_flow_mm3_s * material.flow_factor * efficiency
        layers = max(1, math.ceil(stats["height_mm"] / h - 1e-9))
        seconds = extruded / flow + layers * printer.layer_overhead_s
        notes = []
        if printer.id != "prusa_mk4s":
            notes.append("analytical model calibrated on a Prusa MK4; other printers are approximate")
        if not math.isclose(h, REFERENCE_LAYER_MM):
            notes.append(f"layer height {h:g} mm scales the calibrated 0.20 mm flow; approximate")
        return SliceEstimate(
            estimate_source=ANALYTICAL, backend_name=self.name, print_time_s=round(seconds, 1),
            layer_height_mm=h, notes=notes,
            details={"layers": layers, "effective_flow_mm3_s": round(flow, 2), "shell_mm3": round(shell, 1)},
            **_filament_numbers(extruded, printer, material),
        )

    def estimate(self, model_path: Path, printer: PrinterProfile, material: MaterialProfile,
                 quality: PrintQualityPreset, **_: Any) -> SliceEstimate:
        import trimesh

        mesh = trimesh.load(str(model_path), force="mesh")
        return self.estimate_stats(mesh_stats(mesh), printer, material, quality)


# --- shared slicer helpers ---------------------------------------------------------------

_SETTINGS_ID_RE = re.compile(r"^;\s*printer_settings_id\s*=\s*\"?([^\"\r\n]*)\"?\s*$", re.M)


def gcode_printer_id(gcode: str) -> str | None:
    m = _SETTINGS_ID_RE.search(gcode)
    return m.group(1).strip() if m else None


_BGCODE_MAGIC = b"GCDE"  # PrusaSlicer's binary G-code (.bgcode) file signature


def gcode_setting(gcode: str, key: str) -> str | None:
    """A ``; key = value`` line from the slicer's config block, unquoted."""
    # [ \t] not \s: an empty value ("; printer_model = ") must not read the next line.
    m = re.search(r"^;[ \t]*" + re.escape(key) + r"[ \t]*=[ \t]*(.*?)[ \t\r]*$", gcode, re.M)
    return m.group(1).strip().strip('"') if m else None


def _bed_max(bed_shape: str | None) -> tuple[float, float] | None:
    try:
        points = [tuple(float(c) for c in pt.split("x")) for pt in (bed_shape or "").split(",") if pt.strip()]
        return (max(x for x, _ in points), max(y for _, y in points)) if points else None
    except ValueError:
        return None


def check_prusa_gcode(raw: bytes, expected: dict[str, Any]) -> dict[str, Any]:
    """What a PrusaSlicer .gcode file says about itself, and every way it
    differs from ``expected`` (``printer_settings_id``, ``print_settings_id``,
    ``filament_settings_id``, ``printer_model``, ``nozzle_diameter_mm``,
    ``layer_height_mm``, ``bed_mm``). ``problems`` empty means the file is
    ASCII G-code for exactly that machine, with printed layers.

    v1.1: a ``.gcode`` holding binary ``.bgcode`` bytes, a config the CLI
    silently replaced with "- default FFF -" (a 200 mm bed), or an empty
    printer model (``M862.3 P ""``) is never reported as slicer-verified.
    Without ``text`` in the result the file was not G-code text at all."""
    if raw.startswith(_BGCODE_MAGIC):
        return {"problems": ["binary G-code (.bgcode) was written; ASCII G-code (binary_gcode = 0) is required"]}
    if b"\x00" in raw:
        return {"problems": ["the G-code contains NUL bytes; it is not ASCII text"]}
    problems: list[str] = []
    gcode = raw.decode("utf-8", errors="replace")
    first = gcode.split("\n", 1)[0].rstrip("\r")
    if not first.startswith("; generated by PrusaSlicer"):
        problems.append(f"no PrusaSlicer header (first line {first[:60]!r})")
    facts: dict[str, Any] = {key: gcode_setting(gcode, key) for key in (
        "printer_settings_id", "print_settings_id", "filament_settings_id", "printer_model", "binary_gcode",
        "support_material", "support_material_auto", "brim_width", "skirts")}
    facts["generated_by"] = first.removeprefix("; generated by ").split(" on ", 1)[0] or None
    facts["layers"] = gcode.count(";LAYER_CHANGE")
    facts["extrusion_moves"] = len(re.findall(r"^G1 [^;\n]*\bE\d*\.?\d+", gcode, re.M))
    m = re.search(r"^;\s*filament used \[mm\]\s*=\s*([\d.]+)", gcode, re.M)
    facts["filament_mm"] = float(m.group(1)) if m else None
    m = re.search(r'^M862\.3 P\s*"([^"]*)"', gcode, re.M)
    facts["model_check"] = m.group(1) if m else None
    # The firmware's nozzle check: M862.1 P<diameter> A<abrasive> F<high flow>.
    nozzle_m = re.search(r"^M862\.1 P([\d.]+)(?: A(\d))?(?: F(\d))?", gcode, re.M)
    facts["nozzle_check"] = nozzle_m.group(0) if nozzle_m else None
    facts["nozzle_high_flow"] = (gcode_setting(gcode, "nozzle_high_flow") or "").split(",")[0] or None
    for key in ("printer_settings_id", "print_settings_id", "filament_settings_id", "printer_model"):
        want = expected.get(key)
        if want and facts.get(key) != want:
            problems.append(f"{key} is {facts.get(key)!r}, expected {want!r}")
    if expected.get("printer_model") and facts["model_check"] not in (None, expected["printer_model"]):
        problems.append(f"the printer model check is M862.3 P {facts['model_check']!r}")
    want_hf = expected.get("nozzle_high_flow")
    if want_hf is not None:
        flag = "1" if want_hf else "0"
        if facts["nozzle_high_flow"] not in (None, flag):
            problems.append(f"nozzle_high_flow is {facts['nozzle_high_flow']}, expected {flag}")
        if nozzle_m and nozzle_m.group(3) is not None and nozzle_m.group(3) != flag:
            problems.append(f"the nozzle check is {facts['nozzle_check']!r}, expected F{flag}")
    if facts["binary_gcode"] not in (None, "0"):
        problems.append(f"binary_gcode = {facts['binary_gcode']}")
    for key, field in (("nozzle_diameter", "nozzle_diameter_mm"), ("layer_height", "layer_height_mm")):
        want, got = expected.get(field), gcode_setting(gcode, key)
        try:
            facts[field] = float(got.split(",")[0]) if got else None
        except ValueError:
            facts[field] = None
        if want is not None and (facts[field] is None or abs(facts[field] - float(want)) > 1e-6):
            problems.append(f"{key} is {got!r}, expected {float(want):g}")
    facts["bed_mm"] = _bed_max(gcode_setting(gcode, "bed_shape"))
    if expected.get("bed_mm") and facts["bed_mm"] != tuple(float(v) for v in expected["bed_mm"]):
        problems.append(f"bed is {facts['bed_mm']}, expected {tuple(expected['bed_mm'])} mm")
    if facts["layers"] < 1 or facts["extrusion_moves"] < 1:
        problems.append(f"no printed layers ({facts['layers']} layer changes, {facts['extrusion_moves']} extrusions)")
    return {"problems": problems, "facts": facts, "text": gcode}


def _run(command: list[str], timeout: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise SlicerUnavailable(f"slicer executable vanished: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise SlicerUnavailable(f"slicer timed out after {timeout:g} s") from exc


def _tail(proc: subprocess.CompletedProcess) -> str:
    lines = [ln for ln in ((proc.stdout or "") + (proc.stderr or "")).splitlines() if ln.strip() and "=>" not in ln]
    return "\n".join(lines[-3:]) or f"exit code {proc.returncode}"


# --- PrusaSlicer -----------------------------------------------------------------------------


def find_prusaslicer() -> str | None:
    from dana.plugins.hardware.slicer import _SLICER_NAMES, windows_prusa_installs

    override = (os.environ.get("DANA_SLICER_PATH") or "").strip()
    if override and "prusa" in Path(override).name.lower():
        return override
    for name in _SLICER_NAMES:
        found = shutil.which(name)
        if found:
            return found
    installs = windows_prusa_installs()
    return str(installs[0]) if installs else None


def prusa_profile_roots(exe: str) -> list[Path]:
    """Where PrusaSlicer's bundled vendor profiles live, for the binary ``exe``:
    next to it (Windows install), in the macOS app bundle, or in the
    distribution data dir (Debian/Ubuntu/Fedora ``/usr/bin/prusa-slicer`` ->
    ``/usr/share/PrusaSlicer/profiles``)."""
    base = Path(exe).resolve().parent
    return [
        base / "resources" / "profiles",
        base.parent / "Resources" / "profiles",
        base.parent / "share" / "PrusaSlicer" / "profiles",
    ]


def _parse_ini_sections(text: str) -> dict[tuple[str, str], dict[str, str]]:
    sections: dict[tuple[str, str], dict[str, str]] = {}
    current: dict[str, str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            head = stripped[1:-1]
            current = sections.setdefault(tuple(head.split(":", 1)), {}) if ":" in head else None
        elif current is not None and "=" in line and not stripped.startswith(("#", ";")):
            key, _, value = line.partition("=")
            current[key.strip()] = value.strip()
    return sections


@lru_cache(maxsize=8)
def _vendor_sections(path: str, mtime: float) -> dict[tuple[str, str], dict[str, str]]:  # noqa: ARG001 - cache key
    return _parse_ini_sections(Path(path).read_text(encoding="utf-8", errors="replace"))


def _resolve_ini(sections: dict[tuple[str, str], dict[str, str]], kind: str, name: str,
                 seen: tuple[str, ...] = ()) -> dict[str, str]:
    if (kind, name) not in sections:
        raise SlicerUnavailable(f"vendor bundle has no [{kind}:{name}]")
    if name in seen:
        raise SlicerUnavailable(f"inherits cycle at [{kind}:{name}]")
    own = sections[(kind, name)]
    out: dict[str, str] = {}
    for parent in (p.strip() for p in own.get("inherits", "").split(";")):
        if parent:
            out.update(_resolve_ini(sections, kind, parent, (*seen, name)))
    out.update(own)
    return out


# printer_model and printer_variant are kept: the MK4S start G-code checks
# the model with M862.3 P "[printer_model]", which was empty before v1.1.
_NOT_SETTINGS = {"inherits", "compatible_printers", "compatible_printers_condition", "compatible_prints",
                 "compatible_prints_condition", "renamed_from", "alias",
                 "default_print_profile", "default_filament_profile", "printer_vendor"}


def flatten_prusa_config(vendor_ini: Path, printer: str, print_preset: str, filament: str,
                         layer_height_mm: float, *, supports: bool | None = None) -> tuple[str, list[str]]:
    """One .ini with the three presets' settings merged, plus notes on
    overrides. ``supports`` pins support generation on (automatic) or off;
    None keeps the presets' own setting."""
    sections = _vendor_sections(str(vendor_ini), vendor_ini.stat().st_mtime)
    cfg: dict[str, str] = {}
    for kind, name in (("printer", printer), ("print", print_preset), ("filament", filament)):
        cfg.update(_resolve_ini(sections, kind, name))
    for key in _NOT_SETTINGS:
        cfg.pop(key, None)
    cfg.update({"printer_settings_id": printer, "print_settings_id": print_preset,
                "filament_settings_id": f'"{filament}"', "binary_gcode": "0"})
    if supports is not None:
        flag = "1" if supports else "0"
        cfg.update({"support_material": flag, "support_material_auto": flag})
    notes = []
    preset_layer = float(cfg.get("layer_height", layer_height_mm) or layer_height_mm)
    if not math.isclose(preset_layer, layer_height_mm, abs_tol=1e-6):
        notes.append(f"print preset {print_preset!r} is {preset_layer:g} mm; layer_height overridden to {layer_height_mm:g} mm")
        cfg["layer_height"] = f"{layer_height_mm:g}"
    return "".join(f"{k} = {v}\n" for k, v in sorted(cfg.items())), notes


class PrusaSlicerBackend:
    name = "prusaslicer"

    def __init__(self, executable: str | None = None) -> None:
        self._exe = executable

    @property
    def executable(self) -> str | None:
        return self._exe or find_prusaslicer()

    def vendor_ini(self, hints: dict[str, Any]) -> Path | None:
        override = (os.environ.get(PRUSA_VENDOR_INI_ENV) or hints.get("vendor_ini") or "").strip()
        if override:
            return Path(override) if Path(override).is_file() else None
        exe = self.executable
        if not exe:
            return None
        name = f"{hints.get('vendor', 'PrusaResearch')}.ini"
        for root in prusa_profile_roots(exe):
            if (root / name).is_file():
                return root / name
        return None

    def _presets(self, printer: PrinterProfile, material: MaterialProfile) -> tuple[dict[str, Any], str] | None:
        hints = dict(printer.slicer_hints.get("prusaslicer") or {})
        filament = (hints.get("filaments") or {}).get(material.id)
        if not hints.get("printer") or not hints.get("print") or not filament:
            return None
        return hints, filament

    def why_unavailable(self, printer: PrinterProfile, material: MaterialProfile) -> str | None:
        presets = self._presets(printer, material)
        if presets is None:
            return f"no PrusaSlicer presets for {printer.id} + {material.id}"
        if not self.executable:
            return "PrusaSlicer not found (set DANA_SLICER_PATH)"
        if not self.vendor_ini(presets[0]):
            return f"PrusaSlicer's {presets[0].get('vendor', 'PrusaResearch')}.ini vendor bundle not found"
        return None

    def available_for(self, printer: PrinterProfile, material: MaterialProfile) -> bool:
        return self.why_unavailable(printer, material) is None

    def config_text(self, printer: PrinterProfile, material: MaterialProfile,
                    quality: PrintQualityPreset, *, supports: bool | None = None) -> tuple[str, list[str], str]:
        presets = self._presets(printer, material)
        if presets is None:
            raise SlicerUnavailable(f"no PrusaSlicer presets for {printer.id} + {material.id}")
        hints, filament = presets
        vendor = self.vendor_ini(hints)
        if vendor is None:
            raise SlicerUnavailable("PrusaSlicer or its vendor profile bundle not found")
        text, notes = flatten_prusa_config(vendor, hints["printer"], hints["print"], filament, quality.layer_height_mm,
                                           supports=supports)
        return text, notes, hints["printer"]

    @staticmethod
    def expected_header(text: str, printer: PrinterProfile, quality: PrintQualityPreset) -> dict[str, Any]:
        """What G-code sliced from ``text`` (config_text's .ini) must name."""
        cfg = dict(line.split(" = ", 1) for line in text.splitlines() if " = " in line)
        return {"printer_settings_id": cfg.get("printer_settings_id"),
                "print_settings_id": cfg.get("print_settings_id"),
                "filament_settings_id": (cfg.get("filament_settings_id") or "").strip('"') or None,
                "printer_model": cfg.get("printer_model") or None,
                "nozzle_high_flow": (cfg["nozzle_high_flow"].split(",")[0].strip() == "1"
                                     if cfg.get("nozzle_high_flow") else None),
                "nozzle_diameter_mm": printer.nozzle_diameter_mm, "layer_height_mm": quality.layer_height_mm,
                "bed_mm": (printer.bed_x_mm, printer.bed_y_mm) if printer.bed_shape == "rect" else None}

    def slice_to(self, model_path: Path, out_path: Path, printer: PrinterProfile, material: MaterialProfile,
                 quality: PrintQualityPreset, *, supports: bool = False, keep_positions: bool = False,
                 timeout: float = SLICE_TIMEOUT_S) -> dict[str, Any]:
        """Slice into ``out_path``; returns parsed estimates and the header check."""
        from dana.plugins.manufacturing.dfm import parse_gcode_estimates, parse_stability_issues

        exe = self.executable
        if not exe:
            raise SlicerUnavailable("PrusaSlicer not found")
        text, notes, expected = self.config_text(printer, material, quality, supports=supports)
        header = self.expected_header(text, printer, quality)
        with tempfile.TemporaryDirectory(prefix="dana_prusa_cfg_") as tmp:
            ini = Path(tmp) / "flattened.ini"
            ini.write_text(text, encoding="utf-8")
            command = [exe, "--load", str(ini), "--export-gcode", "--output", str(out_path)]
            if keep_positions:
                command.append("--dont-arrange")
            command.append(str(model_path))
            out_path.unlink(missing_ok=True)
            proc = _run(command, timeout)
        if proc.returncode != 0 or not out_path.is_file():
            # PrusaSlicer exits 0 and writes nothing when the part is off the bed.
            raise SlicerUnavailable(f"PrusaSlicer did not write G-code: {_tail(proc)}")
        check = check_prusa_gcode(out_path.read_bytes(), header)
        if "text" not in check:  # binary, or not text at all
            raise SlicerUnavailable(f"PrusaSlicer output rejected: {check['problems'][0]}")
        gcode = check["text"]
        found = gcode_printer_id(gcode)
        estimates = parse_gcode_estimates(gcode)
        if estimates.get("print_time_s") is None:
            raise SlicerUnavailable("PrusaSlicer G-code has no time estimate")
        if not estimates.get("filament_g"):
            check["problems"].append("the G-code reports no filament use")
        if check["facts"].get("filament_mm"):
            estimates["filament_m"] = round(check["facts"]["filament_mm"] / 1000.0, 3)
        return {"estimates": estimates, "notes": notes, "expected_printer": expected, "header_printer": found,
                "verified": found == expected and not check["problems"], "problems": check["problems"],
                "facts": check["facts"], "supports_enabled": bool(supports),
                "stability_issues": parse_stability_issues((proc.stdout or "") + (proc.stderr or "")),
                "presets": {"backend": self.name, "printer": header["printer_settings_id"],
                            "print": header["print_settings_id"], "filament": header["filament_settings_id"]},
                "output_format": "gcode"}

    def estimate(self, model_path: Path, printer: PrinterProfile, material: MaterialProfile,
                 quality: PrintQualityPreset, *, supports: bool = False, timeout: float = SLICE_TIMEOUT_S) -> SliceEstimate:
        with tempfile.TemporaryDirectory(prefix="dana_prusa_est_") as tmp:
            result = self.slice_to(Path(model_path), Path(tmp) / "estimate.gcode", printer, material, quality,
                                   supports=supports, timeout=timeout)
        if not result["verified"]:
            problems = "; ".join(result.get("problems") or ())
            raise SlicerUnavailable(
                f"G-code names printer {result['header_printer']!r}, expected {result['expected_printer']!r}"
                + (f" ({problems})" if problems else ""))
        est = result["estimates"]
        grams = float(est.get("filament_g") or 0.0)
        mm3 = float(est.get("filament_cm3") or grams / material.density_g_cm3) * 1000.0
        return SliceEstimate(
            estimate_source=SLICER_VERIFIED, backend_name=self.name, print_time_s=float(est["print_time_s"]),
            layer_height_mm=quality.layer_height_mm, notes=result["notes"],
            details={"printer_settings_id": result["header_printer"],
                     "stability_issues": result["stability_issues"], "supports_enabled": supports},
            **_filament_numbers(mm3, printer, material),
        )


# --- OrcaSlicer ------------------------------------------------------------------------------
#
# Layout facts (checked against github.com/OrcaSlicer/OrcaSlicer, main branch):
# * resources/profiles/<Vendor>.json is the vendor index: machine_list,
#   process_list and filament_list entries carry "name" and "sub_path"
#   (filaments may sit in sub-folders such as BBL/filament/P1P/).
# * Generic filaments for non-BBL vendors live in OrcaFilamentLibrary
#   ("Generic PLA @System", ...); Voron.json's own filament_list is empty.
# * A preset is compatible with a machine when its "compatible_printers"
#   lists the machine, or when it has neither that list nor a
#   "compatible_printers_condition" (TolerCAD cannot evaluate Orca's
#   condition language, so a condition alone fails closed).
# * "--slice 0" slices every plate; the outputs are plate_<n>.gcode.
# Live-verified against the real OrcaSlicer 2.5.4 Windows binary (see
# tests/plugins/manufacturing/test_orca_live_smoke.py):
# * "--load-settings machine.json;process.json" (";" separator) loads both;
# * the G-code carries "; generated by OrcaSlicer 2.5.4 on ...", "; total
#   layer number: N", printer/print/filament_settings_id (the filament one
#   quoted), printer_model, nozzle_diameter, layer_height, printable_area,
#   "; filament used [mm]/[g]", and either "; estimated printing time (normal
#   mode) = ..." (Voron) or "; model printing time: ...; total estimated time:
#   ..." (Bambu; TolerCAD reports the total);
# * OrcaFilamentLibrary's "Generic * @System" filaments have no
#   compatible_printers and no condition, so they are usable on Bambu machines;
# * release installers do NOT ship the JSON tree: resources/profiles holds one
#   packed binary cache per vendor (<Vendor>.opc, magic "ZCRO"), an
#   undocumented format TolerCAD does not decode. The JSON comes from the
#   official source tree at the same release tag (DANA_ORCA_PROFILES_DIR), and
#   is only used when each vendor's JSON "version" equals the version in the
#   installed cache's header (see orca_profile_source_problem).

ORCA_PROFILES_ENV_ALIAS = "DANA_ORCA_PROFILE_DIR"
ORCA_FILAMENT_LIBRARY = "OrcaFilamentLibrary"
_ORCA_KINDS = {"machine_list": "machine", "process_list": "process", "filament_list": "filament"}
_ORCA_NAMES = ("orca-slicer", "OrcaSlicer", "orcaslicer")


def find_orcaslicer() -> str | None:
    """``DANA_ORCA_PATH`` (only if it exists), PATH, then the standard
    Windows / macOS install locations. A Linux AppImage or Flatpak is used
    through ``DANA_ORCA_PATH`` (an extracted AppImage's ``bin/orca-slicer``)."""
    override = (os.environ.get(ORCA_PATH_ENV) or "").strip()
    if override:
        return override if Path(override).is_file() else None
    for name in _ORCA_NAMES:
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "OrcaSlicer" / "orca-slicer.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "OrcaSlicer" / "orca-slicer.exe",
        Path("/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"),
    ]
    for path in candidates:
        if str(path).strip() and path.is_file():
            return str(path)
    return None


def orca_profile_roots(exe: str) -> list[Path]:
    """Where OrcaSlicer's bundled ``profiles`` folder can sit for ``exe``:
    next to it (Windows installer / portable zip), in the macOS bundle, one
    level up (extracted AppImage ``squashfs-root/bin`` -> ``resources``), or
    under ``share/OrcaSlicer`` (FHS installs, Flatpak ``/app``)."""
    base = Path(exe).resolve().parent
    return [
        base / "resources" / "profiles",
        base.parent / "Resources" / "profiles",
        base.parent / "resources" / "profiles",
        base.parent / "share" / "OrcaSlicer" / "resources" / "profiles",
        base.parent / "share" / "OrcaSlicer" / "profiles",
    ]


def orca_profiles_root(exe: str | None) -> Path | None:
    """``DANA_ORCA_PROFILES_DIR`` (or ``DANA_ORCA_PROFILE_DIR``), else the first
    of ``orca_profile_roots(exe)`` that exists."""
    override = (os.environ.get(ORCA_PROFILES_ENV) or os.environ.get(ORCA_PROFILES_ENV_ALIAS) or "").strip()
    if override:
        return Path(override) if Path(override).is_dir() else None
    return orca_installed_root(exe)


def orca_installed_root(exe: str | None) -> Path | None:
    """The profiles folder shipped with ``exe`` (ignores the env override)."""
    if not exe:
        return None
    return next((root for root in orca_profile_roots(exe) if root.is_dir()), None)


_OPC_MAGIC = b"ZCRO"


def opc_header(path: Path) -> tuple[str, str] | None:
    """``(vendor, version)`` from the header of a packed ``<Vendor>.opc``
    profile cache, or None when it does not have exactly the layout observed
    in OrcaSlicer 2.5.4 ("ZCRO", u32 format, 16 bytes, then u64-length-prefixed
    vendor and version strings). Only these two header fields are read; the
    presets inside are never decoded."""
    import struct

    try:
        with path.open("rb") as fh:
            head = fh.read(512)
    except OSError:
        return None
    if len(head) < 0x20 or head[:4] != _OPC_MAGIC:
        return None
    fields, offset = [], 0x18
    for _ in range(2):
        if offset + 8 > len(head):
            return None
        size = struct.unpack_from("<Q", head, offset)[0]
        raw = head[offset + 8:offset + 8 + size]
        if not 0 < size <= 128 or len(raw) != size or not re.fullmatch(rb"[\x21-\x7e][\x20-\x7e]*", raw):
            return None
        fields.append(raw.decode("ascii"))
        offset += 8 + size
    return fields[0], fields[1]


def _version_key(text: Any) -> tuple[int, ...] | None:
    """``"02.08.00.16"`` and ``"2.8.0.16"`` both -> ``(2, 8, 0, 16)``."""
    parts = str(text or "").strip().split(".")
    return tuple(int(p) for p in parts) if parts and all(p.isdigit() for p in parts) else None


def orca_vendor_version(root: Path, vendor: str) -> tuple[str, str] | None:
    """``(version, source file)`` of ``vendor``'s profiles in ``root``: the
    JSON index's ``version``, else the packed cache's header."""
    manifest = root / f"{vendor}.json"
    if manifest.is_file():
        try:
            version = _read_json(manifest).get("version")
        except (OSError, ValueError):
            version = None
        return (str(version), str(manifest)) if version else None
    packed = root / f"{vendor}.opc"
    header = opc_header(packed) if packed.is_file() else None
    return (header[1], str(packed)) if header and header[0] == vendor else None


def orca_profile_source_problem(root: Path, installed: Path | None, vendor: str) -> str | None:
    """Why ``vendor``'s JSON profiles in ``root`` may not be used with the
    OrcaSlicer whose own profiles are in ``installed``, or None.

    Fail closed: ``root`` without ``<vendor>.json`` while a packed
    ``<vendor>.opc`` is there (a release install) names the cache; JSON from
    elsewhere must carry the installed release's vendor version, and an
    installed cache whose version cannot be read refuses rather than guesses."""
    if not (root / f"{vendor}.json").is_file():
        packed = next((d / f"{vendor}.opc" for d in (root, installed) if d and (d / f"{vendor}.opc").is_file()), None)
        if packed is None:
            return None  # nothing of this vendor here; the preset lookup reports it
        header = opc_header(packed)
        return (f"OrcaSlicer ships the {vendor} profiles only as a packed binary cache ({packed}"
                + (f", vendor version {header[1]}" if header else "") + "), which TolerCAD does not decode; "
                f"set {ORCA_PROFILES_ENV} to resources/profiles of the official OrcaSlicer source at the "
                "installed release tag")
    if installed is None or installed.resolve() == root.resolve():
        return None
    if not (installed / f"{vendor}.json").is_file() and not (installed / f"{vendor}.opc").is_file():
        return None  # the install has no copy of this vendor to compare with
    have, want = orca_vendor_version(root, vendor), orca_vendor_version(installed, vendor)
    if want is None:
        return (f"cannot read the {vendor} profile version shipped with OrcaSlicer in {installed}; "
                f"refusing the JSON in {root} (failing closed)")
    if have is None or _version_key(have[0]) is None or _version_key(have[0]) != _version_key(want[0]):
        return (f"{vendor} profiles in {root} are version {have[0] if have else 'unknown'}, but the installed "
                f"OrcaSlicer ships {want[0]} ({want[1]}); use resources/profiles from the matching release tag")
    return None



def _read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


@lru_cache(maxsize=32)
def _orca_vendor_index(root: str, vendor: str, stamp: float) -> dict[str, dict[str, str]]:  # noqa: ARG001
    """``{kind: {name: path}}`` for one vendor: the vendor index's entries,
    then any profile JSON on disk the index does not list (base profiles)."""
    base = Path(root)
    index: dict[str, dict[str, str]] = {kind: {} for kind in _ORCA_KINDS.values()}
    manifest = base / f"{vendor}.json"
    if manifest.is_file():
        try:
            data = _read_json(manifest)
        except (OSError, ValueError):
            data = {}
        for key, kind in _ORCA_KINDS.items():
            for entry in data.get(key) or []:
                if isinstance(entry, dict) and entry.get("name") and entry.get("sub_path"):
                    path = base / vendor / str(entry["sub_path"])
                    if path.is_file():
                        index[kind].setdefault(str(entry["name"]), str(path))
    for kind in index:
        folder = base / vendor / kind
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.json")):
            try:
                name = str(_read_json(path).get("name") or path.stem)
            except (OSError, ValueError):
                continue
            index[kind].setdefault(name, str(path))
    return index


def _vendor_index(root: Path, vendor: str) -> dict[str, dict[str, str]]:
    manifest = root / f"{vendor}.json"
    folder = root / vendor
    stamp = max((p.stat().st_mtime for p in (manifest, folder) if p.exists()), default=0.0)
    return _orca_vendor_index(str(root), vendor, stamp)


def _orca_lookup(root: Path, vendor: str, kind: str, name: str) -> Path | None:
    for source in (vendor, ORCA_FILAMENT_LIBRARY) if vendor != ORCA_FILAMENT_LIBRARY else (vendor,):
        found = _vendor_index(root, source).get(kind, {}).get(name)
        if found:
            return Path(found)
    return None


def _flatten_orca(root: Path, vendor: str, kind: str, name: str, seen: tuple[str, ...] = ()) -> dict[str, Any]:
    path = _orca_lookup(root, vendor, kind, name)
    if path is None:
        raise SlicerUnavailable(f"OrcaSlicer {kind} profile {name!r} not found under {root} "
                                f"({vendor}{' or ' + ORCA_FILAMENT_LIBRARY if vendor != ORCA_FILAMENT_LIBRARY else ''})")
    if name in seen:
        raise SlicerUnavailable(f"inherits cycle at {name!r}")
    try:
        own = _read_json(path)
    except (OSError, ValueError) as exc:
        raise SlicerUnavailable(f"OrcaSlicer profile {path} is unreadable: {exc}") from exc
    out: dict[str, Any] = {}
    if own.get("inherits"):
        out.update(_flatten_orca(root, vendor, kind, str(own["inherits"]), (*seen, name)))
    out.update(own)
    out.pop("inherits", None)
    out["name"] = name
    return out


def flatten_orca_profile(kind_dir: Path, name: str, seen: tuple[str, ...] = ()) -> dict[str, Any]:
    """Merge an Orca profile in ``kind_dir`` (searched recursively, matched by
    its ``name``) with its ``inherits`` chain from the same folder."""
    index: dict[str, Path] = {}
    for path in sorted(kind_dir.rglob("*.json")):
        try:
            index.setdefault(str(_read_json(path).get("name", path.stem)), path)
        except (OSError, ValueError):
            continue
    if name not in index:
        raise SlicerUnavailable(f"Orca profile {name!r} not in {kind_dir}")
    if name in seen:
        raise SlicerUnavailable(f"inherits cycle at {name!r}")
    own = _read_json(index[name])
    out: dict[str, Any] = {}
    if own.get("inherits"):
        out.update(flatten_orca_profile(kind_dir, own["inherits"], (*seen, name)))
    out.update(own)
    out.pop("inherits", None)
    out["name"] = name
    return out


def orca_compatible(profile: dict[str, Any], machine: str) -> str | None:
    """None when ``profile`` (flattened) may be used with ``machine`` by
    Orca's own rule, else the reason it may not."""
    printers = profile.get("compatible_printers") or []
    if isinstance(printers, str):
        printers = [p for p in printers.split(";") if p.strip()]
    if printers:
        return None if machine in printers else f"{profile.get('name')!r} does not list {machine!r} in compatible_printers"
    if str(profile.get("compatible_printers_condition") or "").strip():
        return (f"{profile.get('name')!r} is limited by a compatible_printers_condition TolerCAD cannot evaluate "
                "(failing closed)")
    return None


def _first(value: Any) -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    return None if value is None else str(value).split(";")[0].strip().strip('"') or None


def _float(value: Any) -> float | None:
    try:
        return float(_first(value) or "")
    except ValueError:
        return None


def _area_max(value: Any) -> tuple[float, float] | None:
    points = value if isinstance(value, list) else str(value or "").split(",")
    return _bed_max(",".join(str(p) for p in points))


@dataclass
class OrcaPresets:
    """The three OrcaSlicer presets for one printer + material, flattened."""

    root: Path
    vendor: str
    machine: str
    process: str
    filament: str
    machine_cfg: dict[str, Any]
    process_cfg: dict[str, Any]
    filament_cfg: dict[str, Any]
    skipped: list[str] = field(default_factory=list)

    def provenance(self) -> dict[str, Any]:
        return {"backend": "orcaslicer", "profiles_root": str(self.root), "vendor": self.vendor,
                "machine": self.machine, "process": self.process, "filament": self.filament,
                "skipped_filaments": list(self.skipped)}


def orca_hints(printer: PrinterProfile) -> dict[str, Any] | None:
    """``slicer_hints["orcaslicer"]`` with ``filaments`` as ``{material: [names]}``
    (a pre-v1.3 single ``filament`` string counts as the PLA preset)."""
    hints = dict(printer.slicer_hints.get("orcaslicer") or {})
    if not all(hints.get(k) for k in ("vendor", "machine", "process")):
        return None
    filaments: dict[str, list[str]] = {}
    for material, names in dict(hints.get("filaments") or {}).items():
        filaments[str(material)] = [names] if isinstance(names, str) else [str(n) for n in names]
    if hints.get("filament") and "pla" not in filaments:
        filaments["pla"] = [str(hints["filament"])]
    if not filaments:
        return None
    hints["filaments"] = filaments
    return hints


def resolve_orca_presets(root: Path, printer: PrinterProfile, material: MaterialProfile, *,
                         installed: Path | None = None) -> OrcaPresets:
    """The machine, process and first compatible filament preset for this
    printer + material, checked against TolerCAD's own printer profile (nozzle
    and bed) before anything runs, and (``installed``: the profiles folder of
    the OrcaSlicer that will run) against the installed release's vendor
    versions. Raises ``SlicerUnavailable`` naming exactly what is missing or
    mismatched."""
    hints = orca_hints(printer)
    if hints is None:
        raise SlicerUnavailable(f"{printer.id} has no OrcaSlicer presets in its slicer_hints")
    candidates = hints["filaments"].get(material.id)
    if not candidates:
        raise SlicerUnavailable(f"no OrcaSlicer filament preset is mapped for {printer.id} + {material.id}")
    vendor, machine_name, process_name = str(hints["vendor"]), str(hints["machine"]), str(hints["process"])
    for source in dict.fromkeys((vendor, ORCA_FILAMENT_LIBRARY)):
        problem = orca_profile_source_problem(root, installed, source)
        if problem:
            raise SlicerUnavailable(problem)
    if not (root / vendor).is_dir() and not (root / f"{vendor}.json").is_file():
        raise SlicerUnavailable(f"OrcaSlicer vendor folder {vendor!r} not found in {root}")
    machine = _flatten_orca(root, vendor, "machine", machine_name)
    process = _flatten_orca(root, vendor, "process", process_name)
    reason = orca_compatible(process, machine_name)
    if reason:
        raise SlicerUnavailable(f"process preset {reason}")
    nozzle = _float(machine.get("nozzle_diameter"))
    if nozzle is None or abs(nozzle - printer.nozzle_diameter_mm) > 1e-6:
        raise SlicerUnavailable(f"machine preset {machine_name!r} has nozzle {machine.get('nozzle_diameter')!r}, "
                                f"but {printer.id} is a {printer.nozzle_diameter_mm:g} mm nozzle")
    if printer.bed_shape == "rect":
        bed = _area_max(machine.get("printable_area"))
        if bed != (float(printer.bed_x_mm), float(printer.bed_y_mm)):
            raise SlicerUnavailable(f"machine preset {machine_name!r} has printable area {bed}, but {printer.id} is "
                                    f"{printer.bed_x_mm:g} x {printer.bed_y_mm:g} mm")
    skipped: list[str] = []
    for name in candidates:
        try:
            filament = _flatten_orca(root, vendor, "filament", name)
        except SlicerUnavailable as exc:
            skipped.append(str(exc))
            continue
        reason = orca_compatible(filament, machine_name)
        if reason:
            skipped.append(f"filament {reason}")
            continue
        return OrcaPresets(root, vendor, machine_name, process_name, name, machine, process, filament, skipped)
    raise SlicerUnavailable(f"no compatible OrcaSlicer filament preset for {printer.id} + {material.id}: "
                            + "; ".join(skipped))


_ORCA_GENERATED_RE = re.compile(r"^;\s*generated by (OrcaSlicer[^\r\n]*?)(?: on [^\r\n]*)?\s*$", re.M)
_ORCA_LAYERS_RE = re.compile(r"^;\s*total layer number:\s*(\d+)", re.M)
_ORCA_TOTAL_TIME_RE = re.compile(r";\s*total estimated time:\s*([^\r\n;]+)", re.I)
_ORCA_FILAMENT_MM_RE = re.compile(r"^;\s*(?:total )?filament used \[mm\]\s*[=:]\s*([\d.,\s]+)", re.M)


def check_orca_gcode(raw: bytes, expected: dict[str, Any]) -> dict[str, Any]:
    """What an OrcaSlicer .gcode says about itself, and every way it differs
    from ``expected`` (``printer_settings_id``, ``print_settings_id``,
    ``filament_settings_id``, ``printer_model``, ``nozzle_diameter_mm``,
    ``layer_height_mm``, ``bed_mm``). Fail closed: a missing machine, preset
    or nozzle line is a problem, never assumed to match."""
    if raw.startswith(_BGCODE_MAGIC):
        return {"problems": ["binary G-code was written; ASCII G-code is required"]}
    if b"\x00" in raw:
        return {"problems": ["the G-code contains NUL bytes; it is not ASCII text"]}
    gcode = raw.decode("utf-8", errors="replace")
    problems: list[str] = []
    m = _ORCA_GENERATED_RE.search(gcode[:20_000])
    facts: dict[str, Any] = {"generated_by": m.group(1).strip() if m else None}
    if not m:
        problems.append("no '; generated by OrcaSlicer' header line")
    for key in ("printer_settings_id", "print_settings_id", "filament_settings_id", "printer_model",
                "enable_support", "brim_width", "skirt_loops"):
        facts[key] = _first(gcode_setting(gcode, key))
    for key in ("printer_settings_id", "print_settings_id", "filament_settings_id"):
        want = expected.get(key)
        if want and facts[key] is None:
            problems.append(f"no {key} in the G-code config block")
        elif want and facts[key] != want:
            problems.append(f"{key} is {facts[key]!r}, expected {want!r}")
    if expected.get("printer_model") and facts["printer_model"] not in (None, expected["printer_model"]):
        problems.append(f"printer_model is {facts['printer_model']!r}, expected {expected['printer_model']!r}")
    for key, name in (("nozzle_diameter", "nozzle_diameter_mm"), ("layer_height", "layer_height_mm")):
        got = gcode_setting(gcode, key)
        facts[name] = _float(got)
        want = expected.get(name)
        if want is not None and (facts[name] is None or abs(facts[name] - float(want)) > 1e-6):
            problems.append(f"{key} is {got!r}, expected {float(want):g}")
    facts["bed_mm"] = _area_max(gcode_setting(gcode, "printable_area"))
    if expected.get("bed_mm") and facts["bed_mm"] != tuple(float(v) for v in expected["bed_mm"]):
        problems.append(f"printable_area is {facts['bed_mm']}, expected {tuple(expected['bed_mm'])} mm")
    m = _ORCA_LAYERS_RE.search(gcode)
    facts["layers"] = int(m.group(1)) if m else gcode.count("; CHANGE_LAYER") or gcode.count(";LAYER_CHANGE")
    facts["extrusion_moves"] = len(re.findall(r"^G1 [^;\n]*\bE-?\d*\.?\d+", gcode, re.M))
    if facts["layers"] < 1 or facts["extrusion_moves"] < 1:
        problems.append(f"no printed layers ({facts['layers']} layers, {facts['extrusion_moves']} extrusions)")
    m = _ORCA_FILAMENT_MM_RE.search(gcode)
    try:
        facts["filament_mm"] = sum(float(v) for v in m.group(1).split(",") if v.strip()) if m else None
    except ValueError:
        facts["filament_mm"] = None
    return {"problems": problems, "facts": facts, "text": gcode}


def gcode_from_3mf(path: Path) -> list[tuple[str, bytes]]:
    """``(member, bytes)`` for each ``Metadata/plate_<n>.gcode`` in a sliced
    ``.gcode.3mf`` / ``.3mf`` archive."""
    import zipfile

    try:
        with zipfile.ZipFile(path) as zf:
            return [(name, zf.read(name)) for name in sorted(zf.namelist())
                    if re.fullmatch(r"Metadata/plate_\d+\.gcode", name)]
    except (OSError, zipfile.BadZipFile):
        return []


def read_orca_output(outdir: Path) -> tuple[bytes, str]:
    """The single plate's G-code OrcaSlicer wrote into ``outdir``: a plain
    ``.gcode`` (``plate_1.gcode``) or the plate inside a ``.gcode.3mf``.
    Zero or several plates fail closed."""
    plain = sorted(p for p in outdir.rglob("*.gcode") if p.is_file())
    if len(plain) == 1:
        return plain[0].read_bytes(), "gcode"
    if len(plain) > 1:
        raise SlicerUnavailable(f"OrcaSlicer wrote {len(plain)} G-code plates; TolerCAD exports one plate per file")
    plates = [item for archive in sorted(outdir.rglob("*.3mf")) for item in gcode_from_3mf(archive)]
    if len(plates) == 1:
        return plates[0][1], "gcode.3mf"
    if len(plates) > 1:
        raise SlicerUnavailable(f"OrcaSlicer wrote {len(plates)} plates in .gcode.3mf; TolerCAD exports one plate per file")
    raise SlicerUnavailable("OrcaSlicer wrote no .gcode or sliced .gcode.3mf")


def orca_estimates(gcode: str) -> dict[str, Any]:
    from dana.plugins.manufacturing.dfm import _duration_s, parse_gcode_estimates

    estimates = parse_gcode_estimates(gcode)
    if estimates.get("print_time_s") is None:
        m = _ORCA_TOTAL_TIME_RE.search(gcode)
        if m:
            estimates["print_time_s"] = _duration_s(m.group(1))
    return estimates


class OrcaSlicerBackend:
    """OrcaSlicer CLI for the Bambu and Voron profiles: presets resolved and
    cross-checked before running, output header checked after; the machine
    confirmation and the CNC / metal refusal are ``plate_packer.export_gcode``'s
    gates, which run before this backend is ever chosen."""

    name = "orcaslicer"

    def __init__(self, executable: str | None = None) -> None:
        self._exe = executable

    @property
    def executable(self) -> str | None:
        return self._exe if self._exe is not None else find_orcaslicer()

    def presets(self, printer: PrinterProfile, material: MaterialProfile) -> OrcaPresets:
        exe = self.executable
        if not exe:
            raise SlicerUnavailable(f"OrcaSlicer not found (set {ORCA_PATH_ENV} to orca-slicer)")
        root = orca_profiles_root(exe)
        if root is None:
            raise SlicerUnavailable(f"OrcaSlicer profiles folder not found next to {exe} "
                                    f"(set {ORCA_PROFILES_ENV} to its resources/profiles)")
        return resolve_orca_presets(root, printer, material, installed=orca_installed_root(exe))

    def why_unavailable(self, printer: PrinterProfile, material: MaterialProfile) -> str | None:
        if orca_hints(printer) is None:
            return f"no OrcaSlicer presets for {printer.id}"
        try:
            self.presets(printer, material)
        except SlicerUnavailable as exc:
            return str(exc)
        return None

    def available_for(self, printer: PrinterProfile, material: MaterialProfile) -> bool:
        return self.why_unavailable(printer, material) is None

    @staticmethod
    def expected_header(presets: OrcaPresets, printer: PrinterProfile, quality: PrintQualityPreset) -> dict[str, Any]:
        return {"printer_settings_id": presets.machine, "print_settings_id": presets.process,
                "filament_settings_id": presets.filament,
                "printer_model": _first(presets.machine_cfg.get("printer_model")),
                "nozzle_diameter_mm": printer.nozzle_diameter_mm, "layer_height_mm": quality.layer_height_mm,
                "bed_mm": (printer.bed_x_mm, printer.bed_y_mm) if printer.bed_shape == "rect" else None}

    @staticmethod
    def command(exe: str, machine: Path, process: Path, filament: Path, outdir: Path, model: Path, *,
                keep_positions: bool) -> list[str]:
        return [exe, "--load-settings", f"{machine};{process}", "--load-filaments", str(filament),
                "--arrange", "0" if keep_positions else "1", "--orient", "0",
                "--slice", "0", "--outputdir", str(outdir), str(model)]

    def slice_to(self, model_path: Path, out_path: Path, printer: PrinterProfile, material: MaterialProfile,
                 quality: PrintQualityPreset, *, supports: bool = False, keep_positions: bool = False,
                 timeout: float = SLICE_TIMEOUT_S) -> dict[str, Any]:
        """Slice into ``out_path`` (always plain ASCII G-code, also when Orca
        wrote a ``.gcode.3mf``); returns estimates, the header check and the
        preset provenance."""
        exe = self.executable
        presets = self.presets(printer, material)
        assert exe  # presets() raised otherwise
        process = dict(presets.process_cfg)
        notes = []
        if not math.isclose(_float(process.get("layer_height")) or quality.layer_height_mm, quality.layer_height_mm):
            notes.append(f"process {presets.process!r} layer_height overridden to {quality.layer_height_mm:g} mm")
        process["layer_height"] = f"{quality.layer_height_mm:g}"
        process["enable_support"] = "1" if supports else "0"
        notes += [f"skipped {s}" for s in presets.skipped]
        expected = self.expected_header(presets, printer, quality)
        with tempfile.TemporaryDirectory(prefix="dana_orca_") as tmp:
            paths = []
            for label, data in (("machine", presets.machine_cfg), ("process", process), ("filament", presets.filament_cfg)):
                path = Path(tmp) / f"{label}.json"
                path.write_text(json.dumps(data), encoding="utf-8")
                paths.append(path)
            outdir = Path(tmp) / "out"
            outdir.mkdir()
            proc = _run(self.command(exe, paths[0], paths[1], paths[2], outdir, Path(model_path),
                                     keep_positions=keep_positions), timeout)
            if proc.returncode != 0:
                raise SlicerUnavailable(f"OrcaSlicer failed: {_tail(proc)}")
            raw, output_format = read_orca_output(outdir)
        check = check_orca_gcode(raw, expected)
        if "text" not in check:
            raise SlicerUnavailable(f"OrcaSlicer output rejected: {check['problems'][0]}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.unlink(missing_ok=True)
        out_path.write_bytes(raw)
        gcode = check["text"]
        estimates = orca_estimates(gcode)
        if estimates.get("print_time_s") is None:
            check["problems"].append("the G-code has no print time estimate")
        if not estimates.get("filament_g"):
            check["problems"].append("the G-code reports no filament use")
        if check["facts"].get("filament_mm"):
            estimates["filament_m"] = round(check["facts"]["filament_mm"] / 1000.0, 3)
        found = check["facts"].get("printer_settings_id")
        return {"estimates": estimates, "notes": notes, "expected_printer": presets.machine, "header_printer": found,
                "verified": found == presets.machine and not check["problems"], "problems": check["problems"],
                "facts": check["facts"], "supports_enabled": bool(supports), "stability_issues": [],
                "presets": presets.provenance(), "output_format": output_format}

    def estimate(self, model_path: Path, printer: PrinterProfile, material: MaterialProfile,
                 quality: PrintQualityPreset, *, supports: bool = False, timeout: float = SLICE_TIMEOUT_S,
                 **_: Any) -> SliceEstimate:
        with tempfile.TemporaryDirectory(prefix="dana_orca_est_") as tmp:
            result = self.slice_to(Path(model_path), Path(tmp) / "estimate.gcode", printer, material, quality,
                                   supports=supports, timeout=timeout)
        if not result["verified"]:
            problems = "; ".join(result.get("problems") or ())
            raise SlicerUnavailable(
                f"OrcaSlicer G-code names printer {result['header_printer']!r}, expected {result['expected_printer']!r}"
                + (f" ({problems})" if problems else ""))
        est = result["estimates"]
        grams = float(est.get("filament_g") or 0.0)
        mm3 = float(est.get("filament_cm3") or grams / material.density_g_cm3) * 1000.0
        return SliceEstimate(
            estimate_source=SLICER_VERIFIED, backend_name=self.name, print_time_s=float(est["print_time_s"]),
            layer_height_mm=quality.layer_height_mm, notes=result["notes"],
            details={"printer_settings_id": result["header_printer"], "presets": result["presets"],
                     "supports_enabled": supports},
            **_filament_numbers(mm3, printer, material),
        )


# --- selection ----------------------------------------------------------------------------------

BACKEND_NAMES = ("prusaslicer", "orcaslicer")


def slicer_backends() -> list[Any]:
    """Real slicers in preference order (PrusaSlicer, then OrcaSlicer). Each
    serves only printers whose own slicer_hints name its presets, so a Bambu
    or Voron printer never gets PrusaSlicer profiles."""
    return [PrusaSlicerBackend(), OrcaSlicerBackend()]


def verified_backend_for(printer: PrinterProfile, material: MaterialProfile,
                         backend: str | None = None) -> Any | None:
    """The first backend that can serve this printer + material, or only the
    named one (``"prusaslicer"`` / ``"orcaslicer"``) when ``backend`` is given."""
    if backend is not None and backend not in BACKEND_NAMES:
        raise ValueError(f"slicer backend must be one of {', '.join(BACKEND_NAMES)}, not {backend!r}")
    for candidate in slicer_backends():
        if backend is not None and candidate.name != backend:
            continue
        if candidate.available_for(printer, material):
            return candidate
    return None


def unavailable_reasons(printer: PrinterProfile, material: MaterialProfile, backend: str | None = None) -> list[str]:
    """Why each (or the named) backend cannot serve this printer + material."""
    out = []
    for candidate in slicer_backends():
        if backend is not None and candidate.name != backend:
            continue
        why = getattr(candidate, "why_unavailable", None)
        reason = why(printer, material) if why else (
            None if candidate.available_for(printer, material) else "not available")
        if reason:
            out.append(f"{candidate.name}: {reason}")
    return out


def estimate(model_path: str | Path, printer: PrinterProfile, material: MaterialProfile,
             quality: PrintQualityPreset, *, mode: str = "auto", stats: dict[str, float] | None = None,
             timeout: float = SLICE_TIMEOUT_S) -> SliceEstimate:
    """``mode``: "analytical" (never runs a binary), "slicer" (a verified
    slicer or SlicerUnavailable), or "auto" (a verified slicer when one serves
    this printer + material, else analytical with the reason in ``notes``)."""
    if mode not in {"auto", "slicer", "analytical"}:
        raise ValueError(f"mode must be auto, slicer or analytical, not {mode!r}")
    analytical = AnalyticalBackend()
    if mode == "analytical":
        return (analytical.estimate_stats(stats, printer, material, quality) if stats
                else analytical.estimate(Path(model_path), printer, material, quality))
    backend = verified_backend_for(printer, material)
    reason = f"no installed slicer has profiles for {printer.display_name} + {material.display_name}"
    if backend is not None:
        try:
            return backend.estimate(Path(model_path), printer, material, quality, timeout=timeout)
        except SlicerUnavailable as exc:
            reason = f"{backend.name}: {exc}"
            if mode == "slicer":
                raise
    elif mode == "slicer":
        raise SlicerUnavailable(reason)
    result = (analytical.estimate_stats(stats, printer, material, quality) if stats
              else analytical.estimate(Path(model_path), printer, material, quality))
    result.notes.insert(0, f"slicer not used ({reason})")
    return result
