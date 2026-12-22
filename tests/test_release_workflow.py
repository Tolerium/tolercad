""".github/workflows/release.yml: a hyphenated tag (a release candidate such
as v1.3.0-rc1) is published as a GitHub pre-release and never marked
Latest; a plain v1.3.0 is a normal release that becomes Latest."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml"


def _publish_step() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = data["jobs"]["ota-release"]["steps"]
    return next(s for s in steps if str(s.get("uses", "")).startswith("softprops/action-gh-release@"))


def _evaluate(expression: str, ref_name: str) -> str:
    """The two GitHub expressions this workflow uses, evaluated for one tag."""
    body = re.fullmatch(r"\$\{\{\s*(.*?)\s*\}\}", expression)
    assert body, expression
    is_rc = "-" in ref_name
    text = body.group(1)
    if text == "contains(github.ref_name, '-')":
        return str(is_rc).lower()
    ternary = re.fullmatch(r"contains\(github\.ref_name, '-'\) && '(\w+)' \|\| '(\w+)'", text)
    assert ternary, f"unexpected expression: {text}"
    return ternary.group(1) if is_rc else ternary.group(2)


@pytest.mark.parametrize("tag, prerelease, latest", [
    ("v1.3.0-rc1", "true", "false"),
    ("v1.3.0-rc2", "true", "false"),
    ("v1.3.0", "false", "true"),
    ("v1.2.1", "false", "true"),
])
def test_release_candidates_are_prereleases_and_never_latest(tag: str, prerelease: str, latest: str) -> None:
    step = _publish_step()["with"]
    assert step["draft"] is False
    assert _evaluate(step["prerelease"], tag) == prerelease
    assert _evaluate(step["make_latest"], tag) == latest


def test_the_tag_trigger_matches_release_candidates() -> None:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = data.get("on", data.get(True))
    assert triggers["push"]["tags"] == ["v*.*.*"]  # v1.3.0-rc1 matches, so the step above must handle it
    guard = data["jobs"]["ota-release"]["steps"][0]["run"]
    assert r"^v[0-9]+\.[0-9]+\.[0-9]+" in guard  # an rc tag passes the tag guard (no $ anchor)
