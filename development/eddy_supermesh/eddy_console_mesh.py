# SPDX-License-Identifier: GPL-3.0-or-later
"""Console bed meshing for the stock Neptune host and a separate calibrated Eddy."""
from __future__ import division
import bisect
import fcntl
import json
import math
import os
import stat
import tempfile
import threading

from . import bed_mesh, eddy_console_io as reader
from .eddy_btt_calibration import atomic_json, validate_curve


def grid(a, b, count):
    return [a + (b-a)*i/(count-1) for i in range(count)]


def finite(v):
    return not (math.isnan(v) or math.isinf(v))


def parse(g, bounds, vmax):
    keys = set(g.get_command_parameters())
    unknown = keys - set('X1 Y1 X2 Y2 NX NY SPEED MODE SAVE Z RAPID CROSS'.split())
    if unknown:
        raise ValueError('Unknown EDDY_MESH parameters: '+', '.join(sorted(unknown)))
    coords = [g.get_float(k) for k in ('X1','X2','Y1','Y2')]
    if not all(finite(v) for v in coords):
        raise ValueError('Coordinates must be finite')
    x0,x1 = sorted(coords[:2])
    y0,y1 = sorted(coords[2:])
    left,right,front,rear = bounds
    if not (left <= x0 < x1 <= right and front <= y0 < y1 <= rear):
        raise ValueError('Eddy bed bounds X %.2f..%.2f, Y %.2f..%.2f mm; give two opposite corners' % bounds)
    nx = g.get_int('NX',30,minval=3,maxval=30)
    ny = g.get_int('NY',30,minval=3,maxval=30)
    speed = g.get_float('SPEED',15.,above=0.,maxval=vmax)
    if not finite(speed):
        raise ValueError('Speed must be finite')
    mode = g.get('MODE','C').upper()
    if mode not in ('C','P'):
        raise ValueError('MODE must be C or P')
    save = g.get_int('SAVE',1,minval=0,maxval=1)
    z = g.get_float('Z',.8,minval=.8,maxval=2.)
    rapid = g.get_int('RAPID',0,minval=0,maxval=1)
    cross = g.get_int('CROSS',0,minval=0,maxval=1)
    if cross and mode != 'C':
        raise ValueError('CROSS=1 requires MODE=C')
    if not finite(z) or (rapid and mode != 'C'):
        raise ValueError('Use a finite Z; RAPID=1 requires MODE=C')
    return grid(x0,x1,nx), grid(y0,y1,ny), speed, mode, save, z, rapid, cross


def background(reactor, fn, *args):
    result = []
    def work():
        try:
            result.append((True,fn(*args)))
        except Exception as err:
            result.append((False,str(err)))
    thread = threading.Thread(target=work)
    thread.daemon = True
    thread.start()
    while not result:
        reactor.pause(reactor.monotonic()+.025)
    ok,value = result[0]
    if not ok:
        raise ValueError(value)
    return value


