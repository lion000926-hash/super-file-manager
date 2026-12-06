"""Package the app and both private runtimes into one Ports install ZIP."""

import argparse
import os
import stat
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def add_file(archive, source, name, executable=False):
    info = ZipInfo.from_file(source, name)
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
    info.compress_type = ZIP_DEFLATED
    with source.open('rb') as data, archive.open(info, 'w') as member:
        copyfileobj(data, member)


def package(runtime_root, output):
    root = Path(__file__).resolve().parents[1]
    files = [(root / name, name, False) for name in ('LICENSE', 'README.md')]
    for path in sorted((root / 'ports').rglob('*')):
        relative = path.relative_to(root)
        if path.is_file() and not {'runtime', '__pycache__'}.intersection(relative.parts):
            files.append((path, relative.as_posix(), path.suffix == '.sh'))

    common = {'fonts/latin.ttf', 'fonts/chinese.ttc', 'ca-certificates.crt'}
    common.update(path.relative_to(runtime_root / 'arm64').as_posix()
                  for path in (runtime_root / 'arm64/xkb').rglob('*') if path.is_file())
    for relative in sorted(common):
        source = runtime_root / 'arm64' / relative
        files.append((source, f'ports/ais-tf-transfer/runtime/common/{relative}', False))
    for arch, machine in (('arm64', 183), ('armhf', 40)):
        runtime = runtime_root / arch
        for name in ('lib/loader', 'usr/bin/python3.11', 'usr/bin/7zz', 'usr/bin/ip'):
            with (runtime / name).open('rb') as data:
                header = data.read(20)
            if header[:4] != b'\x7fELF' or int.from_bytes(header[18:20], 'little') != machine:
                raise ValueError(f'{arch}: invalid {name}')
        for path in sorted(runtime.rglob('*')):
            if path.is_symlink():
                raise ValueError(f'TF-card ZIP requires flattened library links: {path}')
            if path.is_file():
                relative = path.relative_to(runtime).as_posix()
                if relative in common:
                    continue
                name = f'ports/ais-tf-transfer/runtime/{arch}/{relative}'
                executable = relative == 'lib/loader' or relative.startswith('usr/bin/')
                files.append((path, name, executable))

    with NamedTemporaryFile(dir=output.parent, suffix='.zip', delete=False) as handle:
        temporary = Path(handle.name)
    try:
        with ZipFile(temporary, 'w') as archive:
            for source, name, executable in files:
                add_file(archive, source, name, executable)
        with ZipFile(temporary) as archive:
            invalid = archive.testzip()
            if invalid:
                raise ValueError(f'ZIP verification failed: {invalid}')
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runtime_root', type=Path)
    parser.add_argument('output_zip', type=Path)
    args = parser.parse_args()
    package(args.runtime_root, args.output_zip)
