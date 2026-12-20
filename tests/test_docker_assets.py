"""Static sanity checks for the headless Docker image and its CI workflow:
Dockerfile, .dockerignore, .github/workflows/docker_headless_ci.yml, and the
packaging bits a non-editable `pip install .[headless]` depends on."""

from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = REPO_ROOT / "Dockerfile"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "docker_headless_ci.yml"
PYPROJECT = REPO_ROOT / "pyproject.toml"

_SECRET_PATTERNS = [
    r"ghp_[A-Za-z0-9]{20,}",
    r"github_pat_[A-Za-z0-9_]{20,}",
    r"AKIA[0-9A-Z]{16}",
    r"sk-[A-Za-z0-9]{20,}",
    r"hf_[A-Za-z0-9]{20,}",
    r"(?i)(api[_-]?key|token|password|secret)\s*[=:]\s*['\"]?[A-Za-z0-9/+_-]{8,}",
]


def _text(path: Path) -> str:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"{path.name} has a UTF-8 BOM"
    return raw.decode("utf-8")


# --- .dockerignore evaluation (Docker semantics: last matching rule wins) --------


def _rule_regex(pattern: str) -> re.Pattern[str]:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"(?:/.*)?\Z")  # a matched directory excludes its contents


def _dockerignore_rules() -> list[tuple[bool, re.Pattern[str]]]:
    rules = []
    for line in _text(DOCKERIGNORE).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        pattern = line[1:] if negate else line
        rules.append((negate, _rule_regex(pattern.strip("/"))))
    return rules


def _in_context(rel: str, rules: list[tuple[bool, re.Pattern[str]]]) -> bool:
    included = True
    for negate, regex in rules:
        if regex.match(rel):
            included = negate
    return included


@pytest.mark.parametrize(
    "rel",
    [".env", ".env.example", "frontend/.env", "dana/.env.local", ".git/config", ".venv/Scripts/python.exe",
     "exports/part.step", "agent_workspace/printer_profiles/x.json", "website/index.html",
     "dana/__pycache__/doctor.cpython-312.pyc", "dana/settings.json", "dana/memory/memory.db",
     "dana_memory.enc", "tests/test_doctor.py", "settings.json", "dana/prompts/system.txt"],
)
def test_dockerignore_excludes(rel: str) -> None:
    assert not _in_context(rel, _dockerignore_rules()), f"{rel} would be sent to the Docker build"


@pytest.mark.parametrize(
    "rel",
    ["pyproject.toml", "README.md", "LICENSE", "dana/doctor.py", "dana/tools/tools.json",
     "dana/plugins/freecad/templates/universal_ir.py.jinja2", "examples/headless_python_pipeline.py"],
)
def test_dockerignore_keeps_what_the_build_needs(rel: str) -> None:
    assert _in_context(rel, _dockerignore_rules()), f"{rel} is missing from the Docker build context"


def test_every_tracked_package_file_reaches_the_build() -> None:
    if shutil.which("git") is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("needs a git checkout")
    tracked = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-files", "dana", "examples"],
                             capture_output=True, text=True, check=True).stdout.split()
    rules = _dockerignore_rules()
    dropped = [rel for rel in tracked if not _in_context(rel, rules)]
    assert tracked and not dropped, dropped


# --- packaging -----------------------------------------------------------------


def _pyproject() -> dict:
    tomllib = pytest.importorskip("tomllib")
    return tomllib.loads(_text(PYPROJECT))


def test_package_data_covers_every_tracked_data_file() -> None:
    if shutil.which("git") is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("needs a git checkout")
    patterns = _pyproject()["tool"]["setuptools"]["package-data"]["dana"]
    tracked = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-files", "dana"],
                             capture_output=True, text=True, check=True).stdout.split()
    data = [rel.removeprefix("dana/") for rel in tracked if not rel.endswith(".py")]
    missing = [rel for rel in data if not any(fnmatch.fnmatch(rel, p) for p in patterns)]
    assert data and not missing, f"not shipped by a non-editable install: {missing}"


def test_headless_extra_and_console_script() -> None:
    project = _pyproject()["project"]
    names = {re.split(r"[<>=!\[ ]", dep, maxsplit=1)[0].lower() for dep in project["optional-dependencies"]["headless"]}
    assert {"numpy", "trimesh", "manifold3d", "lxml", "networkx", "fastapi", "jinja2"} <= names
    assert project["scripts"]["tolercad"] == "dana.cli:main"


