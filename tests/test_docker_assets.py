"""Static sanity checks for the headless Docker image and its CI workflow:
Dockerfile, .dockerignore, .github/workflows/docker_headless_ci.yml, and the
packaging bits a non-editable `pip install .[headless]` depends on."""

from __future__ import annotations

import fnmatch
import os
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


def test_version_has_one_source_that_doctor_and_the_wheel_share() -> None:
    import ast

    import dana

    data = _pyproject()
    assert "version" not in data["project"] and data["project"]["dynamic"] == ["version"]
    assert data["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "dana.__version__"}
    tree = ast.parse(_text(REPO_ROOT / "dana" / "__init__.py"))
    literal = next(node.value.value for node in tree.body if isinstance(node, ast.Assign)
                   and [t.id for t in node.targets if isinstance(t, ast.Name)] == ["__version__"]
                   and isinstance(node.value, ast.Constant))  # setuptools reads it without importing dana
    assert literal == dana.__version__
    # a valid PEP 440 version: 1.3.0-rc1 -> 1.3.0rc1, 1.3.0 -> 1.3.0
    assert re.fullmatch(r"\d+\.\d+\.\d+(-?rc\d+)?", dana.__version__), dana.__version__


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


def test_dockerfile_trims_build_only_trees_in_the_same_layer() -> None:
    code = "\n".join(line for line in _text(DOCKERFILE).splitlines() if not line.lstrip().startswith("#"))
    conda = next(block for block in code.split("\nRUN ") if "micromamba create" in block)
    # deleting in a later layer would not shrink the image: every trim lives in the conda RUN
    for trim in ("micromamba clean -a -y", 'rm -rf "${MAMBA_ROOT_PREFIX}"', "/opt/conda/include",
                 "/opt/conda/share/doc", "-name '*.a' -type f -delete"):
        assert trim in conda, trim
    assert "--mount=type=bind,from=micromamba" in conda  # the installer itself never ships
    assert "TOLERCAD_TECHDRAW_IMPORT_OK" in conda and "import Part, TechDraw" in conda
    assert not re.search(r"rm -rf[^\n]*\.so", code), "shared libraries must never be deleted"
    assert re.search(r"apt-get install -y --no-install-recommends", code)
    assert "rm -rf /var/lib/apt/lists/*" in code and "--no-cache-dir" in code


def test_workflow_logs_the_built_image_size() -> None:
    steps = [s.get("name", "") for s in _workflow()["jobs"]["docker-headless"]["steps"]]
    assert steps.index(next(n for n in steps if n.startswith("Image size"))) == 3  # right after the build
    run = _step("Image size")["run"]
    assert "docker images tolercad:ci" in run and "docker image inspect -f '{{.Size}}' tolercad:ci" in run
    assert '"$GITHUB_STEP_SUMMARY"' in run and "docker history" in run
    assert "::notice title=tolercad:ci image size::" in run  # readable on the run page and via the API
    assert "docker images tolercad:ci --format '{{.Size}}'" in run and "du -xsk /" in run


def test_dockerfile_never_copies_the_whole_context() -> None:
    copies = re.findall(r"^COPY\s+(?!--from)(\S+)", _text(DOCKERFILE), re.M)
    assert copies == ["examples/"], copies


# The first major of each action that runs natively on Node 24 (`runs.using:
# node24`, checked against each action.yml). Older majors run on Node 20,
# which GitHub deprecated on its runners (2025-09-19 changelog).
_NODE24_MIN_MAJOR = {
    "actions/checkout": 5, "actions/setup-python": 6, "actions/setup-node": 5, "actions/configure-pages": 6,
    "actions/upload-pages-artifact": 5,  # composite: v5 is the first that calls upload-artifact@v7
    "actions/deploy-pages": 5, "actions/upload-artifact": 6,
    "docker/setup-buildx-action": 4, "docker/build-push-action": 7, "docker/login-action": 4,
    "softprops/action-gh-release": 3,
}


def test_every_action_pin_runs_on_node24() -> None:
    files = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
    files.append(REPO_ROOT / "examples" / "cad_ci" / "cad-ci-workflow.yml")
    seen = []
    for path in files:  # commented-out template steps count too: users uncomment them
        for repo, major in re.findall(r"uses:\s*([\w.-]+/[\w.-]+)@v(\d+)", _text(path)):
            assert repo in _NODE24_MIN_MAJOR, f"{path.name}: {repo} is not audited for its Node runtime"
            assert int(major) >= _NODE24_MIN_MAJOR[repo], f"{path.name}: {repo}@v{major} runs on Node 20"
            seen.append(repo)
    assert {"actions/checkout", "docker/build-push-action", "actions/upload-artifact"} <= set(seen)


@pytest.mark.parametrize("path", [DOCKERFILE, DOCKERIGNORE, WORKFLOW,
                                  REPO_ROOT / "examples" / "cad_ci" / "cad-ci-workflow.yml"])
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
    assert wf["on"]["push"]["tags"] == ["v*"]
    assert "workflow_dispatch" in wf["on"]
    # only the publish job may write packages; the smoke job inherits contents: read
    assert "permissions" not in wf["jobs"]["docker-headless"]
    assert wf["jobs"]["publish"]["permissions"] == {"contents": "read", "packages": "write"}
    assert set(wf["jobs"]) == {"docker-headless", "publish"}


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
    assert "docker run --rm --user 4242:4242 tolercad:ci doctor --strict" in scripts


def _step(name_prefix: str) -> dict:
    steps = _workflow()["jobs"]["docker-headless"]["steps"]
    return next(s for s in steps if str(s.get("name", "")).startswith(name_prefix))


def test_workflow_smoke_tests_dfm_for_both_processes_as_non_root() -> None:
    run = _step("tolercad dfm")["run"]
    assert '--user "$(id -u):$(id -g)"' in run and "/ci/make_dfm_fixtures.py" in run
    assert '-v "$PWD/scripts/ci:/ci:ro"' in run  # scripts/ is not in the build context; mounted read-only
    for call in ("dfm cnc_pass cnc_clean cnc_3axis_aluminum", "dfm cnc_fail cnc_unmachinable cnc_3axis_aluminum",
                 "dfm lpbf_pass lpbf_chamfered metal_lpbf_316l", "dfm lpbf_fail lpbf_sealed_overhang metal_lpbf_316l",
                 "dfm cnc_gcode cnc_clean cnc_3axis_aluminum --gcode --i-confirm-machine-match",
                 "dfm lpbf_gcode lpbf_chamfered metal_lpbf_316l --gcode --i-confirm-machine-match"):
        assert call in run, call
    assert '"cnc_gcode": ("1", "pass")' in run and '"lpbf_gcode": ("1", "pass")' in run
    assert 'request["refused"] is True' in run and 'rglob("*.gcode")' in run
    script = REPO_ROOT / "scripts" / "ci" / "make_dfm_fixtures.py"
    names = re.findall(r'save\(.*"(\w+)"\)', _text(script))
    assert names == ["cnc_clean", "cnc_unmachinable", "lpbf_sealed_overhang", "lpbf_chamfered"]


def test_workflow_smoke_tests_diff_on_the_dfm_fixtures() -> None:
    steps = [s.get("name", "") for s in _workflow()["jobs"]["docker-headless"]["steps"]]
    diff_i = next(i for i, n in enumerate(steps) if n.startswith("tolercad diff"))
    assert diff_i > next(i for i, n in enumerate(steps) if n.startswith("tolercad dfm"))  # reuses dfm/steps
    run = _step("tolercad diff")["run"]
    assert '--user "$(id -u):$(id -g)"' in run and '-v "$PWD/dfm:/out:ro"' in run
    assert "diff_run same cnc_clean cnc_clean json --process cnc_3axis_aluminum --fail-on-regression" in run
    assert ("diff_run regress cnc_clean cnc_unmachinable json --process cnc_3axis_aluminum --fail-on-regression"
            in run)
    assert "markdown" in run and 'cat diff/regress_md.md >> "$GITHUB_STEP_SUMMARY"' in run
    assert 'codes == {"same": "0", "regress": "1", "regress_md": "1"}' in run
    assert '{"internal_corners", "thin_walls"} <= set(regress["dfm"]["regressions"])' in run
    assert "diff/" in _step("Upload outputs")["with"]["path"]


def test_workflow_smoke_tests_render_twice_for_byte_identical_svgs() -> None:
    steps = [s.get("name", "") for s in _workflow()["jobs"]["docker-headless"]["steps"]]
    render_i = next(i for i, n in enumerate(steps) if n.startswith("tolercad render"))
    assert render_i > next(i for i, n in enumerate(steps) if n.startswith("tolercad dfm"))  # reuses dfm/steps
    run = _step("tolercad render")["run"]
    assert '--user "$user"' in run and '-v "$PWD/dfm:/in:ro"' in run and 'test "$(id -u)" -ne 0' in run
    # TechDraw.projectEx is proven as two non-root uids (one with no passwd entry), byte-identical
    assert 'render_run cnc_run1 "$(id -u):$(id -g)" cnc_unmachinable cnc_3axis_aluminum' in run
    assert "render_run cnc_run2 4242:4242 cnc_unmachinable cnc_3axis_aluminum" in run
    assert "cmp render/cnc_run1.svg render/cnc_run2.svg" in run
    assert ("render_run lpbf_light 4242:4242 lpbf_sealed_overhang metal_lpbf_316l --theme light --fail-on-dfm"
            in run)
    assert 'codes == {"cnc_run1": "0", "cnc_run2": "0", "lpbf_light": "1"}' in run
    assert "render/" in _step("Upload outputs")["with"]["path"]


def test_workflow_smoke_tests_the_nema17_faceplate_for_cnc() -> None:
    run = _step("tolercad batch on examples/nema17_bracket")["run"]
    assert '--user "$(id -u):$(id -g)"' in run
    assert "/opt/tolercad/examples/nema17_bracket/nema17_31mm_session.json" in run
    assert "/opt/tolercad/examples/nema17_bracket/variants.csv" in run
    assert "--process cnc_3axis_aluminum --strict" in run
    assert "'total': 2, 'passed': 2, 'warned': 0, 'failed': 0, 'errored': 0" in run
    assert "nema17/" in _step("Upload outputs")["with"]["path"]


def test_workflow_smoke_tests_batch_twice_for_byte_identical_manifests() -> None:
    run = _step("tolercad batch")["run"]
    assert '--user "$(id -u):$(id -g)"' in run and '-v "$PWD/batch:/out"' in run
    assert "/opt/tolercad/examples/cad_ci/plate_session.json" in run
    assert "/opt/tolercad/examples/cad_ci/variants.csv" in run and "--pack --render" in run
    assert '{"step", "stl", "3mf", "svg"}' in run  # the SVG previews are hashed and byte-identical too
    assert "for run in run1 run2" in run and 'test "$code" -eq 0' in run
    assert 'test -s "batch/$run/manifest.json" && test -s "batch/$run/manifest.md"' in run
    assert "cmp batch/run1/manifest.json batch/run2/manifest.json" in run
    assert "hashlib.sha256(data).hexdigest() == a[\"sha256\"]" in run
    upload = _step("Upload outputs")
    assert upload["if"] == "always()" and "dfm/" in upload["with"]["path"] and "batch/" in upload["with"]["path"]


def test_publish_job_runs_only_for_v_tags_after_the_smoke_job() -> None:
    publish = _workflow()["jobs"]["publish"]
    assert publish["needs"] == "docker-headless"
    assert publish["if"] == "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"
    steps = publish["steps"]
    login = next(s for s in steps if str(s.get("uses", "")).startswith("docker/login-action@"))
    assert login["with"] == {"registry": "ghcr.io", "username": "${{ github.actor }}",
                             "password": "${{ github.token }}"}
    build = next(s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    assert build["with"]["push"] is True and build["with"]["tags"] == "${{ steps.tags.outputs.tags }}"
    assert "org.opencontainers.image.source=https://github.com/Tolerium/tolercad" in build["with"]["labels"]
    tags = next(s for s in steps if s.get("id") == "tags")["run"]
    assert "image=ghcr.io/tolerium/tolercad" in tags and 'tag="${GITHUB_REF#refs/tags/}"' in tags
    assert '*-*) echo "prerelease tag' in tags and 'tags="$tags,$image:latest"' in tags
    # the smoke job itself never pushes
    smoke_build = next(s for s in _workflow()["jobs"]["docker-headless"]["steps"]
                       if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    assert smoke_build["with"]["push"] is False


def _working_bash() -> str | None:
    """A bash that runs (Git Bash next to git.exe on Windows first: the
    system32 bash.exe is only the WSL launcher)."""
    candidates = []
    git = shutil.which("git")
    if git:
        root = Path(git).resolve().parent.parent
        candidates += [root / "bin" / "bash.exe", root / "usr" / "bin" / "bash.exe"]
    if shutil.which("bash"):
        candidates.append(Path(str(shutil.which("bash"))))
    for candidate in candidates:
        try:
            ok = subprocess.run([str(candidate), "-c", "echo ok"], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if ok.returncode == 0 and ok.stdout.strip() == "ok":
            return str(candidate)
    return None


@pytest.mark.parametrize(("tag", "expected"), [
    ("v1.3.0", ["ghcr.io/tolerium/tolercad:v1.3.0", "ghcr.io/tolerium/tolercad:latest"]),
    ("v1.3.0-rc1", ["ghcr.io/tolerium/tolercad:v1.3.0-rc1"]),
])
def test_publish_tag_script_latest_only_for_releases(tmp_path: Path, tag: str, expected: list[str]) -> None:
    bash = _working_bash()
    if bash is None:
        pytest.skip("needs a POSIX bash")
    script = next(s for s in _workflow()["jobs"]["publish"]["steps"] if s.get("id") == "tags")["run"]
    out = tmp_path / "github_output"
    env = {"PATH": os.environ.get("PATH", ""), "GITHUB_REF": f"refs/tags/{tag}",
           "GITHUB_OUTPUT": str(out).replace("\\", "/")}
    subprocess.run([bash, "-c", script], env=env, check=True, capture_output=True, text=True)
    line = out.read_text(encoding="utf-8").strip()
    assert line == "tags=" + ",".join(expected)
