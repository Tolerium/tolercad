# Headless CLI, REST & Python API Reference

This reference covers TolerCAD's zero-LLM, headless engineering interfaces: the command-line tools, the FastAPI REST endpoints, and the deterministic Python pipeline.

## 1. Overview & Environment

- **Internal package & env vars:** The Python package name remains `dana` and environment variables keep the `DANA_*` prefix.
- **Headless execution:** Set `DANA_HEADLESS=true` so FreeCAD runs strictly via `FreeCADCmd` with no GUI window (`scripts/launchers/launch_api_server.py` sets `DANA_HEADLESS=true` by default if unset).
- **Deterministic zero-LLM boundary:**
  - CAD geometry executes only through typed operations and validated Universal CAD IR compilation (`dana/plugins/freecad/ir.py`) into FreeCAD B-rep (`RealFreeCADEngine`) or the trimesh fallback (`MockFreeCADEngine`). TolerCAD never executes arbitrary LLM-written FreeCAD scripts.
  - Print readiness, DFM checks, `.3MF` plate packing, and machine-gated ASCII `.gcode` export run deterministically via `dana/plugins/manufacturing/` using analytical models or an installed slicer (e.g. PrusaSlicer 2.9.7 / OrcaSlicer).
- **Windows execution note:** Invoke `.venv\Scripts\python.exe` directly rather than `.venv\Scripts\*.exe` console launchers (whose embedded shebangs break if the repository folder is moved or renamed). Run PowerShell (not Git Bash), pass `-Encoding UTF8` when reading/writing UTF-8 files in Windows PowerShell 5.1, and set `$env:PYTHONUTF8 = "0"` before live FreeCAD pytest runs.

### Verify your setup (`tolercad doctor`)

```powershell
.venv\Scripts\python.exe -m dana doctor           # [OK]/[WARN]/[FAIL] table with copy-paste fixes
.venv\Scripts\python.exe -m dana doctor --json    # machine-readable: status, checks[] (name, status, version, path, detail, remediation)
.venv\Scripts\python.exe -m dana doctor --strict  # CI gate: also exit 1 on any [WARN] (e.g. missing PrusaSlicer)
```

Read-only and deterministic (0 LLM calls, no network): checks Python/TolerCAD versions, a FreeCAD 1.1 headless `FreeCADCmd` probe, which CAD engine builds will use, PrusaSlicer with its vendor presets (OrcaSlicer informational), bundled printer profiles, `DANA_HEADLESS`, and temp/export writability. Exit `0` when required checks (Python, FreeCAD, profiles, temp dir) pass, else `1`. After `pip install -e .` the same command is `tolercad doctor`; from Python, use `dana.doctor.run_doctor()`.

### Run with Docker (zero local FreeCAD/PrusaSlicer setup)

The repo's `Dockerfile` builds a headless `linux/amd64` image with FreeCAD 1.1.3 (conda-forge), PrusaSlicer 2.9.x (Ubuntu 26.04 archive), and TolerCAD (`pip install .[headless]`). The build itself fails unless `tolercad doctor --strict` passes.

```bash
docker build -t tolercad .
docker run --rm tolercad                                   # = tolercad doctor
docker run --rm tolercad doctor --strict --json            # CI gate, exit 0/1

# Full zero-LLM pipeline (B-rep -> STEP/STL -> readiness -> .3MF -> machine-gated G-code) into ./out
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/out:/out" \
  --entrypoint python tolercad /opt/tolercad/examples/headless_python_pipeline.py \
  --out-dir /out --gcode --confirm-machine-match --json

# Your own script, with a read-only input folder
docker run --rm -v "$PWD/parts:/in:ro" -v "$PWD/out:/out" --entrypoint python tolercad /in/my_script.py
```

The image sets `DANA_HEADLESS=true`, `DANA_CAD_ENGINE=real` (explicit; native Linux also auto-selects the real engine whenever `freecadcmd` is found, and `DANA_CAD_ENGINE=mock` forces the trimesh mock), and `DANA_WORKSPACE=/workspace`, so runtime folders (`agent_workspace/`, `exports/`, `freecad_output/`) are created in a writable `/workspace` rather than next to the installed package. `/workspace` and `/out` accept any `--user`; a host uid with no `/etc/passwd` entry in the image (which would crash FreeCAD 1.1) is handled with the bundled `libnss-wrapper`. On Windows PowerShell, use `-v "${PWD}/out:/out"` and drop `--user`.

**CI:** `.github/workflows/docker_headless_ci.yml` builds the image on GitHub's Linux runners and logs its size (the `docker images` figure, the unpacked root filesystem and the image content size, as a run annotation and in the job summary) and its largest layers. As a non-root `--user` it runs `doctor --strict`, the single-part pipeline, `tolercad dfm` (CNC and metal LPBF, with `--gcode` refused), `tolercad diff` (a part against itself, then a CNC DFM regression that must exit 1), `tolercad render` (a blueprint with DFM pins rendered once as the runner's uid and once as uid 4242, and the two SVGs must be byte-identical) and a `tolercad batch --render` of `examples/cad_ci` run twice; the two runs' manifests must be byte-identical.

