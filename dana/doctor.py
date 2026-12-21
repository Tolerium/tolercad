"""``tolercad doctor``: deterministic, read-only environment diagnostics.

One command a new user or a CI runner can run to see whether this machine can
build and manufacture parts: Python and package versions, a FreeCAD 1.1
headless probe, the PrusaSlicer binary (OrcaSlicer as information), the
bundled printer/material profiles, headless mode, and temp/export directory
writability.

No LLM calls, no network calls, and no user files are changed: the only
writes are a throwaway file in the temp and export directories (deleted at
once) and the FreeCADCmd probe's own temp script. Discovery reuses the code
the engine itself runs (``detect_freecadcmd``, ``find_prusaslicer``,
``find_orcaslicer``), so what doctor finds is what a build will use.

Lives outside ``dana/core`` on purpose: core must not import plugins
(``scripts/ci/check_boundaries.py``).

``run_doctor()`` returns the JSON-ready report; ``format_report()`` renders it
as the human-readable table.
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

OK = "ok"
WARN = "warn"
FAIL = "fail"
INFO = "info"  # reported, never affects the exit code (not even under --strict)

REQUIRED_FREECAD = (1, 1)
MIN_PYTHON = (3, 10)  # pyproject.toml requires-python

_FREECAD_PROBE_TIMEOUT_S = 90.0
_VERSION_TIMEOUT_S = 20.0
_PROBE_MARKER = "TOLERCAD_DOCTOR_OK"
# Builds a real B-rep box in the headless kernel and prints its volume, so a
# FreeCADCmd that starts but cannot load Part (broken install) still fails.
_FREECAD_PROBE_SCRIPT = (
    "import FreeCAD, Part\n"
    "_box = Part.makeBox(10, 20, 30)\n"
    f"print({_PROBE_MARKER!r}, '.'.join(FreeCAD.Version()[:3]), round(_box.Volume, 3))\n"
)
_PROBE_RE = re.compile(re.escape(_PROBE_MARKER) + r" (\S+) ([0-9.]+)")
_FREECAD_VERSION_RE = re.compile(r"FreeCAD\s+(\d+\.\d+(?:\.\d+)?)")
_PRUSA_VERSION_RE = re.compile(r"PrusaSlicer-(\d+(?:\.\d+)+)")


@dataclass
class CheckResult:
    name: str
    status: str
    required: bool
    version: str | None = None
    path: str | None = None
    detail: str = ""
    remediation: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """One ``checks[]`` entry of the JSON schema, field by field."""
        return {"name": self.name, "status": self.status, "required": self.required, "version": self.version,
                "path": self.path, "detail": self.detail, "remediation": list(self.remediation)}


# --- seams (patched in tests) ------------------------------------------------


def _find_freecadcmd() -> str | None:
    from dana.plugins.freecad.engine import detect_freecadcmd

    return detect_freecadcmd(force_refresh=True)


def _run_freecad_probe(script: str, timeout: float) -> dict[str, Any]:
    from dana.plugins.freecad.engine import _run_freecad_script

    return _run_freecad_script(script, timeout=timeout, require_marker=False)


def _cad_engine_choice() -> str:
    from dana.platform.factory import cad_engine_choice

    return cad_engine_choice()


def _uid_has_passwd_entry() -> bool:
    from dana.plugins.freecad.engine import _uid_has_passwd_entry as known

    return known()


def _find_prusaslicer() -> str | None:
    from dana.plugins.manufacturing.slicer_backends import find_prusaslicer

    return find_prusaslicer()


def _prusa_preset_report(exe: str) -> dict[str, Any]:
    """Resolve every bundled printer's PrusaSlicer presets against the vendor
    bundle the slicer adapter will load. ``vendor_ini`` None = no bundle."""
    from dana.plugins.manufacturing import profiles as prof
    from dana.plugins.manufacturing.slicer_backends import (
        PrusaSlicerBackend,
        SlicerUnavailable,
        flatten_prusa_config,
    )

    backend = PrusaSlicerBackend(exe)
    report: dict[str, Any] = {"vendor_ini": None, "checked": [], "missing": []}
    for printer in prof.BUNDLED_PRINTERS:
        hints = dict(printer.slicer_hints.get("prusaslicer") or {})
        if not hints:
            continue
        vendor = backend.vendor_ini(hints)
        if vendor is None:
            continue
        report["vendor_ini"] = str(vendor)
        for material_id, filament in sorted((hints.get("filaments") or {}).items()):
            try:
                flatten_prusa_config(vendor, hints["printer"], hints["print"], filament, 0.20)
            except SlicerUnavailable as exc:
                report["missing"].append(f"{printer.id}+{material_id}: {exc}")
        report["checked"].append(printer.id)
    return report


def _find_orcaslicer() -> str | None:
    from dana.plugins.manufacturing.slicer_backends import find_orcaslicer

    return find_orcaslicer()


def _orca_preset_report(exe: str) -> dict[str, Any]:
    """Which bundled printers' OrcaSlicer presets resolve from the install's
    JSON profiles (read only; OrcaSlicer itself is never executed):
    ``{"root", "checked", "missing"}``."""
    from dana.plugins.manufacturing.profiles import BUNDLED_MATERIALS, BUNDLED_PRINTERS
    from dana.plugins.manufacturing.slicer_backends import (
        SlicerUnavailable,
        orca_hints,
        orca_installed_root,
        orca_profiles_root,
        resolve_orca_presets,
    )

    root = orca_profiles_root(exe)
    installed = orca_installed_root(exe)
    report: dict[str, Any] = {"root": str(root) if root else None, "checked": [], "missing": []}
    if root is None:
        return report
    materials = {m.id: m for m in BUNDLED_MATERIALS}
    for printer in BUNDLED_PRINTERS:
        hints = orca_hints(printer)
        if hints is None:
            continue
        ok = []
        for material_id in sorted(hints["filaments"]):
            if material_id not in materials:
                continue
            try:
                resolve_orca_presets(root, printer, materials[material_id], installed=installed)
                ok.append(material_id)
            except SlicerUnavailable as exc:
                report["missing"].append(f"{printer.id}+{material_id}: {exc}")
        report["checked"].append(f"{printer.id} ({', '.join(ok) or 'none'})")
    return report


def _run(command: list[str], timeout: float, env: dict[str, str] | None = None) -> tuple[int, str]:
    """(exit code, stdout + stderr). Raises OSError / TimeoutExpired."""
    proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False,
                          encoding="utf-8", errors="replace", env=env)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _freecad_version(path: str) -> str | None:
    """``FreeCADCmd --version``, read-only: off Windows FreeCAD writes its
    first-run config into $HOME/XDG dirs the moment it starts, so give it a
    throwaway home (and nss_wrapper for a uid with no passwd entry), as the
    engine's own launcher does."""
    with tempfile.TemporaryDirectory(prefix="tolercad-doctor-home-") as home:
        env: dict[str, str] | None = None
        if _os_key() != "windows":
            from dana.plugins.freecad.engine import _nss_wrapper_env

            env = {**os.environ, "HOME": home, "XDG_CONFIG_HOME": os.path.join(home, "config"),
                   "XDG_DATA_HOME": os.path.join(home, "data"), "XDG_CACHE_HOME": os.path.join(home, "cache"),
                   **_nss_wrapper_env(home)}
        try:
            _, out = _run([path, "--version"], _VERSION_TIMEOUT_S, env)
        except (OSError, subprocess.SubprocessError):
            return None
    m = _FREECAD_VERSION_RE.search(out)
    return m.group(1) if m else None


