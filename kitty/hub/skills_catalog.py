"""Discover personal, project, synchronized and plugin skill manifests."""
import ctypes
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re
import stat
import subprocess
import yaml
from catalog import Item, Action, data_dir, file_actions, locked, paths_at, prefs


def roots():
    home = Path.home()
    return {'Agents':home/'.agents/skills',
            'Codex':Path(os.environ.get('CODEX_HOME') or home/'.codex')/'skills',
            'Claude':Path(os.environ.get('CLAUDE_CONFIG_DIR') or home/'.claude')/'skills'}


@lru_cache(maxsize=800)
def frontmatter(path, mtime_ns, size):
    try:
        with path.open('r',encoding='utf8',errors='replace') as f:
            head=f.read(32768)
        header=re.match(r'^\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)',head,re.S)
        data=yaml.safe_load(header[1]) if header else {}
    except (OSError, yaml.YAMLError):
        data={}
    if not isinstance(data,dict):
        data={}
    return str(data.get('name') or path.parent.name), ' '.join(str(data.get('description') or '').split())


def manifests(base):
    if base.name=='SKILL.md' and base.is_file():
        return [base]
    if (base/'SKILL.md').is_file():
        return [base/'SKILL.md']
    return [p/'SKILL.md' for p in paths_at(base) if not p.name.startswith('.') and (p/'SKILL.md').is_file()]


SKIP = {'.git','outputs','output','checkpoints','data','datasets','node_modules','build','dist','results','logs','__pycache__','worktrees','.venv'}


def project_collections(project, depth):
    frontier=[project]
    for level in range(depth+1):
        nxt=[]
        for base in frontier:
            for name in ('.agents/skills','.claude/skills','.codex/skills','skills'):
                candidate=base/name
                if candidate.is_dir(): yield candidate
            if level<depth:
                nxt.extend(p for p in paths_at(base) if not p.name.startswith('.') and p.name not in SKIP and p.name!='skills' and not p.is_symlink() and p.is_dir())
        frontier=nxt


@dataclass(frozen=True)
class TrashTarget:
    path: Path
    kind: str
    identity: tuple


DELETE = Action('删除技能', 'skill-delete', confirm=True)


def protected_roots():
    locations = roots()
    managed = [locations['Codex'].parent/'plugins/cache']
    for base in locations.values():
        managed.extend((base/'.system', base/'synced'))
    protected = set(managed)
    for base in managed:
        try:
            protected.add(base.resolve())
        except (OSError, RuntimeError):
            pass  # Its lexical path is still protected, including a broken link.
    return protected


def trash_target(manifest, collection, protected):
    folder = manifest.parent
    try:
        if folder.is_symlink():
            if folder == collection:
                return None  # A collection link can expose several skills.
            entry = folder
        elif folder.parent == collection and not os.path.lexists(folder/'.git'):
            entry = folder
        else:
            # A manifest at a project or registered root shares its parent with other files.
            entry = manifest
        # Resolve ancestors for the confirmation and for managed-source checks.
        # Keep the entry itself intact so trashing a link never follows its target.
        actual = entry.parent.resolve(strict=True)/entry.name
        if entry == folder and not entry.is_symlink() and any(root.is_relative_to(actual) for root in protected):
            entry = manifest
            actual = actual/manifest.name
        if any(entry.is_relative_to(root) or actual.is_relative_to(root) for root in protected):
            return None
        info = actual.lstat()
    except (OSError, RuntimeError):
        return None
    if stat.S_ISLNK(info.st_mode):
        kind = 'link'
    elif stat.S_ISDIR(info.st_mode):
        kind = 'directory'
    elif stat.S_ISREG(info.st_mode):
        kind = 'manifest'
    else:
        return None
    return TrashTarget(actual, kind, (info.st_dev, info.st_ino, info.st_ctime_ns))


def move_to_trash(item):
    target = item.meta.get('trash_target')
    if target is None:
        raise ValueError('这个来源的技能由上游管理')
    with locked():
        current = trash_target(item.path, item.meta['collection'], protected_roots())
        if current != target:
            raise ValueError('删除位置已变更，已刷新清单，请重新选择')
        try:
            result = subprocess.run(['gio', 'trash', '--', str(target.path)], stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=12)
        except subprocess.TimeoutExpired as exc:
            raise OSError('系统回收站响应超时，请检查原位置和回收站') from exc
        if result.returncode:
            raise OSError('移到回收站失败 · ' + (result.stderr.strip() or str(target.path)))


