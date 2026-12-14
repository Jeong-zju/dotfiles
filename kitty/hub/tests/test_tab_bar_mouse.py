"""Run the configured tab-bar handler with kitty's own mouse constants."""
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def check_clicks(config):
    from kitty import fast_data_types as glfw
    from kitty.tabs import TabManager
    sys.path.insert(0, str(config/'hub'))
    import pane_controls

    window = object()
    manager = SimpleNamespace(tab_bar=SimpleNamespace(tab_id_at=lambda x, y: x),
                              active_tab=SimpleNamespace(active_window=window))
    with (patch.object(glfw, 'add_timer'), patch.object(glfw, 'get_boss', return_value='boss'),
          patch.object(TabManager, 'handle_tab_bar_mouse') as native,
          patch.object(pane_controls, 'dispatch') as dispatch):
        for _ in range(2):
            runpy.run_path(str(config/'tab_bar.py'))

        def click(down, up, start=-102, end=-102):
            for x, mods, action in ((start, down, glfw.GLFW_PRESS), (end, up, glfw.GLFW_RELEASE)):
                TabManager.handle_tab_bar_mouse(manager, x, 0, glfw.GLFW_MOUSE_BUTTON_LEFT, mods, action)

        num, caps = glfw.GLFW_MOD_NUM_LOCK, glfw.GLFW_MOD_CAPS_LOCK
        for locks in (0, num, caps, num | caps):
            click(locks, locks)
            dispatch.assert_called_once_with('boss', window, 'hsplit')
            dispatch.reset_mock()
        for held in (glfw.GLFW_MOD_SHIFT, glfw.GLFW_MOD_CONTROL, glfw.GLFW_MOD_ALT, glfw.GLFW_MOD_SUPER):
            click(num | held, num | held)
            click(num, num | held)
        click(num, num, end=-101)
        dispatch.assert_not_called()

        native.reset_mock()
        click(num, num, start=7, end=7)
        assert native.call_count == 2
        assert all(call.args[4] == num for call in native.call_args_list)


class TabBarMouseTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('kitty'), 'kitty executable required')
    def test_clicks_with_lock_keys(self):
        path = Path(__file__).resolve()
        code = (f'import runpy; from pathlib import Path; '
                f'runpy.run_path({str(path)!r})["check_clicks"](Path({str(path.parents[2])!r}))')
        subprocess.run(['kitty', '+runpy', code], check=True, timeout=10)


if __name__ == '__main__':
    unittest.main()
