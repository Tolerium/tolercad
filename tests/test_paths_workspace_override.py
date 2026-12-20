"""DANA_WORKSPACE moves runtime dirs (agent_workspace, exports, ...) out of
the package root; package data stays put. Checked in a fresh interpreter
because dana.paths resolves its constants at import time."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_PROBE = (
    "import json, dana.paths as p; print(json.dumps({k: str(getattr(p, k)) for k in "
    "('PROJECT_ROOT', 'DANA_WORKSPACE', 'AGENT_WORKSPACE_DIR', 'LOGS_DIR', 'TOOLS_JSON')}))"
)


def _paths(workspace: str | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "DANA_WORKSPACE"}
    if workspace is not None:
        env["DANA_WORKSPACE"] = workspace
    out = subprocess.run([sys.executable, "-c", _PROBE], cwd=REPO_ROOT, env=env, capture_output=True,
                         text=True, check=True, timeout=120).stdout
    return json.loads(out.strip().splitlines()[-1])


def test_default_workspace_is_project_root() -> None:
    paths = _paths(None)
    assert paths["DANA_WORKSPACE"] == paths["PROJECT_ROOT"] == str(REPO_ROOT)


def test_override_moves_runtime_dirs_but_not_package_data(tmp_path: Path) -> None:
    paths = _paths(str(tmp_path))
    ws = tmp_path.resolve()
    assert paths["DANA_WORKSPACE"] == str(ws)
    assert paths["AGENT_WORKSPACE_DIR"] == str(ws / "agent_workspace")
    assert paths["LOGS_DIR"] == str(ws / "logs")
    assert paths["PROJECT_ROOT"] == str(REPO_ROOT)
    assert paths["TOOLS_JSON"] == str(REPO_ROOT / "dana" / "tools" / "tools.json")


def test_blank_override_is_ignored() -> None:
    assert _paths("   ")["DANA_WORKSPACE"] == str(REPO_ROOT)
