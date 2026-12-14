"""Create and retire local systemd definitions, desktop startup entries and launchers."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from uuid import uuid4

import catalog as cat
import services_catalog as svc

SYSTEM_INSTALL_DIRS=(Path('/usr/local/bin'),Path('/usr/local/share/applications'),Path('/opt'))


def local_dirs(user):
    if user:
        return [cat.config_dir()/'systemd/user',Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')/'systemd/user']
    return [Path('/etc/systemd/system'),Path('/usr/local/lib/systemd/system')]


def unit_name(value,suffix):
    value=value.strip()
    if not value.endswith(suffix): value+=suffix
    if value.count('@')>1 or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.:@-]{0,205}'+re.escape(suffix),value):
        raise ValueError('配置名使用字母、数字、短横线、点或下划线')
    return value


def command_args(value):
    if not value.isprintable(): raise ValueError('启动命令需要单行可见字符')
    args=shlex.split(value)
    if not args or not args[0]: raise ValueError('请输入启动程序及参数')
    prog=os.path.expanduser(args[0])
    path=shutil.which(prog)
    if not path: raise ValueError('找不到可执行程序 · '+args[0])
    return [os.path.abspath(path),*args[1:]]


def calendar(value):
    if not value.strip() or not value.isprintable(): raise ValueError('请输入日历表达式，如 daily')
    cat.run_query(['systemd-analyze','calendar','--',value])
    return value


def unit_text(kind,name,command,when=''):
    if kind=='timer':
        target=unit_name(command,'.service')
        return f'[Unit]\nDescription={name}\n\n[Timer]\nOnCalendar={calendar(when)}\nUnit={target}\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n'
    def quoted(s):
        return '"'+s.replace('\\','\\\\').replace('"','\\"').replace('%','%%').replace('$','$$')+'"'
    line=' '.join(quoted(a) for a in command_args(command))
    return f'[Unit]\nDescription={name}\n\n[Service]\nType=exec\nExecStart={line}\n\n'


def desktop_file(kind,name,label,command):
    from gi.repository import GLib
    name=unit_name(name,'.desktop')
    if not label.strip() or not label.isprintable(): raise ValueError('请输入显示名称')
    def quoted(s):
        return '"'+re.sub(r'(["\\$\x60])',r'\\\1',s).replace('%','%%')+'"'
    f=GLib.KeyFile()
    for key,v in [('Type','Application'),('Name',label.strip()),('Exec',' '.join(quoted(a) for a in command_args(command))),('Terminal','false')]:
        f.set_string('Desktop Entry',key,v)
    if kind=='login':
        folder=svc.login_dirs()[0]
        if any(os.path.lexists(d/name) for d in svc.login_dirs()): raise ValueError('已有同名登录项')
    else:
        folder=Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')/'applications'
    path=folder/name
    cat.write_atomic(path,f.to_data()[0],0o644,new=True)
    return path


def native(args,admin=False):
    # Only the OS utilities are elevated. The workbench and request parsing run as the desktop user.
    cmd=(['sudo','--'] if admin else [])+list(map(str,args))
    p=subprocess.run(cmd,check=False)
    if p.returncode: raise ValueError(f'{Path(str(args[0])).name} 执行失败（{p.returncode}）')


def control(user,*args):
    if user: cat.run_query(['systemctl','--user',*args],timeout=120)
    else: native(['/usr/bin/systemctl',*args],True)


def create_unit(user,kind,name,command,when=''):
    if kind not in ('service','timer'): raise ValueError('单元类型无效')
    name=unit_name(name,'.'+kind)
    dest=local_dirs(user)[0]/name
    content=unit_text(kind,name,command,when)
    if kind=='service':
        content+='[Install]\nWantedBy='+('default.target' if user else 'multi-user.target')+'\n'
    if not user: native(['/usr/bin/true'],True)
    with cat.locked():
        if any(os.path.lexists(d/name) for d in svc.unit_dirs(user)) or any(i.name==name for i in svc.unit_list(user)):
            raise ValueError('已有同名单元 · '+name)
        if kind=='timer':
            target=unit_name(command,'.service')
            if not any(i.name==target for i in svc.unit_list(user)):
                template=re.sub(r'@[^.]+(?=\.service$)','@',target)
                if not any((d/template).is_file() for d in svc.unit_dirs(user)): raise ValueError('目标服务尚未创建 · '+target)
        if user:
            cat.write_atomic(dest,content,0o644,new=True)
        else:
            # Link only a fully written root-owned staging file. An existing unit always wins.
            tmp=subprocess.check_output(['sudo','--','/usr/bin/mktemp','--tmpdir='+str(dest.parent),'.kitty-new.XXXXXXXX'],text=True).strip()
            try:
                with tempfile.NamedTemporaryFile('w',encoding='utf8') as source:
                    source.write(content); source.flush()
                    native(['/usr/bin/install','-m','0644','--',source.name,tmp],True)
                native(['/usr/bin/ln','-T','--',tmp,dest],True)
            finally: native(['/usr/bin/rm','-f','--',tmp],True)
        created=cat.file_id(dest)
        try: control(user,'daemon-reload')
        except Exception:
            if cat.file_id(dest)==created:
                if user: dest.unlink()
                else: native(['/usr/bin/rm','--',dest],True)
                control(user,'daemon-reload')
            raise
    print('已创建，当前为手动启动。可在工作台设置自启或立即启动。\n'+str(dest))
    return dest


def unit_plan(item):
    user=item.meta['user']; name=item.name
    local=local_dirs(user); fragment=item.path; runtime=svc.unit_dirs(user)
    paths=[]; stop=[]; failed=[]
    owned=fragment and fragment.parent in local and fragment.name==name
    fallback=[d/name for d in runtime if fragment!=d/name and os.path.lexists(d/name)]
    if owned and '@' in name and '@.' not in name and not fallback:
        template=name.partition('@')[0]+'@.'+name.rsplit('.',1)[1]
        fallback=[d/template for d in runtime if os.path.lexists(d/template)]
    alias=item.meta['state'] in ('alias','masked','masked-runtime')
    if owned: paths.append(fragment)
    for base in local:
        drop=base/(name+'.d')
        if drop.is_symlink(): paths.append(drop)
        elif drop.is_dir(): paths.extend(sorted(p for p in drop.glob('*.conf') if p.is_file() or p.is_symlink()))
    if owned and not fallback and not alias:
        kind='unit'
    elif '@' in name and fragment and fragment.name!=name:
        kind='instance'
    elif paths:
        kind='override'
    else:
        raise ValueError('该单元由系统或软件包提供。可以在操作菜单停用、自启管理，或在软件页卸载所属包。')
    if kind in ('unit','instance') or (owned and item.meta['state']=='alias'):
        names={name}
        if '@.' in name:
            head,ext=name.split('@.',1)
            candidates=[i for i in svc.unit_list(user) if i.name.startswith(head+'@') and i.name.endswith('.'+ext) and i.path==fragment]
        else: candidates=[item]
        for row in candidates:
            names.add(row.name)
            if kind!='override' and '@.' not in row.name:
                if row.meta['active']=='failed': failed.append(row.name)
                elif row.meta['active']!='inactive': stop.append(row.name)
        rt=Path(os.environ.get('XDG_RUNTIME_DIR') or '/run/user/'+str(os.getuid()))/'systemd/user' if user else Path('/run/systemd/system')
        bases=[*local,rt]
        target=fragment.absolute() if fragment else None
        for base in bases:
            for directory in [base,*[d for d in cat.paths_at(base) if d.name.endswith(('.wants','.requires','.upholds')) and d.is_dir() and not d.is_symlink()]]:
                for link in cat.paths_at(directory):
                    if link in paths or not link.is_symlink(): continue
                    points=Path(os.path.abspath(link.parent/os.readlink(link)))
                    # Other named definitions sharing a repository symlink remain independent.
                    by_name=directory!=base and link.name in names
                    if by_name or (kind=='unit' and points==target):
                        paths.append(link)
        if kind=='instance' and not paths and not stop: raise ValueError('此实例使用共享模板 · '+str(fragment))
    else: bases=local
    files={str(p):list(cat.file_id(p)) for p in sorted(set(paths))}
    return {'user':user,'name':name,'kind':kind,'files':files,'stop':sorted(set(stop)),'failed':sorted(set(failed)),
            'bases':[str(d) for d in bases if any(Path(p).is_relative_to(d) for p in files)],
            'fallback':[str(p) for p in fallback] if owned else [str(fragment)] if kind=='override' and fragment else []}


def retire_unit(expected):
    user=expected['user']; name=expected['name']; admin=not user
    if admin: native(['/usr/bin/true'],True)
    with cat.locked():
        row=next((i for i in svc.unit_list(user) if i.name==name),None)
        if not row or unit_plan(row)!=expected: raise ValueError('服务配置或运行状态已变更，请刷新后重新确认')
        tx=uuid4().hex; moved=[]; stopped=[]; recoveries=set()
        try:
            for n in expected['stop']:
                control(user,'stop','--',n); stopped.append(n)
            for raw,identity in expected['files'].items():
                path=Path(raw)
                if list(cat.file_id(path))!=identity: raise ValueError('文件已变更 · '+raw)
                base=next(Path(d) for d in expected['bases'] if path.is_relative_to(d))
                holding=base/'.kitty-hub-deleted'
                if holding.is_symlink(): raise ValueError('恢复目录为符号链接 · '+str(holding))
                archive=holding/tx
                dst=archive/path.relative_to(base)
                if admin:
                    native(['/usr/bin/install','-d','-m','0700','--',holding,archive,dst.parent],True)
                    native(['/usr/bin/mv','-T','--',path,dst],True)
                else:
                    holding.mkdir(mode=0o700,exist_ok=True)
                    archive.mkdir(mode=0o700,exist_ok=True)
                    dst.parent.mkdir(parents=True,exist_ok=True)
                    path.rename(dst)
                moved.append((path,dst)); recoveries.add(str(archive))
            for n in expected['failed']: control(user,'reset-failed','--',n)
            control(user,'daemon-reload')
        except Exception as exc:
            issues=[]
            for path,dst in reversed(moved):
                try:
                    if os.path.lexists(path): raise ValueError('原位置已占用 · '+str(path))
                    if admin: native(['/usr/bin/mv','-T','--',dst,path],True)
                    else: dst.rename(path)
                except Exception as err: issues.append(str(err))
            if moved or stopped:
                try: control(user,'daemon-reload')
                except Exception as err: issues.append(str(err))
            for n in stopped:
                try: control(user,'start','--',n)
                except Exception as err: issues.append(str(err))
            if issues: raise ValueError(str(exc)+'，回滚情况 · '+' / '.join(issues)+'，恢复目录 · '+', '.join(recoveries)) from exc
            raise
    print('已处理 · '+name)
    for folder in sorted(recoveries): print('配置备份 · '+folder)
    return recoveries


def retire_install(raw,identity):
    path=Path(raw)
    if path.parent not in SYSTEM_INSTALL_DIRS or path.name.startswith('.'):
        raise ValueError('路径不属于本机自装软件目录')
    native(['/usr/bin/true'],True)
    with cat.locked():
        if list(cat.file_id(path))!=identity: raise ValueError('安装项已变更，请重新确认')
        dst=path.parent/'.kitty-hub-deleted'/uuid4().hex
        if dst.parent.is_symlink(): raise ValueError('恢复目录为符号链接')
        native(['/usr/bin/install','-d','-m','0700','--',dst.parent,dst],True)
        state=cat.prefs(strict=True)
        registered=state.get('software_paths',[])
        if raw in registered:
            cat.write_atomic(cat.state_dir()/'catalog.json',json.dumps(dict(state,software_paths=[v for v in registered if v!=raw]),ensure_ascii=False,indent=2)+'\n')
        try:
            if list(cat.file_id(path))!=identity: raise ValueError('安装项已变更，请重新确认')
            native(['/usr/bin/mv','-T','--',path,dst/path.name],True)
        except Exception:
            if raw in registered: cat.write_atomic(cat.state_dir()/'catalog.json',json.dumps(state,ensure_ascii=False,indent=2)+'\n')
            raise
    print('已移除本机安装项，配置备份 · '+str(dst/path.name))


def request_file(payload):
    base=cat.state_dir()/'requests'
    base.mkdir(parents=True,mode=0o700,exist_ok=True)
    with tempfile.NamedTemporaryFile('w',dir=base,prefix='unit-',encoding='utf8',delete=False) as f:
        json.dump(payload,f,ensure_ascii=False)
    return Path(f.name)


def main():
    path=Path(sys.argv[1])
    if path.parent!=cat.state_dir()/'requests' or not path.name.startswith('unit-'): raise ValueError('任务路径无效')
    try: data=json.loads(path.read_text())
    finally: path.unlink(missing_ok=True)
    if data['op']=='create': create_unit(**data['args'])
    elif data['op']=='delete': retire_unit(data['plan'])
    elif data['op']=='software-delete': retire_install(**data['args'])
    else: raise ValueError('未知服务操作')


if __name__=='__main__':
    try: main()
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        print('操作未完成 · '+str(exc),file=sys.stderr); raise SystemExit(1)
