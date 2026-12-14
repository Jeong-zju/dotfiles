"""Connection inventory and native client commands for the kitty workbench."""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from ipaddress import IPv6Address
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4
from xml.etree import ElementTree
from contextlib import contextmanager
import fcntl

import catalog as cat
import sources


@dataclass(frozen=True)
class Endpoint:
    scheme: str
    host: str
    user: str = ''
    port: int | None = None
    path: str = ''

    @property
    def server(self):
        host = '[' + self.host + ']' if ':' in self.host else self.host
        return host + (f':{self.port}' if self.port else '')

    @property
    def uri(self):
        authority = self.server.replace('%', '%25')
        return self.scheme+'://'+(quote(self.user, safe='')+'@' if self.user else '')+authority+quote(self.path, safe='/')

    @property
    def label(self):
        return (self.user+'@' if self.user else '')+self.server+self.path

    def ssh_host(self):
        return sources.Host((self.user+'@' if self.user else '')+self.host,self.port)

    def terminal_command(self):
        host = '['+self.host+']' if ':' in self.host else self.host
        target = (self.user+'@' if self.user else '')+host
        if self.path:
            # A trailing slash requests a directory even if a same-named file exists.
            target += ':'+self.path.rstrip('/')+'/'
        return ['sftp', *(['-P',str(self.port)] if self.port else []), '--', target]


def text_field(value):
    return isinstance(value,str) and all(c.isprintable() for c in value)


def from_host(host):
    user, _, name = host.target.rpartition('@')
    if not re.fullmatch(r'[\w.:%-]+',name): raise ValueError('SSH 主机名格式无效')
    return parse_address(Endpoint('sftp',name,user,host.port).uri,'sftp')


def parse_address(raw, page, *, default_scheme=None):
    if not isinstance(raw,str): raise ValueError('连接地址格式无效')
    raw = raw.strip()
    if not raw or not text_field(raw):
        raise ValueError('请输入有效的连接地址')
    if re.match(r'^ssh\s',raw):
        host=from_host(sources.parse_host(raw))
        return host if page=='sftp' else Endpoint('ssh',host.host,host.user,host.port)
    default = default_scheme or ('sftp' if page=='sftp' else 'rdp')
    try:
        if not re.match(r'^\w[\w+.-]*://',raw):
            authority, slash, path = raw.partition('/')
            if page=='sftp' and slash and authority.endswith(':') and (authority.count(':')==1 or authority.endswith(']:')):
                authority=authority[:-1]  # OpenSSH host:/directory syntax.
            prefix, at, host = authority.rpartition('@')
            if host.count(':')>1 and not host.startswith('['):
                host = '['+str(IPv6Address(host))+']'
            raw = default+'://'+prefix+at+host+(slash+quote(path,safe='/') if slash else '')
        u = urlsplit(raw)
        scheme = u.scheme.lower()
        if page=='sftp' and scheme=='ssh': scheme='sftp'
        if scheme not in (('sftp',) if page=='sftp' else ('rdp','vnc','ssh')):
            raise ValueError('请选择 SFTP' if page=='sftp' else '桌面地址支持 rdp://、vnc:// 和 ssh://')
        if u.password is not None or u.query or u.fragment:
            raise ValueError('请只填写主机、用户名和端口，密码在客户端输入')
        host = unquote(u.hostname or '',errors='strict')
        user = unquote(u.username or '',errors='strict')
        port = u.port
        path = unquote(u.path,errors='strict')
        authority = u.netloc.rsplit('@',1)[-1]
        if not host or authority.endswith(':') or port==0 or host.startswith('-'):
            raise ValueError('请检查主机和端口（1–65535）')
        if ':' in host:
            IPv6Address(host)
            if not re.fullmatch(r'\[[^\]]+\](?::[0-9]+)?',authority):
                raise ValueError('IPv6 地址使用 [地址]:端口')
        elif not re.fullmatch(r'[\w.-]+',host) or not re.fullmatch(r'[^:\[\]]+(?::[0-9]+)?',authority):
            raise ValueError('主机格式无效')
        if (u.username is not None and not user) or not re.fullmatch(r'[\w.@\\+ -]*',user):
            raise ValueError('用户名格式无效')
        if not text_field(path) or (page=='desktop' and path not in ('','/')):
            raise ValueError('请检查远程目录' if page=='sftp' else '桌面地址只需填写主机和端口')
    except (UnicodeError,ValueError) as exc:
        if isinstance(exc,UnicodeError) or not any(ord(c)>127 for c in str(exc)):
            raise ValueError('地址无效，请检查主机、IPv6 方括号和端口（1–65535）') from exc
        raise
    return Endpoint(scheme,host,user,port,path if page=='sftp' else '')


