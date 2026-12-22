# Stock NEMA-17 faceplate (31 mm bolt square)

A parametric motor faceplate with the standard NEMA-17 mounting pattern, saved as a TolerCAD session. It rebuilds on FreeCAD 1.1 with 0 LLM calls, passes FFF readiness on `prusa_mk4s` / `pla` and `cnc_3axis_aluminum` DFM with no warnings, and renders as a blueprint.

This replaces the v1.2.0 hard-object bracket as the motor-fit example. That bracket's bolt square was edited to **34 mm** in its Turn-2 rebuild demo, so it does not fit a stock motor.

| File | What it is |
|---|---|
| `nema17_31mm_session.json` | The saved session: 4 tool calls (sketch, pad, pilot bore, bolt-hole pattern), with no machine paths or timestamps. |
| `variants.csv` | Two thicknesses: `nema17_31mm_5mm` (standard) and `nema17_31mm_8mm` (heavy duty). |
| `build_session.py` | Rebuilds the session file from scratch on real FreeCAD (`python examples/nema17_bracket/build_session.py`). Its output is byte-identical from run to run. |

## Geometry

All dimensions are in mm. The origin is the pilot bore's centre, on the plate's bottom face, with Z up.

| Feature | Value | Note |
|---|---|---|
| Outer frame | 44 x 44 | 0.85 mm per side larger than the 42.3 mm motor body, so the M3 holes keep 4.8 mm of wall |
| Outer corners | R3.0 | Drawn as arcs in the sketch, so no fillet re-selection on rebuild |
| Thickness | 5.0 (variant: 8.0) | Session parameter `1.length` |
| Pilot bore | D22.50 (R11.25), through | 22.0 mm NEMA-17 boss + 0.25 mm per side FFF clearance; `2.radius` |
| M3 clearance holes | 4 x D3.40 (R1.70), through | `3.radius` |
| Bolt square | 31.00 x 31.00 (centres at +/-15.50) | `3.spacing_u`, `3.spacing_v` |

Measured on the exported STEP's exact B-rep (FreeCAD 1.1.3, `brep_facts`): 1 solid, 1 shell, 15 faces, volume 7471.749 mm^3; bore D22.5000 at (0, 0); four D3.4000 holes at (+/-15.5000, +/-15.5000).

## Run it

```powershell
# both thicknesses: FFF readiness on the MK4S + PLA, a .3mf plate and an SVG preview each
tolercad batch --session examples/nema17_bracket/nema17_31mm_session.json `
               --variants examples/nema17_bracket/variants.csv --out out/nema17 --pack --render --strict

# the same rebuild checked for 3-axis aluminium machining instead
tolercad batch --session examples/nema17_bracket/nema17_31mm_session.json `
               --variants examples/nema17_bracket/variants.csv --out out/nema17_cnc --process cnc_3axis_aluminum --strict

# one exported STEP: CNC DFM, then a dark 2x2 blueprint sheet
tolercad dfm out/nema17/variants/nema17_31mm_5mm/nema17_31mm_5mm.step --process cnc_3axis_aluminum --strict
tolercad render out/nema17/variants/nema17_31mm_5mm/nema17_31mm_5mm.step --out nema17.dark.svg `
                --process cnc_3axis_aluminum --theme dark
```

Every command above exits 0 for both variants. To change the pattern, add a column such as `3.spacing_u` / `3.spacing_v` (bolt square) or `2.radius` (bore) to `variants.csv`. A thickness change must move `1.length`, `2.extent` and `3.extent` together so that both cuts stay through.

## Verify a print

Print the 5 mm variant's `.3mf` (PrusaSlicer estimate: about 15 min and 5.4 g of PLA at 0.20 mm on the MK4S). Then check with calipers:
- the bore is 22.4-22.6 mm and slides over the motor's boss;
- adjacent hole centres are 31.0 mm apart (measure the edge-to-edge gap and add one hole diameter);
- an M3 screw passes every hole into the motor.
