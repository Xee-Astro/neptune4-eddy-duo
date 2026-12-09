# SPDX-License-Identifier: GPL-3.0-or-later
"""Neptune 4 / BTT Duo calibration coordinator. Run on the printer with Python 3."""
import argparse
import fcntl
import json
import math
import re
import socket
from pathlib import Path

from eddy_btt_calibration import atomic_json, validate_curve

ROOT = Path(__file__).resolve().parent
MOTION = '/tmp/klippy_uds'
READER = str(ROOT / 'bench.sock')
CAL = ROOT / 'eddy-btt-calibration.json'
PENDING = ROOT / 'eddy-paper-session.json'
REPORT = ROOT / 'eddy-height-observations.json'
def read_mount(path):
    with path.open() as stream:
        settings = json.load(stream)
    def number(value):
        return type(value) in (int, float) and math.isfinite(value)
    def pair(key):
        values = settings.get(key)
        if not isinstance(values, list) or len(values) != 2 or not all(number(v) for v in values):
            raise ValueError("Set two measured coordinates for " + key + " in eddy-mount.json")
        return tuple(values)
    height = settings.get("drive_nozzle_z")
    if not number(height) or height <= 0:
        raise ValueError("Set a positive verified drive_nozzle_z in eddy-mount.json")
    return pair("paper_xy"), pair("coil_offset_xy"), height


PAPER_XY, OFFSET, DRIVE_NOZZLE_Z = read_mount(ROOT / "eddy-mount.json")
COIL_OVER_PAPER = tuple(p - o for p, o in zip(PAPER_XY, OFFSET))


def rpc(path, method, params, output=False):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(60)
        conn.connect(path)
        def send(i, name, args):
            conn.sendall(json.dumps(dict(id=i, method=name, params=args)).encode() + b'\x03')
        if output:
            send(1, 'gcode/subscribe_output', {'response_template': {'method': 'line'}})
        send(2, method, params)
        buf, lines = b'', []
        while True:
            while b'\x03' not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    raise IOError('Klippy connection closed')
                buf += chunk
            item, buf = buf.split(b'\x03', 1)
            msg = json.loads(item.decode())
            if 'error' in msg:
                raise RuntimeError(msg['error'])
            if msg.get('method') == 'line':
                lines.append(msg['params']['response'])
            if msg.get('id') == 2:
                return lines if output else msg['result']


def script(path, command):
    return rpc(path, 'gcode/script', {'script': command}, True)


def parsed(lines, prefix):
    for line in lines:
        if line.lstrip('/ ').startswith(prefix):
            return line.split(prefix, 1)[1].strip()
    raise RuntimeError('Missing ' + prefix + ' in ' + repr(lines))


def state():
    result = rpc(MOTION, 'objects/query', {'objects': {
        'webhooks': ['state'], 'toolhead': ['position', 'homed_axes', 'axis_minimum', 'axis_maximum'],
        'gcode_move': ['gcode_position', 'homing_origin', 'absolute_coordinates', 'speed_factor'],
        'manual_probe': ['is_active'], 'print_stats': ['state'], 'motion_report': ['live_velocity'],
        'extruder': ['target'], 'heater_bed': ['target'], 'bed_mesh': ['profile_name']}})
    s = result['status']
    if (s['webhooks']['state'] != 'ready' or s['toolhead']['homed_axes'] != 'xyz'
        or s['print_stats']['state'] not in ('standby', 'complete')
        or abs(s['motion_report']['live_velocity']) > .001
        or s['extruder']['target'] or s['heater_bed']['target']
        or not s['gcode_move']['absolute_coordinates']
        or abs(s['gcode_move']['speed_factor'] - 1) > .001):
        raise RuntimeError('Need an idle, homed printer in absolute mode at normal speed with heaters off')
    return s


def at_xy(s, xy):
    return all(abs(a - b) < .01 for a, b in zip(s['gcode_move']['gcode_position'], xy))


def move(s, z, xy=None, xy_speed=30.):
    p = s['gcode_move']['gcode_position'][:3]
    dest = list(xy or p[:2]) + [z]
    tool = s['toolhead']
    for i, v in enumerate(dest):
        machine = v + tool['position'][i] - p[i]
        if not tool['axis_minimum'][i] <= machine <= tool['axis_maximum'][i]:
            raise ValueError('Requested position exceeds machine travel')
    if xy and abs(z - p[2]) > .005:
        raise ValueError('Separate the lift and XY travel')
    if xy and not 0. < xy_speed <= 150.:
        raise ValueError('Invalid XY travel speed')
    cmd = ('G1 X%.4f Y%.4f F%.1f' % (xy[0],xy[1],60.*xy_speed)
           if xy else 'G1 Z%.4f F300' % z)
    script(MOTION, cmd + '\nM400')
    new = state()
    if any(abs(a-b) > .008 for a,b in zip(dest, new['gcode_move']['gcode_position'])):
        raise RuntimeError('Unexpected endpoint')
    return new


def stationary(s):
    if s['manual_probe']['is_active']:
        raise RuntimeError('A manual probe is already active')


