#!/bin/sh
# Build in a fresh directory. Usage: sh build_duo.sh SOURCE_TREE BUILD_DIR
set -eu
src=$(realpath "$1")
mkdir "$2"
cd "$2"
cp -a "$src/Makefile" "$src/src" "$src/scripts" "$src/lib" "$src/klippy" .
cat > .config <<'EOF'
CONFIG_LOW_LEVEL_OPTIONS=y
CONFIG_MACH_RP2040=y
CONFIG_RP2040_FLASH_GENERIC_03=y
EOF
if grep -q '^config WANT_I2C$' src/Kconfig; then
    echo CONFIG_WANT_I2C=y >> .config
fi
make olddefconfig
# Refuse an incompatible build if the source's Kconfig differs.
for setting in MACH_RP2040 USBSERIAL RP2040_FLASH_GENERIC_03; do
    grep -qx "CONFIG_${setting}=y" .config
done
if grep -q '^CONFIG_RP2040_STAGE2_CLKDIV=' .config; then
    grep -qx 'CONFIG_RP2040_STAGE2_CLKDIV=4' .config
else
    grep -A 2 'config RP2040_FLASH_GENERIC_03$' src/rp2040/Kconfig | grep -qi 'CLKDIV 4'
fi
make -j1
python3 - <<'PY'
import json
import struct

with open("out/klipper.dict") as source:
    protocol = json.load(source)
commands = {entry.split()[0] for entry in protocol["commands"]}
required = {"config_i2c", "i2c_read", "i2c_write"}
if not required.issubset(commands):
    raise SystemExit("Missing I2C commands: %s" % sorted(required - commands))
pins = protocol["config"].get("BUS_PINS_i2c0f", "")
if pins != "gpio20,gpio21":
    raise SystemExit("Unexpected I2C pins: %r" % pins)
with open("out/klipper.uf2", "rb") as source:
    blocks = iter(lambda: source.read(512), b"")
    addresses = []
    for block in blocks:
        magic0, magic1, flags, addr, size, num, total, family = struct.unpack_from("<8I", block)
        if (len(block) != 512 or (magic0, magic1) != (0x0A324655, 0x9E5D5157)
                or struct.unpack_from("<I", block, 508)[0] != 0x0AB16F30
                or not flags & 0x2000 or family != 0xE48BFF56
                or size != 256 or num != len(addresses)):
            raise SystemExit("Unexpected RP2040 UF2 block")
        addresses.append(addr)
    if not addresses or len(addresses) != total or min(addresses) != 0x10000000:
        raise SystemExit("Unexpected UF2 length or boot offset")
print("Verified RP2040 USB firmware with hardware I2C on " + pins)
PY
