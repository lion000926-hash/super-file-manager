"""Resolve the optional bundled tools and the storage backing the Ports folder."""

import os
import re
import shutil
from pathlib import Path

APP = Path(__file__).resolve().parent
PORTS = APP.parent
ROMS = PORTS.parent
RUNTIME = Path(value) if (value := os.environ.get('SUPERFM_RUNTIME')) else None
if RUNTIME:
    # The private interpreter has already initialized its library search path.
    os.environ.pop('PYTHONHOME', None)


def tool(*names, bundled):
    if RUNTIME:
        return [str(RUNTIME / 'lib/loader'), '--library-path', str(RUNTIME / 'lib'),
                str(RUNTIME / 'usr/bin' / bundled)]
    executable = next((path for name in names if (path := shutil.which(name))), None)
    return [executable] if executable else []


def mount_points():
    with open('/proc/self/mountinfo', encoding='utf-8', errors='surrogateescape') as data:
        return {Path(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), line.split()[4]))
                for line in data if len(line.split()) > 4}


def storage_mount(root):
    mounts = mount_points()
    for path in (root, *root.parents):
        if path != Path('/') and path in mounts:
            return path
    if root.is_dir() and root.name.casefold() in {'roms', 'roms2'} and Path('/') in mounts:
        return Path('/')
    return None
