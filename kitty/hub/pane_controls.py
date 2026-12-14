"""Mouse and keyboard actions for a kitty pane. Runs inside the kitty process."""
import getopt
import json
import os
from pathlib import Path
import re
import socket
import struct
import time

from kitty.child import default_env, environ_of_process
from kitty.fast_data_types import add_timer, get_options, remove_timer
from kitty.launch import is_excluded_env_var, launch, parse_launch_args
from kitty.shell_integration import serialize_env
from kitty.types import human_repr_of_single_key

from pane_capture import address

HERE = Path(__file__).resolve().parent
SSH = os.path.realpath('/usr/bin/ssh')
BASH = os.path.realpath('/bin/bash')
pending = set()


def ssh_login(argv):
    """Keep connection options. A split opens a login and never replays a command or tunnel."""
    flags = '1246AaB:b:Cc:D:E:e:F:fGgI:i:J:KkL:l:Mm:NnO:o:P:p:Q:qR:S:sTtVvW:w:XxYy'
    try:
        opts, rest = getopt.getopt(argv[1:], flags)
        if not rest:
            return
        host, *tail = rest
        if tail and tail[0].startswith('-'):
            later, _ = getopt.getopt(tail, flags)
            opts += later
    except getopt.GetoptError:
        return
    if not host or host.startswith('-') or any(k in ('-W', '-O', '-Q', '-G', '-s', '-N') for k, _ in opts):
        return
    args = ['/usr/bin/ssh', '-t', '-o', 'ClearAllForwardings=yes', '-o', 'PermitLocalCommand=no',
            '-o', 'RemoteCommand=none', '-o', 'SessionType=default']
    for key, val in opts:
        if key in ('-B', '-b', '-c', '-e', '-F', '-I', '-i', '-J', '-l', '-m', '-o', '-P', '-p', '-S'):
            args.extend((key, val))
        elif key in ('-4', '-6', '-A', '-a', '-C', '-K', '-k', '-q', '-v', '-X', '-x', '-Y'):
            args.append(key)
    return [*args, '--', host]


def process_path(pid, member):
    try:
        return os.readlink(f'/proc/{pid}/{member}')
    except OSError:
        return ''


def shell_environment(pid):
    try:
        return environ_of_process(pid)
    except (OSError, ValueError):
        return {}


def clone_key(k):
    return (re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]*', k)
            and not is_excluded_env_var(k) and not k.startswith('KITTY_') and k not in ('_', 'WINDOWID'))


def clone_environment(env):
    safe = {k: v for k, v in env.items() if clone_key(k)}
    # The local venv/conda activators restore prompt and shell functions after .bashrc.
    safe['KITTY_CLONE_SOURCE_STRATEGIES'] = ',venv,conda,'
    return serialize_env('bash', safe)


def capture_bash(boss, window, shell_pid, on_ready):
    if shell_pid in pending:
        return
    listener = socket.socket(socket.AF_UNIX)
    try:
        listener.bind(address(shell_pid))
        listener.listen(1)
        listener.setblocking(False)
    except OSError:
        listener.close()
        boss.show_error('分屏', '这个 Bash 的分屏请求尚未完成，请稍后再点。')
        return
    pending.add(shell_pid)
    deadline = time.monotonic() + 2

    def finish(timer):
        remove_timer(timer)
        listener.close()
        pending.discard(shell_pid)

    def poll(timer):
        if boss.window_id_map.get(window.id) is not window or time.monotonic() >= deadline:
            finish(timer)
            if boss.window_id_map.get(window.id) is window:
                boss.show_error('分屏', 'Bash 尚未返回环境。请回到命令提示符后再点分屏。')
            return
        try:
            conn, _ = listener.accept()
        except BlockingIOError:
            return
        with conn:
            pid, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            try:
                parent = int(Path(f'/proc/{pid}/stat').read_bytes().rsplit(b')', 1)[1].split()[1])
                if uid != os.getuid() or parent != shell_pid or process_path(pid, 'exe') != os.path.realpath('/usr/bin/python3'):
                    return
                env, cwd = shell_environment(pid), process_path(pid, 'cwd')
            except (OSError, IndexError, ValueError):
                return
        finish(timer)
        if cwd and env:
            on_ready(cwd, env)
        else:
            boss.show_error('分屏', '未读取到此 Bash 的目录和环境，请重试。')

    add_timer(poll, .025, True)
    window.write_to_child(b'\x1b[99;97~')


def launch_pane(boss, window, direction, cwd, cmd=(), env=None, ssh_env=None):
    tab = window.tabref()
    if tab is None:
        return
    if tab.current_layout.name != 'splits':
        tab.goto_layout('splits')
    opts, _ = parse_launch_args(['--location='+direction, '--source-window=id:'+str(window.id),
                                 '--next-to=id:'+str(window.id), '--copy-colors'])
    opts.cwd = cwd or 'current'
    if env:
        logical = env.get('PWD','')
        try:
            if os.path.isabs(logical) and cwd and os.path.samefile(logical, cwd):
                opts.cwd = logical
        except OSError:
            pass
        opts.env = [k for k in default_env() if k not in env and clone_key(k)]
    return launch(boss, opts, list(cmd), target_tab=tab, force_target_tab=True,
                  is_clone_launch=clone_environment(env) if env else '', base_env=ssh_env)