**Published image:** for a pushed `v*` tag only, and only after all of those checks pass, it publishes `ghcr.io/tolerium/tolercad:<tag>`, plus `latest` for tags that are not prereleases. For example: `docker pull ghcr.io/tolerium/tolercad:v1.3.0`.

---

## 2. Headless CLI

> **Packaging note:** `pyproject.toml` ships one console entrypoint, `tolercad` (`dana.cli:main`, also `python -m dana`), with the `doctor`, `dfm`, `batch`, `diff` and `render` subcommands. Invoke the scripts below directly with `.venv\Scripts\python.exe` (Windows) or `python` (Linux/macOS).

### CNC & Metal LPBF DFM Pre-flight (`tolercad dfm`)

```powershell
tolercad dfm --list-processes                                  # built-in processes and thresholds
tolercad dfm part.step --process cnc_3axis_aluminum            # 3-axis CNC, 6061-T6, tool axis +Z
tolercad dfm part.step --process metal_lpbf_316l --json        # metal LPBF, 316L, build direction +Z
tolercad dfm part.step --process cnc_3axis_aluminum --axis -z --strict --threshold wall_warn_mm=2.0
```

It runs deterministic checks on the part's real FreeCAD 1.1 B-rep, with 0 LLM calls and no network access.
- **CNC:** sharp or tight internal corners, small or deep holes, pocket depth against corner radius, thin walls, and a 3-axis access/undercut screen.
- **Metal LPBF:** sealed powder-trapping voids, down-skin overhangs, thin walls, small channels, and the build envelope (250 x 250 x 300 mm by default).

Each finding reports `method: "exact_brep"` (read from the B-rep: radii, axes, edge angles, shells, planar face gaps) or `method: "sampled_screen"` (rays or normals from sample points: a screen, not a CAM collision or thermal simulation).

Exit codes:
- `0`: pass, or warn without `--strict`.
- `1`: fail, warn with `--strict`, or any `--gcode` request.
- `2`: the part could not be analysed.

The Python API is `dana.plugins.manufacturing.process_dfm.analyze_step(path, process, axis="+z", thresholds=None, strict=False)`. It returns the same JSON report as `--json`, with keys `schema_version`, `process`, `status`, `gcode_allowed: false`, `llm_calls: 0`, `engine`, `part_summary` and `findings[]`. To check a part from a CAD session, export it to STEP first and pass that file.

**G-code export: BLOCKED (STEP + DFM report only).** TolerCAD never generates CNC toolpaths or metal-laser G-code, even with `--i-confirm-machine-match`. Hand the `.STEP` and the DFM report to a machine shop, or load them into certified CAM or build-prep software (Mastercam, Fusion CAM, EOSPRINT, Magics).

### Batch Builds & Manufacturing Manifest (`tolercad batch`)

```powershell
# rebuild a saved parametric session once per variant row (real FreeCAD 1.1, 0 LLM calls)
tolercad batch --session session.json --variants variants.csv --out out --pack --render
tolercad batch --session session.json --variants variants.json --out out --process cnc_3axis_aluminum --strict
tolercad batch --session session.json --variants variants.csv --out out --printer prusa_mk4s_hf --gcode --i-confirm-machine-match
# DFM-check every STEP file under a folder (recursive), or listed files
tolercad batch --step-dir cad/step --process metal_lpbf_316l --out out --json
tolercad batch --step a.step --step b.stp --process cnc_3axis_aluminum --out out
```

- **Session:** a session saved by TolerCAD (`agent_workspace/data/sessions/<id>.json`, which keeps its CAD call log under `state.call_log`), `{"call_log": [...]}`, or a bare call-log list.
- **Variants:**
  - CSV: a `variant_id` column plus one column per parameter id (`0.length`, `1.radius`, as in the Parameters tab / `GET /api/parametric/{id}`). A blank cell keeps the session's value.
  - JSON: a list, or `{"variants": [...]}`, of `{"variant_id": "...", "0.length": 90}` or `{"variant_id": "...", "overrides": {...}}`.
  - Every row is checked with the rebuild's own validation before anything is built. An unknown id, a non-number, a value of 0 or less, or a duplicate or unsafe `variant_id` exits `2` and names the row.
- **Per variant:** each variant is rebuilt from the call log into a fresh document (`rebuild_session`) and exported, then checked:
  - FFF: STEP, STL, `.3mf` with `--pack`, and G-code with `--gcode --i-confirm-machine-match`, which goes through the same machine-gated `export_gcode`; plus the print-readiness status, including the slicer estimate.
  - CNC / metal: STEP plus `dfm_report.json`, checked by the Slice 2A B-rep profile (`evaluate_facts`).
  - Bounding box and volume come from the exported STEP's exact B-rep.
  - Output goes to `--out/variants/<variant_id>/`.