def remote_item(page,endpoint,source,*,key=None,name=None,bookmark=None):
    client='OpenSSH · Remmina' if endpoint.scheme=='ssh' else '文件管理器 · OpenSSH' if page=='sftp' else 'Remmina'
    record=cat.Item(key or page+':'+endpoint.uri,name or endpoint.label,source,
                    status=endpoint.scheme.upper(),
                    fields=(('协议',endpoint.scheme.upper()),('服务器',endpoint.server),('用户名',endpoint.user),
                            ('远程目录',endpoint.path),('客户端',client)),
                    meta={'endpoint':endpoint,'protocol':endpoint.scheme.upper(),'bookmark':bookmark})
    return record


def save_settings(state):
    cat.write_atomic(cat.state_dir()/'catalog.json',json.dumps(state,ensure_ascii=False,indent=2)+'\n')


def records(state,key):
    rows=state.get(key,[])
    if not isinstance(rows,list): raise ValueError('连接清单格式无效 · '+key)
    return rows


def save_bookmark(name,endpoint,previous=None):
    if endpoint.scheme not in ('sftp','ssh'): raise ValueError('该协议不使用工作台书签')
    page='desktop' if endpoint.scheme=='ssh' else 'sftp'
    name=name.strip() or endpoint.label
    if not text_field(name) or len(name)>200: raise ValueError('书签名须为 1–200 个可见字符')
    with cat.locked():
        state=cat.prefs(strict=True)
        rows=records(state,page+'_bookmarks')
        state[page+'_bookmarks']=rows
        if previous is not None and previous not in rows: raise ValueError('这条书签已变更，请刷新后重试')
        record={'id':previous['id'] if previous else uuid4().hex,'name':name,'uri':endpoint.uri}
        if any(r!=previous and isinstance(r,dict) and r.get('uri')==endpoint.uri and r.get('name')==name for r in rows):
            raise ValueError('同名同地址的书签已存在')
        if previous is None: rows.append(record)
        else:
            upgrade_sftp_history(state)
            rows[rows.index(previous)]=record
        save_settings(state)
    return remote_item(page,endpoint,'SSH 桌面' if page=='desktop' else '工作台书签',key=page+':bookmark:'+record['id'],name=name,bookmark=record)


def remove_entry(page,item):
    with cat.locked():
        state=cat.prefs(strict=True)
        shared=item.meta.get('desktop_bookmark')
        bookmark=shared or item.meta.get('bookmark')
        if bookmark:
            rows=records(state,('desktop' if shared else page)+'_bookmarks')
            if bookmark not in rows: raise ValueError('书签已变更，请刷新')
            upgrade_sftp_history(state)
            rows.remove(bookmark)
        elif item.source=='最近打开':
            key=page+'_recent'
            if page=='sftp': upgrade_sftp_history(state)
            if item.meta['endpoint'].uri not in records(state,key): raise ValueError('最近记录已变更，请刷新')
            state[key]=[v for v in records(state,key) if v!=item.meta['endpoint'].uri]
        else: raise ValueError('请在原客户端管理此连接')
        save_settings(state)


def remember(page,endpoint):
    key=page+'_recent'
    with cat.locked():
        state=cat.prefs(strict=True)
        if page=='sftp': upgrade_sftp_history(state)
        history=records(state,key)
        state[key]=[endpoint.uri]+[v for v in history if v!=endpoint.uri][:17]
        save_settings(state)