class Acquisition(object):
    def __init__(self, owner, xs, ys, speed, curve, z, scan_z, rapid, vertical=False):
        self.owner, self.speed, self.vertical = owner,speed,vertical
        self.along, self.across = (ys,xs) if vertical else (xs,ys)
        self.z = z
        self.scan_z, self.rapid = scan_z, rapid
        self.freq = [p[1] for p in reversed(curve)]
        self.height = [p[0] for p in reversed(curve)]
        self.rows = [[None]*len(self.along) for line in self.across]
        self.dist = [[float('inf')]*len(self.along) for line in self.across]
        self.pitch = self.along[1]-self.along[0]
        self.line_pitch = self.across[1]-self.across[0]

    def xy(self, along, across):
        return (across,along) if self.vertical else (along,across)

    def surface(self, hz):
        if not self.freq[0] <= hz <= self.freq[-1]:
            raise ValueError('Frequency outside saved Eddy calibration')
        i = min(len(self.freq)-2,max(0,bisect.bisect_right(self.freq,hz)-1))
        f = (hz-self.freq[i])/(self.freq[i+1]-self.freq[i])
        return self.scan_z-(self.height[i]+f*(self.height[i+1]-self.height[i]))

    def sweep(self, row_ids, reverse=False):
        # Subdivide slow straight moves without flushing the planner between them.
        # Short collinear segments allow recent motion history to be consumed online.
        o = self.owner
        xstart,ystart = self.xy(self.along[-1] if reverse else self.along[0],
                                self.across[row_ids[0]])
        o.position(xstart,ystart,self.z)
        stream = reader.Stream(o.root)
        stream.thread.start()
        reactor = o.reactor
        clock = o.printer.lookup_object('mcu').estimated_print_time
        trace = o.motion.trapqs['toolhead']
        errors = []
        # Klipper RapidScanHelper's speed-scaled window, centered on the
        # planner callback at each target as in EddyScanningProbe.
        half_window = min(2.,(1.+max(0.,1.-self.speed/125.))*self.speed/125.)/self.speed
        events, windows = [], {}
        def drain(cutoff):
            group = []
            while stream.samples and stream.samples[0][0] <= cutoff:
                t,u,hz = stream.samples.popleft()
                group.append((clock(t),u,hz))
            if not group:
                return
            if self.rapid:
                stamps = [s[0] for s in group]
                for t,j,i in events:
                    if t < stamps[0]-half_window or t > stamps[-1]+half_window:
                        continue
                    low = bisect.bisect_left(stamps,t-half_window)
                    high = bisect.bisect_right(stamps,t+half_window)
                    for stamp,unc,hz in group[low:high]:
                        if 0 <= unc <= .012 and self.freq[0] <= hz <= self.freq[-1]:
                            windows.setdefault((j,i),[]).append(hz)
                return
            moves, backing = trace.extract_trapq(group[0][0]-.01,group[-1][0]+.01)
            starts = [m.print_time for m in moves]
            for t,u,hz in group:
                k = bisect.bisect_right(starts,t)-1
                if k < 0:
                    continue
                m = moves[k]
                dt = t-m.print_time
                direction = m.y_r if self.vertical else m.x_r
                if not (0 <= dt <= m.move_t and abs(direction)>.99999 and abs(m.start_z-self.z)<.003):
                    continue
                along,across = self.xy(m.start_x+o.ox,m.start_y+o.oy)
                j = int(round((across-self.across[0])/self.line_pitch))
                if not 0 <= j < len(self.across) or abs(across-self.across[j])>min(.003,self.line_pitch*.2):
                    continue
                position = along+direction*(m.start_v+.5*m.accel*dt)*dt
                i = int(round((position-self.along[0])/self.pitch))
                if not 0 <= i < len(self.along):
                    continue
                miss = abs(position-self.along[i])
                velocity = abs(m.start_v+m.accel*dt)
                if (not 0 <= u <= .012 or miss>min(.15,self.pitch*.45)
                    or miss+velocity*u>min(.24,self.pitch*.49) or miss>=self.dist[j][i]):
                    continue
                self.rows[j][i] = self.surface(hz)
                self.dist[j][i] = miss

        def collect(now):
            try:
                drain(now-2.5)
            except Exception as err:
                errors.append(str(err))
                return reactor.NEVER
            return now+.25
        timer = None
        try:
            deadline = reactor.monotonic()+7.
            while stream.count < 5:
                if stream.error or reactor.monotonic()>deadline:
                    raise ValueError(stream.error or 'Eddy stream did not arm')
                reactor.pause(reactor.monotonic()+.025)
            # Drop stationary pre-roll and any pre-scan motion.
            stream.samples.clear()
            if self.rapid:
                o.head.dwell(.08)
            timer = reactor.register_timer(collect,reactor.monotonic()+.25)
            for order,j in enumerate(row_ids):
                across = self.across[j]
                backward = bool(order%2)^reverse
                a,b = (self.along[-1],self.along[0]) if backward else (self.along[0],self.along[-1])
                if self.rapid:
                    indices = range(len(self.along))
                    for i in (reversed(indices) if backward else indices):
                        if errors or stream.error:
                            raise ValueError(stream.error or errors[0])
                        x,y = self.xy(self.along[i],across)
                        o.move(x,y,None,self.speed)
                        o.head.register_lookahead_callback(
                            lambda t,j=j,i=i: events.append((t,j,i)))
                    continue
                x,y = self.xy(a,across)
                o.move(x,y,None,self.speed)
                count = max(1,int(math.ceil(abs(b-a)/max(self.speed*1.5,.02))))
                for k in range(1,count+1):
                    if errors or stream.error:
                        raise ValueError(stream.error or errors[0])
                    x,y = self.xy(a+(b-a)*k/count,across)
                    o.move(x,y,None,self.speed)
            o.head.wait_moves()
            reactor.pause(reactor.monotonic()+.15)
            if errors or stream.error:
                raise ValueError(stream.error or errors[0])
            drain(reactor.monotonic())
            if self.rapid:
                for (j,i),values in windows.items():
                    if self.rows[j][i] is None:
                        self.rows[j][i] = self.surface(sum(values)/len(values))
        finally:
            if timer is not None:
                reactor.unregister_timer(timer)
            stream.stop.set()
            while stream.thread.is_alive():
                reactor.pause(reactor.monotonic()+.025)

    def run(self,mode):
        o = self.owner
        if mode=='P':
            o.position(self.along[0],self.across[0],self.z)
            for j,y in enumerate(self.across):
                indices = range(len(self.along))
                for i in (reversed(indices) if j%2 else indices):
                    o.move(self.along[i],y,None,self.speed)
                    o.head.wait_moves()
                    self.rows[j][i] = self.surface(background(o.reactor,reader.station,o.root))
                if (j+1)%5==0:
                    o.gcode.respond_info('Eddy stationary rows complete: %d/%d'%(j+1,len(self.across)))
        else:
            self.sweep(list(range(len(self.across))))
            for attempt in range(2):
                missing = [j for j,r in enumerate(self.rows) if None in r]
                if not missing:
                    break
                for j in missing:
                    self.sweep([j],bool((j+attempt+1)%2))
            missing = sum(r.count(None) for r in self.rows)
            if missing:
                raise ValueError('%d grid positions missed; try a lower SPEED or MODE=P' % missing)
        bed_rows = zip(*self.rows) if self.vertical else self.rows
        return [[round(v,6) for v in r] for r in bed_rows]


