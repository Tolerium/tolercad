# CAD CI with `tolercad batch`

Run TolerCAD on every pull request: rebuild a parametric part per row of a variant table, check printability or CNC/metal DFM, and publish a manifest with SHA-256 hashes for every file it writes. No LLM calls and no API keys.

## Files

| File | What it is |
|---|---|
| `plate_session.json` | A saved TolerCAD parametric session: an 80 × 50 × 5 mm plate with a centred R5 through-hole, built on FreeCAD 1.1. Any session saved by TolerCAD (`agent_workspace/data/sessions/<id>.json`) works the same way. |
| `variants.csv` | Three plate sizes. `variant_id` names each variant's output folder. Other columns are parameter ids from the session's Parameters table (`0.length` is the length of call 0, `1.radius` the hole radius of call 1). A blank cell keeps the session's value. |
| `cad-ci-workflow.yml` | A GitHub Actions workflow. Copy it to `.github/workflows/cad-ci.yml`. |

## Run it locally

```powershell
tolercad batch --session examples/cad_ci/plate_session.json --variants examples/cad_ci/variants.csv --out out/variants --pack --render
tolercad batch --step-dir path/to/step --process cnc_3axis_aluminum --out out/cnc --render
tolercad diff old/bracket.step bracket.step --process cnc_3axis_aluminum --format markdown
```

`--render` writes an isometric SVG preview of each variant to `variants/<id>/<id>.svg`. It is drawn from the same FreeCAD tessellation the B-rep checks use, its SHA-256 goes in `manifest.json`, and `manifest.md` links it in a Preview column. It is a picture for review, not a drawing: it has no hidden lines and no dimensions.

`tolercad batch` exits with one of three codes:

- **0** when every variant passes (warnings are allowed unless you pass `--strict`).
- **1** when a variant fails DFM or errors.
- **2** when the input is invalid, or FreeCAD is missing. In that case nothing is built.

## Use it in your repository

1. Put your session and variant table in `cad/` as `cad/plate_session.json` and `cad/variants.csv`. Put any STEP files to check in `cad/step/`.
2. Copy `cad-ci-workflow.yml` to `.github/workflows/cad-ci.yml`. It pins the published image `ghcr.io/tolerium/tolercad:v1.3.0`. To pin another release, change both `IMAGE` and `TOLERCAD_REF`.
3. Open a pull request. The job:
   - pulls the TolerCAD image;
   - runs both batches with `--render`;
   - appends each `manifest.md` to the job summary;
   - uploads `out/` (STEP/STL/.3mf, SVG previews, DFM reports and both manifests) as the `tolercad-cad-ci` artifact. The job summary cannot display the SVGs, so open the previews from the artifact; the Preview links resolve inside it.

   The job fails if either batch exits non-zero.

To post the manifest as a PR comment, uncomment the `gh pr comment` step and grant `pull-requests: write`.

To get a geometry and DFM regression summary for every STEP file the PR modifies, uncomment the `tolercad diff` step and add `fetch-depth: 0` to the checkout. For each modified `cad/step/*.step`, it diffs the file in the PR's base commit against the PR's version and appends the Markdown to the job summary. It fails the job when a CNC DFM check regresses.

### The image

TolerCAD's own CI publishes `ghcr.io/tolerium/tolercad:<tag>` for every release tag `v*`, and also `latest` for tags that are not prereleases. It publishes only after the image passes `doctor --strict`, the single-part pipeline, the `dfm` and `diff` checks and a byte-reproducible `batch --render` run inside Docker.

To build the image yourself from the official source instead of pulling it, use the commented fallback in the workflow: delete the pull step, uncomment the Buildx and build steps, and set `IMAGE: tolercad:ci`. Locally, the equivalent is:

```bash
docker build -t tolercad:ci https://github.com/Tolerium/tolercad.git#v1.3.0
```

## Safety

- **CNC and metal LPBF never get G-code.** Even with `--gcode --i-confirm-machine-match`, a batch writes only the STEP file and the DFM report, records the refusal, and exits 1.
- **FFF G-code is opt-in and machine-gated.** It needs `--gcode --i-confirm-machine-match`. The G-code is deleted if the slicer's header does not name the selected printer.