def _git_describe() -> str | None:
    from dana.paths import PROJECT_ROOT

    if not (PROJECT_ROOT / ".git").exists():
        return None
    try:
        code, out = _run(["git", "-C", str(PROJECT_ROOT), "describe", "--tags", "--always", "--dirty"], 10.0)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.strip() if code == 0 and out.strip() else None


def _export_dir() -> Path:
    from dana.paths import DANA_WORKSPACE

    return DANA_WORKSPACE / "exports"  # dana.plugins.freecad.engine._EXPORT_DIR


# --- remediation text ---------------------------------------------------------


def _os_key() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _env_assignment(name: str, value: str) -> str:
    return f'$env:{name} = "{value}"' if _os_key() == "windows" else f'export {name}="{value}"'


def _freecad_install_steps() -> list[str]:
    return {
        "windows": [
            "winget install --id FreeCAD.FreeCAD -e",
            '$env:DANA_FREECADCMD_PATH = "C:\\Program Files\\FreeCAD 1.1\\bin\\FreeCADCmd.exe"',
        ],
        "macos": [
            "brew install --cask freecad",
            'export DANA_FREECADCMD_PATH="/Applications/FreeCAD.app/Contents/Resources/bin/FreeCADCmd"',
        ],
        "linux": [
            "# FreeCAD 1.1 AppImage: https://www.freecad.org/downloads.php (distro packages may be older)",
            "sudo apt-get install -y freecad   # or: sudo dnf install -y freecad",
            'export DANA_FREECADCMD_PATH="$(command -v freecadcmd)"',
        ],
    }[_os_key()]


