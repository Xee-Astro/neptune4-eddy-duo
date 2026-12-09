"""Read the isolated Eddy stream and stock Klipper's motion history for each horizontal scan."""
import bisect,csv,json,math,os,re,socket,subprocess,sys,tempfile,threading,time,zipfile
from pathlib import Path
from statistics import median
from eddy_btt_calibration import validate_curve
import neptune_eddy_calibrate as controller

home=Path(__file__).resolve().parent
main='/tmp/klippy_uds'
bench=str(home/'bench.sock')
def msg(o):return json.dumps(o).encode()+b'\x03'
def packets(s):
    buf=b''
    while True:
        while b'\x03' not in buf:
            b=s.recv(65536)
            if not b:raise IOError('Klippy socket closed')
            buf+=b
        data,buf=buf.split(b'\x03',1)
        yield json.loads(data)
def rpc(path,method,params,timeout=12):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout);s.connect(path)
        s.sendall(msg(dict(id=1,method=method,params=params)))
        for reply in packets(s):
            if reply.get('id')==1:
                if 'error' in reply:raise ValueError(reply['error'])
                return reply['result']
def state(require_homed=True):
    obj=rpc(main,'objects/query',{'objects':{'toolhead':['homed_axes','position','estimated_print_time'],'webhooks':['state'],
        'print_stats':['state'],'heater_bed':['target','temperature'],'pause_resume':['is_paused'],'extruder':['target'],'bed_mesh':['profile_name'],'gcode_move':['speed_factor','gcode_position','homing_origin']}})
    s=obj['status'];p=s['toolhead']['position']
    if (s['webhooks']['state']!='ready' or s['print_stats']['state'] not in ('standby','complete') or (require_homed and s['toolhead']['homed_axes']!='xyz')
        or s['pause_resume']['is_paused'] or s['extruder']['target'] or abs(s['gcode_move']['homing_origin'][2]+1.250)>.005
        or s['bed_mesh']['profile_name']!=expected or s['heater_bed']['target']!=0 or abs(s['gcode_move']['speed_factor']-1)>.001
        or any(abs(p[i]-s['gcode_move']['gcode_position'][i])>.015 for i in (0,1))):
        raise ValueError('Printer operating state or origin changed')
    return p,(obj['eventtime'],s['toolhead']['estimated_print_time']),s['heater_bed']['temperature']
def gcode(c):rpc(main,'gcode/script',{'script':c},timeout=35)
def station():
    for attempt in range(4):
        text=subprocess.check_output([sys.executable,str(home/'mounted-settled-window.py')],timeout=12).decode()
        n=re.search(r'(\d+) valid, (\d+) rejected',text); f=re.search(r'min ([\d.]+), median ([\d.]+), max ([\d.]+)',text)
        if n and f and int(n[1])>=65 and not int(n[2]):
            low,v,high=map(float,f.groups())
            if high-low<140:return (state()[0][2],low,v,high)
    raise ValueError('Stationary baseline failed validation')
segments=[];motion_error=[];ready=threading.Event()
def listen():
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(main);s.sendall(msg({'id':2,'method':'motion_report/dump_trapq','params':{'name':'toolhead','response_template':{'method':'trap'}}}))
            for obj in packets(s):
                if 'error' in obj:raise ValueError(obj['error'])
                if obj.get('id')==2 and 'header' in obj['result']:ready.set()
                segments.extend(obj.get('params',{}).get('data',[]))
    except Exception as err:motion_error.append(str(err))
run=Path(tempfile.mkdtemp(prefix='grid30-',dir=str(home)))
print('DIRECTORY',run.name,flush=True)
calfile = home / 'eddy-btt-calibration.json'
caldata = json.loads(calfile.read_text())
cal = caldata['curve']
validate_curve(cal)
assert caldata['drive'] == 16
ex,ey = caldata['offset']
origin_z = -1.250
limits=json.loads((home/'eddylimits.json').read_text())
(x0,y0),(x1,y1)=limits['nozzle_xy_mm']
assert (x0,y0,x1,y1)==(114.,101.5,184.,171.5)
scan_z=0.800
X=[x0+(x1-x0)*i/29 for i in range(30)]
Y=[y0+(y1-y0)*j/29 for j in range(30)]
assert (ex,ey) == (0.,-58.)
expected=rpc(main,'objects/query',{'objects':{'bed_mesh':['profile_name']}})['status']['bed_mesh']['profile_name']
def gposition():
    return rpc(main,'objects/query',{'objects':{'gcode_move':['gcode_position']}})['status']['gcode_move']['gcode_position']
