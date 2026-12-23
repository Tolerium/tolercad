"""``.3mf`` zip timestamps with ``SOURCE_DATE_EPOCH`` set before 1980.

Python 3.14's zipfile stamps ``writestr(<name>, ...)`` entries with
``SOURCE_DATE_EPOCH`` and crashed on ``SOURCE_DATE_EPOCH=0`` ("'H' format
requires 0 <= number <= 65535"), so ``tolercad batch --pack`` failed. The
plate writer now clamps to 1980-01-01 and is otherwise byte-identical to what
``writestr`` wrote before."""

from __future__ import annotations

import time
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import trimesh

from dana.plugins.manufacturing import batch as B
from dana.plugins.manufacturing import plate_packer as K
from dana.plugins.manufacturing import profiles as P
from dana.plugins.manufacturing import slicer_backends as S

EPOCHS = ["0", "1700000000", None]  # before 1980, after 1980, unset
FROZEN = 1766000000.0  # the clock for the unset case, so two runs can be compared
SESSION = Path(__file__).resolve().parents[3] / "examples" / "cad_ci" / "plate_session.json"


def _env(monkeypatch: pytest.MonkeyPatch, epoch: str | None) -> None:
    if epoch is None:
        monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
        monkeypatch.setattr(time, "time", lambda: FROZEN)  # zipfile and plate_packer read the same clock
    else:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", epoch)


def _box_stl(path: Path, extents: tuple[float, float, float] = (40.0, 30.0, 5.0)) -> Path:
    mesh = trimesh.creation.box(extents=extents)
    mesh.apply_translation(np.asarray(extents) / 2)
    mesh.export(path)
    return path


def _plate(tmp_path: Path) -> tuple[K.Plate, P.PrinterProfile, P.MaterialProfile]:
    printer, material = P.get_printer("prusa_mk4s", tmp_path), P.get_material("pla", tmp_path)
    stl = _box_stl(tmp_path / "box.stl")
    packed = K.pack_plates([K.PlatePartSpec(str(stl), "box")], printer, material)
    return packed.plates[0], printer, material


def _stdlib_honours_epoch() -> bool:
    """True on Pythons (3.14+) whose writestr reads SOURCE_DATE_EPOCH itself."""
    import io
    import os

    old = os.environ.get("SOURCE_DATE_EPOCH")
    os.environ["SOURCE_DATE_EPOCH"] = "1700000000"
    try:
        with zipfile.ZipFile(io.BytesIO(), "w") as zf:
            zf.writestr("a", b"")
            return zf.infolist()[0].date_time == time.gmtime(1700000000)[:6]
    finally:
        if old is None:
            del os.environ["SOURCE_DATE_EPOCH"]
        else:
            os.environ["SOURCE_DATE_EPOCH"] = old


def test_zip_date_time_clamps_only_what_a_zip_cannot_store(monkeypatch: pytest.MonkeyPatch) -> None:
    for raw in ("0", "-5", "315532799", "not-a-number"):
        monkeypatch.setenv("SOURCE_DATE_EPOCH", raw)
        assert K.zip_date_time() == (1980, 1, 1, 0, 0, 0), raw
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "315532800")
    assert K.zip_date_time() == (1980, 1, 1, 0, 0, 0)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    assert K.zip_date_time() == time.gmtime(1700000000)[:6] == (2023, 11, 14, 22, 13, 20)
    _env(monkeypatch, None)
    assert K.zip_date_time() == time.localtime(FROZEN)[:6]


@pytest.mark.parametrize("epoch", EPOCHS)
def test_3mf_export_succeeds_and_is_byte_identical_across_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                 epoch: str | None) -> None:
    _env(monkeypatch, epoch)
    plate, printer, material = _plate(tmp_path)
    first = K.export_plate_3mf(plate, tmp_path / "a.3mf", printer=printer, material=material).read_bytes()
    second = K.export_plate_3mf(plate, tmp_path / "b.3mf", printer=printer, material=material).read_bytes()
    assert first == second
    expected = {"0": (1980, 1, 1, 0, 0, 0), "1700000000": (2023, 11, 14, 22, 13, 20),
                None: time.localtime(FROZEN)[:6]}[epoch]
    with zipfile.ZipFile(tmp_path / "a.3mf") as zf:
        assert zf.testzip() is None
        names = [i.filename for i in zf.infolist()]
        assert names[:3] == ["[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"]
        assert all(i.date_time == expected for i in zf.infolist())
        assert all(i.compress_type == zipfile.ZIP_DEFLATED and i.external_attr == 0o600 << 16 for i in zf.infolist())
    assert not (tmp_path / "a.3mf.part").exists()