class EddyConsoleMesh(object):
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.motion = self.printer.load_object(config,'motion_report')
        self.root = os.path.expanduser(config.get('reader_directory'))
        self.path = os.path.join(os.path.dirname(os.path.abspath(
            self.printer.get_start_args()['config_file'])),'eddy.cfg')
        self.required_origin = config.getfloat('paper_z_origin')
        self.gcode.register_command('EDDY_MESH',self.command,
            desc='Eddy bed corners X1 Y1 X2 Y2, SPEED (mm/s), NX NY (3..30), MODE C/P')

    def move(self,x=None,y=None,z=None,speed=5.):
        self.head.manual_move([None if x is None else x-self.ox,
                               None if y is None else y-self.oy,z],speed)

    def position(self,x,y,z):
        self.move(z=max(self.clear,self.head.get_position()[2]))
        self.move(x,y,speed=30.)
        self.move(z=z)
        self.head.wait_moves()

    def save(self,rows,xs,ys):
        params = dict(min_x=xs[0],max_x=xs[-1],min_y=ys[0],max_y=ys[-1],
                      x_count=len(xs),y_count=len(ys),mesh_x_pps=0,mesh_y_pps=0,
                      algo='direct',tension=.2)
        # Exercise the same native parser/construction used on manual LOAD.
        candidate = bed_mesh.ZMesh(params)
        candidate.build_mesh(rows)
        profiles = dict(self.bed.pmgr.profiles)
        profiles['eddy'] = dict(points=rows,mesh_params=params)
        with open(self.path) as old:
            header = old.readline().strip().lower()
            if header != '[bed_mesh eddy]' and not (header == '# awaiting first eddy scan' and not old.read().strip()):
                raise ValueError('Unexpected existing eddy.cfg')
        fd,tmp = tempfile.mkstemp(prefix='.eddy-mesh-',dir=os.path.dirname(self.path))
        try:
            with os.fdopen(fd,'w') as out:
                os.fchmod(out.fileno(),stat.S_IMODE(os.stat(self.path).st_mode))
                out.write('[bed_mesh eddy]\nversion: %d\n' % bed_mesh.PROFILE_VERSION)
                for key in sorted(params):
                    out.write('%s: %s\n'%(key,params[key]))
                out.write('points:\n')
                for row in rows:
                    out.write('  '+','.join('%.6f'%v for v in row)+'\n')
                out.flush()
                os.fsync(out.fileno())
            os.rename(tmp,self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        self.bed.pmgr.profiles = profiles
        self.bed.update_status()

    def command(self,g):
        try:
            self.execute(g)
        except (ValueError, IOError, OSError, KeyError) as err:
            raise g.error('EDDY_MESH: '+str(err))

    def execute(self,g,print_start=False):
        self.head = self.printer.lookup_object('toolhead')
        self.bed = self.printer.lookup_object('bed_mesh')
        now = self.reactor.monotonic()
        limits = self.head.get_status(now)
        with open(os.path.join(self.root,'eddy-btt-calibration.json')) as source:
            data = json.load(source)
        self.ox,self.oy = data['offset']
        validate_curve(data['curve'])
        lo,hi = limits['axis_minimum'],limits['axis_maximum']
        bounds = (max(0.,lo[0]+self.ox),min(235.,hi[0]+self.ox),
                  max(0.,lo[1]+self.oy),min(235.,hi[1]+self.oy))
        xs,ys,speed,mode,save,scan_z,rapid,cross = parse(g,bounds,limits['max_velocity'])
        stats = self.printer.lookup_object('print_stats').get_status(now)
        manual = self.printer.lookup_object('manual_probe').get_status(now)
        if (stats['state']=='paused' or (stats['state']=='printing' and not print_start)
                or manual['is_active']):
            raise ValueError('Finish the active print or paper test before meshing')
        with open(os.path.join(self.root,'.eddy-calibrate.lock'),'a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            background(self.reactor,reader.ready,self.root)
            self.acquire(g,xs,ys,speed,mode,save,data,scan_z,rapid,cross)

    def acquire(self,g,xs,ys,speed,mode,save,data,scan_z,rapid,cross):
        previous_name = self.bed.pmgr.current_profile
        previous_mesh = self.bed.get_mesh()
        g.respond_info('Homing for %dx%d Eddy mesh at %.3g mm/s, mode %s'%
                       (len(xs),len(ys),speed,mode))
        self.gcode.run_script_from_command('G28')
        self.head.wait_moves()
        if self.head.get_status(self.reactor.monotonic())['homed_axes']!='xyz':
            raise ValueError('Homing incomplete')
        self.bed.set_mesh(None)
        self.bed.pmgr.current_profile = ''
        clear = None
        rows = None
        try:
            s = self.printer.lookup_object('gcode_move').get_status(self.reactor.monotonic())
            origin = s['homing_origin'][2]
            if abs(origin-self.required_origin)>.005:
                raise ValueError('Live Z offset %.3f differs from paper calibration %.3f'%
                                 (origin,self.required_origin))
            zbase = self.head.get_position()[2]-s['gcode_position'][2]
            if abs(origin-zbase)>.005:
                raise ValueError('Unexpected extra Z coordinate shift')
            clear = self.clear = zbase+8.5
            acq = Acquisition(self,xs,ys,speed,data['curve'],zbase+scan_z,scan_z,rapid)
            px,py = data['paper_xy']
            # Measure one mm above scan Z before authorizing the final descent.
            self.position(px,py,acq.z+1.)
            upper_gap = scan_z-acq.surface(background(self.reactor,reader.station,self.root))
            if upper_gap-1. < .4:
                raise ValueError('Insufficient measured clearance for scan Z; check the paper reference')
            def reference():
                self.position(px,py,acq.z)
                return acq.surface(background(self.reactor,reader.station,self.root))
            start = reference()
            lower_gap = scan_z-start
            if lower_gap < .4 or abs((upper_gap-lower_gap)-1.)>.08:
                raise ValueError('Reference response disagrees with the 1 mm approach; check Z calibration')
            g.respond_info('Eddy reference reads %.3f mm at commanded Z%.3f; mesh uses the saved curve.'%(lower_gap,scan_z))
            rows = acq.run(mode)
            if cross:
                g.respond_info('X pass complete; scanning along Y')
                y_scan = Acquisition(self,xs,ys,speed,data['curve'],zbase+scan_z,
                                     scan_z,rapid,vertical=True)
                x_rows,y_rows = rows,y_scan.run(mode)
                pairs = [list(zip(xrow,yrow)) for xrow,yrow in zip(x_rows,y_rows)]
                rows = [[round((x+y)*.5,6) for x,y in row] for row in pairs]
                diffs = [x-y for row in pairs for x,y in row]
                rms = math.sqrt(sum(v*v for v in diffs)/len(diffs))
                peak = max(abs(v) for v in diffs)
            drift = reference()-start
            if abs(drift)>.08:
                raise ValueError('Paper reference drifted %.3f mm'%drift)
        finally:
            try:
                if clear is not None and self.head.get_status(self.reactor.monotonic())['homed_axes']=='xyz':
                    self.move(z=max(clear,self.head.get_position()[2]))
                    self.head.wait_moves()
            finally:
                self.bed.pmgr.current_profile = previous_name
                self.bed.set_mesh(previous_mesh)
        if cross:
            atomic_json(os.path.join(self.root,'eddy-last-cross.json'),
                        dict(x=xs,y=ys,x_pass=x_rows,y_pass=y_rows,speed=speed,
                             scan_z=scan_z,drift=drift,rms=rms,peak=peak))
            g.respond_info('X/Y agreement: RMS %.4f mm, maximum %.4f mm'%(rms,peak))
        if save:
            self.save(rows,xs,ys)
            if previous_name=='eddy':
                self.bed.pmgr.current_profile = ''
                self.bed.set_mesh(None)
        else:
            atomic_json(os.path.join(self.root,'eddy-last-test.json'),
                        dict(points=rows,x=xs,y=ys,speed=speed,mode=mode,
                             scan_z=scan_z,reference_gap=lower_gap,drift=drift))
        g.respond_info('%dx%d measured; reference drift %.4f mm. %s'%
                       (len(xs),len(ys),drift,'Saved profile eddy for manual loading.'
                        if save else 'Test complete; profile preserved.'))


def load_config(config):
    return EddyConsoleMesh(config)
