"""The blueprint SVGs and diff snippet the README and website show are real
``tolercad`` output (regenerate with scripts/make_readme_assets.py), carry no
local paths or timestamps, and the public pages keep pending items pending."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
DOCS = REPO / "docs" / "assets"
SITE = REPO / "website" / "public" / "images" / "blueprints"
SVGS = ("cnc_unmachinable_dfm.dark.svg", "lpbf_sealed_overhang_dfm.dark.svg", "nema17_31mm_faceplate.dark.svg")
DIFF = DOCS / "diff_cnc_clean_vs_unmachinable.md"
NS = "{http://www.w3.org/2000/svg}"
_LEAKS = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\|/home/|/Users/|/tmp/|AppData|\d{4}-\d\d-\d\dT\d\d:\d\d")
_BANNED = ("caliper-verified", "caliper verified", "physically verified", "verified with calipers")


def _utf8(path: Path) -> str:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"{path} has a BOM"
    return raw.decode("utf-8")


def _legend(text: str) -> list[str]:
    root = ET.fromstring(text)
    return [t.text or "" for t in root.iter(f"{NS}text")]


@pytest.mark.parametrize("name", SVGS)
def test_blueprint_is_mirrored_for_the_site_and_holds_no_local_detail(name: str) -> None:
    text = _utf8(DOCS / name)
    assert (SITE / name).read_bytes() == (DOCS / name).read_bytes()
    assert not _LEAKS.search(text), _LEAKS.search(text)
    lines = _legend(text)
    assert any("FreeCADCmd 1.1.3 exact B-rep HLR" in t and "0 LLM calls" in t for t in lines)
    assert [t for t in lines if t in ("TOP", "ISOMETRIC", "FRONT", "RIGHT")] == ["TOP", "ISOMETRIC", "FRONT", "RIGHT"]


def test_blueprints_show_the_dfm_results_the_docs_describe() -> None:
    cnc = _legend(_utf8(DOCS / SVGS[0]))
    assert "DFM cnc_3axis_aluminum: FAIL (3 fail, 1 warn, 3 pass)" in cnc
    assert {str(n) for n in range(1, 7)} <= set(cnc)  # six numbered pins
    assert any(t.startswith("[1,2,3] FAIL internal_corners") for t in cnc)
    assert any(t.startswith("[4] WARN hole_diameter") for t in cnc)
    lpbf = _legend(_utf8(DOCS / SVGS[1]))
    assert "DFM metal_lpbf_316l: FAIL (2 fail, 0 warn, 4 pass)" in lpbf
    assert "[1] FAIL trapped_powder: 1 sealed voids (exact_brep)" in lpbf
    assert "[2] FAIL overhangs: 25 deg from horizontal (exact_brep)" in lpbf
    nema = _legend(_utf8(DOCS / SVGS[2]))
    assert "DFM cnc_3axis_aluminum: PASS (0 fail, 0 warn, 7 pass)" in nema
    assert "44 x 44 x 5 mm | volume 7471.7 mm^3 | 1 solid, 1 shell, 15 faces" in nema
    assert not any(t.startswith("[") for t in nema)  # no pins on a pass


def test_diff_snippet_is_real_markdown_output() -> None:
    text = _utf8(DIFF)
    assert not _LEAKS.search(text)
    assert text.startswith("## TolerCAD STEP diff: `cnc_clean.step` -> `cnc_unmachinable.step`")
    assert "Overall pass -> **fail**: 4 regression(s), 0 improvement(s), 3 unchanged" in text
    assert "0 LLM calls, no network." in text


def test_readme_embeds_the_assets_and_keeps_pending_items_pending() -> None:
    text = _utf8(REPO / "README.md")
    assert "![" in text and "](docs/assets/cnc_unmachinable_dfm.dark.svg)" in text
    for target in re.findall(r"\]\((docs/assets/[^)#]+)\)", text):
        assert (REPO / target).is_file(), target
    assert all(f"docs/assets/{name}" in text for name in SVGS)
    # the snippet in the README is copied verbatim from the committed diff output
    diff_lines = set(_utf8(DIFF).splitlines())
    snippet = text.split("<!-- diff-snippet:start -->", 1)[1].split("<!-- diff-snippet:end -->", 1)[0]
    rows = [line for line in snippet.splitlines() if line.startswith(("|", "**Result", "Overall"))]
    assert rows and all(line in diff_lines for line in rows), [r for r in rows if r not in diff_lines]
    assert "docker run --rm ghcr.io/tolerium/tolercad:v1.3.0 doctor --strict" in text
    assert "ghcr.io/tolerium/tolercad:v1.3.0-rc1" in text  # the tag that exists before v1.3.0 ships
    caliper = text.split("### Physical caliper log", 1)[1].split("\n---", 1)[0]
    table = [line.split("|") for line in caliper.splitlines() if line.startswith("| ") and "Nominal" not in line]
    assert "Pending" in caliper and table and all(r[3].strip() == "—" and "Pending" in r[4] for r in table)
    lowered = text.lower()
    for claim in _BANNED:
        assert claim not in lowered, claim


def test_website_blueprints_exist_and_claims_keep_their_scope() -> None:
    page = _utf8(REPO / "website" / "src" / "pages" / "index.astro")
    for name in re.findall(r'images/blueprints/([\w.]+\.svg)', page):
        assert (SITE / name).is_file(), name
    assert all(f"images/blueprints/{name}" in page for name in SVGS)
    assert "Pending" in page and "OrcaSlicer 2.5.4" in page
    lowered = page.lower()
    for claim in _BANNED:
        assert claim not in lowered, claim
