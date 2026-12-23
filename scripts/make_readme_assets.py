"""Regenerate the README / website blueprint SVGs and diff snippet on real FreeCAD.

    python scripts/make_readme_assets.py            # write docs/assets/ + website/public/images/blueprints/
    python scripts/make_readme_assets.py --check    # exit 1 if a committed asset differs

Every asset comes from the public CLI with 0 LLM calls:

* ``cnc_unmachinable_dfm.dark.svg``  - ``tolercad render`` of the Docker CI's
  ``cnc_unmachinable`` fixture with ``--process cnc_3axis_aluminum``.
* ``lpbf_sealed_overhang_dfm.dark.svg`` - the ``lpbf_sealed_overhang`` fixture
  with ``--process metal_lpbf_316l``.
* ``nema17_31mm_faceplate.dark.svg`` - the 5 mm variant of
  ``examples/nema17_bracket`` rebuilt by ``tolercad batch``, with
  ``--process cnc_3axis_aluminum`` (DFM pass, so no pins).
* ``diff_cnc_clean_vs_unmachinable.md`` - ``tolercad diff --format markdown``
  between the ``cnc_clean`` and ``cnc_unmachinable`` fixtures.

The fixtures are built by scripts/ci/make_dfm_fixtures.py, the same parts the
Docker CI smoke test checks. Work happens in a temporary folder; the outputs
hold no local paths or timestamps, so a re-run is byte-identical."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOCS = REPO / "docs" / "assets"
SITE = REPO / "website" / "public" / "images" / "blueprints"
NEMA = REPO / "examples" / "nema17_bracket"
SVGS = ("cnc_unmachinable_dfm.dark.svg", "lpbf_sealed_overhang_dfm.dark.svg", "nema17_31mm_faceplate.dark.svg")
DIFF = "diff_cnc_clean_vs_unmachinable.md"


def _cli(args: list[str]) -> tuple[int, str]:
    from dana import cli

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(args)
    return code, out.getvalue()


def build(work: Path) -> dict[str, bytes]:
    steps = work / "steps"
    subprocess.run([sys.executable, str(REPO / "scripts" / "ci" / "make_dfm_fixtures.py"), str(steps)], check=True)
    from dana.plugins.manufacturing.batch import normalize_step_header

    for step in steps.glob("*.step"):  # pin FILE_NAME timestamps, so the diff's SHA-256 column is stable
        normalize_step_header(step)
    code, _ = _cli(["batch", "--session", str(NEMA / "nema17_31mm_session.json"),
                    "--variants", str(NEMA / "variants.csv"), "--out", str(work / "nema17"),
                    "--process", "cnc_3axis_aluminum", "--strict"])
    if code != 0:
        raise SystemExit(f"tolercad batch on the NEMA-17 session exited {code}")
    nema_step = work / "nema17" / "variants" / "nema17_31mm_5mm" / "nema17_31mm_5mm.step"
    jobs = [  # (output, step, process)
        (SVGS[0], steps / "cnc_unmachinable.step", "cnc_3axis_aluminum"),
        (SVGS[1], steps / "lpbf_sealed_overhang.step", "metal_lpbf_316l"),
        (SVGS[2], nema_step, "cnc_3axis_aluminum"),
    ]
    assets: dict[str, bytes] = {}
    for name, step, process in jobs:
        out = work / name
        code, text = _cli(["render", str(step), "--out", str(out), "--style", "blueprint", "--views", "quad",
                           "--theme", "dark", "--process", process])
        if code != 0:
            raise SystemExit(f"tolercad render {name} exited {code}:\n{text}")
        print(f"{name}: {text.strip().splitlines()[-1] if text.strip() else ''}")
        assets[name] = out.read_bytes()
    code, text = _cli(["diff", str(steps / "cnc_clean.step"), str(steps / "cnc_unmachinable.step"),
                       "--process", "cnc_3axis_aluminum", "--format", "markdown"])
    if code != 0:
        raise SystemExit(f"tolercad diff exited {code}")
    assets[DIFF] = text.encode("utf-8")
    leaks = [str(work), str(REPO), str(Path.home())]
    for name, data in assets.items():
        decoded = data.decode("utf-8")
        found = [p for p in leaks if p in decoded or p.replace("\\", "/") in decoded]
        if found:
            raise SystemExit(f"{name} contains a local path: {found}")
    return assets


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare with the committed assets instead of writing")
    args = parser.parse_args(argv)
    os.environ.setdefault("DANA_HEADLESS", "true")  # never pop the FreeCAD GUI
    os.environ.setdefault("SOURCE_DATE_EPOCH", "0")
    work = Path(tempfile.mkdtemp(prefix="tolercad_assets_"))
    try:
        assets = build(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    targets = [(DOCS / name, data) for name, data in assets.items()]
    targets += [(SITE / name, assets[name]) for name in SVGS]
    if args.check:
        stale = [str(p.relative_to(REPO)) for p, data in targets if not p.is_file() or p.read_bytes() != data]
        for rel in stale:
            print(f"differs: {rel}")
        return 1 if stale else 0
    for path, data in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        print(f"wrote {path.relative_to(REPO)} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
