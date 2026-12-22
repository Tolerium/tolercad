"""``tolercad batch``: CONTRACT tests (no FreeCAD runs here).

Variant loading and validation, session decoding, manifest / markdown
generation, exit codes and the G-code gates run for real; the per-variant
FreeCAD work (``batch._run_variant``) is replaced by a fake that writes
files. The real FreeCAD 1.1 batch is ``test_batch_live.py``."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from dana import cli
from dana.plugins.freecad.call_log import CadCallLog
from dana.plugins.freecad.rebuild import validate_overrides
from dana.plugins.manufacturing import batch as B

REPO = Path(__file__).resolve().parents[3]
EXAMPLES = REPO / "examples" / "cad_ci"
SESSION = EXAMPLES / "plate_session.json"
REAL_REQUIRE_FREECAD = B._require_freecad  # before any fixture replaces it


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


# --- variant tables --------------------------------------------------------------------------


def test_csv_variants_with_bom_blank_cells_and_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "v.csv"
    path.write_bytes("\ufeffvariant_id, 0.length ,1.radius\nA,90,\n\nB, 100 ,4.5\n".encode())
    assert B.load_variants(path) == [B.Variant("A", {"0.length": 90.0}),
                                     B.Variant("B", {"0.length": 100.0, "1.radius": 4.5})]


def test_json_variants_list_wrapper_and_overrides_forms(tmp_path: Path) -> None:
    flat = write(tmp_path / "a.json", json.dumps([{"variant_id": "A", "0.length": 90}, {"id": "B", "0.width": "55"}]))
    wrapped = write(tmp_path / "b.json", json.dumps({"variants": [{"variant_id": "A", "overrides": {"0.length": 90}}]}))
    assert B.load_variants(flat) == [B.Variant("A", {"0.length": 90.0}), B.Variant("B", {"0.width": 55.0})]
    assert B.load_variants(wrapped) == [B.Variant("A", {"0.length": 90.0})]


@pytest.mark.parametrize(("name", "text", "message"), [
    ("v.csv", "name,0.length\nA,1\n", "needs a variant_id column"),
    ("v.csv", "variant_id,0.length\n,5\n", "line 2: variant_id is empty"),
    ("v.csv", "variant_id,0.length\n../x,5\n", "must be 1-64 letters"),
    ("v.csv", "variant_id,0.length\nA,5\na,6\n", "line 3: duplicate variant_id 'a'"),
    ("v.csv", "variant_id,0.length\nA,ten\n", "line 2: 0.length = 'ten' is not a number"),
    ("v.csv", "variant_id,0.length\nA,inf\n", "not a finite number"),
    ("v.csv", "variant_id,0.length\nA,5,6\n", "more cells than header columns"),
    ("v.csv", "variant_id,0.length\n", "has no variants"),
    ("v.json", "{not json", "is not valid JSON"),
    ("v.json", '{"rows": []}', "expected a list of variants"),
    ("v.json", '[{"variant_id": "A", "0.length": true}]', "is not a number"),
    ("v.json", '["A"]', "variant #1: expected an object"),
    ("v.txt", "variant_id\nA\n", "must be .csv or .json"),
])
def test_invalid_variant_tables_name_the_problem(tmp_path: Path, name: str, text: str, message: str) -> None:
    with pytest.raises(B.BatchInputError, match=message.replace("(", r"\(").replace(".", r"\.")):
        B.load_variants(write(tmp_path / name, text))
    with pytest.raises(B.BatchInputError, match="not found"):
        B.load_variants(tmp_path / "missing.csv")


def test_example_variant_table_validates_against_the_example_session() -> None:
    records = CadCallLog.from_payload(B.load_session_payload(SESSION)).records
    rows = B.load_variants(EXAMPLES / "variants.csv")
    assert [r.variant_id for r in rows] == ["plate_small", "plate_medium", "plate_large"]
    assert all(validate_overrides(records, r.overrides) is None for r in rows)
    assert "unknown parameter" in str(validate_overrides(records, {"7.depth": 3}))
    assert "must be greater than 0" in str(validate_overrides(records, {"0.length": 0}))


# --- session files ---------------------------------------------------------------------------


def test_saved_session_state_with_codec_tags_decodes(tmp_path: Path) -> None:
    payload = json.loads(SESSION.read_text(encoding="utf-8"))["call_log"]
    tagged = json.loads(json.dumps(payload))
    tagged[0]["result"]["placement"] = {"__tuple__": [0.0, 0.0, 0.0]}  # how session_state encodes tuples
    saved = write(tmp_path / "s.json", json.dumps({"messages": [], "state": {"version": 1, "call_log": tagged}}))
    bare = write(tmp_path / "b.json", json.dumps(payload))
    got = B.load_session_payload(saved)
    assert got[0]["result"]["placement"] == (0.0, 0.0, 0.0)
    assert [r["tool_id"] for r in got] == [r["tool_id"] for r in B.load_session_payload(bare)]
    with pytest.raises(B.BatchInputError, match="no CAD call log"):
        B.load_session_payload(write(tmp_path / "e.json", json.dumps({"state": {"call_log": []}})))
    with pytest.raises(B.BatchInputError, match="cannot read session"):
        B.load_session_payload(write(tmp_path / "x.json", "{"))


# --- STEP discovery and reproducible files -------------------------------------------------------


def test_step_files_are_found_recursively_with_stable_ids(tmp_path: Path) -> None:
    for rel in ("b.STEP", "sub/a.stp", "sub/deeper/c part.step", "notes.txt"):
        write(tmp_path / "cad" / rel, "x")
    found = B.find_step_files(tmp_path / "cad")
    assert [vid for vid, _ in found] == ["b", "sub__a", "sub__deeper__c_part"]
    write(tmp_path / "dup" / "a.step", "x")
    write(tmp_path / "dup" / "a.stp", "x")
    with pytest.raises(B.BatchInputError, match="duplicate variant_id"):
        B.find_step_files(tmp_path / "dup")
    with pytest.raises(B.BatchInputError, match="no .step"):
        B.find_step_files(write(tmp_path / "empty" / "readme.md", "x").parent)
    with pytest.raises(B.BatchInputError, match="not a STEP file"):
        B.find_step_files(steps=[tmp_path / "cad" / "notes.txt"])


STEP_TEXT = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('FreeCAD Model'),'2;1');\n"
             "FILE_NAME('Open CASCADE Shape Model','2026-12-21T13:23:02',('FreeCAD'),(\n"
             "    'FreeCAD'),'Open CASCADE STEP processor 7.8','FreeCAD','Unknown');\nENDSEC;\nDATA;\n"
             "#1 = CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;\nEND-ISO-10303-21;\n")


def test_step_header_timestamp_is_pinned_and_nothing_else_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(tmp_path / "p.step", STEP_TEXT)
    assert B.normalize_step_header(path)
    text = path.read_text(encoding="utf-8")
    assert "'1970-01-01T00:00:00'" in text and text == STEP_TEXT.replace("2026-12-21T13:23:02", "1970-01-01T00:00:00")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1767225600")
    assert B.normalize_step_header(path) and "'2026-01-01T00:00:00'" in path.read_text(encoding="utf-8")
    assert not B.normalize_step_header(write(tmp_path / "x.step", "not a step"))


def test_3mf_zip_timestamps_are_pinned(tmp_path: Path) -> None:
    path = tmp_path / "p.3mf"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
        zf.writestr("Metadata/x.config", "a=1")
    B.normalize_zip_timestamps(path)
    first = path.read_bytes()
    with zipfile.ZipFile(path) as zf:
        assert [i.date_time for i in zf.infolist()] == [(1980, 1, 1, 0, 0, 0)] * 2
        assert zf.read("3D/3dmodel.model") == b"<model/>" and zf.infolist()[0].compress_type == zipfile.ZIP_DEFLATED
    B.normalize_zip_timestamps(path)
    assert path.read_bytes() == first


# --- run_batch with a fake FreeCAD -------------------------------------------------------------


class FakeVariants:
    """Stands in for ``batch._run_variant``: writes a STEP whose bytes depend
    on the overrides, and returns the status the test asks for."""

    def __init__(self, statuses: dict[str, str] | None = None, crash: str | None = None) -> None:
        self.statuses, self.crash = statuses or {}, crash
        self.calls: list[Any] = []

    def __call__(self, entry: dict[str, Any], index: int, vdir: Path, out: Path, overrides: dict[str, float],
                 step_src: Path | None, payload: Any, process: str, *args: Any) -> dict[str, Any]:
        self.calls.append(entry["variant_id"])
        if entry["variant_id"] == self.crash:
            raise RuntimeError(f"rebuild failed at {vdir} | badly")
        (vdir / f"{entry['variant_id']}.step").write_text(f"STEP {sorted(overrides.items())} {step_src}\n",
                                                          encoding="utf-8")
        length = overrides.get("0.length", 80.0)
        entry.update({"bbox_mm": [0.0, 0.0, 0.0, length, 50.0, 5.0], "size_mm": [length, 50.0, 5.0],
                      "volume_mm3": length * 250.0, "geometry_method": "exact_brep"})
        status = self.statuses.get(entry["variant_id"], B.PASS)
        if process == B.FFF:
            (vdir / f"{entry['variant_id']}.stl").write_bytes(b"solid x\nendsolid x\n")
            entry["readiness"] = {"status": "ready", "warnings": ["supports needed: a | b"] if status == B.WARN else []}
            entry["slicer"] = {"estimate_source": "analytical_estimate", "backend": "analytical",
                               "print_time_min": 12.5, "filament_g": 6.0, "filament_m": 2.0}
        else:
            entry["dfm"] = {"process": process, "status": status, "counts": {"pass": 5, "warn": 0, "fail": 1},
                            "issues": [{"check": "thin_walls", "status": status, "method": "exact_brep",
                                        "detail": "wall 0.5 mm"}] if status != B.PASS else []}
        entry["status"] = status
        return {"freecad_version": "1.1.3"}


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeVariants:
    monkeypatch.setattr(B, "_require_freecad", lambda: "FreeCADCmd")
    runner = FakeVariants()
    monkeypatch.setattr(B, "_run_variant", runner)
    return runner


def table(tmp_path: Path, rows: str = "A,60\nB,80\nC,100\n") -> Path:
    return write(tmp_path / "v.csv", "variant_id,0.length\n" + rows)


def test_manifest_records_hashes_sizes_and_is_byte_identical_across_runs(tmp_path: Path, fake: FakeVariants) -> None:
    variants = table(tmp_path)
    first = B.run_batch(tmp_path / "out", session=SESSION, variants=variants)
    m = first.manifest
    assert first.exit_code == 0 and m["schema_version"] == 1 and m["tool"] == "tolercad batch" and m["llm_calls"] == 0
    assert m["summary"] == {"total": 3, "passed": 3, "warned": 0, "failed": 0, "errored": 0}
    assert m["engine"] == {"name": "FreeCADCmd", "version": "1.1.3", "geometry": "exact_brep"}
    assert m["printer"]["id"] == "prusa_mk4s" and m["material"]["id"] == "pla" and m["layer_height_mm"] == 0.2
    assert [i["role"] for i in m["inputs"]] == ["session", "variants"]
    assert m["inputs"][0]["sha256"] == hashlib.sha256(SESSION.read_bytes()).hexdigest()
    assert m["parameters"]["0.length"] == {"label": "Plate.length", "unit": "mm", "value": 80.0}
    for v in m["variants"]:
        assert v["parameters"] == {"0.length": v["size_mm"][0]}
        assert [a["path"] for a in v["artifacts"]] == [f"variants/{v['variant_id']}/{v['variant_id']}.step",
                                                        f"variants/{v['variant_id']}/{v['variant_id']}.stl"]
        for a in v["artifacts"]:
            data = (tmp_path / "out" / a["path"]).read_bytes()
            assert a["sha256"] == hashlib.sha256(data).hexdigest() and a["bytes"] == len(data)
    saved = (tmp_path / "out" / "manifest.json").read_bytes()
    assert json.loads(saved) == m and str(tmp_path) not in saved.decode()
    again = B.run_batch(tmp_path / "out", session=SESSION, variants=variants)  # re-run into the previous output
    assert (tmp_path / "out" / "manifest.json").read_bytes() == saved
    assert (tmp_path / "out" / "manifest.md").read_text(encoding="utf-8") == first.markdown == again.markdown


def test_manifest_md_is_a_pr_ready_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeVariants) -> None:
    fake.statuses = {"B": B.WARN}
    result = B.run_batch(tmp_path / "out", session=SESSION, variants=table(tmp_path))
    md = result.markdown
    lines = md.splitlines()
    header = next(i for i, line in enumerate(lines) if line.startswith("| Variant |"))
    assert lines[header + 1] == "|---|---|---|---|---|---|---|"
    rows = lines[header + 2:header + 5]
    assert [r.split(" | ")[0] for r in rows] == ["| `A`", "| `B`", "| `C`"]
    assert all(r.count(" | ") == 6 for r in rows)  # the "|" inside a warning is escaped
    assert "supports needed: a \\| b" in rows[1] and "⚠️ warn" in rows[1] and "✅ pass" in rows[0]
    sha = result.manifest["variants"][0]["artifacts"][0]["sha256"]
    assert f"`variants/A/A.step` `{sha[:12]}`" in rows[0] and sha not in md
    assert "60 x 50 x 5" in rows[0] and "FreeCADCmd 1.1.3" in md and "**LLM calls:** 0" in md
    assert "1 warned" in md and "exit 0" in md


def test_strict_turns_warnings_into_exit_1(tmp_path: Path, fake: FakeVariants) -> None:
    fake.statuses = {"B": B.WARN}
    assert B.run_batch(tmp_path / "o1", session=SESSION, variants=table(tmp_path)).exit_code == 0
    strict = B.run_batch(tmp_path / "o2", session=SESSION, variants=table(tmp_path), strict=True)
    assert strict.exit_code == 1 and strict.manifest["status"] == "fail" and "(strict)" in strict.markdown


def test_a_crashing_variant_is_recorded_and_the_batch_continues(tmp_path: Path, fake: FakeVariants) -> None:
    fake.crash = "B"
    result = B.run_batch(tmp_path / "out", session=SESSION, variants=table(tmp_path))
    assert fake.calls == ["A", "B", "C"] and result.exit_code == 1
    by_id = {v["variant_id"]: v for v in result.manifest["variants"]}
    assert by_id["B"]["status"] == "error" and "rebuild failed" in by_id["B"]["error"]
    assert str(tmp_path) not in by_id["B"]["error"]  # scratch / out paths are scrubbed
    assert by_id["A"]["status"] == by_id["C"]["status"] == "pass"
    assert result.manifest["summary"]["errored"] == 1 and "💥 error" in result.markdown


def test_dfm_failure_exits_1_and_cnc_gcode_is_always_refused(tmp_path: Path, fake: FakeVariants) -> None:
    steps = tmp_path / "cad"
    write(steps / "ok.step", "x")
    write(steps / "bad.step", "y")
    fake.statuses = {"bad": B.FAIL}
    result = B.run_batch(tmp_path / "o1", step_dir=steps, process="cnc_3axis_aluminum")
    assert result.exit_code == 1 and result.manifest["summary"]["failed"] == 1
    assert result.manifest["mode"] == "step_files" and [i["name"] for i in result.manifest["inputs"]] == ["bad.step", "ok.step"]
    assert result.manifest["gcode"]["allowed"] is False and result.manifest["gcode"]["refused"] is False
    assert "thin_walls (fail)" in result.markdown and "BLOCKED" in result.markdown

    fake.statuses = {}
    refused = B.run_batch(tmp_path / "o2", step_dir=steps, process="metal_lpbf_316l", gcode=True,
                          confirm_machine_match=True)
    assert refused.exit_code == 1 and refused.manifest["summary"]["passed"] == 2
    assert refused.manifest["gcode"]["refused"] is True and refused.manifest["gcode"]["code"] == "process_gcode_refused"
    assert not list((tmp_path / "o2").rglob("*.gcode")) and "**refused**" in refused.markdown


@pytest.mark.parametrize(("kwargs", "message"), [
    ({}, "either --session"),
    ({"session": SESSION}, "go together"),
    ({"session": SESSION, "variants": "V", "step_dir": "S"}, "either --session"),
    ({"session": SESSION, "variants": "V", "process": "laser_cutter"}, "--process must be one of"),
    ({"step_dir": "S"}, "--process must be one of"),
    ({"step_dir": "S", "process": "fff"}, "B-rep DFM"),
    ({"session": SESSION, "variants": "V", "gcode": True}, "--gcode needs --i-confirm-machine-match"),
    ({"session": SESSION, "variants": "V", "printer": "cnc_3axis_aluminum"}, "is a CNC / metal process"),
    ({"session": SESSION, "variants": "V", "material": "metal_lpbf_316l"}, "is a CNC / metal process"),
    ({"session": SESSION, "variants": "V", "printer": "no_such_printer"}, "no_such_printer"),
    ({"session": SESSION, "variants": "V", "layer_height_mm": 1.0}, "--layer-height"),
    ({"session": SESSION, "variants": "V", "process": "cnc_3axis_aluminum", "pack": True}, "FFF options"),
    ({"session": SESSION, "variants": "V", "process": "cnc_3axis_aluminum", "printer": "prusa_mk4s"}, "FFF options"),
    ({"session": SESSION, "variants": "V", "axis": "z"}, "--axis"),
])
def test_bad_configuration_is_exit_2_and_builds_nothing(tmp_path: Path, fake: FakeVariants, kwargs: dict[str, Any],
                                                        message: str) -> None:
    kwargs = {k: (table(tmp_path) if v == "V" else (tmp_path if v == "S" else v)) for k, v in kwargs.items()}
    with pytest.raises(B.BatchInputError, match=message):
        B.run_batch(tmp_path / "out", **kwargs)
    assert fake.calls == [] and not (tmp_path / "out").exists()


def test_invalid_rows_and_missing_freecad_are_exit_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     fake: FakeVariants) -> None:
    with pytest.raises(B.BatchInputError, match=r"B: unknown parameter '9\.depth'.*C: 0\.length: must be greater"):
        B.run_batch(tmp_path / "out", session=SESSION,
                    variants=write(tmp_path / "bad.csv", "variant_id,0.length,9.depth\nA,10,\nB,10,3\nC,-1,\n"))
    monkeypatch.setattr("dana.plugins.freecad.engine.detect_freecadcmd", lambda **_: None)
    monkeypatch.setattr(B, "_require_freecad", REAL_REQUIRE_FREECAD)
    with pytest.raises(B.BatchInputError, match="FreeCADCmd .* was not found"):
        B.run_batch(tmp_path / "out", session=SESSION, variants=table(tmp_path))
    assert fake.calls == [] and not (tmp_path / "out").exists()


def test_out_dir_must_be_empty_or_a_previous_batch(tmp_path: Path, fake: FakeVariants) -> None:
    write(tmp_path / "out" / "precious.txt", "keep me")
    with pytest.raises(B.BatchInputError, match="not empty"):
        B.run_batch(tmp_path / "out", session=SESSION, variants=table(tmp_path))
    assert (tmp_path / "out" / "precious.txt").read_text(encoding="utf-8") == "keep me"
    B.run_batch(tmp_path / "out2", session=SESSION, variants=table(tmp_path, "A,60\nB,70\n"))
    B.run_batch(tmp_path / "out2", session=SESSION, variants=table(tmp_path, "C,90\n"))
    assert sorted(p.name for p in (tmp_path / "out2" / "variants").iterdir()) == ["C"]  # stale variants removed


# --- CLI ----------------------------------------------------------------------------------------


def test_cli_exit_codes_and_json_error(tmp_path: Path, fake: FakeVariants, capsys: pytest.CaptureFixture[str]) -> None:
    variants = str(table(tmp_path))
    assert cli.main(["batch", "--session", str(SESSION), "--variants", variants, "--out", str(tmp_path / "o")]) == 0
    assert "Result: PASS (3 pass" in capsys.readouterr().out
    fake.statuses = {"A": B.FAIL}
    assert cli.main(["batch", "--session", str(SESSION), "--variants", variants, "--out", str(tmp_path / "o"),
                     "--process", "cnc_3axis_aluminum", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["summary"]["failed"] == 1
    assert cli.main(["batch", "--session", str(SESSION), "--variants", variants, "--out", str(tmp_path / "p"),
                     "--gcode", "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["status"] == "error" and err["exit_code"] == 2 and "--i-confirm-machine-match" in err["error"]
    assert cli.main(["batch", "--step", str(write(tmp_path / "a.step", "x")), "--process", "cnc_3axis_aluminum",
                     "--out", str(tmp_path / "q"), "--gcode", "--i-confirm-machine-match"]) == 1
    assert "G-code REFUSED" in capsys.readouterr().out


# --- examples/cad_ci ---------------------------------------------------------------------------


def test_cad_ci_workflow_template_is_valid_and_runs_batch_in_docker() -> None:
    workflow = yaml.safe_load((EXAMPLES / "cad-ci-workflow.yml").read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True))  # PyYAML reads the bare key `on` as True
    assert "pull_request" in triggers and workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["cad-ci"]["steps"]
    by_name = {s["name"]: s for s in steps}
    assert workflow["env"]["IMAGE"] == "ghcr.io/tolerium/tolercad:v1.3.0" and workflow["env"]["TOLERCAD_REF"] == "v1.3.0"
    assert by_name["Pull the TolerCAD image"]["run"] == 'docker pull "$IMAGE"'
    assert not any(s.get("uses", "").startswith("docker/build-push-action") for s in steps)  # build is opt-in
    text = (EXAMPLES / "cad-ci-workflow.yml").read_text(encoding="utf-8")
    assert "#   uses: docker/build-push-action@v7" in text
    assert "#     context: https://github.com/Tolerium/tolercad.git#${{ env.TOLERCAD_REF }}" in text
    runs = "\n".join(s.get("run", "") for s in steps)
    assert "batch --session cad/plate_session.json --variants cad/variants.csv" in runs
    assert "--process fff --printer prusa_mk4s --material pla --pack --render" in runs
    assert "batch --step-dir cad/step --process cnc_3axis_aluminum --render" in runs
    # the optional PR diff step is commented out, and complete
    assert not any("diff" in s["name"] for s in steps)
    for line in ("#   if: github.event_name == 'pull_request'",
                 '#     base="${{ github.event.pull_request.base.sha }}"',
                 '#       mkdir -p "$(dirname "$old")" && git show "$base:$f" > "$old"',
                 '#         diff "$old" "$f" --process cnc_3axis_aluminum --fail-on-regression --format markdown \\',
                 "#     done < <(git diff --name-only --diff-filter=M \"$base\" HEAD -- 'cad/step/*.step' "
                 "'cad/step/*.stp')",
                 '#     if [ -f out/diff/summary.md ]; then cat out/diff/summary.md >> "$GITHUB_STEP_SUMMARY"; fi',
                 "fetch-depth: 0"):
        assert line in text, line
    assert "GITHUB_STEP_SUMMARY" in runs and "--gcode" not in runs
    upload = by_name["Upload manifests and artifacts"]
    assert upload["uses"].startswith("actions/upload-artifact@") and upload["if"] == "always()"
    assert steps[-1]["if"] == "always()" and 'test "${{ steps.variants.outputs.code }}" = "0"' in steps[-1]["run"]


def test_cad_ci_example_files_are_portable() -> None:
    session = json.loads(SESSION.read_text(encoding="utf-8"))
    text = SESSION.read_text(encoding="utf-8")
    assert session["format"] == "tolercad-call-log" and len(session["call_log"]) == 2
    assert ":\\" not in text and "/Users/" not in text and "/home/" not in text
    for path in EXAMPLES.iterdir():
        data = path.read_bytes()
        assert not data.startswith(b"\xef\xbb\xbf") and b"\r\n" not in data, path.name
        data.decode("utf-8")