- **Previews (`--render`, any process):** one isometric SVG per variant, `variants/<id>/<id>.svg`. It is drawn from the same FreeCAD tessellation the B-rep checks read: back faces are culled, hidden triangles are found by ray tests and painted first, and there is a fixed light. It is listed with its SHA-256 in `artifacts[]` (`kind: "svg"`) and linked from a Preview column in `manifest.md`. It has no timestamps or random ids, so identical inputs give byte-identical SVGs. It is a picture for review, not a drawing: no hidden lines, no dimensions.
- **Isolation:** a variant that fails to rebuild, export or analyse is recorded as `error` and the batch continues.
- **`manifest.json`** (`schema_version: 1`):
  - top level: `tool`, `llm_calls: 0`, `engine` (FreeCADCmd version), `process`, `printer` / `material` / `layer_height_mm` (FFF), `inputs[]` (SHA-256 of the session, variant table or STEP inputs), `parameters` (editable ids, labels, base values), `summary` (`total`, `passed`, `warned`, `failed`, `errored`), `gcode` policy, `exit_code`;
  - `variants[]`: `variant_id`, applied `parameters`, `status`, `bbox_mm`, `size_mm`, `volume_mm3`, `dfm` counts and issues, or `readiness` + `slicer`, and `artifacts[]` (`path`, `bytes`, `sha256`).
- **`manifest.md`:** a GitHub-ready table (variant, parameters, size, volume, status, key warnings or failures, artifact paths with 12-character SHA-256 prefixes) to paste into a PR or `$GITHUB_STEP_SUMMARY`.
- **Reproducible:** the manifest has no timestamps and no absolute paths. STEP header and `.3mf` entry timestamps are fixed to `SOURCE_DATE_EPOCH` (default 0; `.3mf` entries cannot go below 1980), so identical inputs give byte-identical STEP, STL, `.3mf` and manifests. G-code keeps the slicer's own header timestamp.
- **Exit codes:**
  - `0`: all variants pass (warnings are allowed without `--strict`).
  - `1`: a variant failed or errored, warned with `--strict`, or `--gcode` was requested for CNC / metal. That request is refused, with STEP + DFM report only.
  - `2`: invalid input or configuration, or FreeCADCmd not found. Nothing is built.
- **Python API:** `dana.plugins.manufacturing.batch.run_batch(out_dir, session=..., variants=..., process="fff", ...)` or `run_batch(out_dir, step_dir=..., process="cnc_3axis_aluminum")` returns `BatchResult(manifest, exit_code, ...)`. It raises `BatchInputError` for exit-2 cases.
- **GitHub Actions:** see [`examples/cad_ci/`](../examples/cad_ci/README.md) for a copy-paste "CAD CI" workflow. On every PR it runs both modes with `--render` in the TolerCAD Docker image, publishes `manifest.md` to the job summary and uploads all outputs. It also has a commented-out step that runs `tolercad diff --format markdown` on each modified STEP file against the PR base.

### STEP Geometry & DFM Regression Diff (`tolercad diff`)

```powershell
tolercad diff old.step new.step                                      # geometry + hole deltas, text
tolercad diff old.step new.step --format markdown >> $env:GITHUB_STEP_SUMMARY
tolercad diff old.step new.step --process cnc_3axis_aluminum --fail-on-regression --format json
tolercad diff old.step new.step --process metal_lpbf_316l --axis -z --tol-mm 0.05
```

Both parts are read once each on real FreeCAD 1.1 B-rep (`brep_facts`), with 0 LLM calls and no network access.
- **Geometry:** bounding box X / Y / Z, volume, surface area and solid / shell / face / edge counts, each with `old`, `new`, `delta`, `delta_pct` and `changed`, plus the SHA-256 and size of both files. A length counts as changed beyond `--tol-mm` (default 0.01 mm). Area and volume count as changed beyond what the old bounding box gains when each dimension grows by `--tol-mm`. Counts must match exactly.
- **Holes:** full-360-degree concave cylinders are paired when their axes are parallel and the axis lines lie within `--tol-mm`. Each pair is `unchanged` or `modified` (`diameter`, `depth`, `position` along the axis), and the rest are `added` or `removed`. A hole that moves sideways by more than the tolerance shows as removed plus added, with both positions.
- **DFM (`--process`):** the `tolercad dfm` checks (`evaluate_facts`) run on both parts, and each check is classified:
  - `regression`: pass -> warn, pass -> fail, warn -> fail, or a worse measured value on a check that already fails;
  - `improvement`: fail -> warn / pass, or warn -> pass;
  - `unchanged`: otherwise.
- **Frame:** both parts are compared in their own model coordinates, turned so `--axis` is +Z. They are not re-aligned to each other.
- **Output:** JSON (`schema_version: 1`; `identical`, `identical_files`, `geometry`, `holes`, `dfm`, `regression`, `exit_code`), text, or GitHub Markdown (`--format markdown`). Files are named by base name, and there are no timestamps or machine paths, so the same inputs give byte-identical output.
- **Exit codes:**
  - `0`: the diff ran, and no DFM regression was found with `--fail-on-regression`.
  - `1`: a DFM regression under `--fail-on-regression`.
  - `2`: invalid input, an unreadable STEP, FreeCADCmd not found (there is no mock fallback), or `--fail-on-regression` without `--process`.
