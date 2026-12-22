"""``tolercad`` command line (``python -m dana`` is the same entry point).

Subcommands:
    doctor   Deterministic environment diagnostics (see ``dana.doctor``).
    dfm      B-rep DFM pre-flight of a STEP part for 3-axis CNC or metal LPBF
             (see ``dana.plugins.manufacturing.process_dfm``). G-code for
             these processes is always refused.
    batch    Rebuild a parametric session across a variant table, or DFM-check
             a folder of STEP files, writing manifest.json / manifest.md (see
             ``dana.plugins.manufacturing.batch``).
    diff     Exact B-rep geometry, hole and DFM regression diff of two STEP
             parts (see ``dana.plugins.manufacturing.step_diff``).
    render   Deterministic SVG blueprint / shaded preview of a STEP part with
             optional DFM pins (see ``dana.plugins.manufacturing.step_render``).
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

    batch = sub.add_parser(
        "batch",
        help="rebuild a parametric session per variant, or DFM-check a folder of STEP files, with a manifest",
        description="Deterministic batch build: 0 LLM calls, no network. Writes variants/<id>/ plus manifest.json "
        "(SHA-256 of every artifact) and manifest.md under --out. Exit 0 when every variant passes (or warns "
        "without --strict), 1 when one fails, errors or warns under --strict (or G-code is requested for CNC / "
        "metal), 2 on invalid input or when FreeCAD is missing.",
    )
    batch.add_argument("--session", help="saved session JSON (or a CAD call-log JSON) to rebuild per variant")
    batch.add_argument("--variants", help="variant table: .csv (variant_id,<param id>,...) or .json")
    batch.add_argument("--step-dir", help="folder of .step / .stp files to DFM-check (searched recursively)")
    batch.add_argument("--step", action="append", default=[], help="one STEP file to DFM-check; repeatable")
    batch.add_argument("--out", required=True, help="output folder (empty, new, or a previous batch output)")
    batch.add_argument("--process", help="fff (default for --session), cnc_3axis_aluminum or metal_lpbf_316l")
    batch.add_argument("--printer", help="FFF printer profile id (default prusa_mk4s)")
    batch.add_argument("--material", help="FFF material profile id (default pla)")
    batch.add_argument("--layer-height", type=float, default=0.2, help="FFF layer height in mm (default 0.2)")
    batch.add_argument("--axis", default="+z", help="CNC tool axis / LPBF build direction (default +z)")
    batch.add_argument("--pack", action="store_true", help="FFF: also write a .3mf build plate per variant")
    batch.add_argument("--render", action="store_true",
                       help="also write a deterministic isometric SVG preview per variant, linked from manifest.md")
    batch.add_argument("--gcode", action="store_true",
                       help="FFF: also slice machine-gated G-code (needs --i-confirm-machine-match); "
                       "always refused for CNC / metal")
    batch.add_argument("--i-confirm-machine-match", dest="confirm_machine_match", action="store_true",
                       help="confirm the FFF printer, nozzle and material match your physical machine")
    batch.add_argument("--strict", action="store_true", help="also exit 1 when any variant warns")
    batch.add_argument("--json", action="store_true", help="print manifest.json instead of the text summary")

    diff = sub.add_parser(
        "diff",
        help="exact B-rep geometry, hole and DFM regression diff of two STEP parts",
        description="Deterministic FreeCAD 1.1 B-rep diff: 0 LLM calls, no network. Exit 0 when the diff ran (and "
        "no DFM regression with --fail-on-regression), 1 on a DFM regression under --fail-on-regression, 2 on "
        "invalid input, an unreadable STEP or missing FreeCAD.",
    )
    diff.add_argument("old", help="the old .step / .stp part")
    diff.add_argument("new", help="the new .step / .stp part")
    diff.add_argument("--process", help="also compare DFM: cnc_3axis_aluminum or metal_lpbf_316l")
    diff.add_argument("--tol-mm", type=float, default=0.01, help="length / hole-matching tolerance in mm "
                      "(default 0.01)")
    diff.add_argument("--format", choices=("text", "markdown", "json"), default="text",
                      help="text (default), markdown (for $GITHUB_STEP_SUMMARY / PR comments) or json")
    diff.add_argument("--fail-on-regression", action="store_true",
                      help="exit 1 when a DFM check regresses (needs --process)")
    diff.add_argument("--axis", default="+z", help="tool axis / build direction turned to +Z: +z (default), "
                      "-z, +x, -x, +y, -y")

    render = sub.add_parser(
        "render",
        help="deterministic SVG blueprint or shaded preview of a STEP part, with optional DFM pins",
        description="Headless FreeCAD 1.1 B-rep render (TechDraw hidden-line removal, no GUI or OpenGL): 0 LLM "
        "calls, byte-reproducible. Exit 0 when the SVG is written (also for a part that fails DFM), 1 with "
        "--fail-on-dfm and a failing DFM status, 2 on invalid input, an unreadable STEP or missing FreeCAD.",
    )
    render.add_argument("path", help="the .step / .stp part to render")
    render.add_argument("--out", required=True, help="the .svg file to write")
    render.add_argument("--style", choices=("blueprint", "shaded"), default="blueprint",
                        help="blueprint (default: visible + dashed hidden edges) or shaded (isometric)")
    render.add_argument("--views", choices=("quad", "iso", "front", "top", "right"),
                        help="quad (default for blueprint: Top/Front/Right + Isometric) or one view")
    render.add_argument("--process", help="pin DFM warnings / failures: cnc_3axis_aluminum or metal_lpbf_316l")
    render.add_argument("--theme", choices=("dark", "light"), default="dark", help="dark (default) or light")
    render.add_argument("--axis", default="+z", help="tool axis / build direction turned to +Z: +z (default), "
                        "-z, +x, -x, +y, -y")
    render.add_argument("--fail-on-dfm", action="store_true", help="exit 1 when the DFM status is fail "
                        "(needs --process)")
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


def _run_batch(args: argparse.Namespace) -> int:
    from dana.plugins.manufacturing import batch

    try:
        result = batch.run_batch(
            args.out, session=args.session, variants=args.variants, step_dir=args.step_dir, steps=args.step,
            process=args.process, printer=args.printer, material=args.material, layer_height_mm=args.layer_height,
            pack=args.pack, gcode=args.gcode, confirm_machine_match=args.confirm_machine_match, strict=args.strict,
            axis=args.axis, render=args.render,
        )
    except batch.BatchInputError as exc:
        if args.json:
            print(json.dumps({"schema_version": batch.SCHEMA_VERSION, "tool": "tolercad batch", "status": "error",
                              "exit_code": batch.EXIT_INPUT, "llm_calls": 0, "error": str(exc)}, indent=2))
        else:
            print(f"tolercad batch: error: {exc}", file=sys.stderr)
        return batch.EXIT_INPUT
    print(json.dumps(result.manifest, indent=2, sort_keys=True, ensure_ascii=False) if args.json
          else batch.format_text(result))
    return result.exit_code


def _run_diff(args: argparse.Namespace) -> int:
    from dana.plugins.manufacturing import step_diff

    try:
        report = step_diff.diff_steps(args.old, args.new, process=args.process, tol_mm=args.tol_mm, axis=args.axis,
                                      fail_on_regression=args.fail_on_regression)
    except step_diff.StepDiffError as exc:
        if args.format == "json":
            print(json.dumps({"schema_version": step_diff.SCHEMA_VERSION, "tool": "tolercad diff", "status": "error",
                              "exit_code": step_diff.EXIT_INPUT, "llm_calls": 0, "error": str(exc)}, indent=2))
        else:
            print(f"tolercad diff: error: {exc}", file=sys.stderr)
        return step_diff.EXIT_INPUT
    if args.format == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    elif args.format == "markdown":
        print(step_diff.format_markdown(report), end="")
    else:
        print(step_diff.format_text(report))
    return int(report["exit_code"])


def _run_render(args: argparse.Namespace) -> int:
    from dana.plugins.manufacturing import step_render

    try:
        result = step_render.render_step_svg(args.path, args.out, style=args.style, views=args.views,
                                             process=args.process, theme=args.theme, axis=args.axis,
                                             fail_on_dfm=args.fail_on_dfm)
    except step_render.StepRenderError as exc:
        print(f"tolercad render: error: {exc}", file=sys.stderr)
        return step_render.EXIT_INPUT
    dfm = result["dfm"]
    note = (f"; DFM {dfm['process']}: {dfm['status'].upper()}, {len(dfm['pins'])} pin(s)" if dfm else "")
    print(f"wrote {result['path']} ({result['style']} {result['views']}, {result['theme']}{note}) "
          f"-> exit {result['exit_code']}")
    return int(result["exit_code"])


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
    if args.command == "batch":
        return _run_batch(args)
    if args.command == "diff":
        return _run_diff(args)
    if args.command == "render":
        return _run_render(args)
    return 2  # unreachable: argparse rejects unknown subcommands


if __name__ == "__main__":
    raise SystemExit(main())