@pytest.mark.parametrize("epoch", ["1700000000", None])
def test_3mf_bytes_match_what_writestr_wrote_before_the_fix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                            epoch: str | None) -> None:
    """Unset, or 1980 and later: the archive is byte-for-byte what plain
    ``ZipFile.writestr(<name>, data)`` produces for the same members."""
    if epoch is not None and not _stdlib_honours_epoch():
        pytest.skip("this Python's zipfile ignores SOURCE_DATE_EPOCH, so there is no old behaviour to match")
    _env(monkeypatch, epoch)
    plate, printer, material = _plate(tmp_path)
    ours = K.export_plate_3mf(plate, tmp_path / "ours.3mf", printer=printer, material=material)
    legacy = tmp_path / "legacy.3mf"
    with zipfile.ZipFile(ours) as src, zipfile.ZipFile(legacy, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            dst.writestr(info.filename, src.read(info.filename))
    assert ours.read_bytes() == legacy.read_bytes()


class PackingVariants:
    """Stands in for ``batch._run_variant`` without FreeCAD: writes a STEP and a
    real box STL, then runs the real FFF checks (readiness, plate packing and
    the .3mf export) on it."""

    def __call__(self, entry: dict[str, Any], index: int, vdir: Path, out: Path, overrides: dict[str, float],
                 step_src: Path | None, payload: Any, process: str, printer: Any, material: Any,
                 layer_height_mm: float, pack: bool, gcode: bool, *rest: Any) -> dict[str, Any]:
        length = overrides.get("0.length", 80.0)
        (vdir / f"{entry['variant_id']}.step").write_text(f"STEP {length}\n", encoding="utf-8")
        stl = _box_stl(vdir / f"{entry['variant_id']}.stl", (length, 50.0, 5.0))
        entry.update({"bbox_mm": [0.0, 0.0, 0.0, length, 50.0, 5.0], "size_mm": [length, 50.0, 5.0],
                      "volume_mm3": length * 250.0, "geometry_method": "exact_brep"})
        entry["status"] = B._fff_checks(entry, vdir, stl, printer, material, layer_height_mm, pack, gcode)
        return {"freecad_version": "1.1.3"}


@pytest.mark.parametrize("epoch", EPOCHS)
def test_batch_pack_succeeds_and_is_byte_identical_across_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                epoch: str | None) -> None:
    _env(monkeypatch, epoch)
    monkeypatch.setattr(B, "_require_freecad", lambda: "FreeCADCmd")
    monkeypatch.setattr(B, "_run_variant", PackingVariants())
    # analytical estimates and no embedded slicer config: the same result with or without a slicer installed
    monkeypatch.setattr(S, "verified_backend_for", lambda *a, **k: None)
    monkeypatch.setattr(S.PrusaSlicerBackend, "available_for", lambda self, *a, **k: False)
    variants = tmp_path / "v.csv"
    variants.write_text("variant_id,0.length\nA,60\nB,80\n", encoding="utf-8")
    runs = []
    for name in ("one", "two"):
        result = B.run_batch(tmp_path / name, session=SESSION, variants=variants, pack=True)
        assert result.exit_code == 0, result.manifest["variants"]
        assert all(v["error"] is None for v in result.manifest["variants"])
        runs.append(tmp_path / name)
    files = sorted(p.relative_to(runs[0]).as_posix() for p in runs[0].rglob("*") if p.is_file())
    assert "variants/A/A.3mf" in files and "variants/B/B.3mf" in files
    assert files == sorted(p.relative_to(runs[1]).as_posix() for p in runs[1].rglob("*") if p.is_file())
    for rel in files:
        assert (runs[0] / rel).read_bytes() == (runs[1] / rel).read_bytes(), rel
    stamp = (1980, 1, 1, 0, 0, 0) if epoch != "1700000000" else (2023, 11, 14, 22, 13, 20)
    with zipfile.ZipFile(runs[0] / "variants" / "A" / "A.3mf") as zf:
        assert {i.date_time for i in zf.infolist()} == {stamp}  # batch pins every member