def version(path):
    info=path.stat()
    return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)


def site_store():
    path=cat.config_dir()/'filezilla/sitemanager.xml'
    legacy=Path.home()/'.filezilla/sitemanager.xml'
    return legacy if not path.exists() and legacy.is_file() else path


def filezilla_sites():
    path=site_store()
    if not path.is_file(): return []
    return read_sites(path,version(path))


@lru_cache(maxsize=2)
def read_sites(path,stamp):
    servers=ElementTree.parse(path).find('Servers')
    items=[]
    def walk(node,folders):
        for entry in node:
            if entry.tag=='Folder':
                title=(entry.findtext('Name') or entry.text or '').strip()
                if title: walk(entry,[*folders,title])
            elif entry.tag=='Server' and entry.findtext('Protocol')=='1':
                host=(entry.findtext('Host') or '').strip()
                name=(entry.findtext('Name') or (entry[-1].tail if len(entry) else '') or host).strip()
                if not name: continue
                parts=[*folders,name]
                site='0/'+ '/'.join(p.replace('\\','\\\\').replace('/','\\/') for p in parts)
                # The native client reads authentication details from its own site store.
                items.append(cat.Item('sftp:fz:'+site,name,'FileZilla',status='SFTP',
                                      fields=(('服务器',host),('端口',entry.findtext('Port') or '22'),
                                              ('站点分组',' / '.join(folders)),('客户端','FileZilla · 双栏传输队列')),
                                      meta={'site':site,'protocol':'SFTP','site_parts':tuple(parts),'store':path,'version':stamp}))
    if servers is not None: walk(servers,[])
    return items


@contextmanager
def site_writer():
    from lxml import etree
    path=site_store().resolve()
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    # FileZilla locks byte 3 while the site editor is open and byte 2 during store I/O.
    with cat.locked(), (site_store().parent/'lockfile').open('a+b') as lock:
        try: fcntl.lockf(lock,fcntl.LOCK_EX|fcntl.LOCK_NB,2,2)
        except BlockingIOError as exc: raise ValueError('FileZilla 正在编辑站点，请保存并关闭站点管理器后重试') from exc
        initial=version(path) if path.exists() else None
        parser=etree.XMLParser(resolve_entities=False,no_network=True,strip_cdata=False)
        try:
            tree=etree.parse(str(path),parser) if initial else etree.ElementTree(etree.Element('FileZilla3'))
        except etree.XMLSyntaxError as exc: raise ValueError('FileZilla 站点文件格式无效') from exc
        root=tree.getroot()
        if root.tag!='FileZilla3': raise ValueError('无法识别 FileZilla 站点文件')
        group=root.find('Servers')
        if group is None: group=etree.SubElement(root,'Servers')
        yield group
        if initial!=(version(path) if path.exists() else None): raise ValueError('站点文件已被修改，请刷新后重试')
        data=etree.tostring(tree,encoding='UTF-8',xml_declaration=True)
        cat.write_bytes(path,data,0o600,new=initial is None)
    read_sites.cache_clear()


def site_name(node):
    if node.tag=='Folder': return (node.findtext('Name') or node.text or '').strip()
    return (node.findtext('Name') or (node[-1].tail if len(node) else '') or node.findtext('Host') or '').strip()


