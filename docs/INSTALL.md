# Install and calibrate the Eddy Duo port

## Requirements

| Component | Requirement |
| --- | --- |
| Printer | Original Elegoo Neptune 4 non-Pro, working stock Z probe and stock Klipper tree. This port uses Elegoo’s legacy probe and bed mesh interfaces. Compatibility with other models and upstream Klipper has not been established. |
| Sensor | BIGTREETECH Eddy Duo V1 in USB mode, a USB **data** cable, a rigid mount and a spring-steel build plate. Route the cable so it clears the frame at both travel limits. |
| Printer host | Shell access as the normal printer user, the stock Python 2.7 Klippy environment, Python 3, the Linux `cdc_acm` USB driver and a working Klippy API socket at `/tmp/klippy_uds`. Both Klippy processes run on this host so motion and readings share a clock. |
| Leveling | Python 3 with NumPy, Klipper’s `gcode_shell_command` extension, and the `RESPOND` command. The reference leveling worker checks a verified nozzle Y maximum of 225 mm. |
| Firmware build | To rebuild for your host, use its matching Klipper sources, GNU make, Python 3 and the RP2040 ARM cross-toolchain. |
| Slicer | OrcaSlicer with the built-in **Elegoo Neptune 4 (0.4 nozzle)** machine preset. Manual meshing also works from the printer console. |

Start with an idle printer and a copy of its configuration and any existing Eddy files. The paths below use the stock `mks` layout. Confirm them first.

```sh
test -d ~/klipper/klippy/extras && ~/klippy-env/bin/python --version
test -S /tmp/klippy_uds && echo "Printer API socket present"
python3 --version
python3 -c 'import numpy; print(numpy.__version__)'
ls ~/klipper/klippy/extras/gcode_shell_command.py
```