def manifest_item(path,source,personal,owner='',archived=False,writable=False,manifest=None,collection=None,*,protected):
    manifest=manifest or path
    try:
        st=manifest.stat()
        name,desc=frontmatter(manifest,st.st_mtime_ns,st.st_size)
    except OSError:
        if not archived: return None
        name,desc=path.parent.name,'原技能目标目前不可用，仍可还原目录入口。'
    root=roots().get(owner)
    logical=root/path.parent.name/'SKILL.md' if root else path
    target=trash_target(path,collection,protected) if collection is not None else None
    return Item('skill:'+str(logical),name,source,personal,path,'已归档' if archived else '已发现',desc,
                meta={'owner':owner,'archived':archived,'writable':writable,'manifest':manifest,
                      'collection':collection,'trash_target':target})


def scan():
    items={}
    protected=protected_roots()
    def add(path,*args,**kwargs):
        keypath=str(path.absolute())
        if keypath not in items:
            item=manifest_item(path,*args,**kwargs,protected=protected)
            if item is not None: items[keypath]=item
    for owner,base in roots().items():
        for p in manifests(base):
            add(p,owner+' 个人',True,owner if p.parent.parent==base else '',writable=True,collection=base)
        for bucket in paths_at(base/'synced'):
            if bucket.is_dir() and not bucket.name.startswith('.'):
                for p in manifests(bucket): add(p,owner+' 同步',False)
        for p in manifests(base/'.system'): add(p,owner+' 内置',False)
        for entry in paths_at(data_dir()/'archived-skills'/owner):
            if entry.is_symlink():
                # A relative link still belongs to its original skill root when archived.
                original_target=base/Path(os.readlink(entry))
                add(entry/'SKILL.md',owner+' 归档',True,owner,True,manifest=original_target/'SKILL.md',collection=entry.parent)
            elif (entry/'SKILL.md').is_file():
                add(entry/'SKILL.md',owner+' 归档',True,owner,True,collection=entry.parent)
    project=Path(os.environ.get('KITTY_HUB_PROJECTS') or Path.home()/'Projects').expanduser()
    if project.is_dir():
        for collection in project_collections(project,2):
            for p in manifests(collection): add(p,'项目',True,writable=True,collection=collection)
    for raw in prefs().get('skill_roots',[]):
        root=Path(raw)
        collections=[root]
        if root.is_dir(): collections.extend(project_collections(root,0))
        for collection in collections:
            for p in manifests(collection):
                parent = root.parent if collection == root and root.is_symlink() and p.parent == root else collection
                add(p,'登记目录',True,writable=True,collection=parent)
    cache=roots()['Codex'].parent/'plugins/cache'
    for market in paths_at(cache):
        for pkg in paths_at(market):
            versions=[v for v in paths_at(pkg) if (v/'skills').is_dir()]
            if not versions: continue
            def version_key(v):
                return [int(x) for x in re.findall(r'\d+',v.name)]
            latest=max(versions,key=version_key)
            for p in manifests(latest/'skills'): add(p,'插件缓存',False)
    return sorted(items.values(),key=lambda i:(not i.personal,i.meta['archived'],not bool(i.meta['owner']),i.name.casefold(),str(i.path)))


def create(slug):
    slug=slug.strip()
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',slug) or len(slug)>64:
        raise ValueError('名称使用小写字母、数字和短横线，最长 64 个字符')
    root=roots()['Agents']
    root.mkdir(mode=0o700, parents=True,exist_ok=True)
    folder=root/slug
    folder.mkdir(mode=0o700)
    manifest=folder/'SKILL.md'
    try:
        with manifest.open('x',encoding='utf8') as f:
            f.write(f'---\nname: {slug}\ndescription: 请填写这个技能的用途和使用场景。\n---\n\n# {slug}\n\n')
    except BaseException:
        if not manifest.exists(): folder.rmdir()
        raise
    return manifest


def archive(item):
    owner=item.meta['owner']
    if not owner: raise ValueError('该条目由项目或分发源管理')
    live=roots()[owner]/item.path.parent.name
    stored=data_dir()/'archived-skills'/owner/live.name
    src,dst=(stored,live) if item.meta['archived'] else (live,stored)
    if item.path.parent != src: raise ValueError('技能路径已变更，请刷新')
    with locked():
        if not (src/'SKILL.md').is_file() and not (item.meta['archived'] and src.is_symlink()):
            raise ValueError('原技能不存在，请刷新')
        dst.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        # RENAME_NOREPLACE also protects against a competing restore outside the UI.
        libc=ctypes.CDLL(None,use_errno=True)
        if libc.renameat2(-100,os.fsencode(src),-100,os.fsencode(dst),1):
            err=ctypes.get_errno()
            raise OSError(err,os.strerror(err),str(dst))


def actions(item):
    path=item.meta['manifest']
    out=file_actions(path,editable=item.meta['writable'] and not item.meta['archived'] and os.access(path,os.W_OK))
    if item.meta['owner']:
        out.append(Action('还原到技能目录' if item.meta['archived'] else '归档个人技能','skill-archive',confirm=True))
    if item.meta.get('trash_target') is not None:
        out.append(DELETE)
    return out
