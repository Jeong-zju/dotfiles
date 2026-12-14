#!/usr/bin/python3
"""The resident kitty management workbench."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import curses
from functools import lru_cache
import locale
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import time
import unicodedata
from wcwidth import wcwidth

import catalog as cat
import connections
import management
import service_ops
import services_catalog as services
import skills_catalog as skills
import software_catalog as software
import sources

REMOTE=('sftp','desktop')
MODES=('ssh','skills','software','services',*REMOTE)
TABS=('SSH 快连','技能管理','软件管理','服务管理','SFTP 文件','远程桌面')
SCOPES={'ssh':('全部','收藏'), 'skills':('个人和项目','全部来源','收藏'),
        'software':('本地软件','全部来源','收藏'), 'services':('我的配置','全部来源','已设自启','收藏'),
        'sftp':('全部','工作台书签','FileZilla','SSH 主机','最近打开','收藏'),
        'desktop':('全部','RDP','VNC','SSH','最近打开','收藏')}
HOME=Path.home()
HERE=Path(__file__).resolve().parent

NAME=('标识','使用英文、数字、点、短横线或下划线')
TITLE=('显示名称','输入在列表中显示的名称')
COMMAND=('启动命令','可执行程序及其参数，带空格的参数可用引号括起')
ADDRESS=('连接地址','已有书签名、SSH 别名或 用户@主机:端口，也支持 IPv6')
FORMS={
    'alias':('新建 SSH 别名',(('SSH 别名','日后可直接输入 ssh 别名'),ADDRESS)),
    'site':('新建 FileZilla 站点',(TITLE,('SFTP 地址','输入已有书签名、SSH 别名或 sftp://用户@主机:端口/目录'))),
    'rdp':('新建 RDP 连接',(TITLE,('RDP 地址','rdp://用户@主机:端口，默认 3389'))),
    'vnc':('新建 VNC 连接',(TITLE,('VNC 地址','vnc://主机:端口，默认 5900'))),
    'ssh-desktop':('SSH 桌面书签',(TITLE,('SSH 地址','已有书签名、SSH 别名或 ssh://用户@主机:端口'))),
    'login':('新建图形登录启动项',(NAME,TITLE,COMMAND)),
    'launcher':('新建个人桌面启动器',(NAME,TITLE,COMMAND)),
}
for prefix,title in [('user','用户'),('system','系统')]:
    FORMS[prefix+'-service']=('新建'+title+'服务',(NAME,COMMAND))
    FORMS[prefix+'-timer']=('新建'+title+'定时器',(NAME,('目标服务','输入已有的 .service 单元名称'),
                                                ('日历表达式','例如 daily、Mon..Fri 09:00 或 *-*-* 03:30:00')))
for manager,(label,_) in management.INSTALLERS.items():
    FORMS['install-'+manager]=('安装 '+label,(('软件包名','输入软件源中的包名称'),))

def clean(s):
    return ''.join(c if unicodedata.category(c) not in ('Cc', 'Cf', 'Cs') else ' ' for c in str(s))


@lru_cache(maxsize=2048)
def width(text):
    return sum(max(0, wcwidth(c)) for c in text)


def clip(text, cols):
    if cols < 1:
        return ''
    if width(text) <= cols:
        return text
    left = cols - 1
    out = []
    for c in text:
        n = max(0, wcwidth(c))
        if n > left:
            break
        left -= n
        out.append(c)
    return ''.join(out)+'…'


def wrapped(text, cols):
    line, n = [], 0
    for char in clean(text):
        step = max(0, wcwidth(char))
        if n + step > max(1, cols):
            yield ''.join(line)
            line, n = [], 0
        line.append(char)
        n += step
    yield ''.join(line)


def pretty(path):
    try:
        return '~' if Path(path) == HOME else '~/'+str(Path(path).relative_to(HOME))
    except ValueError:
        return str(path)


def inventory(mode):
    if mode in REMOTE: return connections.inventory(mode)
    if mode=='ssh':
        return [cat.Item('ssh:'+h.label,h.label,source,meta={'host':h}) for h,source in sources.all_hosts()],[]
    if mode=='skills': return skills.scan(),[]
    if mode=='software': return software.software()
    return services.services()


class Hub:
    def __init__(self, screen, mode, resident):
        self.s=screen
        self.mode=mode
        self.resident=resident
        self.closed=False
        self.gui_jobs={}
        self.pool=ThreadPoolExecutor(max_workers=2)
        self.pending={}
        self.rescan=set()
        self.next_key={}
        self.cache={}
        self.errors={}
        self.checked={}
        self.selected={}
        self.scopes=dict.fromkeys(MODES,0)
        self.queries=dict.fromkeys(MODES,'')
        self.rows=[]
        self.index=self.top=self.detail_top=self.menu_index=0
        self.view='list'
        self.field=None
        self.confirm=None
        self.removal=None
        self.form=None
        self.note=''
        self.hits=[]
        self.last_click=(None,0.)
        self.stamp=0
        self.prefs=cat.prefs()
        self.ink={}
        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
            palette=[('plain',7,-1),('dim',8,-1),('accent',6,-1),('select',15,23 if curses.COLORS>=256 else 4),
                     ('tab',0,6),('warm',3,-1),('bad',1,-1)]
            for i,(k,f,b) in enumerate(palette,1):
                curses.init_pair(i,f if curses.COLORS>=16 else f%8,b)
                self.ink[k]=curses.color_pair(i)
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
        curses.mouseinterval(0)
        curses.set_escdelay(35)
        screen.keypad(True)
        screen.timeout(400)
        self.reload()

    def current(self):
        return self.rows[self.index] if self.rows else None

    def scope(self):
        return SCOPES[self.mode][self.scopes[self.mode]]

    def filter(self,key=None):
        fav=set(self.prefs.get('favorites',[]))
        notes=self.prefs.get('notes',{})
        words=self.queries[self.mode].casefold().split()
        scope=self.scope()
        self.rows=[]
        for item in self.cache.get(self.mode,[]):
            if scope=='收藏' and item.key not in fav: continue
            if scope=='已设自启' and not item.meta.get('enabled'): continue
            if scope in ('个人和项目','本地软件','我的配置') and not item.personal: continue
            if self.mode in REMOTE:
                if scope in ('RDP','VNC','SSH') and item.status!=scope: continue
                if scope=='SSH 主机' and not item.source.startswith('SSH '): continue
                if scope in ('工作台书签','FileZilla','最近打开') and item.source!=scope: continue
            if words:
                hay=' '.join((item.name,item.source,item.status,item.description,str(item.path or ''),notes.get(item.key,''))).casefold()
                if self.mode in REMOTE: hay+=' '+' '.join(str(v) for _,v in item.fields).casefold()
                if not all(w in hay for w in words): continue
            self.rows.append(item)
        self.rows.sort(key=lambda item:item.key not in fav)
        self.index=next((i for i,v in enumerate(self.rows) if v.key==key),0)
        self.top=min(self.top,self.index)

    def reload(self):
        self.prefs=cat.prefs()
        if self.mode in self.pending:
            self.rescan.add(self.mode)
            return
        self.pending[self.mode]=self.pool.submit(inventory,self.mode)
        self.checked[self.mode]=time.monotonic()

    def updates(self):
        for process,(page,client) in list(self.gui_jobs.items()):
            status=process.poll()
            if status is None: continue
            del self.gui_jobs[process]
            message=''
            if process.stdout is not None:
                with process.stdout as output: message=clean(output.read(1024).strip())
            if self.mode==page:
                if message: self.note=message
                elif status: self.note=f'{client} 未能正常打开或退出（{status}）'
                if message and not status and page=='sftp': self.reload()
        for mode,future in list(self.pending.items()):
            if not future.done(): continue
            del self.pending[mode]
            try: self.cache[mode],self.errors[mode]=future.result()
            except (OSError,ValueError,subprocess.SubprocessError) as exc:
                self.errors[mode]=[str(exc)]
            if mode==self.mode:
                planned=self.next_key.get(mode)
                key=self.current().key if self.current() else self.selected.get(mode)
                if planned and any(row.key==planned for row in self.cache.get(mode,[])): key=planned
                self.filter(key)
                if planned and self.current() and self.current().key==planned:
                    self.next_key.pop(mode,None)
            if mode in self.rescan:
                self.rescan.discard(mode)
                self.pending[mode]=self.pool.submit(inventory,mode)
                self.checked[mode]=time.monotonic()
        try: stamp=(cat.state_dir()/'refresh').stat().st_mtime_ns
        except OSError: stamp=0
        due=self.mode=='services' and time.monotonic()-self.checked.get(self.mode,0)>=12
        if self.mode in REMOTE:
            due=self.mode not in self.pending and time.monotonic()-self.checked.get(self.mode,0)>=4
        if (due or stamp!=self.stamp) and self.view=='list' and not self.field:
            self.stamp=stamp
            self.reload()

    def switch(self,mode):
        warning=''
        if self.resident and self.mode != mode:
            try: cat.remember_page(mode)
            except (OSError,ValueError) as exc: warning=str(exc)
        if self.current(): self.selected[self.mode]=self.current().key
        self.mode=mode
        self.view='list'
        self.field=self.confirm=self.removal=self.form=None
        self.index=self.top=self.detail_top=0
        self.note=warning
        self.filter(self.selected.get(mode))
        self.reload()

    def remote_launch(self,*args):
        env=os.environ.copy()
        for key in ('KITTY_LISTEN_ON','KITTY_RC_PASSWORD'):
            env.pop(key,None)
        win=os.environ.get('KITTY_WINDOW_ID','')
        base=['kitten','@','--use-password=never','launch','--type=tab']
        if win.isdigit(): base.append('--next-to=id:'+win)
        p=subprocess.run([*base,*args],env=env,capture_output=True,text=True,timeout=6)
        if p.returncode:
            msg=p.stderr.strip().splitlines()
            raise ValueError(msg[-1][:190] if msg else '无法创建 kitty 标签')

    def launch(self,title,mode,argv):
        cmd=['/usr/bin/python3',str(HERE/'runner.py'),mode,*map(str,argv)]
        title=clean(title)[:60]
        if self.resident:
            self.remote_launch('--location=after','--tab-title='+title,'--',*cmd)
        else:
            subprocess.Popen(['kitty','--detach','--title',title,'--',*cmd],start_new_session=True)
        self.note='已打开 · '+title

    def shell(self):
        if not self.resident:
            self.closed=True
            return
        self.remote_launch('--focus-existing','var:hub_shell=1 and state:focused_os_window',
                           '--tab-title=终端','--var=hub_shell=1')

    def connect(self,host):
        self.launch(host.target,'ssh',[host.target]+([str(host.port)] if host.port else []))

    def gui(self,argv,title):
        client={'nautilus':'文件管理器','filezilla':'FileZilla','remmina':'Remmina'}[argv[0]]
        if not shutil.which(argv[0]): raise ValueError('本机缺少客户端 · '+client)
        env=os.environ.copy()
        if not (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY')):
            raise ValueError('此会话无法打开图形窗口 · '+client)
        rt=Path(env.get('XDG_RUNTIME_DIR') or '/run/user/'+str(os.getuid()))
        if (rt/'bus').is_socket():
            env.setdefault('XDG_RUNTIME_DIR',str(rt))
            env.setdefault('DBUS_SESSION_BUS_ADDRESS','unix:path='+str(rt/'bus'))
        checked_sftp=argv[0]=='nautilus' and argv[-1].startswith('sftp://')
        if checked_sftp: argv=['/usr/bin/python3',str(HERE/'sftp_open.py'),argv[-1]]
        p=subprocess.Popen(argv,env=env,stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE if checked_sftp else subprocess.DEVNULL,
                           text=True,errors='replace',stderr=subprocess.DEVNULL,start_new_session=True)
        self.gui_jobs[p]=(self.mode,client)
        self.note=('正在连接 SFTP' if checked_sftp else '已打开 '+client)+' · '+title

    def connection_menu(self):
        page=self.mode
        item=self.current()
        self.subject=item or cat.Item('',TABS[MODES.index(page)],'')
        actions=[]
        if item:
            actions.append(cat.Action('连接桌面' if page=='desktop' else '打开远程文件','net-open'))
            if page=='sftp' and 'endpoint' in item.meta:
                actions.append(cat.Action('打开终端 SFTP','net-terminal'))
                actions.append(cat.Action('编辑书签' if item.meta.get('bookmark') else '另存为书签','net-edit'))
            if page=='desktop':
                actions.append(cat.Action('通过 SSH 诊断并修复连接','net-repair'))
                actions.append(cat.Action('编辑桌面配置' if 'profile' in item.meta or item.meta.get('bookmark') else '另存为桌面配置','net-edit'))
            actions.append(cat.Action('删除选中条目…','choose-delete'))
        actions.extend([cat.Action('快速连接','net-quick'),cat.Action('新建连接…','choose-new')])
        if page=='desktop' and not item: actions.append(cat.Action('诊断并修复 SSH 地址…','net-repair'))
        actions.append(cat.Action('FileZilla 站点管理器' if page=='sftp' else 'Remmina 连接管理器','net-manager'))
        if item: actions.extend([cat.Action('编辑我的备注','note'),cat.Action('取消收藏' if item.key in self.prefs.get('favorites',[]) else '加入收藏','favorite')])
        self.menu=actions
        self.menu_index=self.detail_top=0
        self.view='menu'

    def connection_changed(self,item,*,removed=False):
        mode=self.mode
        related={'ssh':['sftp'],'sftp':['ssh'],'desktop':[]}.get(mode,[])
        if mode=='desktop' and item.status=='SSH': related.append('sftp')
        if mode=='sftp' and item.meta.get('desktop_bookmark'): related.append('desktop')
        for other in related:
            old=self.pending.pop(other,None)
            if old: old.cancel()
            self.rescan.discard(other)
            self.cache.pop(other,None)
        # An older inventory must not switch the selected destination after a save.
        pending=self.pending.pop(mode,None)
        if pending: pending.cancel()
        self.rescan.discard(mode)
        rows=[row for row in self.cache.get(mode,[]) if row.key!=item.key]
        if removed:
            self.next_key.pop(mode,None)
            self.cache[mode]=rows
            self.filter()
        else:
            self.scopes[mode]=0
            self.queries[mode]=''
            self.cache[mode]=[item,*rows]
            self.next_key[mode]=item.key
            self.filter(item.key)
        self.reload()

    def new_entry(self):
        page=self.mode
        self.removal=None
        if page=='skills':
            self.view='list'
            self.edit('new-skill')
            return
        if page=='ssh':
            self.start_form('alias')
            return
        choices={'services':[('user-service','用户服务'),('user-timer','用户定时器'),('login','图形登录启动项'),
                             ('system-service','系统服务 · 管理员'),('system-timer','系统定时器 · 管理员')],
                 'desktop':[('rdp','RDP 连接'),('vnc','VNC 连接'),('ssh-desktop','SSH 桌面 · 自动准备环境')],
                 'sftp':[('bookmark','工作台 SFTP 书签'),('site','FileZilla SFTP 站点'),('alias','SSH 别名 · SSH 与 SFTP 共用')],
                 'software':[('register','登记已有软件'),('launcher','个人桌面启动器')]}
        if page=='software':
            choices[page].extend(('install-'+m,'安装 '+title) for m,(title,exe) in management.INSTALLERS.items() if shutil.which(exe))
        self.subject=cat.Item('','新建 · '+TABS[MODES.index(page)],'')
        self.menu=[cat.Action(label,'form',(kind,)) for kind,label in choices[page]]
        self.menu_index=self.detail_top=0
        self.view='menu'
        self.note=''

    def start_form(self,kind):
        self.view='list'
        if kind=='bookmark':
            self.network_action('net-new',None)
            return
        if kind=='register':
            self.edit('register')
            return
        self.form=kind
        self.ssh_bookmark=None
        self.form_values=['']*len(FORMS[kind][1])
        self.form_index=0
        self.edit('new-value')

    def service_job(self,title,payload):
        path=service_ops.request_file(payload)
        try: self.launch(title,'hold',['/usr/bin/python3',str(HERE/'service_ops.py'),str(path)])
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def submit_new(self,value):
        kind=self.form
        i=self.form_index
        if not value.strip(): raise ValueError('请输入'+FORMS[kind][1][i][0])
        self.form_values[i]=value.strip()
        if i<len(self.form_values)-1:
            self.form_index+=1
            self.edit('new-value',self.form_values[self.form_index])
            return
        inputs=self.form_values
        if kind in ('alias','site','rdp','vnc','ssh-desktop'):
            addr=inputs[1]
            if kind in ('rdp','vnc'):
                ep=connections.parse_address(addr,'desktop',default_scheme=kind)
            else:
                ep=connections.ssh_address(addr,directory=kind=='site')
            if kind=='alias':
                host=sources.add_alias(inputs[0],ep)
                if self.mode=='ssh': saved=cat.Item('ssh:'+host.label,host.label,'配置别名',meta={'host':host})
                else:
                    alias_ep=connections.from_host(host)
                    saved=connections.remote_item('sftp',alias_ep,'SSH 别名',key='sftp:ssh:'+alias_ep.uri)
                    saved.meta['host']=host
            elif kind=='site': saved=connections.add_site(inputs[0],ep)
            elif kind=='ssh-desktop':
                if ep.scheme!='ssh': raise ValueError('请填写 SSH 地址')
                saved=connections.save_bookmark(inputs[0],ep,self.ssh_bookmark)
            else:
                if ep.scheme!=kind: raise ValueError('此表单需要 '+kind.upper()+' 地址')
                saved=connections.desktop_item(connections.save_desktop_profile(ep,name=inputs[0]))
            self.connection_changed(saved)
            self.note='已保存 · '+saved.name
        elif kind in ('login','launcher'):
            path=service_ops.desktop_file(kind,*inputs)
            if kind=='login': saved=next(row for row in services.login_entries() if row.path==path)
            else: saved=software.local_file(path,'个人启动器')
            self.connection_changed(saved)
            self.note=('已添加 · 下次图形登录时启动' if kind=='login' else '已创建桌面启动器')+' · '+inputs[1]
        elif kind.startswith('install-'):
            argv=management.install_command(kind.split('-',1)[1],inputs[0])
            self.subject=cat.Item('',inputs[0],'')
            self.confirm=cat.terminal('安装 '+inputs[0],*argv,hold=True)
        else:
            scope,unit=kind.split('-')
            name=service_ops.unit_name(inputs[0],'.'+unit)
            when=inputs[2] if unit=='timer' else ''
            service_ops.unit_text(unit,name,inputs[1],when)
            args=dict(user=scope=='user',kind=unit,name=name,command=inputs[1],when=when)
            self.service_job('新建 · '+name,{'op':'create','args':args})
            self.queries[self.mode]=''
            self.scopes[self.mode]=0
            self.next_key[self.mode]=scope+':'+name
        self.form=None

    def delete_entry(self,item):
        if not item:
            self.note='请先选择要删除的条目'
            return
        if self.mode=='skills':
            if not item.meta.get('trash_target'):
                self.note='此技能由来源管理，无法从工作台删除'
                return
            self.confirm=skills.DELETE
        else:
            self.removal=management.prepare(self.mode,item)
            self.confirm=cat.Action(self.removal.label,'remove-managed')
        self.subject=item
        self.detail_top=0

    def remove_entry(self,item):
        plan=self.removal
        self.removal=None
        self.view='list'
        if plan.kind=='unit':
            self.service_job(plan.label+' · '+item.name,{'op':'delete','plan':plan.token})
        elif plan.kind=='system-software':
            self.service_job(plan.label+' · '+item.name,{'op':'software-delete','args':{'raw':str(item.path),'identity':plan.token}})
        elif plan.kind=='package':
            self.launch(plan.label+' · '+item.name,'hold',plan.token)
        else:
            try: management.remove_local(self.mode,item,plan)
            except (ValueError,OSError,subprocess.SubprocessError):
                self.reload()
                raise
            self.connection_changed(item,removed=True)
            self.note=('已移到系统回收站' if plan.kind=='trash' else '已移除')+' · '+item.name

    def network_action(self,kind,item):
        page=self.mode
        self.view='list'
        if kind=='net-quick':
            self.edit(page+'-address')
        elif page=='desktop' and kind=='net-repair' and not item:
            self.edit('desktop-repair')
        elif kind=='net-manager':
            self.gui(['filezilla','--sitemanager'] if page=='sftp' else ['remmina'],'连接管理')
        elif page=='desktop' and kind in ('net-open','net-repair') and item:
            self.launch('远程桌面 · '+item.name,'command',connections.desktop_command(item,repair=kind=='net-repair'))
        elif kind=='net-open' and item:
            self.gui(connections.client_command(page,item),item.name)
        elif kind=='net-terminal' and item and 'endpoint' in item.meta:
            self.launch('SFTP · '+item.name,'command',item.meta['endpoint'].terminal_command())
        elif page=='sftp' and kind in ('net-new','net-edit'):
            if kind=='net-edit' and item and 'site' in item.meta:
                self.gui(['filezilla','--sitemanager'],'站点管理')
                return
            source=item if kind=='net-edit' else None
            self.bookmark=source.meta.get('bookmark') if source else None
            self.bookmark_name=source.name if source else ''
            self.edit('bookmark-address',source.meta['endpoint'].uri if source else '')
        elif page=='desktop' and kind=='net-edit' and item:
            if item.meta.get('protocol')=='SSH':
                self.start_form('ssh-desktop')
                self.ssh_bookmark=item.meta.get('bookmark')
                self.form_values=[item.name,item.meta['endpoint'].uri]
                self.edit('new-value',self.form_values[0])
            elif 'profile' in item.meta:
                if not item.path.is_file(): raise ValueError('找不到桌面配置，请刷新')
                self.gui(['remmina','--edit',str(item.path)],item.name)
            elif 'endpoint' in item.meta:
                path=connections.save_desktop_profile(item.meta['endpoint'])
                saved=connections.desktop_item(path)
                if saved is None: raise ValueError('桌面配置已变更，请按 R 刷新')
                self.connection_changed(saved)
                try: self.gui(['remmina','--edit',str(path)],item.name)
                except (OSError,ValueError) as exc: self.note='桌面配置已保存 · '+str(exc)

    def details(self,item):
        if not item or not item.key: return []
        out=[(item.name,'accent'),(item.source+('  ·  '+item.status if item.status else ''),'dim')]
        if self.mode=='ssh':
            h=item.meta['host']
            conf=HOME/'.ssh/config'
            info=sources.host_info(h,conf.stat().st_mtime_ns if conf.exists() else 0)
            out.append(('', 'plain'))
            for k,label in [('hostname','主机'),('user','用户'),('port','端口'),('proxyjump','跳板'),('forwards','转发规则')]:
                if k in info: out.append((label+'  '+str(info[k]),'plain'))
            out.append((' '.join(x for x in h.command() if x!='--'),'dim'))
        else:
            if item.description: out.extend([('', 'plain'),(item.description,'plain')])
            if item.path: out.extend([('', 'plain'),('路径','accent'),(pretty(item.path),'plain')])
            out.extend((key+'  '+str(val),'plain') for key,val in item.fields if val)
        memo=self.prefs.get('notes',{}).get(item.key)
        if memo: out.extend([('', 'plain'),('我的备注','accent'),(memo,'plain')])
        return out

    def actions(self,item):
        if self.mode=='skills': out=skills.actions(item)
        elif self.mode=='software': out=software.actions(item)
        else: out=services.actions(item)
        if self.mode=='skills':
            for root in self.prefs.get('skill_roots',[]):
                if item.path==Path(root) or item.path.is_relative_to(Path(root)):
                    out.append(cat.Action('取消扫描 '+pretty(root),'forget-root',(root,),confirm=True))
        if self.mode in ('services','software'):
            out=[a for a in out if not a.label.startswith('卸载')]
            out.extend([cat.Action('新建…','choose-new'),cat.Action('删除选中条目…','choose-delete')])
        return out+[cat.Action('编辑我的备注','note'),
                    cat.Action('取消收藏' if item.key in self.prefs.get('favorites',[]) else '加入收藏','favorite')]

    def enter(self):
        if self.view=='menu':
            action=self.menu[self.menu_index]
            if action.confirm:
                self.confirm=action
                self.detail_top=0
            else: self.execute(action)
            return
        item=self.current()
        if self.mode in REMOTE:
            self.network_action('net-open' if item else 'net-quick',item)
            return
        if not item:
            self.new_entry()
            return
        if self.mode=='ssh':
            self.connect(item.meta['host'])
        else:
            self.subject=item
            self.menu=self.actions(item)
            self.menu_index=0
            self.view='menu'
            self.detail_top=0

    def execute(self,action):
        item=self.subject
        self.confirm=None
        if action.kind=='choose-new': self.new_entry(); return
        if action.kind=='form': self.start_form(action.argv[0]); return
        if action.kind=='choose-delete': self.delete_entry(item); return
        if action.kind=='remove-managed': self.remove_entry(item); return
        if action.kind.startswith('net-'):
            self.network_action(action.kind,item if item.key else None)
            return
        if action.kind=='command':
            self.launch(item.name+' · '+action.label,'hold' if action.hold else 'command',action.argv)
        elif action.kind=='skill-archive':
            skills.archive(item)
            self.note=action.label+'完成'
        elif action.kind=='skill-delete':
            self.view='list'
            try:
                skills.move_to_trash(item)
            except (OSError,ValueError,subprocess.SubprocessError):
                self.reload()
                raise
            # A scan already in flight can still contain the removed path.
            old=self.pending.pop('skills',None)
            if old: old.cancel()
            self.rescan.discard('skills')
            self.cache['skills']=[entry for entry in self.cache.get('skills',[]) if entry.path!=item.path]
            index=self.index
            self.filter()
            self.index=min(index,max(0,len(self.rows)-1))
            self.note='已移到系统回收站 · '+item.name+'  ·  T 打开回收站'
        elif action.kind in ('login-on','login-off'):
            services.set_login(item,action.kind=='login-on')
            self.note=action.label+'完成'
        elif action.kind=='unregister':
            cat.preference('software_paths',str(item.path),False)
            self.note='已移除登记'
        elif action.kind=='forget-root':
            cat.preference('skill_roots',action.argv[0],False)
            self.note='已移除扫描位置'
        elif action.kind=='favorite':
            self.favorite(item)
        elif action.kind=='note':
            self.view='list'
            self.edit('note',self.prefs.get('notes',{}).get(item.key,''))
            return
        self.view='list'
        self.reload()

    def favorite(self,item):
        new=item.key not in cat.prefs().get('favorites',[])
        cat.preference('favorites',item.key,new)
        self.prefs=cat.prefs()
        self.filter(item.key)
        self.note='已收藏' if new else '已取消收藏'

    def edit(self,kind,value=''):
        self.field=kind
        self.original=self.queries[self.mode] if kind=='filter' else value
        self.value=self.original
        self.pos=len(self.value)
        self.note=''

    def submit(self,kind,value):
        if kind=='new-value': self.submit_new(value); return
        if kind=='filter': return
        if kind=='host': self.connect(connections.ssh_address(value).ssh_host()); return
        if kind=='sftp-address':
            item=connections.quick_sftp(value)
            self.network_action('net-open',item)
            self.scopes['sftp']=0
            self.queries['sftp']=''
            self.next_key['sftp']=item.key
            self.filter(item.key)
            return
        if kind in ('desktop-address','desktop-repair'):
            item=connections.quick_desktop(value,repair=kind=='desktop-repair')
            self.network_action('net-repair' if kind=='desktop-repair' else 'net-open',item)
            if 'profile' in item.meta:
                self.connection_changed(item)
                return
            ep=item.meta['endpoint']
            try:
                connections.remember(self.mode,ep)
                selected=next((row for row in self.cache.get(self.mode,[]) if row.meta.get('endpoint')==ep),item)
                self.connection_changed(selected)
            except (ValueError,OSError): self.note+=' · 最近记录未保存'
            return
        if kind=='bookmark-address':
            self.bookmark_endpoint=connections.ssh_address(value,directory=True)
            self.edit('bookmark-name',self.bookmark_name or self.bookmark_endpoint.label)
            return
        if kind=='bookmark-name':
            saved=connections.save_bookmark(value,self.bookmark_endpoint,self.bookmark)
            self.connection_changed(saved)
            self.note='已保存 SFTP 书签'
            return
        if kind=='note':
            cat.save_note(self.subject.key,value)
            self.prefs=cat.prefs()
            self.note='备注已保存'
            return
        if kind=='new-skill':
            path=skills.create(value)
            saved=skills.manifest_item(path,'Agents 个人',True,'Agents',writable=True,
                                       collection=skills.roots()['Agents'],protected=skills.protected_roots())
            if saved: self.connection_changed(saved)
            else: self.reload()
            try: self.launch(path.parent.name,'command',cat.editor(path).argv)
            except (ValueError,OSError,subprocess.SubprocessError) as exc: self.note='技能已创建 · '+str(exc)
            return
        else:
            if not value.strip(): raise ValueError('请输入本地路径')
            path=Path(value.strip()).expanduser().absolute()
            if not (path.is_file() or path.is_dir()): raise ValueError('请输入普通文件或目录的路径')
            if kind=='skill-root':
                found=skills.manifests(path)
                if not found and path.is_dir():
                    found=any(skills.manifests(p) for p in skills.project_collections(path,0))
                if not found: raise ValueError('该位置未找到 SKILL.md，可登记具体技能或技能集合目录')
                cat.preference('skill_roots',str(path))
                self.note='已登记技能位置'
            else:
                cat.preference('software_paths',str(path))
                self.next_key['software']='file:'+str(path)
                self.scopes['software']=0
                self.queries['software']=''
                entry=software.local_file(path,'手动登记')
                if entry:
                    entries=self.cache.setdefault('software',[])
                    match=next((i for i in entries if i.key==entry.key),None)
                    if match is None: entries.append(entry)
                    (match or entry).meta['registered']=True
                    (match or entry).personal=True
                    self.filter(entry.key)
                self.note='已登记本地软件'
        self.reload()

    def editing(self,key):
        kind=self.field
        if kind=='new-value' and key==curses.KEY_BTAB:
            self.form_values[self.form_index]=self.value
            self.form_index=max(0,self.form_index-1)
            self.edit(kind,self.form_values[self.form_index])
            return
        if kind=='bookmark-name' and key==curses.KEY_BTAB:
            self.bookmark_name=self.value
            self.edit('bookmark-address',self.bookmark_endpoint.uri)
            return
        if key=='\x1b':
            if kind=='filter': self.queries[self.mode]=self.original; self.filter()
            if kind=='new-value': self.form=None
            if self.field==kind: self.field=None
            return
        if key in ('\n','\r',curses.KEY_ENTER):
            self.field=None
            try: self.submit(kind,self.value)
            except (OSError,ValueError,subprocess.SubprocessError) as exc:
                if self.field is None: self.field=kind
                self.note=str(exc)
                return
            return
        if key in (curses.KEY_BACKSPACE,'\x7f','\b') and self.pos:
            self.value=self.value[:self.pos-1]+self.value[self.pos:]
            self.pos-=1
        elif key==curses.KEY_DC: self.value=self.value[:self.pos]+self.value[self.pos+1:]
        elif key in (curses.KEY_LEFT,'\x02'): self.pos=max(0,self.pos-1)
        elif key in (curses.KEY_RIGHT,'\x06'): self.pos=min(len(self.value),self.pos+1)
        elif key in (curses.KEY_HOME,'\x01'): self.pos=0
        elif key in (curses.KEY_END,'\x05'): self.pos=len(self.value)
        elif key=='\x15': self.value=''; self.pos=0
        elif isinstance(key,str) and key.isprintable() and len(self.value)<1200:
            self.value=self.value[:self.pos]+key+self.value[self.pos:]
            self.pos+=1
        if kind=='filter':
            self.queries[self.mode]=self.value
            self.filter()

    def put(self,y,x,text,color='plain',bold=False,cap=None):
        if not (0<=y<self.h and 0<=x<self.w-1): return
        val=clip(clean(text),min(self.w-x-1,self.w if cap is None else max(0,cap)))
        try: self.s.addstr(y,x,val,self.ink.get(color,0)|(curses.A_BOLD if bold else 0))
        except curses.error: pass

    def button(self,y,x,label,key,color='dim',bold=False):
        if x+width(label)>=self.w: return x
        self.put(y,x,label,color,bold)
        self.hits.append((y,x,x+width(label),key))
        return x+width(label)+2

    def draw(self):
        self.h,self.w=self.s.getmaxyx()
        self.s.erase()
        self.hits=[]
        if self.h<11 or self.w<31:
            self.put(0,0,'放大窗口以使用工作台','warm')
            self.s.refresh()
            return
        if self.confirm and self.confirm.kind in ('skill-delete','remove-managed'):
            self.draw_delete()
            self.s.refresh()
            return
        self.put(0,2,'kitty 工作台','accent',True)
        label = os.environ.get('KITTY_HUB_TITLE') or socket.gethostname().split('.')[0]
        right=('常驻  ·  ' if self.resident else '')+clip(clean(label), 24)+'  ·  '+time.strftime('%H:%M')
        if self.w>52: self.put(0,self.w-width(right)-3,right,'dim')
        x=2
        labels=[f'{i} {title}' for i,title in enumerate(TABS,1)]
        if sum(width(v)+2 for v in labels)+2>self.w:
            labels=[f'{i} {s}' for i,s in enumerate(('SSH','技能','软件','服务','SFTP','桌面'),1)]
        if sum(width(v)+2 for v in labels)+2>self.w:
            labels=[s if mode==self.mode else str(i) for i,(s,mode) in enumerate(zip(labels,MODES),1)]
        for i,label in enumerate(labels):
            x=self.button(2,x,label,str(i+1),'tab' if MODES[i]==self.mode else 'dim',MODES[i]==self.mode)
        self.put(3,1,'─'*(self.w-3),'dim')
        self.first=6
        self.lines=self.h-self.first-3
        self.split=max(28,min(68,self.w*48//100)) if self.w>=70 and self.view!='detail' else self.w
        if self.field=='new-value':
            title,fields=FORMS[self.form]
            self.put(4,2,title,'accent',True)
            for i,(label,hint) in enumerate(fields):
                selected=i==self.form_index
                y=self.first+2*i
                if y>=self.h-3: break
                self.put(y,2,('› ' if selected else '  ')+label,'accent' if selected else 'dim',selected)
                summary=self.value if selected else self.form_values[i]
                self.put(y,5+width(label),summary or hint,'plain' if summary else 'dim')
                self.hits.append((y,2,self.w-2,('form-index',i)))
        elif self.view=='menu':
            self.draw_menu()
        else:
            self.draw_list()
        self.put(self.h-3,1,'─'*(self.w-3),'dim')
        self.footer()
        self.s.refresh()

    def detail_lines(self,lines,dx):
        usable=max(1,self.w-dx-2)
        full=[(s,c) for value,c in lines for s in wrapped(value[:900],usable)]
        self.detail_top=min(max(self.detail_top,0),max(0,len(full)-self.lines))
        for i,(s,c) in enumerate(full[self.detail_top:self.detail_top+self.lines]):
            self.put(self.first+i,dx,s,c,c=='accent',usable)

    def draw_list(self):
        x=2
        count='载入中' if self.mode not in self.cache and self.mode in self.pending else f'{len(self.rows)} 项'
        if self.view=='list':
            x=self.button(4,x,'N 新建','n','accent',True)
            x=self.button(4,x,'D 删除','d','warm' if self.current() else 'dim')
        scope=self.scope()+' ▾'
        if x+width(scope)+2<=self.w-width(count)-4: x=self.button(4,x,scope,'c','accent')
        if self.queries[self.mode]: self.put(4,x,'/ '+self.queries[self.mode],'plain',False,self.w-x-width(count)-5)
        elif self.mode in (*REMOTE,'ssh') and self.view=='list':
            for label,key in [('A 快连','a')]+([('G 管理','g')] if self.mode in REMOTE else []):
                if x+width(label)+2>self.w-width(count)-4: break
                x=self.button(4,x,label,key,'plain')
        self.put(4,self.w-width(count)-3,count,'dim')
        if self.view!='detail':
            self.top=max(0,min(self.top,self.index,len(self.rows)-self.lines))
            self.top=max(self.top,self.index-self.lines+1)
            for i,item in enumerate(self.rows[self.top:self.top+self.lines]):
                active=self.index==self.top+i
                y=self.first+i
                if active: self.put(y,1,' '*(self.split-3),'select')
                mark='★' if item.key in self.prefs.get('favorites',[]) else '›' if active else ' '
                self.put(y,1,mark,'select' if active else 'accent')
                meta=item.status if self.mode in ('services','desktop') else item.source
                if self.split<36: meta=''
                elif width(meta)>self.split//3: meta=clip(meta,self.split//3)
                self.put(y,3,item.name,'select' if active else 'plain',active,self.split-width(meta)-6)
                if meta: self.put(y,self.split-width(meta)-2,meta,'select' if active else 'dim')
            if not self.rows:
                empty='当前范围没有匹配项'
                if self.mode not in self.cache and self.mode in self.pending: empty='正在读取本机清单…'
                elif self.mode in REMOTE and self.scope()=='全部' and not self.queries[self.mode]:
                    empty='还没有保存的桌面连接' if self.mode=='desktop' else '还没有 SFTP 连接'
                    if self.lines>1:
                        self.button(self.first+1,2,'新建连接','n','accent',True)
                    if self.lines>2:
                        self.button(self.first+2,2,'输入地址快连','a','plain')
                self.put(self.first,2,empty,'dim',False,self.split-4)
        if self.view=='detail' or self.split<self.w:
            dx=2 if self.view=='detail' else self.split+2
            if self.view!='detail':
                for y in range(self.first,self.h-3): self.put(y,self.split-1,'│','dim')
            self.detail_lines(self.details(self.current()),dx)

    def draw_menu(self):
        self.put(4,2,self.subject.name+'  /  操作','accent',True)
        self.menu_top=max(0,self.menu_index-self.lines+1)
        for i,action in enumerate(self.menu[self.menu_top:self.menu_top+self.lines]):
            selected=i+self.menu_top==self.menu_index
            self.put(self.first+i,2,('› ' if selected else '  ')+action.label,'select' if selected else 'plain',selected,self.split-4)
        if self.split<self.w:
            detail=self.details(self.subject)
            action=self.menu[self.menu_index]
            if action.kind=='command':
                detail=[(action.label,'accent'),(shlex.join(action.argv),'plain'),('', 'plain'),*detail]
            elif action.kind=='form':
                kind=action.argv[0]
                if kind in FORMS:
                    title,fields=FORMS[kind]
                    detail=[(title,'accent'),('', 'plain'),*((label+'  ·  '+hint,'plain') for label,hint in fields)]
                elif kind=='bookmark':
                    detail=[('工作台 SFTP 书签','accent'),('保存连接名称和远程目录，使用文件管理器或终端 SFTP 打开。','plain')]
                elif kind=='register':
                    detail=[('登记已有软件','accent'),('选择本机的程序、安装目录或桌面启动器。','plain')]
            self.detail_lines(detail,self.split+2)

    def draw_delete(self):
        try: curses.curs_set(0)
        except curses.error: pass
        managed=self.confirm.kind=='remove-managed'
        title=self.removal.label if managed else '删除技能'
        self.put(0,2,title+' · '+self.subject.name,'warm',True)
        self.put(1,1,'─'*(self.w-3),'dim')
        effects={'directory':'整个技能目录及其中的文件将移到系统回收站。',
                 'link':'只移走这个符号链接，链接指向的原文件保留。',
                 'manifest':'只移走 SKILL.md，同目录的其他文件保留。'}
        if managed:
            body=[('选中条目','accent'),(self.subject.name,'plain'),('','plain'),(self.removal.effect,'plain'),
                  ('','plain'),('涉及的位置或操作','accent')]
            body.extend((s if clean(s)==s else repr(s),'plain') for s in self.removal.locations)
        else:
            target=self.subject.meta['trash_target']
            path=str(target.path)
            if clean(path)!=path: path=repr(path)
            body=[('删除位置','accent'),(path,'plain'),('','plain'),(effects[target.kind],'plain')]
        lines=[(line,color) for value,color in body for line in wrapped(value,self.w-4)]
        self.lines=self.h-6
        self.detail_top=min(max(0,self.detail_top),max(0,len(lines)-self.lines))
        for y,(line,color) in enumerate(lines[self.detail_top:self.detail_top+self.lines],3):
            self.put(y,2,line,color,color=='accent')
        self.put(self.h-3,1,'─'*(self.w-3),'dim')
        hint='↑↓ 滚动查看' if len(lines)>self.lines else '按 Esc 取消' if managed else '可在系统回收站还原'
        self.put(self.h-2,2,hint,'dim')
        x=self.button(self.h-1,2,'Y 确认执行' if managed else 'Y 移到回收站','y','warm',True)
        self.button(self.h-1,x,'Esc 取消','\x1b','plain')

    def footer(self):
        row=self.h-2
        if self.confirm:
            self.put(row,2,'确认'+self.confirm.label+' · '+self.subject.name,'warm',True)
            x=self.button(row+1,2,'Y 执行','y','warm',True)
            self.button(row+1,x,'Esc 取消','\x1b','plain')
            return
        if self.field:
            label={'host':'SSH 地址','filter':'筛选','new-skill':'新技能名称','skill-root':'技能位置','register':'软件路径','note':'备注',
                   'sftp-address':'SFTP 地址','desktop-address':'桌面地址','desktop-repair':'诊断目标','bookmark-address':'书签地址 1/2',
                   'bookmark-name':'书签名 2/2'}.get(self.field)
            if self.field=='new-value':
                fields=FORMS[self.form][1]
                label=f'{self.form_index+1}/{len(fields)} '+fields[self.form_index][0]
            label+=' › '
            self.put(row,2,label,'accent',True)
            left=2+width(label)
            room=max(2,self.w-left-2)
            start=self.pos
            while start>0 and width(self.value[start-1:self.pos])<room-1: start-=1
            self.put(row,left,self.value[start:],'plain',False,room)
            hints={'host':'可粘贴 ssh -p 端口 用户@主机','new-skill':'小写英文、数字或短横线','register':'可执行文件、应用目录或 .desktop','skill-root':'SKILL.md、技能目录或技能集合'}
            hints.update({'sftp-address':'输入书签名、SSH 别名或 sftp://用户@主机:端口/目录',
                          'desktop-repair':'SSH 用户@主机，或 ssh://用户@主机:端口',
                          'bookmark-address':'书签名、SSH 别名或 sftp://用户@主机:端口/目录 · Enter 下一步',
                          'bookmark-name':'Enter 保存 · Shift+Tab 上一步',
                          'desktop-address':'用户@主机 自动连接 · ssh://用户@主机:端口 直接使用 SSH 桌面'})
            if self.field=='new-value':
                last=self.form_index+1==len(FORMS[self.form][1])
                button='↵ 确认安装' if last and self.form.startswith('install-') else '↵ 保存' if last else '↵ 下一步'
                x=self.button(row+1,2,button,'\n','accent',True)
                if self.form_index: x=self.button(row+1,x,'⇤ 上一步',curses.KEY_BTAB,'plain')
                x=self.button(row+1,x,'Esc 取消','\x1b','plain')
                if self.note:
                    if self.w-x<24: self.put(4,2,self.note,'warm',True)
                    else: self.put(row+1,x,self.note,'warm')
            else:
                if self.field=='bookmark-name': hints['bookmark-name']+=' · 连接到 '+self.bookmark_endpoint.label
                self.put(row+1,2,self.note or hints.get(self.field,'Enter 确定  ·  Esc 取消'),'warm' if self.note else 'dim')
            try: curses.curs_set(1); self.s.move(row,min(self.w-2,left+width(self.value[start:self.pos])))
            except curses.error: pass
            return
        try: curses.curs_set(0)
        except curses.error: pass
        if self.view=='menu': options=[('↵ 执行','\n'),('Esc 返回','\x1b')]
        elif self.view=='detail':
            options=[('Esc 返回','\x1b'),('↵ 连接' if self.mode in (*REMOTE,'ssh') else '↵ 操作','\n')]
        elif self.mode in REMOTE:
            options=[('↵ 连接','\n'),('O 更多','o'),('/ 筛选','/')]
            item=self.current()
            if self.mode=='desktop': options.insert(1,('H 诊断修复','h'))
            if item and (self.mode=='desktop' or item.meta.get('bookmark')):
                options.append(('E 存为配置' if self.mode=='desktop' and 'endpoint' in item.meta and not item.meta.get('bookmark') else 'E 编辑','e'))
            if self.mode=='sftp' and item and 'endpoint' in item.meta: options.append(('T 终端','t'))
            if self.mode=='desktop': options.append(('V 新建VNC','v'))
            options.extend([('★ 收藏',' '),('I 详情','i'),('R 刷新','r')])
        else:
            options=[('↵ 连接' if self.mode=='ssh' else '↵ 操作','\n'),('/ 筛选','/'),('C 范围','c'),('★ 收藏',' ')]
            if self.mode=='ssh': options.extend([('F 文件','f')])
            if self.mode=='skills':
                options.extend([('T 回收站','t'),('G 登记','g')])
            options.extend([('I 详情','i'),('R 刷新','r')])
        options.append(('Q 终端' if self.resident else 'Q 关闭','q'))
        x=2
        for i,(label,key) in enumerate(options): x=self.button(row,x,label,key,'accent' if i==0 else 'plain',not i)
        hints={'ssh':'A 输入地址快连 · F 浏览选中主机的文件','skills':'技能名称、描述、路径和备注都可以筛选','software':'C 切换到全部来源，可查看手动安装的 APT 包和 Snap','services':'运行状态和自启分别管理  ·  每 12 秒刷新',
               'sftp':'A 输入书签名或地址快连 · SSH 桌面书签也可以在这里打开',
               'desktop':'RDP / VNC 端口无响应时可选择通过 SSH 检查远端环境 · A 输入地址快连'}
        warn=' / '.join(self.errors.get(self.mode,[]))
        self.put(row+1,2,self.note or warn or hints[self.mode],'warm' if self.note or warn else 'dim')

    def move(self,n):
        if self.view=='detail': self.detail_top=max(0,self.detail_top+n)
        elif self.view=='menu':
            self.menu_index=min(len(self.menu)-1,max(0,self.menu_index+n))
            self.detail_top=0
        else:
            self.index=max(0,min(len(self.rows)-1,self.index+n))
            self.detail_top=0

    def mouse(self):
        try: _,x,y,_,event=curses.getmouse()
        except curses.error: return
        wheel=-1 if event & curses.BUTTON4_PRESSED else 1 if event & getattr(curses,'BUTTON5_PRESSED',0) else 0
        if wheel:
            if self.confirm and self.confirm.kind in ('skill-delete','remove-managed'):
                self.detail_top=max(0,self.detail_top+3*wheel)
            elif not self.confirm:
                if self.view=='detail' or x>=self.split: self.detail_top=max(0,self.detail_top+3*wheel)
                else: self.move(3*wheel)
            return
        if not event & (curses.BUTTON1_PRESSED|curses.BUTTON1_CLICKED|curses.BUTTON1_DOUBLE_CLICKED): return
        for line,a,z,key in self.hits:
            if line==y and a<=x<z:
                if self.field=='new-value' and isinstance(key,tuple) and key[0]=='form-index':
                    self.form_values[self.form_index]=self.value
                    self.form_index=key[1]
                    self.edit('new-value',self.form_values[self.form_index])
                    return
                if self.field and key not in ('\n','\x1b',curses.KEY_BTAB): return
                self.key(key)
                return
        if self.confirm or self.field or x>=self.split or self.view=='detail' or not self.first<=y<self.first+self.lines: return
        if self.view=='menu':
            idx=self.menu_top+y-self.first
            if idx<len(self.menu):
                self.menu_index=idx
                self.enter()
            return
        idx=self.top+y-self.first
        if idx<len(self.rows):
            self.index=idx
            self.detail_top=0
            stamp=(self.mode,self.rows[idx].key)
            if event & curses.BUTTON1_DOUBLE_CLICKED or (self.last_click[0]==stamp and time.monotonic()-self.last_click[1]<.42):
                self.last_click=(None,0.)
                self.enter()
            else: self.last_click=(stamp,time.monotonic())

    def key(self,key):
        if key==curses.KEY_RESIZE: return
        if key==curses.KEY_MOUSE:
            if self.h>=11 and self.w>=31: self.mouse()
            return
        if self.confirm:
            if key in ('\x1b','n','N'):
                self.confirm=self.removal=None
                self.detail_top=0
            elif self.h>=11 and self.w>=31:
                if key in ('y','Y'): self.execute(self.confirm)
                elif self.confirm.kind in ('skill-delete','remove-managed'):
                    if key in (curses.KEY_DOWN,'j'): self.detail_top+=1
                    elif key in (curses.KEY_UP,'k'): self.detail_top=max(0,self.detail_top-1)
                    elif key==curses.KEY_NPAGE: self.detail_top+=self.lines
                    elif key==curses.KEY_PPAGE: self.detail_top=max(0,self.detail_top-self.lines)
            return
        if self.field:
            self.editing(key)
            return
        if key in ('1','2','3','4','5','6'):
            self.switch(MODES[int(key)-1]); return
        if key in ('\t',curses.KEY_BTAB):
            self.switch(MODES[(MODES.index(self.mode)+(1 if key=='\t' else -1))%len(MODES)]); return
        if key in ('q','Q'):
            self.shell(); return
        if key=='\x1b':
            if self.view!='list': self.view='list'; self.detail_top=0
            elif self.queries[self.mode]: self.queries[self.mode]=''; self.filter()
            elif not self.resident: self.closed=True
        elif key in (curses.KEY_DOWN,'j'): self.move(1)
        elif key in (curses.KEY_UP,'k'): self.move(-1)
        elif key in (curses.KEY_NPAGE,curses.KEY_PPAGE): self.move(max(1,getattr(self,'lines',8)-1)*(1 if key==curses.KEY_NPAGE else -1))
        elif key==curses.KEY_HOME: self.move(-100000)
        elif key==curses.KEY_END: self.move(100000)
        elif key in ('\n','\r',curses.KEY_ENTER): self.enter()
        elif self.view=='list':
            it=self.current()
            if key in ('n','N'): self.new_entry()
            elif key in ('d','D',curses.KEY_DC): self.delete_entry(it)
            elif self.mode=='ssh' and key in ('a','A'): self.edit('host')
            elif self.mode in REMOTE and isinstance(key,str) and key.lower()=='o':
                self.connection_menu()
            elif self.mode=='desktop' and key in ('v','V'): self.start_form('vnc')
            elif self.mode=='desktop' and key in ('h','H'): self.network_action('net-repair',it)
            elif self.mode in REMOTE and isinstance(key,str) and key.lower() in ('a','e','t','g'):
                action={'a':'net-quick','e':'net-edit','t':'net-terminal','g':'net-manager'}[key.lower()]
                if action!='net-edit' or it: self.network_action(action,it)
            elif self.mode=='ssh' and key in ('f','F') and it:
                endpoint=connections.from_host(it.meta['host'])
                self.gui(connections.client_command('sftp',connections.remote_item('sftp',endpoint,'SSH 别名')),endpoint.label)
            elif key=='/': self.edit('filter')
            elif key in ('c','C'):
                self.scopes[self.mode]=(self.scopes[self.mode]+1)%len(SCOPES[self.mode])
                self.note=''; self.top=0; self.filter()
            elif key==' ' and it: self.favorite(it)
            elif key in ('i','I') and it: self.view='detail'; self.detail_top=0
            elif key in ('r','R'): sources.host_info.cache_clear(); self.note=''; self.reload()
            elif key in ('m','M') and it:
                self.subject=it
                self.edit('note',self.prefs.get('notes',{}).get(it.key,''))
            elif key in ('g','G') and self.mode=='skills': self.edit('skill-root')
            elif key in ('t','T') and self.mode=='skills':
                self.launch('系统回收站','command',['gio','open','trash:///'])

    def run(self):
        while not self.closed:
            self.updates()
            self.draw()
            try: key=self.s.get_wch()
            except curses.error: continue
            try: self.key(key)
            except (OSError,ValueError,subprocess.SubprocessError) as exc: self.note=str(exc)
        self.pool.shutdown(wait=False,cancel_futures=True)


def main():
    parser=argparse.ArgumentParser(description='kitty 工作台')
    parser.add_argument('page',nargs='?',choices=MODES)
    parser.add_argument('--resident',action='store_true')
    args=parser.parse_args()
    locale.setlocale(locale.LC_ALL,'')
    if args.resident: signal.signal(signal.SIGINT,signal.SIG_IGN)
    prior=cat.prefs().get('last_page') if args.resident else None
    page=args.page or (prior if prior in MODES else 'skills')
    try: curses.wrapper(lambda screen: Hub(screen,page,args.resident).run())
    except KeyboardInterrupt: pass


if __name__=='__main__':
    main()