**Before flashing or moving the printer.** This community port was tested on one original Neptune 4 non-Pro. The supplied UF2 is for the **Eddy Duo V1**. Flashing it to the printer mainboard can disable the printer. Verify the USB device identity first. After fitting the saddle, measure your own offsets and supervise the first homing move and small scan. See the [project disclaimer](../README.md#disclaimer).

## 1. Prepare the sensor firmware

The included UF2 targets the **Eddy Duo V1’s RP2040**. Verify its SHA-256 from the repository root.

```sh
sha256sum firmware-and-reader/eddy-duo-v1-neptune-usb.uf2
# f570bfd0f2eb08178098b9fb4af71b088439d6106aa4c74ee59ac814515ad654
```

If your stock Klipper revision differs from the reference setup, build against your installed tree. Pick a new build directory.

```sh
sh firmware-and-reader/build_duo.sh ~/klipper /tmp/eddy-duo-usb-build
```

Put only the **Eddy** into USB boot mode, identify its RP2040 boot volume, and copy the selected UF2 there. A local build produces `/tmp/eddy-duo-usb-build/out/klipper.uf2`. Reconnect the sensor normally to the printer. Identify its entry with `ls -l /dev/serial/by-id/`; comparing before and after connecting the Eddy distinguishes it from the stock MCU. See the [manufacturer’s hardware guide](https://github.com/bigtreetech/Eddy).

## 2. Install the two sets of modules

From the extracted repository root, run the following on the printer for a **new installation**. The private Klippy copy owns the Eddy MCU. The main Klippy process owns the printer’s stock MCU and motion.

```sh
src=development/eddy_supermesh
reader_dir="$HOME/eddy-supermesh"
mkdir -p "$reader_dir/isolated"
cp -a "$HOME/klipper/." "$reader_dir/isolated/"
cp "$src/eddy_supermesh.py" "$src/eddy_grid_fifo.py" "$src/eddy_btt_calibration.py" "$reader_dir/isolated/klippy/extras/"
cp "$src/eddy_console_io.py" "$src/eddy_console_mesh.py" "$src/eddy_hybrid_mesh.py" "$src/eddy_btt_calibration.py" "$HOME/klipper/klippy/extras/"
cp "$src/neptune_eddy_calibrate.py" "$src/live_corner_match.py" "$src/edylvl.py" "$src/eddy_console_io.py" "$src/eddy_btt_calibration.py" "$reader_dir/"
cp -n printer-config/eddy-mount.json.example "$reader_dir/eddy-mount.json"
cp -n printer-config/bench-line.cfg.example "$reader_dir/bench-line.cfg"
cp -n printer-config/edmsh.cfg printer-config/eddy.cfg printer-config/eddy-hybrid-profiles.cfg printer-config/printer-eddy-sections.cfg "$HOME/klipper_config/"
```

Edit `~/eddy-supermesh/bench-line.cfg` and replace the serial placeholder with the normal-mode path found in step 1. Leave the stock printer config active during calibration. The initial single-reading example in `firmware-and-reader/` serves a separate bench test. Only one process can open the Eddy serial device at a time.

## 3. Measure your mount and calibrate

The [Eddy saddle mount STL](../eddy_saddle_print.stl) is the part used to mount the Eddy Duo V1 on the reference printer. After fitting the saddle, check that the coil face sits above the nozzle tip and that the bracket and cable clear the bed clips and frame throughout travel.

Measure the coil-center X and Y offsets **from the nozzle**. X right and Y toward the back are positive. The reference installation used X0, Y−58 mm, a coil face about 2.5–3 mm above the nozzle, and coil-center coverage of X16–218.8 and Y18–167 mm. Those values describe one mount. Verify clearance and usable sensor response throughout your own rectangle.

1. Edit the local `~/eddy-supermesh/eddy-mount.json`. Set `paper_xy` to the nozzle paper-test point and `coil_offset_xy` to the measured coil-center offsets. Each is an [X, Y] pair in millimeters. Set `drive_nozzle_z` to the verified nozzle height for drive-current calibration. Both the nozzle and coil must be able to reach the paper-test position. Set the measured bounds in `~/klipper_config/edmsh.cfg` and the four leveling coordinates in `~/eddy-supermesh/live_corner_match.py`. Review stock probe limits in your existing `[bed_mesh]`.
2. Clear the plate and home with the stock probe. The calibration coordinator expects an idle printer, heaters off, absolute coordinates and a 100% speed factor.
3. Start the independent reader and let it select drive current.

   ```sh
   cd ~/eddy-supermesh
   python3 -c 'import os, eddy_console_io as io; io.ready(os.getcwd())'
   python3 neptune_eddy_calibrate.py drive
   python3 neptune_eddy_calibrate.py paper
   ```

4. Use the printer console’s `TESTZ` controls until paper drags lightly at the nozzle. Slide the paper out and clear your hands. Leave the manual probe dialog open. Then run `python3 neptune_eddy_calibrate.py map`. The coordinator accepts the nozzle position, raises the head, moves the coil over the same physical spot and measures 101 height stations.
5. Read the newly recorded origin with `python3 -c "import json; print(json.load(open('eddy-btt-calibration.json'))['paper_z_origin'])"`. Put it in the `paper_z_origin` field in `~/klipper_config/printer-eddy-sections.cfg`. The calibration lives in the reader directory. Recalibrate after changing coil position or the nozzle reference.

## 4. Enable the commands and check the first scan

Add this single line to the main `printer.cfg` before the auto-generated configuration block. Keep the existing stock probe and homing definitions.

```ini
[include printer-eddy-sections.cfg]
```

The include registers the reader, macros and generated profiles. If you already have a `BED_MESH_PROFILE` override, reconcile it with the wrapper in `edmsh.cfg` before enabling the file. The supplied wrapper redirects the Elegoo clear-then-load-6 sequence to a saved Eddy mesh when one exists. The shipped mesh files are empty seeds. Preserve your generated profiles on upgrades.

Restart Klipper while the printer is idle. In the printer console, check routing first, then make a small physical scan inside your verified bounds. Adjust the example coordinates for your machine.

```text
SMART_EDDY_MESH MESH_MIN=60,60 MESH_MAX=90,90 CHECK=1
EDMSH X1=60 Y1=60 X2=90 Y2=90 NX=3 NY=3 SPEED=15 SAVE=0
```

The first command reports which route it would take. The second homes and moves the head. After a successful small scan, `EDMSH` saves the full Eddy grid. Use `BED_MESH_PROFILE LOAD=eddy` to inspect it. With XYZ homed and a full Eddy grid saved, `EXTRMSH` measures the stock extension and loads `eddy_full`. Verify the first layer on a clear plate before relying on a new mesh.

## 5. Connect OrcaSlicer

Import the JSON from `OrcaSlicer/` as a machine preset. Select **Elegoo Neptune 4 0.4 nozzle - Eddy Hybrid** and slice a small model. In exported G-code, look for `SMART_EDDY_MESH MESH_MIN=… MESH_MAX=…` with numeric first-layer coordinates before extrusion. The macro handles homing, measures the required profiles and loads the result. Configure your printer connection locally.

## Troubleshooting and rollback

| Symptom | What to check |
| --- | --- |
| Reader cannot open its serial port | Check USB data cable, normal-mode by-id entry, driver, serial access and whether another reader process owns it. Inspect `~/eddy-supermesh/bench-live.log` and `bench-console.log`. |
| Unknown stream command | Confirm `eddy_grid_fifo.py` is in the private Klippy copy and `[eddy_grid_fifo]` is present in its `bench-line.cfg`. |
| Live origin differs from paper calibration | Check the displayed live Z origin against the calibration file and printer config. Repeat the paper mapping after changing the physical reference. |
| Missing coverage or out-of-range frequency | Check the mount and cable, steel plate edges and usable sensor range. Repeat the small, slower scan before extending the rectangle. |
| Leveling refuses to start | Check NumPy, the shell-command extension, `RESPOND`, heater state and the software Y limit. Verify physical travel before adapting the leveling worker to a different limit. |

To return to stock print-start behavior, select your original OrcaSlicer preset, stop any active leveling routine, remove the Eddy include from the main config and restart Klipper while idle. Restore your previous mesh selection. If a separate private reader is running, identify the process using `bench-line.cfg` and stop that process before disconnecting the Eddy.

