# Socket output only, for the isolated sensor controller.
import errno,os,re,socket
class GridStream:
    def __init__(self,config):
        self.printer=config.get_printer()
        self.clock=self.printer.get_reactor()
        self.printer.lookup_object('gcode').register_command('EDDY_GRID_STREAM',self.stream)
    def stream(self,gcmd):
        ident=gcmd.get('RUN')
        if not re.match(r'^grid30-[a-zA-Z0-9_-]+$',ident):raise gcmd.error('Invalid capture name')
        coil=self.printer.lookup_object('eddy_supermesh').coil
        s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            s.connect(os.path.join(os.getcwd(),ident,'sensor.sock'))
            s.settimeout(2.)
            coil.start()
            try:
                start=self.clock.monotonic()
                while self.clock.monotonic()-start<650.:
                    try:t,u,hz=coil.sample()
                    except ValueError:continue
                    if self.clock.monotonic()-start>.18:
                        s.sendall(('%.7f,%.7f,%.5f\n'%(t,u,hz)).encode('ascii'))
            except socket.error as e:
                if e.errno not in (errno.EPIPE,errno.ECONNRESET):raise
            finally:coil.stop()
        finally:s.close()
def load_config(config):return GridStream(config)