def filezilla_auth(settings):
    identities=settings.get('identityfile',[])
    if len(identities)!=1 or identities[0]=='none': return {'Logontype':'2'}
    key=Path(identities[0]).expanduser()
    if not key.is_absolute() or not key.is_file(): return {'Logontype':'2'}
    inspector=shutil.which('fzputtygen')
    if inspector:
        # Ask FileZilla's own key reader about compatibility. No key material is exported.
        if not text_field(str(key)): raise ValueError('FileZilla 不支持此密钥路径')
        reply=subprocess.run([inspector],input='file '+str(key)+'\nencrypted\n',capture_output=True,text=True,timeout=4)
        if '0ok' not in reply.stdout.splitlines():
            if os.environ.get('SSH_AUTH_SOCK') and shutil.which('ssh-add') and shutil.which('ssh-keygen'):
                opts=dict(stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=3)
                public=Path(str(key)+'.pub')
                fingerprint=subprocess.run(['ssh-keygen','-lf',str(public if public.is_file() else key)],**opts).stdout.split()
                loaded=subprocess.run(['ssh-add','-l'],**opts).stdout.split()
                if len(fingerprint)>1 and fingerprint[1] in loaded: return {'Logontype':'3'}
            raise ValueError('FileZilla 需要先在站点管理器导入此密钥。使用工作台 SFTP 书签可直接沿用 OpenSSH 密钥。')
    return {'Logontype':'5','Keyfile':str(key)}


def add_site(name,endpoint):
    from lxml import etree
    name=name.strip()
    if not name or not text_field(name) or '"' in name or len(name)>200: raise ValueError('请输入不含双引号的站点名（最多 200 字）')
    settings=sources.ssh_settings(endpoint.ssh_host())
    if any(settings.get(k,'none')!='none' for k in ('proxyjump','proxycommand')):
        raise ValueError('这个地址通过 SSH 跳板或代理连接。请新建「工作台 SFTP 书签」，它会沿用这条 SSH 线路。')
    if any(v!='none' for v in settings.get('certificatefile',[])):
        raise ValueError('此地址使用 OpenSSH 用户证书，请新建「工作台 SFTP 书签」以沿用该证书。')
    # FileZilla uses its own SSH client. Store the public destination, not an OpenSSH alias.
    address=parse_address(Endpoint('sftp',settings['hostname'],settings['user'],int(settings['port']),endpoint.path).uri,'sftp')
    auth=filezilla_auth(settings)
    with site_writer() as group:
        if any(site_name(c).casefold()==name.casefold() for c in group if c.tag in ('Server','Folder')):
            raise ValueError('同名 FileZilla 站点或目录已存在')
        node=etree.SubElement(group,'Server')
        values={'Host':address.host,'Port':str(address.port),'Protocol':'1','Type':'0',
                'User':address.user,'Name':name,**auth}
        if endpoint.path:
            parts=[s for s in endpoint.path.split('/') if s]
            values['RemoteDir']='1 0'+''.join(' '+str(len(s))+' '+s for s in parts)
        for key,value in values.items(): etree.SubElement(node,key).text=value
    return next(i for i in filezilla_sites() if i.meta['site_parts']==(name,))


def delete_site(item,expected):
    with site_writer() as group:
        path=item.meta['store']
        if site_store()!=path or version(path)!=expected: raise ValueError('FileZilla 站点已变更，请重新选择')
        parts=item.meta['site_parts']
        for i,name in enumerate(parts):
            tag='Server' if i==len(parts)-1 else 'Folder'
            matches=[child for child in group if child.tag==tag and site_name(child)==name]
            if len(matches)!=1: raise ValueError('站点已移动或名称重复，请在 FileZilla 中核对')
            parent,group=group,matches[0]
        if group.findtext('Protocol')!='1': raise ValueError('此站点协议已变更')
        parent.remove(group)


def native_values(path,group,keys):
    from gi.repository import GLib
    cfg=GLib.KeyFile()
    try:
        cfg.load_from_file(str(path),GLib.KeyFileFlags.NONE)
        available=set(cfg.get_keys(group)[0]) if cfg.has_group(group) else set()
        return [cfg.get_string(group,k) if k in available else '' for k in keys]
    except GLib.Error as exc:
        raise ValueError('无法读取 Remmina 配置') from exc


@lru_cache(maxsize=4)
def configured_profile_dir(pref,stamp):
    return native_values(pref,'remmina_pref',['datadir_path'])[0].strip()


