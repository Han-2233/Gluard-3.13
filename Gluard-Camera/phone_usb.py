"""USB only. Private per-session scrcpy 5.1 stream, no audio, no control or recording."""
import sys, time, socket, secrets, subprocess, threading, queue
from pathlib import Path

HOME = Path(__file__).resolve().parent / 'vendor' / 'phone'
CAMERAS = {'手机超广角': ('2','2592x1944'), '手机主摄': ('0','1920x1080'), '手机前置': ('1','1280x720')}

class Phone:
    def adb(self, *args):
        p = subprocess.run([str(HOME/'adb.exe'),'-d',*args],capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW,timeout=8)
        if p.returncode:
            raise RuntimeError('手机 USB 未连接或未授权，请检查数据线和 USB 调试。')
        return p.stdout.decode('utf8','replace').strip()

    def __init__(self, source, stop):
        self.stop=stop
        self.port=self.sock=self.proc=None
        self.closed=threading.Event()
        self.q=queue.Queue(1)
        self.err=''
        self.size=None
        sys.path.insert(0,str(HOME))
        try:
            import av
        finally:
            sys.path.pop(0)
        self.av=av
        cid,size=CAMERAS[source]
        sid=f'{secrets.randbits(31):08x}'
        self.remote=f'/data/local/tmp/gluard-{sid}.jar'
        self.pushed=False
        try:
            self.adb('get-state')
            self.adb('push',str(HOME/'scrcpy-server'),self.remote)
            self.pushed=True
            self.port=int(self.adb('forward','tcp:0','localabstract:scrcpy_'+sid))
            self.proc=subprocess.Popen([str(HOME/'adb.exe'),'-d','shell','CLASSPATH='+self.remote,
                    'app_process','/','com.genymobile.scrcpy.Server','5.1','scid='+sid,
                    'tunnel_forward=true','video_source=camera','camera_id='+cid,'camera_size='+size,
                    'camera_fps=30','video_bit_rate=32000000','audio=false','control=false',
                    'cleanup=false','power_on=false','raw_stream=true'],
                    creationflags=subprocess.CREATE_NO_WINDOW,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            self.worker=threading.Thread(target=self.decode,daemon=True)
            self.worker.start()
        except Exception:
            self.release()
            raise

    def decode(self):
        try:
            codec=self.av.CodecContext.create('h264','r')
            codec.thread_count=3
            codec.thread_type='SLICE'
            for _ in range(90):
                if self.closed.is_set() or self.stop.is_set() or self.proc.poll() is not None:
                    break
                try:
                    self.sock=socket.create_connection(('127.0.0.1',self.port),3)
                    data=self.sock.recv(65536)
                    if data: break
                except OSError:
                    pass
                if self.sock: self.sock.close()
                self.sock=None
                time.sleep(.09)
            else:
                raise RuntimeError('USB 视频连接超时')
            if self.sock is None or not data: raise RuntimeError('无法打开手机镜头')
            while data and not self.closed.is_set() and not self.stop.is_set():
                for packet in codec.parse(data):
                    for frame in codec.decode(packet):
                        self.size=(frame.width,frame.height)
                        if self.q.full():
                            try: self.q.get_nowait()
                            except queue.Empty: pass
                        self.q.put_nowait(frame)
                data=self.sock.recv(131072)
        except Exception as exc:
            if not self.closed.is_set() and not self.stop.is_set(): self.err=repr(exc)
        finally:
            self.closed.set()

    def read(self):
        while not self.closed.is_set() and not self.stop.is_set():
            try:
                frame=self.q.get(timeout=.1)
                return True,frame.reformat(width=960,height=round(960*frame.height/frame.width/2)*2,format='bgr24').to_ndarray()
            except queue.Empty: pass
        if self.stop.is_set(): return False,None
        raise RuntimeError('手机视频中断，请关闭其他占用镜头的应用并检查 USB 连接。')

    def get(self,prop): return 30.0

    def release(self):
        self.closed.set()
        if self.sock:
            try: self.sock.shutdown(socket.SHUT_RDWR)
            except OSError: pass
            self.sock.close()
        if hasattr(self,'worker'): self.worker.join(1)
        if self.proc:
            try: self.proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired: self.proc.terminate()
        if self.port:
            try: self.adb('forward','--remove',f'tcp:{self.port}')
            except Exception: pass
        if self.pushed:
            try: self.adb('shell','rm','-f',self.remote)
            except Exception: pass
