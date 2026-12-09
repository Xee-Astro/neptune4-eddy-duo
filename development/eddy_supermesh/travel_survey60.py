"""One-time raw Eddy survey of the configured nozzle travel. Run in the reader directory."""
import fcntl
import gzip
import json
import math
import re
import socket
import threading
import time
from pathlib import Path
import eddy_console_io as eddy
import neptune_eddy_calibrate as n
from eddy_btt_calibration import validate_curve, height_at

root = Path(__file__).resolve().parent
cal = json.loads(n.CAL.read_text())
curve = cal['curve']
validate_curve(curve)
if cal['offset'] != [0., -58.] or cal['drive'] != 16:
    raise ValueError('Unexpected sensor configuration')
out = root / ('survey60-' + time.strftime('%Y%m%d-%H%M%S'))
out.mkdir()
trace, ties, errors = [], [], []
armed = threading.Event()

def motion_trace():
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(n.MOTION)
            req = dict(id=1, method='motion_report/dump_trapq',
                       params=dict(name='toolhead', response_template=dict(method='trap')))
            sock.sendall(json.dumps(req).encode() + b'\x03')
            buf = b''
            while True:
                packet = sock.recv(65536)
                if not packet:
                    raise RuntimeError('Motion trace disconnected')
                buf += packet
                while b'\x03' in buf:
                    msg, buf = buf.split(b'\x03', 1)
                    reply = json.loads(msg.decode())
                    if 'error' in reply:
                        raise RuntimeError(reply['error'])
                    if 'header' in reply.get('result', {}):
                        armed.set()
                    trace.extend(reply.get('params', {}).get('data', []))
    except Exception as err:
        errors.append(str(err))

def clock_tie():
    result = n.rpc(n.MOTION, 'objects/query', {'objects': {'toolhead': ['estimated_print_time']}})
    ties.append([result['eventtime'], result['status']['toolhead']['estimated_print_time']])

def cmd(code):
    return n.script(n.MOTION, code)

def reference():
    px, py = cal['paper_xy']
    cmd('G1 Z8.5 F300\nG1 X%.5f Y%.5f F1800\nG1 Z3 F300\nM400' %
        (px-cal['offset'][0], py-cal['offset'][1]))
    upper = height_at(curve, eddy.station(str(root)))
    if upper < 1.4:
        raise ValueError('Reference clearance failed')
    cmd('G1 Z2 F300\nM400')
    lower = height_at(curve, eddy.station(str(root)))
    if lower < .4 or abs(upper-lower-1.) > .08:
        raise ValueError('Reference one-millimetre response failed')
    return lower

def run():
    s = n.state()
    n.stationary(s)
    if abs(s['gcode_move']['homing_origin'][2]+1.250) > .005:
        raise ValueError('Unexpected Z offset')
    mesh = s['bed_mesh']['profile_name']
    if mesh and not re.fullmatch('[A-Za-z0-9_-]+', mesh):
        raise ValueError('Unexpected mesh name')
    eddy.ready(str(root))
    print('Homing before survey', flush=True)
    cmd('G28\nM400')
    s = n.state()
    lo, hi = [s['toolhead'][k][:2] for k in ('axis_minimum', 'axis_maximum')]
    if lo != [-4.5, 0.] or hi != [235.1, 235.1]:
        raise ValueError('Travel differs from confirmed rectangle')
    cmd('SAVE_GCODE_STATE NAME=EDDY_TRAVEL_SURVEY\nG90\nG1 Z8.5 F300\nM400\nBED_MESH_CLEAR')
    stream = eddy.Stream(str(root))
    try:
        s = n.state()
        if any(abs(s['toolhead']['position'][i]-s['gcode_move']['gcode_position'][i]) > .001 for i in (0,1)) or abs(s['toolhead']['position'][2]-s['gcode_move']['gcode_position'][2]+1.25) > .005:
            raise ValueError('Unexpected coordinate transformation')
        ref0 = reference()
        print('Reference gap %.4f mm' % ref0, flush=True)
        cmd('G1 Z8.5 F300\nG1 X-4.5 Y0 F1800\nG1 Z2 F300\nM400')
        threading.Thread(target=motion_trace, daemon=True).start()
        if not armed.wait(5):
            raise RuntimeError('Motion trace unavailable')
        stream.thread.start()
        deadline = time.monotonic()+8
        while stream.count < 10:
            if stream.error or time.monotonic() > deadline:
                raise RuntimeError(stream.error or 'No Eddy samples')
            time.sleep(.05)
        clock_tie()
        for j in range(60):
            if stream.error or errors or time.monotonic()-stream.samples[-1][0] > .5:
                raise RuntimeError(stream.error or errors or 'Stale Eddy stream')
            end_x = hi[0] if j % 2 == 0 else lo[0]
            commands = ['G1 X%.6f F9000' % end_x]
            if j < 59:
                commands.append('G1 Y%.6f F9000' % (hi[1]*(j+1)/59.))
            cmd('\n'.join(commands))
            clock_tie()
            if (j+1) % 10 == 0:
                print('Queued row %d/60' % (j+1), flush=True)
        cmd('M400')
        clock_tie()
        time.sleep(1.2)
        clock_tie()
        if errors or stream.error:
            raise RuntimeError(stream.error or errors)
        stream.stop.set()
        stream.thread.join(5.)
        if stream.thread.is_alive():
            raise RuntimeError('Sensor did not finish')
        data = dict(samples=list(stream.samples), trace=trace[:], ties=ties, cal=cal,
                    nozzle_min=lo, nozzle_max=hi, scan_z=2., speed=150.,
                    ref_start=ref0, machine_z=s['toolhead']['position'][2]-s['gcode_move']['gcode_position'][2]+2.)
        ref1 = reference()
        data['ref_end'] = ref1
        with gzip.open(str(out/'raw.json.gz'), 'wt') as f:
            json.dump(data, f, separators=(',', ':'))
        print('Survey stored', out.name, len(data['samples']), 'samples; reference drift', ref1-ref0, flush=True)
    finally:
        stream.stop.set()
        state = n.rpc(n.MOTION,'objects/query',{'objects':{'toolhead':['homed_axes'],'webhooks':['state'],'print_stats':['state']}})['status']
        if state['webhooks']['state']=='ready' and state['toolhead']['homed_axes']=='xyz' and state['print_stats']['state'] in ('standby','complete'):
            cmd('G1 Z8.5 F300\nM400\nG1 X0 Y0 F1800\nM400\nRESTORE_GCODE_STATE NAME=EDDY_TRAVEL_SURVEY')
            if mesh:
                cmd('BED_MESH_PROFILE LOAD='+mesh)

if __name__ == '__main__':
    with (root/'.eddy-calibrate.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run()