def desktop_dirs():
    data=Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')
    locations=[data/'remmina',Path.home()/'.remmina']
    warnings=[]
    pref=cat.config_dir()/'remmina/remmina.pref'
    if pref.is_file():
        try:
            custom=configured_profile_dir(pref,version(pref))
            if custom and Path(custom).expanduser().is_absolute(): locations.insert(0,Path(custom).expanduser())
        except (OSError,ValueError): warnings.append('无法读取 Remmina 配置目录设置')
    return list(dict.fromkeys(locations)),warnings


@lru_cache(maxsize=512)
def profile_summary(path,stamp):
    protocol,name,server,group=native_values(path,'remmina',['protocol','name','server','group'])
    if any(c in server for c in '@?#'): server='见 Remmina 配置'
    return protocol.upper(),name or path.stem,server,group


def save_desktop_profile(endpoint, *, temporary=False, name=None):
    from gi.repository import GLib
    if endpoint.scheme not in ('rdp','vnc'): raise ValueError('该连接由 SSH 桌面书签管理')
    profile=GLib.KeyFile()
    if temporary:
        # Remmina's URI parser uses '%' as a name separator, even in an encoded domain login.
        # Its native profile format also carries IPv6 scope IDs and username/domain separately.
        runtime=Path(os.environ.get('XDG_RUNTIME_DIR') or '/run/user/'+str(os.getuid()))
        if not runtime.is_dir(): runtime=Path(GLib.get_user_runtime_dir())
        folder=runtime/'kitty-hub/quick-desktops'
        token=sha256(endpoint.uri.encode()).hexdigest()
        profile.set_integer('remmina','disablepasswordstoring',1)
    else:
        if name is not None and (not name.strip() or len(name)>200 or not text_field(name)):
            raise ValueError('请输入 1–200 字的连接名称')
        folders,warnings=desktop_dirs()
        if warnings: raise ValueError(warnings[0])
        folder=folders[0]
        token=uuid4().hex
    user=endpoint.user
    if endpoint.scheme=='rdp' and '\\' in user:
        domain,user=user.split('\\',1)
        profile.set_string('remmina','domain',domain)
    for key,value in (('name',name.strip() if name is not None else endpoint.label),('protocol',endpoint.scheme.upper()),('server',endpoint.server),('username',user)):
        if value: profile.set_string('remmina',key,value)
    path=folder/('kitty-'+token+'.remmina')
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with cat.locked():
        if name is not None and any(row.name.casefold()==name.strip().casefold() and row.status==endpoint.scheme.upper()
                                    for row in desktop_profiles()[0]):
            raise ValueError('已有同名的 '+endpoint.scheme.upper()+' 配置')
        cat.write_atomic(path,profile.to_data()[0],new=not temporary)
    return path


def desktop_item(path):
    real=path.resolve(strict=True)
    protocol,name,server,group=profile_summary(real,version(real))
    if protocol not in ('RDP','VNC'): return None
    return cat.Item('desktop:profile:'+str(real),name,'Remmina',path=path,status=protocol,
                    fields=(('协议',protocol),('服务器',server),('分组',group),('客户端','Remmina')),
                    meta={'profile':path,'protocol':protocol,'entry_id':cat.file_id(path)})


def desktop_profiles():
    locations,warnings=desktop_dirs()
    items=[]; seen=set()
    for folder in locations:
        for path in sorted(folder.glob('*.remmina')):
            try:
                real=path.resolve(strict=True)
                if real in seen or not real.is_file(): continue
                item=desktop_item(path)
                if item is None: continue
                seen.add(real)
                items.append(item)
            except (OSError,ValueError,RuntimeError):
                warnings.append('无法读取桌面配置 · '+path.name)
    return items,warnings


