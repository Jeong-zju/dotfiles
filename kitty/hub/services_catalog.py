"""systemd service/timer and XDG graphical-login inventory."""
from pathlib import Path
import json
import os
import stat
import subprocess
from catalog import Item, Action, config_dir, desktop_fields, desktop_name, file_actions, locked, paths_at, run_query, terminal, write_atomic


def unit_dirs(user):
    rt=Path(os.environ.get('XDG_RUNTIME_DIR') or '/run/user/'+str(os.getuid()))
    if user:
        home=Path.home()
        return [config_dir()/'systemd/user',Path('/etc/systemd/user'),rt/'systemd/transient',rt/'systemd/user',
                Path(os.environ.get('XDG_DATA_HOME') or home/'.local/share')/'systemd/user',
                Path('/usr/local/lib/systemd/user'),Path('/usr/local/share/systemd/user'),Path('/usr/lib/systemd/user'),Path('/usr/share/systemd/user')]
    return [Path(d) for d in ['/etc/systemd/system','/run/systemd/transient','/run/systemd/system','/usr/local/lib/systemd/system','/usr/lib/systemd/system']]


def unit_list(user):
    control=['systemctl']+(['--user'] if user else [])
    base=control+['--type=service,timer','--output=json','--no-pager']
    files={r['unit_file']:r['state'] for r in json.loads(run_query(base+['list-unit-files']))}
    live={r['unit']:r for r in json.loads(run_query(base+['list-units','--all']))}
    dirs=unit_dirs(user)
    personal_dirs=([config_dir()/'systemd/user',Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')/'systemd/user']
                   if user else [Path('/etc/systemd/system'),Path('/usr/local/lib/systemd/system')])
    result=[]
    for name in files.keys() | live.keys():
        if not name.endswith(('.service','.timer')): continue
        unit=live.get(name,{})
        if name not in files and unit.get('load')=='not-found': continue
        state=files.get(name,'transient' if name in live else 'unknown')
        active=unit.get('active','inactive')
        sub=unit.get('sub','')
        template=name.partition('@')[0]+'@.'+name.rsplit('.',1)[1] if '@' in name else name
        path=next((d/n for n in dict.fromkeys((name,template)) for d in dirs if os.path.lexists(d/n)),None)
        personal=bool(path and path.parent in personal_dirs and not name.startswith('snap.'))
        overrides=[str(p) for d in personal_dirs for n in dict.fromkeys((name,template)) for p in (d/(n+'.d')).glob('*.conf')]
        personal=personal or bool(overrides)
        enabled=state=='enabled'
        active_text={'active':{'waiting':'待触发','exited':'已执行','running':'运行中'}.get(sub,'活动'),
                     'failed':'失败','inactive':'未运行','activating':'启动中','deactivating':'停止中'}.get(active,active)
        startup={'enabled':'自启','enabled-runtime':'临时启用','disabled':'未自启','static':'静态','masked':'屏蔽','generated':'生成','alias':'别名'}.get(state,state)
        scope='用户' if user else '系统'
        fields=[('运行状态',f'{active} / {sub}' if sub else active),('启用状态',state),
                ('类别',scope+('定时器' if name.endswith('.timer') else '服务'))]
        fields.extend(('覆盖配置',p) for p in overrides)
        result.append(Item(('user:' if user else 'system:')+name,name,scope+' systemd',personal,path,
                           active_text+' · '+startup,unit.get('description') or '',tuple(fields),
                           {'kind':'unit','user':user,'active':active,'enabled':enabled,'state':state,'name':name}))
    return result


def login_dirs():
    dirs=os.environ.get('XDG_CONFIG_DIRS') or '/etc/xdg'
    return [config_dir()/'autostart',*(Path(p)/'autostart' for p in dirs.split(':') if p)]


def login_entries():
    dirs=login_dirs()
    entries={}
    for d in dirs:
        for path in paths_at(d):
            if path.suffix=='.desktop' and path.is_file():
                entries.setdefault(path.name,[]).append(path)
    result=[]
    for name, paths in entries.items():
        path=paths[0]
        f=desktop_fields(path)
        fallback=next((p for p in paths if p.parent != dirs[0]),None)
        vendor=desktop_fields(fallback) if fallback and fallback!=path else {}
        enabled=f.get('Hidden','false').lower()!='true' and f.get('X-GNOME-Autostart-enabled','true').lower()!='false'
        fields=[('登录启动','已设置' if enabled else '已关闭')]
        for key,title in [('OnlyShowIn','适用桌面'),('NotShowIn','排除桌面'),('TryExec','启动条件')]:
            if f.get(key): fields.append((title,f[key]))
        result.append(Item('login:'+name,desktop_name(f,desktop_name(vendor,path.stem)),'桌面登录',
                           path.parent==dirs[0],path,'已设自启' if enabled else '未自启',f.get('Comment',''),tuple(fields),
                           {'kind':'login','enabled':enabled,'name':name,'vendor':fallback,'launchable':bool(f.get('Exec') or f.get('DBusActivatable')=='true')}))
    return result


def services():
    out=login_entries()
    warnings=[]
    for user in (True,False):
        try: out.extend(unit_list(user))
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
            warnings.append(('用户' if user else '系统')+' systemd · '+str(exc))
    return sorted(out,key=lambda i:(not i.personal,i.source,i.name.casefold())),warnings


def patch_desktop(text, values):
    lines=text.splitlines(keepends=True)
    begin=next((i for i,s in enumerate(lines) if s.strip()=='[Desktop Entry]'),None)
    if begin is None: raise ValueError('缺少 [Desktop Entry]')
    end=next((i for i in range(begin+1,len(lines)) if lines[i].strip().startswith('[')),len(lines))
    body=[]
    pending=values.copy()
    for line in lines[begin+1:end]:
        key,sep,_=line.partition('=')
        if sep and key.strip() in values:
            if key.strip() in pending:
                body.append(key.strip()+'='+pending.pop(key.strip())+'\n')
        else: body.append(line)
    prefix=''.join(lines[:begin+1]+body)
    if not prefix.endswith('\n'): prefix+='\n'
    return prefix+''.join(k+'='+v+'\n' for k,v in pending.items())+''.join(lines[end:])


def set_login(item, enable):
    dst=login_dirs()[0]/item.meta['name']
    with locked():
        src=dst if dst.exists() else item.path
        fields=desktop_fields(src)
        text=src.read_text(encoding='utf8')
        if enable and not (fields.get('Exec') or fields.get('DBusActivatable')=='true'):
            vendor=item.meta.get('vendor')
            if not vendor or not vendor.is_file(): raise ValueError('缺少可执行入口，无法启用')
            # A minimal Hidden=true override must recover the vendor's real launch fields.
            vf=desktop_fields(vendor)
            if not (vf.get('Exec') or vf.get('DBusActivatable')=='true'): raise ValueError('来源条目没有可执行入口')
            text=patch_desktop(text,{k:v for k,v in vf.items() if k not in fields})
        text=patch_desktop(text,{'Hidden':'false' if enable else 'true','X-GNOME-Autostart-enabled':'true' if enable else 'false'})
        mode=stat.S_IMODE(dst.stat().st_mode) if dst.exists() else 0o644
        write_atomic(dst,text,mode)


def actions(item):
    data=item.meta
    if data['kind']=='login':
        out=[]
        if data['launchable']: out.append(terminal('现在启动','gio','launch',item.path))
        out.append(Action('关闭登录自启' if data['enabled'] else '启用登录自启',
                          'login-off' if data['enabled'] else 'login-on',confirm=True))
        return out+file_actions(item.path,editable=item.path.parent==login_dirs()[0] and os.access(item.path,os.W_OK))
    user=data['user']
    ctl=['systemctl']+(['--user'] if user else [])
    journal=['journalctl']+(['--user'] if user else [])
    mutate=ctl if user else ['sudo',*ctl]
    n=item.name
    out=[terminal('查看服务状态',*ctl,'--no-pager','status','--',n,hold=True),
         terminal('跟踪日志',*journal,'--no-pager','-n','80','-f','-u',n),
         terminal('查看生效配置',*ctl,'--no-pager','cat','--',n,hold=True)]
    if '@.' not in n and data['state'] not in ('masked','masked-runtime','alias'):
        if data['active'] in ('active','activating','reloading'):
            out.extend([terminal('停止运行',*mutate,'stop','--',n,confirm=True,hold=True),
                        terminal('重启服务',*mutate,'restart','--',n,confirm=True,hold=True)])
        else: out.append(terminal('启动运行',*mutate,'start','--',n,confirm=True,hold=True))
    if data['state'] in ('enabled','disabled'):
        verb='disable' if data['enabled'] else 'enable'
        out.append(terminal('取消自启' if data['enabled'] else '设置自启',*mutate,verb,'--',n,confirm=True,hold=True))
    if item.path and item.path.is_file() and data['state'] not in ('masked','alias','generated','transient'):
        out.append(terminal('编辑单元配置',*mutate,'edit','--full','--',n))
    if item.path: out.extend(file_actions(item.path,view=False))
    return out