def travel(x=None,y=None,z=None):
    state();p=gposition()
    if z is None:
        if not (x0-.00001<=x<=x1+.00001 and y0-.00001<=y<=y1+.00001 and p[2]>=8):raise ValueError('XY positioning guard')
        args='X%.6f Y%.6f F1800'%(x,y)
    else:
        if z not in (scan_z,8.5):raise ValueError('Z guard')
        args='Z%.5f F180'%z
    gcode('SAVE_GCODE_STATE NAME=GRID_POSITION\nG90\nG1 '+args+'\nM400\nRESTORE_GCODE_STATE NAME=GRID_POSITION')
    after=gposition()
    for i,v in enumerate((x,y,z)):
        if v is not None and abs(after[i]-v)>.02:raise ValueError('Position verification failed')
def park():
    travel(z=8.5);travel(x=(x0+x1)/2,y=(y0+y1)/2)
def pos(m,dt,k):return m[4][k]+m[5][k]*(m[2]+.5*m[3]*dt)*dt
def zinvert(hz):
    if hz<freqs[0] or hz>freqs[-1]:return None
    k=max(0,min(len(freqs)-2,bisect.bisect_right(freqs,hz)-1))
    return zcal[k]+(hz-freqs[k])*(zcal[k+1]-zcal[k])/(freqs[k+1]-freqs[k])
def reader(serv,samples,active,done,errs):
    try:
        conn,_=serv.accept();active.append(conn)
        with conn.makefile('rb') as f:
            for line in f:
                if done.is_set():break
                samples.append(tuple(map(float,line.split(b','))))
    except Exception as err:
        if not done.is_set():errs.append(repr(err))
def arm(errs):
    try:rpc(bench,'gcode/script',{'script':'EDDY_GRID_STREAM RUN='+run.name},timeout=670)
    except Exception as err:errs.append(repr(err))
def acquire(rows,reverse_first=False):
    # The first pass is one continuous serpentine. A retry can be a single row.
    xy0=x1 if reverse_first else x0
    travel(z=8.5);travel(x=xy0,y=Y[rows[0]]);travel(z=scan_z)
    scanraw=state()[0][2];samples=[];active=[];errs=[];done=threading.Event()
    sockfile=run/'sensor.sock';serv=socket.socket(socket.AF_UNIX);serv.settimeout(5)
    serv.bind(str(sockfile));serv.listen(1)
    rd=threading.Thread(target=reader,args=(serv,samples,active,done,errs),daemon=True)
    sender=threading.Thread(target=arm,args=(errs,),daemon=True)
    rd.start();sender.start()
    try:
        for _ in range(200):
            if len(samples)>=10:break
            if errs:raise RuntimeError(errs)
            time.sleep(.025)
        else:raise ValueError('Sensor did not arm')
        ties=[state()[1]]
        for order,j in enumerate(rows):
            if errs or motion_error:raise ValueError('Sensor or motion stream failed')
            if time.monotonic()-samples[-1][0]>.40:raise ValueError('Stale sensor stream')
            end=x0 if bool(order%2)^reverse_first else x1
            commands=['SAVE_GCODE_STATE NAME=GRID_ROW','G90','G1 X%.6f F900'%end]
            if order+1<len(rows):commands.append('G1 Y%.6f F900'%Y[rows[order+1]])
            commands.append('RESTORE_GCODE_STATE NAME=GRID_ROW')
            gcode('\n'.join(commands));ties.append(state()[1])
            if (order+1)%5==0:print('Queued row',order+1,'of',len(rows),flush=True)
        gcode('M400');ties.append(state()[1]);time.sleep(.65)
    finally:
        done.set()
        if active:
            try:active[0].shutdown(socket.SHUT_RDWR)
            except OSError:pass
        serv.close();rd.join(3)
        if active:active[0].close()
        sender.join(5)
        if sockfile.exists():sockfile.unlink()
    if sender.is_alive() or rd.is_alive() or errs or motion_error:raise ValueError('Stream completion failed '+repr(errs+motion_error))
    times=[a for a,b in ties]
    for (a,b),(c,d) in zip(ties,ties[1:]):
        if c<=a or abs((d-b)-(c-a))>.012:raise ValueError('Clock discontinuity')
    byrow={j:{} for j in rows}
    for m in segments[:]:
        if not ties[0][1]-.02<=m[0]<=ties[-1][1]+.02 or abs(m[5][0])<.999 or abs(m[4][2]-scanraw)>.035:continue
        j=round((m[4][1]-y0)*29/(y1-y0))
        if j in byrow and abs(m[4][1]-Y[j])<=.003:byrow[j][m[0]]=m
    selected={}
    for order,j in enumerate(rows):
        moves=sorted(byrow[j].values());beg,end=(x1,x0) if bool(order%2)^reverse_first else (x0,x1)
        if not moves or abs(moves[0][4][0]-beg)>.015 or abs(pos(moves[-1],moves[-1][1],0)-end)>.015:raise ValueError('Missing motion trace for row '+str(j))
        starts=[m[0] for m in moves]
        for a,b in zip(moves,moves[1:]):
            if abs(a[0]+a[1]-b[0])>.005 or abs(pos(a,a[1],0)-b[4][0])>.01:raise ValueError('Motion trace gap')
        for ht,unc,hz in samples:
            if not all(map(math.isfinite,(ht,unc,hz))) or not 0<=unc<=.012:continue
            ti=bisect.bisect_right(times,ht)-1
            if not 0<=ti<len(ties)-1:continue
            (a,b),(c,d)=ties[ti:ti+2];t=b+(ht-a)*(d-b)/(c-a)
            k=bisect.bisect_right(starts,t)-1
            if k<0:continue
            m=moves[k];dt=t-m[0]
            if not 0<=dt<=m[1]:continue
            x=pos(m,dt,0);i=round((x-x0)*29/(x1-x0))
            if not 0<=i<30:continue
            dx=x-X[i];velocity=abs(m[2]+m[3]*dt)
            if abs(dx)>.15 or abs(dx)+velocity*unc>.24:continue
            eq=zinvert(hz)
            if eq is None:continue
            key=(j,i);z=pos(m,dt,2);prev=selected.get(key)
            if prev is None or abs(dx)<abs(prev['dx']):
                selected[key]=dict(i=i,j=j,bed_x=X[i]+ex,bed_y=Y[j]+ey,sample_x=x+ex,sample_y=m[4][1]+ey,dx=dx,hz=hz,unc_s=unc,z=z,height=(z-origin_z)-eq,speed=velocity)
    return selected
