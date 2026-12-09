"""Parked integration check: isolated files, native Klipper ZMesh, synthetic sensors."""
from __future__ import division, print_function
import json
import os
import shutil
import sys
import tempfile
import ConfigParser

sys.path.insert(0,os.path.expanduser('~/klipper/klippy'))
import util
util.setup_python2_wrappers()
from extras import eddy_hybrid_mesh as hy

def surface(x,y):
    return .06+.001*x-.0006*y

class Sim(object):
    def __init__(self,root):
        self.root=root
        self.printer=self.gcode=self
        self.path=os.path.join(root,'profiles.cfg')
        open(self.path,'w').close()
        self.bed=hy.EddyHybridMesh.__new__(hy.EddyHybridMesh)
        self.bed.printer=self.bed.gcode=self
        self.bed.path=self.path
        self.bed.eddy_box=(16.,18.,218.8,167.)
        self.bed.plate=(0.,0.,225.,225.)
        self.bed.stock_box=(15.,21.,210.,211.)
        self.pmgr=self
        self.profiles={}
        self.current_profile=''
        self.mesh=None
        self.messages=[]
        self.position=[0.,0.,8.5]
        self.shots=[]
        self.eddy_scans=0
        self.in_probe=False
        self.is_sd=True
        self.fail_at=None
        self.required_origin=-1.25
    def lookup_object(self,name,default=None):
        return self
    def get_reactor(self):
        return self
    def monotonic(self):
        return 0.
    def get_status(self,t):
        return dict(state='printing',is_active=False,filament_used=0.,
                    homing_origin=[0.,0.,-1.25,0.],homed_axes='xyz',
                    axis_minimum=[-4.5,0.,-5.],axis_maximum=[235.1,225.,270.1])
    def is_cmd_from_sd(self):
        return self.is_sd
    def get(self,key):
        return self.params[key]
    def get_int(self,key,default,**kw):
        return default
    def create_gcode_command(self,name,line,params):
        return params
    def execute(self,params,print_start=False):
        assert print_start and params['CROSS']=='1' and params['MODE']=='C' and params['SPEED']=='150'
        self.eddy_scans+=1
        box=self.bed.eddy_box
        self.profiles['eddy']=hy.profile(box,[[surface(x,y) for x in hy.grid(box[0],box[2],30)]
                                                  for y in hy.grid(box[1],box[3],30)])
    def error(self,text):
        return ValueError(text)
    def respond_info(self,text):
        self.messages.append(text)
    def set_mesh(self,m):
        self.mesh=m
    def get_mesh(self):
        return self.mesh
    def get_offsets(self):
        return -24.25,20.45,0.
    def multi_probe_begin(self):
        assert not self.in_probe
        self.in_probe=True
    def multi_probe_end(self):
        assert self.in_probe
        self.in_probe=False
    def manual_move(self,pos,speed):
        if pos[0] is not None:
            assert self.position[2]>=8.5 and -4.5<=pos[0]<=235.1 and 0<=pos[1]<=225.
        for i,p in enumerate(pos):
            if p is not None:self.position[i]=p
    def wait_moves(self):
        pass
    def run_probe(self,g):
        assert self.in_probe
        x,y=self.position[0]-24.25,self.position[1]+20.45
        self.shots.append((x,y))
        if self.fail_at==len(self.shots):raise ValueError('synthetic probe failure')
        self.position[2]=surface(x,y)+1.4
        return self.position[:]
    def load_profile(self,name):
        p=self.profiles[name]
        m=hy.bed_mesh.ZMesh(dict(p['mesh_params']))
        m.build_mesh(p['points'])
        self.current_profile=name
        self.mesh=m
    def update_status(self):
        pass

root=tempfile.mkdtemp(prefix='hybrid-test-')
try:
    s=Sim(root)
    s.params=dict(MESH_MIN='106.123,106.123',MESH_MAX='118.877,118.877')
    s.bed.smart(s)
    assert s.current_profile=='eddy' and not s.shots and s.eddy_scans==1
    s.params=dict(MESH_MIN='106.123,31.1229',MESH_MAX='118.877,193.877')
    s.bed.smart(s)
    assert s.eddy_scans==2 and s.current_profile=='eddy_full' and len(s.shots)==len(set(s.shots))==39
    assert sum(1 for r in s.profiles['EXT']['points'] for v in r)==63
    cp=ConfigParser.RawConfigParser();cp.read(s.path)
    assert cp.sections()==['bed_mesh EXT','bed_mesh eddy_full']
    for name in ('EXT','eddy_full'):
        rows=[[float(v) for v in line.split(',')] for line in cp.get('bed_mesh '+name,'points').strip().splitlines()]
        assert rows==s.profiles[name]['points']
    for y in hy.grid(0.,225.,30):
        for x in hy.grid(0.,225.,30):
            q=min([hy.project(b,x,y) for b in (s.bed.eddy_box,s.bed.stock_box)],key=lambda q:(q[0]-x)**2+(q[1]-y)**2)
            assert abs(s.mesh.calc_z(x,y)-surface(*q))<.000003
    before=open(s.path,'rb').read()
    old=s.mesh
    s.fail_at=len(s.shots)+4
    try:s.bed.extra(s)
    except ValueError:pass
    else:raise AssertionError('Missing error')
    assert not s.in_probe and s.position[2]==8.5 and s.mesh is old and open(s.path,'rb').read()==before
    s.is_sd=False
    try:s.bed.smart(s)
    except ValueError:pass
    else:raise AssertionError('Unexpected mid-print admission')
    print('PASS: both sliced footprints, print-start gate, 39 stock positions, 63 EXT nodes, 900 native full-bed values, save/reload and partial-failure cleanup.')
finally:
    shutil.rmtree(root)
