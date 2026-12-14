"""SSH destinations for the local workbench."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
import fcntl
import glob
import json
import os
import re
import shlex
import subprocess
import stat

import catalog


@dataclass(frozen=True)
class Host:
    target: str
    port: int | None = None

    def command(self):
        return ['ssh', *(['-p', str(self.port)] if self.port else []), '--', self.target]

    @property
    def label(self):
        return self.target + (f'  ·  {self.port}' if self.port else '')


def parse_host(raw):
    raw = raw.strip()
    if not raw:
        raise ValueError('请输入主机别名或 user@host')
    words = shlex.split(raw)
    if words and words[0] == 'ssh':
        words = words[1:]
    target = None
    port = None
    while words:
        word = words.pop(0)
        if word == '-p' or (word.startswith('-p') and word[2:].isdigit()):
            number = words.pop(0) if word == '-p' and words else word[2:]
            if port is not None or not number.isascii() or not number.isdigit():
                raise ValueError('端口应为 1–65535 的数字')
            port = int(number)
        elif not word.startswith('-') and target is None:
            target = word
        else:
            raise ValueError('支持主机别名、user@host 和 ssh -p 端口 user@host')
    if not target:
        raise ValueError('缺少主机地址')
    if target.startswith('ssh://'):
        u = urlsplit(target)
        if not u.hostname or u.password is not None or u.path not in ('', '/') or u.query or u.fragment or (port and u.port):
            raise ValueError('请输入 ssh://user@host:port')
        port = u.port if u.port is not None else port
        target = (u.username+'@' if u.username else '') + u.hostname
    user, sep, name = target.rpartition('@')
    if sep and (not user or not re.fullmatch(r'[\w.\\+-]+', user)):
        raise ValueError('用户名格式无效')
    if name.startswith('['):
        m = re.fullmatch(r'\[([^\]]+)\](?::(\d+))?', name)
        if not m:
            raise ValueError('IPv6 地址可写为 [地址]:端口')
        name, suffix = m.groups()
    elif name.count(':') == 1:
        name, suffix = name.split(':')
        if not suffix.isascii() or not suffix.isdigit():
            raise ValueError('端口应为数字')
    else:
        suffix = None
    if suffix is not None:
        if port is not None:
            raise ValueError('端口重复')
        port = int(suffix)
    if not name or name.startswith('-') or not re.fullmatch(r'[\w.:%-]+', name):
        raise ValueError('主机地址格式无效')
    if port is not None and not 1 <= port <= 65535:
        raise ValueError('端口范围为 1–65535')
    return Host((user+'@' if sep else '')+name, port)


DIRECTIVE=re.compile(r'^(\s*)(host|match|include)(?:\s*=\s*|\s+)(.*)',re.I)
HOST_TOKEN=re.compile(r"""(?:\\.|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s#"'\\])+""")


def config_files():
    base = Path.home()/'.ssh'
    seen=set()
    def visit(path):
        try:
            path = path.resolve(strict=True)
            if path in seen or len(seen) >= 80:
                return
            seen.add(path)
            text = path.read_bytes().decode('utf8','surrogateescape')
        except (OSError, RuntimeError):
            return
        yield path,text
        for line in text.splitlines():
            m=DIRECTIVE.match(line)
            if not m or m[2].lower()!='include': continue
            try: patterns=shlex.split(m[3],comments=True)
            except ValueError: continue
            for pattern in patterns:
                for p in sorted(glob.glob(str(base/Path(pattern).expanduser()))):
                    yield from visit(Path(p))
    yield from visit(base/'config')


def configured_hosts():
    names={}
    for _,text in config_files():
        for line in text.splitlines():
            m=DIRECTIVE.match(line)
            if not m or m[2].lower()!='host': continue
            try: values=shlex.split(m[3],comments=True)
            except ValueError: continue
            for alias in values:
                if not alias.startswith(('-', '!')) and not any(c in alias for c in '*?[]'):
                    names.setdefault(alias.casefold(),Host(alias))
    return list(names.values())


def ssh_settings(host):
    """Ask OpenSSH to apply the user's Include, Host and Match rules."""
    cmd=host.command()
    try:
        proc=subprocess.run([cmd[0],'-G',*cmd[1:]],stdin=subprocess.DEVNULL,capture_output=True,
                            text=True,errors='replace',timeout=5)
    except subprocess.TimeoutExpired as exc: raise ValueError('读取 OpenSSH 配置超时') from exc
    result={}
    for line in proc.stdout.splitlines():
        key,_,value=line.partition(' ')
        if not key or key=='host': continue
        if key in ('identityfile','certificatefile') or key in result:
            prior=result.get(key,[])
            result[key]=[*prior,value] if isinstance(prior,list) else [prior,value]
        else: result[key]=value
    if proc.returncode or not all(result.get(key) for key in ('hostname','user','port')):
        raise ValueError('OpenSSH 无法读取此目标的配置，可用 ssh -G 检查配置文件。')
    return result


def share_host_rules(text,source,alias):
    lines=[]
    for line in text.splitlines(keepends=True):
        match=DIRECTIVE.match(line)
        if match and match[2].casefold()=='host':
            names=shlex.split(match[3],comments=True)
            if any(n.casefold()==source.casefold() for n in names):
                start=match.start(3)
                line=line[:start]+alias+' '+line[start:]
        lines.append(line)
    return ''.join(lines)


def add_alias(alias,endpoint):
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9._-]{0,127}',alias):
        raise ValueError('别名使用字母、数字、点、短横线或下划线')
    if endpoint.path not in ('','/'): raise ValueError('SSH 地址不含目录，目录可保存为 SFTP 书签')
    main=Path.home()/'.ssh/config'
    with catalog.locked():
        configured={h.target.casefold() for h in configured_hosts()}
        if alias.casefold() in configured:
            raise ValueError('同名 SSH 别名已存在')
        main.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        path=main.resolve(strict=main.is_symlink())
        old=path.read_bytes() if path.exists() else b''
        stamp=catalog.file_id(path) if path.exists() else None
        if stamp and path.stat().st_uid!=os.getuid(): raise ValueError('SSH 配置由其他用户管理')
        # HostName is not an alias reference. OpenSSH matches rules against the name on its command line.
        # Give a second name the original Host rules as well as the real destination.
        inherit=endpoint.host.casefold() in configured
        expected=ssh_settings(endpoint.ssh_host()) if inherit else None
        hostname=expected['hostname'] if inherit else endpoint.host
        if not re.fullmatch(r'[\w.:%-]+',hostname) or hostname.startswith('-'): raise ValueError('SSH 主机名格式无效')
        lines=['Host '+alias,'    HostName '+hostname.replace('%','%%')]
        if endpoint.user:
            user=endpoint.user.replace('\\','\\\\').replace('"','\\"')
            lines.append('    User "'+user+'"')
        if endpoint.port: lines.append('    Port '+str(endpoint.port))
        first=next((l.strip() for l in old.splitlines() if l.strip() and not l.lstrip().startswith(b'#')),b'')
        if first and not re.match(rb'(?i)(host|match)(?:\s|=)',first): lines.extend(['','Host *'])
        changes={}
        if inherit:
            for file,original in config_files():
                updated=share_host_rules(original,endpoint.host,alias)
                if updated==original: continue
                if file.stat().st_uid!=os.getuid(): raise ValueError('原 SSH 别名由其他用户管理，可保存为工作台 SFTP 书签。')
                changes[file]=(catalog.file_id(file),original.encode('utf8','surrogateescape'),updated.encode('utf8','surrogateescape'))
        header=('\n'.join(lines)+'\n\n').encode()
        body=changes.get(path,(None,None,old))[2]
        changes[path]=(stamp,old,header+body)
        done=[]
        try:
            for file,(identity,previous,content) in changes.items():
                if identity and (catalog.file_id(file)!=identity or file.read_bytes()!=previous): raise ValueError('SSH 配置已变更，请重试')
                catalog.write_bytes(file,content,stat.S_IMODE(identity[2]) if identity else 0o600,new=identity is None)
                done.append(file)
            if inherit and ssh_settings(Host(alias))!=expected:
                raise ValueError('原 SSH 配置含有与名称绑定的规则。可将原别名保存为工作台 SFTP 书签来沿用这些设置。')
        except BaseException:
            for file in reversed(done):
                identity,previous,content=changes[file]
                if file.read_bytes()!=content: continue
                if identity: catalog.write_bytes(file,previous,stat.S_IMODE(identity[2]))
                else: file.unlink()
            raise
    host_info.cache_clear()
    return Host(alias)


