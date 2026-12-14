[[ $- == *i* ]] || return 0
source "$HOME/.config/dotfiles/login.bash"
if [[ -s $NVM_DIR/bash_completion ]]; then
    source "$NVM_DIR/bash_completion"
fi

# Print the branch (or a short commit in detached HEAD mode) without parsing git branch output.
parse_git_branch() {
    local branch
    branch=$(git symbolic-ref --short -q HEAD 2>/dev/null || git rev-parse --short HEAD 2>/dev/null) || return 0
    printf ' (%s)' "$branch"
}
PS1='\[\033[01;32m\]\u@\h \[\033[01;34m\]\w\[\033[01;31m\]$(parse_git_branch)\[\033[00m\] $ '

alias s='ssh'
alias ll='ls -alF'
alias la='ls -A'
alias l='ls -CF'
alias wechat='env GTK_IM_MODULE=ibus QT_IM_MODULE=ibus XMODIFIERS=@im=ibus /usr/bin/wechat'
export HF_HOME="${HF_HOME:-$HOME/.cache/huggingface}"

# Optional integrations. Keep the current environment when a shell is cloned.
if ! declare -F conda >/dev/null && [[ -r $HOME/miniconda3/etc/profile.d/conda.sh ]]; then
    source "$HOME/miniconda3/etc/profile.d/conda.sh"
fi
if [[ -z ${BLE_VERSION:-} && -s $HOME/.local/share/blesh/ble.sh ]]; then
    source -- "$HOME/.local/share/blesh/ble.sh"
fi

set-proxy() {
    local url="${1:-${DESKTOP_PROXY_URL:-http://127.0.0.1:7897}}"
    export http_proxy="$url" https_proxy="$url" all_proxy="$url"
    export HTTP_PROXY="$url" HTTPS_PROXY="$url" ALL_PROXY="$url"
    export NO_PROXY="${DESKTOP_NO_PROXY:-localhost,127.0.0.1,::1}"
    export no_proxy="$NO_PROXY"
}
unset-proxy() {
    unset http_proxy https_proxy all_proxy no_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY
}

if [[ -r $HOME/.config/dotfiles/local.bash ]]; then
    source "$HOME/.config/dotfiles/local.bash"
fi