def bookmark_items(state,page,warnings,*,share_desktop=False):
    owner='desktop' if share_desktop else page
    items=[]
    try: bookmarks=records(state,owner+'_bookmarks')
    except ValueError as exc: bookmarks=[]; warnings.append(str(exc))
    for row in bookmarks:
        try:
            if not isinstance(row['id'],str) or not text_field(row['name']) or not row['name']: raise ValueError
            ep=parse_address(row['uri'],owner)
            if ep.scheme!=('ssh' if owner=='desktop' else 'sftp'): raise ValueError
            if share_desktop:
                address=Endpoint('sftp',ep.host,ep.user,ep.port)
                item=remote_item('sftp',address,'SSH 桌面书签',key='sftp:desktop:'+row['id'],name=row['name'])
                item.meta['desktop_bookmark']=row
            else:
                item=remote_item(page,ep,'SSH 桌面' if page=='desktop' else '工作台书签',
                                 key=page+':bookmark:'+row['id'],name=row['name'],bookmark=row)
            items.append(item)
        except (ValueError,TypeError,KeyError,AttributeError): warnings.append('有一条连接书签格式无效')
    return items


def sftp_sources(state,warnings):
    items=bookmark_items(state,'sftp',warnings)
    items.extend(bookmark_items(state,'sftp',warnings,share_desktop=True))
    try: items.extend(filezilla_sites())
    except (ElementTree.ParseError,OSError,ValueError): warnings.append('无法读取 FileZilla 站点管理器')
    for host,source in sources.all_hosts():
        try: ep=from_host(host)
        except ValueError:
            warnings.append('有一条 SSH 主机地址格式无效')
            continue
        row=remote_item('sftp',ep,'SSH 别名' if source=='配置别名' else 'SSH 最近',key='sftp:ssh:'+ep.uri)
        row.meta['host']=host
        items.append(row)
    return items


def named_sftp(name,items):
    matches=[i for i in items if i.source not in ('最近打开','SSH 最近') and i.name.casefold()==name.casefold()]
    destinations={i.meta.get('endpoint') or i.key for i in matches}
    if len(destinations)>1:
        # An SSH alias and a bookmark may spell the very same route differently.
        routes=[]
        for ep in destinations:
            if not isinstance(ep,Endpoint): break  # Native FileZilla sites have their own credentials.
            try: routes.append((ep.path,sources.ssh_settings(ep.ssh_host())))
            except (OSError,ValueError): break
        if len(routes)!=len(destinations) or any(r!=routes[0] for r in routes):
            raise ValueError('多个连接同名，请从列表选择具体条目，或输入含实际主机名的完整地址。')
    return matches[0] if matches else None


def quick_sftp(value,*,named_only=False):
    value=value.strip()
    items=sftp_sources(cat.prefs(),[])
    command=bool(re.match(r'^ssh\s',value))
    literal=bool(re.match(r'^\w[\w+.-]*://',value)) or (command and 'ssh://' in value)
    match=None
    if not literal and not command:
        match=named_sftp(value,items)
        if match: return match
        # Display names may contain spaces that do not belong in a URI hostname.
        parts=re.fullmatch(r'(?:[^@:/]+@)?(?P<name>[^@:/]+)(?::[0-9]*)?(?:/.*)?',value)
        if parts:
            match=named_sftp(parts['name'],items)
            if match: value=value[:parts.start('name')]+'bookmark'+value[parts.end('name'):]
    if named_only and not match: return None
    ep=parse_address(value,'sftp')
    if not literal:
        if command: match=named_sftp(ep.host,items)
        if match:
            ref=match.meta.get('endpoint')
            if not ref: raise ValueError('请按名称打开 FileZilla 站点，或输入包含主机和目录的完整 SFTP 地址。')
            ep=Endpoint('sftp',ref.host,ep.user or ref.user,ep.port or ref.port,ep.path or ref.path)
    return next((i for i in items if i.meta.get('endpoint')==ep),None) or remote_item('sftp',ep,'最近打开')


def ssh_address(value,*,directory=False,named_only=False):
    """Resolve a workbench address for a new connection or an OpenSSH action."""
    item=quick_sftp(value,named_only=named_only)
    if item is None: return None
    if 'endpoint' not in item.meta:
        raise ValueError('该名称属于 FileZilla 原生站点。可在 SFTP 列表直接打开，或在这里填写实际 SSH 地址。')
    ep=item.meta['endpoint']
    if directory: return ep
    named=item.source not in ('最近打开','SSH 最近') and item.name.casefold()==value.strip().casefold()
    if ep.path not in ('','/') and not named:
        raise ValueError('SSH 地址只需填写用户、主机和端口，远程目录可存为 SFTP 书签。')
    return Endpoint('ssh',ep.host,ep.user,ep.port)


