# SPDX-License-Identifier: GPL-3.0-or-later
"""Route Orca first-layer footprints and combine Eddy and stock measurements."""
from __future__ import division
import math
import fcntl
import os
import stat
import tempfile
from . import bed_mesh


def grid(lo, hi, count):
    return [lo + (hi-lo)*i/(count-1) for i in range(count-1)] + [hi]


def finite(v):
    return not (math.isnan(v) or math.isinf(v))


def project(box, x, y):
    return max(box[0],min(x,box[2])), max(box[1],min(y,box[3]))


def contains(box, x, y):
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def bounds(profile):
    p = profile['mesh_params']
    return p['min_x'], p['min_y'], p['max_x'], p['max_y']


def route(lo, hi, plate, eddy):
    if (not all(finite(v) for v in lo+hi) or not contains(plate,*lo)
        or not contains(plate,*hi) or lo[0]>=hi[0] or lo[1]>=hi[1]):
        raise ValueError('Footprint must have positive area and fit the printable bed')
    return 'eddy' if contains(eddy,*lo) and contains(eddy,*hi) else 'eddy_full'


def profile(box, rows):
    ny,nx = len(rows),len(rows[0])
    if nx<2 or ny<2 or any(len(row)!=nx or not all(finite(v) for v in row) for row in rows):
        raise ValueError('Invalid measured matrix')
    params = dict(min_x=box[0],min_y=box[1],max_x=box[2],max_y=box[3],
                  x_count=nx,y_count=ny,mesh_x_pps=0,mesh_y_pps=0,algo='direct',tension=.2)
    return dict(mesh_params=params,points=rows)


def sample(p, x, y):
    box = bounds(p)
    x,y = project(box,x,y)
    rows = p['points']
    nx,ny = len(rows[0]),len(rows)
    fx = (x-box[0])*(nx-1)/(box[2]-box[0])
    fy = (y-box[1])*(ny-1)/(box[3]-box[1])
    i,j = min(int(fx),nx-2),min(int(fy),ny-2)
    u,v = fx-i,fy-j
    return ((1-v)*((1-u)*rows[j][i]+u*rows[j][i+1])
            +v*((1-u)*rows[j+1][i]+u*rows[j+1][i+1]))


def combine(eddy, stock, plate):
    eb,sb = bounds(eddy),bounds(stock)
    overlap = max(eb[0],sb[0]),max(eb[1],sb[1]),min(eb[2],sb[2]),min(eb[3],sb[3])
    if overlap[0]>=overlap[2] or overlap[1]>=overlap[3]:
        raise ValueError('No shared area to register the two probes')

    def height(x,y):
        # For unmeasured coordinates, hold the nearest measured edge or corner.
        e = project(eb,x,y)
        s = project(sb,x,y)
        if (e[0]-x)**2+(e[1]-y)**2 <= (s[0]-x)**2+(s[1]-y)**2:
            return sample(eddy,*e)
        # At the seam both descriptions agree exactly. Only the stock height
        # CHANGE from the shared boundary enters the result, cancelling its Z zero.
        a = project(overlap,*s)
        return sample(eddy,*a) + (sample(stock,*s)-sample(stock,*a))

    xs,ys = grid(plate[0],plate[2],30),grid(plate[1],plate[3],30)
    return profile(plate,[[round(height(x,y),6) for x in xs] for y in ys])


def stock_mask(xs,ys,eddy_box):
    # Measure every vertex supporting a stock cell outside the Eddy rectangle,
    # including the shared boundary. Row endpoints also bound interior infill.
    mask=[[i in (0,len(xs)-1) for i in range(len(xs))] for y in ys]
    for j in range(len(ys)-1):
        for i in range(len(xs)-1):
            if contains(eddy_box,xs[i],ys[j]) and contains(eddy_box,xs[i+1],ys[j+1]):
                continue
            for jj in (j,j+1):
                mask[jj][i]=mask[jj][i+1]=True
    return mask


def complete_stock_row(xs,row):
    # Klipper profiles must be rectangular. These infill nodes are inside
    # Eddy coverage; the final map takes its heights directly from the Eddy.
    anchors=[i for i,v in enumerate(row) if v is not None]
    for a,b in zip(anchors,anchors[1:]):
        for i in range(a+1,b):
            t=(xs[i]-xs[a])/(xs[b]-xs[a])
            row[i]=round(row[a]+t*(row[b]-row[a]),6)
    return row


