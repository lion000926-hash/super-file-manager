#!/bin/sh
cd "$(dirname "$0")/ais-tf-transfer" || exit 1
app=$(pwd -P)
if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d /var/run/0-runtime-dir ]; then
    export XDG_RUNTIME_DIR=/var/run/0-runtime-dir
fi
if [ -z "${WAYLAND_DISPLAY:-}" ] && [ -S "${XDG_RUNTIME_DIR:-/run}/wayland-1" ]; then
    export WAYLAND_DISPLAY=wayland-1
fi
if [ -n "${WAYLAND_DISPLAY:-}" ] && [ -z "${SDL_VIDEODRIVER:-}" ]; then
    export SDL_VIDEODRIVER=wayland
fi
if [ -z "${SDL_GAMECONTROLLERCONFIG:-}${SDL_GAMECONTROLLERCONFIG_FILE:-}" ] &&
    [ -r /storage/.config/SDL-GameControllerDB/gamecontrollerdb.txt ]; then
    export SDL_GAMECONTROLLERCONFIG_FILE=/storage/.config/SDL-GameControllerDB/gamecontrollerdb.txt
fi
if command -v systemd-inhibit >/dev/null 2>&1 && systemd-inhibit --list >/dev/null 2>&1; then
    exec systemd-inhibit --what=idle:sleep --who="AIS Super File Manager" --why="TF card file transfers" /bin/sh "$app/launch.sh" "$app/display.py"
fi
exec /bin/sh "$app/launch.sh" "$app/display.py"
