# Exercise the scanner against the Neptune's own legacy Python and Klipper.
from __future__ import division, print_function
import collections
import imp
import os
import shutil
import sys
import tempfile
import unittest
import ConfigParser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.expanduser('~/klipper/klippy'))
import util  # Klippy's Python 2 compatibility aliases
import configfile
from extras import bed_mesh, bus
scan = imp.load_source('extras.eddy_supermesh', os.path.join(HERE, 'eddy_supermesh.py'))
Move = collections.namedtuple('Move', 'print_time move_t x_r start_y start_z start_x start_v accel')


class Gcode(object):
    def register_command(self, *args, **kwargs):
        pass

    def get_float(self, key, default):
        return default

    def respond_info(self, message):
        pass


class Printer(object):
    def lookup_object(self, key):
        assert key == 'gcode'
        return Gcode()


class Bed(object):
    def __init__(self, path=None):
        cfg = ConfigParser.RawConfigParser()
        cfg.add_section('bed_mesh')
        if path:
            assert cfg.read(path) == [path]
        wrapper = configfile.ConfigWrapper(Printer(), cfg, {}, 'bed_mesh')
        self.pmgr = bed_mesh.ProfileManager(wrapper, self)
        self.mesh = None

    def set_mesh(self, mesh):
        self.mesh = mesh

    def get_mesh(self):
        return self.mesh


class Fixture(object):
    def wait_moves(self):
        pass

    def get_position(self):
        return [0., 0., 7., 0.]

    def start(self):
        pass

    def stop(self):
        pass


class SimulatedScan(scan.EddySupermesh):
    def __init__(self, path):
        self.lo, self.hi, self.count = (15., 21.), (210., 211.), 41
        self.ox, self.oy, self.z = 11., -7., 2.
        self.clear, self.span, self.speed = 5., .5, 15.
        self.head = Fixture()
        self.coil = Fixture()
        self.coil.stationary = lambda: [self.signal_at_z(self.current_z)] * 7
        self.bed, self.path = Bed(), path
        self.fail = False

    def signal_at_z(self, z):
        return 1100000. - 12000. * z

    def move(self, x=None, y=None, z=None, speed=5.):
        if z is not None:
            self.current_z = z

    def sweep(self, xs, y, curve, reverse):
        if self.fail and y > 100.:
            raise ValueError('deliberate incomplete scan')
        direction = -1 if reverse else 1
        origin = xs[-1] if reverse else xs[0]
        width = xs[-1] - xs[0]
        segment = Move(200., width / 15., direction, y - self.oy,
                       self.z, origin - self.ox, 15., 0.)
        stream = []
        for d in scan.grid(0., width, 1501):
            x = origin + direction * d
            height = .001 * (x - 112.5) - .0015 * (y - 116.)
            stream.append((200. + d / 15., self.signal_at_z(self.z - height)))
        samples = scan.matched_samples(stream, [segment], y - self.oy,
                                       self.z, self.ox, direction, curve)
        return scan.make_row(xs, samples)


class TestMesh(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.path = os.path.join(self.directory, 'eddy_supermesh_profile.cfg')

    def tearDown(self):
        shutil.rmtree(self.directory)

    def test_native_round_trip(self):
        scanner = SimulatedScan(self.path)
        scanner.acquire(Gcode())
        active = scanner.bed.get_mesh()
        fresh = Bed(self.path)
        fresh.pmgr.load_profile('eddy_supermesh')
        self.assertEqual(fresh.mesh.get_probed_matrix(), active.get_probed_matrix())
        self.assertEqual(len(fresh.mesh.get_mesh_matrix()), 41)
        for x, y in ((15., 21.), (80., 25.75), (120., 50.), (180., 165.), (210., 211.)):
            self.assertAlmostEqual(fresh.mesh.calc_z(x, y),
                                   .001*(x-112.5) - .0015*(y-116.), delta=.0015)

    def test_failed_scan_preserves_profile(self):
        scanner = SimulatedScan(self.path)
        scanner.acquire(Gcode())
        previous = scanner.bed.get_mesh()
        with open(self.path) as saved:
            original = saved.read()
        scanner.fail = True
        self.assertRaises(ValueError, scanner.acquire, Gcode())
        self.assertIs(scanner.bed.get_mesh(), previous)
        with open(self.path) as saved:
            self.assertEqual(original, saved.read())

    def test_missing_coverage_and_calibration(self):
        self.assertRaises(ValueError, scan.make_row, [0, 1, 2], [(0, 0)] * 3)
        self.assertRaises(ValueError, scan.calibration, [(1., [3, 5]), (2., [4, 6])])
        self.assertRaises(ValueError, scan.equivalent_z, ([1, 2], [4, 3]), 6)

    def test_accelerating_reverse_segment(self):
        segment = Move(20., 2., -1., 10., 3., 50., 0., 4.)
        times = [(19., 5.), (21., 5.), (23., 5.)]
        result = list(scan.matched_samples(times, [segment], 10., 3., 7., -1,
                                           ([4., 6.], [2., 3.])))
        self.assertEqual(result, [(55., .5)])


if __name__ == '__main__':
    unittest.main()
