# TolerCAD v1.2 launch posts and release commands

Founder/contact: Amirhosein Mohaddesi — [LinkedIn](https://www.linkedin.com/in/amohaddesi/)

**Media to attach.**
- **Print photos.** The four are in `website/public/images/prints/` (`t1_mounting_plate_print.jpg`, `t2_cable_clamp_print.jpg`, `t2_enclosure_print.jpg`, `t3_hole_spacing_fillets_print.jpg`; EXIF already stripped).
- **Architecture card.** `assets/tolercad_architecture_card.png` (1200 × 630; SVG source beside it).
- **Demo videos (v1.2.0).** 51-second demo: https://www.youtube.com/watch?v=IP4--HOX5jo · 3-minute headless Python/CLI tutorial: https://www.youtube.com/watch?v=oSQGgVCEXFg. On Reddit, X and LinkedIn, upload the local 51 s MP4 (`C:\Users\Amix\Desktop\TolerCAD_Launch_Videos\tolercad_v1.2.0_demo_50s.mp4`) natively and drop the 3-minute YouTube tutorial in the first comment or reply. The earlier 2-minute agent demo (https://www.youtube.com/watch?v=Mwp9sWo2o3Q) stays valid. A print-bed clip, if you have one, goes in `C:\Users\Amix\Desktop\TolerCAD_Print_Videos\ready_for_launch\` (kept outside git).

**Numbers used below** all come from [`RELEASE_v1.2.0.md`](RELEASE_v1.2.0.md), at `2eb93cf`, which gives each one's scope:
- 1,896 pytest tests passed, 3 skipped; 8/8 Playwright E2E; 5/5 Kobayashi Maru
- minimal local tool schema 977 / 1,000 tokens; 0/68 offline turns over 2,000; 0 tokens added in v1.2
- 7 printer profiles, including Prusa MK4S 0.4 and HF0.4
- 129 non-CAD files and 20,519 lines removed; 455 tracked files
- local `qwen2.5-coder:14b`: `t1_mounting_plate` 16/16 and `t2_motor_mount` 18/18 checks; `t3_face_cutout` still fails (48/52)
- TolerCAD's `.3MF` opened and sliced in PrusaSlicer 2.9.7 (56 × 100 × 35 mm at 100 %, flush on the bed, 175 layers, 25.64 g, 1h6m)

**Claims to keep accurate in every channel:**
- The **four v1.1 print-pack parts** are printed (photos above) but **not caliper-measured** yet.
- The **v1.2 demo bracket is not printed**: it is verified as a B-rep, a `.3MF` and sliced G-code only.
- **Only PrusaSlicer** has opened the `.3MF` by hand. OrcaSlicer, Bambu Studio and Cura are deferred until after v1.2.0, along with printing the bracket and taking caliper measurements.
- The demo bracket's bolt square is **34 mm after the Turn-2 edit**. A stock NEMA-17 uses **31 mm**, so never call that file a motor fit. The separate `t2_motor_mount` eval case uses the standard pattern.
- G-code presets ship for the **Prusa MK4S only**.

## Show HN

**Title:** Show HN: TolerCAD – deterministic FreeCAD pipeline where an LLM picks operations and code owns the numbers

**Post:**

TolerCAD is an open-source (AGPL-3.0) mechanical CAD and print-prep pipeline on headless FreeCAD 1.1.
- **What the model does:** chooses typed operations (box, face feature, boolean, fillet).
- **What code does:** parses every dimension, builds the B-rep, checks it (valid, closed, single solid, STEP round trip), runs a DFM gate, and packs parts onto `.3MF` plates under a per-job time cap.

v1.2 is mostly about not needing the model at all:
- **Headless, zero-LLM path.** A Python script can build a part, change `length` from 80 to 90 mm, and rebuild, export STEP/STL, check print readiness and pack a `.3MF` plate with 0 LLM calls. The same flow runs over REST (`/api/manufacturing/readiness`, `/pack-plate`, `/export-gcode`) and a CLI (`scripts/print_readiness.py check | recommend | pack`). Both examples are tested in CI.
- **G-code is gated.** It needs an explicit "this is my exact printer, nozzle and material" flag and a real slicer. The header is then checked for the printer model, nozzle and high-flow flag. TolerCAD never writes G-code itself.
- **Verified output.** The exported STEP reads back in FreeCAD as one valid, closed solid. TolerCAD's own `.3MF` opens in PrusaSlicer 2.9.7 at the right size (100 % scale, flush on the bed, no mesh warnings) and slices cleanly: 175 layers, 25.64 g, 1h6m on a Prusa MK4S.
- **A smaller repo.** I removed 129 files that weren't CAD (OS automation, voice, robotics export): 20,519 lines. 455 files remain.

The numbers: 1,896 tests pass; the tool schema sent to a small local model is 977 tokens; the offline agent evals record 0/68 turns over a 2,000-token budget.

The limits, up front:
- No part has been measured with calipers yet, and the v1.2 demo bracket hasn't been printed.
- PrusaSlicer is the only slicer the `.3MF` has been opened in by hand. OrcaSlicer, Bambu Studio and Cura come after v1.2.0.
- Built-in G-code presets cover the Prusa MK4S only.

- Repo and release notes: https://github.com/Tolerium/tolercad
- Site: https://tolerium.github.io/tolercad/
- 51-second v1.2.0 demo: https://www.youtube.com/watch?v=IP4--HOX5jo
- 3-minute headless Python/CLI tutorial: https://www.youtube.com/watch?v=oSQGgVCEXFg

**Founder comment (post right after submitting):**

Author here. The design rule is that the model never produces a number that ends up in geometry or a print estimate. It picks an operation and its arguments, and those arguments are parsed, validated and refused with a concrete fix when they're wrong. For example, a countersink without a radius is refused with "radius is half the through-hole diameter; countersink_diameter must be > 2 × radius".

The part I'd most like feedback on is the local-model path. On a 14B Qwen running locally on an 8 GB GPU:
- a 4-hole mounting plate passes all 16 checks;
- a NEMA-17 plate (pilot bore, bolt square, chamfer) passes all 18;
- a three-turn edit of a bored block still fails, with 2 solids on the last turn.

Most of the v1.2 work there is unglamorous. Arithmetic the model writes into JSON (`[40-15.5, 24-15.5]`) is evaluated by a strict numeric parser. A malformed call is retried. A minimal-profile turn that skips a requested fillet gets one nudge. None of it adds a token to the tool schemas.

If you print the benchmark parts, I'd really like your caliper numbers. The STLs, `.3MF` plates and a blank caliper checklist are in `tolercad-print-pack-v1.0.0.zip` on the v1.0.0 release: https://github.com/Tolerium/tolercad/releases/tag/v1.0.0

The 3-minute tutorial walks the zero-LLM path end to end (Python rebuild, readiness, plate packing, the G-code gate, PrusaSlicer check): https://www.youtube.com/watch?v=oSQGgVCEXFg

If your hardware team or print shop is automating headless CAD, DFM checks or G-code pipelines and wants to try a design-partner pilot, feel free to reach out.

## r/FreeCAD

**Suggested title:** Driving headless FreeCAD 1.1 from typed operations: v1.2 adds a zero-LLM Python/REST/CLI path

**Post:**

TolerCAD runs `FreeCADCmd` headless from typed operations, not arbitrary scripts.
- **Each operation is one checked step.** Box, feature on a face (holes, countersinks, slots, patterns), boolean, fillet or chamfer.
- **Every export is verified.** The result must be a valid, closed, single solid that survives a STEP round trip.
- **Edits are cheap.** Each call is recorded, so changing a parameter later replays the call log with no model in the loop.

New in v1.2:
- **A Python API for that replay.** `rebuild_session` and `parameter_table` let a script list a part's editable parameters (`0.length`, `Bored top 4-hole pattern.spacing_u`, …), change them, and rebuild.
- **The same path over REST and a CLI**, documented in `docs/headless_api.md`.
- **A bolt-pattern edit is one parameter change.** In the hard-object demo, Turn 2 moves four countersunk M3 holes from a 31 mm to a 34 mm square, and the volume is unchanged to 1e-10 mm³. That 34 mm file is a rebuild demo, not a NEMA-17 motor fit, since stock motors use 31 mm.

Verified so far: the exported `.3MF` of that bracket opens in PrusaSlicer 2.9.7 at 100 % scale, flush on the bed and with no mesh warnings, and slices into 175 layers.

Honest status:
- The bracket itself hasn't been printed.
- The four printed benchmark parts aren't caliper-measured yet; the nominals in the checklist were read back from each STEP's B-rep.
- OrcaSlicer, Bambu Studio and Cura imports come after v1.2.0.

Repo: https://github.com/Tolerium/tolercad · Site: https://tolerium.github.io/tolercad/

**Video:** upload the local 51-second MP4 (`C:\Users\Amix\Desktop\TolerCAD_Launch_Videos\tolercad_v1.2.0_demo_50s.mp4`) natively; put the 3-minute tutorial (https://www.youtube.com/watch?v=oSQGgVCEXFg) in the first comment.

**First comment:** 3-minute headless Python/CLI tutorial (real FreeCAD 1.1 + PrusaSlicer 2.9.7, 0 LLM calls): https://www.youtube.com/watch?v=oSQGgVCEXFg

## r/functionalprint (HOLD: not part of the v1.2.0 wave)

> **HOLD UNTIL PHYSICALLY PRINTED AND MEASURED.** This sub expects real prints and how they came out. Post it after the v1.2 bracket is printed and the parts have caliper numbers. Then attach those photos and replace the "What I haven't done yet" list with the measurements.

**Suggested title:** Open-source tool that turns a part description into a checked STEP, a .3MF plate and (only if you confirm your printer) G-code

**Post:**

I build TolerCAD for functional parts: brackets, clamps, enclosures, plates with bolt patterns.

What it does before anything reaches the printer:
- **DFM check on every export:** single watertight solid, minimum wall (1.2 mm threshold), overhang share, bed fit.
- **Print readiness for your printer and material:** time, grams, supports and brim, each with a reason. Every estimate is labelled slicer-verified or analytical.
- **`.3MF` plate packing under a per-job time cap.** I wrote this for a library with a 2-hour limit per print.
- **G-code only through a real slicer**, and only after you tick "this matches my exact printer, nozzle and material".

v1.2 adds a high-flow 0.4 mm nozzle profile for the Prusa MK4S, next to the standard 0.4 mm; seven printer profiles ship in total. On the HF nozzle the demo bracket slices in 44 min / 24.7 g, against 66 min / 25.6 g on the standard nozzle with its STRUCTURAL preset.

What I haven't done yet:
- **Calipers.** The parts are printed but not measured, so I can't tell you yet how close the holes come out.
- **Other slicers.** I've only opened the `.3MF` in PrusaSlicer. OrcaSlicer, Bambu Studio and Cura are next.

Repo: https://github.com/Tolerium/tolercad · 2-minute demo: https://www.youtube.com/watch?v=Mwp9sWo2o3Q

## r/LocalLLaMA

**Suggested title:** Getting a local 14B to finish real CAD parts without growing the tool schema: what actually helped

**Post:**

TolerCAD is a CAD agent with one rule: the model picks operations, code owns every number. For local models there's a minimal tool profile capped at 1,000 tokens; it's at 977.

On `qwen2.5-coder:14b` (Ollama, 8 GB RTX 2080 SUPER, real FreeCAD) the failures weren't context size. They were argument values and formats. What fixed them, without adding a schema token:
- **Arithmetic in tool-call JSON.** The model wrote `[40-15.5, 24-15.5]` as a position. A strict parser now evaluates only numbers and `+ − × ÷` with parentheses; anything else stays rejected and is never executed. A reply that still looks like an unparsed call is retried, and raw JSON never reaches the chat.
- **Radius vs diameter.** The prompt now says `radius = diameter / 2`, and the CAD state shows both.
- **A skipped feature.** When a minimal-profile turn ends without the fillet or chamfer the prompt asked for, the model gets exactly one nudge.
- **Flat rebuild args.** `{"0.length": 90}` is accepted as an override.

One run after those fixes (not a benchmark across seeds): a 4-hole mounting plate passed 16/16 checks and a NEMA-17 plate 18/18. It took 31 LLM calls in total, peaked at 977 tokens per call, and cost $0. A three-turn edit of a bored block still fails (48/52 checks, 2 solids on the last turn).

The whole manufacturing side (print readiness, plate packing, G-code gate) has 0 LLM calls and is scriptable headless in v1.2. Its output is checked outside the model: the STEP reads back in FreeCAD as one valid, closed solid, and the `.3MF` opens and slices cleanly in PrusaSlicer 2.9.7.

Repo: https://github.com/Tolerium/tolercad · Benchmarks: https://tolerium.github.io/tolercad/benchmarks

**Video:** upload the local 51-second MP4 (`C:\Users\Amix\Desktop\TolerCAD_Launch_Videos\tolercad_v1.2.0_demo_50s.mp4`) natively; put the 3-minute tutorial (https://www.youtube.com/watch?v=oSQGgVCEXFg) in the first comment.

**First comment:** 3-minute tutorial of the zero-LLM headless path (Python + CLI, real FreeCAD 1.1 and PrusaSlicer 2.9.7): https://www.youtube.com/watch?v=oSQGgVCEXFg

## X

Media for post 1: the local 51-second MP4 (`C:\Users\Amix\Desktop\TolerCAD_Launch_Videos\tolercad_v1.2.0_demo_50s.mp4`), uploaded natively (YouTube copy: https://www.youtube.com/watch?v=IP4--HOX5jo). The architecture card `assets/tolercad_architecture_card.png` is the fallback.

**Post 1:** TolerCAD v1.2: an open-source FreeCAD pipeline where the LLM picks operations and code owns every number. New: a zero-LLM Python/REST/CLI path from part to verified STEP to .3MF plate, which opens and slices cleanly in PrusaSlicer 2.9.7. 1,896 tests, 977-token tool schema for local models. https://github.com/Tolerium/tolercad

**Post 2 (reply):** Honest status: .3MF checked by hand in PrusaSlicer 2.9.7 only; OrcaSlicer, Bambu Studio and Cura come after v1.2.0. No caliper measurements yet, and the v1.2 demo bracket isn't printed. G-code presets: Prusa MK4S 0.4 and HF0.4.

**Post 3 (reply):** 3-minute walkthrough of the headless Python/CLI path, 0 LLM calls, real FreeCAD 1.1 + PrusaSlicer 2.9.7: https://www.youtube.com/watch?v=oSQGgVCEXFg

## LinkedIn

**Post:**

Media: the local 51-second MP4 (`C:\Users\Amix\Desktop\TolerCAD_Launch_Videos\tolercad_v1.2.0_demo_50s.mp4`), uploaded natively (YouTube copy: https://www.youtube.com/watch?v=IP4--HOX5jo). Fallback image: `assets/tolercad_architecture_card.png`.

**First comment:** 3-minute headless Python/CLI tutorial: https://www.youtube.com/watch?v=oSQGgVCEXFg

TolerCAD v1.2 is out. It's my open-source CAD project for mechanical parts. An LLM proposes the operations, and deterministic code owns every dimension, check and print estimate.

This release is mostly about removing the model from places it doesn't belong:
- **A headless, zero-LLM path.** A script, a REST call or the command line can build a part, change a dimension, rebuild, export STEP/STL, check print readiness and pack a `.3MF` plate without a single model call.
- **A focused codebase.** I removed 129 files that had nothing to do with CAD (20,519 lines), leaving 455.
- **Steadier small local models.** A local 14B model now completes a mounting plate (16/16 checks) and a NEMA-17 plate (18/18). A multi-turn edit still fails, and the release notes say so.
- **One more printer profile.** Prusa MK4S high-flow 0.4 mm, for seven in total.

The evidence and the limits are both public:
- 1,896 automated tests pass.
- Every exported STEP reads back in FreeCAD as one valid, closed solid.
- TolerCAD's `.3MF` opened at the right scale and sliced cleanly in PrusaSlicer 2.9.7.
- Still to come after v1.2.0: printing the demo bracket, caliper measurements of the printed parts, and hands-on checks in OrcaSlicer, Bambu Studio and Cura.

Code and release notes: https://github.com/Tolerium/tolercad
Product: https://tolerium.github.io/tolercad/

If your hardware team or print shop is automating headless CAD, DFM checks or G-code pipelines and wants to try a design-partner pilot, feel free to reach out.

Founder/contact: Amirhosein Mohaddesi — https://www.linkedin.com/in/amohaddesi/

## Release commands (PowerShell, repo root)

None of these have been run. They assume the GitHub CLI; install it once with `winget install --id GitHub.cli; gh auth login`.

1. Push `main`. Build, the website deploy and the Hugging Face sync run automatically. Watch Build:

   ```powershell
   git push origin main
   gh run watch --repo Tolerium/tolercad $(gh run list --repo Tolerium/tolercad --workflow build.yml --branch main --limit 1 --json databaseId -q '.[0].databaseId')
   ```

2. When Build is green, tag `v1.2.0` on that commit and push the tag on its own. The Release workflow runs the full suite, packages the engine and creates the release:

   ```powershell
   git tag -a v1.2.0 -m "TolerCAD v1.2.0" main
   git push origin v1.2.0
   gh run watch --repo Tolerium/tolercad $(gh run list --repo Tolerium/tolercad --workflow release.yml --limit 1 --json databaseId -q '.[0].databaseId')
   ```

3. Replace the auto-generated notes with the prepared ones:

   ```powershell
   gh release edit v1.2.0 --repo Tolerium/tolercad --title "TolerCAD v1.2.0" --notes-file docs/launch/RELEASE_v1.2.0.md
   ```

   To paste the notes by hand instead, copy them as UTF-8. Windows PowerShell 5.1 otherwise reads the file in the ANSI code page and mangles `—`, `≤`, `°` and `Ø`:

   ```powershell
   Get-Content docs\launch\RELEASE_v1.2.0.md -Raw -Encoding UTF8 | Set-Clipboard
   ```
