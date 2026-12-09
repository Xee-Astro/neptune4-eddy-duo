"""Automatic Eddy-assisted screw leveling for the Neptune. XY distances in mm."""
import errno
import html
from pathlib import Path
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parent
SESSION = ROOT / 'edylvl-session'
SPEED = 150.
BED_TOL = .020
STEP_TOL = .006
STABLE = 10
COUNTDOWN = 10
NAMES = ('front-left', 'front-right', 'back-right', 'back-left')


def styled(text, color):
    return "<span style='color:%s'>%s</span>" % (color, text)


def bold(text):
    return "<b style='font-weight:700!important'>%s</b>" % text


def guide(name, height, aim, streak):
    delta = aim-height
    prefix = '%s | %+.3f mm | step target %+.3f | ' % (name, height, aim)
    if abs(delta) > STEP_TOL:
        label, color = ('RAISE', 'red') if delta > 0 else ('LOWER', 'deepskyblue')
        return prefix + styled(label+' '+bold('%.3f mm' % abs(delta)), color)
    status = styled('ON TARGET', 'limegreen')
    if streak < STABLE:
        return prefix + status + ' %d/%d' % (streak, STABLE)
    left = STABLE + COUNTDOWN - streak
    return prefix + status + ' | Hands clear, moving in ' + styled(bold(str(left)), 'red')


def hold(sample, show, name, aim, pause=time.sleep):
    streak = 0
    while True:
        h = sample()
        streak = streak + 1 if abs(h-aim) <= STEP_TOL else 0
        if streak >= STABLE + COUNTDOWN:
            return h
        show(guide(name, h, aim, streak))
        pause(1.)


def level(read, turn, show):
    """Each column maps an achieved local knob adjustment to four surveyed heights."""
    import numpy as np
    y = np.array(read(), dtype=float)
    low = int(y.argmin())
    target = (y[low]+y[(low+2)%4])*.5
    show('Fixed bed target %+.3f mm; four-corner tolerance +/-%.3f mm.' % (target, BED_TOL))
    response = np.eye(4)
    known = set()
    number = 0
    stagnant = 0

    def residual():
        return float(np.max(np.abs(target-y)))

    def adjust(i, amount, learning):
        nonlocal y
        before = y
        achieved = turn(i, amount, learning)
        y = np.array(read(), dtype=float)
        # Tiny movements amplify the re-positioning noise in the inferred column.
        if abs(achieved) >= .060:
            measured = (y-before)/achieved
            if not np.isfinite(measured).all():
                raise ValueError('Invalid measured screw response')
            if i in known:
                response[:, i] = .5*(response[:, i]+measured)
            else:
                response[:, i] = measured
            known.add(i)
        show('Recheck FL %+.3f, FR %+.3f, BR %+.3f, BL %+.3f mm. Worst error %.3f mm.' %
             tuple(list(y)+[residual()]))

    while residual() > BED_TOL:
        number += 1
        show('Adjustment round %d' % number)
        start = residual()
        remaining = list(range(4))
        if number == 1 and start <= .06:
            # Near level: try one ordinary correction before asking for test turns.
            i = int(np.argmax(abs(target-y)))
            adjust(i, target-y[i], False)
            continue
        if len(known) < 4:
            # Four isolated observable moves identify all sixteen response entries.
            for i in sorted(set(remaining)-known, key=lambda k: -abs(target-y[k])):
                amount = float(np.clip(abs(target-y[i]), .100, .180))
                adjust(i, amount if target >= y[i] else -amount, True)
                if residual() <= BED_TOL:
                    break
            continue
        while remaining and residual() > BED_TOL:
            # Solve for the moves still available in this round. Discard very weak
            # singular directions instead of commanding large opposing knob turns.
            moves = np.linalg.lstsq(response[:, remaining], target-y, rcond=.04)[0]
            k = int(np.argmax(np.abs(moves)))
            i = remaining.pop(k)
            amount = float(np.clip(moves[k], -.25, .25))
            if abs(amount) <= STEP_TOL:
                break
            adjust(i, amount, False)
        stagnant = stagnant+1 if residual() >= start-.003 else 0
        if stagnant >= 2 and residual() > BED_TOL:
            known.clear()
            stagnant = 0
            show('Response changed or the residual is near the measurement floor. Re-measuring screw coupling.')
    show('All four corners passed. Target %+.3f mm, worst error %.3f mm, spread %.3f mm, %d adjustment rounds.' %
         (target, residual(), float(np.ptp(y)), number))
    return target, y, number