def without_alias(text,alias):
    out=[]; skip=False
    for line in text.splitlines(keepends=True):
        m=DIRECTIVE.match(line)
        if m and m[2].lower() in ('host','match'):
            skip=False
            if m[2].lower()=='host':
                args=m[3]; spans=[]; left=[]
                for token in HOST_TOKEN.finditer(args):
                    if '#' in args[(spans[-1][1] if spans else 0):token.start()]: break
                    spans.append(token.span())
                    try: word=shlex.split(token.group())[0]
                    except (ValueError,IndexError): return text
                    left.append(word)
                drop=[s for s,w in zip(spans,left) if w.casefold()==alias.casefold()]
                if drop:
                    if not any(not w.startswith('!') and w.casefold()!=alias.casefold() for w in left):
                        skip=True
                        continue
                    for a,b in reversed(drop):
                        line=line[:m.start(3)+a]+line[m.start(3)+b:]
        if not skip or not line.strip() or line.lstrip().startswith('#'): out.append(line)
    return ''.join(out)


def alias_changes(alias):
    changes={}
    for path,text in config_files():
        updated=without_alias(text,alias)
        if updated!=text:
            if path.stat().st_uid!=os.getuid(): raise ValueError('别名包含其他用户管理的配置 · '+str(path))
            changes[path]=(catalog.file_id(path),text,updated)
    if not changes: raise ValueError('该 SSH 别名已变更，请刷新')
    return changes


