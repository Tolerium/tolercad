**By Tolerium** · AGPL-3.0 · [`Tolerium/tolercad`](https://github.com/Tolerium/tolercad) · since [v1.1.0](https://github.com/Tolerium/tolercad/releases/tag/v1.1.0)

v1.1 gave the UI a print-readiness card and `.3MF` plate packing. v1.2 makes the same deterministic pipeline scriptable without the UI or a model, cuts the repository down to the CAD and manufacturing product, and fixes the argument errors that kept a local 14B model from finishing simple parts. It adds no tool-schema token: the minimal local profile is still 977 of its 1,000-token budget.

## Highlights

- **Headless, zero-LLM workflow** ([`docs/headless_api.md`](https://github.com/Tolerium/tolercad/blob/v1.2.0/docs/headless_api.md)). It covers three entry points:
  - **Python.** `dana.plugins.freecad.rebuild` exposes `rebuild_session` and `parameter_table`. A script builds a part, lists its editable parameters, changes one (`0.length` 80 → 90 mm) and rebuilds with 0 LLM calls. It then exports STL and STEP with the DFM report, checks print readiness and packs `.3MF` plates.
  - **REST.** These endpoints need no model:
    - `GET /api/health`
    - `GET /api/manufacturing/profiles`
    - `POST /api/manufacturing/readiness`
    - `POST /api/manufacturing/pack-plate`
    - `POST /api/manufacturing/export-gcode` (machine-gated)
  - **CLI.** `scripts/print_readiness.py profiles | check | recommend | pack`, plus `scripts/launchers/launch_api_server.py` for a headless server.
  - Two runnable examples are tested in CI: [`examples/headless_python_pipeline.py`](https://github.com/Tolerium/tolercad/blob/v1.2.0/examples/headless_python_pipeline.py) and [`examples/headless_rest_manufacturing.py`](https://github.com/Tolerium/tolercad/blob/v1.2.0/examples/headless_rest_manufacturing.py) (`--in-process` runs the REST flow through FastAPI's `TestClient`, so no server is needed). Both write only to their own temp or `--out-dir` workspace, on the real FreeCAD engine and on the mock engine alike.
- **Seven bundled printer profiles.** The Prusa MK4S now has a **high-flow 0.4 mm nozzle** profile (`prusa_mk4s_hf`), built from PrusaSlicer 2.9.7's bundled `Original Prusa MK4S HF0.4 nozzle` presets, next to the standard 0.4 mm `prusa_mk4s`.
  - The other five are unchanged: Bambu Lab P1S/X1C, Bambu Lab A1 mini, Voron 2.4 (300 mm), UltiMaker S7 and a generic Marlin bed slinger.
  - The G-code check now also compares the high-flow flag: `M862.1 … F1` and `nozzle_high_flow = 1` must match the selected profile.
- **A CAD-only repository.** Everything outside mechanical CAD and manufacturing is gone:
  - the OS, web-research and image-to-3D plugins;
  - the coder plugin and the voice stack;
  - robotics URDF export, its viewer and the simulation wrapper;
  - dead scripts, pre-CAD documents, unused site assets and a legacy vault.

  That is **129 files removed** and **20,519 lines net** (`8e79e7d` → `f6e6e3c`), leaving **455 tracked files**. The AST boundary baseline shrank with it: 16 known core → plugin edges, and CI fails on any new one.
- **Public TolerCAD naming.** User-facing copy now says TolerCAD throughout. The internal Python package is still `dana`, and every CAD and manufacturing `DANA_*` variable is unchanged (eight removed legacy variables are listed in the Compatibility note below).

## Local-model reliability (no schema growth)

These fixes target the failure modes recorded with `qwen2.5-coder:14b` on 8 GB of VRAM. Each one lives in the server or the tool bridge, not in the tool schemas.

- **Tool-call JSON repair.** Small models write arithmetic into arguments (`[40-15.5, 24-15.5]`) or wrap a call in tags, fences or prose. A strict parser now evaluates only numeric literals and `+ − × ÷`, with parentheses and unary minus. It never executes anything else, and it unwraps the call. A reply that still looks like an unparsed tool call is retried, and raw JSON never leaks into the chat.
- **Countersink hint.** The refusal now says that `radius` is half the through-hole's diameter, and the mock engine gives the same message.
- **Minimal-profile missing-feature guard.** If a turn ends without an operation the prompt asked for (union, fillet, chamfer, cut), the model gets one bounded nudge. Negations and parameter-edit turns are respected.
- **Flat rebuild overrides.** `update_cad_parameters({"0.length": 90})` is coerced to the nested `overrides` form. An unknown parameter id gets an "unknown parameter" error.
- **Radius vs diameter.** The minimal CAD prompt states `radius = diameter / 2`, and the CAD state block shows each radius with its diameter.
- **Plan and tool loading** (stress-test fixes). A CAD tool whose plan task has closed is refused with "call `create_plan` first" instead of a "Loaded" that looped. A `positions` edit is refused with the pattern's `spacing_u` / `spacing_v` ids. The streamed reply's tail always arrives before the final message.

> **About the v1.1.0 tag.** The v1.1.0 notes describe the stress-test fixes above (`dd7cfea`, `9322a47`, `1335f01`, `fb86d7f`), but those commits landed on `main` after the `v1.1.0` tag. v1.2.0 is the first tagged release that contains them, along with the HF0.4 profile.

**Live result** (real FreeCAD, `qwen2.5-coder:14b` through Ollama, minimal profile, at `d6d5585`):

| Case | Result | Checks |
|---|---|---:|
| `t1_mounting_plate` | pass (4 LLM calls) | 16 / 16 |
| `t2_motor_mount` (NEMA-17 plate: pilot bore, bolt square, chamfer) | pass (6 LLM calls) | 18 / 18 |
| `t3_face_cutout` (three-turn edit) | **fail**: 2 solids on turn 3 | 48 / 52 |

The run made 31 LLM calls, the largest tool schema was 977 tokens, no call went over budget, and it cost $0. This is one run on one machine, not a benchmark across seeds. Multi-turn edits on a local 14B model remain the open problem.

## Verified results

| Check | Result | Scope |
|---|---:|---|
| pytest | **1,896 passed · 3 skipped · 0 failed** | Full suite at `2eb93cf` under CI's flags, Windows, real FreeCAD 1.1 and PrusaSlicer 2.9.7. Fewer tests than v1.1.0's 2,097 because the removed plugins took their tests with them |
| Line coverage of `dana/` | **80.50 %** Windows · **76.95 %** Linux CI | CI floor 59 %. Linux runs the mock engine, Windows the real one |
| Build (GitHub Actions) | green on `2eb93cf` | Verify on Ubuntu/macOS/Windows, full pytest, architecture gates, frontend build, HF Space import smoke test |
| Minimal local tool schema | **977 / 1,000** tokens | `test_rc3_tool_profile.py`; also the per-call peak in the live run above |
| Offline agent evals | **7 / 7** tasks · **0 / 68** turns over 2,000 tool-schema tokens | Peaks: planning 1,490 · executing 1,846 · validating 1,806 · done 1,764 |
| Kobayashi Maru | **5 / 5** | Scripted adversarial gauntlet on the mock engine |
| App end-to-end (Playwright) | **8 / 8** | Against the mock backend in a throwaway workspace |
| Architecture boundary | **16** baselined core → plugin edges, 0 new | `scripts/ci/check_boundaries.py` |
| Third-party `.3MF` open | PrusaSlicer 2.9.7: **pass** | See below |

### `.3MF` check in PrusaSlicer 2.9.7 (hands-on)

The unmodified `tolercad_nema17_bracket.3mf`, as written by TolerCAD's plate exporter (1 object, 7,720 triangles, millimetres), opened in PrusaSlicer 2.9.7 with:

- Size [World] **56 × 100 × 35 mm** at 100 % scale, Inches unchecked (the 100 × 56 mm part, turned 90° on the plate);
- Position 125, 105, 17.5 mm (Z = 0.00 mm, flush with the bed);
- no mesh or scale warnings.

It sliced cleanly into **175 layers** on Original Prusa MK4S 0.4 nozzle · 0.20mm STRUCTURAL · Generic PLA at 15 % infill: **25.64 g / 8.60 m**, 1h6m in normal mode and 1h10m in stealth mode. On the high-flow nozzle, the CLI's machine-gated export (`pack … --printer prusa_mk4s_hf --gcode --i-confirm-machine-match`) produces 43m 58s / 24.69 g with `nozzle_high_flow = 1`.

This bracket is the hard-object demo **after its Turn-2 edit**, which moved the four countersunk holes from a 31 mm to a **34 mm** square. A stock NEMA-17 motor uses the 31 mm pattern, so this file demonstrates the zero-LLM rebuild, not a motor fit.

All five exported STEP files used here (this bracket and the four v1.1 print-pack parts) read back in headless FreeCAD 1.1 as valid, closed, single solids.

## Deferred verification (after v1.2.0)

These checks are not part of v1.2.0 and are next:

- **Third-party GUI slicers.** Opening TolerCAD's `.3MF` in **OrcaSlicer**, **Bambu Studio** and **UltiMaker Cura**. Until then, compatibility rests on the 3MF core specification, an independent reader (trimesh) and the PrusaSlicer check above. The OrcaSlicer backend is tested against a scripted CLI only.
- **A physical print of this bracket.** The HF0.4 G-code is ready, but the part has not been printed.
- **Caliper measurements.** No printed part has been measured yet, including the four v1.1 print-pack parts that were printed on a Prusa MK4S. The DFM wall and overhang thresholds therefore remain uncalibrated against measured parts.

## Known limitations

- **G-code out of the box covers the Prusa MK4S only** (standard and high-flow 0.4 mm). The high-flow profile uses Prusa's 0.20 mm SPEED preset, because there is no STRUCTURAL preset for that nozzle, and it has no TPU preset. Other printers export `.3MF` for their own slicer.
- **`print_readiness.py pack --gcode` without `--i-confirm-machine-match`** prints the refusal for each plate but still exits 0. Scripts should read the output, not just the exit code.
- **Local models and multi-turn edits.** See the `t3_face_cutout` row above.

## Compatibility note

The internal package is still `dana`, and every CAD and manufacturing tool, schema and `DANA_*` variable from v1.1 still works.

The removed modules (the OS/web/voice/robotics plugins and URDF export) are gone, not deprecated. Eight variables that belonged to them, or were already unused, are no longer read:
- `DANA_PERSONA`
- `DANA_PIPER_VOICE`
- `DANA_PIPER_LENGTH_SCALE`
- `DANA_VAULT_PORT`
- `DANA_CASCADE_MODEL`
- `DANA_CASCADE_EXTERNAL`
- `DANA_REASONER_MODEL`
- `DANA_VISION_MODEL`

Pin v1.1.0 if you depended on any of them.