def drive():
    s = state()
    stationary(s)
    z = DRIVE_NOZZLE_Z
    clearance = max(z, s['gcode_move']['gcode_position'][2])
    s = move(s, clearance)
    if not at_xy(s, COIL_OVER_PAPER):
        s = move(s, clearance, COIL_OVER_PAPER)
    move(s, z)
    selected = parsed(script(READER, 'LDC_CALIBRATE_DRIVE_CURRENT CHIP=btt_eddy'),
                      'EDDY_AUTO_DRIVE ')
    if int(selected) != json.loads(CAL.read_text())['drive']:
        raise RuntimeError('Could not verify saved drive')
    print('Saved automatic drive', selected, 'at nozzle Z', z, flush=True)


def paper():
    if not CAL.is_file():
        raise RuntimeError('Run drive calibration first')
    s = state()
    stationary(s)
    saved_mesh = s['bed_mesh']['profile_name'] or ''
    if saved_mesh and not re.fullmatch(r'[A-Za-z0-9_.-]+', saved_mesh):
        raise ValueError('Unsupported mesh profile name')
    if PENDING.exists() and not saved_mesh:
        saved_mesh = json.loads(PENDING.read_text())['mesh']
    s = move(s, max(5., s['gcode_move']['gcode_position'][2]))
    script(MOTION, 'BED_MESH_CLEAR')
    s = state()
    s = move(s, s['gcode_move']['gcode_position'][2], PAPER_XY)
    s = move(s, 1.)
    record = dict(mesh=saved_mesh, origin=s['gcode_move']['homing_origin'][:3],
                  paper_xy=PAPER_XY, drive=json.loads(CAL.read_text())['drive'])
    atomic_json(str(PENDING), record)
    script(MOTION, 'MANUAL_PROBE')
    if not state()['manual_probe']['is_active']:
        raise RuntimeError('Manual probe did not start')
    print('Paper test active at X%.2f Y%.2f. Use TESTZ until light drag.' % PAPER_XY, flush=True)


def map_heights():
    session = json.loads(PENDING.read_text())
    s = state()
    if (not s['manual_probe']['is_active'] or not at_xy(s, PAPER_XY)
        or s['bed_mesh']['profile_name'] or s['gcode_move']['homing_origin'][:3] != session['origin']
        or session['drive'] != json.loads(CAL.read_text())['drive']):
        raise RuntimeError('Start a fresh paper test before mapping')
    zero_machine = float(parsed(script(MOTION, 'ACCEPT'), 'Z position is '))
    s = state()
    zero = s['gcode_move']['gcode_position'][2]
    if abs(zero_machine - s['toolhead']['position'][2]) > .008:
        raise RuntimeError('Paper reference disagrees with machine position')
    s = move(s, zero + 5.)
    s = move(s, zero + 5., COIL_OVER_PAPER)
    rows, observations = [], []
    try:
        for index in range(101):
            delta = .050 + .040 * index
            if (not at_xy(s, COIL_OVER_PAPER) or s['bed_mesh']['profile_name']
                or s['gcode_move']['homing_origin'][:3] != session['origin']):
                raise RuntimeError('Calibration coordinate system changed')
            s = move(s, zero + delta + .500)
            s = move(s, zero + delta)
            values = json.loads(parsed(script(READER, 'EDDY_CAL_STATION CHIP=btt_eddy'),
                                       'EDDY_STATION '))
            after = state()
            if (not at_xy(after, COIL_OVER_PAPER) or after['bed_mesh']['profile_name']
                or after['toolhead']['position'][:3] != s['toolhead']['position'][:3]):
                raise RuntimeError('Printer moved during acquisition')
            height = s['toolhead']['position'][2] - zero_machine
            rows.append([height, sum(values) / len(values)])
            observations.append(values)
            s = after
        validate_curve(rows)
        data = json.loads(CAL.read_text())
        if data['drive'] != session['drive']:
            raise RuntimeError('Drive changed during mapping')
        data.update(curve=rows, paper_xy=list(PAPER_XY), offset=list(OFFSET),
                    paper_z_origin=session['origin'][2])
        atomic_json(str(CAL), data)
        count = sum(map(len, observations))
        spread = math.sqrt(sum((f-r[1])**2 for r, obs in zip(rows, observations)
                               for f in obs) / count)
        print('Saved 101 stations, %d conversions, pooled deviation %.2f Hz' %
              (count, spread), flush=True)
    finally:
        atomic_json(str(REPORT), dict(drive=session['drive'], rows=rows, samples=observations))
        # A loss of homing or shutdown disallows any recovery motion.
        s = state()
        if at_xy(s, COIL_OVER_PAPER) and s['gcode_move']['homing_origin'][:3] == session['origin']:
            move(s, zero + 5.)
            if session['mesh'] and not s['bed_mesh']['profile_name']:
                script(MOTION, 'BED_MESH_PROFILE LOAD=' + session['mesh'])
        PENDING.unlink()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['drive', 'paper', 'map'])
    stage = parser.parse_args().stage
    with (ROOT / '.eddy-calibrate.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        {'drive': drive, 'paper': paper, 'map': map_heights}[stage]()
