"""``tolercad`` command line (``python -m dana`` is the same entry point).

Subcommands:
    doctor   Deterministic environment diagnostics (see ``dana.doctor``).
"""

from __future__ import annotations

import argparse
import json


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tolercad", description="TolerCAD headless command line.")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser(
        "doctor",
        help="check FreeCAD, slicers, printer profiles and headless readiness",
        description="Read-only environment diagnostics: 0 LLM calls, no network. "
        "Exit 0 when all required checks pass, 1 otherwise.",
    )
    doctor.add_argument("--json", action="store_true", help="print the machine-readable JSON report")
    doctor.add_argument("--strict", action="store_true", help="also exit 1 on any [WARN] (e.g. missing PrusaSlicer)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "doctor":
        from dana.doctor import format_report, run_doctor

        report = run_doctor(strict=args.strict)
        print(json.dumps(report, indent=2) if args.json else format_report(report))
        return int(report["exit_code"])
    return 2  # unreachable: argparse rejects unknown subcommands


if __name__ == "__main__":
    raise SystemExit(main())