def worker():
    from statistics import median
    import live_corner_match as bed
    bed.RUN = SESSION
    bed.check_stop()
    bed.reader.ready(str(ROOT))
    # Allow an idle, unhomed printer to start. Validate the calibration offset
    # separately before homing, and again before any descent.
    initial = bed.ctl.rpc(bed.ctl.MOTION, 'objects/query', {'objects': {
        'webhooks':['state'], 'print_stats':['state'], 'manual_probe':['is_active'],
        'pause_resume':['is_paused'], 'motion_report':['live_velocity'],
        'extruder':['target'], 'heater_bed':['target'], 'bed_mesh':['profile_name'],
        'gcode_move':['homing_origin','absolute_coordinates','speed_factor'],
        'toolhead':['axis_maximum','max_velocity']}})['status']
    coords = initial['gcode_move']
    if (initial['webhooks']['state'] != 'ready' or initial['print_stats']['state'] not in ('standby','complete')
        or initial['manual_probe']['is_active'] or initial['pause_resume']['is_paused']
        or abs(initial['motion_report']['live_velocity'])>.001 or initial['extruder']['target']
        or initial['heater_bed']['target'] or not coords['absolute_coordinates']
        or abs(coords['speed_factor']-1.)>.001 or abs(coords['homing_origin'][2]-bed.cal['paper_z_origin'])>.005
        or initial['toolhead']['axis_maximum'][1] != 225. or initial['toolhead']['max_velocity']<SPEED):
        raise ValueError('Need idle printer, heaters off, absolute mode, 100% speed, the calibrated Z origin and Y225 limit')
    original = initial['bed_mesh']['profile_name']
    if original and not bed.re.fullmatch('[A-Za-z0-9_-]+', original):
        raise ValueError('Unexpected mesh name')
    bed.show('Starting EDYLVL. Clear the bed. Automatic XY travel at 150 mm/s. EDYLVL_STOP stops the routine.')
    bed.check_stop()
    bed.cmd('G28\nM400')
    bed.ctl.move(bed.state(), 8.5)
    bed.cmd('BED_MESH_CLEAR')
    def read():
        return bed.measure_corners(xy_speed=SPEED)
    def turn(i, amount, learning):
        first = bed.position(i, xy_speed=SPEED)
        h0 = median((first,bed.sample(i),bed.sample(i)))
        aim = h0+amount
        bed.show('%s | %s | aim for %+.3f mm (+/-%.3f), then release the knob.' %
                 (NAMES[i], 'measuring screw coupling' if learning else 'coupling correction', aim, STEP_TOL))
        end = hold(lambda:bed.sample(i), bed.show, NAMES[i], aim)
        return end-h0
    try:
        level(read,turn,bed.show)
        bed.ctl.move(bed.state(),8.5)
    finally:
        if original and not bed.state()['bed_mesh']['profile_name']:
            bed.cmd('BED_MESH_PROFILE LOAD='+original)


def launch(action):
    import fcntl
    SESSION.mkdir(exist_ok=True)
    stop = SESSION/'stop'
    if action == 'stop':
        stop.touch()
        print('EDYLVL stop requested.')
        return
    if action != 'start':
        raise ValueError('Unknown action')
    with (ROOT/'.eddy-calibrate.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as err:
            if err.errno not in (errno.EAGAIN,errno.EACCES):
                raise
            print('Eddy is already in use.')
            return
        if stop.exists():
            stop.unlink()
        with (SESSION/'last.log').open('w') as log:
            subprocess.Popen([sys.executable,'-u',str(Path(__file__).resolve()),'worker'],
                             cwd=str(ROOT), start_new_session=True, pass_fds=(lock.fileno(),),
                             stdin=subprocess.DEVNULL,stdout=log,stderr=log)
        print('EDYLVL starting.')


if __name__ == '__main__':
    if sys.argv[1:] == ['worker']:
        try:
            worker()
        except Exception as exc:
            traceback.print_exc()
            import live_corner_match as bed
            bed.show('EDYLVL ended: '+html.escape(str(exc)).replace('"',"'")[:210])
            sys.exit(1)
    else:
        launch(sys.argv[1])
