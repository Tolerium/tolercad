"""``tolercad`` command line (``python -m dana`` is the same entry point).

Subcommands:
    doctor   Deterministic environment diagnostics (see ``dana.doctor``).
    dfm      B-rep DFM pre-flight of a STEP part for 3-axis CNC or metal LPBF
             (see ``dana.plugins.manufacturing.process_dfm``). G-code for
             these processes is always refused.
"""

from __future__ import annotations

import argparse
import json
import sys

DFM_EXIT_ERROR = 2  # the part could not be analysed (no FreeCAD, unreadable STEP, bad option)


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

    dfm = sub.add_parser(
        "dfm",
        help="B-rep DFM pre-flight of a STEP part for 3-axis CNC or metal LPBF",
        description="Deterministic FreeCAD 1.1 B-rep DFM checks: 0 LLM calls, no network. Exit 0 on pass "
        "(or warn without --strict), 1 on fail (or warn with --strict), 2 if the part could not be analysed. "
        "CNC toolpaths and metal-laser G-code are never generated.",
    )
    dfm.add_argument("path", nargs="?", help="the .step / .stp part to check")
    dfm.add_argument("--process", help="cnc_3axis_aluminum or metal_lpbf_316l")
    dfm.add_argument("--axis", default="+z", help="tool axis (CNC) or build direction (LPBF): +z (default), "
                     "-z, +x, -x, +y, -y")
    dfm.add_argument("--threshold", action="append", default=[], metavar="KEY=VALUE",
                     help="override one threshold (see --list-processes); repeatable")
    dfm.add_argument("--json", action="store_true", help="print the machine-readable JSON report")
    dfm.add_argument("--strict", action="store_true", help="also exit 1 on any [WARN]")
    dfm.add_argument("--list-processes", action="store_true", help="list built-in processes and thresholds")
    dfm.add_argument("--gcode", action="store_true",
                     help="request G-code: always refused for CNC / metal processes (exit 1)")
    dfm.add_argument("--i-confirm-machine-match", dest="confirm_machine_match", action="store_true",
                     help="accepted for symmetry with FFF export; does NOT unlock CNC / metal G-code")
    return parser


def _parse_thresholds(items: list[str]) -> dict[str, float]:
    out: dict[str, float] = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"--threshold expects KEY=VALUE, got {item!r}")
        try:
            out[key.strip()] = float(value)
        except ValueError:
            raise ValueError(f"--threshold {key.strip()}: {value!r} is not a number") from None
    return out


def _run_dfm(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    from dana.plugins.manufacturing import process_dfm

    if args.list_processes:
        if args.json:
            print(json.dumps({"schema_version": process_dfm.SCHEMA_VERSION,
                              "processes": process_dfm.list_processes()}, indent=2))
        else:
            print(process_dfm.format_processes())
        return 0
    if not args.path or not args.process:
        parser.error("dfm needs a STEP path and --process (or --list-processes)")
    from dana.plugins.freecad.brep_facts import BrepFactsError

    try:
        thresholds = _parse_thresholds(args.threshold)
        report = process_dfm.analyze_step(args.path, args.process, axis=args.axis, thresholds=thresholds,
                                          strict=args.strict)
    except (KeyError, ValueError, BrepFactsError) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        if args.json:
            print(json.dumps({"schema_version": process_dfm.SCHEMA_VERSION, "tool": "tolercad dfm",
                              "process": args.process, "status": "error", "exit_code": DFM_EXIT_ERROR,
                              "gcode_allowed": False, "llm_calls": 0, "error": message}, indent=2))
        else:
            print(f"tolercad dfm: error: {message}", file=sys.stderr)
        return DFM_EXIT_ERROR
    if args.gcode:
        refusal = process_dfm.gcode_refusal(args.process) or {}
        report["gcode_request"] = {"requested": True, "confirm_machine_match": bool(args.confirm_machine_match),
                                   "refused": True, "code": refusal.get("code", "process_gcode_refused"),
                                   "reason": process_dfm.GCODE_REFUSAL_MESSAGE}
        report["exit_code"] = 1
    print(json.dumps(report, indent=2) if args.json else process_dfm.format_report(report))
    return int(report["exit_code"])


def _join_axis(argv: list[str]) -> list[str]:
    """``--axis -z`` as ``--axis=-z``: argparse would read ``-z`` as an option."""
    out: list[str] = []
    i = 0
    while i < len(argv):
        if argv[i] == "--axis" and i + 1 < len(argv) and argv[i + 1].startswith("-"):
            out.append(f"--axis={argv[i + 1]}")
            i += 2
            continue
        out.append(argv[i])
        i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(_join_axis(list(sys.argv[1:] if argv is None else argv)))
    if args.command == "doctor":
        from dana.doctor import format_report, run_doctor

        report = run_doctor(strict=args.strict)
        print(json.dumps(report, indent=2) if args.json else format_report(report))
        return int(report["exit_code"])
    if args.command == "dfm":
        return _run_dfm(args, parser)
    return 2  # unreachable: argparse rejects unknown subcommands


if __name__ == "__main__":
    raise SystemExit(main())
