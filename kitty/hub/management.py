"""Prepare an exact removal preview, then apply the accepted change to its owner."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import shutil
from subprocess import TimeoutExpired

import catalog as cat
import connections
import service_ops
import services_catalog as services
import software_catalog as software
import sources


@dataclass(frozen=True)
class Removal:
    kind: str
    label: str
    effect: str
    locations: tuple
    token: object = None


def trash_plan(item,label,effect):
    path=item.path
    identity=cat.file_id(path)
    if item.meta.get('entry_id',identity)!=identity: raise ValueError('配置已变更，请刷新后重新选择')
    if path.is_symlink(): effect+=' 该条目是符号链接，回收站将收纳链接本身。'
    return Removal('trash',label,effect,(str(path),),identity)


def package_plan(item,argv):
    return Removal('package','卸载软件包','将打开独立标签执行包管理器，输出和依赖变更在该标签中显示。',
                   (item.name,shlex.join(argv)),tuple(argv))


def software_plan(item):
    path=item.path
    kind=item.meta['kind']
    if kind in ('apt','snap','npm','uv'):
        action=next((a for a in software.actions(item) if a.label.startswith('卸载')),None)
        if not action: raise ValueError('找不到该软件原安装环境的包管理器')
        return package_plan(item,action.argv)
    data=Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')
    home=Path.home()
    installs={home/'applications',home/'Applications',home/'Software',home/'.local/opt'}
    if os.path.lexists(path) and (path.parent in {home/'bin',home/'.local/bin',data/'applications',*installs}
            or path.suffix.lower()=='.appimage' and path.parent.parent in installs):
        if path.is_symlink(): effect='移除这个入口。'
        elif path.parent==data/'applications': effect='将个人桌面启动器移到系统回收站，程序仍可从原安装位置运行。'
        elif path.is_dir(): effect='将整个安装目录及其中的所有文件一起移到系统回收站。'
        else: effect='将选中的本地软件文件移到系统回收站。'
        if item.meta.get('registered'): effect+=' 同时移除对应的软件登记。'
        return trash_plan(item,'删除本地软件条目',effect)
    system_install=path.parent in service_ops.SYSTEM_INSTALL_DIRS and os.path.lexists(path)
    if item.meta.get('registered') and not system_install:
        return Removal('unregister','删除软件登记','取消该路径在工作台的手动登记，磁盘上的项目文件保留。',(str(path),))
    if path.suffix=='.desktop':
        fields=cat.desktop_fields(path)
        flatpak=fields.get('X-Flatpak','')
        snap=fields.get('X-SnapInstanceName','')
        if item.source=='Flatpak 启动器' and re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]+',flatpak):
            scope='--user' if path.is_relative_to(data) else '--system'
            return package_plan(item,['flatpak','uninstall',scope,flatpak])
        if item.source=='Snap 启动器' and re.fullmatch(r'[a-z0-9][a-z0-9_-]*',snap):
            return package_plan(item,['sudo','snap','remove',snap])
    owner=''
    try:
        lines=cat.run_query(['dpkg-query','-S','--',str(path)]).splitlines()
        match=[line[:-len(': '+str(path))] for line in lines if line.endswith(': '+str(path))]
        if len(match)==1: owner=match[0]
    except (OSError,ValueError): pass
    if re.fullmatch(r'[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?',owner):
        return package_plan(item,['sudo','apt-get','remove','--',owner])
    if system_install:
        which='符号链接' if path.is_symlink() else '整个安装目录及其中所有文件' if path.is_dir() else '安装文件'
        effect='使用 sudo 将'+which+'移入同一磁盘的备份目录，完整恢复路径将显示在操作标签中。'
        if item.meta.get('registered'): effect+=' 同时清理这条手动登记。'
        return Removal('system-software','删除本机安装项',effect,(str(path),),list(cat.file_id(path)))
    raise ValueError('该系统安装项没有可识别的卸载程序 · '+str(path))


def prepare(page,item):
    if page=='software': return software_plan(item)
    if page=='services':
        if item.meta['kind']=='login':
            if item.path.parent!=services.login_dirs()[0]:
                raise ValueError('这是系统提供的登录项，在操作菜单可关闭当前用户的登录自启')
            vendor=item.meta.get('vendor')
            effect='个人桌面登录配置将移到系统回收站。'
            if vendor: effect+=' 下次登录将采用系统提供的配置 · '+str(vendor)
            return trash_plan(item,'删除登录启动项',effect)
        data=service_ops.unit_plan(item)
        effects={'unit':('删除服务配置','归档下列本地单元及其自启链接，并重新载入 systemd。'),
                 'instance':('删除服务实例','停止该实例并移除其自启链接，共享模板保留。'),
                 'override':('删除本地覆盖','移走选中的本地覆盖、别名或屏蔽配置，并重新载入 systemd。')}
        label,effect=effects[data['kind']]
        if data['kind']=='unit' and item.name.endswith('.timer'): label='删除定时器配置'
        if data['stop']: effect+=' 将停止运行中的 '+'、'.join(data['stop'])+'。'
        if data['kind']=='unit' and item.name.endswith('.service') and '@.' not in item.name:
            ctl=['systemctl']+(['--user'] if data['user'] else [])
            try: triggers=cat.run_query([*ctl,'show','--property=TriggeredBy','--value','--',item.name],timeout=3).split()
            except (OSError,ValueError,TimeoutExpired): triggers=[]
            if triggers: effect+=' 关联触发单元仍将保留 · '+'、'.join(triggers)+'。'
        if data['fallback']: effect+=' 随后生效的配置 · '+', '.join(data['fallback'])
        if data['files']: effect+=' 可恢复的配置备份路径将显示在操作标签。'
        if not data['user']: effect+=' 系统级更改使用 sudo。'
        return Removal('unit',label,effect,tuple(data['files']) or (item.name,),data)
    if 'site' in item.meta:
        return Removal('site','删除 FileZilla 站点','从本机站点管理器移除该站点和保存在此站点条目内的凭据。远端文件保留。',
                       (str(item.meta['store']),'站点 · '+' / '.join(item.meta['site_parts'])),item.meta['version'])
    if 'profile' in item.meta:
        if item.path.parent not in connections.desktop_dirs()[0]: raise ValueError('Remmina 配置目录已变更，请刷新')
        return trash_plan(item,'删除远程桌面配置','该 Remmina 连接文件将移到系统回收站。远程主机、当前桌面会话和系统钥匙串保持原状。')
    if 'host' in item.meta:
        host=item.meta['host']
        if item.source in ('配置别名','SSH 别名'):
            changes=sources.alias_changes(host.target)
            ids={str(p):entry[0] for p,entry in changes.items()}
            return Removal('alias','删除 SSH 别名','从列出的 OpenSSH 配置移除该别名，并清理 SSH 和 SFTP 中使用它的最近连接记录。两页共用此别名。',tuple(ids),ids)
        return Removal('ssh-recent','清除 SSH 最近记录','清除两页共用的本机 SSH 最近连接记录。',(str(sources.recent_path()),))
    shared=item.meta.get('desktop_bookmark') or (item.meta.get('bookmark') if page=='desktop' else None)
    if shared:
        return Removal('record','删除共享 SSH 桌面书签','从远程桌面和 SFTP 两页移除这个共用书签。远端文件保留。',
                       (str(cat.state_dir()/'catalog.json'),shared['uri']))
    if item.meta.get('bookmark') or item.source=='最近打开':
        label='删除 SFTP 书签' if item.meta.get('bookmark') else '清除最近打开记录'
        return Removal('record',label,'移除工作台里的这条本地记录。远端主机和文件保留。',
                       (str(cat.state_dir()/'catalog.json'),item.meta['endpoint'].uri))
    raise ValueError('该条目已变更，请刷新')


def remove_local(page,item,plan):
    if plan.kind=='site': connections.delete_site(item,plan.token)
    elif plan.kind=='alias': sources.drop_alias(item.meta['host'].target,plan.token)
    elif plan.kind=='ssh-recent': sources.forget(item.meta['host'])
    elif plan.kind=='record': connections.remove_entry(page,item)
    elif plan.kind=='unregister': cat.preference('software_paths',str(item.path),False)
    elif plan.kind=='trash':
        with cat.locked():
            state=cat.prefs(strict=True)
            registered=state.get('software_paths',[])
            update=page=='software' and str(item.path) in registered
            if update:
                connections.save_settings(dict(state,software_paths=[p for p in registered if p!=str(item.path)]))
            try: cat.trash(item.path,plan.token)
            except Exception:
                if update: connections.save_settings(state)
                raise
    else: raise ValueError('操作类型无效')


INSTALLERS={'apt':('APT','apt-get'),'snap':('Snap','snap'),'uv':('uv 工具','uv'),'npm':('npm 全局包','npm')}


def install_command(manager,name):
    name=name.strip()
    patterns={'apt':r'[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?','snap':r'[a-z0-9][a-z0-9-]*',
              'uv':r'[A-Za-z0-9][A-Za-z0-9_.-]*','npm':r'(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*'}
    if not re.fullmatch(patterns[manager],name) or len(name)>214: raise ValueError('请输入该包管理器中的软件包名')
    if not shutil.which(INSTALLERS[manager][1]): raise ValueError('本机缺少 '+INSTALLERS[manager][0])
    return {'apt':['sudo','apt-get','install','--',name],'snap':['sudo','snap','install',name],
            'uv':['uv','tool','install',name],'npm':['npm','install','--global','--',name]}[manager]