def _prusaslicer_install_steps() -> list[str]:
    return {
        "windows": [
            "winget install --id Prusa3D.PrusaSlicer -e",
            '$env:DANA_SLICER_PATH = "<install dir>\\prusa-slicer-console.exe"   # only if not auto-detected',
        ],
        "macos": [
            "brew install --cask prusaslicer",
            'export DANA_SLICER_PATH="/Applications/PrusaSlicer.app/Contents/MacOS/PrusaSlicer"',
        ],
        "linux": [
            "sudo apt-get install -y prusa-slicer   # Ubuntu 26.04+ ships 2.9.x; older distros: Flathub",
            'export DANA_SLICER_PATH="$(command -v prusa-slicer)"',
        ],
    }[_os_key()]


def _orcaslicer_install_steps() -> list[str]:
    return {
        "windows": [
            "# https://github.com/OrcaSlicer/OrcaSlicer/releases  (OrcaSlicer_Windows_Installer_V<x.y.z>_x64.exe)",
            '$env:DANA_ORCA_PATH = "C:\\Program Files\\OrcaSlicer\\orca-slicer.exe"',
        ],
        "macos": [
            "# https://github.com/OrcaSlicer/OrcaSlicer/releases  (OrcaSlicer_Mac_universal_V<x.y.z>.dmg)",
            'export DANA_ORCA_PATH="/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"',
        ],
        "linux": [
            "# https://github.com/OrcaSlicer/OrcaSlicer/releases  (OrcaSlicer_Linux_AppImage_*.AppImage)",
            "./OrcaSlicer_Linux_AppImage_*.AppImage --appimage-extract",
            'export DANA_ORCA_PATH="$PWD/squashfs-root/bin/orca-slicer"',
        ],
    }[_os_key()]


def _orca_source_profile_steps() -> list[str]:
    """Fetch the JSON profiles from the official OrcaSlicer source at the
    installed release (vX.Y.Z = Help > About); TolerCAD then refuses them
    unless their vendor versions equal the installed release's."""
    folder = "$PWD\\orca-src\\resources\\profiles" if _os_key() == "windows" else "$PWD/orca-src/resources/profiles"
    return [
        "# release installers pack the presets into binary .opc caches; use the JSON tree of the same release tag",
        "git clone --depth 1 --branch v<x.y.z> --filter=blob:none --sparse "
        "https://github.com/OrcaSlicer/OrcaSlicer.git orca-src",
        "git -C orca-src sparse-checkout set resources/profiles",
        _env_assignment("DANA_ORCA_PROFILES_DIR", folder),
    ]


# --- checks -------------------------------------------------------------------


def check_python() -> CheckResult:
    import dana

    py = platform.python_version()
    git = _git_describe()
    package = f"TolerCAD {dana.__version__}" + (f" (git {git})" if git else "")
    detail = f"{package}; {platform.python_implementation()} on {platform.system()} {platform.release()} {platform.machine()}"
    if sys.version_info[:2] < MIN_PYTHON:
        return CheckResult("python", FAIL, True, py, sys.executable,
                           f"Python {py} is older than the required {'.'.join(map(str, MIN_PYTHON))}; {detail}",
                           ["# install Python 3.10+ from https://www.python.org/downloads/ and recreate .venv"])
    return CheckResult("python", OK, True, py, sys.executable, detail)


