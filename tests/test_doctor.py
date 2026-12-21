"""``tolercad doctor`` (dana.doctor / dana.cli): mocked environment states
plus one real smoke run of ``python -m dana doctor --json`` on this machine."""

from __future__ import annotations

import dataclasses
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from dana import cli, doctor
from dana.plugins.freecad import engine
from dana.plugins.manufacturing import profiles as prof

REPO_ROOT = Path(__file__).resolve().parents[1]
REPORT_KEYS = {"schema_version", "tool", "status", "strict", "exit_code", "llm_calls", "network_calls", "checks"}
CHECK_KEYS = {"name", "status", "required", "version", "path", "detail", "remediation"}
CHECK_NAMES = ["python", "freecad", "cad_engine", "prusaslicer", "orcaslicer", "printer_profiles", "custom_profiles",
               "headless", "temp_dir", "export_dir"]


class FakeEnv:
    """A healthy machine; tests flip individual attributes to break it."""

    def __init__(self, tmp_path: Path) -> None:
        self.freecad: str | None = str(self._touch(tmp_path / "FreeCADCmd.exe"))
        self.freecad_version_out = "FreeCAD 1.1.3 Revision: 20260725 (Git shallow)\n"
        self.probe: dict = {"ok": True, "stdout": "TOLERCAD_DOCTOR_OK 1.1.3 6000.0\n", "stderr": ""}
        self.prusa: str | None = str(self._touch(tmp_path / "prusa-slicer-console.exe"))
        self.prusa_help = "PrusaSlicer-2.9.7 based on Slic3r (with GUI support)\n"
        self.orca: str | None = None
        self.orca_presets: dict = {"root": str(tmp_path / "orca" / "resources" / "profiles"),
                                   "checked": ["bambu_p1s_x1c (abs, asa, petg, pla, tpu)"], "missing": []}
        self.engine = "real"
        self.presets: dict = {"vendor_ini": str(tmp_path / "PrusaResearch.ini"),
                              "checked": ["prusa_mk4s", "prusa_mk4s_hf"], "missing": []}
        self.commands: list[list[str]] = []
        self.envs: list[dict[str, str] | None] = []

    @staticmethod
    def _touch(path: Path) -> Path:
        path.write_bytes(b"")
        return path

    def run(self, command: list[str], timeout: float, env: dict[str, str] | None = None) -> tuple[int, str]:
        self.commands.append(command)
        self.envs.append(env)
        if command[0] == "git":
            return 0, "v1.3.0-test\n"
        if command[-1] == "--version":
            return 255, self.freecad_version_out
        if command[-1] == "--help":
            return 0, self.prusa_help
        raise AssertionError(f"unexpected command {command}")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeEnv:
    fake = FakeEnv(tmp_path)
    monkeypatch.setattr(doctor, "_find_freecadcmd", lambda: fake.freecad)
    monkeypatch.setattr(doctor, "_run_freecad_probe", lambda script, timeout: fake.probe)
    monkeypatch.setattr(doctor, "_find_prusaslicer", lambda: fake.prusa)
    monkeypatch.setattr(doctor, "_find_orcaslicer", lambda: fake.orca)
    monkeypatch.setattr(doctor, "_orca_preset_report", lambda exe: fake.orca_presets)
    monkeypatch.delenv("DANA_ORCA_PATH", raising=False)
    monkeypatch.setattr(doctor, "_prusa_preset_report", lambda exe: fake.presets)
    monkeypatch.setattr(doctor, "_cad_engine_choice", lambda: fake.engine)
    monkeypatch.setattr(doctor, "_run", fake.run)
    monkeypatch.setattr(doctor, "_export_dir", lambda: tmp_path / "exports")
    monkeypatch.setenv(prof.PROFILE_DIR_ENV, str(tmp_path / "printer_profiles"))
    monkeypatch.setenv("DANA_HEADLESS", "true")

    def _no_subprocess(*args, **kwargs):
        raise AssertionError("doctor ran a real subprocess under mocks")

    monkeypatch.setattr(subprocess, "run", _no_subprocess)
    return fake


def _by_name(report: dict) -> dict[str, dict]:
    return {c["name"]: c for c in report["checks"]}


# --- healthy ------------------------------------------------------------------


