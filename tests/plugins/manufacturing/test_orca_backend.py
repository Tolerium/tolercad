"""OrcaSlicer backend: CONTRACT tests against a scripted OrcaSlicer.

No real OrcaSlicer binary runs here. The profile tree mirrors the layout of
the OrcaSlicer repository (``resources/profiles/<Vendor>.json`` indexes with
``sub_path`` entries, a filament sub-folder, ``inherits`` chains,
``OrcaFilamentLibrary``, ``compatible_printers``), and ``subprocess.run`` is
replaced by a fake that writes OrcaSlicer-style G-code. A live-binary smoke
test is ``test_orca_live_smoke.py``, which skips unless OrcaSlicer is
installed."""

from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
import trimesh

from dana import doctor
from dana.plugins.manufacturing import plate_packer
from dana.plugins.manufacturing import profiles as P
from dana.plugins.manufacturing import slicer_backends as S

P1S, A1M, VORON = "Bambu Lab P1S 0.4 nozzle", "Bambu Lab A1 mini 0.4 nozzle", "Voron 2.4 300 0.4 nozzle"
X1C = "Bambu Lab X1 Carbon 0.4 nozzle"


# --- a fake OrcaSlicer install ------------------------------------------------------------


def _write(root: Path, vendor: str, kind: str, sub: str, data: dict[str, Any]) -> dict[str, str]:
    path = root / vendor / kind / sub
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": kind, **data}), encoding="utf-8")
    return {"name": data["name"], "sub_path": f"{kind}/{sub}"}


def orca_tree(profiles: Path, *, p1s_nozzle: str = "0.4", voron_area: str = "300",
              versions: dict[str, str] | None = None) -> Path:
    """``profiles`` laid out like OrcaSlicer's resources/profiles (the source
    tree; ``versions`` sets each vendor index's ``version``)."""
    index: dict[str, dict[str, list[dict[str, str]]]] = {
        v: {"machine_list": [], "process_list": [], "filament_list": []}
        for v in ("BBL", "Voron", "OrcaFilamentLibrary")}

    def add(vendor: str, kind: str, sub: str, data: dict[str, Any]) -> None:
        index[vendor][f"{kind}_list"].append(_write(profiles, vendor, kind, sub, data))

    add("BBL", "machine", "fdm_bbl_3dp_001_common.json",
        {"name": "fdm_bbl_3dp_001_common", "printable_area": ["0x0", "256x0", "256x256", "0x256"],
         "nozzle_diameter": ["0.4"], "gcode_flavor": "marlin"})
    add("BBL", "machine", f"{P1S}.json", {"name": P1S, "inherits": "fdm_bbl_3dp_001_common",
                                          "printer_model": "Bambu Lab P1S", "nozzle_diameter": [p1s_nozzle]})
    add("BBL", "machine", f"{A1M}.json", {"name": A1M, "inherits": "fdm_bbl_3dp_001_common",
                                          "printer_model": "Bambu Lab A1 mini",
                                          "printable_area": ["0x0", "180x0", "180x180", "0x180"]})
    add("BBL", "process", "fdm_process_common.json", {"name": "fdm_process_common", "layer_height": "0.2"})
    add("BBL", "process", "0.20mm Standard @BBL X1C.json",
        {"name": "0.20mm Standard @BBL X1C", "inherits": "fdm_process_common", "compatible_printers": [X1C, P1S]})
    add("BBL", "process", "0.20mm Standard @BBL A1M.json",
        {"name": "0.20mm Standard @BBL A1M", "inherits": "fdm_process_common", "compatible_printers": [A1M]})
    add("BBL", "filament", "fdm_filament_pla.json", {"name": "fdm_filament_pla", "filament_type": ["PLA"]})
    add("BBL", "filament", "Bambu PLA Basic @BBL X1C.json",
        {"name": "Bambu PLA Basic @BBL X1C", "inherits": "fdm_filament_pla", "compatible_printers": [X1C]})
    add("BBL", "filament", "P1S/Bambu PLA Basic @BBL P1S 0.4 nozzle.json",
        {"name": "Bambu PLA Basic @BBL P1S 0.4 nozzle", "inherits": "fdm_filament_pla", "compatible_printers": [P1S]})
    add("BBL", "filament", "Bambu PLA Basic @BBL A1M.json",
        {"name": "Bambu PLA Basic @BBL A1M", "inherits": "fdm_filament_pla", "compatible_printers": [A1M]})
    add("BBL", "filament", "Generic PETG @BBL A1M.json",
        {"name": "Generic PETG @BBL A1M", "filament_type": ["PETG"], "compatible_printers": [A1M]})
    add("BBL", "filament", "Generic TPU @BBL A1M.json",
        {"name": "Generic TPU @BBL A1M", "filament_type": ["TPU"], "compatible_printers": [A1M]})
    add("Voron", "machine", "fdm_klipper_common.json",
        {"name": "fdm_klipper_common", "nozzle_diameter": ["0.4"], "gcode_flavor": "klipper"})
    add("Voron", "machine", f"{VORON}.json",
        {"name": VORON, "inherits": "fdm_klipper_common", "printer_model": "Voron 2.4 300",
         "printable_area": ["0x0", f"{voron_area}x0", f"{voron_area}x{voron_area}", f"0x{voron_area}"]})
    add("Voron", "process", "0.20mm Standard @Voron.json", {"name": "0.20mm Standard @Voron", "layer_height": "0.2"})
    add("OrcaFilamentLibrary", "filament", "base/fdm_filament_common.json",
        {"name": "fdm_filament_common", "compatible_printers": []})
    for kind in ("PLA", "PETG", "ABS", "ASA", "TPU"):
        add("OrcaFilamentLibrary", "filament", f"Generic {kind} @System.json",
            {"name": f"Generic {kind} @System", "inherits": "fdm_filament_common", "filament_type": [kind]})
    for vendor, data in index.items():
        version = {"version": versions[vendor]} if versions and vendor in versions else {}
        (profiles / f"{vendor}.json").write_text(json.dumps({"name": vendor, **version, **data}), encoding="utf-8")
    return profiles


