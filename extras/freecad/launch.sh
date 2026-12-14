#!/usr/bin/env bash
set -euo pipefail

app_dir="$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")"
exec "$app_dir/squashfs-root/AppRun" "$@"