def drop_alias(alias,expected):
    with catalog.locked():
        changes=alias_changes(alias)
        if {str(p):s for p,(s,_,_) in changes.items()}!=expected: raise ValueError('SSH 配置已变更，请重新确认')
        state=catalog.prefs(strict=True)
        recent=state.get('sftp_recent',[])
        def uses_alias(uri):
            try:
                address=urlsplit(uri)
                return address.scheme=='sftp' and (address.hostname or '').casefold()==alias.casefold()
            except (AttributeError,TypeError,ValueError): return False
        kept=[r for r in recent if not uses_alias(r)] if isinstance(recent,list) else recent
        prefs_changed=False
        done=[]
        try:
            for p,(stamp,old,updated) in changes.items():
                if catalog.file_id(p)!=stamp or p.read_bytes()!=old.encode('utf8','surrogateescape'):
                    raise ValueError('SSH 配置已变更，请重新确认')
                catalog.write_bytes(p,updated.encode('utf8','surrogateescape'),stat.S_IMODE(stamp[2]))
                done.append(p)
            if kept!=recent:
                catalog.write_atomic(catalog.state_dir()/'catalog.json',json.dumps(dict(state,sftp_recent=kept),ensure_ascii=False,indent=2)+'\n')
                prefs_changed=True
            forget(Host(alias),all_ports=True)
        except Exception:
            for p in reversed(done):
                stamp,old,updated=changes[p]
                if p.read_bytes()==updated.encode('utf8','surrogateescape'):
                    catalog.write_bytes(p,old.encode('utf8','surrogateescape'),stat.S_IMODE(stamp[2]))
            if prefs_changed: catalog.write_atomic(catalog.state_dir()/'catalog.json',json.dumps(state,ensure_ascii=False,indent=2)+'\n')
            raise
    host_info.cache_clear()


def recent_path():
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home()/'.local/state')/'kitty-hub'/'ssh.json'


def recent_hosts():
    try:
        rows = json.loads(recent_path().read_text())
        return [Host(str(h), int(p) if p is not None else None) for h, p in rows if isinstance(h, str) and h and not h.startswith('-')]
    except (OSError, ValueError, TypeError):
        return []


def update_recent(transform):
    path = recent_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (path.parent/'ssh.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows=transform(recent_hosts())
        catalog.write_atomic(path,json.dumps([(h.target,h.port) for h in rows[:18]]))


def remember(host):
    update_recent(lambda rows:[host]+[h for h in rows if h!=host])


def forget(host,*,all_ports=False):
    if recent_path().exists():
        update_recent(lambda rows:[h for h in rows if h!=host and not (all_ports and h.target.rpartition('@')[2].casefold()==host.target.casefold())])


def all_hosts():
    aliases={h.target.casefold():h for h in configured_hosts()}
    recent=[aliases.get(h.target.casefold(),h) if h.port is None else h for h in recent_hosts()]
    return [(h,'配置别名' if h in aliases.values() else '最近连接') for h in dict.fromkeys([*recent,*aliases.values()])]


@lru_cache(maxsize=64)
def host_info(host, config_stamp):
    cmd = host.command()
    try:
        result = subprocess.run([cmd[0], '-G', *cmd[1:]], capture_output=True, text=True, errors='replace', timeout=1.4)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    info = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition(' ')
        if key in ('hostname', 'user', 'port', 'proxyjump'):
            info[key] = value
        if key in ('localforward','remoteforward','dynamicforward'):
            info['forwards'] = info.get('forwards', 0) + 1
    return info
