"""Keep kitty's regular tabs and add mouse controls using its native tab hit boxes."""
import sys
from pathlib import Path

from kitty.fast_data_types import (
    GLFW_MOD_CAPS_LOCK, GLFW_MOD_NUM_LOCK, GLFW_MOUSE_BUTTON_LEFT, GLFW_PRESS,
    GLFW_RELEASE, add_timer, get_boss, get_options,
)
from kitty.tab_bar import TabBarData, as_rgb, draw_tab_with_powerline
from kitty.tabs import TabManager

hub = str(Path(__file__).resolve().parent / 'hub')
if hub not in sys.path:
    sys.path.insert(0, hub)
from pane_controls import dispatch

BUTTONS = {
    -101: ('左右分屏', 'vsplit'),
    -102: ('上下分屏', 'hsplit'),
    -103: ('窗格管理', 'menu'),
    -104: ('快捷键', 'help'),
    -105: ('分屏菜单', 'menu'),
}

# Use the same tab extents for display and mouse hit testing, including after resize.
def install():
    installed = getattr(TabManager, '_hub_pane_buttons', False)
    original_data = TabManager.tab_bar_data.fget
    # Reload the mouse handler in running windows without stacking it on every reload.
    original_mouse = getattr(TabManager, '_hub_tab_mouse_delegate', None)
    if original_mouse is None:
        original_mouse = TabManager.handle_tab_bar_mouse
        TabManager._hub_tab_mouse_delegate = original_mouse

    def tab_data(manager):
        tabs = original_data(manager)
        bar = manager.tab_bar
        if get_options().tab_bar_style != 'custom' or not getattr(bar, 'laid_out_once', False) or bar.is_vertical:
            return tabs
        cols = bar.screen.columns
        if cols >= 51 + min(len(tabs), 6) * 6:
            controls = (-101, -102, -103, -104)
        elif cols >= 36:
            controls = (-105, -104)
        else:
            controls = (-105,)
        buttons = tuple(TabBarData(
            title=BUTTONS[key][0], tab_id=key, os_window_id=manager.os_window_id,
            inactive_fg=0xd5eee8, inactive_bg=0x254841 if key in (-101,-102) else 0x30434f,
        ) for key in controls)
        return buttons + tabs

    def mouse(manager, x, y, button, modifiers, action):
        hit = manager.tab_bar.tab_id_at(int(x), int(y))
        if button == GLFW_MOUSE_BUTTON_LEFT:
            plain_click = (modifiers & ~(GLFW_MOD_NUM_LOCK | GLFW_MOD_CAPS_LOCK)) == 0
            if action == GLFW_PRESS:
                manager._hub_pressed = hit if hit in BUTTONS and plain_click else None
            pressed = getattr(manager, '_hub_pressed', None)
            if pressed is not None:
                if action == GLFW_RELEASE:
                    manager._hub_pressed = None
                    if hit == pressed and plain_click:
                        tab = manager.active_tab
                        if tab and tab.active_window:
                            dispatch(get_boss(), tab.active_window, BUTTONS[hit][1])
                return
        if hit in BUTTONS and button != -1:
            # A drag starting on a real tab still needs kitty's normal release cleanup.
            if button == GLFW_MOUSE_BUTTON_LEFT and action == GLFW_RELEASE:
                return original_mouse(manager, -1, -1, button, modifiers, action)
            return
        return original_mouse(manager, x, y, button, modifiers, action)

    TabManager.handle_tab_bar_mouse = mouse
    if installed:
        return
    TabManager.tab_bar_data = property(tab_data)
    TabManager._hub_pane_buttons = True

    def refresh(timer):
        boss = get_boss()
        if boss:
            for manager in boss.os_window_map.values():
                if manager.tab_bar.laid_out_once:
                    manager.tab_bar.apply_options()
                    manager.update_tab_bar_data()
                    manager.mark_tab_bar_dirty()
    add_timer(refresh, .05, False)

install()
def draw_tab(draw_data, screen, tab, before, max_tab_length, index, is_last, extra_data):
    if tab.tab_id not in BUTTONS:
        return draw_tab_with_powerline(draw_data, screen, tab, before, max_tab_length, index, is_last, extra_data)
    # All labels below are full-width Chinese characters. Keep the button recognizable in a narrow bar.
    compact = {-101:'左右', -102:'上下', -103:'窗格', -104:'按键', -105:'分屏'}
    room = min(max_tab_length, screen.columns-before-1)
    label = tab.title if 2*len(tab.title)+2 <= room else compact[tab.tab_id]
    if 2*len(label) > room:
        label = '?' if tab.tab_id == -104 else '+'
    text = ' '+label+' ' if room >= (2*len(label)+2) else label
    screen.cursor.bold = True
    screen.draw(text)
    end = screen.cursor.x-1
    if screen.cursor.x < screen.columns-1:
        screen.cursor.bg = as_rgb(int(draw_data.default_bg))
        screen.draw(' ')
    return end
