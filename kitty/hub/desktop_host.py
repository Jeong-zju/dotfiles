"""Run as the desktop owner, inside one authenticated OpenSSH channel."""
import contextlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess as sp
import sys
import tempfile
import threading
import time


def query(argv, env):
    try:
        p=sp.run(argv,env=dict(env,LC_ALL='C'),stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.DEVNULL,text=True,errors='replace',timeout=5)
        return p.stdout.strip() if p.returncode==0 else ''
    except (OSError,sp.TimeoutExpired):
        return ''


def env_record(text):
    return dict(line.split('=',1) for line in text.splitlines() if '=' in line)


def session():
    uid=os.getuid()
    rt=Path('/run/user')/str(uid)
    env=os.environ.copy()
    if rt.is_dir() and rt.stat().st_uid==uid:
        env['XDG_RUNTIME_DIR']=str(rt)
        env['DBUS_SESSION_BUS_ADDRESS']='unix:path='+str(rt/'bus')
    desktop=env_record(query(['systemctl','--user','show-environment'],env))
    sessions=[]
    for line in query(['loginctl','list-sessions','--no-legend','--no-pager'],env).splitlines():
        parts=line.split()
        if len(parts)<2 or parts[1]!=str(uid): continue
        values=env_record(query(['loginctl','show-session',parts[0],'-p','Type','-p','Display','-p','Active',
                                 '-p','Remote','-p','Class','-p','Leader'],env))
        if values.get('Remote')=='no' and values.get('Class')=='user' and values.get('Type') in ('x11','wayland'):
            sessions.append(values)
    active=[s for s in sessions if s.get('Active')=='yes'] or sessions
    if len(active)>1: raise ValueError('该账号有多个本地图形会话，无法自动选择要共享的屏幕。')
    record=active[0] if active else {}
    kind=record.get('Type') or desktop.get('XDG_SESSION_TYPE','')
    display=record.get('Display') or desktop.get('DISPLAY','')
    auth=desktop.get('XAUTHORITY')
    if record.get('Leader','').isdigit() and (not display or not auth):
        try:
            proc=Path('/proc')/record['Leader']
            if proc.stat().st_uid==uid:
                data=env_record((proc/'environ').read_bytes().decode(errors='replace').replace('\0','\n'))
                display=display or data.get('DISPLAY','')
                auth=auth or data.get('XAUTHORITY')
        except OSError: pass
    if display and re.fullmatch(r':[0-9]+(?:\.[0-9]+)?',display): env['DISPLAY']=display
    else: env.pop('DISPLAY',None)
    if auth: env['XAUTHORITY']=auth
    # A stale user-manager environment can outlive logout. An X socket must still exist.
    x_socket=Path('/tmp/.X11-unix')/('X'+display[1:].split('.')[0]) if 'DISPLAY' in env else None
    if not record and (not x_socket or not x_socket.is_socket()): kind=''
    if kind=='x11' and (not x_socket or not x_socket.is_socket()):
        raise ValueError('找到 X11 会话，但找不到当前用户的显示套接字。')
    if not kind and x_socket and x_socket.is_socket() and not desktop.get('WAYLAND_DISPLAY'): kind='x11'
    return kind,env


def backend(name):
    return next((p for p in (shutil.which(s) for s in name) if p),None)


def inventory():
    kind,_=session()
    share=bool(backend(('X0tigervnc','x0vncserver')))
    virtual=bool(backend(('Xtigervnc','Xvnc')))
    apt=Path('/etc/debian_version').is_file() and shutil.which('apt-get') is not None
    needed=[]
    if kind=='x11':
        if not share: needed.append('tigervnc-scraping-server')
    else:
        if not virtual: needed.append('tigervnc-standalone-server')
        if not shutil.which('openbox'): needed.append('openbox')
        if not shutil.which('xterm'): needed.append('xterm')
    return {'session':kind or 'headless','apt':apt,'missing':needed}


