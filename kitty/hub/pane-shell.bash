# Readline runs the helper from the live shell, preserving any partially typed line.
if [[ $- == *i* && -n "${KITTY_WINDOW_ID:-}" && -n "${KITTY_PID:-}" ]]; then
    __kitty_pane_capture() {
        local __kitty_pane_status=$?
        /usr/bin/python3 -I -S "$__kitty_pane_helper"
        return "$__kitty_pane_status"
    }
    __kitty_pane_helper="${BASH_SOURCE[0]%/*}/pane_capture.py"
    for __kitty_pane_map in emacs-standard vi-insertion vi-command; do
        builtin bind -m "$__kitty_pane_map" -x '"\e[99;97~":__kitty_pane_capture'
    done
    builtin unset __kitty_pane_map
    __kitty_pane_pid64=$(builtin printf %s "$$" | /usr/bin/base64 -w0)
    __kitty_pane_mark() {
        local __kitty_pane_status=$?
        builtin printf '\e]1337;SetUserVar=hub_pane_bash=%s\a' "$__kitty_pane_pid64"
        return "$__kitty_pane_status"
    }
    if [[ " ${PROMPT_COMMAND[*]} " != *" __kitty_pane_mark "* ]]; then
        PROMPT_COMMAND+=(__kitty_pane_mark)
    fi
fi