- **Python API:** `dana.plugins.manufacturing.step_diff.diff_steps(old, new, process=None, tol_mm=0.01, axis="+z", fail_on_regression=False)` returns the JSON report and raises `StepDiffError` for exit-2 cases. `format_markdown(report)` and `format_text(report)` render it.

### SVG Engineering Previews (`tolercad render`)

```powershell
tolercad render part.step --out part.svg                                   # dark 2x2 blueprint sheet
tolercad render part.step --out part.svg --process cnc_3axis_aluminum      # + numbered DFM pins and legend
tolercad render part.step --out part.svg --theme light --views front       # one orthographic view
tolercad render part.step --out part.svg --style shaded --process metal_lpbf_316l --axis -z
tolercad render part.step --out part.svg --process cnc_3axis_aluminum --fail-on-dfm   # exit 1 on DFM fail
```

One FreeCADCmd run reads the exact B-rep and writes a vector SVG. It uses 0 LLM calls and no network, Qt GUI, Xvfb, OpenGL or GPU, and works on Windows and in the Docker image as a non-root uid.
- **`--style blueprint`** (default): hidden-line removal by `TechDraw.projectEx`. Visible edges are solid, hidden edges are faint dashed lines, and tangent (smooth) edges are thin.
  - `--views quad` (default) lays out Top / Isometric / Front / Right as a third-angle 2x2 sheet. Front, Top and Right share one scale; the isometric view has its own. `--views front|top|right|iso` gives a single view.
  - The title block shows the part name, X x Y x Z mm, volume, solid / shell / face counts, the DFM status, and a scale bar.
