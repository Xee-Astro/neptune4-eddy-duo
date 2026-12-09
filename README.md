# BTT Eddy Duo V1 on Elegoo Neptune 4 with stock Klipper

Use the BIGTREETECH Eddy Duo V1 USB probe for continuous bed mesh scanning on the original Elegoo Neptune 4 (non-Pro) running stock Elegoo Klipper. The Eddy scans a 30 × 30 grid in both directions. The original inductive probe still handles Z homing and measures the area beyond the Eddy’s reach when a print needs it.

**Start with the [requirements and installation guide](docs/INSTALL.md).** It covers Eddy USB firmware, mount offsets, height calibration, and the first scan. The included OrcaSlicer machine preset uses the first-layer footprint to choose the Eddy-only or hybrid mesh automatically.

| Console command | What it does |
| --- | --- |
| `EDMSH` | Homes and scans the configured rectangle along X and Y at 150 mm/s and nozzle Z2. Saves the 900 intersections as a 30 × 30 profile named `eddy`. Load it with `BED_MESH_PROFILE LOAD=eddy`. |
| `EDMSH MODE=P` | Measures stationary points. Both modes accept coil-center coordinates `X1 Y1 X2 Y2`, grid dimensions `NX NY` from 3 to 30, and `SPEED` in mm/s. |
| `EXTRMSH` | Extends an existing full Eddy scan using the stock probe on a 7 × 9 grid. Saves `EXT` and loads the combined 30 × 30 `eddy_full` profile. |
| `SMART_EDDY_MESH` | Reads the sliced first-layer bounds. It scans and loads `eddy` for a part inside the Eddy rectangle. If the part extends outside, it also runs the stock extension and loads `eddy_full`. |
| `EDYLVL` / `EDYLVL_STOP` | Guides manual adjustment of the four bed screws and reports when readings settle. Use the stop command to end the routine. |

The stock extension measures the border and its overlap with the Eddy. It interpolates unused stock-grid points inside the Eddy rectangle. Where neither sensor can reach, the combined profile uses the nearest measured edge. A profile spanning the entire bed therefore includes estimated edge heights.

The original setup ran the cross-scan and hybrid print-start workflow on one Neptune 4 non-Pro. The public package has offline checks. A fresh installation on another printer still needs hardware validation. Firmware and early single-reading diagnostics are in [firmware-and-reader](firmware-and-reader/README.md). The original scanner experiments are in [development/eddy_supermesh](development/eddy_supermesh/README.md).

[License](LICENSE)