def check_freecad() -> CheckResult:
    required_label = ".".join(map(str, REQUIRED_FREECAD))
    path = _find_freecadcmd()
    if not path:
        return CheckResult(
            "freecad", FAIL, True, None, None,
            f"FreeCADCmd not found (checked DANA_FREECADCMD_PATH, PATH and the standard install folders); "
            f"FreeCAD {required_label} is required for B-rep builds.",
            _freecad_install_steps())

    version = _freecad_version(path)
    probe = _run_freecad_probe(_FREECAD_PROBE_SCRIPT, _FREECAD_PROBE_TIMEOUT_S)
    m = _PROBE_RE.search(str(probe.get("stdout") or ""))
    if not probe.get("ok") or not m:
        reason = str(probe.get("error") or probe.get("stderr") or "no probe output").strip().splitlines()
        detail = f"FreeCADCmd found but the headless probe failed: {reason[-1] if reason else 'unknown error'}"
        if _os_key() != "windows" and not _uid_has_passwd_entry():
            return CheckResult(
                "freecad", FAIL, True, version, path,
                f"{detail}. This uid ({os.getuid()}) has no /etc/passwd entry, which crashes FreeCAD 1.1 "  # type: ignore[attr-defined]
                "at startup unless nss_wrapper is installed",
                ["sudo apt-get install -y libnss-wrapper   # or: sudo dnf install -y nss_wrapper",
                 "# or run as a user that exists in /etc/passwd (e.g. drop docker run --user)"])
        return CheckResult(
            "freecad", FAIL, True, version, path, detail,
            ["# reinstall FreeCAD 1.1, or point DANA_FREECADCMD_PATH at a working FreeCADCmd", *_freecad_install_steps()])
    version = m.group(1) or version
    volume = float(m.group(2))
    if abs(volume - 6000.0) > 1e-3:
        return CheckResult("freecad", FAIL, True, version, path,
                           f"headless probe built a box of volume {volume} mm^3, expected 6000 (broken Part kernel)",
                           _freecad_install_steps())

    probe_note = "headless probe passed (Part.makeBox 10x20x30 = 6000 mm^3)"
    parsed = tuple(int(n) for n in re.findall(r"\d+", version or "")[:2])
    if parsed != REQUIRED_FREECAD:
        return CheckResult(
            "freecad", WARN, True, version, path,
            f"{probe_note}, but FreeCAD {version or 'unknown version'} is not the supported {required_label}.x",
            _freecad_install_steps())
    return CheckResult("freecad", OK, True, version, path, probe_note)


def check_cad_engine() -> CheckResult:
    """Which engine a build gets: a found FreeCADCmd is useless if the
    platform default (the trimesh mock off Windows) is what runs."""
    if _cad_engine_choice() == "real":
        return CheckResult("cad_engine", OK, False, None, None, "RealFreeCADEngine: builds run in FreeCADCmd (B-rep)")
    if _find_freecadcmd():
        return CheckResult("cad_engine", WARN, False, None, None,
                           "MockFreeCADEngine (trimesh) is this platform's default although FreeCADCmd is installed",
                           [_env_assignment("DANA_CAD_ENGINE", "real")])
    return CheckResult("cad_engine", INFO, False, None, None,
                       "MockFreeCADEngine (trimesh fallback): no FreeCADCmd for B-rep builds")


