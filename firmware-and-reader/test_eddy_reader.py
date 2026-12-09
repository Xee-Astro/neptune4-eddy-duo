"""Exercise the Klipper command with a simulated LDC1612 on Python 2 or 3."""
from __future__ import print_function
import os
import struct
import sys
import types
import unittest


class Config(object):
    def __init__(self, test):
        self.test = test

    def get_printer(self):
        return self.test

    def getint(self, name, default, **limits):
        return default


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.registers = {0x7e: 0x5449, 0x7f: 0x3055, 0x18: 8,
                          0: 0x0200, 1: 3}
        self.writes = []
        self.replies = []
        self.t = 0.0
        self.order = []
        stub = types.ModuleType('eddy_test.bus')
        stub.MCU_I2C_from_config = lambda config, default_addr: self
        package = types.ModuleType('eddy_test')
        package.__path__ = []
        package.bus = stub
        sys.modules['eddy_test'] = package
        sys.modules['eddy_test.bus'] = stub
        namespace = {'__name__': 'eddy_test.eddy_reader', '__package__': 'eddy_test'}
        eval(compile(DRIVER, 'eddy_reader.py', 'exec'), namespace)
        namespace['load_config'](Config(self))

    def get_reactor(self):
        return self

    def lookup_object(self, name):
        self.assertEqual(name, 'gcode')
        return self

    def register_command(self, name, handler, desc):
        self.assertEqual(name, 'EDDY_READ')
        self.command = handler

    error = ValueError

    def respond_info(self, message):
        self.replies.append(message)

    def i2c_read(self, address, length):
        self.assertEqual(length, 2)
        self.order.append(address[0])
        return {'response': struct.pack('>H', self.registers[address[0]])}

    def i2c_write(self, data):
        self.writes.append((data[0], (data[1] << 8) | data[2]))

    def monotonic(self):
        return self.t

    def pause(self, until):
        self.t = until

    def test_read(self):
        self.command(self)
        self.assertEqual(self.replies, ['Eddy raw=33554435 frequency_hz=3000000.268'])
        self.assertEqual(self.order, [0x7e, 0x7f, 0x18, 0, 1])
        self.assertEqual(self.writes[-1], (0x1a, 0x3601))

    def test_identity(self):
        self.registers[0x7f] = 0
        self.assertRaises(ValueError, self.command, self)
        self.assertEqual(self.writes, [])

    def test_no_new_data(self):
        self.registers[0x18] = 0
        self.assertRaises(ValueError, self.command, self)
        self.assertGreaterEqual(self.t, 0.5)
        self.assertEqual(self.writes[-1], (0x1a, 0x3601))
        self.assertEqual(self.replies, [])

    def test_fault(self):
        self.registers[0] |= 0x1000
        self.assertRaises(ValueError, self.command, self)
        self.assertEqual(self.writes[-1], (0x1a, 0x3601))
        self.assertEqual(self.replies, [])


if __name__ == '__main__':
    with open(os.path.join(os.path.dirname(__file__), 'eddy_reader.py'), 'rb') as source:
        DRIVER = source.read()
    unittest.main()
