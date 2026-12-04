"""Tests for deterministic inline-arithmetic JSON repair and bounded
malformed-tool-call recovery."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dana.api import server as server_module
from dana.core import openai_tool_bridge as bridge
from dana.core import react_dispatch as rd
from dana.core.tool_json_repair import (
    MAX_AST_DEPTH,
    MAX_EXPR_LENGTH,
    loads_json_with_arithmetic_repair,
    looks_like_unparsed_tool_call,
    repair_json_inline_arithmetic,
)
from dana.platform.mock import MockControlPlane, MockFreeCADEngine
from dana.tools.schema import ToolCall, openai_tool_calls_to_ir

# Verbatim malformed reply recorded from local qwen2.5-coder:14b on Turn 1 of
# the NEMA-17 motor bracket stress test.
_VERBATIM_14B_PAYLOAD = (
    '{"name": "create_freecad_feature_on_face", "arguments": '
    '{"countersink_diameter":6.4,"extent":5,"face":"top","object_name":"Feature",'
    '"operation":"cut","positions":[[40-15.5,24-15.5],[40+15.5,24-15.5],'
    '[40-15.5,24+15.5],[40+15.5,24+15.5]],"radius":3.4,"shape":"circle"}}'
)


# --------------------------------------------------------------------------
# Verbatim 14B payload & bridge recovery
# --------------------------------------------------------------------------


def test_verbatim_14b_nema17_payload_recovers_exact_positions() -> None:
    calls = bridge._fallback_tool_calls_from_content(_VERBATIM_14B_PAYLOAD)
    assert len(calls) == 1
    assert calls[0]["type"] == "function"
    fn = calls[0]["function"]
    assert fn["name"] == "create_freecad_feature_on_face"
    args = fn["arguments"]
    assert args["object_name"] == "Feature"
    assert args["face"] == "top"
    assert args["operation"] == "cut"
    assert args["radius"] == 3.4
    assert args["countersink_diameter"] == 6.4
    assert args["positions"] == [[24.5, 8.5], [55.5, 8.5], [24.5, 39.5], [55.5, 39.5]]


def test_fallback_unwraps_tool_call_tags_fences_and_prose() -> None:
    single_tag = f"<tool_call>\n{_VERBATIM_14B_PAYLOAD}\n</tool_call>"
    calls = bridge._fallback_tool_calls_from_content(single_tag)
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "create_freecad_feature_on_face"
    assert calls[0]["function"]["arguments"]["positions"] == [
        [24.5, 8.5],
        [55.5, 8.5],
        [24.5, 39.5],
        [55.5, 39.5],
    ]

    multi_tags = (
        '<TOOL_CALL>{"name": "create_freecad_box", "arguments": {"length": 50*2, "width": 56, "height": 5}}</TOOL_CALL>\n'
        '<tool_call>{"name": "delete_freecad_object", "arguments": {"object_name": "plate_100-56"}}</tool_call>'
    )
    multi = bridge._fallback_tool_calls_from_content(multi_tags)
    assert [c["function"]["name"] for c in multi] == ["create_freecad_box", "delete_freecad_object"]
    assert multi[0]["function"]["arguments"]["length"] == 100
    assert multi[1]["function"]["arguments"]["object_name"] == "plate_100-56"

    fenced = f"```json\n{_VERBATIM_14B_PAYLOAD}\n```"
    fenced_calls = bridge._fallback_tool_calls_from_content(fenced)
    assert len(fenced_calls) == 1
    assert fenced_calls[0]["function"]["arguments"]["positions"][0] == [24.5, 8.5]

    prose = f"Cutting the four M3 countersunk holes next:\n{_VERBATIM_14B_PAYLOAD}\nDone."
    prose_calls = bridge._fallback_tool_calls_from_content(prose)
    assert len(prose_calls) == 1
    assert prose_calls[0]["function"]["arguments"]["positions"][3] == [55.5, 39.5]


# --------------------------------------------------------------------------
# Arithmetic evaluation, formatting & string preservation
# --------------------------------------------------------------------------


def test_arithmetic_operators_parens_unary_ieee_and_preserved_literals() -> None:
    raw = (
        '{"add": 10 + 5, "sub": 40 - 15.5, "mul": 3.5 * 4, "div_int": 100 / 2, '
        '"nested": (100 - 31) / 2, "unary_minus": -15.5 + 40, "unary_plus": +12.5, '
        '"neg_list": [-15.5, -15.5], "sci": 1e-3, "ieee": 0.1 + 0.2}'
    )
    parsed = loads_json_with_arithmetic_repair(raw)
    assert parsed == {
        "add": 15,
        "sub": 24.5,
        "mul": 14,
        "div_int": 50,
        "nested": 34.5,
        "unary_minus": 24.5,
        "unary_plus": 12.5,
        "neg_list": [-15.5, -15.5],
        "sci": 1e-3,
        "ieee": 0.3,
    }
    assert isinstance(parsed["div_int"], int)
    assert isinstance(parsed["mul"], int)


def test_standalone_json_numbers_and_strings_are_verbatim() -> None:
    text = (
        '{"object_name": "plate_100-56", "note": "40-15.5", '
        '"escaped": "quote \\"40-15.5\\" slash \\\\ 100/2", '
        '"plain": [40, -15.5, 3.4, 1e-3, -2.5E+2]}'
    )
    assert repair_json_inline_arithmetic(text) == text
    parsed = loads_json_with_arithmetic_repair(text)
    assert parsed["object_name"] == "plate_100-56"
    assert parsed["note"] == "40-15.5"
    assert parsed["escaped"] == 'quote "40-15.5" slash \\ 100/2'
    assert parsed["plain"] == [40, -15.5, 3.4, 1e-3, -250.0]


# --------------------------------------------------------------------------
# Adversarial / disallowed / out-of-bounds spans
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_expr",
    [
        "2**100000",
        "10//3",
        "10%3",
        "1/0",
        "10 / (5 - 5)",
        "__import__('os').system('echo nope')",
        "math.sqrt(4)",
        "x + 1",
        "(" * (MAX_AST_DEPTH + 2) + "1+2" + ")" * (MAX_AST_DEPTH + 2),
        "+".join(["1"] * 40),  # exceeds MAX_AST_NODES (32)
        "1+" + "1+" * (MAX_EXPR_LENGTH // 2) + "1",  # exceeds MAX_EXPR_LENGTH (128)
        "1+(1+(1+(1+(1+(1+(1+(1+1)))))))",  # AST depth > MAX_AST_DEPTH (8)
    ],
)
def test_adversarial_or_invalid_expressions_never_execute_and_stay_rejected(bad_expr: str) -> None:
    payload = f'{{"name": "create_freecad_box", "arguments": {{"length": {bad_expr}}}}}'
    # Must never raise or evaluate the bad expression.
    repaired = repair_json_inline_arithmetic(payload)
    assert bad_expr in repaired
    with pytest.raises(json.JSONDecodeError):
        loads_json_with_arithmetic_repair(payload)
    assert bridge._fallback_tool_calls_from_content(payload) == []


# --------------------------------------------------------------------------
# openai_tool_calls_to_ir stringified arguments repair
# --------------------------------------------------------------------------


def test_openai_tool_calls_to_ir_repairs_stringified_arguments() -> None:
    raw_calls = [
        {
            "type": "function",
            "function": {
                "name": "create_freecad_feature_on_face",
                "arguments": '{"positions": [[40-15.5, 24-15.5]], "extent": 10/2, "object_name": "plate_100-56"}',
            },
        },
        {
            "type": "function",
            "function": {
                "name": "create_freecad_box",
                "arguments": '{"length": math.sqrt(4)}',
            },
        },
    ]
    ir_calls = openai_tool_calls_to_ir(raw_calls)
    assert len(ir_calls) == 2
    assert ir_calls[0].tool_id == "create_freecad_feature_on_face"
    assert ir_calls[0].arguments == {
        "positions": [[24.5, 8.5]],
        "extent": 5,
        "object_name": "plate_100-56",
    }
    assert ir_calls[1].tool_id == "create_freecad_box"
    assert ir_calls[1].arguments == {}


# --------------------------------------------------------------------------
# looks_like_unparsed_tool_call classifier
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sample",
    [
        '{"name": "create_freecad_feature_on_face", "arguments": {"radius": math.sqrt(4)}}',
        '[{"function": {"name": "create_freecad_box", "arguments": {"length": x}}}]',
        '```json\n{"name": "create_freecad_box", "arguments": {"length": 1/0}}\n```',
        "<tool_call>{\"name\": \"create_freecad_box\", \"arguments\": {bad}}</tool_call>",
        "Here is the next step:\n<TOOL_CALL>{bad}</TOOL_CALL>",
    ],
)
def test_looks_like_unparsed_tool_call_true(sample: str) -> None:
    assert looks_like_unparsed_tool_call(sample) is True


@pytest.mark.parametrize(
    "prose",
    [
        "",
        None,
        "Part is complete.",
        "I created the 100 x 56 x 5 mm flange with four M3 countersunk holes.",
        'To change the bolt spacing, update {"0.length": 120}.',
        "The function name is listed in the documentation.",
    ],
)
def test_looks_like_unparsed_tool_call_false_on_prose(prose: str | None) -> None:
    assert looks_like_unparsed_tool_call(prose) is False


# --------------------------------------------------------------------------
# _run_react_loop integration tests (in-process FastAPI TestClient)
# --------------------------------------------------------------------------


class _ScriptedStreamProvider:
    """Replays scripted ToolCall lists or raw text strings, streaming text
    through ``on_delta`` so UI delta-reset behavior is verified too."""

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
                # Emit in chunks past _DeltaStreamer's 64-char batch threshold.
                for i in range(0, len(turn), 40):
                    on_delta(turn[i : i + 40])
            return {"content": turn, "tool_calls": [], "provider": "test"}
        return {"content": "", "tool_calls": turn, "provider": "test"}


def _setup_minimal_ws_env(monkeypatch: pytest.MonkeyPatch, provider: _ScriptedStreamProvider) -> TestClient:
    from dana.platform import factory

    monkeypatch.setenv("DANA_TOOL_PROFILE", "minimal")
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


def test_react_loop_retries_malformed_tool_call_even_after_cad_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unparseable = '{"name": "create_freecad_feature_on_face", "arguments": {"radius": math.sqrt(4)}}'
    provider = _ScriptedStreamProvider(
        [
            [ToolCall("create_freecad_box", {"name": "Flange", "length": 100, "width": 56, "height": 5})],
            unparseable,
            [
                ToolCall(
                    "create_freecad_feature_on_face",
                    {
                        "object_name": "Flange",
                        "face": "top",
                        "shape": "circle",
                        "operation": "cut",
                        "radius": 2.0,
                        "extent": 5,
                        "positions": [[24.5, 8.5]],
                    },
                )
            ],
            "Built the flange with the cut hole.",
        ]
    )
    client = _setup_minimal_ws_env(monkeypatch, provider)
    events = _drive_chat(client, "Make a 100 x 56 x 5 mm flange with a through hole.")

    dispatched = [e["tool_name"] for e in events if e.get("type") == "tool_dispatch_start"]
    assert dispatched == ["create_freecad_box", "create_freecad_feature_on_face"]
    # The retry nudge was injected after the unparseable call despite prior CAD progress.
    assert any(
        m.get("role") == "user" and "plain numeric literals" in str(m.get("content") or "")
        for m in provider.seen_messages[2]
    )
    # Streamed raw JSON chunks were discarded before the next step.
    assert any(e.get("type") == "assistant_delta_reset" for e in events)
    final_msgs = [e for e in events if e.get("type") == "assistant_message"]
    assert len(final_msgs) == 1
    assert final_msgs[0]["content"] == "Built the flange with the cut hole."


def test_react_loop_exhausting_malformed_retries_does_not_leak_raw_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unparseable = '{"name": "create_freecad_feature_on_face", "arguments": {"radius": math.sqrt(4)}}'
    provider = _ScriptedStreamProvider(
        [
            [ToolCall("create_freecad_box", {"name": "Flange", "length": 100, "width": 56, "height": 5})],
            unparseable,  # attempt 1 -> retry 1
            unparseable,  # attempt 2 -> retry 2
            unparseable,  # attempt 3 -> exhausted
        ]
    )
    client = _setup_minimal_ws_env(monkeypatch, provider)
    events = _drive_chat(client, "Make a 100 x 56 x 5 mm flange with a through hole.")

    # 1 box call + 3 malformed attempts = 4 LLM calls total.
    assert len(provider.seen_messages) == 4
    final_msgs = [e for e in events if e.get("type") == "assistant_message"]
    assert len(final_msgs) == 1
    reply = final_msgs[0]["content"]
    assert "math.sqrt" not in reply
    assert '"arguments"' not in reply
    assert "valid tool call" in reply.lower()
    assert any(e.get("type") == "assistant_delta_reset" for e in events)
