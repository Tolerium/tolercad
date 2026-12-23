## TolerCAD STEP diff: `cnc_clean.step` -> `cnc_unmachinable.step`

**Result: CHANGED, DFM cnc_3axis_aluminum: 4 regression(s), 0 improvement(s) -> exit 0**

| | Old | New |
|---|---|---|
| File | `cnc_clean.step` | `cnc_unmachinable.step` |
| SHA-256 | `22184f5f1fdce64e` | `ec6aa640654b38d3` |
| Bytes | 18705 | 18836 |

### Geometry

| Metric | Old | New | Delta | Delta % |
|---|---:|---:|---:|---:|
| **Bounding box X (mm)** | 48 | 60 | **+12** | **+25%** |
| **Bounding box Y (mm)** | 38 | 40 | **+2** | **+5.26%** |
| **Bounding box Z (mm)** | 10 | 20 | **+10** | **+100%** |
| **Volume (mm^3)** | 11007.8142 | 41158.0354 | **+30150.2212** | **+273.9%** |
| **Surface area (mm^2)** | 6200.6593 | 10286.5487 | **+4085.8894** | **+65.89%** |
| Solids | 1 | 1 | 0 | 0% |
| Shells | 1 | 1 | 0 | 0% |
| **Faces** | 16 | 18 | **+2** | **+12.5%** |
| Edges | 39 | 39 | 0 | 0% |

### Holes (matched on axis within 0.01 mm)

1 old, 1 new: 0 unchanged, 0 modified, 1 added, 1 removed

| Change | Center (mm) | Axis | Diameter (mm) | Depth (mm) |
|---|---|---|---:|---:|
| added | (40, 10, 12.5) | (0, 0, 1) | 1.2 | 15 |
| removed | (24, 19, 2) | (0, 0, 1) | 5 | 4 |

### DFM regression check: `cnc_3axis_aluminum` (3-axis CNC milling, 6061-T6 aluminium)

Overall pass -> **fail**: 4 regression(s), 0 improvement(s), 3 unchanged

| Check | Old | New | Old measured | New measured | Transition |
|---|---|---|---:|---:|---|
| `solid_integrity` | pass | pass | 1 solids | 1 solids | unchanged |
| `internal_corners` | pass | fail | 3 mm radius | 0 mm radius | **REGRESSION** |
| `hole_diameter` | pass | warn | 5 mm | 1.2 mm | **REGRESSION** |
| `hole_depth_ratio` | pass | fail | 0.8 depth:diameter | 12.5 depth:diameter | **REGRESSION** |
| `pocket_depth_ratio` | pass | pass | 2 depth:corner radius | - | unchanged |
| `thin_walls` | pass | fail | 4 mm | 0.5 mm | **REGRESSION** |
| `tool_access_3axis` | pass | pass | 0 faces | 0 faces | unchanged |

<sub>tolercad diff: FreeCADCmd 1.1.3 exact B-rep, axis +z (parts not re-aligned), 0 LLM calls, no network.</sub>
