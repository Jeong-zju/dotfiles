"""Restore the workbench if its tab is closed while this OS window remains open."""
from pathlib import Path
from time import monotonic
from kitty.fast_data_types import add_timer

_last_repair = {}


def on_close(boss, window, data):
    os_id = window.os_window_id
    home = Path(__file__).resolve().parent

    def restore(timer_id):
        manager = boss.os_window_map.get(os_id)
        if manager is None:
            return
        remaining = [w for tab in manager for w in tab if not w.child_died and w.id != window.id]
        if not remaining or any(w.user_vars.get('hub_resident') == '1' for w in remaining):
            return
        now = monotonic()
        if now - _last_repair.get(os_id, 0) < 2 and window.child_exit_code not in (None, 0):
            return
        _last_repair[os_id] = now
        source = remaining[0]
        boss.call_remote_control(source, (
            'launch', '--type=tab', '--location=first', '--keep-focus', '--next-to=id:'+str(source.id),
            '--tab-title=工作台', '--window-title=kitty工作台', '--var=hub_resident=1',
            '--allow-remote-control', '--remote-control-password', '"" launch',
            '--watcher', str(home/'resident.py'), str(home/'kitty_hub.py'), '--resident',
        ))
    add_timer(restore, 0.25, False)


from kittens.tui.handler import result_handler


def main(args):
    pass


@result_handler(no_ui=True)
def handle_result(args, result, target_window_id, boss):
    from os import environ
    from kitty.constants import is_wayland

    # X11 connects to IBus at startup. An older kitty needs a new process here.
    if not is_wayland() and not environ.get('GLFW_IM_MODULE'):
        source = boss.window_id_map.get(target_window_id)
        if source is not None:
            boss.call_remote_control(source, ('launch', '--type=background', str(Path.home()/'.local/bin/kitty-workbench')))
            return

    # Kitty's built-in new_os_window starts just a shell even with startup_session set.
    from kitty.fast_data_types import get_options
    from kitty.session import create_sessions
    opts = get_options()
    boss.add_os_window(next(create_sessions(opts, default_session=opts.startup_session)))