def split(boss, window, direction):
    if window.ssh_kitten_cmdline():
        # Kitty handles the remote cwd and the ssh kitten's original connection options.
        launch_pane(boss, window, direction, 'current')
        return
    procs = sorted(window.child.foreground_processes, key=lambda p: p['pid'])
    for p in procs:
        pid = p['pid']
        if process_path(pid, 'exe') == SSH:
            cmd = ssh_login(p['cmdline'] or [])
            if cmd:
                # Relative identity files/configs resolve from the original SSH client's cwd.
                env = {k:v for k,v in shell_environment(pid).items() if not k.startswith('KITTY_') and k not in ('WINDOWID','_')}
                launch_pane(boss, window, direction, process_path(pid,'cwd'), cmd, ssh_env=env)
                return
    bash_pid = next((p['pid'] for p in procs if process_path(p['pid'], 'exe') == BASH), None)
    if bash_pid and window.user_vars.get('hub_pane_bash') == str(bash_pid) and window.at_prompt:
        capture_bash(boss, window, bash_pid, lambda cwd, env: launch_pane(boss, window, direction, cwd, env=env))
        return
    # A foreground application already carries the exported shell environment at exec time.
    # Old shells that predate the Readline binding also have a usable startup environment.
    pid = procs[0]['pid'] if procs else window.child.pid
    launch_pane(boss, window, direction, process_path(pid,'cwd'), env=shell_environment(pid))


def key_rows():
    opts = get_options()
    from kitty import fast_data_types as fdt
    bits = (('CONTROL','ctrl'),('SHIFT','shift'),('ALT','alt'),('SUPER','super'),('HYPER','hyper'),('META','meta'))
    modifier = '+'.join(label for attr,label in bits if opts.kitty_mod & getattr(fdt,'GLFW_MOD_'+attr,0))
    rows = []
    for name, mode in opts.keyboard_modes.items():
        for definitions in mode.keymap.values():
            for binding in definitions:
                keys = ' → '.join(human_repr_of_single_key(k, opts.kitty_mod) for k in binding.full_key_sequence_to_trigger)
                action = binding.definition
                if not action:
                    continue
                rows.append((keys.replace('kitty_mod', modifier), action, binding.options.when_focus_on or name))
    return rows


def open_help(boss, window):
    tm = boss.os_window_map.get(window.os_window_id)
    if tm is None:
        return
    for tab in tm:
        for w in tab:
            if w.user_vars.get('hub_shortcuts') == '1':
                boss.set_active_window(w)
                return
    opts, _ = parse_launch_args(['--type=tab','--tab-title=快捷键','--window-title=快捷键',
                                 '--var=hub_shortcuts=1','--location=after','--next-to=id:'+str(window.id),
                                 '--source-window=id:'+str(window.id)])
    launch(boss, opts, ['/usr/bin/python3', str(HERE/'pane_guide.py')], base_env={
        'HUB_PANE_KEYMAP': json.dumps(key_rows(), ensure_ascii=False, separators=(',',':'))})


def terminal_window(boss, window):
    if not any(window.user_vars.get(k) == '1' for k in ('hub_shortcuts','hub_resident')):
        return window
    tm = boss.os_window_map[window.os_window_id]
    for tab in [*(tm.tab_for_id(i) for i in reversed(tm.active_tab_history)), *tm]:
        other = tab.active_window if tab else None
        if other and not any(other.user_vars.get(k) == '1' for k in ('hub_shortcuts','hub_resident')):
            boss.set_active_window(other)
            return other
    return tm.new_tab().active_window


MENU = (
    ('v','左右分屏','vsplit'), ('h','上下分屏','hsplit'), ('n','下个窗格','next'),
    ('z','放大 / 还原','zoom'), ('w','加宽','wider'), ('a','变窄','narrower'),
    ('t','加高','taller'), ('s','变矮','shorter'), ('r','恢复均分','reset'),
    ('x','交换位置','swap'), ('k','快捷键','help'), ('c','关闭当前窗格','close'), ('q','返回',''),
)


def dialog_width(window):
    """Give the mouse dialog room even when the selected pane is only a few cells wide."""
    tab = window.tabref()
    previous = tab.current_layout.full_name
    expand = tab.current_layout.name != 'stack' and (window.screen.columns < 62 or window.screen.lines < 16)
    if expand:
        tab.goto_layout('stack')
    def restore():
        if expand and window.tabref() is tab and tab.current_layout.name == 'stack':
            tab.goto_layout(previous)
    return restore


def dispatch(boss, window, action):
    if action == 'help':
        return open_help(boss, window)
    window = terminal_window(boss, window)
    if window is None:
        return
    tab = window.tabref()
    if action in ('hsplit', 'vsplit', 'split'):
        split(boss, window, action)
    elif action == 'menu':
        restore = dialog_width(window)
        choices = {key: cmd for key, _, cmd in MENU}
        def picked(key):
            restore()
            if choices.get(key) and boss.window_id_map.get(window.id) is window:
                dispatch(boss, window, choices[key])
        boss.choose('当前窗格', picked, *(f'{k}:{k.upper()} {label}' for k,label,_ in MENU),
                    window=window, default='q', title='窗格管理')
    elif action == 'next':
        tab.next_window()
    elif action == 'zoom':
        tab.toggle_layout('stack')
    elif action in ('wider','narrower','taller','shorter'):
        tab.resize_window(action, 2)
    elif action == 'reset':
        tab.reset_window_sizes()
    elif action == 'swap':
        tab.layout_action('rotate', ('180',))
    elif action == 'close':
        restore = dialog_width(window)
        def confirmed(yes):
            restore()
            if yes and boss.window_id_map.get(window.id) is window:
                boss.mark_window_for_close(window)
        boss.confirm('关闭当前窗格？其中正在运行的程序也会退出。', confirmed, window=window, title='关闭窗格')
