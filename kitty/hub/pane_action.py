"""Kitty keyboard entry point for the same actions as the tab bar."""
from kittens.tui.handler import result_handler
from pane_controls import dispatch


def main(args):
    pass


@result_handler(no_ui=True)
def handle_result(args, result, target_window_id, boss):
    window = boss.window_id_map.get(target_window_id)
    if window is not None and len(args) == 2:
        dispatch(boss, window, args[1])