# the vendor versions OrcaSlicer 2.5.4 ships (JSON index spelling / .opc header spelling)
V254 = {"BBL": "02.08.00.16", "Voron": "02.04.00.03", "OrcaFilamentLibrary": "02.04.00.32"}
OPC254 = {"BBL": "2.8.0.16", "Voron": "2.4.0.3", "OrcaFilamentLibrary": "2.4.0.32"}


def opc_bytes(vendor: str, version: str) -> bytes:
    """A packed cache header as OrcaSlicer 2.5.4 writes it, then filler."""
    import struct

    v, ver = vendor.encode(), version.encode()
    return (b"ZCRO" + struct.pack("<I", 2) + bytes(16) + struct.pack("<Q", len(v)) + v
            + struct.pack("<Q", len(ver)) + ver + b"\x01\x00" * 64)


def release_install(tmp_path: Path, packs: dict[str, bytes] | None = None) -> Path:
    """A release-installer layout: resources/profiles holds only <Vendor>.opc
    caches (plus non-preset files), no vendor JSON tree."""
    exe = tmp_path / "Release" / "orca-slicer.exe"
    profiles = exe.parent / "resources" / "profiles"
    (profiles / "BBL" / "filament").mkdir(parents=True)
    (profiles / "BBL" / "cli_config.json").write_text("{}", encoding="utf-8")
    exe.write_bytes(b"")
    for vendor, data in (packs or {v: opc_bytes(v, ver) for v, ver in OPC254.items()}).items():
        (profiles / f"{vendor}.opc").write_bytes(data)
    return exe


def orca_install(tmp_path: Path, **kw: Any) -> Path:
    """A Windows-style install: orca-slicer.exe next to resources/profiles."""
    exe = tmp_path / "OrcaSlicer" / "orca-slicer.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    orca_tree(exe.parent / "resources" / "profiles", **kw)
    return exe


def orca_gcode(machine: str = P1S, process: str = "0.20mm Standard @BBL X1C",
               filament: str = "Bambu PLA Basic @BBL P1S 0.4 nozzle", *, model: str = "Bambu Lab P1S",
               nozzle: str = "0.4", layer: str = "0.2", area: str = "0x0,256x0,256x256,0x256", layers: int = 25,
               header: str = "OrcaSlicer 2.5.4", omit: tuple[str, ...] = ()) -> str:
    config = {"printer_settings_id": machine, "print_settings_id": process, "filament_settings_id": f'"{filament}"',
              "printer_model": model, "nozzle_diameter": nozzle, "layer_height": layer, "printable_area": area}
    lines = ["; HEADER_BLOCK_START", f"; generated by {header} on 2026-12-20 at 10:00:00",
             "; model printing time: 48m 10s; total estimated time: 50m 0s", f"; total layer number: {layers}",
             "; HEADER_BLOCK_END", "G28"]
    for i in range(layers):
        lines += ["; CHANGE_LAYER", f"G1 Z{0.2 * (i + 1):.2f}", "G1 X10 Y10 E0.5"]
    lines += ["; filament used [mm] = 3010.50", "; filament used [cm3] = 7.24", "; filament used [g] = 9.00",
              "; estimated printing time (normal mode) = 50m 0s", "; CONFIG_BLOCK_START"]
    lines += [f"; {k} = {v}" for k, v in config.items() if k not in omit]
    lines += ["; CONFIG_BLOCK_END", ""]
    return "\n".join(lines)


