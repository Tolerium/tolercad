"""REAL OrcaSlicer binary smoke test (not a contract test).

Runs only when an OrcaSlicer install is found (``DANA_ORCA_PATH``, PATH or
the standard install folders) together with its bundled profiles; otherwise
it is skipped and nothing about OrcaSlicer is claimed as live-verified. On
Windows it also needs ``DANA_ORCA_LIVE=1``, since orca-slicer.exe is the GUI
application."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import trimesh

from dana.plugins.manufacturing import plate_packer
from dana.plugins.manufacturing import slicer_backends as S

EXE = S.find_orcaslicer()
pytestmark = [
    pytest.mark.skipif(EXE is None or S.orca_profiles_root(EXE) is None,
                       reason="OrcaSlicer (with its resources/profiles) is not installed"),
    pytest.mark.skipif(sys.platform == "win32" and os.environ.get("DANA_ORCA_LIVE") != "1",
                       reason="set DANA_ORCA_LIVE=1 to run the OrcaSlicer GUI binary headlessly on Windows"),
]


@pytest.mark.parametrize("printer_id", ["bambu_p1s_x1c", "voron_2_4_300"])
def test_real_orca_slice_is_machine_verified(tmp_path: Path, printer_id: str) -> None:
    model = tmp_path / "box.stl"
    mesh = trimesh.creation.box(extents=(30, 20, 5))
    mesh.apply_translation([15, 10, 2.5])
    mesh.export(model)
    result = plate_packer.export_gcode(model, tmp_path / f"{printer_id}.gcode", printer_profile_id=printer_id,
                                       material_id="pla", layer_height_mm=0.2, confirm_machine_match=True,
                                       slicer_backend="orcaslicer")
    assert result["ok"], result
    assert result["backend_name"] == "orcaslicer" and result["estimate_source"] == "slicer_verified"
    assert result["print_time_s"] and result["filament_g"] and result["layers"] >= 1
