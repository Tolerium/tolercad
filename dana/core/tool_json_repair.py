"""Deterministic inline-arithmetic JSON repair for local LLM tool calls.

Local models (confirmed live on ``qwen2.5-coder:14b``) occasionally emit
arithmetic expressions directly inside JSON numeric fields, e.g.
``"positions": [[40-15.5, 24-15.5], ...]``. That breaks strict JSON decoding
in Ollama and ``_fallback_tool_calls_from_content``, silently turning a tool
call into raw text.

This module repairs only value-position numeric arithmetic expressions outside
double-quoted JSON strings using a strictly bounded AST evaluator (no names,
calls, attributes, exponentiation, floor division, or modulo). Any span that
fails validation is left untouched; callers never receive arbitrary execution
or unexpected exceptions.
"""

from __future__ import annotations

import ast
import json
import math
import re
from typing import Any

MAX_EXPR_LENGTH = 128
MAX_AST_NODES = 32
MAX_AST_DEPTH = 8

_EXPR_CHARS = frozenset("0123456789.+-*/() \t")
_LEFT_DELIMITERS = frozenset(":,[")
_RIGHT_DELIMITERS = frozenset(",]}")
_WHITESPACE = frozenset(" \t\r\n")
_PLAIN_JSON_NUMBER_RE = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$")


class _EvalRejected(Exception):
    """Internal signal that a candidate expression failed strict validation."""


def _within_paren_depth(expr: str) -> bool:
    depth = 0
    for ch in expr:
        if ch == "(":
            depth += 1
            if depth > MAX_AST_DEPTH:
                return False
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _eval_ast_node(node: ast.AST, depth: int) -> int | float:
    if depth > MAX_AST_DEPTH:
        raise _EvalRejected()
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body, depth + 1)
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _EvalRejected()
        return value
    if isinstance(node, ast.UnaryOp):
        operand = _eval_ast_node(node.operand, depth + 1)
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        raise _EvalRejected()
    if isinstance(node, ast.BinOp):
        left = _eval_ast_node(node.left, depth + 1)
        right = _eval_ast_node(node.right, depth + 1)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise _EvalRejected()
            return left / right
        raise _EvalRejected()
    raise _EvalRejected()


def _format_number(value: int | float) -> str | None:
    try:
        as_float = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(as_float):
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    rounded = round(as_float, 9)
    if not math.isfinite(rounded):
        return None
    if rounded.is_integer():
        return str(int(rounded))
    return repr(rounded)


def _evaluate_arithmetic_span(expr: str) -> str | None:
    if not expr or len(expr) > MAX_EXPR_LENGTH:
        return None
    if _PLAIN_JSON_NUMBER_RE.fullmatch(expr):
        return None
    if not any(ch.isdigit() for ch in expr):
        return None
    if not _within_paren_depth(expr):
        return None
    try:
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    if sum(1 for _ in ast.walk(tree)) > MAX_AST_NODES:
        return None
    try:
        value = _eval_ast_node(tree, 0)
    except (_EvalRejected, ZeroDivisionError, OverflowError, RecursionError):
        return None
    return _format_number(value)


def repair_json_inline_arithmetic(text: str) -> str:
    """Return ``text`` with value-position inline numeric arithmetic evaluated.

    Double-quoted JSON strings (including escaped ``\\"`` and ``\\\\``) are
    copied verbatim. Valid standalone JSON numbers (including negative numbers
    and scientific notation like ``1e-3``) and any malformed/disallowed spans
    are left untouched. Never raises.
    """
    if not text:
        return text

    out: list[str] = []
    n = len(text)
    i = 0
    prev_sig = ""

    while i < n:
        ch = text[i]

        if ch == '"':
            start = i
            i += 1
            while i < n:
                cur = text[i]
                if cur == "\\":
                    i += 2
                    continue
                i += 1
                if cur == '"':
                    break
            out.append(text[start:i])
            prev_sig = '"'
            continue

        if ch in _WHITESPACE:
            out.append(ch)
            i += 1
            continue

        if prev_sig in _LEFT_DELIMITERS and ch in _EXPR_CHARS:
            j = i
            while j < n and text[j] in _EXPR_CHARS:
                j += 1
            k = j
            while k < n and text[k] in _WHITESPACE:
                k += 1
            candidate = text[i:j]
            expr = candidate.rstrip(" \t")
            trailing = candidate[len(expr) :]
            if k < n and text[k] in _RIGHT_DELIMITERS:
                evaluated = _evaluate_arithmetic_span(expr)
                if evaluated is not None:
                    out.append(evaluated)
                    out.append(trailing)
                    prev_sig = evaluated[-1]
                    i = j
                    continue
            out.append(candidate)
            if expr:
                prev_sig = expr[-1]
            i = j
            continue

        out.append(ch)
        prev_sig = ch
        i += 1

    return "".join(out)


def loads_json_with_arithmetic_repair(text: str) -> Any:
    """``json.loads`` with a single inline-arithmetic repair fallback."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        repaired = repair_json_inline_arithmetic(text)
        if repaired == text:
            raise
        return json.loads(repaired)


def looks_like_unparsed_tool_call(content: str | None) -> bool:
    """True when ``content`` looks like a raw, unparsed tool-call payload
    rather than conversational prose."""
    if not content:
        return False
    text = content.strip()
    if not text:
        return False
    if "<tool_call>" in text.lower():
        return True
    if text.startswith(("{", "[", "```")) and '"name"' in text and (
        '"arguments"' in text or '"function"' in text
    ):
        return True
    return False


__all__ = (
    "MAX_AST_DEPTH",
    "MAX_AST_NODES",
    "MAX_EXPR_LENGTH",
    "loads_json_with_arithmetic_repair",
    "looks_like_unparsed_tool_call",
    "repair_json_inline_arithmetic",
)