class FakeOrca:
    """Replaces subprocess.run; writes ``gcode`` as plate_1.gcode (or inside a
    .gcode.3mf) into --outputdir and records what was asked for."""

    def __init__(self, gcode: str | None = None, *, as_3mf: bool = False, plates: int = 1, exit_code: int = 0) -> None:
        self.gcode, self.as_3mf, self.plates, self.exit_code = gcode, as_3mf, plates, exit_code
        self.commands: list[list[str]] = []
        self.loaded: dict[str, dict[str, Any]] = {}

    def __call__(self, command, capture_output, text, timeout, check):  # noqa: ARG002
        self.commands.append(list(command))
        machine, process = command[command.index("--load-settings") + 1].split(";")
        filament = command[command.index("--load-filaments") + 1]
        for label, path in (("machine", machine), ("process", process), ("filament", filament)):
            self.loaded[label] = json.loads(Path(path).read_text(encoding="utf-8"))
        outdir = Path(command[command.index("--outputdir") + 1])
        text_out = self.gcode if self.gcode is not None else orca_gcode()
        if self.as_3mf:
            with zipfile.ZipFile(outdir / "plate.gcode.3mf", "w") as zf:
                zf.writestr("3D/3dmodel.model", "<model/>")
                for i in range(self.plates):
                    zf.writestr(f"Metadata/plate_{i + 1}.gcode", text_out)
        else:
            for i in range(self.plates):
                (outdir / f"plate_{i + 1}.gcode").write_text(text_out, encoding="utf-8")
        return subprocess.CompletedProcess(command, self.exit_code, "", "boom" if self.exit_code else "")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in (S.ORCA_PATH_ENV, S.ORCA_PROFILES_ENV, S.ORCA_PROFILES_ENV_ALIAS, "DANA_SLICER_PATH"):
        monkeypatch.delenv(name, raising=False)
    # a real OrcaSlicer in the standard install folders must not leak in: Orca is absent unless a test adds it
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "no-program-files"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-localappdata"))
    monkeypatch.setattr(S, "_ORCA_NAMES", ())
    monkeypatch.setenv(P.PROFILE_DIR_ENV, str(tmp_path / "printer_profiles"))
    monkeypatch.setattr(S, "find_prusaslicer", lambda: None)  # PrusaSlicer absent unless a test adds it


@pytest.fixture
def exe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = orca_install(tmp_path)
    monkeypatch.setenv(S.ORCA_PATH_ENV, str(path))
    return path


def printer(pid: str) -> P.PrinterProfile:
    return P.get_printer(pid)


def material(mid: str) -> P.MaterialProfile:
    return P.get_material(mid)


def box(tmp_path: Path) -> Path:
    path = tmp_path / "box.stl"
    trimesh.creation.box(extents=(40, 30, 10)).export(path)
    return path


Q20 = P.quality_for_layer(0.2)


# --- discovery ------------------------------------------------------------------------------


def test_profile_roots_cover_windows_macos_appimage_and_fhs(tmp_path: Path) -> None:
    layouts = {
        "windows": (tmp_path / "w" / "orca-slicer.exe", tmp_path / "w" / "resources" / "profiles"),
        "macos": (tmp_path / "OrcaSlicer.app" / "Contents" / "MacOS" / "OrcaSlicer",
                  tmp_path / "OrcaSlicer.app" / "Contents" / "Resources" / "profiles"),
        "appimage": (tmp_path / "squashfs-root" / "bin" / "orca-slicer",
                     tmp_path / "squashfs-root" / "resources" / "profiles"),
        "fhs": (tmp_path / "usr" / "bin" / "orca-slicer",
                tmp_path / "usr" / "share" / "OrcaSlicer" / "resources" / "profiles"),
    }
    for exe_path, profiles in layouts.values():
        exe_path.parent.mkdir(parents=True, exist_ok=True)
        exe_path.write_bytes(b"")
        profiles.mkdir(parents=True)
        assert S.orca_profiles_root(str(exe_path)) == profiles