- **`--style shaded`**: the flat-shaded isometric preview that `tolercad batch --render` writes (`--views iso` only).
- **`--theme dark|light`**: dark is charcoal with orange labels (default); light is white with dark ink.
- **DFM pins (`--process`):** `evaluate_facts` runs once. Up to 3 locations per failing or warning check become numbered red (fail) or amber (warn) pins at their true 3D positions, projected into every view. A legend lists each check with its pin numbers, measured value, count and method (`exact_brep` / `sampled_screen`). A check with no location is listed as `[-]`.
- **Frame:** the part is turned so `--axis` is +Z, the same as `tolercad dfm`. Front looks from -Y, Top from +Z, Right from +X, and Isometric from (+X, -Y, +Z).
- **Determinism:** the output has no timestamps, no machine paths (only the file's base name) and fixed number formatting, so the same STEP gives a byte-identical SVG.
- **Exit codes:**
  - `0`: the SVG was written, even when the part fails DFM.
  - `1`: a DFM `fail` under `--fail-on-dfm`.
  - `2`: invalid options, an unreadable or missing STEP, FreeCADCmd not found (there is no mock fallback), or `--fail-on-dfm` without `--process`.
- **Python API:** `dana.plugins.manufacturing.step_render.render_step_svg(step_path, out_path=None, *, style="blueprint", views=None, process=None, theme="dark", axis="+z", fail_on_dfm=False)` returns `{svg, path, style, views, theme, engine, dfm, llm_calls, exit_code}` and raises `StepRenderError` for exit-2 cases.
- **FreeCAD 1.1 notes:** the old `Drawing` module (`Drawing.projectToSVG`) does not exist in FreeCAD 1.1. `TechDraw.projectEx` runs headless in `FreeCADCmd` without loading `FreeCADGui`, but it picks its own in-plane axes. TolerCAD therefore rotates a copy of the part so each view's right / up / toward-viewer axes become X / Y / Z, then projects along +Z.

### Print Readiness & Plate Packing (`scripts/print_readiness.py`)

```powershell
# List the 7 bundled printers, 5 materials, and any custom profiles
.venv\Scripts\python.exe scripts/print_readiness.py profiles

# Check print readiness for one or more STL/3MF/OBJ parts
# Exit codes: 0 = ready, 1 = needs_attention, 2 = not_printable
.venv\Scripts\python.exe scripts/print_readiness.py check part.stl `
  --printer prusa_mk4s --material pla --layer 0.20 --mode auto --json

# Rank bundled printers for a part under an optional per-job time cap (minutes)
.venv\Scripts\python.exe scripts/print_readiness.py recommend part.stl `
  --material abs --layer 0.20 --max-time 110 --json

# Pack one or more parts (optionally path:quantity) into .3MF build plates
.venv\Scripts\python.exe scripts/print_readiness.py pack part_a.stl part_b.stl:2 `
  --printer prusa_mk4s --material pla --layer 0.20 --spacing 6.0 `
  --max-time 120 --out plates

# Also slice each packed plate into ASCII .gcode (requires a real slicer + explicit confirmation)
.venv\Scripts\python.exe scripts/print_readiness.py pack part_a.stl:2 `
  --printer prusa_mk4s --material pla --layer 0.20 --out plates `
  --gcode --i-confirm-machine-match
```

| Subcommand | Exact flags & defaults |
|---|---|
| `profiles` | *(no flags)* — lists all bundled printers (`prusa_mk4s`, `prusa_mk4s_hf`, `bambu_p1s_x1c`, `bambu_a1_mini`, `voron_2_4_300`, `ultimaker_s7`, `generic_marlin_220`), 5 materials (`pla`, `petg`, `abs`, `asa`, `tpu`), and any custom profile load errors. |
| `check <paths...>` | `--printer prusa_mk4s`, `--material pla`, `--layer 0.20`, `--mode auto\|slicer\|analytical` (default `auto`), `--json` |
| `recommend <path>` | `--material pla`, `--layer 0.20`, `--max-time <float\|None>`, `--json` |
| `pack <paths...>` | Accepts `path` or `path:quantity`; `--printer prusa_mk4s`, `--material pla`, `--layer 0.20`, `--spacing 6.0`, `--max-time <float\|None>`, `--out plates`, `--gcode`, `--i-confirm-machine-match` |

### OrcaSlicer Backend (Bambu P1S / A1 mini, Voron 2.4)

`bambu_p1s_x1c`, `bambu_a1_mini` and `voron_2_4_300` are sliced by OrcaSlicer (PrusaSlicer serves the Prusa profiles; neither backend ever borrows the other's presets). OrcaSlicer is optional. Without it, these printers get analytical estimates, and G-code export answers `no_slicer` with the reason.

```powershell
# 1. Install OrcaSlicer from https://github.com/OrcaSlicer/OrcaSlicer/releases and point at its CLI
#    (only needed if it is not auto-detected):
$env:DANA_ORCA_PATH = "C:\Program Files\OrcaSlicer\orca-slicer.exe"
#    Linux:  ./OrcaSlicer_Linux_AppImage_*.AppImage --appimage-extract
#            export DANA_ORCA_PATH="$PWD/squashfs-root/bin/orca-slicer"
#    macOS:  export DANA_ORCA_PATH="/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"
# 2. OrcaSlicer 2.5+ packs its vendor presets into binary <Vendor>.opc caches. Unless your build
#    ships the raw JSON profiles, fetch them from the official source at the SAME release tag
#    as the installed binary (Help > About). This is the same on Windows, Linux and macOS:
git clone --depth 1 --branch v2.5.4 --filter=blob:none --sparse https://github.com/OrcaSlicer/OrcaSlicer.git orca-src
git -C orca-src sparse-checkout set resources/profiles
$env:DANA_ORCA_PROFILES_DIR = "$PWD\orca-src\resources\profiles"   # export DANA_ORCA_PROFILES_DIR=... on Linux/macOS
tolercad doctor        # [OK] orcaslicer: presets verified for ... (binary not executed by doctor)
```

- **Profiles:** read from the install's `resources/profiles` (next to the exe, in the macOS bundle, in an extracted AppImage, or under `share/OrcaSlicer`). Set `DANA_ORCA_PROFILES_DIR` (or `DANA_ORCA_PROFILE_DIR`) to override.
  - **OrcaSlicer 2.5+ packs vendor presets** into one binary cache per vendor (`BBL.opc`, `Voron.opc`, `OrcaFilamentLibrary.opc`, magic `ZCRO`), built by Orca's `generate_system_cache`. This is not specific to Windows: a 2.5+ build on any platform can ship the packed caches instead of the JSON tree. The format is undocumented, and TolerCAD does not decode it.
  - **When no raw JSON is bundled**, the standard setup on every platform is `DANA_ORCA_PROFILES_DIR` pointing at `resources/profiles` of the official source at the matching release tag. Until then, `tolercad doctor` reports `[WARN] orcaslicer` and names the cache. TolerCAD detects either layout: a build that does bundle the JSON tree needs no override.
  - **Where this was observed:** the packed caches were seen on the OrcaSlicer 2.5.4 Windows installer. Linux and macOS 2.5+ builds have not been inspected here.
  - JSON from outside the install is used only when each vendor index's `version` equals the vendor version in the installed cache's header (for example `BBL.json` `02.08.00.16` and `BBL.opc` `2.8.0.16` for OrcaSlicer 2.5.4). A different, missing or unreadable version fails closed and names both versions.
  - Each machine, process and filament preset is located through Orca's vendor index (`BBL.json`, `Voron.json`, `OrcaFilamentLibrary.json`) and flattened through its `inherits` chain.
  - It must be compatible with the machine under Orca's `compatible_printers` rule. A `compatible_printers_condition` TolerCAD cannot evaluate fails closed.
  - The machine preset's nozzle and printable area must match the TolerCAD printer profile.
- **Materials:** PLA, PETG, ABS, ASA and TPU, each with candidate presets.
  - The P1S uses `Bambu PLA Basic @BBL P1S 0.4 nozzle`, never the X1C-only preset.
  - The A1 mini uses its `@BBL A1M` presets.
  - Voron, and the other P1S materials, use Orca's `Generic * @System` filaments.
  - The preset actually used is reported in `machine.slicer_presets`.
- **Gates, in order:**
  1. CNC / metal process ids are always refused.
  2. `confirm_machine_match` / `--i-confirm-machine-match` is required.
  3. Every required preset must resolve, or the request fails with `no_slicer` and the exact reason.
  4. After slicing (`--load-settings machine.json;process.json --load-filaments filament.json --slice 0 --outputdir ...`), the G-code (plain `.gcode`, or the plate inside a `.gcode.3mf`) must contain a `generated by OrcaSlicer` header. It must also name the same `printer_settings_id`, `print_settings_id`, `filament_settings_id`, nozzle, layer height and printable area. Otherwise it is deleted (`machine_mismatch`).
- **Backend selection:** `export_gcode(..., slicer_backend="orcaslicer")` (REST: `"slicer_backend": "orcaslicer"`) pins the backend. Results report `backend_name` and `estimate_source` (`slicer_verified` or `analytical_estimate`).
- **Verification status:**
  - **Contract tests:** `tests/plugins/manufacturing/test_orca_backend.py` runs the adapter against scripted OrcaSlicer output and fake profile trees. No binary runs.
  - **Live test:** `tests/plugins/manufacturing/test_orca_live_smoke.py` runs the real binary. On Windows it needs `DANA_ORCA_LIVE=1`, and it is skipped when OrcaSlicer is not installed.
  - **What is verified, and where:**
    - **Live binary slicing:** only on Windows, with OrcaSlicer 2.5.4 and the v2.5.4 source profiles, in PLA, on all three profiles (`bambu_p1s_x1c`, `bambu_a1_mini`, `voron_2_4_300`). Every slice was machine-verified.
    - **Profile validation only (not sliced live):** PETG, ABS, ASA and TPU resolve and pass the compatibility, nozzle and bed checks on all three profiles (`tolercad doctor`).
    - **Not run live:** OrcaSlicer on Linux or macOS.
  - **That Windows run confirmed:**
    - the `;` separator in `--load-settings`;
    - the config-block keys above;
    - the Bambu `; total estimated time:` and Voron `; estimated printing time (normal mode)` lines;
    - that `Generic * @System` filaments resolve on Bambu machines.

### Headless API Server Launcher (`scripts/launchers/launch_api_server.py`)

```powershell
# Defaults: --host 127.0.0.1 --port 8000, DANA_HEADLESS=true
.venv\Scripts\python.exe scripts/launchers/launch_api_server.py --host 127.0.0.1 --port 8000
```

Add `--reload` only for local development.

---

## 3. Zero-LLM REST API Reference

All routes below run headlessly (`DANA_HEADLESS=true`) without invoking any LLM.

> **Current REST boundaries:**
> - Manufacturing endpoints operate on meshes already stored in a session's artifacts directory (`dana/api/cad.py`). There is **no standalone `POST /api/cad/build` or `POST /api/cad/upload` REST endpoint** yet.
> - Parametric endpoints (`GET /api/parametric/{session_id}` and `POST /api/parametric/{session_id}/rebuild`) require a **live WebSocket session** (`/ws/chat`); persisted-only sessions return `404`. `POST .../rebuild` strictly requires a nested `{"overrides": {...}}` JSON object.

### Endpoint Matrix

| Method & Path | Request Schema (fields & defaults) | Key Response Fields | Status Codes |
|---|---|---|---|
| `GET /api/health` | None | `ok`, `provider`, `local_model`, plus active driver state | `200` |
| `GET /api/manufacturing/profiles` | None | `ok`, `printers` (7 bundled), `materials` (5), `layer_heights_mm` (`[0.12, 0.20, 0.28]`), `default_printer_id` (`"prusa_mk4s"`), `default_material_id` (`"pla"`), `custom_profile_errors` | `200` |
| `POST /api/manufacturing/readiness` | `session_id: str\|null = null`, `filename: str\|null = null`, `printer_id: str = "prusa_mk4s"`, `material_id: str = "pla"`, `layer_height_mm: float = 0.20` (`>0.04, <=0.6`), `estimate_mode: str = "analytical"` (`"analytical"\|"auto"\|"slicer"`), `max_time_min: float\|null = null` (`>0`) | `ok`, `model` (filename), `report` (`status`, `fits_bed`, `print_time_min`, `filament_grams`, `estimate_source`, `supports`, `brim`, `walls`, `warnings`), `recommendations` | `200`, `400` (bad mode/profile/ext), `404` (no session mesh), `422` (validation), `500` |
| `POST /api/manufacturing/pack-plate` | `session_id: str\|null = null`, `items: [{filename, quantity: 1..100}]\|null = null`, `quantity: int = 1` (`1..100`), `printer_id: str = "prusa_mk4s"`, `material_id: str = "pla"`, `layer_height_mm: float = 0.20`, `part_spacing_mm: float = 6.0` (`0..50`), `max_plate_time_min: float\|null = null` (`>0`) | `ok`, `printer_id`, `material_id`, `layer_height_mm`, `estimate_source`, `plates` (`index`, `placements`, `print_time_min`, `filament_g`, `min_clearance_mm`, `files: {"3mf", "download_url"}`) | `200`, `400`, `404`, `422` (`PackingError` / oversize / over time cap) |
| `POST /api/manufacturing/export-gcode` | `session_id: str\|null = null`, `filename: str` (required), `printer_id: str` (required), `material_id: str` (required), `layer_height_mm: float` (required), `confirm_machine_match: bool = false` (**must be `true`**), `slicer_backend: "prusaslicer"\|"orcaslicer"\|null = null` | `ok`, `filename`, `download_url`, `backend_name`, `estimate_source`, `print_time_s`, `filament_g`, `layers`, `machine` (`printer_settings_id`, `gcode_format: "ascii"`, ...), `warnings` | `200`, `400` (`unconfirmed` / `bad_request`), `404` (missing mesh), `422` (`process_gcode_refused`: CNC / metal id, always), `502` (`slicer_failed` / `machine_mismatch`, output deleted), `503` (`no_slicer`) |
| `GET /api/cad/artifacts` | Query `session_id: str\|null = null` | `ok`, `artifacts` (`filename`, `format`, `size_bytes`, ...) | `200` |
| `GET /api/cad/artifacts/{filename}/download` | Path `filename`, Query `session_id` | Binary attachment (`FileResponse`) | `200`, `404` |
| `GET /api/parametric/{session_id}` | Path `session_id` (active WS session) | `session_id`, `parameters` (`params`, `unsupported`, `reason`), `dfm`, `llm_calls`, `zero_token_rebuilds` | `200`, `404` |
| `POST /api/parametric/{session_id}/rebuild` | Path `session_id`; JSON `{"overrides": {"<id or label>": <number or "6 mm">}}` | `ok`, `error`, `applied`, `mesh_url`, `duration_ms`, plus `GET /api/parametric/{session_id}` state | `200`, `400` (missing/bad `overrides`), `404` (no live WS session), `409` (no `call_log`) |

### G-code Safety Gate

`POST /api/manufacturing/export-gcode` refuses with HTTP `400` unless `confirm_machine_match` is explicitly `true`. It runs only when an installed slicer has presets for the requested printer and material (otherwise HTTP `503`; TolerCAD never fabricates G-code). After slicing, TolerCAD parses the output header and deletes the file (returning HTTP `502`) if the sliced printer preset does not match the requested machine. A CNC or metal process id (`cnc_3axis_aluminum`, `metal_lpbf_316l`, or any `cnc_*` / `metal_*` id) given as `printer_id` or `material_id` is refused first, with HTTP `422` (`process_gcode_refused`), even when `confirm_machine_match` is `true`.

### Example Calls

**PowerShell (`Invoke-RestMethod`):**

```powershell
$base = "http://127.0.0.1:8000"

Invoke-RestMethod "$base/api/health"
Invoke-RestMethod "$base/api/manufacturing/profiles"

$readinessBody = @{
  session_id      = "my-session"
  printer_id      = "prusa_mk4s"
  material_id     = "pla"
  layer_height_mm = 0.20
  estimate_mode   = "analytical"
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$base/api/manufacturing/readiness" `
  -ContentType "application/json" -Body $readinessBody

$packBody = @{
  session_id         = "my-session"
  quantity           = 2
  printer_id         = "prusa_mk4s"
  material_id        = "pla"
  layer_height_mm    = 0.20
  max_plate_time_min = 120
} | ConvertTo-Json
$packed = Invoke-RestMethod -Method Post -Uri "$base/api/manufacturing/pack-plate" `
  -ContentType "application/json" -Body $packBody

# Download the packed .3MF plate
$plateUrl = $packed.plates[0].files.download_url
Invoke-WebRequest -Uri "$base$plateUrl" -OutFile "plate1.3mf"
```

**`curl`:**

```bash
curl -s http://127.0.0.1:8000/api/health
curl -s http://127.0.0.1:8000/api/manufacturing/profiles

curl -s -X POST http://127.0.0.1:8000/api/manufacturing/readiness \
  -H "Content-Type: application/json" \
  -d '{"session_id":"my-session","printer_id":"prusa_mk4s","material_id":"pla","layer_height_mm":0.20,"estimate_mode":"analytical"}'

curl -s -X POST http://127.0.0.1:8000/api/manufacturing/export-gcode \
  -H "Content-Type: application/json" \
  -d '{"session_id":"my-session","filename":"plate1.3mf","printer_id":"prusa_mk4s","material_id":"pla","layer_height_mm":0.20,"confirm_machine_match":true}'
```

For a runnable end-to-end REST example (including an `--in-process` mode requiring no running server), see [`examples/headless_rest_manufacturing.py`](../examples/headless_rest_manufacturing.py).

---

## 4. Zero-LLM Python Pipeline

Direct Python callers can build a deterministic solid, record its `CadCallLog`, perform zero-token parametric edits through the public `rebuild_session()` helper, export STL/STEP, evaluate print readiness, pack `.3MF` plates, and export machine-gated G-code without starting FastAPI or calling an LLM.

> **Why `rebuild_session()` instead of `dispatch_tool_call("update_cad_parameters", ...)`?**
> `update_cad_parameters` is bound to the live chat server's session state and refuses standalone dispatch. `dana.plugins.freecad.rebuild.rebuild_session()` is the public Python entry point: it automatically wires either `RealFreeCADEngine` (headless `FreeCADCmd`) or `MockFreeCADEngine` (trimesh) without requiring private `_` imports.

### Minimal End-to-End Call Chain

```python
import os
from pathlib import Path

os.environ.setdefault("DANA_HEADLESS", "true")

from dana.platform.factory import get_cad_engine
from dana.plugins.freecad.call_log import CadCallLog
from dana.plugins.freecad.rebuild import parameter_table, rebuild_session
from dana.plugins.manufacturing.plate_packer import (
    PlatePartSpec,
    export_gcode,
    export_plate_3mf,
    pack_plates,
)
from dana.plugins.manufacturing.profiles import get_material, get_printer
from dana.plugins.manufacturing.readiness import evaluate_readiness
from dana.session_context import set_session_id

session_id = "mounting_plate_demo"
set_session_id(session_id)
engine = get_cad_engine()
call_log = CadCallLog()

# 1. Build base plate (80 x 50 x 5 mm) and cut a centered R=5 mm through-hole
box = engine.create_box(80.0, 50.0, 5.0, name="Plate")
call_log.record(
    "create_freecad_box",
    {"length": 80.0, "width": 50.0, "height": 5.0, "name": "Plate"},
    ok=bool(box.get("ok")),
    result=box,
)

hole = engine.create_feature_on_face(
    "Plate",
    face="top",
    shape="circle",
    u=0.0,
    v=0.0,
    extent=5.0,
    operation="cut",
    radius=5.0,
    name="PlateWithHole",
)
call_log.record(
    "create_freecad_feature_on_face",
    {
        "object_name": "Plate",
        "face": "top",
        "shape": "circle",
        "u": 0.0,
        "v": 0.0,
        "extent": 5.0,
        "operation": "cut",
        "radius": 5.0,
        "name": "PlateWithHole",
    },
    ok=bool(hole.get("ok")),
    result=hole,
)

# 2. Inspect editable parameters and rebuild with 0.length = 90.0 mm (0 LLM calls)
table = parameter_table(call_log.records)
rebuilt = rebuild_session(call_log, {"0.length": 90.0}, engine=engine, session_id=session_id)
assert rebuilt["ok"], rebuilt.get("error")

# 3. Export STL and STEP (with automatic B-rep / mesh DFM report)
stl = engine.export_model([rebuilt["path"]], "stl", rebuilt["name"], target_objects=[rebuilt["name"]])
step = engine.export_model([rebuilt["path"]], "step", rebuilt["name"], target_objects=[rebuilt["name"]])

# 4. Run print readiness, .3MF plate packing, and optional machine-gated G-code export
printer = get_printer("prusa_mk4s")
material = get_material("pla")
report = evaluate_readiness(Path(stl["path"]), printer, material, layer_height_mm=0.20, estimate_mode="auto")

packed = pack_plates(
    [PlatePartSpec(path=stl["path"], name=rebuilt["name"], quantity=2)],
    printer,
    material,
    layer_height_mm=0.20,
    max_plate_time_min=120.0,
)
plate_3mf = export_plate_3mf(
    packed.plates[0],
    Path("out/plate1.3mf"),
    printer=printer,
    material=material,
    layer_height_mm=0.20,
)

# Only when you confirm the target printer, nozzle, and material match your machine:
gcode_res = export_gcode(
    plate_3mf,
    Path("out/plate1.gcode"),
    printer_profile_id=printer.id,
    material_id=material.id,
    layer_height_mm=0.20,
    confirm_machine_match=True,
)
```

### Runnable Examples

- [`examples/headless_python_pipeline.py`](../examples/headless_python_pipeline.py): Full deterministic Python pipeline (`create_box` -> `create_feature_on_face` -> `parameter_table` -> `rebuild_session` -> STL/STEP -> `evaluate_readiness` -> `pack_plates` + `export_plate_3mf` -> optional machine-gated `export_gcode`), writing non-destructively into `--out-dir`.
- [`examples/headless_rest_manufacturing.py`](../examples/headless_rest_manufacturing.py): Zero-LLM REST workflow against either a live headless server (`--base-url http://127.0.0.1:8000`) or an in-process FastAPI `TestClient` (`--in-process`) with a generated scratch STL.
- [`examples/nema17_bracket/`](../examples/nema17_bracket/README.md): a stock NEMA-17 faceplate session (44 x 44 mm, D22.50 pilot bore, four D3.40 M3 holes on the standard 31.00 mm square) with 5 mm and 8 mm variants for `tolercad batch`. Both variants pass FFF readiness on `prusa_mk4s` / `pla` and `cnc_3axis_aluminum` DFM under `--strict`.
