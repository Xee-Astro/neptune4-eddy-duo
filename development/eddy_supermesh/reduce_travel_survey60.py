import bisect
import csv
import gzip
import json
import math
import sys
from pathlib import Path
import numpy as np

def reduce_survey(folder):
    with gzip.open(folder / 'raw.json.gz', 'rt') as src:
        d = json.load(src)
    samples = np.array(d['samples'])
    ties = np.array(d['ties'])
    if np.max(np.abs(np.diff(ties[:,0]) - np.diff(ties[:,1]))) > .012:
        raise ValueError('Sensor to planner clock discontinuity')
    ok = (np.all(np.isfinite(samples), axis=1) & (samples[:,1]>=0) &
          (samples[:,1]<=.012) & (samples[:,0]>=ties[0][0]) & (samples[:,0]<=ties[-1][0]))
    samples = samples[ok]
    pt = np.interp(samples[:,0], ties[:,0], ties[:,1])
    xs, ys = [np.linspace(a,b,60) for a,b in zip(d['nozzle_min'],d['nozzle_max'])]
    dx, dy = xs[1]-xs[0], ys[1]-ys[0]
    offx, offy = d['cal']['offset']
    bins = [[[] for _ in xs] for _ in ys]
    traces = [[] for _ in ys]
    speeds = []
    segments = sorted({m[0]:m for m in d['trace']}.values(), key=lambda m:m[0])
    for start,length,v,acc,p,r in segments:
        if start+length < pt[0] or start > pt[-1] or abs(r[0]) < .99999 or abs(p[2]-d['machine_z'])>.003:
            continue
        j = round((p[1]-ys[0])/dy)
        if j<0 or j>=60 or abs(p[1]-ys[j])>.002:
            continue
        lo,hi=np.searchsorted(pt,[start,start+length])
        end=p[0]+r[0]*(v+.5*acc*length)*length
        traces[j].append((p[0],end))
        speeds.append(max(v,v+acc*length))
        for t, row in zip(pt[lo:hi], samples[lo:hi]):
            dt=t-start
            x=p[0]+r[0]*(v+.5*acc*dt)*dt
            i=round((x-xs[0])/dx)
            if 0<=i<60 and abs(x-xs[i])<=dx/2:
                bins[j][i].append(row[2])
    for j,segments in enumerate(traces):
        edges = [x for seg in segments for x in seg]
        if not edges or abs(min(edges)-xs[0])>.005 or abs(max(edges)-xs[-1])>.005 or abs(sum(abs(a-b) for a,b in segments)-(xs[-1]-xs[0]))>.02:
            raise ValueError('Incomplete travel trace for row %d' % (j+1))
    cal = np.array(d['cal']['curve'])[::-1]
    counts = {}
    with (folder/'eddy-60x60.csv').open('w',newline='') as f:
        out=csv.writer(f)
        out.writerow(['nozzle_x_mm','nozzle_y_mm','eddy_x_mm','eddy_y_mm','samples','median_frequency_hz','apparent_height_mm','status'])
        for j,y in enumerate(ys):
            for i,x in enumerate(xs):
                vals = bins[j][i]
                hz = float(np.median(vals)) if vals else None
                h = None
                if hz is None:
                    status='no_samples'
                elif hz < cal[0,1] or hz > cal[-1,1]:
                    status='mixed_window' if any(cal[0,1]<=v<=cal[-1,1] for v in vals) else 'outside_calibration'
                else:
                    h=d['scan_z']-np.interp(hz,cal[:,1],cal[:,0])
                    status='in_calibration' if all(cal[0,1]<=v<=cal[-1,1] for v in vals) else 'mixed_window'
                counts[status]=counts.get(status,0)+1
                out.writerow([round(x,5),round(y,5),round(x+offx,5),round(y+offy,5),len(vals),round(hz,3) if vals else '',round(h,6) if h is not None else '',status])
    print('SAMPLES',len(d['samples']),'GRID',counts,'SPEED',max(speeds),'DRIFT',d['ref_end']-d['ref_start'])
if __name__=='__main__':
    reduce_survey(Path(sys.argv[1]))
