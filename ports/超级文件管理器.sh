#!/bin/sh
cd "$(dirname "$0")/ais-tf-transfer" || exit 1
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/var/run/0-runtime-dir}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}"
export SDL_VIDEODRIVER="${SDL_VIDEODRIVER:-wayland}"
if [ -z "${SDL_GAMECONTROLLERCONFIG:-}${SDL_GAMECONTROLLERCONFIG_FILE:-}" ] &&
    [ -r /storage/.config/SDL-GameControllerDB/gamecontrollerdb.txt ]; then
    export SDL_GAMECONTROLLERCONFIG_FILE=/storage/.config/SDL-GameControllerDB/gamecontrollerdb.txt
fi
export PYTHONDONTWRITEBYTECODE=1
if command -v systemd-inhibit >/dev/null 2>&1 && systemd-inhibit --list >/dev/null 2>&1; then
    exec systemd-inhibit --what=idle:sleep --who="AIS Super File Manager" --why="TF card file transfers" /usr/bin/python3 display.py
fi
exec /usr/bin/python3 display.py
