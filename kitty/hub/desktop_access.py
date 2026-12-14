"""Open a native desktop profile, or prepare an SSH-protected Linux desktop on demand."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import struct
import subprocess as sp
import sys
import tempfile
import time

import connections as conn

HOST_HELPER=Path(__file__).with_name('desktop_host.py')
PACKAGES={'tigervnc-scraping-server','tigervnc-standalone-server','openbox','xterm','python3'}


def desktop_env():
    env=os.environ.copy()
    rt=Path('/run/user')/str(os.getuid())
    if (rt/'bus').is_socket():
        env.setdefault('XDG_RUNTIME_DIR',str(rt))
        env.setdefault('DBUS_SESSION_BUS_ADDRESS','unix:path='+str(rt/'bus'))
    return env


def profile_endpoint(path):
    # Gateways, tunnels, repeaters and imported advanced profiles stay in their native client.
    keys=['protocol','server','username','domain','ssh_tunnel_enabled','gateway_server','proxy','gateway_usage',
          'loadbalanceinfo','assistance_mode','useproxyenv','ssh_tunnel_server','websockets']
    proto,server,user,domain,tunnel,gateway,proxy,gateway_mode,load,assist,proxy_env,tunnel_server,websocket=conn.native_values(path,'remmina',keys)
    if proto.upper() not in ('RDP','VNC') or domain or gateway or proxy or load or tunnel_server: return None
    if any(value not in ('','0','false','False') for value in (tunnel,assist,proxy_env,websocket)): return None
    if gateway_mode not in ('','0'): return None
    try:
        if not server or '://' in server or '@' in server or '/' in server: return None
        base=conn.parse_address(server,'desktop',default_scheme=proto.lower())
        return conn.parse_address(conn.Endpoint(base.scheme,base.host,user,base.port).uri,'desktop')
    except ValueError: return None


def native_ready(ep):
    try:
        with socket.create_connection((ep.host,ep.port or (3389 if ep.scheme=='rdp' else 5900)),timeout=2): return True
    except OSError: return False


def ssh_target(ep):
    user=ep.user
    if '\\' in user or '@' in user:
        user=input('SSH 登录用户名（回车采用 OpenSSH 配置） › ').strip()
    if user and (not user.isprintable() or user.startswith('-')): raise ValueError('SSH 用户名无效')
    return [*(['-l',user] if user else []),*(['-p',str(ep.port)] if ep.scheme=='ssh' and ep.port else []),'--',ep.host]


@contextmanager
def ssh_session(target,folder):
    path=folder/'control'
    base=['ssh','-S',str(path)]
    master=sp.Popen([*base,'-M','-N','-o','ControlPersist=no','-o','ConnectTimeout=7',
                     '-o','ClearAllForwardings=yes','-o','ForwardAgent=no','-o','ForwardX11=no',
                     '-o','ServerAliveInterval=15','-o','ServerAliveCountMax=3',*target])
    try:
        while not path.is_socket():
            if master.poll() is not None: raise ValueError('SSH 登录失败，请核对上方提示。自定义 SSH 端口可填写 ssh://用户@主机:端口。')
            time.sleep(.08)
        # A vanished master must not silently create a second connection or ask for another password.
        yield [*base,'-o','ControlMaster=no','-o','BatchMode=yes','-o','ProxyCommand=false']
    finally:
        if master.poll() is None:
            master.terminate()
            try: master.wait(timeout=4)
            except sp.TimeoutExpired: master.kill(); master.wait()


def remote_python(action):
    return shlex.join(['python3','-c',HOST_HELPER.read_text(),action])


def install(base,target,packages):
    if not packages or not set(packages)<=PACKAGES: raise ValueError('无法识别远端组件')
    print('需要从这台主机的软件源安装 '+'、'.join(packages)+'。管理员密码由远端 sudo 验证。',flush=True)
    if input('在远端安装以上组件？ [y/N] › ').strip().lower() not in ('y','yes','是'):
        raise ValueError('已取消安装。')
    # Refresh missing package indexes. Package installation never requests a distribution upgrade.
    pkg=shlex.join(packages)
    script=('set -e; export LC_ALL=C; for p in '+pkg+'; do '
            'apt-cache policy "$p" | grep -Eq "Candidate: [0-9]" || { sudo -- apt-get update; break; }; done; '
            'sudo -- env NEEDRESTART_MODE=l apt-get --no-remove --no-install-recommends install '+pkg)
    sp.run([*base,'-tt',*target,script],check=True)


def inspect(base,target):
    check='if [ "$(uname -s)" = Linux ]; then if command -v python3 >/dev/null; then echo linux; elif test -f /etc/debian_version && command -v apt-get >/dev/null; then echo apt-python; fi; fi'
    platform=sp.run([*base,'-T',*target,check],stdin=sp.DEVNULL,stdout=sp.PIPE,text=True,timeout=10)
    if platform.stdout.strip().splitlines()[-1:] == ['apt-python']: install(base,target,['python3'])
    elif platform.returncode or platform.stdout.strip().splitlines()[-1:]!=['linux']:
        raise ValueError('自动准备适用于带 SSH 的 Linux。请检查目标系统和 SSH 登录环境。')
    reply=sp.run([*base,'-T',*target,remote_python('inspect')],stdin=sp.DEVNULL,stdout=sp.PIPE,text=True,timeout=22,check=True)
    try:
        result=json.loads(reply.stdout.strip().splitlines()[-1])
        if not isinstance(result,dict) or not isinstance(result.get('missing'),list) or not set(result['missing'])<=PACKAGES: raise ValueError
    except (ValueError,IndexError,TypeError) as exc: raise ValueError('远端没有返回有效的桌面环境信息。') from exc
    return result


def prepare(base,target):
    state=inspect(base,target)
    mode='x11' if state['session']=='x11' else 'virtual'
    if mode=='virtual':
        label='Wayland' if state['session']=='wayland' else '无活动 X11'
        print(f'目标为{label}。可打开独立的临时 Openbox 桌面和终端，此连接关闭后会结束该桌面。')
        if input('创建独立桌面？ [y/N] › ').strip().lower() not in ('y','yes','是'): return None
    if state['missing']:
        if not state['apt']: raise ValueError('请在目标系统安装对应组件 · '+'、'.join(state['missing']))
        install(base,target,state['missing'])
        updated=inspect(base,target)
        if updated['missing'] or updated['session']!=state['session']: raise ValueError('远端环境仍未就绪或图形会话已变化，请重新连接。')
    return mode


def viewer_profile(folder,sock,name):
    from gi.repository import GLib
    cfg=GLib.KeyFile()
    for key,value in (('name',name),('protocol','VNC'),('server','unix://'+str(sock)),('disablepasswordstoring','1'),
                      ('colordepth','32'),('quality','2'),('viewmode','1'),('scale','1')):
        cfg.set_string('remmina',key,value)
    path=folder/'viewer.remmina'
    conn.cat.write_atomic(path,cfg.to_data()[0],new=True)
    return path


def open_viewer(folder,base,target,mode,title):
    sock=folder/'desktop'
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as listener:
        listener.bind(str(sock)); os.chmod(sock,0o600)
        listener.listen(1); listener.settimeout(.3)
        profile=viewer_profile(folder,sock,title)
        app=sp.Popen(['remmina','--connect',str(profile)],env=desktop_env(),stdin=sp.DEVNULL,
                     stdout=sp.DEVNULL,stderr=sp.DEVNULL,start_new_session=True)
        deadline=time.monotonic()+25
        while True:
            try: peer,_=listener.accept()
            except socket.timeout:
                if app.poll() not in (None,0) or time.monotonic()>deadline:
                    raise ValueError('Remmina 未连接本地桌面套接字，请检查 VNC 插件。')
                continue
            uid=struct.unpack('3i',peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]
            if uid==os.getuid(): break
            peer.close()
        sock.unlink()
    with peer:
        print('正在接入当前 X11 桌面…' if mode=='x11' else '正在接入临时 Openbox 桌面…',flush=True)
        print('关闭 Remmina 的此连接会结束共享。此标签显示连接状态。',flush=True)
        proc=sp.Popen([*base,'-T',*target,remote_python(mode)],stdin=peer,stdout=peer)
        try: code=proc.wait()
        finally:
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=5)
                except sp.TimeoutExpired: proc.kill(); proc.wait()
        if code not in (0,): raise ValueError('桌面通道中断，请检查上方远端提示或重新连接。')


def connect(ep,profile=None,repair=False):
    env=desktop_env()
    if not (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY')): raise ValueError('本机会话没有图形显示。')
    if not shutil.which('remmina'): raise ValueError('本机缺少 Remmina。')
    if ep is None or (not repair and ep.scheme!='ssh' and native_ready(ep)):
        path=profile or conn.save_desktop_profile(ep,temporary=True)
        sp.Popen(['remmina','--connect',str(path)],env=env,stdin=sp.DEVNULL,stdout=sp.DEVNULL,stderr=sp.DEVNULL,start_new_session=True)
        return
    if ep.scheme!='ssh' and not repair:
        if input(f'{ep.scheme.upper()} 未响应，改用 SSH 检查 {ep.host} 的桌面？ [y/N] › ').strip().lower() not in ('y','yes','是'):
            return
    print('SSH 桌面 · '+ep.label,flush=True)
    target=ssh_target(ep)
    runtime=Path(env.get('XDG_RUNTIME_DIR','/tmp'))
    private=runtime if runtime.is_dir() and runtime.stat().st_uid==os.getuid() and len(os.fsencode(runtime))<75 else '/tmp'
    with tempfile.TemporaryDirectory(prefix='kd-',dir=private) as tmp:
        folder=Path(tmp)
        with ssh_session(target,folder) as base:
            mode=prepare(base,target)
            if mode: open_viewer(folder,base,target,mode,'SSH 桌面 · '+ep.label)


def main():
    parser=argparse.ArgumentParser()
    target=parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--address')
    target.add_argument('--profile',type=Path)
    parser.add_argument('--repair',action='store_true')
    args=parser.parse_args()
    ep=profile_endpoint(args.profile) if args.profile else conn.parse_address(args.address,'desktop')
    if args.repair and ep is None:
        value=input('此配置使用原生网关或隧道。请输入对应的 SSH 地址（回车取消） › ').strip()
        if not value: return
        ep=conn.parse_address(value,'desktop',default_scheme='ssh')
    connect(ep,args.profile,args.repair)


if __name__=='__main__':
    def stop(*_): raise KeyboardInterrupt
    for sig in (signal.SIGHUP,signal.SIGTERM): signal.signal(sig,stop)
    try: main()
    except (KeyboardInterrupt,EOFError): print('\n桌面连接已结束。')
    except (OSError,ValueError,sp.SubprocessError) as exc:
        # A CalledProcessError contains the complete remote helper. Show the exit status alone.
        print('连接未完成 · '+(f'远端命令退出 {exc.returncode}' if isinstance(exc,sp.CalledProcessError) else '等待远端响应超时' if isinstance(exc,sp.TimeoutExpired) else str(exc)),file=sys.stderr)
        raise SystemExit(1)
