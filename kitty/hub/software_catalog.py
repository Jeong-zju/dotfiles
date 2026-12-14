"""Local launchers, portable apps and installed package inventories."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import tomllib
from catalog import Item, Action, desktop_fields, desktop_name, file_actions, paths_at, prefs, run_query, terminal


def local_file(path, source, personal=True):
    key='file:'+str(path)
    if path.suffix.lower()=='.desktop':
        fields=desktop_fields(path)
        if fields.get('Type','Application')!='Application': return None
        return Item(key,desktop_name(fields,path.stem),source,personal,path,
                    description=fields.get('Comment[zh_CN]') or fields.get('Comment',''),
                    fields=(('启动入口',fields.get('Exec','')),),meta={'kind':'desktop'})
    kind='directory' if path.is_dir() else 'executable' if os.access(path,os.X_OK) else 'file'
    return Item(key,path.name,source,personal,path,meta={'kind':kind})


def software():
    home=Path.home()
    rows={}
    errors=[]
    registered=set(prefs().get('software_paths',[]))
    def add(item):
        if not item or item.key in rows: return
        if item.path and str(item.path) in registered:
            item.meta['registered']=True
            item.personal=True
        rows[item.key]=item
    for folder,source,personal in [
        (Path(os.environ.get('XDG_DATA_HOME') or home/'.local/share')/'applications','个人启动器',True),
        (Path(os.environ.get('XDG_DATA_HOME') or home/'.local/share')/'flatpak/exports/share/applications','Flatpak 启动器',True),
        (Path('/usr/local/share/applications'),'本机启动器',True),
        (Path('/usr/share/applications'),'桌面应用',False),
        (Path('/var/lib/snapd/desktop/applications'),'Snap 启动器',False),
        (Path('/var/lib/flatpak/exports/share/applications'),'Flatpak 启动器',False)]:
        for path in paths_at(folder):
            if path.suffix=='.desktop' and path.is_file(): add(local_file(path,source,personal))
    for folder in [home/'.local/bin',home/'bin',Path('/usr/local/bin')]:
        for path in paths_at(folder):
            if not path.name.startswith('.') and not re.search(r'(\.bak(?:[.-]|$)|~$)',path.name):
                if path.is_file() and os.access(path,os.X_OK): add(local_file(path,'本地命令'))
    for folder,personal in [(home/'applications',True),(home/'Applications',True),(home/'Software',True),
                             (home/'.local/opt',True),(Path('/opt'),False)]:
        for path in paths_at(folder):
            if path.name.startswith('.'): continue
            if path.suffix.lower()=='.appimage' or path.is_dir():
                add(local_file(path,'AppImage' if path.is_file() else '安装目录',personal))
                if path.is_dir() and personal:
                    for child in paths_at(path):
                        if child.suffix.lower()=='.appimage' and child.is_file(): add(local_file(child,'AppImage'))
    prefixes={p for p in paths_at(home/'.nvm/versions/node') if p.is_dir()}
    npm_current=shutil.which('npm')
    if npm_current: prefixes.add(Path(npm_current).parent.parent)
    for prefix in sorted(prefixes):
        for group in paths_at(prefix/'lib/node_modules'):
            for folder in paths_at(group) if group.name.startswith('@') else [group]:
                try:
                    data=json.loads((folder/'package.json').read_text())
                    name,version=data['name'],data['version']
                except (KeyError,ValueError,OSError): continue
                add(Item('npm:'+str(folder),name,'npm 全局',True,folder,version,str(data.get('description') or ''),
                         (('Node 安装',str(prefix)),),{'kind':'npm','name':name,'prefix':str(prefix),'npm':str(prefix/'bin/npm')}))
    uvbase=Path(os.environ.get('UV_TOOL_DIR') or home/'.local/share/uv/tools')
    for folder in paths_at(uvbase):
        receipt=folder/'uv-receipt.toml'
        if not receipt.is_file(): continue
        try:
            with receipt.open('rb') as f: tool=tomllib.load(f)['tool']
        except (OSError,KeyError,ValueError): continue
        entries=tool.get('entrypoints') or []
        name=folder.name
        binary=next((e.get('install-path') for e in entries if isinstance(e,dict) and e.get('install-path')),None)
        add(Item('uv:'+name,name,'uv 工具',True,folder,fields=(('命令',', '.join(str(i.get('name','')) for i in entries if isinstance(i,dict))),),
                 meta={'kind':'uv','name':name,'binary':binary}))
    if shutil.which('apt-mark') and shutil.which('dpkg-query'):
        try:
            manual=set(run_query(['apt-mark','showmanual']).splitlines())
            fmt=r'${binary:Package}\t${db:Status-Abbrev}\t${Version}\t${binary:Summary}\n'
            for line in run_query(['dpkg-query','-W','-f='+fmt]).splitlines():
                parts=line.split('\t',3)
                if len(parts)!=4: continue
                name,status,ver,desc=parts
                if status.strip().startswith('ii') and (name in manual or name.partition(':')[0] in manual):
                    add(Item('apt:'+name,name,'APT 手动',False,status=ver,description=desc,meta={'kind':'apt','name':name}))
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc: errors.append('APT · '+str(exc))
    if shutil.which('snap'):
        try:
            for line in run_query(['snap','list'],timeout=5).splitlines()[1:]:
                fields=line.split()
                if len(fields)>=5:
                    name,version=fields[:2]
                    add(Item('snap:'+name,name,'Snap',False,status=version,fields=(('频道',fields[3]),),
                             meta={'kind':'snap','name':name}))
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc: errors.append('Snap · '+str(exc))
    for raw in sorted(registered):
        path=Path(raw)
        if path.exists(): add(local_file(path,'手动登记'))
        else: add(Item('file:'+raw,path.name,'手动登记',True,path,'路径已失效',meta={'kind':'missing','registered':True}))
    return sorted(rows.values(),key=lambda i:(not i.personal,i.name.casefold(),i.source)),errors


def actions(item):
    k=item.meta['kind']
    path=item.path
    out=[]
    if k=='desktop':
        out.append(terminal('启动桌面应用','gio','launch',path))
        out+=file_actions(path,editable=item.personal and os.access(path,os.W_OK))
    elif k=='executable':
        out.append(terminal('运行程序（新标签）',path,hold=True))
        try:
            with path.open('rb') as f: script=f.read(2)==b'#!'
        except OSError: script=False
        out+=file_actions(path,view=script,editable=script and item.personal and os.access(path,os.W_OK))
    elif k in ('directory','file'):
        out+=file_actions(path,view=False)
    elif k=='apt':
        n=item.meta['name']
        out=[terminal('查看包信息','apt-cache','show','--',n,hold=True),terminal('列出安装文件','dpkg-query','-L',n,hold=True),
             terminal('更新这个包','sudo','apt-get','install','--only-upgrade','--',n,confirm=True,hold=True),
             terminal('卸载这个包','sudo','apt-get','remove','--',n,confirm=True,hold=True)]
    elif k=='snap':
        n=item.meta['name']
        out=[terminal('查看软件信息','snap','info',n,hold=True),
             terminal('更新这个 Snap','sudo','snap','refresh',n,confirm=True,hold=True),
             terminal('卸载这个 Snap','sudo','snap','remove',n,confirm=True,hold=True)]
    elif k=='uv':
        n=item.meta['name']
        binary=item.meta.get('binary')
        if binary and os.access(binary,os.X_OK): out.append(terminal('运行工具',binary,hold=True))
        out+=file_actions(path,view=False)
        if shutil.which('uv'):
            out.extend([terminal('更新这个工具','uv','tool','upgrade',n,confirm=True,hold=True),
                        terminal('卸载这个工具','uv','tool','uninstall',n,confirm=True,hold=True)])
    elif k=='npm':
        out+=file_actions(path,view=False)
        npm=item.meta['npm']
        if os.access(npm,os.X_OK):
            prefix=item.meta['prefix']
            cmd=['env','PATH='+str(Path(prefix)/'bin')+os.pathsep+os.environ.get('PATH',''),npm,'--global','--prefix',prefix]
            out += [terminal('更新这个 npm 包',*cmd,'update','--',item.name,confirm=True,hold=True),
                    terminal('卸载这个 npm 包',*cmd,'uninstall','--',item.name,confirm=True,hold=True)]
    if item.meta.get('registered'): out.append(Action('移除手动登记','unregister',confirm=True))
    return out
