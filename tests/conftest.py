"""Pytest bootstrap: keep CAMGRASPER repo root on ``sys.path``.

Tests live under ``tests/``; the ``dana`` package stays at repo root.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_root_s = str(_ROOT)
if _root_s not in sys.path:
    sys.path.insert(0, _root_s)
for _sub in ("scripts", "scripts/diagnostics"):
    _p = str(_ROOT / _sub)
    if Path(_p).is_dir() and _p not in sys.path:
        sys.path.insert(0, _p)

import dana.core.react_dispatch as _react_dispatch_module  # noqa: E402 — needs the sys.path bootstrap above first
import dana.plugins.os.file_system as _file_system_module  # noqa: E402
import dana.plugins.planning.task_board as _task_board_module  # noqa: E402
from workspace_isolation import (  # noqa: E402 — tests/ is on sys.path (rootdir conftest)
    import_path_holders,
    snapshot_real_workspace,
    workspace_changes,
    workspace_redirects,
)

# Imported up front so _isolate_workspace_dirs redirects every one of them
# before a test runs (see workspace_isolation.PATH_HOLDING_MODULES).
import_path_holders()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "asyncio: async test body (executed via asyncio.wait_for)",
    )


_REAL_WORKSPACE_BEFORE: dict[str, tuple[int, int]] = {}


def pytest_sessionstart(session: pytest.Session) -> None:
    _REAL_WORKSPACE_BEFORE.update(snapshot_real_workspace())


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Tripwire behind _isolate_workspace_dirs: the run fails if any test
    added, removed or modified a file in the real freecad_output/, exports/
    or agent_workspace/ (all gitignored, so git status would never show it).
    Catches what the redirect can't, e.g. a plugin hot-reload re-executing a
    module mid-test and restoring its real paths."""
    changes = workspace_changes(_REAL_WORKSPACE_BEFORE, snapshot_real_workspace())
    if not changes:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    lines = [f"Tests modified the real workspace ({len(changes)} change(s)):", *changes[:40]]
    if reporter is not None:
        reporter.write_sep("!", "real workspace modified", red=True)
        for line in lines:
            reporter.write_line(line)
    else:
        print("\n".join(lines), file=sys.stderr)
    session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def _isolate_workspace_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Global safety net: every loaded ``dana`` module global that points
    into the real ``freecad_output/``, ``exports/`` or ``agent_workspace/``
    (engine._OUTPUT_DIR, py_export._EXPORT_DIR, sessions.SESSIONS_DIR,
    file_system._SANDBOX_ROOT, ...) is redirected to the same layout under
    this test's ``tmp_path/workspace`` — found by sweeping the modules (see
    tests/workspace_isolation.py), so a new module-level path is covered
    without editing this file. A test that sets its own temp directory
    still wins: its value is no longer under a real root, so it's left alone.
    pytest_sessionfinish above fails the run if anything still got through.
    """
    root = tmp_path / "workspace"
    for module, attr, replacement in list(workspace_redirects(root)):
        monkeypatch.setattr(module, attr, replacement)
    # file_system's sandbox root must exist before its first resolve.
    Path(_file_system_module._SANDBOX_ROOT).mkdir(parents=True, exist_ok=True)


@pytest.fixture(autouse=True)
def _disable_context_distillation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Global safety net — THE actual fix for the tests/api/test_chat_
    attachments.py hang the TTS mock above was originally (incorrectly)
    suspected to be.

    dana.api.server._finish_turn calls dana.core.context_distiller.
    schedule_distillation after EVERY completed turn, which does
    ``asyncio.create_task(distill_turn(...))`` — genuinely fire-and-forget,
    never awaited by its caller. distill_turn itself is well-behaved in
    isolation (asyncio.to_thread + asyncio.wait_for(timeout=20s)), but
    that 20s bound is on the ASYNCIO SIDE only: the underlying blocking
    HTTP call to a local Ollama endpoint (ModelProvider(...).complete, via
    to_thread) keeps occupying its OS thread for however long THAT call
    actually takes to fail against a local Ollama daemon that doesn't
    exist in a test/CI environment — asyncio.wait_for gives up waiting,
    but cannot forcibly kill a thread already blocked in a synchronous
    call. Confirmed live: isolated the hang by replacing dana.api.server.
    _speak_reply (the TTS entry point) with a no-op — the hang PERSISTED,
    ruling TTS out; setting DANA_CONTEXT_DISTILL=0 for the same run made
    the whole file pass. Each completed turn silently leaked one
    permanently-blocked worker out of asyncio.to_thread's shared, FIXED-
    SIZE default executor; the 2nd or 3rd turn in a test file was enough
    to exhaust it, so a LATER, entirely unrelated to_thread call (FreeCAD
    subprocess execution, this file's own TTS mock, anything) queued
    forever waiting for a worker that would never free up.

    monkeypatch.setenv (not a manual os.environ write) — reverted
    automatically after each test, and distillation_enabled() re-reads
    the env var fresh on every call, so no import-order dependency here.
    """
    monkeypatch.setenv("DANA_CONTEXT_DISTILL", "0")


