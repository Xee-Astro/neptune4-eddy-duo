# SPDX-License-Identifier: GPL-3.0-or-later
"""LDC1612 calibration for the isolated, Python 2 Elegoo reader."""
from __future__ import division
import bisect
import json
import os
import tempfile


def validate_curve(rows):
    if len(rows) != 101:
        raise ValueError("Expected 101 height stations")
    for i, (z, hz) in enumerate(rows):
        if abs(z - (.050 + .040 * i)) > .008 or not 0 < hz < 24000000:
            raise ValueError("Invalid height or frequency at station %d" % i)
        if i and not (rows[i-1][0] < z and rows[i-1][1] > hz):
            raise ValueError("Frequency did not decrease at station %d" % i)


def height_at(rows, hz):
    frequencies = [-row[1] for row in rows]
    if not frequencies[0] <= -hz <= frequencies[-1]:
        raise ValueError("Frequency outside calibrated range")
    i = min(len(rows)-2, max(0, bisect.bisect_right(frequencies, -hz)-1))
    z0, f0 = rows[i]
    z1, f1 = rows[i+1]
    return z0 + (hz-f0) * (z1-z0) / (f1-f0)


class Calibration(object):
    def __init__(self, config):
        self.printer = config.get_printer()
        self.folder = os.path.dirname(os.path.abspath(
            self.printer.get_start_args()['config_file']))
        self.path = os.path.join(self.folder, 'eddy-btt-calibration.json')
        self.data = {}
        if os.path.exists(self.path):
            with open(self.path) as saved:
                self.data = json.load(saved)
            drive = self.data['drive']
            if not isinstance(drive, int) or not 0 <= drive <= 31:
                raise config.error("Invalid saved Eddy drive")
            if 'curve' in self.data:
                validate_curve(self.data['curve'])
        self.gcode = self.printer.lookup_object('gcode')
        self.printer.register_event_handler('klippy:connect', self.connect)
        for name, method in [('LDC_CALIBRATE_DRIVE_CURRENT', self.auto),
                             ('EDDY_CAL_CHECK_DRIVE', self.check_drive),
                             ('EDDY_CAL_STATION', self.station),
                             ('EDDY_CAL_HEIGHT', self.height)]:
            self.gcode.register_mux_command(name, 'CHIP', 'btt_eddy', method,
                                            desc='Eddy Duo calibration')

    def connect(self):
        self.coil = self.printer.lookup_object('eddy_supermesh').coil
        self.reload()

    def reload(self):
        if os.path.exists(self.path):
            with open(self.path) as saved:
                self.data = json.load(saved)
            self.coil.drive = self.data['drive']

    def save_drive(self, drive):
        # A curve is valid only for the drive at which it was measured.
        data = self.data if self.data.get('drive') == drive else {'drive': drive}
        atomic_json(self.path, data)
        self.reload()

    def auto(self, gcmd):
        c = self.coil
        c.start()
        try:
            c.clock.pause(c.clock.monotonic() + .100)
            original = c.word(0x1a)
            try:
                c.write(0x1a, 0x0201)  # enable the LDC's automatic amplitude control
                c.clock.pause(c.clock.monotonic() + .100)
                drive = (c.word(0x1e) >> 6) & 31
            finally:
                c.write(0x1a, original)
        finally:
            c.stop()
        self.save_drive(drive)
        gcmd.respond_info("EDDY_AUTO_DRIVE %d" % drive)

    def sample_window(self):
        self.reload()
        c = self.coil
        c.start()
        try:
            c.clock.pause(c.clock.monotonic() + .150)
            c.sample()  # discard pre-window conversion
            values = []
            end = c.clock.monotonic() + .100
            while c.clock.monotonic() < end:
                values.append(c.sample()[2])
            if len(values) < 3:
                raise ValueError("Insufficient fresh conversions")
            return values
        finally:
            c.stop()

    def station(self, gcmd):
        try:
            values = self.sample_window()
        except ValueError as err:
            raise gcmd.error(str(err))
        gcmd.respond_info("EDDY_STATION " + json.dumps(values))

    def amplitude(self, drive):
        c = self.coil
        old = c.drive
        c.drive = drive
        try:
            c.start()
            c.stop()
            c.write(0x19, 0xf819)
            c.write(0x1a, 0x1601)
            c.clock.pause(c.clock.monotonic() + .2)
            counts = dict(valid=0, invalid=0, high=0, low=0)
            end = c.clock.monotonic() + .4
            while c.clock.monotonic() < end:
                flags = c.word(0x18)
                if not flags & 8:
                    c.clock.pause(c.clock.monotonic() + .002)
                    continue
                high = c.word(0)
                raw = ((high & 4095) << 16) | c.word(1)
                counts['high'] += bool(flags & 1024)
                counts['low'] += bool(flags & 512)
                bad = high >> 12 or raw in (0, 268435455)
                counts['invalid' if bad else 'valid'] += 1
            return counts
        finally:
            c.drive = old
            c.stop()
            c.write(0x19, 0xf801)
            c.write(0x1e, old << 11)

    def check_drive(self, gcmd):
        self.reload()
        drive = self.coil.drive
        readings = self.amplitude(drive)
        trials = [(drive, readings)]
        if drive == 15 and readings['low'] and not readings['high']:
            drive = 16
            readings = self.amplitude(drive)
            trials.append((drive, readings))
        if (readings['valid'] < 20 or readings['invalid']
                or readings['low'] or readings['high']):
            raise gcmd.error("Drive qualification failed: " + json.dumps(trials))
        self.save_drive(drive)
        gcmd.respond_info("EDDY_DRIVE_CHECK " + json.dumps(trials))

    def height(self, gcmd):
        try:
            values = self.sample_window()
            if 'curve' not in self.data:
                raise ValueError("Height mapping has not been completed")
            hz = sum(values) / len(values)
            z = height_at(self.data['curve'], hz)
        except ValueError as err:
            raise gcmd.error(str(err))
        gcmd.respond_info("Eddy %.3f Hz, %.6f mm above paper reference" % (hz, z))


def atomic_json(path, data):
    fd, name = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, 'w') as out:
            json.dump(data, out, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        os.rename(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def load_config(config):
    return Calibration(config)