def test_profiles_root_override_both_spellings(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom = tmp_path / "custom"
    custom.mkdir()
    monkeypatch.setenv(S.ORCA_PROFILES_ENV_ALIAS, str(custom))
    assert S.orca_profiles_root(str(exe)) == custom
    monkeypatch.setenv(S.ORCA_PROFILES_ENV, str(tmp_path / "missing"))
    assert S.orca_profiles_root(str(exe)) is None  # a wrong override fails closed, no fallback


def test_find_orcaslicer_override(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert S.find_orcaslicer() == str(exe)
    monkeypatch.setenv(S.ORCA_PATH_ENV, str(tmp_path))  # a folder is not an executable
    assert S.find_orcaslicer() is None
    monkeypatch.setenv(S.ORCA_PATH_ENV, str(tmp_path / "nope.exe"))
    assert S.find_orcaslicer() is None


# --- preset resolution -------------------------------------------------------------------------


def test_p1s_pla_uses_the_p1s_preset_from_a_subfolder_not_the_x1c_one(exe: Path) -> None:
    presets = S.OrcaSlicerBackend().presets(printer("bambu_p1s_x1c"), material("pla"))
    assert presets.machine == P1S and presets.process == "0.20mm Standard @BBL X1C"
    assert presets.filament == "Bambu PLA Basic @BBL P1S 0.4 nozzle"
    assert presets.machine_cfg["printable_area"][2] == "256x256"  # inherited from fdm_bbl_3dp_001_common
    assert presets.filament_cfg["filament_type"] == ["PLA"] and "inherits" not in presets.filament_cfg
    assert presets.provenance()["vendor"] == "BBL"


def test_x1c_filament_is_refused_for_the_p1s(exe: Path) -> None:
    root = exe.parent / "resources" / "profiles"
    x1c_only = P.PrinterProfile(**{**printer("bambu_p1s_x1c").__dict__, "slicer_hints": {"orcaslicer": {
        "vendor": "BBL", "machine": P1S, "process": "0.20mm Standard @BBL X1C",
        "filaments": {"pla": ["Bambu PLA Basic @BBL X1C"]}}}})
    with pytest.raises(S.SlicerUnavailable, match="does not list 'Bambu Lab P1S 0.4 nozzle' in compatible_printers"):
        S.resolve_orca_presets(root, x1c_only, material("pla"))


@pytest.mark.parametrize(("pid", "mid", "filament"), [
    ("bambu_p1s_x1c", "petg", "Generic PETG @System"),
    ("bambu_a1_mini", "pla", "Bambu PLA Basic @BBL A1M"),
    ("bambu_a1_mini", "petg", "Generic PETG @BBL A1M"),
    ("bambu_a1_mini", "abs", "Generic ABS @System"),
    *[("voron_2_4_300", m, f"Generic {m.upper()} @System") for m in ("pla", "petg", "abs", "asa", "tpu")],
])
def test_every_supported_printer_and_material_resolves(exe: Path, pid: str, mid: str, filament: str) -> None:
    presets = S.OrcaSlicerBackend().presets(printer(pid), material(mid))
    assert presets.filament == filament


def test_bundled_orca_printers_and_materials() -> None:
    orca = [p.id for p in P.BUNDLED_PRINTERS if S.orca_hints(p)]
    assert orca == ["bambu_p1s_x1c", "bambu_a1_mini", "voron_2_4_300"]
    for pid in orca:
        assert set(S.orca_hints(printer(pid))["filaments"]) == {"pla", "petg", "abs", "asa", "tpu"}
    assert len(P.BUNDLED_PRINTERS) == 7 and len(P.BUNDLED_MATERIALS) == 5
    assert all(not S.orca_hints(printer(pid)) for pid in ("prusa_mk4s", "prusa_mk4s_hf", "ultimaker_s7"))


def test_legacy_single_filament_hint_still_means_pla() -> None:
    legacy = P.PrinterProfile(**{**printer("bambu_a1_mini").__dict__, "slicer_hints": {"orcaslicer": {
        "vendor": "BBL", "machine": A1M, "process": "0.20mm Standard @BBL A1M", "filament": "Bambu PLA Basic @BBL A1M"}}})
    assert S.orca_hints(legacy)["filaments"] == {"pla": ["Bambu PLA Basic @BBL A1M"]}


def test_missing_machine_preset_fails_closed_with_the_name(exe: Path) -> None:
    (exe.parent / "resources" / "profiles" / "BBL" / "machine" / f"{P1S}.json").unlink()
    S._orca_vendor_index.cache_clear()
    backend = S.OrcaSlicerBackend()
    reason = backend.why_unavailable(printer("bambu_p1s_x1c"), material("pla"))
    assert reason and f"machine profile '{P1S}' not found" in reason
    assert not backend.available_for(printer("bambu_p1s_x1c"), material("pla"))


def test_all_filament_candidates_missing_lists_each_reason(exe: Path) -> None:
    lib = exe.parent / "resources" / "profiles" / "OrcaFilamentLibrary" / "filament"
    (lib / "Generic PETG @System.json").unlink()
    S._orca_vendor_index.cache_clear()
    with pytest.raises(S.SlicerUnavailable, match="no compatible OrcaSlicer filament preset.*Generic PETG @System"):
        S.OrcaSlicerBackend().presets(printer("voron_2_4_300"), material("petg"))


def test_condition_only_compatibility_fails_closed() -> None:
    assert S.orca_compatible({"name": "x", "compatible_printers_condition": "nozzle_diameter[0]==0.4"}, P1S)
    assert S.orca_compatible({"name": "x", "compatible_printers": [], "compatible_printers_condition": ""}, P1S) is None
    assert S.orca_compatible({"name": "x", "compatible_printers": "A;B"}, "A") is None


def test_nozzle_and_bed_mismatches_fail_before_slicing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = orca_install(tmp_path, p1s_nozzle="0.6", voron_area="350")
    monkeypatch.setenv(S.ORCA_PATH_ENV, str(exe))
    with pytest.raises(S.SlicerUnavailable, match="nozzle"):
        S.OrcaSlicerBackend().presets(printer("bambu_p1s_x1c"), material("pla"))
    with pytest.raises(S.SlicerUnavailable, match="printable area"):
        S.OrcaSlicerBackend().presets(printer("voron_2_4_300"), material("pla"))


def test_incompatible_process_fails_closed(exe: Path) -> None:
    root = exe.parent / "resources" / "profiles"
    wrong = P.PrinterProfile(**{**printer("bambu_a1_mini").__dict__, "slicer_hints": {"orcaslicer": {
        "vendor": "BBL", "machine": A1M, "process": "0.20mm Standard @BBL X1C",
        "filaments": {"pla": ["Bambu PLA Basic @BBL A1M"]}}}})
    with pytest.raises(S.SlicerUnavailable, match="process preset"):
        S.resolve_orca_presets(root, wrong, material("pla"))


def test_no_executable_means_unavailable(tmp_path: Path) -> None:
    backend = S.OrcaSlicerBackend("")
    assert "DANA_ORCA_PATH" in (backend.why_unavailable(printer("bambu_p1s_x1c"), material("pla")) or "")
    assert backend.why_unavailable(printer("prusa_mk4s"), material("pla")) == "no OrcaSlicer presets for prusa_mk4s"


# --- the CLI call and the output ------------------------------------------------------------------


def test_exact_cli_invocation_and_loaded_json(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOrca()
    monkeypatch.setattr(S.subprocess, "run", fake)
    model = box(tmp_path)
    result = S.OrcaSlicerBackend().slice_to(model, tmp_path / "out" / "p.gcode", printer("bambu_p1s_x1c"),
                                            material("pla"), P.quality_for_layer(0.28))
    cmd = fake.commands[0]
    machine, process = cmd[2].split(";")
    assert cmd == [str(exe), "--load-settings", f"{machine};{process}", "--load-filaments", cmd[4],
                   "--arrange", "1", "--orient", "0", "--slice", "0", "--outputdir", cmd[12], str(model)]
    assert Path(machine).name == "machine.json" and Path(process).name == "process.json"
    assert fake.loaded["machine"]["name"] == P1S and "inherits" not in fake.loaded["machine"]
    assert fake.loaded["machine"]["type"] == "machine" and fake.loaded["filament"]["type"] == "filament"
    assert fake.loaded["process"]["layer_height"] == "0.28" and fake.loaded["process"]["enable_support"] == "0"
    assert fake.loaded["filament"]["name"] == "Bambu PLA Basic @BBL P1S 0.4 nozzle"
    assert any("layer_height overridden to 0.28" in n for n in result["notes"])
    assert result["verified"] is False and "layer_height is '0.2', expected 0.28" in result["problems"]


def test_plate_3mf_keeps_its_layout(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOrca()
    monkeypatch.setattr(S.subprocess, "run", fake)
    plate = tmp_path / "plate1.3mf"
    plate.write_bytes(b"PK")
    S.OrcaSlicerBackend().slice_to(plate, tmp_path / "p.gcode", printer("bambu_p1s_x1c"), material("pla"), Q20,
                                   keep_positions=True)
    cmd = fake.commands[0]
    assert cmd[cmd.index("--arrange") + 1] == "0"


@pytest.mark.parametrize("as_3mf", [False, True], ids=["gcode", "gcode.3mf"])
def test_verified_slice_from_gcode_and_gcode_3mf(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch,
                                                  as_3mf: bool) -> None:
    monkeypatch.setattr(S.subprocess, "run", FakeOrca(as_3mf=as_3mf))
    out = tmp_path / "p.gcode"
    result = S.OrcaSlicerBackend().slice_to(box(tmp_path), out, printer("bambu_p1s_x1c"), material("pla"), Q20)
    assert result["verified"] and result["problems"] == []
    assert result["output_format"] == ("gcode.3mf" if as_3mf else "gcode")
    assert result["estimates"]["print_time_s"] == 3000 and result["estimates"]["filament_g"] == 9.0
    assert result["estimates"]["filament_m"] == 3.01 and result["facts"]["layers"] == 25
    assert result["facts"]["generated_by"] == "OrcaSlicer 2.5.4"
    assert result["presets"]["filament"] == "Bambu PLA Basic @BBL P1S 0.4 nozzle"
    assert out.read_bytes().startswith(b"; HEADER_BLOCK_START")  # always plain ASCII G-code


@pytest.mark.parametrize(("kwargs", "problem"), [
    ({"machine": X1C}, "printer_settings_id is 'Bambu Lab X1 Carbon 0.4 nozzle'"),
    ({"omit": ("printer_settings_id",)}, "no printer_settings_id in the G-code config block"),
    ({"filament": "Bambu PLA Basic @BBL X1C"}, "filament_settings_id is 'Bambu PLA Basic @BBL X1C'"),
    ({"process": "0.20mm Standard @BBL A1M"}, "print_settings_id is"),
    ({"model": "Bambu Lab X1 Carbon"}, "printer_model is 'Bambu Lab X1 Carbon'"),
    ({"nozzle": "0.6"}, "nozzle_diameter is '0.6', expected 0.4"),
    ({"omit": ("nozzle_diameter",)}, "nozzle_diameter is None, expected 0.4"),
    ({"area": "0x0,180x0,180x180,0x180"}, "printable_area is (180.0, 180.0)"),
    ({"header": "PrusaSlicer 2.9.7"}, "no '; generated by OrcaSlicer' header line"),
    ({"layers": 0}, "no printed layers"),
])
def test_mismatched_output_is_never_verified(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch,
                                             kwargs: dict[str, Any], problem: str) -> None:
    monkeypatch.setattr(S.subprocess, "run", FakeOrca(orca_gcode(**kwargs)))
    result = S.OrcaSlicerBackend().slice_to(box(tmp_path), tmp_path / "p.gcode", printer("bambu_p1s_x1c"),
                                            material("pla"), Q20)
    assert result["verified"] is False
    assert any(problem in p for p in result["problems"]), result["problems"]


@pytest.mark.parametrize(("fake", "match"), [
    (FakeOrca(plates=2), "2 G-code plates"),
    (FakeOrca(plates=2, as_3mf=True), "2 plates in .gcode.3mf"),
    (FakeOrca(plates=0), "no .gcode or sliced .gcode.3mf"),
    (FakeOrca(exit_code=1), "OrcaSlicer failed"),
])
def test_ambiguous_or_missing_output_fails_closed(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch,
                                                  fake: FakeOrca, match: str) -> None:
    monkeypatch.setattr(S.subprocess, "run", fake)
    out = tmp_path / "p.gcode"
    with pytest.raises(S.SlicerUnavailable, match=match):
        S.OrcaSlicerBackend().slice_to(box(tmp_path), out, printer("bambu_p1s_x1c"), material("pla"), Q20)
    assert not out.exists()


def test_binary_output_is_rejected() -> None:
    assert S.check_orca_gcode(b"GCDE\x01\x00", {})["problems"][0].startswith("binary G-code")
    assert "NUL" in S.check_orca_gcode(b"; generated by OrcaSlicer\x00", {})["problems"][0]


def test_time_falls_back_to_the_bambu_total_estimated_time_line() -> None:
    gcode = "; model printing time: 40m 0s; total estimated time: 41m 30s\n; filament used [g] = 5.0\n"
    assert S.orca_estimates(gcode)["print_time_s"] == 2490


def test_estimate_auto_reports_orca_provenance(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S.subprocess, "run", FakeOrca(orca_gcode(
        VORON, "0.20mm Standard @Voron", "Generic PLA @System", model="Voron 2.4 300",
        area="0x0,300x0,300x300,0x300")))
    est = S.estimate(box(tmp_path), printer("voron_2_4_300"), material("pla"), Q20, mode="auto")
    assert est.estimate_source == S.SLICER_VERIFIED and est.backend_name == "orcaslicer"
    assert est.details["presets"]["machine"] == VORON and est.details["presets"]["filament"] == "Generic PLA @System"


def test_estimate_auto_falls_back_honestly_on_a_mismatch(tmp_path: Path, exe: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S.subprocess, "run", FakeOrca(orca_gcode(machine=X1C)))
    est = S.estimate(box(tmp_path), printer("bambu_p1s_x1c"), material("pla"), Q20, mode="auto")
    assert est.estimate_source == S.ANALYTICAL and est.notes[0].startswith("slicer not used (orcaslicer:")


# --- the export gates ---------------------------------------------------------------------------


def _export(tmp_path: Path, **kw: Any) -> dict[str, Any]:
    args = {"printer_profile_id": "bambu_p1s_x1c", "material_id": "pla", "layer_height_mm": 0.2,
            "confirm_machine_match": True, **kw}
    return plate_packer.export_gcode(box(tmp_path), tmp_path / "exports" / "part.gcode", **args)


def test_export_requires_machine_confirmation_before_running_orca(tmp_path: Path, exe: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeOrca()
    monkeypatch.setattr(S.subprocess, "run", fake)
    result = _export(tmp_path, confirm_machine_match=False)
    assert result["code"] == "unconfirmed" and fake.commands == []


@pytest.mark.parametrize("pid", ["cnc_3axis_aluminum", "metal_lpbf_316l"])
def test_cnc_and_metal_refusal_comes_first_even_with_orca_installed(tmp_path: Path, exe: Path,
                                                                    monkeypatch: pytest.MonkeyPatch, pid: str) -> None:
    fake = FakeOrca()
    monkeypatch.setattr(S.subprocess, "run", fake)
    for kw in ({"printer_profile_id": pid}, {"material_id": pid}, {"printer_profile_id": pid, "slicer_backend": "orcaslicer"}):
        result = _export(tmp_path, **kw)
        assert result["code"] == "process_gcode_refused"
    assert fake.commands == []


def test_confirmed_orca_export_is_slicer_verified_with_provenance(tmp_path: Path, exe: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S.subprocess, "run", FakeOrca(as_3mf=True))
    result = _export(tmp_path, slicer_backend="orcaslicer")
    assert result["ok"] and result["backend_name"] == "orcaslicer" and result["estimate_source"] == "slicer_verified"
    machine = result["machine"]
    assert machine["printer_settings_id"] == P1S and machine["printer_model"] == "Bambu Lab P1S"
    assert machine["slicer_output_format"] == "gcode.3mf" and machine["gcode_format"] == "ascii"
    assert machine["slicer_presets"]["filament"] == "Bambu PLA Basic @BBL P1S 0.4 nozzle"
    assert result["layers"] == 25 and Path(result["gcode_path"]).is_file()


def test_mismatched_orca_export_is_deleted(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S.subprocess, "run", FakeOrca(orca_gcode(machine=X1C)))
    result = _export(tmp_path)
    assert result["code"] == "machine_mismatch" and not (tmp_path / "exports" / "part.gcode").exists()


def test_bambu_never_gets_prusaslicer_profiles(tmp_path: Path, exe: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prusa = tmp_path / "prusa-slicer-console.exe"
    prusa.write_bytes(b"")
    monkeypatch.setattr(S, "find_prusaslicer", lambda: str(prusa))
    fake = FakeOrca()
    monkeypatch.setattr(S.subprocess, "run", fake)
    assert not S.PrusaSlicerBackend().available_for(printer("bambu_p1s_x1c"), material("pla"))
    result = _export(tmp_path, slicer_backend="prusaslicer")
    assert result["code"] == "no_slicer"
    assert result["error"].startswith("The requested prusaslicer backend has no usable presets")
    assert result["reasons"] == ["prusaslicer: no PrusaSlicer presets for bambu_p1s_x1c + pla"]
    assert fake.commands == []  # no silent substitution of OrcaSlicer either
    assert _export(tmp_path, slicer_backend="cura")["code"] == "bad_request"


def test_no_slicer_message_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _export(tmp_path)
    assert result["code"] == "no_slicer" and "orcaslicer: OrcaSlicer not found (set DANA_ORCA_PATH" in result["error"]


# --- release installs: packed .opc caches + the source-tree JSON --------------------------------


def test_opc_header_reads_vendor_and_version_and_nothing_else(tmp_path: Path) -> None:
    good = tmp_path / "BBL.opc"
    good.write_bytes(opc_bytes("BBL", "2.8.0.16"))
    assert S.opc_header(good) == ("BBL", "2.8.0.16")
    bad = {"magic": b"PK\x03\x04" + opc_bytes("BBL", "2.8.0.16")[4:], "truncated": opc_bytes("BBL", "2.8.0.16")[:0x22],
           "empty_vendor": opc_bytes("", "2.8.0.16"), "binary_vendor": opc_bytes("B\x00L", "2.8.0.16"),
           "huge_length": opc_bytes("BBL", "2.8.0.16")[:0x18] + (10**9).to_bytes(8, "little") + b"BBL"}
    for name, data in bad.items():
        path = tmp_path / f"{name}.opc"
        path.write_bytes(data)
        assert S.opc_header(path) is None, name
    assert S.opc_header(tmp_path / "missing.opc") is None
    assert S._version_key("02.08.00.16") == S._version_key("2.8.0.16") == (2, 8, 0, 16)
    assert S._version_key("2.8.0.16-beta") is None


def test_release_install_with_only_packed_caches_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = release_install(tmp_path)
    monkeypatch.setenv(S.ORCA_PATH_ENV, str(exe))
    fake = FakeOrca()
    monkeypatch.setattr(S.subprocess, "run", fake)
    reason = S.OrcaSlicerBackend().why_unavailable(printer("bambu_p1s_x1c"), material("pla"))
    assert reason and "packed binary cache" in reason and "BBL.opc" in reason and "2.8.0.16" in reason
    assert S.ORCA_PROFILES_ENV in reason
    voron = S.OrcaSlicerBackend().why_unavailable(printer("voron_2_4_300"), material("pla"))
    assert voron and "Voron.opc" in voron
    result = _export(tmp_path, slicer_backend="orcaslicer")
    assert result["code"] == "no_slicer" and "packed binary cache" in result["error"] and fake.commands == []


def test_source_profiles_of_the_installed_release_are_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = release_install(tmp_path)
    source = orca_tree(tmp_path / "orca-src" / "resources" / "profiles", versions=V254)
    monkeypatch.setenv(S.ORCA_PATH_ENV, str(exe))
    monkeypatch.setenv(S.ORCA_PROFILES_ENV, str(source))
    for pid in ("bambu_p1s_x1c", "bambu_a1_mini", "voron_2_4_300"):
        assert S.OrcaSlicerBackend().why_unavailable(printer(pid), material("pla")) is None, pid
    monkeypatch.setattr(S.subprocess, "run", FakeOrca())
    result = _export(tmp_path, slicer_backend="orcaslicer")
    assert result["ok"] and result["estimate_source"] == "slicer_verified"
    assert result["machine"]["slicer_presets"]["profiles_root"] == str(source)


def test_source_profiles_from_another_release_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = release_install(tmp_path)
    source = orca_tree(tmp_path / "orca-src" / "resources" / "profiles", versions={**V254, "BBL": "02.08.00.15"})
    monkeypatch.setenv(S.ORCA_PATH_ENV, str(exe))
    monkeypatch.setenv(S.ORCA_PROFILES_ENV, str(source))
    fake = FakeOrca()
    monkeypatch.setattr(S.subprocess, "run", fake)
    reason = S.OrcaSlicerBackend().why_unavailable(printer("bambu_a1_mini"), material("pla"))
    assert reason and "02.08.00.15" in reason and "2.8.0.16" in reason and "BBL.opc" in reason
    assert S.OrcaSlicerBackend().why_unavailable(printer("voron_2_4_300"), material("pla")) is None  # Voron matches
    assert _export(tmp_path, slicer_backend="orcaslicer")["code"] == "no_slicer" and fake.commands == []


@pytest.mark.parametrize("problem", ["no_version", "library_mismatch", "unreadable_cache"])
def test_unverifiable_source_profiles_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str) -> None:
    versions = dict(V254)
    packs = {v: opc_bytes(v, ver) for v, ver in OPC254.items()}
    if problem == "no_version":
        del versions["Voron"]
    elif problem == "library_mismatch":
        versions["OrcaFilamentLibrary"] = "02.04.00.31"
    else:
        packs["Voron"] = b"ZCRO" + b"\xff" * 40
    exe = release_install(tmp_path, packs)
    monkeypatch.setenv(S.ORCA_PATH_ENV, str(exe))
    monkeypatch.setenv(S.ORCA_PROFILES_ENV, str(orca_tree(tmp_path / "src", versions=versions)))
    reason = S.OrcaSlicerBackend().why_unavailable(printer("voron_2_4_300"), material("pla"))
    expected = {"no_version": "version unknown", "library_mismatch": "OrcaFilamentLibrary profiles",
                "unreadable_cache": "cannot read the Voron profile version"}[problem]
    assert reason and expected in reason


def test_a_json_install_needs_no_version_check(exe: Path) -> None:
    # Linux AppImage / source builds ship the JSON tree itself: it is the installed release
    assert S.orca_installed_root(str(exe)) == S.orca_profiles_root(str(exe))
    assert S.OrcaSlicerBackend().why_unavailable(printer("bambu_p1s_x1c"), material("pla")) is None


# --- doctor -------------------------------------------------------------------------------------


def test_doctor_preset_report_reads_json_and_never_runs_orca(exe: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_run(*_a, **_k):
        raise AssertionError("doctor executed OrcaSlicer")

    monkeypatch.setattr(subprocess, "run", _no_run)
    report = doctor._orca_preset_report(str(exe))
    assert report["missing"] == [] and report["root"].endswith("profiles")
    assert report["checked"] == ["bambu_p1s_x1c (abs, asa, petg, pla, tpu)", "bambu_a1_mini (abs, asa, petg, pla, tpu)",
                                 "voron_2_4_300 (abs, asa, petg, pla, tpu)"]
    check = doctor.check_orcaslicer()
    assert check.status == doctor.OK and "binary not executed" in check.detail


def test_doctor_reports_missing_orca_presets(exe: Path) -> None:
    (exe.parent / "resources" / "profiles" / "Voron" / "machine" / f"{VORON}.json").unlink()
    S._orca_vendor_index.cache_clear()
    check = doctor.check_orcaslicer()
    assert check.status == doctor.WARN and "voron_2_4_300+pla" in check.detail and check.remediation
    assert check.detail.count(f"machine profile '{VORON}' not found") == 1  # one cause, listed once


def test_doctor_names_the_packed_caches_and_how_to_get_the_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_run(*_a, **_k):
        raise AssertionError("doctor executed OrcaSlicer")

    monkeypatch.setattr(subprocess, "run", _no_run)
    monkeypatch.setenv(S.ORCA_PATH_ENV, str(release_install(tmp_path)))
    check = doctor.check_orcaslicer()
    assert check.status == doctor.WARN and "cannot be used as installed" in check.detail
    assert check.detail.count("packed binary cache") == 2  # BBL and Voron, each once
    assert "bambu_a1_mini+tpu" in check.detail and "voron_2_4_300+abs" in check.detail
    steps = "\n".join(check.remediation)
    assert "https://github.com/OrcaSlicer/OrcaSlicer.git" in steps and "sparse-checkout set resources/profiles" in steps
    assert "DANA_ORCA_PROFILES_DIR" in steps
    monkeypatch.setenv(S.ORCA_PROFILES_ENV, str(orca_tree(tmp_path / "src", versions=V254)))
    assert doctor.check_orcaslicer().status == doctor.OK