@pytest.fixture(autouse=True)
def _no_dotenv_reload_mid_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """Global safety net: dana.core.model_provider.ensure_dotenv_loaded
    re-reads the developer's real ``.env`` with ``override=True`` on many
    calls (by design, so hand-edits apply without a restart). Mid-test that
    silently undoes a test's own ``monkeypatch.setenv``/``delenv`` — e.g.
    test_cad_mutation_auto_injects_screenshot_and_visual_verification sets
    DANA_HEADLESS=false and a later reload put the local ``true`` back. Local
    runs failed while CI (no ``.env``) passed.

    Values ``.env`` put in os.environ at import time are left alone, so a
    local ``DANA_HEADLESS=true`` still keeps the FreeCAD GUI from launching
    during a test run. ``DANA_CLOUD_PRIMARY`` is cleared because it changes
    which provider and tool schema a turn resolves, which tests assume is
    the default local path; a test that needs it sets it itself. The same
    goes for ``DANA_CLOUD_PROVIDER``/``DANA_FREE_ONLY`` (they reorder and
    filter the fleet chain) and ``DANA_OPENROUTER_MODEL`` (it replaces the
    fleet entry's model), and ``DANA_TOOL_PROFILE`` (it swaps the CAD tool
    set; tests/core/test_rc3_tool_profile.py sets it where it matters).
    image_analysis imports ensure_dotenv_loaded by name, so it's patched too.
    """
    import dana.core.model_provider as model_provider

    monkeypatch.setattr(model_provider, "ensure_dotenv_loaded", lambda: None)
    image_analysis = sys.modules.get("dana.plugins.vision.image_analysis")
    if image_analysis is not None:
        monkeypatch.setattr(image_analysis, "ensure_dotenv_loaded", lambda: None)
    for name in ("DANA_CLOUD_PRIMARY", "DANA_CLOUD_PROVIDER", "DANA_FREE_ONLY", "DANA_OPENROUTER_MODEL", "DANA_TOOL_PROFILE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _force_auto_approve_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Global safety net: a developer's local ``.env`` setting
    ``DANA_AUTO_APPROVE=true`` (dana.api.server._default_auto_approve) would
    otherwise seed every test's /ws/chat session as auto-approved, so any
    test expecting a ``hitl_approval_required`` prompt fails locally while
    passing in CI (no ``.env`` there).

    Patches the seed function itself, not just the env var:
    dana.core.model_provider.ensure_dotenv_loaded re-reads ``.env`` with
    ``override=True`` on many calls mid-test, which would silently put a
    plain ``monkeypatch.setenv`` back to ``true``. Only patched when a test
    module already imported dana.api.server, so tests that never touch the
    server don't pay for importing it.
    """
    monkeypatch.setenv("DANA_AUTO_APPROVE", "0")
    server = sys.modules.get("dana.api.server")
    if server is not None:
        monkeypatch.setattr(server, "_default_auto_approve", lambda: False)


@pytest.fixture(autouse=True)
def _pin_linux_cad_engine_to_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Native Linux auto-selects RealFreeCADEngine whenever FreeCADCmd is
    installed (dana.platform.factory.cad_engine_choice). CI runners have no
    FreeCAD, so the suite was written against the mock there; pin it so a
    Linux machine with FreeCAD gives the same results. Windows keeps its real
    default (the live-FreeCAD tests run there), and an explicit
    DANA_CAD_ENGINE from the caller is respected. Tests of the choice itself
    delenv this."""
    if sys.platform != "win32" and not (os.environ.get("DANA_CAD_ENGINE") or "").strip():
        monkeypatch.setenv("DANA_CAD_ENGINE", "mock")


@pytest.fixture(autouse=True)
def _reset_user_skills_registry():
    """Global safety net: Autonomous Skill Acquisition's registry
    (dana.core.react_dispatch's TOOL_HANDLERS / _USER_SKILL_TOOL_IDS /
    _CAPABILITY_TOOL_IDS["user_skills"]) is process-wide, mutable, global
    state — a skill saved/loaded by ANY test (test_skill_loader.py,
    test_skills_api.py, or any future one) would otherwise leak into every
    later test in the WHOLE suite via these shared module-level dicts.
    Teardown-only: the registry is empty at process start and after any
    earlier test's own cleanup here, so there's nothing to reset going in.
    """
    yield
    rd = _react_dispatch_module
    for tool_id in list(rd._USER_SKILL_TOOL_IDS):
        rd.TOOL_HANDLERS.pop(tool_id, None)
        rd._USER_SKILL_SCHEMAS.pop(tool_id, None)
    rd._USER_SKILL_TOOL_IDS.clear()
    rd._CAPABILITY_TOOL_IDS["user_skills"] = frozenset()
    rd._LLM_TOOL_IDS = rd._CORE_TOOL_IDS.union(*rd._CAPABILITY_TOOL_IDS.values())
    rd._tool_ids_for_plugins.cache_clear()
    rd._llm_tools_schema_cached.cache_clear()


def _clear_session_state() -> None:
    rd = _react_dispatch_module
    for registry in rd._PERSISTED_SESSION_REGISTRIES.values():
        registry.clear()
    rd._OUTPUT_TRUNCATED_BY_SESSION.clear()
    _task_board_module._PLANS_BY_SESSION.clear()
    mock = sys.modules.get("dana.platform.mock")
    if mock is not None:
        for registry in mock._PERSISTED_MOCK_REGISTRIES.values():
            registry.clear()
    artifacts = sys.modules.get("dana.api.artifacts_registry")
    if artifacts is not None:
        artifacts._artifacts.clear()
    sessions = sys.modules.get("dana.api.sessions")
    if sessions is not None:
        sessions._DELETED_SESSION_IDS.clear()
    server = sys.modules.get("dana.api.server")
    if server is not None:
        # Per-connection session dicts (CadCallLog, turn queue, HITL state)
        # and the mesh download tokens.
        server._active_sessions.clear()
        server._MESH_REGISTRY.clear()


@pytest.fixture(autouse=True)
def _reset_session_state():
    """Global safety net: every per-session, process-wide registry starts
    and ends each test empty — the plan/FSM gates, object registry,
    topology DAG, assembly state, measurement/collision gates
    (react_dispatch._PERSISTED_SESSION_REGISTRIES, the same list session
    persistence saves), task boards, the mock driver's geometry, the
    artifact registry, the deleted-session ids, and the server's live sessions (each holding its
    CadCallLog and turn state). They're keyed by session_id, and most tests
    share the ambient default one, so anything left behind showed up in an
    unrelated later test (2f05ca2). Cleared before as well as after, so a
    test that fails mid-way can't seed the next one either.
    """
    _clear_session_state()
    yield
    _clear_session_state()


@pytest.fixture
def interactive_tool_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn off react_dispatch's headless tool pruning (and the screenshot
    short-circuit) for a test that checks the full interactive tool set.
    Patches is_headless only — DANA_HEADLESS itself stays set, so the
    FreeCAD GUI-launch lock in engine.py is untouched."""
    import dana.core.react_dispatch as react_dispatch

    monkeypatch.setattr(react_dispatch, "is_headless", lambda: False)
