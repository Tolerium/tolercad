"""Tests for the three zero-schema-growth local reliability fixes:
1. Diameter-vs-radius countersink refusal hint.
2. Bounded minimal-mode missing-feature exit guard + UI stream reset.
3. Flat ``overrides`` coercion in ``update_cad_parameters``.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from dana.api import server as server_module
from dana.core import react_dispatch as rd
from dana.core.tool_json_repair import missing_minimal_requested_ops
from dana.core.tool_profiles import MINIMAL_TOOL_IDS
from dana.platform.mock import MockControlPlane, MockFreeCADEngine
from dana.plugins.freecad.call_log import CadCallLog
from dana.session_context import DEFAULT_SESSION_ID, set_session_id
from dana.tools.schema import ToolCall

_OFFERED_MINIMAL = frozenset(MINIMAL_TOOL_IDS)


# --------------------------------------------------------------------------
# 1. Clearer diameter-vs-radius countersink refusal
# --------------------------------------------------------------------------


@pytest.mark.parametrize("bad_radius", [3.4, 3.2])
def test_countersink_refusal_explains_radius_is_half_through_hole_diameter(
    bad_radius: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DANA_TOOL_PROFILE", "minimal")
    set_session_id(f"csink-hint-{bad_radius}")
    try:
        engine, cp = MockFreeCADEngine(), MockControlPlane()
        assert rd.dispatch_tool_call(
            ToolCall("create_freecad_box", {"name": "Flange", "length": 100, "width": 56, "height": 5}),
            engine,
            cp,
        ).ok
        res = rd.dispatch_tool_call(
            ToolCall(
                "create_freecad_feature_on_face",
                {
                    "object_name": "Flange",
                    "face": "top",
                    "shape": "circle",
                    "operation": "cut",
                    "extent": 5,
                    "radius": bad_radius,
                    "countersink_diameter": 6.4,
                    "positions": [[-15.5, -15.5], [15.5, -15.5], [-15.5, 15.5], [15.5, 15.5]],
                },
            ),
            engine,
            cp,
        )
        assert res.ok is False
        msg = res.message
        assert "countersink_diameter" in msg
        assert "> 2 x radius" in msg
        assert "hole_diameter / 2" in msg
        assert "radius=1.7" in msg
        assert "half the through-hole diameter" in msg.lower()
        assert "rather than raising countersink_diameter" in msg.lower()
    finally:
        set_session_id(DEFAULT_SESSION_ID)


def test_mock_engine_countersink_refusal_mirrors_half_diameter_hint() -> None:
    set_session_id("csink-mock-mirror")
    try:
        engine = MockFreeCADEngine()
        assert engine.create_box(100, 56, 5, name="Flange")["ok"]
        res = engine.create_feature_on_face(
            "Flange",
            "top",
            "circle",
            0,
            0,
            5,
            "cut",
            radius=3.4,
            countersink_diameter=6.4,
        )
        assert res["ok"] is False
        assert "hole_diameter / 2" in res["error"]
        assert "half the through-hole diameter" in res["error"].lower()
    finally:
        set_session_id(DEFAULT_SESSION_ID)


# --------------------------------------------------------------------------
# 2. Missing-feature guard (unit tests)
# --------------------------------------------------------------------------


def test_missing_minimal_requested_ops_detects_union_fillet_chamfer() -> None:
    prompt = (
        "Build a bracket with a back wall, boolean union all pieces together, "
        "add 2 mm fillets on the top edges and a 0.6 mm chamfer on the bottom edges."
    )
    missing = missing_minimal_requested_ops(
        prompt,
        succeeded_tools={"create_freecad_box", "create_freecad_feature_on_face"},
        succeeded_edge_ops=set(),
        offered_tools=_OFFERED_MINIMAL,
    )
    assert missing == ["boolean union", "fillet", "chamfer"]


def test_missing_minimal_requested_ops_respects_negations() -> None:
    prompt = (
        "Make a 100 x 56 x 5 mm plate with no fillets, without chamfer, "
        "and skip boolean union."
    )
    missing = missing_minimal_requested_ops(
        prompt,
        succeeded_tools={"create_freecad_box"},
        succeeded_edge_ops=set(),
        offered_tools=_OFFERED_MINIMAL,
    )
    assert missing == []


def test_missing_minimal_requested_ops_skips_parameter_edit_turn() -> None:
    prompt = "Change the hole spacing and keep the fillets and chamfer."
    missing = missing_minimal_requested_ops(
        prompt,
        succeeded_tools={"update_cad_parameters"},
        succeeded_edge_ops=set(),
        offered_tools=_OFFERED_MINIMAL,
    )
    assert missing == []


def test_missing_minimal_requested_ops_empty_when_all_completed() -> None:
    prompt = "Fuse the ribs into a single part, add a 2 mm fillet and a 0.6 mm chamfer."
    missing = missing_minimal_requested_ops(
        prompt,
        succeeded_tools={"create_freecad_box", "perform_freecad_boolean", "perform_freecad_edge_operation"},
        succeeded_edge_ops={"fillet", "chamfer"},
        offered_tools=_OFFERED_MINIMAL,
        succeeded_boolean_ops={"union"},
    )
    assert missing == []


def test_missing_minimal_requested_ops_distinguishes_cut_from_union() -> None:
    prompt = "Fuse the wall to the base plate with a union."
    missing = missing_minimal_requested_ops(
        prompt,
        succeeded_tools={"create_freecad_box", "perform_freecad_boolean"},
        succeeded_edge_ops=set(),
        offered_tools=_OFFERED_MINIMAL,
        succeeded_boolean_ops={"cut"},
    )
    assert missing == ["boolean union"]


def test_missing_minimal_requested_ops_ignores_unoffered_tools() -> None:
    prompt = "Fuse the wall and add 2 mm fillets and a 0.6 mm chamfer."
    # Neither boolean nor edge-op tool is offered -> nothing reported missing.
    missing = missing_minimal_requested_ops(
        prompt,
        succeeded_tools={"create_freecad_box"},
        succeeded_edge_ops=set(),
        offered_tools={"create_freecad_box", "create_freecad_feature_on_face"},
    )
    assert missing == []


# --------------------------------------------------------------------------
# 2b. Missing-feature guard (WebSocket _run_react_loop integration)
# --------------------------------------------------------------------------


class _ScriptedStreamProvider:
    def __init__(self, turns: list[list[ToolCall] | str]) -> None:
        self._turns = list(turns)
        self.seen_messages: list[list[dict[str, Any]]] = []

    def complete_with_tool_calls(
        self, messages: Any, *, tools: Any, provider: Any = None, **kwargs: Any
    ) -> dict[str, Any]:
        self.seen_messages.append(list(messages))
        turn = self._turns.pop(0) if self._turns else "Done."
        on_delta = kwargs.get("on_delta")
        if isinstance(turn, str):
            if on_delta is not None:
                for i in range(0, len(turn), 40):
                    on_delta(turn[i : i + 40])
            return {"content": turn, "tool_calls": [], "provider": "test"}
        return {"content": "", "tool_calls": turn, "provider": "test"}


def _setup_ws_env(
    monkeypatch: pytest.MonkeyPatch,
    provider: _ScriptedStreamProvider,
    *,
    profile: str = "minimal",
) -> TestClient:
    from dana.platform import factory

    monkeypatch.setenv("DANA_TOOL_PROFILE", profile)
    monkeypatch.setenv("DANA_OS_DRY_RUN", "1")
    monkeypatch.setattr(server_module, "get_cad_engine", lambda: MockFreeCADEngine())
    monkeypatch.setattr(server_module, "get_control_plane", lambda: MockControlPlane())
    monkeypatch.setattr(factory, "get_cad_engine", lambda: MockFreeCADEngine())
    monkeypatch.setattr(server_module, "_default_auto_approve", lambda: True)
    monkeypatch.setattr(rd, "ModelProvider", lambda **_k: provider)
    return TestClient(server_module.app)


def _drive_chat(client: TestClient, prompt: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with client.websocket_connect("/ws/chat") as ws:
        ws.receive_json()  # ready
        ws.send_json({"type": "update_context", "active_plugins": ["freecad"]})
        ws.send_json({"text": prompt})
        for _ in range(200):
            msg = ws.receive_json()
            events.append(msg)
            if msg.get("type") == "assistant_message":
                break
    return events


def test_minimal_missing_feature_guard_nudges_resets_stream_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    premature = "The part is complete and ready for export with all requested features built."
    provider = _ScriptedStreamProvider(
        [
            [ToolCall("create_freecad_box", {"name": "Plate", "length": 60, "width": 40, "height": 10})],
            premature,
            [ToolCall("perform_freecad_edge_operation", {"operation": "fillet", "target_object": "Plate", "value": 2})],
            "Applied the 2 mm fillet. The part is complete.",
        ]
    )
    client = _setup_ws_env(monkeypatch, provider, profile="minimal")
    events = _drive_chat(client, "Make a 60 x 40 x 10 mm plate with a 2 mm fillet on its edges.")

    dispatched = [e["tool_name"] for e in events if e.get("type") == "tool_dispatch_start"]
    assert dispatched == ["create_freecad_box", "perform_freecad_edge_operation"]
    assert any(
        m.get("role") == "user" and "fillet" in str(m.get("content") or "").lower()
        for m in provider.seen_messages[2]
    )
    # Premature streamed text (> 64 chars) was discarded via assistant_delta_reset.
    assert any(e.get("type") == "assistant_delta_reset" for e in events)
    final_msgs = [e for e in events if e.get("type") == "assistant_message"]
    assert len(final_msgs) == 1
    assert final_msgs[0]["content"] == "Applied the 2 mm fillet. The part is complete."


def test_minimal_missing_feature_guard_is_bounded_at_one_nudge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    premature = "The part is complete and ready for export with all requested features built."
    provider = _ScriptedStreamProvider(
        [
            [ToolCall("create_freecad_box", {"name": "Plate", "length": 60, "width": 40, "height": 10})],
            premature,  # nudged once
            premature,  # accepted on second attempt (cap = 1)
        ]
    )
    client = _setup_ws_env(monkeypatch, provider, profile="minimal")
    events = _drive_chat(client, "Make a 60 x 40 x 10 mm plate with a 2 mm fillet.")

    assert len(provider.seen_messages) == 3
    final_msgs = [e for e in events if e.get("type") == "assistant_message"]
    assert len(final_msgs) == 1
    assert final_msgs[0]["content"] == premature


def test_full_profile_does_not_trigger_minimal_missing_feature_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _ScriptedStreamProvider(
        [
            [
                ToolCall(
                    "create_plan",
                    {
                        "objective": "Make plate",
                        "tasks": [{"description": "Make plate", "expected_tools": ["create_freecad_box"]}],
                    },
                )
            ],
            [ToolCall("create_freecad_box", {"name": "Plate", "length": 60, "width": 40, "height": 10})],
            "The part is complete.",
        ]
    )
    client = _setup_ws_env(monkeypatch, provider, profile="full")
    events = _drive_chat(client, "Make a 60 x 40 x 10 mm plate with a 2 mm fillet.")

    # No extra nudge turn: 3 calls total (plan, box, final reply).
    assert len(provider.seen_messages) == 3
    final_msgs = [e for e in events if e.get("type") == "assistant_message"]
    assert len(final_msgs) == 1
    assert final_msgs[0]["content"] == "The part is complete."


# --------------------------------------------------------------------------
# 3. Flat `overrides` coercion in `update_cad_parameters`
# --------------------------------------------------------------------------


def _pattern_session() -> dict[str, Any]:
    log = CadCallLog()
    log.record(
        "create_freecad_box",
        {"name": "Flange", "length": 100, "width": 56, "height": 5},
        ok=True,
        result={"ok": True, "name": "Flange", "type": "Part::Box", "bounding_box": [0, 0, 0, 100, 56, 5]},
    )
    log.record(
        "create_freecad_feature_on_face",
        {
            "object_name": "Flange",
            "face": "top",
            "shape": "circle",
            "operation": "cut",
            "extent": 5,
            "radius": 1.7,
            "countersink_diameter": 6.4,
            "positions": [[-15.5, -15.5], [15.5, -15.5], [-15.5, 15.5], [15.5, 15.5]],
        },
        ok=True,
        result={"ok": True, "name": "Feature", "type": "Part::Cut", "bounding_box": [0, 0, 0, 100, 56, 5]},
    )
    return {"call_log": log}


def test_flat_overrides_coercion_matches_nested_overrides() -> None:
    session = _pattern_session()
    flat_resolved, flat_err = server_module._resolve_parameter_overrides(
        session, {"1.spacing_u": 34, "1.spacing_v": 34}
    )
    nested_resolved, nested_err = server_module._resolve_parameter_overrides(
        session, {"overrides": {"1.spacing_u": 34, "1.spacing_v": 34}}
    )
    assert flat_err is None and nested_err is None
    assert flat_resolved == nested_resolved == {"1.spacing_u": 34, "1.spacing_v": 34}


def test_flat_invalid_parameter_id_returns_unknown_parameter_error() -> None:
    session = _pattern_session()
    resolved, err = server_module._resolve_parameter_overrides(session, {"0,5.radius": 34})
    assert resolved == {}
    assert err is not None
    assert "unknown parameter '0,5.radius'" in err
    assert "editable:" in err.lower()
    assert 'overrides={"<id or label>": <number>}' not in err


def test_empty_or_non_dotted_args_keep_missing_overrides_refusal() -> None:
    session = _pattern_session()
    for bad_args in ({}, {"foo": 1}, {"overrides": {}}):
        resolved, err = server_module._resolve_parameter_overrides(session, bad_args)
        assert resolved == {}
        assert err is not None
        assert 'overrides={"<id or label>": <number>}' in err


def test_existing_nested_overrides_is_not_overwritten_by_sibling_keys() -> None:
    session = _pattern_session()
    resolved, err = server_module._resolve_parameter_overrides(
        session, {"overrides": {"0.length": 120}, "0.width": 99}
    )
    assert err is None
    assert resolved == {"0.length": 120}


# --------------------------------------------------------------------------
# 4. Diameter-vs-radius guidance in MINIMAL_CAD_PROMPT & CAD state summary
# --------------------------------------------------------------------------


def test_minimal_cad_prompt_explicitly_states_radius_equals_half_diameter() -> None:
    from dana.core.tool_profiles import MINIMAL_CAD_PROMPT

    assert "radius = diameter / 2" in MINIMAL_CAD_PROMPT
    assert "radius=5" in MINIMAL_CAD_PROMPT
    assert "radius=11.25" in MINIMAL_CAD_PROMPT
    assert "Never pass a diameter as radius" in MINIMAL_CAD_PROMPT


def test_cad_state_block_annotates_radius_with_equivalent_diameter_only() -> None:
    from dana.plugins.freecad.rebuild import parameter_table

    log = CadCallLog()
    log.record(
        "create_freecad_box",
        {"name": "Plate", "length": 100, "width": 56, "height": 5},
        ok=True,
        result={
            "ok": True,
            "name": "Plate",
            "type": "Part::Box",
            "dimensions": {"length": 100, "width": 56, "height": 5},
            "bounding_box": [0, 0, 0, 100, 56, 5],
        },
    )
    log.record(
        "create_freecad_feature_on_face",
        {
            "object_name": "Plate",
            "face": "top",
            "shape": "circle",
            "operation": "cut",
            "extent": 5,
            "radius": 11.25,
            "u": 0,
            "v": 0,
            "name": "PilotBore",
        },
        ok=True,
        result={"ok": True, "name": "PilotBore", "type": "Part::Cut", "bounding_box": [0, 0, 0, 100, 56, 5]},
    )
    log.record(
        "create_freecad_feature_on_face",
        {
            "object_name": "PilotBore",
            "face": "top",
            "shape": "circle",
            "operation": "cut",
            "extent": 5,
            "radius": 10,
            "positions": [[-15.5, -15.5], [15.5, -15.5], [-15.5, 15.5], [15.5, 15.5]],
            "name": "MountHoles",
        },
        ok=True,
        result={"ok": True, "name": "MountHoles", "type": "Part::Cut", "bounding_box": [0, 0, 0, 100, 56, 5]},
    )

    block = server_module._cad_state_block({"session_id": "radius-dia-test", "call_log": log})
    assert ".radius=diameter/2" in block
    assert "radius=11.25 (diameter 22.5)" in block
    assert "radius=10 (diameter 20)" in block
    # Non-radius parameters must NOT carry diameter annotations.
    assert "length=100 width=56 height=5" in block
    assert "extent=5" in block
    assert "spacing_u=31 spacing_v=31" in block
    assert "extent=5 (diameter" not in block
    assert "length=100 (diameter" not in block
    assert "spacing_u=31 (diameter" not in block

    # Underlying parameter_table() JSON schema remains raw numeric radius values.
    params = {p["id"]: p for p in parameter_table(log.records, server_module._REBUILD_GEOMETRY_TOOLS)["params"]}
    assert params["1.radius"]["value"] == 11.25
    assert params["2.radius"]["value"] == 10.0
    assert set(params["1.radius"]) == {"id", "label", "value", "baseline", "unit", "min", "modified"}
    assert "diameter" not in params["1.radius"]