def quick_desktop(value,*,repair=False):
    value=value.strip()
    if '://' not in value and not re.match(r'^ssh\s',value):
        rows,_=inventory('desktop')
        matches=[i for i in rows if i.source!='最近打开' and i.name.casefold()==value.casefold()]
        if len(matches)>1: raise ValueError('多个桌面连接同名，请从列表中选择具体条目。')
        if matches: return matches[0]
        # A saved SSH destination supplies its SSH port, independent of RDP and VNC ports.
        ssh=ssh_address(value,named_only=not repair)
        if ssh: return remote_item('desktop',ssh,'最近打开')
    ep=parse_address(value,'desktop',default_scheme='ssh' if repair else None)
    if ep.scheme=='ssh': ep=ssh_address(value)
    return remote_item('desktop',ep,'最近打开')


def canonical_sftp_history(history,items):
    # Older versions recorded a typed bookmark name as a URI even when mounting failed.
    result=[]
    for raw in history:
        try:
            ep=parse_address(raw,'sftp')
            if not (ep.user or ep.port or ep.path):
                match=named_sftp(ep.host,items)
                if match and 'endpoint' in match.meta: raw=match.meta['endpoint'].uri
        except (ValueError,TypeError,AttributeError): pass
        if raw not in result: result.append(raw)
    return result


def upgrade_sftp_history(state):
    # New entries include successful literal URIs as well as resolved bookmark names.
    # Reinterpreting those against future bookmarks could change their destination.
    history=state.get('sftp_recent',[])
    if state.get('sftp_recent_version')!=2 and isinstance(history,list):
        if history: state['sftp_recent']=canonical_sftp_history(history,sftp_sources(state,[]))
        state['sftp_recent_version']=2


def inventory(page):
    state=cat.prefs()
    warnings=[]
    if page=='sftp': items=sftp_sources(state,warnings)
    else:
        items,warnings=desktop_profiles()
        items.extend(bookmark_items(state,'desktop',warnings))
    seen={i.meta['endpoint'].uri for i in items if 'endpoint' in i.meta}
    try: recent=records(state,page+'_recent')
    except ValueError as exc: recent=[]; warnings.append(str(exc))
    if page=='sftp' and state.get('sftp_recent_version')!=2: recent=canonical_sftp_history(recent,items)
    for raw in recent:
        try: ep=parse_address(raw,page)
        except (ValueError,TypeError,AttributeError): continue
        if ep.uri not in seen:
            seen.add(ep.uri)
            items.append(remote_item(page,ep,'最近打开'))
    return items,list(dict.fromkeys(warnings))


def client_command(page,item):
    if 'site' in item.meta:
        if '"' in item.meta['site']: raise ValueError('此站点名含双引号，请按 G 在 FileZilla 中打开')
        return ['filezilla','--site',item.meta['site']]
    if 'profile' in item.meta:
        if not item.path.is_file(): raise ValueError('桌面配置已移动，请按 R 刷新')
        return ['remmina','--connect',str(item.path)]
    endpoint=item.meta['endpoint']
    if page=='desktop' and endpoint.scheme=='ssh': return desktop_command(item)
    if page=='desktop': return ['remmina','--connect',str(save_desktop_profile(endpoint,temporary=True))]
    return ['nautilus','--new-window',endpoint.uri]


def desktop_command(item, *, repair=False):
    args=['/usr/bin/python3',str(Path(__file__).with_name('desktop_access.py'))]
    if repair: args.append('--repair')
    if 'profile' in item.meta:
        if not item.path.is_file(): raise ValueError('桌面配置已移动，请刷新')
        return [*args,'--profile',str(item.path)]
    return [*args,'--address',item.meta['endpoint'].uri]
