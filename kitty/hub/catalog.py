"""Shared catalog records and local workbench preferences."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
import fcntl
import json
import os
import shlex
import subprocess


@dataclass
class Item:
    key: str
    name: str
    source: str
    personal: bool = True
    path: Path | None = None
    status: str = ''
    description: str = ''
    fields: tuple = ()
    meta: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Action:
    label: str
    kind: str
    argv: tuple = ()
    confirm: bool = False
    hold: bool = False


def terminal(label, *args, confirm=False, hold=False):
    return Action(label, 'command', tuple(str(x) for x in args), confirm, hold)


def editor(path):
    args = shlex.split(os.environ.get('VISUAL') or os.environ.get('EDITOR') or 'nano')
    return terminal('编辑文件', *(args or ['nano']), str(path))


def file_actions(path, *, editable=False, view=True):
    if not path or not path.exists():
        return []
    out = []
    if view and path.is_file():
        out.append(terminal('查看文件', 'less', '-i', '-M', '--', path))
    if editable and path.is_file():
        out.append(editor(path))
    folder = path if path.is_dir() else path.parent
    out.append(terminal('打开所在目录', 'gio', 'open', folder.as_uri()))
    return out


def state_dir():
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home()/'.local/state')/'kitty-hub'


def data_dir():
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')/'kitty-hub'


def config_dir():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')


def prefs(strict=False):
    try:
        obj = json.loads((state_dir()/'catalog.json').read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        if strict: raise ValueError('无法读取工作台登记文件，请检查 catalog.json') from exc
        return {}
    if not isinstance(obj, dict):
        if strict: raise ValueError('工作台登记文件格式错误')
        return {}
    return obj


def write_bytes(path, data, mode=0o600, *, new=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode='wb', dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        if new: os.link(temp,path)
        else: os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_atomic(path, text, mode=0o600, *, new=False):
    write_bytes(path,text.encode('utf8'),mode,new=new)


def file_id(path):
    s=path.lstat()
    return (s.st_dev,s.st_ino,s.st_mode,s.st_size,s.st_ctime_ns)


def trash(path, identity):
    if file_id(path)!=tuple(identity): raise ValueError('所选文件已变更，请重新选择')
    result=subprocess.run(['gio','trash','--',str(path)],stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=20)
    if result.returncode: raise ValueError(result.stderr.strip() or '移到系统回收站失败')


@contextmanager
def locked():
    base = state_dir()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (base/'catalog.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def preference(key, value, enabled=True):
    with locked():
        obj = prefs(strict=True)
        values = list(dict.fromkeys(obj.get(key, [])))
        if enabled and value not in values:
            values.append(value)
        if not enabled and value in values:
            values.remove(value)
        obj[key] = values
        write_atomic(state_dir()/'catalog.json', json.dumps(obj, ensure_ascii=False, indent=2)+'\n')


def paths_at(path):
    try:
        return sorted(path.iterdir(), key=lambda f:f.name.casefold())
    except (OSError, RuntimeError):
        return []


def run_query(args, timeout=8):
    env = os.environ.copy()
    env.update(LC_ALL='C', SYSTEMD_COLORS='0', SYSTEMD_PAGER='cat')
    rt = Path('/run/user')/str(os.getuid())
    if rt.is_dir():
        env.setdefault('XDG_RUNTIME_DIR', str(rt))
        if (rt/'bus').is_socket():
            env.setdefault('DBUS_SESSION_BUS_ADDRESS', 'unix:path='+str(rt/'bus'))
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, errors='replace', env=env, timeout=timeout)
    if proc.returncode:
        raise ValueError((proc.stderr.strip() or f'{args[0]} 退出码 {proc.returncode}').splitlines()[0][:180])
    return proc.stdout


def desktop_fields(path):
    """Read only the primary Desktop Entry group, without evaluating its command."""
    fields = {}
    try:
        with path.open(encoding='utf8', errors='replace') as f:
            primary = False
            for line in f:
                line = line.rstrip('\r\n')
                if line.startswith('['):
                    primary = line == '[Desktop Entry]'
                elif primary and '=' in line and not line.lstrip().startswith('#'):
                    k,v = line.split('=',1)
                    fields[k.strip()] = v
    except OSError:
        pass
    return fields


def desktop_name(fields, fallback):
    return fields.get('Name[zh_CN]') or fields.get('Name[zh]') or fields.get('Name') or fallback


def save_note(key, value):
    with locked():
        state=prefs(strict=True)
        notes=state.setdefault('notes',{})
        if value.strip(): notes[key]=value.strip()
        else: notes.pop(key,None)
        write_atomic(state_dir()/'catalog.json',json.dumps(state,ensure_ascii=False,indent=2)+'\n')


def remember_page(page):
    with locked():
        state = prefs(strict=True)
        if state.get('last_page') != page:
            state['last_page'] = page
            write_atomic(state_dir()/'catalog.json', json.dumps(state, ensure_ascii=False, indent=2)+'\n')
