# Historical scanner and experiments

For the two-process hybrid installation, use the [installation guide](../../docs/INSTALL.md).

The add-on samples the Eddy Duo's LDC1612 while Klipper moves across each row. It pairs each accepted conversion with the Neptune's recorded X-motion segment, including acceleration and direction, and takes a median of measured heights near each grid point. The default grid has 41 rows and 41 columns. Across the configured 195 × 190 mm rectangle that gives 4.875 × 4.75 mm spacing. The coil footprint and signal noise also limit spatial resolution.

## Stationary check

`EDDY_SIGNAL SECONDS=8` runs the coil continuously for eight seconds and reports valid and rejected reads, the frequency range, and the largest interval between valid samples. With the mounted Duo at a reported nozzle Z of 103.665 mm, the first run returned 794 valid readings and zero rejected in 8.01 s. The median was 3,162,229.4 Hz. This is a free-air baseline.

This Neptune enumerated its flashed Duo as `usb-Klipper_rp2040_REPLACE_WITH_YOUR_SERIAL-if00`. The private no-motion Klipper process returned a median of 3,162,095.3 Hz with an 18.6 Hz range across seven conversions. Only one Klipper process can own the USB serial port at a time.

With a compatible USB Klipper image running on the Duo, `EDDY_SIGNAL` reports the median frequency and range of seven fresh readings. Compare the signal at two repeatable distances above the same steel plate. This command makes no moves. The example drive current is a starting value and needs a physical signal check.

## Installation and first scan

1. Place `eddy_supermesh.py` in the Neptune's `~/klipper/klippy/extras/`. Place the example configuration next to the active `printer.cfg` as `eddy_supermesh.cfg`. Set the normal-mode USB serial path to the Duo's confirmed device ID.
2. Place the supplied seed `eddy_supermesh_profile.cfg` next to `printer.cfg` on first installation. Keep any existing measured profile on subsequent installations. Add one include for each file before the auto-generated part of `printer.cfg`.

   ```ini
   [include eddy_supermesh.cfg]
   [include eddy_supermesh_profile.cfg]
   ```

3. Rigidly mount the coil, measure coil center minus nozzle position along X and Y, and set both offsets. Check the coil-face height and clearance across the entire scan rectangle with the spring steel sheet in place. Enter a verified machine-coordinate nozzle `scan_z`. Calibration moves from `scan_z + calibration_span` down to `scan_z - calibration_span` at the rectangle center. The two end heights must both be clear and yield distinguishable signals. Set `travel_z` above the upper calibration height. The scan is blocked until the required geometry is configured. [BIGTREETECH mounting guide](https://github.com/bigtreetech/Eddy#btt-eddy-dimensions-and-probe-location)
4. Set `scan_min` and `scan_max` in coil-center bed coordinates if the mounted offsets make the original mesh bounds unreachable or place the coil over clips or beyond the steel. Restart Klipper after enabling the config. The integrated scanner uses `[mcu eddy]`, so the Duo must be connected whenever that configuration is enabled.
5. Stabilize the bed at the intended temperature, clear the plate, home with the Neptune's existing homing procedure, and run `EDDY_SUPERMESH`. It measures nine center calibration heights, scans alternating X rows, then checks the center for drift. Missing coverage, an out-of-range signal, or center drift above 0.03 mm rejects the scan. A fault during a row can take until that row ends to return an error.
6. A successful scan immediately activates the native profile and atomically replaces `~/klipper_config/eddy_supermesh_profile.cfg` on this Neptune. Klipper can reload it after restart with `BED_MESH_PROFILE LOAD=eddy_supermesh`. In a print-start macro, put that command after homing and after any existing mesh clear or profile selection. Reserve this profile name for the scanner.

## Z reference

By default the plate height at the center of the scanned rectangle is the zero reference. Existing nozzle-to-bed Z offset and first-layer clearance still need verification. If you know the required center compensation in millimeters, use `EDDY_SUPERMESH REFERENCE_HEIGHT=<mm>`. Check a first-layer test before relying on a new mesh. The end-of-scan drift check measures center shift only. It cannot resolve direction-dependent lag, local material differences, or changes after the scan. Validate several physical locations against the stock probe and compare repeated scans before judging accuracy.

## Verification

In the staged folder, `~/klippy-env/bin/python -B verify.py -v` exercises a synthetic sloped plate through the printer's native mesh classes and config parser. It checks forward and reverse sweeps, acceleration, incomplete coverage, invalid calibration, profile preservation on failure, and saved values after reloading. The tests use simulated readings.
