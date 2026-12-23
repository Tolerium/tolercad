"""docs/releases/v1.3.0.md stays honest: what is still pending says so,
and the package version matches the release it describes."""

from __future__ import annotations

import re
from pathlib import Path

import dana

NOTES = Path(__file__).resolve().parents[1] / "docs" / "releases" / "v1.3.0.md"


def _text() -> str:
    raw = NOTES.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    return raw.decode("utf-8")


def test_version_is_the_release_these_notes_describe() -> None:
    assert re.fullmatch(r"1\.3\.0(-rc\d+)?", dana.__version__), dana.__version__
    if dana.__version__ != "1.3.0":
        assert "Status: draft" in _text() and dana.__version__ in _text()


def test_unverified_items_are_marked_pending() -> None:
    text = _text()
    caliper = next(line for line in text.splitlines() if "calipers" in line)
    assert "Pending" in caliper and "not yet been printed" in caliper
    pulled = next(line for line in text.splitlines() if "works anonymously" in line)
    assert "Verified on `v1.3.0-rc1`" in pulled and "no `latest` tag was published" in pulled
    assert "`:v1.3.0` and `:latest` are published when `v1.3.0` is tagged." in text
    lowered = text.lower()
    for claim in ("caliper-verified", "caliper verified", "physically verified", "verified with calipers"):
        assert claim not in lowered, claim


def test_live_slicer_claims_keep_their_scope() -> None:
    text = _text()
    assert "OrcaSlicer 2.5.4 on Windows, PLA, all three printers" in text
    assert "PETG, ABS, ASA and TPU, which have not been sliced live" in text
    assert "Hashes are not compared across platforms" in text
