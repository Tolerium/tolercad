# <img src="assets/tolercad_icon.png" width="36" height="36" alt="" align="absmiddle"> TolerCAD — deterministic AI for mechanical CAD and manufacturing

[![Build](https://github.com/tolerium/tolercad/actions/workflows/build.yml/badge.svg)](https://github.com/tolerium/tolercad/actions/workflows/build.yml)
[![Docker headless CI](https://github.com/tolerium/tolercad/actions/workflows/docker_headless_ci.yml/badge.svg)](https://github.com/tolerium/tolercad/actions/workflows/docker_headless_ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL%203.0-blue.svg)](LICENSE)
[![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)](https://www.python.org/downloads/)

TolerCAD is a local-first AI-to-CAD pipeline that compiles validated JSON IR into headless FreeCAD/OpenCASCADE B-rep solids and assemblies, STEP/STL/3MF files, 2D blueprints, costed BOMs, standalone replayable macros, and verified PrusaSlicer G-code. Deterministic Python validates every tool call, verifies geometry to `1e-6` relative volume tolerance, and replays parameter edits with zero LLM calls. Since v1.3.0, the same engine also runs as a command-line CAD CI suite in one Docker image.

**[Live Project Site](https://tolerium.github.io/tolercad/)** · **[v1.3.0 Release Notes](docs/releases/v1.3.0.md)** · **[Headless CLI & API](docs/headless_api.md)** · **[Architecture](ARCHITECTURE.md)** · **[White Paper](docs/WHITE_PAPER.md)**

## v1.3.0: CAD CI for hardware teams

> **Release candidate.** `v1.3.0-rc1` is tagged and published as a GitHub pre-release; `v1.2.0` remains the latest stable release. The package reports `1.3.0-rc1` until `v1.3.0` is tagged.

```bash
docker run --rm ghcr.io/tolerium/tolercad:v1.3.0 doctor --strict
```

The `:v1.3.0` tag is published when the final release is tagged. Until then, use the release candidate, which is public and pulls anonymously (about 1.48 GB compressed). `doctor --strict` exits 0 in it:

```bash
docker run --rm ghcr.io/tolerium/tolercad:v1.3.0-rc1 doctor --strict

# check your own STEP file (the image's working directory is /workspace)
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/workspace" ghcr.io/tolerium/tolercad:v1.3.0-rc1 \
  dfm part.step --process cnc_3axis_aluminum --strict
```

Every command below makes **0 LLM calls** and no network calls. It measures the exact **FreeCAD 1.1.3 B-rep** (OpenCASCADE), never a mesh approximation or a mock engine.

| Command | What it answers | Exit codes |
|---|---|---|
| `tolercad doctor [--strict] [--json]` | Is this machine ready? Python, FreeCAD 1.1 with a headless `Part.makeBox` probe, PrusaSlicer and its presets, OrcaSlicer presets (read only), profiles, writable folders. Read-only, never opens a GUI. | 0 ready · 1 a required check failed (or any warning, with `--strict`) |
| `tolercad dfm part.step --process cnc_3axis_aluminum\|metal_lpbf_316l` | Can this be milled or printed in metal? CNC: internal corner radii, hole diameter and depth ratio, pocket ratio, thin walls, ±Z tool access. LPBF: trapped powder, down-skin overhangs, thin walls, channels, build envelope. | 0 pass · 1 fail (or warn, with `--strict`) · 2 unreadable part |
| `tolercad diff old.step new.step [--process ...] --format markdown` | What changed between two revisions? Bounding box, volume, area, topology counts, holes matched by axis, and DFM regressions. Markdown goes straight into `$GITHUB_STEP_SUMMARY`. | 0 diff ran · 1 DFM regression with `--fail-on-regression` · 2 invalid input |
| `tolercad batch --session s.json --variants v.csv --out dir` | Does every variant of a parametric part still build and pass? Rebuilds each CSV/JSON row (or DFM-checks a folder of STEP files), writing STEP, STL, readiness, optional `.3mf` plates and SVGs, and a SHA-256 manifest. Byte-identical across runs on the same platform. | 0 all pass · 1 a variant fails or errors (or warns, with `--strict`) · 2 invalid input |
| `tolercad render part.step --out part.svg [--process ...]` | What does it look like, and where are the problems? A third-angle 2x2 blueprint from FreeCAD's `TechDraw.projectEx` hidden-line removal, headless with no GPU or Xvfb, with numbered DFM pins. Byte-reproducible. | 0 SVG written · 1 DFM fail with `--fail-on-dfm` · 2 invalid input |

### Blueprint output, unedited

![tolercad render: 3-axis CNC DFM blueprint of a deliberately unmachinable block, with six numbered red and amber pins for sharp internal corners, a 1.2 mm hole, a 12.5:1 hole depth ratio and a 0.5 mm wall](docs/assets/cnc_unmachinable_dfm.dark.svg)

*`tolercad render --style blueprint --views quad --theme dark --process cnc_3axis_aluminum` on the Docker CI's deliberately unmachinable block: three sharp internal corners, a 1.2 mm hole (warning), its 12.5:1 depth ratio and a 0.5 mm wall, each pinned in all four views.*

More sheets from the same command: [metal LPBF with a sealed powder void and a 25° overhang](docs/assets/lpbf_sealed_overhang_dfm.dark.svg) (`--process metal_lpbf_316l`) and the [stock 31 mm NEMA-17 faceplate passing CNC DFM with no pins](docs/assets/nema17_31mm_faceplate.dark.svg) ([`examples/nema17_bracket/`](examples/nema17_bracket/README.md)). All three are regenerated byte for byte on real FreeCAD 1.1.3 by `python scripts/make_readme_assets.py` (`--check` compares them with the committed copies).

### `tolercad diff --format markdown` on a pull request

The same block compared with a clean, machinable part (excerpt of the [full output](docs/assets/diff_cnc_clean_vs_unmachinable.md)). With `--fail-on-regression` this diff exits 1 and fails the job:

<!-- diff-snippet:start -->
**Result: CHANGED, DFM cnc_3axis_aluminum: 4 regression(s), 0 improvement(s) -> exit 0**

Overall pass -> **fail**: 4 regression(s), 0 improvement(s), 3 unchanged

| Check | Old | New | Old measured | New measured | Transition |
|---|---|---|---:|---:|---|
| `internal_corners` | pass | fail | 3 mm radius | 0 mm radius | **REGRESSION** |
| `hole_diameter` | pass | warn | 5 mm | 1.2 mm | **REGRESSION** |
| `hole_depth_ratio` | pass | fail | 0.8 depth:diameter | 12.5 depth:diameter | **REGRESSION** |
| `thin_walls` | pass | fail | 4 mm | 0.5 mm | **REGRESSION** |
<!-- diff-snippet:end -->

A copy-paste GitHub Actions workflow that runs `batch` and `diff` on every pull request lives in [`examples/cad_ci/`](examples/cad_ci/README.md).

### Safety posture

- **FFF G-code is machine-gated.** G-code is written only with `--i-confirm-machine-match` (you confirm the exact printer, nozzle and material), and only by a real slicer: PrusaSlicer, or OrcaSlicer 2.5.4 for `bambu_p1s_x1c`, `bambu_a1_mini` and `voron_2_4_300`. TolerCAD never writes G-code itself.
- **CNC and metal LPBF never get G-code.** For `cnc_3axis_aluminum` and `metal_lpbf_316l`, TolerCAD hands over a STEP file and a DFM report only. G-code is refused unconditionally in the CLI, `batch`, the REST API and the Python pipeline, even with `--i-confirm-machine-match`.
- **Every finding says how it was measured.** `exact_brep` comes from the B-rep itself; `sampled_screen` is a ray screen (for example, CNC tool access), not a full simulation.
- **The container runs unprivileged.** The image's default user is non-root (uid 4242), it runs as any `--user` uid, and its build fails unless `import Part, TechDraw` works and `doctor --strict` passes.

### Verification & Honest Scope

- **Tests:** 2,328 pytest tests (2,320 passed, 8 skipped in the latest full local run on Windows with FreeCAD 1.1.3), plus 8 Playwright E2E UI tests. The suite needs no model server, GPU or API key.
- **Linux Docker CI:** every push builds the image on GitHub's Linux runners and runs, as non-root users: `doctor --strict`, the single-part pipeline, `dfm` (CNC and LPBF pass and fail parts, with G-code refusal), `diff`, `render`, a `batch --render` run whose second pass must be byte-identical, and the NEMA-17 faceplate's CNC batch.
- **GHCR:** `ghcr.io/tolerium/tolercad:v1.3.0-rc1` was published by the tag's CI run, is public, and pulls anonymously. `doctor --strict` exits 0 in it. No `latest` tag was published for the release candidate.
- **OrcaSlicer boundary:** OrcaSlicer 2.5.4 has been live-sliced on Windows in PLA only, on `bambu_p1s_x1c`, `bambu_a1_mini` and `voron_2_4_300`. PETG, ABS, ASA and TPU are profile-validated, not sliced live. OrcaSlicer's packed `.opc` profile caches are not decoded: point `DANA_ORCA_PROFILES_DIR` at the matching official `resources/profiles`, and TolerCAD fails closed unless every vendor version matches. OrcaSlicer is not in the Docker image.
- **Reproducibility:** `batch` and `render` outputs are compared run to run on the same platform (Windows, and Linux in Docker). Hashes are not compared across platforms.

### Physical caliper log

**Pending.** No physical measurement has been logged yet. This table will be filled in from real digital-caliper readings on the Prusa MK4S prints before `v1.3.0` is tagged. Until then, every result above is digital (B-rep and slicer) only.

| Part (Prusa MK4S, 0.20 mm PLA) | Nominal (CAD) | Measured | Status |
|---|---|---|---|
| NEMA-17 faceplate, pilot bore | D22.50 mm | — | Pending (not printed yet) |
| NEMA-17 faceplate, M3 hole pitch | 31.00 mm | — | Pending (not printed yet) |
| Mounting plate | 100 × 60 × 5 mm | — | Pending (printed, not measured) |
| Cable clamp | 50 × 20 × 15 mm | — | Pending (printed, not measured) |
| Enclosure | 80 × 60 × 33 mm | — | Pending (printed, not measured) |
| Hole spacing + fillets | 120 × 50 × 8 mm | — | Pending (printed, not measured) |

---

[![TolerCAD v1.2.0 51-second demo: Python rebuild to FreeCAD 1.1 B-rep, .3MF plate and PrusaSlicer 2.9.7 G-code with 0 LLM calls](https://img.youtube.com/vi/IP4--HOX5jo/maxresdefault.jpg)](https://www.youtube.com/watch?v=IP4--HOX5jo)
*v1.2.0 demo (0:51): headless Python rebuild → real FreeCAD 1.1 B-rep → `.3MF` plate → machine-gated PrusaSlicer 2.9.7 G-code, 0 LLM calls.*

▶ **[3-minute headless Python/CLI tutorial](https://www.youtube.com/watch?v=oSQGgVCEXFg)**: build, rebuild, check print readiness, pack and slice from a script or the command line. (Earlier agent demo, 1:55: [prompt → FreeCAD solid → Prusa MK4S G-code](https://www.youtube.com/watch?v=Mwp9sWo2o3Q).)

### By the Numbers (Verified Against Repo)

| Metric | Verified Value | Implementation Detail |
|---|---|---|
| **Typed agent tools** | **80 schema tools** (85 handlers; 49 FreeCAD) | Headless FreeCAD/OpenCASCADE modeling & assembly with atomic `.bak` subprocess rollback and `manifold3d` clearance checks |
| **Tool-schema payload** | **10,336 → 1,846 tokens** (`≤ 1,850` ceiling) | Phase-gated WebSocket agent loop (`0 / 68` offline eval turns over `2,000`; `977`-token minimal local profile) |
| **Automated test suite** | **2,328 pytest + 8 Playwright E2E** | Blocking CI/CD suite (8 skipped, no live model/GPU required) plus Linux Docker CI + AST boundary, incremental dead-code, and coverage gates |
| **Geometry verification** | **`1e-6` relative tolerance** | Unit-tested B-rep solid volume checks (`1e-9` live vs. macro replay parity) + deterministic DFM & PrusaSlicer dry-run gate |
| **Parameter rebuilds** | **0 LLM calls** | Recorded Universal CAD IR replays edits, DFM checks, `.3MF` plate packing, blueprints, and BOMs deterministically |

The internal Python package remains `dana` in v1.0 for stability; public branding does not change module imports, CLI entrypoints, or `DANA_*` environment variables.

| | |
|---|---|
| **Stack** | Python 3.11 · FastAPI + WebSockets · React/TypeScript (Tauri desktop shell) · FreeCAD (headless `FreeCADCmd`) · `manifold3d` · PrusaSlicer · Ollama · Jinja2 |
| **Models** | Cloud: DeepSeek (primary), Gemini, OpenRouter, Groq · Local: `qwen2.5-coder:14b` (tools), `qwen2.5vl:7b` (vision) |
| **Tests** | 2,328 pytest tests (2,320 passed, 8 skipped) in the latest full local run, blocking in CI · 8 Playwright E2E UI tests against a mock backend · 12-case live-model benchmark |

---

## New in v1.1: brand-agnostic print readiness and `.3MF` plate packing

All four benchmark parts have now been printed on a Prusa MK4S in 0.20 mm PLA (photos on the [product page](https://tolerium.github.io/tolercad/product); caliper measurements not logged yet). v1.1 turns what that print run taught into code, with no LLM call and no tool-schema growth:

- **Printer and material profiles** ([`profiles.py`](dana/plugins/manufacturing/profiles.py)): seven bundled printers (Prusa MK4S, Prusa MK4S High Flow `prusa_mk4s_hf`, Bambu P1S/X1C and A1 mini, Voron 2.4, UltiMaker S7, generic Marlin) and five materials, plus your own JSON/YAML profiles. Printers are ranked per part by bed fit, enclosure need and time cap.
- **Print readiness** ([`readiness.py`](dana/plugins/manufacturing/readiness.py), [`slicer_backends.py`](dana/plugins/manufacturing/slicer_backends.py)): time, filament, cost, supports (an overhang's reach from what it builds on), brim and an orientation hint. Each estimate says whether a real slicer verified it or it is analytical (within 2.0 % of real MK4S slices on the four parts).
- **Plate packing** ([`plate_packer.py`](dana/plugins/manufacturing/plate_packer.py)): parts are packed onto the fewest plates that fit the bed and an optional per-job time cap (e.g. a 2-hour library limit) and written as standard `.3MF`. G-code is exported only after you confirm the exact machine, and only through a real slicer.
- **In the app:** a Print Readiness card in the DFM drawer, backed by `/api/manufacturing/*`; switching printer, material or layer sends no WebSocket frame. From the shell: `python scripts/print_readiness.py check|recommend|pack`. For full headless CLI, REST, and zero-LLM Python usage, see [`docs/headless_api.md`](docs/headless_api.md) and [`examples/`](examples/).

Full notes: [`docs/launch/RELEASE_v1.1.0.md`](docs/launch/RELEASE_v1.1.0.md).

---

## 1. Deterministic agentic routing across cloud and local models

**Problem.** A multi-step CAD session mixes very different turns. Some make precise geometry calls, where a wrong argument corrupts the model. Others are cheap bookkeeping, such as a catalog lookup. Letting "whatever model is configured" handle every turn wasted money and let small local models slip wrong parameters into the geometry.

**Solution.** Each turn's model chain is a **pure function of config plus turn state**, with no randomness and no LLM-judged routing:

- **Declarative fleet** ([`routing_config.yaml`](routing_config.yaml), parsed by [`dana/core/llm_router.py`](dana/core/llm_router.py)). Each entry is a provider, model, priority, context window and cost. API keys are referenced by env-var name and never stored in the file.
- **Fit-based selection.** An entry is eligible only if `context_window × safety_margin` fits the turn's estimated token count. Eligible entries are tried in priority order, with a configured terminal fallback (local Qwen) always last.
- **Turn classification, in a fixed order of precedence:**
  1. *Full-local override* (`allow_cloud: false`) returns only Ollama entries, with no silent escape to the cloud.
  2. *Admin/introspection turns* (the last tool call was a catalog or discovery lookup) prefer the local model, which saves cloud quota.
  3. *Geometry-precision turns* **exclude** local models entirely. Small local models were confirmed live to hallucinate tool-argument names on these calls.
  4. A *Planning-Phase Cloud Lock* in [`dana/core/react_dispatch.py`](dana/core/react_dispatch.py) pins Turn 0 (`create_plan`) to a cloud model.
- **`.env` outranks the fleet's priorities.** An explicit `DANA_CLOUD_PROVIDER` puts that provider's entries first (so `openrouter` is never skipped for the paid priority-1 DeepSeek entry), `DANA_OPENROUTER_MODEL` supplies the OpenRouter model and its fallback list, and `DANA_FREE_ONLY=true` drops every priced entry. A full build of the mounting-plate prompt on `nemotron-3-super:free` cost $0.00.
- **Failure accounting.** A failed entry is reported (`report_fleet_entry_failure`) and the chain falls through to the next one. The whole router can be removed: without the YAML file, the legacy `.env` resolution runs unchanged.

In practice, DeepSeek handles planning and geometry, local Qwen handles bookkeeping and full-offline mode, and every routing decision can be reproduced from config.

## 2. Multimodal-to-CAD pipeline: image → Sketch Constraint Graph → deterministic resolver → FreeCAD IR → macro

**Problem.** Vision models are good at recognizing *what* is in a drawing and bad at *how big* it is. A 7B VLM returns JSON that is structurally valid but numerically wrong: all-zero boxes, invented part IDs.

**Solution.** The VLM only reads; it never places anything or does arithmetic. Every step that turns a reading into numbers is deterministic code:

1. **Sketch Constraint Graph** ([`dana/plugins/vision/sketch_constraints.py`](dana/plugins/vision/sketch_constraints.py), [`image_analysis.py`](dana/plugins/vision/image_analysis.py)). The VLM fills a typed graph: a base kind (plate, L-bracket, flange, spacer, enclosure), its features (holes, slots, cutouts, fillets, chamfers, standoffs) and pattern names, and each dimension callout's *text* attached to a target such as `holes.diameter`. The graph has no coordinate fields, and unknown fields are refused. One repair pass gets the validation errors. Reading tries a local model first and falls back to the cloud.
2. **Deterministic resolver** ([`dana/plugins/vision/sketch_resolver.py`](dana/plugins/vision/sketch_resolver.py)). Code parses each callout (`4x Ø4.5 THRU`, `M4`, `PCD 60`, fractions, inches) and applies ISO 273 clearances to thread sizes. It places corner, bolt-circle and linear patterns, and checks every feature against the part, keeping at least max(1 mm, half the hole) of material at edges and between holes. A missing or contradictory value becomes a question for the user, not a guess. EasyOCR ([`ocr_grounding.py`](dana/plugins/vision/ocr_grounding.py)) reads the printed numbers from the standard views and flags a disagreement with the resolved size.
3. **Build as ordinary calls.** `build_part_from_sketch` runs the resolver's steps through the normal tools, so they are recorded like the model's own calls: editable in the Parameters tab, rebuildable and exported in the macro. Four end-to-end tests run on real FreeCAD: an M4 plate, an L-bracket, a PCD 60 flange, and an under-constrained sketch that asks before building. `python scripts/sketch_eval.py` runs three committed sketch images through the same path to the DFM gate (3/3); `--live` reads them with your vision model and scores the graph.
4. **Universal CAD IR** ([`dana/plugins/freecad/ir.py`](dana/plugins/freecad/ir.py)). One step-dict schema (`box`, `cylinder`, `boolean`, edge ops, …) is shared by three consumers that used to generate FreeCAD script text separately: live tool execution, session replay, and the composite-skill compiler.
5. **Macro export** ([`dana/plugins/freecad/py_export.py`](dana/plugins/freecad/py_export.py) + [`templates/macro_export.py.jinja2`](dana/plugins/freecad/templates/macro_export.py.jinja2)). The session's call log, including boolean cut/union/intersect steps, is rendered into one standalone `.py` macro that rebuilds the part in stock FreeCAD.
6. **Visual self-check** ([`dana/tools/cad_vision.py`](dana/tools/cad_vision.py)). After every mutating CAD call, the viewport is captured headlessly and a VLM reads it back, so the agent checks what it actually built.

No GPU? Set `DANA_VISION_MOCK_FALLBACK=1`. When no vision model is reachable, the pipeline then continues on a clearly flagged placeholder blueprint (`"mocked": true`) instead of stopping. It is off by default because it is fabricated geometry.

## Working on a part

What a chat session gives you besides the conversation:

- **Zero-token parametric rebuilds** ([`dana/plugins/freecad/rebuild.py`](dana/plugins/freecad/rebuild.py)). Every CAD call is recorded and replayed through the same Universal CAD IR the macro export uses. The Parameters tab lists the model's dimensions; change one and Apply & Rebuild re-runs the recorded steps with no LLM call, exports, and re-runs the DFM gate. The same edit is an API call: `GET /api/parametric/{session_id}` returns the parameters and DFM report, `POST /api/parametric/{session_id}/rebuild` applies `{"overrides": {...}}` and returns the new preview, report and parameters. On FreeCAD the steps render into a scratch document that replaces the live one only on success; on the mock engine (CI, the hosted demo) the call log is replayed through the mock driver.
- **Turn 2 knows what turn 1 built.** Every CAD turn's prompt carries a ≤200-token "Current CAD model" block: the objects with their bounding boxes and the editable parameters with their current values, including Parameters-tab edits made since. "Make the hole radius 6 mm" becomes one `update_cad_parameters` call through the same rebuild, not a new build — checked live on OpenRouter's free tier at $0.00.
- **Every export is DFM-checked** ([`dana/plugins/manufacturing/dfm.py`](dana/plugins/manufacturing/dfm.py)). An STL or STEP export carries a deterministic pass / warn / fail report: one valid, closed B-rep solid, a watertight single-island mesh, build-volume fit (220 × 220 × 250 mm by default), minimum wall thickness, overhang share, and a slicer dry run with print time and filament grams when PrusaSlicer, Orca or CuraEngine is installed. The Deliverables bar shows it as a DFM chip; click it for each check (B-rep validity, single solid, watertight mesh, minimum wall and where, overhang share, build volume, slicer). On the 12 benchmark reference parts it passes 9 and warns on 3, and a real PrusaSlicer 2.9.7 (found in its per-user Windows install) slices all 12 with no stability issues, at 14 min to 2 h 12 min and 4 to 32 g each (`python scripts/calibrate_dfm.py`).
- **Sketches stay editable.** A part built from a sketch (`analyze_reference_design`, then `build_part_from_sketch`) is recorded like any other, so a misread dimension is fixed in the Parameters tab for 0 tokens and the macro exports the corrected value.
- **Deliverables bar.** One-click macro (`.py`, with a provenance header listing the editable parameters and how many LLM calls vs. free rebuilds built it), STEP/STL, the 2D blueprint (SVG view, PDF and DXF downloads) and a costed BOM with tip-over stability — none of them cost tokens.
- **Sessions survive restarts** ([`dana/api/session_state.py`](dana/api/session_state.py)). The plan, object registry, topology, call log and token/cost totals are saved with the chat, and the FreeCAD document is snapshotted with its SHA-256; resuming restores both. Approvals, auto-approve and API keys are never written to disk.
- **Real-time streaming.** Replies stream token by token; Stop interrupts the model's HTTP stream itself, not just the display.
- **The hosted demo checks parts too** ([`dana/platform/mock.py`](dana/platform/mock.py)). Without FreeCAD (the Hugging Face Space, Linux CI) the trimesh mock engine still answers `query_topology` (faces, edges, bounding box, volume), `check_printability` (the same report and bed settings as on FreeCAD) and `validate_assembly_collisions` (exact mesh overlap and clearance via manifold3d), builds real pipe and helix sweeps, draws dimensioned 2D blueprints (PDF, SVG and DXF, projected from the mesh with silhouettes and dashed hidden lines) and exports STEP as a faceted B-rep that FreeCAD reads back as the same solid. Only per-part drawing sheets still need FreeCAD.
- **Deleting a chat deletes its files.** Its document, meshes, exports, BOMs and print checks go with it.

## 3. CI/CD with a blocking test pipeline

**Problem.** An earlier deploy broke even though CI was green, because CI only imported a single module. The fix was to make CI run the real code in the same kind of environment it ships to.

**Solution** ([`.github/workflows/build.yml`](.github/workflows/build.yml)):

- **Full pytest suite as a blocking job:** 2,320 tests passed and 8 skipped in the latest full local run (JUnit XML). It runs on Python 3.12 under `xvfb`, with `--strict-markers` and a per-test timeout. Failures are parsed out of the JUnit XML into GitHub `::error` annotations, so they show on the PR without opening the log.
- **Space smoke test.** It imports `app.py` from the exact payload `deploy/stage_space.sh` ships, with the pinned Gradio version.
- **Frontend build.** It runs the same `tsc && vite build` that Vercel runs.
- **Gated deploy.** The Hugging Face sync runs on `workflow_run` only after Build succeeds.
- **Headless environment isolation** ([`tests/conftest.py`](tests/conftest.py)). Every module-level path into `freecad_output/`, `exports/` or `agent_workspace/` is redirected to the test's `tmp_path` (found by sweeping the loaded modules, so a new one is covered automatically), every per-session registry is cleared before and after each test, and the run fails if the real workspace changed at all. They block mid-test `.env` reloads (a real leak that once overrode test env vars) and force auto-approve and context distillation off. `DANA_HEADLESS=true` and `DANA_OS_DRY_RUN=1` keep FreeCAD's GUI and physical input out of CI. The hand-run scripts (`scripts/run_e2e_cad.py`, `run_kobayashi_maru.py`, ...) use the same sweep through [`scripts/scratch_workspace.py`](scripts/scratch_workspace.py): a temp workspace and scratch session by default, `--keep-artifacts` to keep them.
- **No live dependencies.** LLM and VLM providers are patched at the call site, and OS/hardware calls go to fakes or dry-run mode. The suite needs no model server, GPU, or API key.
- **Offline agent evals** ([`tests/evals/`](tests/evals)). Seven canonical CAD tasks run through the real ReAct loop and gates with a scripted model on the mock engine: a primitive plus topology check, a plate with holes and a chamfer, a boolean cut, an assembly's manufacturing verdict (colliding and fixed), a zero-token rebuild, a two-turn edit (UI rebuild between turns, then `update_cad_parameters`) and a sketch build whose OCR misread is fixed for 0 tokens and drawn as a blueprint. Each records turns, the tool-schema token high-water mark per FSM phase, self-correction retries and geometry checks against hand-computed values. Subprocesses and network access are blocked while they run. They're part of pytest (about 5 s); `python scripts/run_offline_evals.py` prints the scorecard. They caught the wrap-up turn after a finished plan offering 10,336 tokens of tool schemas (more than a local model's 8k context); every turn of every phase is now held to the 2,000-token budget (observed peaks: planning 1,490 / 1,521, executing 1,846 / 1,850, validating 1,806 / 1,850, wrap-up 1,764 / 1,850; `0 / 68` turns over 2,000), and any turn over it fails the suite.
- **Live-model benchmark** ([`scripts/live_check.py`](scripts/live_check.py), [`tests/evals/live_cases.py`](tests/evals/live_cases.py)). Twelve parts in three tiers (baseline parts; multi-feature parts such as an enclosure with standoffs, lip and cutout; two- and three-turn revisions such as thickening walls or re-spacing holes while keeping fillets) run through the real loop with a real model, OpenRouter's free tier by default or a local Ollama/OpenAI-compatible server. Every turn is scored by code: each LLM call within the 2,000-token tool budget, the final solids (from the call log) measured for extents, volume, solid count, through-holes, hole sizes and positions in a cross-section and point probes, and STEP/STL exports that FreeCAD reads back as valid solids. Each case also has a scripted reference solution that pytest plays offline, so every assertion is known to be satisfiable. Results go to a table and a JSON report (`reports/live_eval/`). `python scripts/live_check.py --tier 1`; see `--help`. With `--engine freecad` every CAD call runs on real headless FreeCAD, and each turn is scored on the real OpenCASCADE B-rep: valid, closed, single solid, exact volume, and fillets and chamfers present as faces. All 12 reference solutions pass there too, after fixes for three places where the mock had been more lenient than the kernel. On real FreeCAD at $0.00, the free `nemotron-3.5-lightning` passes 2 of 9 smoke runs. The larger free `nemotron-3-ultra-550b-a55b`, now the default, passes 6 of 6. Its full runs scored **9 of 12** (Phase 15), **7 of 12** (Phase 16) and **11 of 24** with two runs per case (Phase 17), where 5 of the 12 cases passed in one run and failed in the other: a single run cannot rank code versions. Pooled, it passes 27 of 48 case runs. The same code and kernel score 2/9 or 6/6 on the same three cases depending on the model. Fully air-gapped on a local Ollama (8 GB GPU, every call on localhost, every prompt within a 5,500-token budget), `qwen2.5-coder:14b` and `:7b` each pass 1 of the 3 smoke cases with the minimal single-part tool profile (977 schema tokens, no planning step) and RC4's face-origin hints (the 7b was 0 of 3 in RC3, where 15 of its 22 failed calls gave hole centres from the plate's corner), while the free cloud model passes the same cases on the same code (2 of 3 in one RC4 run, the third passing on a re-run) ([white paper §5.3](docs/WHITE_PAPER.md); RC1's earlier local figures were mostly cloud calls, corrected there).
- **Browser tests** ([`tests/e2e/`](tests/e2e)). Playwright drives the real UI against the real server with the mock CAD engine, a scripted model and a throwaway workspace ([`tests/e2e/mock_backend.py`](tests/e2e/mock_backend.py)): streaming, the cost bar, macro export, the BOM popover, a parametric rebuild and a 2D blueprint drawn on the mock engine. Run with `cd frontend && npm run test:e2e` (from PowerShell on Windows).

## 4. Context management: 2,000-character rolling core memory

**Problem.** The agent keeps a persistent "core memory" of user preferences, project constraints and learned workflows. It is injected into *every* system prompt and survives restarts. Nothing limited its size, so over weeks of use it would grow without limit into every turn's context.

**Solution** ([`dana/plugins/memory/core_memory.py`](dana/plugins/memory/core_memory.py)):

- **Disk-backed.** Memory is a flat JSON key→value store under the agent workspace. Corrupt or foreign content reads back as "no memory" instead of crashing a turn.
- **Rolling FIFO eviction.** Once the *rendered* block exceeds 2,000 characters, the least recently *written* sections are evicted first. Write order is kept on disk on purpose: sorting keys would have silently turned FIFO into alphabetical eviction.
- **Safety rules.** It never evicts down to zero sections, and it re-applies the cap at render time for files written before the cap existed.
- **Live view.** Updates are broadcast over WebSocket to the UI's Memory Viewer.

---

## Architecture

```mermaid
flowchart TD
    A["Prompt / Orthographic Sketch<br/>React + Tauri UI · WebSocket /ws/chat"] --> B["Phase-Gated Agent Loop<br/>dana/core/react_dispatch.py · 10,336 → 1,846 tokens<br/>Deterministic LLM Router (Cloud / Local Ollama)"]
    B --> C["Deterministic Python Validator & Resolver<br/>80 Typed Tools · Sketch Constraint Graph · Universal CAD IR"]
    C --> D["Headless FreeCAD / OpenCASCADE Kernel<br/>Subprocess Isolation · Atomic .bak Rollback · manifold3d Clearance"]
    D --> E["DFM Gate & Print Readiness<br/>1e-6 Volume Check · Wall / Overhang · PrusaSlicer Dry Run"]
    E --> F["Verified Deliverables<br/>STEP · STL · 3MF Plates · 2D PDF/SVG/DXF · Costed BOM · PrusaSlicer G-Code · .py Macro"]
    F -. "Zero-LLM Parametric Rebuild<br/>Parameters UI / REST API → Replay CAD IR (0 tokens)" .-> D
```

*Every CAD operation compiles from validated JSON IR (`dana/plugins/freecad/ir.py`) rather than arbitrary LLM-written scripts, and every session call log replays deterministically for zero-token parameter edits and standalone FreeCAD macro export.*

## Run it locally

Requires Python 3.11, [FreeCAD](https://www.freecad.org/downloads.php) 1.0+, [Ollama](https://ollama.com/), and Node 20+ for the UI.

```bash
git clone https://github.com/tolerium/tolercad.git && cd tolercad
python -m venv .venv && source .venv/bin/activate     # Windows: .\.venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env                                   # OLLAMA_URL defaults to http://localhost:11434
cp routing_config.yaml.example routing_config.yaml     # optional: enables the deterministic router

ollama pull qwen2.5-coder:14b                          # local tool-calling fallback
ollama pull qwen2.5vl:7b                               # local vision (or set DANA_VISION_MOCK_FALLBACK=1)

(cd frontend && npm install)
./launch_dana.sh                                       # Windows: powershell -File launch_dana.ps1
```

With no cloud keys set, TolerCAD runs fully locally on Ollama. Add `DEEPSEEK_API_KEY` (or another provider's key) to `.env` to enable cloud routing.

Run the test suite (no GPU, model server or API key needed):

```bash
DANA_HEADLESS=true DANA_OS_DRY_RUN=1 python -m pytest
cd frontend && npx playwright install chromium && npm run test:e2e   # UI tests, no FreeCAD or API key (PowerShell on Windows)
```

A two-minute walkthrough of the pipeline is scripted in [`DEMO_SCRIPT.md`](DEMO_SCRIPT.md) and recorded on [YouTube](https://www.youtube.com/watch?v=Mwp9sWo2o3Q).

## Repository map

| Path | What lives there |
|---|---|
| `dana/api/` | FastAPI server, WebSocket chat protocol, sessions, parametric & manufacturing REST endpoints |
| `dana/core/` | Phase-gated ReAct loop, deterministic LLM router, model providers, tool profiles, context management |
| `dana/plugins/freecad/` | Headless FreeCAD engine, Universal CAD IR, Jinja2 templates, parametric rebuild, macro & TechDraw export |
| `dana/plugins/manufacturing/` | DFM gate, 7 printer profiles, print readiness, `.3MF` plate packing, costed BOM & stability checks |
| `dana/plugins/hardware/` | PrusaSlicer CLI integration & Moonraker/Klipper printer dispatch |
| `dana/plugins/vision/` | Sketch Constraint Graph, deterministic ISO 273 resolver, OCR cross-check |
| `dana/plugins/memory/` | Persistent 2,000-character FIFO core memory |
| `frontend/` | React + TypeScript UI (Tauri desktop shell) |
| `website/` | Static Astro project site (`tolerium.github.io/tolercad/`) |
| `tests/` | 2,328 pytest tests (`tests/e2e/` Playwright; `tests/evals/` offline & live agent evals) |
| `docs/` | Architecture notes ([`ARCHITECTURE.md`](ARCHITECTURE.md)), white paper ([`docs/WHITE_PAPER.md`](docs/WHITE_PAPER.md)), headless API ([`docs/headless_api.md`](docs/headless_api.md)) |
| `examples/` | Runnable zero-LLM headless Python & REST pipeline scripts |

## Author & Links

Built by **Amirhosein Mohaddesi** (Tolerium) — [Project Site](https://tolerium.github.io/tolercad/) · [Repository](https://github.com/tolerium/tolercad) · [GitHub (@AmirMohaddesi)](https://github.com/AmirMohaddesi) · [LinkedIn](https://www.linkedin.com/in/amohaddesi) · [CV (PDF)](https://amirmohaddesi.github.io/CV_Amirhosein.pdf)

## License

[AGPL-3.0](LICENSE). See [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md).
