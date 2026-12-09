# SPDX-License-Identifier: GPL-3.0-or-later
"""Unix socket client for the independent Neptune Eddy reader (Python 2/3)."""
import collections
import errno
import json
import os
import select
import socket
import subprocess
import tempfile
import threading
import time


def request(root, method, params, output=False):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(8.)
        sock.connect(os.path.join(root, 'bench.sock'))
        def send(i, name, args):
            data = json.dumps(dict(id=i, method=name, params=args)).encode()
            sock.sendall(data + b'\x03')
        if output:
            send(1, 'gcode/subscribe_output', {'response_template': {'method': 'out'}})
        send(2, method, params)
        buf, lines = b'', []
        while True:
            while b'\x03' not in buf:
                packet = sock.recv(8192)
                if not packet:
                    raise IOError('Eddy reader closed the connection')
                buf += packet
            item, buf = buf.split(b'\x03', 1)
            msg = json.loads(item.decode())
            if 'error' in msg:
                raise ValueError(msg['error'].get('message', str(msg['error'])))
            if msg.get('method') == 'out':
                lines.append(msg['params']['response'])
            if msg.get('id') == 2:
                return lines if output else msg['result']
    finally:
        sock.close()


def ready(root):
    try:
        info = request(root, 'info', {})
    except socket.error as err:
        if err.errno not in (errno.ENOENT, errno.ECONNREFUSED):
            raise
        # Reuse the same isolated config, MCU and socket after a host reboot.
        with open(os.devnull, 'rb') as inp, open(os.path.join(root,'bench-console.log'),'ab') as log:
            child = subprocess.Popen([os.path.expanduser('~/klippy-env/bin/python'),
                '-B', 'isolated/klippy/klippy.py', 'bench-line.cfg',
                '-I', os.path.join(root,'bench.tty'), '-a', os.path.join(root,'bench.sock'),
                '-l', os.path.join(root,'bench-live.log')], cwd=root, stdin=inp,
                stdout=log, stderr=log, close_fds=True)
        for unused in range(50):
            if child.poll() is not None:
                raise ValueError('Eddy reader exited; check bench-console.log')
            time.sleep(.25)
            try:
                info = request(root, 'info', {})
            except socket.error:
                continue
            if info['state'] != 'startup':
                break
        else:
            raise ValueError('Eddy reader did not become ready')
    if info['state'] != 'ready':
        raise ValueError('Eddy reader: ' + info['state_message'])


def station(root):
    lines = request(root, 'gcode/script',
                    {'script':'EDDY_CAL_STATION CHIP=btt_eddy'}, True)
    for line in lines:
        if 'EDDY_STATION ' in line:
            values = sorted(json.loads(line.split('EDDY_STATION ',1)[1]))
            if len(values) >= 3:
                return (values[(len(values)-1)//2]+values[len(values)//2])*.5
    raise ValueError('Eddy did not return a complete stationary window')


class Stream(object):
    def __init__(self, root):
        self.root = root
        self.samples = collections.deque()
        self.count = 0
        self.error = None
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run)
        self.thread.daemon = True

    def run(self):
        folder = tempfile.mkdtemp(prefix='grid30-', dir=self.root)
        path = os.path.join(folder, 'sensor.sock')
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(path)
            listener.listen(1)
            while not self.stop.is_set():
                self.session(listener, os.path.basename(folder))
        except Exception as err:
            if not self.stop.is_set():
                self.error = str(err)
        finally:
            listener.close()
            if os.path.exists(path):
                os.unlink(path)
            os.rmdir(folder)

    def session(self, listener, name):
        control = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        data = None
        try:
            control.settimeout(5.)
            control.connect(os.path.join(self.root,'bench.sock'))
            command = {'id':1,'method':'gcode/script','params':{'script':'EDDY_GRID_STREAM RUN='+name}}
            control.sendall(json.dumps(command).encode()+b'\x03')
            readable = select.select([listener,control],[],[],5.)[0]
            if listener not in readable:
                raise IOError('Eddy stream could not start')
            data, addr = listener.accept()
            data.settimeout(.25)
            buf = b''
            while not self.stop.is_set():
                try:
                    block = data.recv(65536)
                except socket.timeout:
                    continue
                if not block:
                    # The existing reader ends a session after 650 seconds.
                    # Check its return code before opening the next session.
                    reply = b''
                    while b'\x03' not in reply:
                        part = control.recv(4096)
                        if not part:
                            raise IOError('Reader disconnected')
                        reply += part
                    if 'error' in json.loads(reply.split(b'\x03',1)[0].decode()):
                        raise IOError('Reader stream failed')
                    return
                buf += block
                rows = buf.split(b'\n')
                buf = rows.pop()
                for row in rows:
                    self.samples.append(tuple(map(float,row.split(b','))))
                    self.count += 1
        finally:
            if data is not None:
                data.close()
            control.close()
