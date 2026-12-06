#!/bin/sh
# Build a relocatable ARM runtime from signed Debian 12 packages.
set -eu

arch=${1:?usage: build-runtime.sh arm64|armhf OUTPUT_DIRECTORY}
output=${2:?missing output directory}
case "$arch" in
    arm64) triplet=aarch64-linux-gnu; loader=ld-linux-aarch64.so.1 ;;
    armhf) triplet=arm-linux-gnueabihf; loader=ld-linux-armhf.so.3 ;;
    *) echo "Unsupported architecture: $arch" >&2; exit 2 ;;
esac
mkdir -p "$output"
output=$(cd "$output" && pwd)/$arch
if [ -e "$output" ]; then
    echo "Output already exists: $output" >&2
    exit 1
fi

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
chmod 755 "$work"
mkdir -p "$work/lists/partial" "$work/debs/partial" "$work/root" "$work/stage/licenses"
touch "$work/status"
keyring=${DEBIAN_KEYRING:-/usr/share/keyrings/debian-archive-keyring.gpg}
test -r "$keyring" || { echo 'Install debian-archive-keyring or set DEBIAN_KEYRING.' >&2; exit 1; }
base=${DEBIAN_BASE:-https://deb.debian.org/debian}
security=${DEBIAN_SECURITY_BASE:-https://deb.debian.org/debian-security}
cat > "$work/sources.list" <<EOF
deb [arch=$arch signed-by=$keyring] $base bookworm main
deb [arch=$arch signed-by=$keyring] $base bookworm-updates main
deb [arch=$arch signed-by=$keyring] $security bookworm-security main
EOF

apt() {
    apt-get -o "APT::Architecture=$arch" -o "APT::Architectures=$arch" \
        -o "Dir::Etc::sourcelist=$work/sources.list" -o Dir::Etc::sourceparts=- \
        -o "Dir::State::lists=$work/lists" -o "Dir::State::status=$work/status" \
        -o Acquire::Languages=none -o Acquire::IndexTargets::deb::DEP-11::DefaultEnabled=false \
        -o "Dir::Cache::archives=$work/debs" "$@"
}
apt update
set -- python3.11-minimal libpython3.11-stdlib libsdl2-2.0-0 libsdl2-image-2.0-0 \
    libsdl2-ttf-2.0-0 libudev1 xkb-data fonts-liberation fonts-wqy-zenhei ca-certificates 7zip iproute2
if [ "${SUPERFM_PRINT_PACKAGE_URIS:-0}" = 1 ]; then
    apt --yes --no-install-recommends --print-uris install "$@"
    exit
fi
apt --yes --no-install-recommends --download-only install "$@"
case "$base,$security" in
    file:*,file:*)
        # APT verifies packages from file mirrors in place without caching copies.
        apt --yes --no-install-recommends --print-uris install "$@" > "$work/uris"
        python3 - "$work" <<'PY'
from pathlib import Path
from shlex import split
from sys import argv
from urllib.parse import unquote

work = Path(argv[1])
for line in (work / 'uris').read_text().splitlines():
    if line.startswith("'file:"):
        uri, name, *_ = split(line)
        (work / 'debs' / name).symlink_to(unquote(uri.removeprefix('file:')))
PY
        ;;
esac
for package in "$work"/debs/*.deb; do
    dpkg-deb -x "$package" "$work/root"
    dpkg-deb --showformat='${Package}\t${Version}\t${source:Package}\t${source:Version}\n' \
        --show "$package" >> "$work/stage/licenses/debian-packages.tsv"
done

python3 - "$work/root" "$work/stage" "$triplet" "$loader" <<'PY'
from pathlib import Path
from shutil import copy2
import sys
from urllib.parse import quote

root, stage = map(Path, sys.argv[1:3])
triplet, loader = sys.argv[3:]

def installed(path):
    while path.is_symlink():
        target = path.readlink()
        path = root / target.relative_to('/') if target.is_absolute() else path.parent / target
    return path

def copy(source, target):
    target = stage / target
    target.parent.mkdir(parents=True, exist_ok=True)
    copy2(installed(source), target)

for directory in (root / 'usr/lib' / triplet, root / 'lib' / triplet,
                  root / 'usr/lib' / triplet / 'pulseaudio'):
    for library in sorted(directory.glob('*.so*')):
        if library.is_file() or library.is_symlink():
            copy(library, 'lib/' + library.name)
copy(root / 'lib' / triplet / loader, 'lib/loader')
# Firmware preloads can require a different glibc ABI. Disable the host preload
# file in this private loader only, leaving the system loader untouched.
private_loader = stage / 'lib/loader'
preload_path = b'/etc/ld.so.preload\0'
loader_data = private_loader.read_bytes()
if loader_data.count(preload_path) != 1:
    raise ValueError('Unexpected glibc preload path layout')
private_loader.write_bytes(loader_data.replace(preload_path, bytes(len(preload_path))))
copy(root / 'usr/bin/python3.11', 'usr/bin/python3.11')
copy(root / 'usr/bin/7zz', 'usr/bin/7zz')
ip = next(path for path in (root / 'sbin/ip', root / 'usr/sbin/ip', root / 'bin/ip', root / 'usr/bin/ip')
          if path.is_file() or path.is_symlink())
copy(ip, 'usr/bin/ip')
for path in sorted((root / 'usr/lib/python3.11').rglob('*')):
    if '__pycache__' not in path.parts and path.suffix != '.pyc' and installed(path).is_file():
        copy(path, path.relative_to(root))
copy(root / 'usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf', 'fonts/latin.ttf')
copy(root / 'usr/share/fonts/truetype/wqy/wqy-zenhei.ttc', 'fonts/chinese.ttc')
keymaps = root / 'usr/share/X11/xkb'
for path in sorted(keymaps.rglob('*')):
    if installed(path).is_file():
        copy(path, Path('xkb') / path.relative_to(keymaps))
certs = root / 'usr/share/ca-certificates/mozilla'
(stage / 'ca-certificates.crt').write_bytes(b'\n'.join(p.read_bytes() for p in sorted(certs.glob('*.crt'))))
for path in sorted((root / 'usr/share/doc').iterdir()):
    notice = installed(path) / 'copyright'
    if notice.is_file():
        copy(notice, 'licenses/' + path.name + '.copyright')
records = (stage / 'licenses/debian-packages.tsv').read_text().splitlines()
sources = {tuple(record.split('\t')[2:]) for record in records}
(stage / 'licenses/debian-source-links.txt').write_text(''.join(
    f'https://sources.debian.org/src/{quote(name)}/{quote(version)}/\n'
    for name, version in sorted(sources)))
PY

mv "$work/stage" "$output"