def check_prusaslicer() -> CheckResult:
    path = _find_prusaslicer()
    if path and not Path(path).is_file():
        return CheckResult("prusaslicer", WARN, False, None, path,
                           "DANA_SLICER_PATH points at a file that does not exist; slicer-verified estimates "
                           "and G-code export are unavailable (analytical estimates still work).",
                           _prusaslicer_install_steps())
    if not path:
        return CheckResult("prusaslicer", WARN, False, None, None,
                           "PrusaSlicer not found (checked DANA_SLICER_PATH, PATH and the standard install folders); "
                           "slicer-verified estimates and G-code export are unavailable (analytical estimates still work).",
                           _prusaslicer_install_steps())
    try:
        _, out = _run([path, "--help"], _VERSION_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckResult("prusaslicer", WARN, False, None, path, f"PrusaSlicer found but would not run: {exc}",
                           _prusaslicer_install_steps())
    m = _PRUSA_VERSION_RE.search(out)
    if not m:
        return CheckResult("prusaslicer", WARN, False, None, path,
                           "binary found but its --help output names no PrusaSlicer version",
                           _prusaslicer_install_steps())
    version = m.group(1)
    presets = _prusa_preset_report(path)
    if presets["vendor_ini"] is None:
        return CheckResult("prusaslicer", WARN, False, version, path,
                           "PrusaSlicer runs, but its PrusaResearch.ini vendor profile bundle was not found "
                           "(looked next to the binary and in <prefix>/share/PrusaSlicer/profiles)",
                           ["# point TolerCAD at the bundle shipped with your PrusaSlicer install:",
                            _env_assignment("DANA_PRUSA_VENDOR_INI", "<prusaslicer>/resources/profiles/PrusaResearch.ini")])
    if presets["missing"]:
        return CheckResult("prusaslicer", WARN, False, version, path,
                           f"vendor bundle {presets['vendor_ini']} lacks presets TolerCAD needs: "
                           f"{'; '.join(presets['missing'])}",
                           ["# install a newer PrusaSlicer (2.9.x) whose bundle has these presets", *_prusaslicer_install_steps()])
    return CheckResult("prusaslicer", OK, False, version, path,
                       f"presets verified for {', '.join(presets['checked'])} ({presets['vendor_ini']}); "
                       "slicer-verified estimates and G-code export available")


def check_orcaslicer() -> CheckResult:
    """Optional backend for the Bambu P1S / A1 mini and Voron 2.4 profiles.
    Never executed (its CLI may open a GUI window on Windows): doctor only
    checks that the install's JSON presets resolve and match the printers."""
    path = _find_orcaslicer()
    override = (os.environ.get("DANA_ORCA_PATH") or "").strip()
    if not path:
        if override:
            return CheckResult("orcaslicer", WARN, False, None, override,
                               "DANA_ORCA_PATH points at a file that does not exist; Bambu/Voron slicing is unavailable "
                               "(analytical estimates still work)", _orcaslicer_install_steps())
        return CheckResult("orcaslicer", INFO, False, None, None,
                           "not installed (optional backend for bambu_p1s_x1c, bambu_a1_mini and voron_2_4_300 "
                           "slicer-verified estimates and G-code; analytical estimates still work)",
                           _orcaslicer_install_steps())
    presets = _orca_preset_report(path)
    if presets["root"] is None:
        return CheckResult("orcaslicer", WARN, False, None, path,
                           "OrcaSlicer found, but its resources/profiles folder was not found next to it",
                           ["# point TolerCAD at the profiles shipped with your OrcaSlicer install:",
                            _env_assignment("DANA_ORCA_PROFILES_DIR", "<orcaslicer>/resources/profiles")])
    if presets["missing"]:
        # the same cause usually hits every printer + material: list each once, with who it hits
        causes: dict[str, list[str]] = {}
        for item in presets["missing"]:
            combo, _, reason = item.partition(": ")
            causes.setdefault(reason or combo, []).append(combo if reason else "?")
        detail = "; ".join(f"{reason} [{', '.join(combos)}]" for reason, combos in causes.items())
        source_markers = ("packed binary cache", "installed OrcaSlicer ships", "profile version shipped with")
        if any(marker in reason for reason in causes for marker in source_markers):
            return CheckResult("orcaslicer", WARN, False, None, path,
                               f"OrcaSlicer found, but its presets cannot be used as installed: {detail}",
                               _orca_source_profile_steps())
        return CheckResult("orcaslicer", WARN, False, None, path,
                           f"profiles {presets['root']} lack presets TolerCAD needs: {detail}",
                           ["# install the latest OrcaSlicer, whose bundled profiles have these presets",
                            *_orcaslicer_install_steps()])
    return CheckResult("orcaslicer", OK, False, None, path,
                       f"presets verified for {', '.join(presets['checked'])} ({presets['root']}); binary not "
                       "executed by doctor")


def check_printer_profiles() -> CheckResult:
    from dana.plugins.manufacturing import profiles as prof

    problems: list[str] = []
    for kind, items in (("printer", prof.BUNDLED_PRINTERS), ("material", prof.BUNDLED_MATERIALS)):
        ids = [p.id for p in items]
        if not ids:
            problems.append(f"no bundled {kind}s")
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            problems.append(f"duplicate {kind} ids {dupes}")
        for profile in items:
            try:
                prof._validate(profile)
            except (TypeError, ValueError) as exc:
                problems.append(f"{kind} {profile.id}: {exc}")
    for preset in prof.QUALITY_PRESETS:
        try:
            prof.quality_for_layer(preset.layer_height_mm)
        except ValueError as exc:
            problems.append(f"quality {preset.id}: {exc}")

    printers = ", ".join(p.id for p in prof.BUNDLED_PRINTERS)
    materials = ", ".join(m.id for m in prof.BUNDLED_MATERIALS)
    summary = (f"{len(prof.BUNDLED_PRINTERS)} printers ({printers}); "
               f"{len(prof.BUNDLED_MATERIALS)} materials ({materials})")
    if problems:
        return CheckResult("printer_profiles", FAIL, True, None, None,
                           f"bundled profiles failed validation: {'; '.join(problems)}",
                           ["git checkout -- dana/plugins/manufacturing/profiles.py   # restore the bundled profiles"])
    return CheckResult("printer_profiles", OK, True, None, None, f"{summary}: all valid")


def check_custom_profiles() -> CheckResult:
    from dana.plugins.manufacturing import profiles as prof

    directory = prof.profile_dir()
    if not directory.is_dir():
        return CheckResult("custom_profiles", INFO, False, None, str(directory),
                           f"no custom profile directory (set {prof.PROFILE_DIR_ENV} to add printers)")
    loaded = prof.load_custom_profiles(directory)
    counts = f"{len(loaded['printers'])} printers, {len(loaded['materials'])} materials loaded"
    if loaded["errors"]:
        return CheckResult("custom_profiles", WARN, False, None, str(directory),
                           f"{counts}; skipped: {'; '.join(loaded['errors'])}",
                           [f"# fix or remove the listed file(s) in {directory}"])
    return CheckResult("custom_profiles", OK, False, None, str(directory), counts)


def check_headless() -> CheckResult:
    raw = os.environ.get("DANA_HEADLESS")
    on = (raw or "").strip().lower() in {"1", "true", "yes", "on"}
    if on:
        detail = f"DANA_HEADLESS={raw}: FreeCAD runs only via FreeCADCmd, no GUI window"
    elif raw is None:
        detail = "DANA_HEADLESS is unset (the API launcher and examples default it to true; set it in CI)"
    else:
        detail = f"DANA_HEADLESS={raw}: GUI-capable mode"
    return CheckResult("headless", INFO, False, None, None, detail)


def _probe_write(directory: Path) -> str | None:
    """None if a file can be created, read back and deleted in ``directory``."""
    try:
        fd, name = tempfile.mkstemp(prefix=".tolercad-doctor-", dir=directory)
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
        try:
            if Path(name).read_bytes() != b"ok":
                return "read-back mismatch"
        finally:
            os.unlink(name)
    except OSError as exc:
        return str(exc)
    return None


def check_temp_dir() -> CheckResult:
    directory = Path(tempfile.gettempdir())
    error = _probe_write(directory)
    if error:
        fix = ('$env:TEMP = "$env:USERPROFILE\\AppData\\Local\\Temp"' if _os_key() == "windows"
               else 'export TMPDIR="$HOME/tmp" && mkdir -p "$TMPDIR"')
        return CheckResult("temp_dir", FAIL, True, None, str(directory),
                           f"temp directory is not writable ({error}); FreeCADCmd scripts are run from here", [fix])
    return CheckResult("temp_dir", OK, True, None, str(directory), "writable")


def check_export_dir() -> CheckResult:
    directory = _export_dir()
    if directory.is_dir():
        error = _probe_write(directory)
        if error:
            return CheckResult("export_dir", WARN, False, None, str(directory),
                               f"export directory is not writable ({error})",
                               [f"# grant write access to {directory}, or run from a writable checkout"])
        return CheckResult("export_dir", OK, False, None, str(directory), "writable")
    parent = directory.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if os.access(parent, os.W_OK):
        return CheckResult("export_dir", OK, False, None, str(directory), "not created yet; parent is writable")
    return CheckResult("export_dir", WARN, False, None, str(directory),
                       f"does not exist and {parent} is not writable",
                       [f"# grant write access to {parent}, or run from a writable checkout"])


CHECKS: tuple[Callable[[], CheckResult], ...] = (
    check_python,
    check_freecad,
    check_cad_engine,
    check_prusaslicer,
    check_orcaslicer,
    check_printer_profiles,
    check_custom_profiles,
    check_headless,
    check_temp_dir,
    check_export_dir,
)


def _guarded(check: Callable[[], CheckResult]) -> CheckResult:
    """A check that crashes reports FAIL instead of killing the whole run."""
    try:
        return check()
    except Exception as exc:  # noqa: BLE001 - doctor must always produce a report
        name = check.__name__.removeprefix("check_")
        required = name in {"python", "freecad", "printer_profiles", "temp_dir"}
        return CheckResult(name, FAIL if required else WARN, required, None, None,
                           f"check crashed: {type(exc).__name__}: {exc}")


def run_doctor(*, strict: bool = False) -> dict[str, Any]:
    """Run every check and return the report (the ``--json`` schema).

    Exit code 1 when a required check fails, or under ``strict`` when any
    check is ``warn`` or ``fail``; ``info`` never counts.
    """
    results = [_guarded(check) for check in CHECKS]
    blocking = {FAIL, WARN} if strict else {FAIL}
    failed = [r for r in results if r.status in blocking and (r.required or strict)]
    status = FAIL if any(r.status == FAIL for r in results) else WARN if any(r.status == WARN for r in results) else OK
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": "tolercad doctor",
        "status": status,
        "strict": strict,
        "exit_code": 1 if failed else 0,
        "llm_calls": 0,
        "network_calls": 0,
        "checks": [r.to_dict() for r in results],
    }


