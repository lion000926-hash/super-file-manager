#!/bin/sh
set -eu
app=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
cpu=$(uname -m)
case "$cpu" in
    aarch64|arm64) arch=arm64 ;;
    armv7*|armv8l|armhf) arch=armhf ;;
    *) arch=unsupported ;;
esac
runtime="$app/runtime/$arch"
unset SUPERFM_RUNTIME

native_ready() {
    [ -x /usr/bin/python3 ] &&
    [ -r /usr/share/fonts/liberation/LiberationSans-Regular.ttf ] &&
    [ -r /usr/config/emulationstation/resources/DroidSansFallbackFull.ttf ] &&
    command -v ip >/dev/null 2>&1 &&
    { command -v 7za >/dev/null 2>&1 || command -v 7z >/dev/null 2>&1 || command -v 7zz >/dev/null 2>&1; } &&
    /usr/bin/python3 -B -c 'import ctypes, ssl, sys
assert sys.version_info >= (3, 9)
for name in ("SDL2", "SDL2_image", "SDL2_ttf"):
    ctypes.CDLL(f"lib{name}-2.0.so.0")' >/dev/null 2>&1
}

if [ "${SUPERFM_USE_BUNDLED:-0}" != 1 ] && native_ready; then
    exec /usr/bin/python3 -B "$@"
fi
if [ -r "$runtime/lib/loader" ] && [ -r "$runtime/usr/bin/python3.11" ]; then
    unset LD_PRELOAD LD_AUDIT
    export SUPERFM_RUNTIME="$runtime"
    export PYTHONHOME="$runtime/usr"
    export SSL_CERT_FILE="$runtime/../common/ca-certificates.crt"
    export XKB_CONFIG_ROOT="$runtime/../common/xkb"
    export SDL_RENDER_DRIVER="${SDL_RENDER_DRIVER:-software}"
    loader="$runtime/lib/loader"
    exec "$loader" --library-path "$runtime/lib" "$runtime/usr/bin/python3.11" -B "$@"
fi
if [ "${SUPERFM_USE_BUNDLED:-0}" != 1 ] && [ -x /usr/bin/python3 ]; then
    # A source-only install can still run if just an optional tool is missing.
    exec /usr/bin/python3 -B "$@"
fi
echo "Super File Manager: offline runtime missing for $cpu" >&2
exit 1