# --- Dockerfile ----------------------------------------------------------------


def test_dockerfile_headless_contract() -> None:
    text = _text(DOCKERFILE)
    env = r"^\s*(?:ENV\s+)?"
    assert re.search(env + r"DANA_HEADLESS=true\b", text, re.M), "DANA_HEADLESS=true must be set"
    assert re.search(env + r"DANA_CAD_ENGINE=real\b", text, re.M), "Linux defaults to the mock engine"
    assert re.search(env + r"DANA_WORKSPACE=/workspace\b", text, re.M)
    assert re.search(r"^ENTRYPOINT \[\"tolercad\"\]$", text, re.M)
    assert re.search(r"^CMD \[\"doctor\"\]$", text, re.M)
    assert re.search(r"^RUN DANA_WORKSPACE=/tmp/\S+ tolercad doctor --strict", text, re.M), (
        "the build must gate on doctor --strict, outside /workspace")
    assert 'test -z "$(ls -A /workspace)"' in text, "/workspace must ship empty so any --user can write it"
    assert re.search(r"^ARG FREECAD_VERSION=1\.1\.\d+$", text, re.M)


def test_dockerfile_uses_only_official_sources() -> None:
    text = _text(DOCKERFILE)
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "-c conda-forge" in code and "--override-channels" in code
    assert '"freecad=${FREECAD_VERSION}"' in code
    assert re.search(r"apt-get install[^\n]*\bprusa-slicer\b", code)
    # FreeCAD 1.1 segfaults for a uid with no passwd entry (docker run --user).
    assert re.search(r"apt-get install[^\n]*\blibnss-wrapper\b", code)
    assert re.search(r"^FROM mambaorg/micromamba:", code, re.M)
    assert re.search(r"^FROM ubuntu:", code, re.M)
    for banned in ("flatpak", "AppImage", "appimage", "curl ", "wget "):
        assert banned not in code, f"unexpected download/source: {banned!r}"


def test_dockerfile_never_copies_the_whole_context() -> None:
    copies = re.findall(r"^COPY\s+(?!--from)(\S+)", _text(DOCKERFILE), re.M)
    assert copies == ["examples/"], copies


@pytest.mark.parametrize("path", [DOCKERFILE, DOCKERIGNORE, WORKFLOW])
def test_no_hardcoded_secrets(path: Path) -> None:
    text = _text(path)
    for pattern in _SECRET_PATTERNS:
        assert not re.search(pattern, text), f"{path.name} matches secret pattern {pattern}"
    assert "secrets." not in text


# --- workflow ------------------------------------------------------------------


def _workflow() -> dict:
    data = yaml.safe_load(_text(WORKFLOW))
    data["on"] = data.pop("on", None) or data.pop(True)  # YAML 1.1 reads `on:` as True
    return data


def test_workflow_triggers_and_permissions() -> None:
    wf = _workflow()
    assert wf["permissions"] == {"contents": "read"}
    assert wf["on"]["pull_request"]["branches"] == ["main"]
    assert set(wf["on"]["push"]["branches"]) == {"main", "feat/v1.3*"}
    assert "workflow_dispatch" in wf["on"]


def test_workflow_builds_locally_and_gates_on_doctor_and_pipeline() -> None:
    steps = _workflow()["jobs"]["docker-headless"]["steps"]
    build = next(s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    assert build["with"]["load"] is True and build["with"]["push"] is False
    assert build["with"]["tags"] == "tolercad:ci"
    assert "type=gha" in build["with"]["cache-from"] and "type=gha" in build["with"]["cache-to"]
    scripts = "\n".join(str(s.get("run", "")) for s in steps)
    assert "docker run --rm tolercad:ci doctor --strict --json" in scripts
    assert '"freecad"' in scripts and '"prusaslicer"' in scripts and 'startswith("1.1.")' in scripts
    assert "headless_python_pipeline.py" in scripts and "-v \"$PWD/out:/out\"" in scripts
    for pattern in ('"*.step"', '"*.3mf"', '"*.gcode"', 'summary["llm_calls"] == 0'):
        assert pattern in scripts, pattern
