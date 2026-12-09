# SPDX-License-Identifier: GPL-3.0-or-later
"""Continuous BTT Eddy Duo V1 scanner for the Elegoo legacy Klippy host."""
from __future__ import division
import bisect
import math
import os
import tempfile

from . import bus, bed_mesh


PROFILE = 'eddy_supermesh'
CONVERSION = 0.010
SLEEP, MEASURE = 0x3601, 0x1601


def median(values):
    values = sorted(values)
    n = len(values)
    return (values[(n - 1) // 2] + values[n // 2]) / 2.


def grid(lo, hi, count):
    return [lo + (hi - lo) * i / (count - 1) for i in range(count)]


def calibration(stations):
    # Each entry is (nozzle Z, fresh frequencies at that Z).
    ordered = sorted((median(values), z, min(values), max(values))
                     for z, values in stations)
    heights = [entry[1] for entry in ordered]
    if heights != sorted(heights) and heights != sorted(heights, reverse=True):
        raise ValueError('Non-monotonic Eddy calibration.')
    if any(left[3] >= right[2] for left, right in zip(ordered, ordered[1:])):
        raise ValueError('Calibration bands overlap. Check coil height and signal.')
    return [entry[0] for entry in ordered], heights


def equivalent_z(curve, hz):
    freqs, zs = curve
    if not freqs[0] <= hz <= freqs[-1]:
        raise ValueError('Eddy reading outside the calibrated height range.')
    i = min(len(freqs) - 2, max(0, bisect.bisect_right(freqs, hz) - 1))
    t = (hz - freqs[i]) / (freqs[i + 1] - freqs[i])
    return zs[i] + t * (zs[i + 1] - zs[i])


def make_row(xs, samples):
    pitch = xs[1] - xs[0]
    bins = [[] for x in xs]
    for x, height in samples:
        idx = int(math.floor((x - xs[0]) / pitch + 0.5))
        if 0 <= idx < len(xs) and abs(xs[idx] - x) <= pitch * .25:
            bins[idx].append(height)
    if any(len(b) < 3 for b in bins):
        raise ValueError('Insufficient measured coverage in a row. Reduce scan_speed.')
    return [median(b) for b in bins]


def matched_samples(readings, moves, y, z, offset, direction, curve):
    # Only accept timestamps inside actual motion segments from this sweep.
    starts = [m.print_time for m in moves]
    for stamp, hz in readings:
        i = bisect.bisect_right(starts, stamp) - 1
        if i < 0:
            continue
        m = moves[i]
        dt = stamp - m.print_time
        if (dt > m.move_t or abs(m.x_r - direction) > .0001
                or abs(m.start_y - y) > .01 or abs(m.start_z - z) > .01):
            continue
        distance = (m.start_v + .5 * m.accel * dt) * dt
        yield m.start_x + m.x_r * distance + offset, z - equivalent_z(curve, hz)


def write_profile(path, params, rows):
    # Same-directory rename keeps a partial scan out of Klipper's config.
    fd, tmp = tempfile.mkstemp(prefix='.eddy-', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w') as out:
            out.write('[bed_mesh %s]\nversion: %d\n' % (PROFILE, bed_mesh.PROFILE_VERSION))
            for key in sorted(params):
                out.write('%s: %s\n' % (key, params[key]))
            out.write('points:\n')
            for row in rows:
                out.write('  ' + ', '.join('%.6f' % v for v in row) + '\n')
            out.flush()
            os.fsync(out.fileno())
        os.rename(tmp, path)  # POSIX printer host
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class Coil(object):
    def __init__(self, config):
        self.io = bus.MCU_I2C_from_config(config, default_addr=0x2a)
        self.clock = config.get_printer().get_reactor()
        self.drive = config.getint('drive_current', 15, minval=0, maxval=31)

    def word(self, reg):
        data = bytearray(self.io.i2c_read([reg], 2)['response'])
        if len(data) != 2:
            raise ValueError('Incomplete Eddy I2C response.')
        return (data[0] << 8) | data[1]

    def write(self, reg, value):
        self.io.i2c_write([reg, value >> 8, value & 255])

    def start(self):
        if (self.word(0x7e), self.word(0x7f)) != (0x5449, 0x3055):
            raise ValueError('Eddy LDC1612 identity check failed.')
        self.stop()
        for reg, value in ((0x08, 7500), (0x0c, 0), (0x10, 3750),
                           (0x14, 0x2001), (0x19, 0xf801), (0x1b, 0x020d),
                           (0x1e, self.drive << 11), (0x1a, MEASURE)):
            self.write(reg, value)

    def stop(self):
        self.write(0x1a, SLEEP)

    def sample(self):
        now = self.clock.monotonic
        deadline = now() + .5
        while True:
            if self.word(0x18) & 8:
                before = now()
                high = self.word(0)
                after = now()
                raw = ((high & 0xfff) << 16) | self.word(1)
                if high >> 12 or raw in (0, 0xfffffff):
                    raise ValueError('Invalid LDC1612 conversion: flags=0x%x raw=%d.'
                                     % (high >> 12, raw))
                # Latest completed conversion. Its center precedes the MSB
                # latch by 0.5 to 1.5 periods in continuous single-channel mode.
                stamp = (before + after) * .5 - CONVERSION
                uncertainty = (after - before + CONVERSION) * .5
                return stamp, uncertainty, raw * (24000000. / (1 << 28))
            if now() >= deadline:
                raise ValueError('Timed out waiting for fresh Eddy data.')
            self.clock.pause(now() + .002)

    def stationary(self):
        self.sample()  # discard the conversion spanning the preceding motion
        self.clock.pause(self.clock.monotonic() + .025)
        return [self.sample()[2] for i in range(7)]


class EddySupermesh(object):
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.coil = Coil(config)
        self.motion = self.printer.load_object(config, 'motion_report')
        self.bed = self.printer.load_object(config, 'bed_mesh')
        self.ox = config.getfloat('x_offset', None)
        self.oy = config.getfloat('y_offset', None)
        self.z = config.getfloat('scan_z', None, above=0.)
        self.span = config.getfloat('calibration_span', .5, above=0.)
        self.clear = config.getfloat('travel_z', 5., above=0.)
        self.speed = config.getfloat('scan_speed', 15., above=0.)
        self.count = config.getint('grid_count', 41, minval=5, maxval=101)
        bedcfg = config.getsection('bed_mesh')
        self.lo = config.getfloatlist('scan_min', bedcfg.getfloatlist('mesh_min'), count=2)
        self.hi = config.getfloatlist('scan_max', bedcfg.getfloatlist('mesh_max'), count=2)
        if any(a >= b for a, b in zip(self.lo, self.hi)):
            raise config.error('Invalid Eddy scan rectangle.')
        cfgdir = os.path.dirname(os.path.abspath(self.printer.get_start_args()['config_file']))
        self.path = os.path.join(cfgdir, PROFILE + '_profile.cfg')
        self.gcode = self.printer.lookup_object('gcode')
        self.gcode.register_command('EDDY_SIGNAL', self.signal)
        self.gcode.register_command('EDDY_SUPERMESH', self.scan)

    def signal(self, gcmd):
        seconds = gcmd.get_int('SECONDS', 0, minval=0, maxval=30)
        settle_ms = gcmd.get_int('SETTLE_MS', 0, minval=0, maxval=500)
        try:
            self.coil.start()
            try:
                if seconds:
                    if settle_ms:
                        self.signal_warmup(gcmd, settle_ms)
                    self.signal_stream(gcmd, seconds)
                else:
                    values = self.coil.stationary()
                    gcmd.respond_info('Eddy %.1f Hz (range %.1f Hz)' %
                                      (median(values), max(values) - min(values)))
            finally:
                self.coil.stop()
        except ValueError as err:
            raise gcmd.error(str(err))

    def signal_warmup(self, gcmd, settle_ms):
        end = self.reactor.monotonic() + settle_ms / 1000.
        valid, faults = 0, []
        while self.reactor.monotonic() < end:
            try:
                self.coil.sample()
                valid += 1
            except ValueError as err:
                faults.append(str(err))
        gcmd.respond_info('Eddy startup: %d ms, %d valid, %d faults%s'
                          % (settle_ms, valid, len(faults),
                             ('; ' + faults[0]) if faults else ''))

    def signal_stream(self, gcmd, seconds):
        start = self.reactor.monotonic()
        times, values, errors = [], [], []
        while self.reactor.monotonic() - start < seconds:
            try:
                stamp, uncertainty, hz = self.coil.sample()
            except ValueError as err:
                errors.append(str(err))
                continue
            times.append(stamp)
            values.append(hz)
        gcmd.respond_info('Eddy stream: %.2f s, %d valid, %d rejected%s'
                          % (self.reactor.monotonic() - start, len(values),
                             len(errors), ('; first error: ' + errors[0]) if errors else ''))
        if values:
            gaps = [b - a for a, b in zip(times, times[1:])]
            gcmd.respond_info('Frequency Hz: min %.1f, median %.1f, max %.1f; '
                              'largest interval between valid samples %.1f ms'
                              % (min(values), median(values), max(values),
                                 max(gaps or [0.]) * 1000.))

    def move(self, x=None, y=None, z=None, speed=5.):
        self.head.manual_move([x, y, z], speed)
        self.head.wait_moves()

    def sweep(self, xs, y, curve, reverse):
        start, end = (xs[-1], xs[0]) if reverse else (xs[0], xs[-1])
        self.move(start - self.ox, y - self.oy, speed=self.speed)
        samples = [(start, self.z - equivalent_z(curve, hz))
                   for hz in self.coil.stationary()]
        queue = self.motion.trapqs['toolhead']
        clock = self.printer.lookup_object('mcu').estimated_print_time
        # Move and sensor polling use separate cooperative reactor callbacks.
        # wait_moves() yields during the row even on long, throttled moves.
        state = {'done': False, 'error': None}

        def travel(eventtime):
            try:
                self.move(end - self.ox, speed=self.speed)
            except Exception as err:
                state['error'] = err
            finally:
                state['done'] = True

        self.reactor.register_callback(travel)
        readings = []
        try:
            while not state['done']:
                stamp, uncertainty, hz = self.coil.sample()
                if uncertainty * self.speed > (xs[1] - xs[0]) * .12:
                    continue
                readings.append((clock(stamp), hz))
        finally:
            while not state['done']:
                self.reactor.pause(self.reactor.monotonic() + .02)
        if state['error'] is not None:
            raise state['error']
        if readings:
            moves, backing = queue.extract_trapq(readings[0][0], readings[-1][0])
            samples.extend(matched_samples(readings, moves, y - self.oy, self.z,
                                           self.ox, -1 if reverse else 1, curve))
        samples.extend((end, self.z - equivalent_z(curve, hz))
                       for hz in self.coil.stationary())
        return make_row(xs, samples)

    def preflight(self):
        if None in (self.z, self.ox, self.oy):
            raise ValueError('Set measured x_offset, y_offset and a verified scan_z first.')
        now = self.reactor.monotonic()
        stats = self.printer.lookup_object('print_stats', None)
        if stats and stats.get_status(now)['state'] in ('printing', 'paused'):
            raise ValueError('Finish or cancel the current print before scanning.')
        self.head = self.printer.lookup_object('toolhead')
        status = self.head.get_status(now)
        if not all(a in status['homed_axes'] for a in 'xyz'):
            raise ValueError('Home XYZ before scanning.')
        low = (self.lo[0] - self.ox, self.lo[1] - self.oy, self.z - self.span)
        high = (self.hi[0] - self.ox, self.hi[1] - self.oy, self.clear)
        if low[2] <= 0 or self.clear <= self.z + self.span:
            raise ValueError('Check scan_z, calibration_span and travel_z.')
        for i in range(3):
            if low[i] < status['axis_minimum'][i] or high[i] > status['axis_maximum'][i]:
                raise ValueError('Eddy scan exceeds nozzle travel. Adjust scan bounds.')
        if not os.path.isfile(self.path):
            raise ValueError('Install the eddy_supermesh_profile.cfg include first.')

    def scan(self, gcmd):
        try:
            self.preflight()
            self.acquire(gcmd)
        except (ValueError, IOError, OSError) as err:
            raise gcmd.error(str(err))

    def acquire(self, gcmd):
        xs = grid(self.lo[0], self.hi[0], self.count)
        ys = grid(self.lo[1], self.hi[1], self.count)
        cx, cy = (xs[0] + xs[-1]) * .5, (ys[0] + ys[-1]) * .5
        datum = gcmd.get_float('REFERENCE_HEIGHT', 0.)
        if math.isnan(datum) or math.isinf(datum):
            raise ValueError('REFERENCE_HEIGHT must be finite.')
        manager = self.bed.pmgr
        old_mesh, old_name = self.bed.get_mesh(), manager.current_profile
        old_profiles = manager.profiles
        self.head.wait_moves()
        self.coil.start()
        success = False
        try:
            self.bed.set_mesh(None)
            self.move(z=max(self.head.get_position()[2], self.clear))
            self.move(cx - self.ox, cy - self.oy, speed=self.speed)
            stations = []
            for z in reversed(grid(self.z - self.span, self.z + self.span, 9)):
                self.move(z=z)
                stations.append((z, self.coil.stationary()))
            curve = calibration(stations)
            self.move(z=self.z)
            rows = []
            for row, y in enumerate(ys):
                heights = self.sweep(xs, y, curve, row % 2)
                rows.append([round(h + datum, 6) for h in heights])
            self.move(cx - self.ox, cy - self.oy, speed=self.speed)
            drift = self.z - equivalent_z(curve, median(self.coil.stationary()))
            if abs(drift) > .03:
                raise ValueError('Center reference drifted %.3f mm. Scan discarded.' % drift)
            self.move(z=self.clear)
            params = dict(min_x=xs[0], max_x=xs[-1], min_y=ys[0], max_y=ys[-1],
                          x_count=len(xs), y_count=len(ys), algo='direct',
                          mesh_x_pps=0, mesh_y_pps=0, tension=.2)
            profiles = dict(old_profiles)
            profiles[PROFILE] = dict(points=rows, mesh_params=params)
            manager.profiles = profiles
            manager.load_profile(PROFILE)
            write_profile(self.path, params, rows)
            success = True
        finally:
            try:
                self.coil.stop()
            finally:
                if not success:
                    manager.profiles = old_profiles
                    manager.current_profile = old_name
                    self.bed.set_mesh(old_mesh)
        gcmd.respond_info('Loaded and saved %dx%d Eddy mesh to %s. Center drift %.3f mm.'
                          % (len(xs), len(ys), self.path, drift))


def load_config(config):
    return EddySupermesh(config)

