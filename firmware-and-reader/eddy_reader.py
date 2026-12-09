# SPDX-License-Identifier: GPL-3.0-or-later
"""On-demand BTT Eddy Duo frequency measurements for legacy Klipper."""
from . import bus


# Duo V1 external reference and channel-0 input divider.
REFERENCE_HZ = 12000000
INPUT_DIVIDER = 2
CONFIG = 0x1a
MEASURE = 0x1601  # Channel 0, external clock, fixed drive current
SLEEP = MEASURE | 0x2000


class EddyReader(object):
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.i2c = bus.MCU_I2C_from_config(config, default_addr=0x2a)
        self.drive = config.getint('drive_current', 15, minval=0, maxval=31)
        self.gcode = self.printer.lookup_object('gcode')
        self.gcode.register_command('EDDY_READ', self.read,
                                    desc='Read one fresh Eddy coil conversion')

    def read_word(self, reg, gcmd):
        response = self.i2c.i2c_read([reg], 2)
        data = bytearray(response['response'])
        if len(data) != 2:
            raise gcmd.error('Short Eddy read at register 0x%02x.' % reg)
        return (data[0] << 8) | data[1]

    def write_word(self, reg, value):
        self.i2c.i2c_write([reg, value >> 8, value & 0xff])

    def read(self, gcmd):
        manufacturer = self.read_word(0x7e, gcmd)
        device = self.read_word(0x7f, gcmd)
        if (manufacturer, device) != (0x5449, 0x3055):
            raise gcmd.error('Unexpected LDC identity %04x:%04x.' %
                             (manufacturer, device))
        self.write_word(CONFIG, SLEEP)
        try:
            self.write_word(0x08, 7500)  # ~10 ms per conversion at 12 MHz
            self.write_word(0x0c, 0)     # No offset on channel 0
            self.write_word(0x10, 3750)  # 5 ms sensor settling
            self.write_word(0x14, (INPUT_DIVIDER << 12) | 1)
            self.write_word(0x19, 0xf801)  # Include fault flags in DATA0
            self.write_word(0x1b, 0x020d)  # Single channel, 10 MHz deglitch
            self.write_word(0x1e, self.drive << 11)
            self.write_word(CONFIG, MEASURE)
            deadline = self.reactor.monotonic() + 0.5
            while not self.read_word(0x18, gcmd) & 0x0008:
                now = self.reactor.monotonic()
                if now >= deadline:
                    raise gcmd.error('No fresh Eddy conversion after 0.5 s.')
                self.reactor.pause(now + 0.01)
            # Reading the high word latches the low word for this conversion.
            high = self.read_word(0x00, gcmd)
            low = self.read_word(0x01, gcmd)
            raw = ((high & 0x0fff) << 16) | low
            if high & 0xf000 or raw in (0, 0x0fffffff):
                raise gcmd.error('Invalid Eddy conversion: flags=0x%x raw=%d.'
                                 % (high >> 12, raw))
        finally:
            self.write_word(CONFIG, SLEEP)
        hz = raw * (float(REFERENCE_HZ * INPUT_DIVIDER) / (1 << 28))
        gcmd.respond_info('Eddy raw=%d frequency_hz=%.3f' % (raw, hz))


def load_config(config):
    return EddyReader(config)