def mainrun():
    global expected,freqs,zcal
    if rpc(bench,'info',{})['state']!='ready':raise ValueError('Sensor unavailable')
    state(require_homed=False)
    rpc(main,'gcode/script',{'script':'G28\nM400'},timeout=180)
    initial=state()
    print('Verified X, Y and Z homing for this run',flush=True)
    old_profile=expected
    travel(z=8.5)
    gcode('BED_MESH_CLEAR');expected='';state()
    try:
        freqs=[r[1] for r in reversed(cal)]
        zcal=[r[0] for r in reversed(cal)]
        def reference():
            travel(z=8.5)
            travel(x=141.75, y=155.05)
            travel(z=scan_z)
            lines=controller.script(bench,'EDDY_CAL_STATION CHIP=btt_eddy')
            values=json.loads(controller.parsed(lines,'EDDY_STATION '))
            eq=zinvert(median(values))
            if eq is None:
                raise ValueError('Paper reference outside saved curve')
            return eq
        start_ref=reference()
        if abs(start_ref-scan_z)>.08:
            raise ValueError('Homed paper reference differs from calibration: %.4f' % start_ref)
        print('Calibrated reference after homing',start_ref,flush=True)
        threading.Thread(target=listen,daemon=True).start()
        if not ready.wait(4):raise ValueError('Motion history unavailable')
        print('Calibration ready; beginning 30 continuous rows',flush=True)
        t0=time.monotonic();chosen=acquire(list(range(30)));first_pass_seconds=time.monotonic()-t0
        for attempt in range(2):
            missing=[j for j in range(30) if any((j,i) not in chosen for i in range(30))]
            if not missing:break
            print('Missing nodes',900-len(chosen),'retry rows',[j+1 for j in missing],flush=True)
            for j in missing:
                for key,record in acquire([j],bool((j+attempt+1)%2)).items():
                    if key not in chosen:chosen[key]=record
        if len(chosen)!=900:raise ValueError('Missing grid nodes: '+str(900-len(chosen)))
        end_ref=reference()
        if abs(end_ref-start_ref)>.08:raise ValueError('Reference drift exceeds limit')
        out=dict(records=[chosen[(j,i)] for j in range(30) for i in range(30)],start_bed_c=initial[2],end_bed_c=state()[2],center_drift=end_ref-start_ref,start_ref=start_ref,end_ref=end_ref,drive=caldata['drive'],scan_displayed_z=scan_z,speed=15.,nozzle_xy=limits['nozzle_xy_mm'],offset=[ex,ey],first_pass_seconds=first_pass_seconds,calibration=cal)
        (run/'grid.json').write_text(json.dumps(out))
        print('GRID_COMPLETE',run.name,'nodes',len(chosen),'maximum dx',max(abs(v['dx']) for v in chosen.values()),'drift',out['center_drift'],flush=True)
    finally:
        park();print('Parked',gposition()[:3],flush=True)
        if old_profile:
            gcode('BED_MESH_PROFILE LOAD='+old_profile)
if __name__=='__main__':mainrun()