@contextlib.contextmanager
def child(argv,env,log,*,pass_fds=()):
    p=sp.Popen(argv,env=env,stdin=sp.DEVNULL,stdout=log,stderr=log,start_new_session=True,pass_fds=pass_fds)
    try: yield p
    finally:
        try: os.killpg(p.pid,signal.SIGTERM)
        except ProcessLookupError: pass
        try: p.wait(timeout=3)
        except sp.TimeoutExpired:
            try: os.killpg(p.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            p.wait()


def write_xauth(path):
    # FamilyWild and an empty display number let X select a free display atomically with -displayfd.
    fields=[b'',b'',b'MIT-MAGIC-COOKIE-1',os.urandom(16)]
    path.write_bytes(struct.pack('!H',65535)+b''.join(struct.pack('!H',len(x))+x for x in fields))
    path.chmod(0o600)


def open_server(mode,env,folder,stack,log):
    path=folder/'rfb'
    options=['-rfbport','-1','-rfbunixpath',str(path),'-rfbunixmode','0600','-SecurityTypes','None',
             '-AlwaysShared=1','-DisconnectClients=0','-MaxDisconnectionTime=35']
    if mode=='x11':
        binary=backend(('X0tigervnc','x0vncserver'))
        if not binary or not env.get('DISPLAY'): raise ValueError('当前账号的 X11 桌面或共享组件不可用。')
        server=stack.enter_context(child([binary,'-display',env['DISPLAY'],'-AcceptSetDesktopSize=0',*options],env,log))
    else:
        binary=backend(('Xtigervnc','Xvnc'))
        if not binary: raise ValueError('未找到虚拟桌面组件。')
        env=env.copy()
        for k in ('WAYLAND_DISPLAY','SESSION_MANAGER','DBUS_SESSION_BUS_ADDRESS','XDG_SESSION_ID'): env.pop(k,None)
        auth=folder/'Xauthority'; write_xauth(auth)
        env.update(XAUTHORITY=str(auth),XDG_SESSION_TYPE='x11',XDG_CURRENT_DESKTOP='OPENBOX')
        read_fd,write_fd=os.pipe()
        try:
            try:
                server=stack.enter_context(child([binary,'-displayfd',str(write_fd),'-nolisten','tcp','-auth',str(auth),
                                                  '-geometry','1600x900','-depth','24',*options],env,log,pass_fds=(write_fd,)))
            finally: os.close(write_fd)
            if not select.select([read_fd],[],[],10)[0]: raise ValueError('等待虚拟显示超时。')
            number=os.read(read_fd,32).strip()
            if not number.isdigit(): raise ValueError('未能分配虚拟显示。')
            env['DISPLAY']=':'+number.decode('ascii')
        finally: os.close(read_fd)
    deadline=time.monotonic()+10
    while time.monotonic()<deadline:
        if server.poll() is not None:
            log.seek(0)
            tail=log.read()[-4096:].decode(errors='replace')
            message='无法读取该账号的 X11 显示授权。' if 'display' in tail.lower() or 'authoriz' in tail.lower() else 'TigerVNC 无法启动，请检查图形会话和已安装版本。'
            raise ValueError(message)
        if path.exists() and stat.S_ISSOCK(path.stat().st_mode): break
        time.sleep(.06)
    else: raise ValueError('等待桌面服务创建私有套接字超时。')
    if mode=='virtual':
        stack.enter_context(child(['openbox','--sm-disable'],env,log))
        stack.enter_context(child(['xterm','-geometry','100x30+35+45'],env,log))
    return path


def relay(channel):
    def upstream():
        try:
            while True:
                data=os.read(0,65536)
                if not data: break
                channel.sendall(data)
        except OSError: pass
        finally:
            try: channel.shutdown(socket.SHUT_RDWR)
            except OSError: pass
    worker=threading.Thread(target=upstream,daemon=True)
    worker.start()
    while True:
        chunk=channel.recv(65536)
        if not chunk: return
        pending=memoryview(chunk)
        while pending: pending=pending[os.write(1,pending):]


def stream(mode):
    kind,env=session()
    if (mode=='x11')!=(kind=='x11'): raise ValueError('图形会话已变化，请重新连接。')
    with tempfile.TemporaryDirectory(prefix='kitty-desktop-') as temp,contextlib.ExitStack() as stack:
        folder=Path(temp)
        log=stack.enter_context(tempfile.TemporaryFile(mode='w+b',dir=folder))
        path=open_server(mode,env,folder,stack,log)
        channel=stack.enter_context(socket.socket(socket.AF_UNIX,socket.SOCK_STREAM))
        channel.connect(str(path))
        print('远端桌面服务已就绪。',file=sys.stderr,flush=True)
        try: relay(channel)
        except (BrokenPipeError,ConnectionResetError): pass


def main():
    action=sys.argv[1]
    if action=='inspect': print(json.dumps(inventory()))
    elif action in ('x11','virtual'): stream(action)
    else: raise ValueError('未知的桌面操作')


if __name__=='__main__':
    def end_session(*_): raise SystemExit(0)
    for sig in (signal.SIGHUP,signal.SIGTERM): signal.signal(sig,end_session)
    try: main()
    except (OSError,ValueError,sp.SubprocessError) as exc:
        print(str(exc),file=sys.stderr)
        raise SystemExit(1)
