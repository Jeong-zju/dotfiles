"""Mount an SFTP location on the user's desktop before opening it in Files."""
import os
import subprocess
import sys

import connections


def gvfs_endpoint(endpoint):
    # GVfs omits -p for the standard SFTP port. An alias with a different default would reconnect to that port.
    if endpoint.port!=22: return endpoint
    target=endpoint.ssh_host()
    settings=connections.sources.ssh_settings(connections.sources.Host(target.target))
    if settings['port']=='22': return endpoint
    desired=connections.sources.ssh_settings(target)
    direct=connections.Endpoint('sftp',desired['hostname'],desired['user'],None,endpoint.path)
    if connections.sources.ssh_settings(direct.ssh_host())==desired: return direct
    raise ValueError('文件管理器会沿用此 SSH 配置的 '+settings['port']+' 端口。请选择终端 SFTP 连接指定的 22 端口。')


def mounted_location(endpoint):
    import gi
    gi.require_version('Gtk','3.0')
    from gi.repository import Gio, GLib, Gtk

    if not Gtk.init_check()[0]:
        raise ValueError('无法连接到图形桌面')
    target=Gio.File.new_for_uri(gvfs_endpoint(endpoint).uri)
    operation=Gtk.MountOperation.new(None)
    loop=GLib.MainLoop()
    errors=[]

    def mounted(file,result):
        try:
            file.mount_enclosing_volume_finish(result)
        except GLib.Error as exc:
            if not exc.matches(Gio.io_error_quark(),Gio.IOErrorEnum.ALREADY_MOUNTED):
                errors.append(exc)
        finally:
            loop.quit()

    target.mount_enclosing_volume(Gio.MountMountFlags.NONE,operation,None,mounted)
    loop.run()
    if errors: raise errors[0]
    if not endpoint.path:
        target=target.find_enclosing_mount(None).get_default_location()
    flags=Gio.FileQueryInfoFlags.NONE
    info=target.query_info('standard::type',flags,None)
    if info.get_file_type()==Gio.FileType.DIRECTORY:
        listing=target.enumerate_children('standard::name',flags,None)
        listing.close(None)
    return target.get_uri()


def open_location(endpoint):
    uri=mounted_location(endpoint)
    app=subprocess.Popen(['nautilus','--new-window',uri],stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
    try: status=app.wait(timeout=1)
    except subprocess.TimeoutExpired: status=None  # The primary Files process owns its window.
    if status: raise ValueError(f'文件管理器启动失败（{status}）')
    shown=connections.parse_address(uri,'sftp').label
    message='已打开 SFTP · '+shown
    try: connections.remember('sftp',endpoint)
    except (OSError,ValueError): message+=' · 最近记录未保存'
    return message


def diagnose(endpoint):
    # GVfs can return only G_IO_ERROR_FAILED. Probe the same SSH route without prompting or modifying host keys.
    host=connections.Endpoint('sftp',endpoint.host,endpoint.user,endpoint.port)
    cmd=host.terminal_command()
    options=['BatchMode=yes','StrictHostKeyChecking=yes','UpdateHostKeys=no','ConnectTimeout=4',
             'ConnectionAttempts=1','PermitLocalCommand=no','ClearAllForwardings=yes']
    probe=[cmd[0],'-b',os.devnull,*['-o'+opt for opt in options],*cmd[1:]]
    try:
        reply=subprocess.run(probe,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
                             env=dict(os.environ,LC_ALL='C'),text=True,errors='replace',timeout=7)
    except subprocess.TimeoutExpired: return 'SSH 连接超时，请检查网络、VPN 和端口。'
    except OSError: return ''
    if not reply.returncode: return '终端 SFTP 已连通，图形挂载失败。可在该连接上按 T 使用终端。'
    error=reply.stderr.lower()
    for text,hint in (
        ('could not resolve hostname','找不到主机名，请核对主机地址、SSH 别名或 VPN。'),
        ('connection refused','SSH 端口拒绝连接，请核对端口和远端 SSH 服务。'),
        ('no route to host','本机没有到目标的网络路由，请检查网络或 VPN。'),
        ('network is unreachable','目标网络不可达，请检查网络或 VPN。'),
        ('timed out','连接超时，请检查地址、网络和端口。'),
        ('remote host identification has changed','远端主机密钥发生变化，请先核对服务器指纹。'),
        ('host key verification failed','主机密钥未通过校验，请先核对服务器指纹。'),
        ('subsystem request failed','SSH 服务没有接受 SFTP 子系统，请检查远端 SFTP 配置。'),
        ('permission denied','OpenSSH 未能使用已有凭据登录，请核对用户名、密钥或图形登录时输入的密码。')):
        if text in error: return hint
    return ''


def main(address):
    endpoint=connections.parse_address(address,'sftp')
    try:
        from gi.repository import Gio, GLib
        message=open_location(endpoint)
    except ImportError:
        reason='本机缺少 GTK 或 GIO 的 Python 组件'
    except (OSError,ValueError) as exc:
        reason=str(exc)
    except GLib.Error as exc:
        hints={Gio.IOErrorEnum.CANCELLED:'已取消连接',Gio.IOErrorEnum.PERMISSION_DENIED:'访问被拒绝',
               Gio.IOErrorEnum.NOT_FOUND:'未找到指定的远程路径',Gio.IOErrorEnum.HOST_NOT_FOUND:'找不到主机名，请核对地址或 VPN。',
               Gio.IOErrorEnum.CONNECTION_REFUSED:'主机拒绝连接',Gio.IOErrorEnum.TIMED_OUT:'连接超时'}
        reason=next((msg for code,msg in hints.items() if exc.matches(Gio.io_error_quark(),code)),exc.message)
        if exc.matches(Gio.io_error_quark(),Gio.IOErrorEnum.FAILED):
            reason=diagnose(endpoint) or reason
    else:
        print(message[:500])
        return 0
    print(('SFTP 连接失败 · '+endpoint.label+' · '+reason)[:500])
    return 1


if __name__=='__main__':
    sys.exit(main(sys.argv[1]))
