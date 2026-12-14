#!/usr/bin/python3
"""Install selected Ubuntu dotfiles for this user. Preview unless --apply is given."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
HOME = Path.home().resolve()
BACKUPS = HOME / '.local/state/dotfiles/backups'
# Each group is a mapping of repository directory, destination directory and filenames.
# Never recursively copy the checkout or collect files from a live configuration.
FILES = {
    'kitty': [
        ('kitty', '.config/kitty', 'kitty.conf tab_bar.py'),
        ('kitty/hub', '.config/kitty/hub',
         'interface.conf workbench.session catalog.py connections.py desktop_access.py desktop_host.py '
         'kitty_hub.py management.py pane-shell.bash pane_action.py pane_capture.py pane_controls.py '
         'pane_guide.py resident.py runner.py service_ops.py services_catalog.py sftp_open.py '
         'skills_catalog.py software_catalog.py sources.py ssh_login.py'),
    ],
    'bash': [('shell', '.config/dotfiles', 'bashrc.bash login.bash')],
    'code-proxy': [],
    'wechat': [],
    'todesk': [],
    'freecad': [('extras/freecad', 'applications/freecad', 'launch.sh')],
    'antigravity': [('extras/antigravity', '.local/lib/antigravity-system-network',
                     'network.mjs desktop_routes.py package.json package-lock.json')],
    'crosspaste': [('systemd', '.config/systemd/user', 'crosspaste.service')],
    'codex-check': [
        ('extras/codex-check', '.local/lib/codex-check', 'check_updates.py'),
        ('systemd', '.config/systemd/user',
         'codex-app-server-update-check.service codex-app-server-update-check.timer'),
    ],
}
for module, names in {'kitty': 'kitty-workbench kitty-hub', 'code-proxy': 'code-proxy',
                      'todesk': 'todesk', 'antigravity': 'antigravity',
                      'codex-check': 'codex-app-server-check'}.items():
    FILES[module].append(('bin', '.local/bin', names))
for module in ('kitty', 'code-proxy', 'wechat', 'todesk', 'freecad', 'antigravity', 'crosspaste'):
    name = {'kitty': 'kitty-workbench', 'freecad': 'freecad-portable'}.get(module, module)
    FILES[module].append(('desktop', '.local/share/applications', name + '.desktop'))

# The snippets only run in Bash. In particular, keep .profile valid for /bin/sh.
HOOKS = {
    'bash': [('.profile', '.config/dotfiles/login.bash'), ('.bashrc', '.config/dotfiles/bashrc.bash')],
    'kitty': [('.bashrc', '.config/kitty/hub/pane-shell.bash')],
}


def safe_path(root, relative):
    path = root / relative
    if not path.is_relative_to(root) or '..' in path.parts or path == root:
        raise ValueError(f'无效路径 {relative}')
    for part in (path, *path.parents):
        if part == root:
            break
        if part.is_symlink():
            raise ValueError(f'请手动处理符号链接 {part}')
        if part.exists() and not (part.is_file() if part == path else part.is_dir()):
            raise ValueError(f'路径类型不匹配 {part}')
    return path


def read(path):
    if not path.exists():
        return None
    return (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))


def write(path, value):
    if value is None:
        path.unlink()
        return
    data, mode = value
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def fingerprint(value):
    if value is None:
        return None
    data, mode = value
    return [hashlib.sha256(data).hexdigest(), mode]


def plan(modules):
    desired = {}
    for module in modules:
        for source, folder, names in FILES[module]:
            for name in names.split():
                path = safe_path(ROOT, Path(source) / name)
                data = path.read_bytes()
                if b'@HOME@' in data:
                    if re.search(r'[^\w /.+-]', str(HOME)):
                        raise ValueError('主目录含有模板无法安全处理的特殊字符')
                    data = data.replace(b'@HOME@', os.fsencode(HOME))
                if name == 'kitty-workbench.desktop':
                    icon = HOME / '.local/kitty.app/share/icons/hicolor/scalable/apps/kitty.svg'
                    if icon.is_file():
                        data = data.replace(b'Icon=kitty\n', b'Icon=' + os.fsencode(icon) + b'\n')
                desired[str(Path(folder) / name)] = data, (0o755 if path.stat().st_mode & 0o111 else 0o644)

    for module, hooks in HOOKS.items():
        if module not in modules:
            continue
        for name, src in hooks:
            data, mode = desired.get(name) or read(safe_path(HOME, name)) or (b'', 0o644)
            marker = f'# dotfiles/{module} · {src}'
            if marker.encode() in data.splitlines() or any(
                line.strip() in (f'source "$HOME/{src}"'.encode(), f'. "$HOME/{src}"'.encode())
                for line in data.splitlines()
            ):
                continue
            data += (b'\n' if data and not data.endswith(b'\n') else b'')
            data += (f'\n{marker}\n'
                     f'if [ -n "${{BASH_VERSION:-}}" ] && [ -r "$HOME/{src}" ]; then\n'
                     f'    . "$HOME/{src}"\nfi\n').encode()
            desired[name] = data, mode
    return desired


def apply(changes):
    key = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest = BACKUPS / key
    safe_path(HOME, (dest / 'files.json').relative_to(HOME))
    dest.mkdir(mode=0o700, parents=True)
    info = {}
    for path, before, after in changes:
        name = str(path.relative_to(HOME))
        if before is not None:
            write(dest / 'original' / name, before)
        info[name] = {'before': fingerprint(before), 'after': fingerprint(after)}
    write(dest / 'files.json', (json.dumps(info, indent=2).encode(), 0o600))
    done = []
    try:
        for path, before, after in changes:
            if read(safe_path(HOME, path.relative_to(HOME))) != before:
                raise ValueError(f'文件在安装过程中发生变化 {path}')
            write(path, after)
            done.append((path, before))
    except BaseException:
        for path, before in reversed(done):
            write(path, before)
        raise
    print(f'已安装 {len(done)} 个文件。撤销本次更改请运行 ./install.py --undo {key} --apply')


def undo(key):
    if not re.fullmatch(r'[0-9]{8}-[0-9]{6}-[0-9]{6}', key):
        raise ValueError('请使用安装后显示的备份编号')
    dest = BACKUPS / key
    meta = safe_path(HOME, (dest / 'files.json').relative_to(HOME))
    allowed = set(plan_targets()) | {'.bashrc', '.profile'}
    changes = []
    for name, entry in json.loads(meta.read_text()).items():
        if name not in allowed:
            raise ValueError(f'未知备份路径 {name}')
        path = safe_path(HOME, name)
        current = read(path)
        if fingerprint(current) == entry['before']:
            continue
        if fingerprint(current) != entry['after']:
            raise ValueError(f'安装后文件已修改，请先手动合并 {path}')
        original = read(safe_path(dest, Path('original') / name))
        if fingerprint(original) != entry['before']:
            raise ValueError(f'原始备份已变化 {name}')
        changes.append((path, current, original))
    return changes


def plan_targets():
    for groups in FILES.values():
        for _, folder, names in groups:
            for name in names.split():
                yield str(Path(folder) / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog='Modules: ' + ', '.join(FILES))
    parser.add_argument('modules', nargs='*', help='default: kitty')
    parser.add_argument('--apply', action='store_true', help='write the displayed changes')
    parser.add_argument('--backup', action='store_true', help='back up and replace conflicting regular files')
    parser.add_argument('--undo', metavar='ID', help='restore an installation by its backup ID')
    args = parser.parse_args()
    if args.undo and (args.modules or args.backup):
        parser.error('--undo 不能与模块或 --backup 一起使用')
    if set(args.modules) - set(FILES):
        parser.error('可选模块为 ' + ', '.join(FILES))
    if not HOME.is_dir() or HOME == Path('/'):
        parser.error('HOME 需要指向现有用户目录')
    changes = []
    conflicts = []
    blocked = []
    if args.undo:
        changes = undo(args.undo)
    else:
        for name, after in plan(args.modules or ['kitty']).items():
            try:
                path = safe_path(HOME, name)
            except ValueError as exc:
                blocked.append(str(exc))
                continue
            before = read(path)
            if before == after:
                continue
            if before is not None and name not in ('.bashrc', '.profile'):
                conflicts.append(path)
            changes.append((path, before, after))
    for path, before, after in changes:
        action = ('移除' if after is None else '新增' if before is None else
                  '还原' if args.undo else '替换' if path in conflicts else '追加')
        print(f'{action}  ~/{path.relative_to(HOME)}')
    if blocked:
        print(*blocked, sep='\n')
        if args.apply:
            raise ValueError('未写入任何文件。')
        print('仅预览。需要先处理以上路径。')
        return
    if not changes:
        print('无需更改。')
        return
    if conflicts and not args.backup:
        print('存在同名文件。要备份并替换，请加 --backup。')
        if args.apply:
            raise ValueError('未写入任何文件。')
    if not args.apply:
        print('仅预览。加 --apply 才会写入文件。')
    elif args.undo:
        for path, _, original in changes:
            write(path, original)
        print(f'已撤销 {args.undo}。')
    else:
        apply(changes)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(str(exc))
