"""Four-corner live Eddy adjustment with a fixed target and explicit next signals."""
import fcntl
import json
import re
import sys
import time
from pathlib import Path
from statistics import median
import neptune_eddy_calibrate as ctl
import eddy_console_io as reader
from eddy_btt_calibration import atomic_json, height_at, validate_curve

ROOT = ctl.ROOT
RUN = Path(sys.argv[1])
CORNERS = [('front-left',16.,18.),('front-right',218.8,18.),
           ('back-right',218.8,167.),('back-left',16.,167.)]
TOL = .020
SCAN_Z = 2.
cal = json.loads(ctl.CAL.read_text())
validate_curve(cal['curve'])
if (tuple(cal['offset']) != ctl.OFFSET or not 0 <= cal['drive'] <= 31
        or 'paper_z_origin' not in cal):
    raise ValueError('Unexpected Eddy calibration')

def cmd(line):
    return ctl.script(ctl.MOTION,line)

def show(message):
    print(message,flush=True)
    cmd('RESPOND MSG="'+message.replace(';',',')+'"')

def state():
    s = ctl.state()
    ctl.stationary(s)
    if abs(s['gcode_move']['homing_origin'][2]-cal['paper_z_origin']) > .005 or s['toolhead']['axis_maximum'][1]!=225:
        raise ValueError('Printer origin or travel changed')
    return s

def gap():
    return height_at(cal['curve'],reader.station(str(ROOT)))

def check_stop():
    if (RUN/'stop').exists():
        raise RuntimeError('Stopped by operator')

def corner_xy(i):
    return (CORNERS[i][1]-cal['offset'][0],CORNERS[i][2]-cal['offset'][1])

def check_location(i):
    s=state()
    if (s['bed_mesh']['profile_name'] or not ctl.at_xy(s,corner_xy(i))
            or abs(s['gcode_move']['gcode_position'][2]-SCAN_Z)>.008):
        raise ValueError('Corner hold interrupted by another printer command')
    return s

def position(i,xy_speed=30.):
    check_stop()
    s=state()
    if s['bed_mesh']['profile_name']:
        raise ValueError('Unexpected active mesh')
    s=ctl.move(s,8.5)
    check_stop()
    s=ctl.move(s,8.5,corner_xy(i),xy_speed=xy_speed)
    check_stop()
    s=ctl.move(s,3.)
    upper=gap()
    if upper<1.5:
        raise ValueError('Insufficient clearance for Z2')
    check_stop()
    ctl.move(s,SCAN_Z)
    lower=gap()
    if lower<.5 or abs((upper-lower)-1.)>.10:
        raise ValueError('Unexpected one-millimetre sensor response')
    check_location(i)
    return SCAN_Z-lower

def sample(i):
    check_stop()
    check_location(i)
    g=gap()
    if g<.5:
        raise ValueError('Insufficient indicated clearance')
    return SCAN_Z-g

def measure_corners(xy_speed=30.):
    values=[]
    for i,(name,x,y) in enumerate(CORNERS):
        first=position(i,xy_speed)
        v=median([first,sample(i),sample(i)])
        values.append(v)
        print('BASE %s %+.4f'%(name,v),flush=True)
    return values
