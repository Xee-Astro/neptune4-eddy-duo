# Single-reading bench diagnostic

For the two-process hybrid installation, use the [installation guide](../docs/INSTALL.md).

`EDDY_READ` measures one fresh channel-0 conversion and reports the 28-bit count and coil frequency in hertz. It works at a stationary point and puts the LDC1612 back to sleep after each request. Height in millimeters needs a measured frequency-to-gap calibration for the installed sensor, plate and temperature.

## Running the reader

Use a separate copy of the Neptune's Klippy host software and the installed `/home/mks/klippy-env/bin/python` interpreter. Place `eddy_reader.py` in that copy's `klippy/extras/` directory. Copy `reader.cfg.example` to `reader.cfg` and enter the Duo's USB serial path after normal USB enumeration. The example assigns only the Duo to this process. Keep the printer's stock configuration in its existing process.

From the private copy's root, start the reader with its own terminal, socket and log.

```sh
/home/mks/klippy-env/bin/python klippy/klippy.py reader.cfg \
  -I /tmp/eddy-reader.tty -a /tmp/eddy-reader.sock -l /tmp/eddy-reader.log
```

Send `EDDY_READ` to the reader's own terminal or API socket. It checks the chip identity, waits for new data, reads both words of the conversion, and reports a fault if the sample is invalid. `drive_current` is the 0–31 LDC register setting. The example uses 15 as an initial value. A stationary run against a steel target and a known change of gap are the first hardware checks.

## Firmware and tests

The included `eddy-duo-v1-neptune-usb.uf2` was compiled from this Neptune's source tree. Its SHA-256 is `f570bfd0f2eb08178098b9fb4af71b088439d6106aa4c74ee59ac814515ad654`. The example configuration loaded in file-output mode against that firmware's own protocol dictionary. All four simulated reader tests passed under the Neptune's Python 2.7.16. The integrated port subsequently read the physical Eddy on the reference printer.

The Duo needs USB serial Klipper firmware with generic hardware I²C commands. This reader accesses `i2c0f` at address `0x2a`. The vendor's USB build selects RP2040 and the generic 03H flash chip at clock divider 4. The direct-boot build starts at `0x10000000`.

To reproduce the build with the installed source and compiler, run `sh build_duo.sh /home/mks/klipper /tmp/eddy-build-new` with a new build-directory name. The script copies the source there, builds the image, and checks the firmware dictionary and UF2 format. Normal operation also needs the host's `cdc_acm` USB serial driver.

Run `python -B test_eddy_reader.py` in this folder to exercise the reader against simulated register values. The tests cover identity mismatch, fresh data, timeout, and chip-reported faults.

Hardware references are the [TI LDC1612 datasheet](https://www.ti.com/lit/ds/symlink/ldc1612.pdf) and [BIGTREETECH Eddy documentation](https://github.com/bigtreetech/docs/blob/master/docs/Eddy.md).