# --- human output -------------------------------------------------------------

_LABELS = {OK: "[OK]", WARN: "[WARN]", FAIL: "[FAIL]", INFO: "[INFO]"}


def format_report(report: dict[str, Any]) -> str:
    """The scannable status table plus copy-paste remediation, ASCII only."""
    checks = report["checks"]
    name_w = max(len(c["name"]) for c in checks)
    ver_w = max([len(c["version"] or "-") for c in checks] + [7])
    indent = " " * (7 + name_w + 2 + ver_w + 2)
    lines = ["TolerCAD doctor - environment diagnostics (0 LLM calls, no network)", ""]
    for c in checks:
        req = "" if c["required"] or c["status"] == INFO else " (optional)"
        lines.append(f"{_LABELS[c['status']]:<7}{c['name']:<{name_w}}  {(c['version'] or '-'):<{ver_w}}  "
                     f"{c['detail']}{req}")
        if c["path"]:
            lines.append(f"{indent}{c['path']}")
    fixes = [c for c in checks if c["status"] in (WARN, FAIL) and c["remediation"]]
    if fixes:
        lines += ["", "Remediation (copy-paste):"]
        for c in fixes:
            lines.append(f"  {_LABELS[c['status']]} {c['name']}:")
            lines += [f"    {step}" for step in c["remediation"]]
    optional = [c for c in checks if c["status"] == INFO and c["remediation"]]
    if optional:
        lines += ["", "Optional setup (never affects the exit code):"]
        for c in optional:
            lines.append(f"  {c['name']}:")
            lines += [f"    {step}" for step in c["remediation"]]
    counts ={s: sum(1 for c in checks if c["status"] == s) for s in (OK, WARN, FAIL, INFO)}
    lines += ["", f"Result: {report['status'].upper()} ({counts[OK]} ok, {counts[WARN]} warn, "
                  f"{counts[FAIL]} fail, {counts[INFO]} info){' [strict]' if report['strict'] else ''}"
                  f" -> exit {report['exit_code']}"]
    return "\n".join(lines)