def test_all_healthy(env: FakeEnv) -> None:
    report = doctor.run_doctor()
    checks = _by_name(report)
    assert report["status"] == "ok"
    assert report["exit_code"] == 0
    assert report["llm_calls"] == 0 and report["network_calls"] == 0
    assert [c["name"] for c in report["checks"]] == CHECK_NAMES
    assert checks["freecad"]["status"] == "ok"
    assert checks["freecad"]["version"] == "1.1.3"
    assert checks["freecad"]["path"] == env.freecad
    assert checks["prusaslicer"] == {**checks["prusaslicer"], "status": "ok", "version": "2.9.7", "path": env.prusa}
    assert checks["orcaslicer"]["status"] == "info"
    assert checks["printer_profiles"]["status"] == "ok"
    assert "7 printers" in checks["printer_profiles"]["detail"]
    assert "5 materials" in checks["printer_profiles"]["detail"]
    assert "v1.3.0-test" in checks["python"]["detail"]
    assert checks["temp_dir"]["status"] == "ok"
    assert checks["export_dir"]["status"] == "ok"
    assert all(not c["remediation"] for c in report["checks"] if c["status"] != "info")


def test_no_network_calls(env: FakeEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    def _blocked(*args, **kwargs):
        raise AssertionError("doctor opened a network connection")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    assert doctor.run_doctor()["exit_code"] == 0


def test_orcaslicer_found_is_ok_and_never_executed(env: FakeEnv, tmp_path: Path) -> None:
    env.orca = str(tmp_path / "orca-slicer.exe")
    checks = _by_name(doctor.run_doctor())
    assert checks["orcaslicer"]["status"] == "ok"
    assert checks["orcaslicer"]["path"] == env.orca
    assert "presets verified for bambu_p1s_x1c" in checks["orcaslicer"]["detail"]
    assert "binary not executed" in checks["orcaslicer"]["detail"]
    assert not any(env.orca in cmd for cmd in env.commands)


def test_orcaslicer_missing_is_info_with_setup_steps_and_never_breaks_strict(env: FakeEnv) -> None:
    report = doctor.run_doctor(strict=True)
    orca = _by_name(report)["orcaslicer"]
    assert orca["status"] == "info" and report["exit_code"] == 0
    assert any("DANA_ORCA_PATH" in step for step in orca["remediation"])
    text = doctor.format_report(report)
    assert "Optional setup (never affects the exit code):" in text and "DANA_ORCA_PATH" in text


def test_orca_path_override_to_a_missing_file_warns(env: FakeEnv, tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DANA_ORCA_PATH", str(tmp_path / "gone" / "orca-slicer.exe"))
    orca = _by_name(doctor.run_doctor())["orcaslicer"]
    assert orca["status"] == "warn" and "does not exist" in orca["detail"]


def test_orca_missing_presets_warn_and_fail_strict(env: FakeEnv, tmp_path: Path) -> None:
    env.orca = str(tmp_path / "orca-slicer.exe")
    env.orca_presets = {**env.orca_presets, "missing": ["voron_2_4_300+pla: OrcaSlicer machine profile not found"]}
    assert doctor.run_doctor()["exit_code"] == 0
    report = doctor.run_doctor(strict=True)
    orca = _by_name(report)["orcaslicer"]
    assert orca["status"] == "warn" and "voron_2_4_300+pla" in orca["detail"] and report["exit_code"] == 1
    assert not any(env.orca in cmd for cmd in env.commands)


def test_orca_without_a_profiles_folder_warns(env: FakeEnv, tmp_path: Path) -> None:
    env.orca = str(tmp_path / "orca-slicer.exe")
    env.orca_presets = {"root": None, "checked": [], "missing": []}
    orca = _by_name(doctor.run_doctor())["orcaslicer"]
    assert orca["status"] == "warn" and any("DANA_ORCA_PROFILES_DIR" in step for step in orca["remediation"])


# --- FreeCAD ------------------------------------------------------------------


def test_missing_freecad_fails_with_remediation(env: FakeEnv) -> None:
    env.freecad = None
    report = doctor.run_doctor()
    fc = _by_name(report)["freecad"]
    assert fc["status"] == "fail" and fc["required"] is True
    assert "not found" in fc["detail"]
    assert fc["remediation"] and "DANA_FREECADCMD_PATH" in " ".join(fc["remediation"])
    assert report["status"] == "fail" and report["exit_code"] == 1


@pytest.mark.parametrize(
    ("os_key", "expected"),
    [("windows", "winget install --id FreeCAD.FreeCAD"), ("macos", "brew install --cask freecad"),
     ("linux", "apt-get install")],
)
def test_freecad_remediation_is_os_specific(env: FakeEnv, monkeypatch: pytest.MonkeyPatch, os_key: str,
                                           expected: str) -> None:
    env.freecad = None
    monkeypatch.setattr(doctor, "_os_key", lambda: os_key)
    fc = _by_name(doctor.run_doctor())["freecad"]
    assert any(expected in step for step in fc["remediation"])


def test_freecad_headless_probe_failure_fails(env: FakeEnv) -> None:
    env.probe = {"ok": False, "error": "ImportError: No module named Part", "stdout": "", "stderr": ""}
    report = doctor.run_doctor()
    fc = _by_name(report)["freecad"]
    assert fc["status"] == "fail"
    assert "No module named Part" in fc["detail"]
    assert fc["version"] == "1.1.3"  # still reported from --version
    assert report["exit_code"] == 1


def test_freecad_probe_failure_for_unknown_uid_names_nss_wrapper(env: FakeEnv,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    env.probe = {"ok": False, "error": "Program received signal SIGSEGV, Segmentation fault.", "stdout": ""}
    monkeypatch.setattr(doctor, "_os_key", lambda: "linux")
    monkeypatch.setattr(doctor, "_uid_has_passwd_entry", lambda: False)
    monkeypatch.setattr(os, "getuid", lambda: 4242, raising=False)
    fc = _by_name(doctor.run_doctor())["freecad"]
    assert fc["status"] == "fail" and "4242" in fc["detail"] and "/etc/passwd" in fc["detail"]
    assert any("libnss-wrapper" in step for step in fc["remediation"])


def test_freecad_version_query_never_touches_the_real_home(env: FakeEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """FreeCAD writes ~/.config/FreeCAD etc. on startup; doctor is read-only."""
    monkeypatch.setattr(doctor, "_os_key", lambda: "linux")
    monkeypatch.setenv("HOME", "/home/real-user")
    doctor.run_doctor()
    version_env = next(e for c, e in zip(env.commands, env.envs, strict=True) if c[-1] == "--version")
    assert version_env is not None and version_env["HOME"] != "/home/real-user"
    assert version_env["XDG_CONFIG_HOME"].startswith(version_env["HOME"])
    assert not Path(version_env["HOME"]).exists()  # throwaway dir already removed


def test_freecad_version_query_on_windows_inherits_env(env: FakeEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "_os_key", lambda: "windows")
    doctor.run_doctor()
    assert next(e for c, e in zip(env.commands, env.envs, strict=True) if c[-1] == "--version") is None


def test_freecad_probe_wrong_volume_fails(env: FakeEnv) -> None:
    env.probe = {"ok": True, "stdout": "TOLERCAD_DOCTOR_OK 1.1.3 0.0\n"}
    assert _by_name(doctor.run_doctor())["freecad"]["status"] == "fail"


def test_freecad_wrong_version_warns_and_strict_fails(env: FakeEnv) -> None:
    env.freecad_version_out = "FreeCAD 1.0.2 Revision: 1\n"
    env.probe = {"ok": True, "stdout": "TOLERCAD_DOCTOR_OK 1.0.2 6000.0\n"}
    report = doctor.run_doctor()
    fc = _by_name(report)["freecad"]
    assert fc["status"] == "warn" and fc["version"] == "1.0.2"
    assert "1.1" in fc["detail"] and fc["remediation"]
    assert report["exit_code"] == 0
    assert doctor.run_doctor(strict=True)["exit_code"] == 1


def test_crashing_check_is_reported_not_raised(env: FakeEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> str:
        raise RuntimeError("glob exploded")

    monkeypatch.setattr(doctor, "_find_freecadcmd", _boom)
    report = doctor.run_doctor()
    fc = _by_name(report)["freecad"]
    assert fc["status"] == "fail" and "glob exploded" in fc["detail"]
    assert report["exit_code"] == 1


def test_mock_engine_with_freecad_installed_warns(env: FakeEnv) -> None:
    env.engine = "mock"
    report = doctor.run_doctor()
    ce = _by_name(report)["cad_engine"]
    assert ce["status"] == "warn" and any("DANA_CAD_ENGINE" in step for step in ce["remediation"])
    assert report["exit_code"] == 0 and doctor.run_doctor(strict=True)["exit_code"] == 1


def test_mock_engine_without_freecad_is_info(env: FakeEnv) -> None:
    env.engine, env.freecad = "mock", None
    assert _by_name(doctor.run_doctor())["cad_engine"]["status"] == "info"


# --- PrusaSlicer --------------------------------------------------------------


def test_missing_prusaslicer_warns_exit_zero(env: FakeEnv) -> None:
    env.prusa = None
    report = doctor.run_doctor()
    ps = _by_name(report)["prusaslicer"]
    assert ps["status"] == "warn" and ps["required"] is False
    assert ps["remediation"]
    assert report["status"] == "warn"
    assert report["exit_code"] == 0


def test_missing_prusaslicer_strict_exit_one(env: FakeEnv) -> None:
    env.prusa = None
    report = doctor.run_doctor(strict=True)
    assert report["strict"] is True
    assert report["exit_code"] == 1


def test_prusaslicer_override_to_missing_file_warns(env: FakeEnv, tmp_path: Path) -> None:
    env.prusa = str(tmp_path / "nope" / "prusa-slicer.exe")
    ps = _by_name(doctor.run_doctor())["prusaslicer"]
    assert ps["status"] == "warn" and "does not exist" in ps["detail"]


def test_prusaslicer_unreadable_version_warns(env: FakeEnv) -> None:
    env.prusa_help = "garbage"
    assert _by_name(doctor.run_doctor())["prusaslicer"]["status"] == "warn"


def test_prusaslicer_without_vendor_bundle_warns(env: FakeEnv) -> None:
    env.presets = {"vendor_ini": None, "checked": [], "missing": []}
    report = doctor.run_doctor()
    ps = _by_name(report)["prusaslicer"]
    assert ps["status"] == "warn" and ps["version"] == "2.9.7"
    assert "vendor profile bundle" in ps["detail"]
    assert any("DANA_PRUSA_VENDOR_INI" in step for step in ps["remediation"])
    assert report["exit_code"] == 0 and doctor.run_doctor(strict=True)["exit_code"] == 1


def test_prusaslicer_missing_presets_warns(env: FakeEnv) -> None:
    env.presets = {**env.presets, "missing": ["prusa_mk4s+pla: vendor bundle has no [filament:Generic PLA @PGIS]"]}
    ps = _by_name(doctor.run_doctor())["prusaslicer"]
    assert ps["status"] == "warn" and "Generic PLA @PGIS" in ps["detail"]


def test_prusa_preset_report_resolves_real_presets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real report against a minimal vendor bundle laid out like a
    Debian/Ubuntu install (/usr/bin + /usr/share/PrusaSlicer/profiles)."""
    monkeypatch.delenv("DANA_PRUSA_VENDOR_INI", raising=False)
    hints = prof.BUNDLED_PRINTERS[0].slicer_hints["prusaslicer"]
    exe = tmp_path / "usr" / "bin" / "prusa-slicer"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    bundle = tmp_path / "usr" / "share" / "PrusaSlicer" / "profiles" / "PrusaResearch.ini"
    bundle.parent.mkdir(parents=True)
    sections = [f"[printer:{hints['printer']}]\nprinter_settings_id = x\n", f"[print:{hints['print']}]\nlayer_height = 0.2\n"]
    sections += [f"[filament:{name}]\nfilament_type = PLA\n" for name in hints["filaments"].values() if name != "Generic ABS @MK4S"]
    bundle.write_text("".join(sections), encoding="utf-8")
    report = doctor._prusa_preset_report(str(exe))
    assert report["vendor_ini"] == str(bundle.resolve())
    assert "prusa_mk4s" in report["checked"]
    assert report["missing"] and all("Generic ABS @MK4S" in m or "prusa_mk4s_hf" in m for m in report["missing"])


# --- profiles -----------------------------------------------------------------


def test_broken_bundled_profile_fails(env: FakeEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    broken = dataclasses.replace(prof.BUNDLED_PRINTERS[0], bed_x_mm=0)
    monkeypatch.setattr(prof, "BUNDLED_PRINTERS", (broken, *prof.BUNDLED_PRINTERS[1:]))
    report = doctor.run_doctor()
    pp = _by_name(report)["printer_profiles"]
    assert pp["status"] == "fail" and pp["required"] is True
    assert "bed_x_mm" in pp["detail"]
    assert report["exit_code"] == 1


def test_duplicate_bundled_material_id_fails(env: FakeEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prof, "BUNDLED_MATERIALS", (*prof.BUNDLED_MATERIALS, prof.BUNDLED_MATERIALS[0]))
    pp = _by_name(doctor.run_doctor())["printer_profiles"]
    assert pp["status"] == "fail" and "duplicate material ids" in pp["detail"]


def test_bad_custom_profile_warns_only(env: FakeEnv, tmp_path: Path) -> None:
    directory = tmp_path / "printer_profiles"
    directory.mkdir()
    (directory / "broken.json").write_text("{not json", encoding="utf-8")
    report = doctor.run_doctor()
    cp = _by_name(report)["custom_profiles"]
    assert cp["status"] == "warn" and "broken.json" in cp["detail"]
    assert report["exit_code"] == 0


# --- headless / directories ---------------------------------------------------


@pytest.mark.parametrize(("value", "fragment"), [(None, "unset"), ("true", "no GUI"), ("0", "GUI-capable")])
def test_headless_is_informational(env: FakeEnv, monkeypatch: pytest.MonkeyPatch, value: str | None,
                                   fragment: str) -> None:
    if value is None:
        monkeypatch.delenv("DANA_HEADLESS", raising=False)
    else:
        monkeypatch.setenv("DANA_HEADLESS", value)
    report = doctor.run_doctor(strict=True)
    hl = _by_name(report)["headless"]
    assert hl["status"] == "info" and fragment in hl["detail"]
    assert report["exit_code"] == 0


def test_unwritable_temp_dir_fails(env: FakeEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "exports").mkdir()
    monkeypatch.setattr(doctor, "_probe_write", lambda directory: "Permission denied")
    report = doctor.run_doctor()
    checks = _by_name(report)
    assert checks["temp_dir"]["status"] == "fail" and checks["temp_dir"]["remediation"]
    assert checks["export_dir"]["status"] == "warn"
    assert report["exit_code"] == 1


def test_write_probe_leaves_nothing_behind(tmp_path: Path) -> None:
    target = tmp_path / "probe"
    target.mkdir()
    assert doctor._probe_write(target) is None
    assert list(target.iterdir()) == []


def test_missing_export_dir_is_not_created(env: FakeEnv, tmp_path: Path) -> None:
    ed = _by_name(doctor.run_doctor())["export_dir"]
    assert ed["status"] == "ok" and "not created yet" in ed["detail"]
    assert not (tmp_path / "exports").exists()


# --- schema & CLI -------------------------------------------------------------


def test_json_schema_is_stable(env: FakeEnv, capsys: pytest.CaptureFixture[str]) -> None:
    env.prusa = None
    code = cli.main(["doctor", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert code == report["exit_code"] == 0
    assert set(report) == REPORT_KEYS
    assert report["schema_version"] == doctor.SCHEMA_VERSION
    assert report["status"] in {"ok", "warn", "fail"}
    for check in report["checks"]:
        assert set(check) == CHECK_KEYS
        assert check["status"] in {"ok", "warn", "fail", "info"}
        assert isinstance(check["required"], bool)
        assert isinstance(check["remediation"], list)
        assert check["version"] is None or isinstance(check["version"], str)
        assert check["path"] is None or isinstance(check["path"], str)


def test_cli_strict_exit_code(env: FakeEnv, capsys: pytest.CaptureFixture[str]) -> None:
    env.prusa = None
    assert cli.main(["doctor"]) == 0
    assert cli.main(["doctor", "--strict"]) == 1
    assert "[strict]" in capsys.readouterr().out


def test_human_output_table_and_remediation(env: FakeEnv, capsys: pytest.CaptureFixture[str]) -> None:
    env.freecad = None
    env.prusa = None
    code = cli.main(["doctor"])
    out = capsys.readouterr().out
    assert code == 1
    assert out.isascii()
    assert "[FAIL]" in out and "[WARN]" in out and "[OK]" in out and "[INFO]" in out
    assert "Remediation (copy-paste):" in out
    for step in doctor._freecad_install_steps() + doctor._prusaslicer_install_steps():
        assert step in out
    assert out.rstrip().endswith("-> exit 1")


def test_cli_requires_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2


# --- real smoke test (this machine) -------------------------------------------


def test_real_doctor_cli_smoke() -> None:
    """Runs the real ``python -m dana doctor --json``: real discovery, real
    FreeCADCmd probe when installed. Asserts the contract, not the machine."""
    env = dict(os.environ, PYTHONUTF8="0")
    proc = subprocess.run([sys.executable, "-m", "dana", "doctor", "--json"], cwd=REPO_ROOT, env=env,
                          capture_output=True, text=True, timeout=240, check=False)
    report = json.loads(proc.stdout)
    assert set(report) == REPORT_KEYS
    assert proc.returncode == report["exit_code"]
    checks = _by_name(report)
    assert list(checks) == CHECK_NAMES
    assert checks["printer_profiles"]["status"] == "ok"
    assert checks["python"]["status"] == "ok"
    if engine.detect_freecadcmd() is not None:
        assert checks["freecad"]["status"] in {"ok", "warn"}, checks["freecad"]
        assert checks["freecad"]["path"]
    else:
        assert checks["freecad"]["status"] == "fail"
        assert proc.returncode == 1