class EddyHybridMesh(object):
    def __init__(self, config):
        self.printer = config.get_printer()
        self.gcode = self.printer.lookup_object('gcode')
        self.eddy_box = tuple(config.getfloatlist('eddy_min',count=2) +
                              config.getfloatlist('eddy_max',count=2))
        self.plate = (0.,0.)+tuple(config.getfloatlist('bed_max',count=2))
        stock = config.getsection('bed_mesh')
        self.stock_box = tuple(stock.getfloatlist('mesh_min',count=2) +
                               stock.getfloatlist('mesh_max',count=2))
        for box in (self.eddy_box,self.stock_box):
            if (box[0]>=box[2] or box[1]>=box[3] or
                not contains(self.plate,*box[:2]) or not contains(self.plate,*box[2:])):
                raise config.error('Invalid configured hybrid mesh bounds')
        self.path=os.path.join(os.path.dirname(os.path.abspath(
            self.printer.get_start_args()['config_file'])), 'eddy-hybrid-profiles.cfg')
        self.gcode.register_command('SMART_EDDY_MESH',self.smart,
            desc='Full Eddy scan; add stock coverage if Orca footprint exceeds Eddy limits')
        self.gcode.register_command('EXTRMSH',self.extra,
            desc='Measure EXT with the stock probe; combine it with the saved full Eddy profile')

    def get_status(self, eventtime):
        return dict(eddy_min=self.eddy_box[:2],eddy_max=self.eddy_box[2:])

    def validate_start(self,g):
        t=self.printer.get_reactor().monotonic()
        stats=self.printer.lookup_object('print_stats').get_status(t)
        manual=self.printer.lookup_object('manual_probe').get_status(t)
        sd=self.printer.lookup_object('virtual_sdcard',None)
        start=bool(sd and sd.is_cmd_from_sd() and stats['filament_used']<=.0001)
        if manual['is_active'] or stats['state']=='paused' or (stats['state']=='printing' and not start):
            raise g.error('Hybrid meshing requires idle printer or SD start G-code before extrusion')
        return start

    def smart(self,g):
        try:
            def pair(key):
                values=tuple(float(v) for v in g.get(key).split(','))
                if len(values)!=2:
                    raise ValueError(key+' requires two coordinates')
                return values
            result=route(pair('MESH_MIN'),pair('MESH_MAX'),self.plate,self.eddy_box)
            if g.get_int('CHECK',0,minval=0,maxval=1):
                g.respond_info('Plan: full 30x30 Eddy; '+('load eddy' if result=='eddy'
                               else 'measure EXT border and overlap on 7x9 grid, combine and load eddy_full'))
                return
            start=self.validate_start(g)
            driver=self.printer.lookup_object('eddy_console_mesh')
            origin=self.printer.lookup_object('gcode_move').get_status(
                self.printer.get_reactor().monotonic())['homing_origin'][2]
            if abs(origin-driver.required_origin)>.005:
                raise ValueError('Live Z offset %.3f differs from Eddy calibration %.3f' %
                                 (origin,driver.required_origin))
            x1,y1,x2,y2=self.eddy_box
            p=dict(X1=x1,Y1=y1,X2=x2,Y2=y2,NX=30,NY=30,SPEED=150,Z=2,
                   MODE='C',RAPID=1,CROSS=1,SAVE=1)
            command=self.gcode.create_gcode_command('EDDY_MESH','EDDY_MESH',
                                                    dict((k,str(v)) for k,v in p.items()))
            driver.execute(command,print_start=start)
            bed=self.printer.lookup_object('bed_mesh')
            if result=='eddy':
                bed.pmgr.load_profile('eddy')
                g.respond_info('Footprint inside Eddy reach: fresh eddy loaded')
            else:
                self.extension(g,bed)
        except (ValueError, IOError, OSError, KeyError) as err:
            raise g.error('SMART_EDDY_MESH: '+str(err))

    def extra(self,g):
        try:
            self.validate_start(g)
            self.extension(g,self.printer.lookup_object('bed_mesh'))
        except (ValueError, IOError, OSError, KeyError) as err:
            raise g.error('EXTRMSH: '+str(err))

    def extension(self,g,bed):
        driver=self.printer.lookup_object('eddy_console_mesh')
        with open(os.path.join(driver.root,'.eddy-calibrate.lock'),'a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.measure_extension(g,bed)

    def measure_extension(self,g,bed):
        eddy=bed.pmgr.profiles.get('eddy')
        if eddy is None or any(abs(a-b)>.0001 for a,b in zip(bounds(eddy),self.eddy_box)):
            raise ValueError('Run a full EDMSH first; the saved eddy must cover the configured Eddy box')
        head=self.printer.lookup_object('toolhead')
        probe=self.printer.lookup_object('probe')
        t=self.printer.get_reactor().monotonic()
        state=head.get_status(t)
        if state['homed_axes']!='xyz':
            raise ValueError('Home XYZ before standalone EXTRMSH')
        ox,oy,unused=probe.get_offsets()
        sx,sy,ex,ey=self.stock_box
        lo,hi=state['axis_minimum'],state['axis_maximum']
        if not (lo[0]<=sx-ox<ex-ox<=hi[0] and lo[1]<=sy-oy<ey-oy<=hi[1]):
            raise ValueError('Stock-probe rectangle exceeds physical travel')
        xs,ys=grid(sx,ex,7),grid(sy,ey,9)
        mask=stock_mask(xs,ys,self.eddy_box)
        previous,name=bed.get_mesh(),bed.pmgr.current_profile
        bed.set_mesh(None)
        bed.pmgr.current_profile=''
        rows=[]
        try:
            probe.multi_probe_begin()
            try:
                for j,y in enumerate(ys):
                    row=[None]*len(xs)
                    for i in (reversed(range(len(xs))) if j%2 else range(len(xs))):
                        if not mask[j][i]:
                            continue
                        head.manual_move([None,None,8.5],5.)
                        head.manual_move([xs[i]-ox,y-oy,None],100.)
                        pos=probe.run_probe(g)
                        row[i]=round(pos[2],6)
                    rows.append(complete_stock_row(xs,row))
                    g.respond_info('EXT stock row %d/9 measured'%(j+1))
            finally:
                probe.multi_probe_end()
                if head.get_status(self.printer.get_reactor().monotonic())['homed_axes']=='xyz':
                    head.manual_move([None,None,8.5],5.)
                    head.wait_moves()
            ext=profile(self.stock_box,rows)
            combined=combine(eddy,ext,self.plate)
            self.publish(bed,[('EXT',ext),('eddy_full',combined)],mask)
        except Exception:
            bed.pmgr.current_profile=name
            bed.set_mesh(previous)
            raise
        g.respond_info('Saved stock EXT (7x9) and loaded eddy_full (30x30); outer gaps use nearest edge heights')

    def publish(self,bed,items,mask):
        # Validate BOTH profiles using the native mesh implementation before
        # atomically replacing their shared include. Keep previous data on error.
        registered=dict(bed.pmgr.profiles)
        for name,p in items:
            mesh=bed_mesh.ZMesh(dict(p['mesh_params']))
            mesh.build_mesh(p['points'])
            registered[name]=p
        fd,tmp=tempfile.mkstemp(prefix='.hybrid-',dir=os.path.dirname(self.path))
        try:
            with os.fdopen(fd,'w') as out:
                os.fchmod(out.fileno(),stat.S_IMODE(os.stat(self.path).st_mode))
                for name,p in items:
                    if name=='EXT':
                        out.write('# EXT stock grid, front to rear: M=measured, I=row interpolation under Eddy\n')
                        for row in mask:
                            out.write('# '+''.join('M' if flag else 'I' for flag in row)+'\n')
                    out.write('[bed_mesh %s]\nversion: %d\n'%(name,bed_mesh.PROFILE_VERSION))
                    for k,v in sorted(p['mesh_params'].items()):
                        out.write('%s: %s\n'%(k,v))
                    out.write('points:\n')
                    for row in p['points']:
                        out.write('  '+','.join('%.6f'%v for v in row)+'\n')
                    out.write('\n')
                out.flush()
                os.fsync(out.fileno())
            os.rename(tmp,self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        bed.pmgr.profiles=registered
        bed.pmgr.load_profile('eddy_full')
        bed.update_status()


def load_config(config):
    return EddyHybridMesh(config)
