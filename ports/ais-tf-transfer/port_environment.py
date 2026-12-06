"""Inspect the local PortMaster environment and repair declared shared runtimes."""
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import tempfile
from ctypes.util import find_library
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen
from urllib.parse import urlsplit

from filemanager import BUFFER, RequestError, TEMP_PREFIX
from operation_progress import progress

OFFICIAL = 'https://github.com/PortsMaster/PortMaster-New/releases/'
LEGACY_NAMES = {'dotnet-runtime-8.0.12.squashfs':'dotnet-8.0.12.squashfs'}
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,127}')
DECLARATION = re.compile(r'''^\s*(?:export\s+)?(?:runtime|[\w]+_runtime)\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s;#]+))''', re.M | re.I)
CONFIG_ROOT = Path.home() / '.config'


def note_error(kind, error):
    from datetime import datetime
    try:
        CONFIG_ROOT.mkdir(parents=True, exist_ok=True)
        with (CONFIG_ROOT / 'ais-ports.log').open('a', encoding='utf-8') as log:
            log.write(f'{datetime.now().isoformat(timespec="seconds")} [{kind}] {error}\n')
    except OSError:
        pass


def logs():
    path = CONFIG_ROOT / 'ais-ports.log'
    if not path.is_file():
        return ['尚无失败记录', str(path)]
    with path.open('rb') as data:
        data.seek(max(0, path.stat().st_size - 8192))
        lines = data.read().decode('utf-8', 'replace').splitlines()
    return [str(path), *lines[-48:][::-1]]


def declared(script, folders=()):
    with script.open('rb') as file:
        source = file.read(128 * 1024).decode('utf-8', 'replace')
    names = [next(v for v in match.groups() if v) for match in DECLARATION.finditer(source)]
    for folder in folders:
        try:
            meta_file = folder / 'port.json'
            with meta_file.open('rb') as source:
                attr = json.loads(source.read(65536)).get('attr', {})
            runtime = attr.get('runtime') or []
            names.extend(runtime if isinstance(runtime, list) else [runtime])
        except (OSError, ValueError, AttributeError):
            continue
    return {value if value.endswith('.squashfs') else value+'.squashfs'
            for value in names if isinstance(value, str) and NAME.fullmatch(value)}


@dataclass
class Runtime:
    name: str
    state: str
    users: list


class Environment:
    def __init__(self, files):
        self.files = files
        self.core = files.ports / 'PortMaster'
        self.libs = self.core / 'libs'
        self.arch = platform.machine()

    def system_details(self):
        os_release = {}
        try:
            for line in Path('/etc/os-release').read_text().splitlines():
                key, _, value = line.partition('=')
                os_release[key] = value.strip('"')
        except OSError:
            pass
        return os_release.get('OS_NAME', os_release.get('NAME', '?')), os_release.get('OS_VERSION', os_release.get('VERSION_ID', '?'))

    def core_issues(self):
        if not self.core.is_dir():
            return ['PortMaster 目录缺失']
        checks = {'control.txt': (self.core/'control.txt').is_file(),
                  'PortMaster.sh': os.access(self.core/'PortMaster.sh', os.X_OK),
                  'Harbourmaster / Pugwash': any((self.core/n).is_file() for n in ('harbourmaster','pugwash')),
                  'pylibs / pylibs.zip': (self.core/'pylibs').is_dir() or (self.core/'pylibs.zip').is_file()}
        return [label + ' 缺失或不可用' for label, ok in checks.items() if not ok]

    def summary(self, runtimes, display_size=None):
        system, version = self.system_details()
        core = self.core_issues()
        modules = [n for n in ('zipfile','hashlib','encodings','ssl') if importlib.util.find_spec(n) is None]
        library_names = ('SDL2-2.0', 'SDL2_image-2.0', 'SDL2_mixer-2.0', 'SDL2_ttf-2.0', 'EGL', 'GLESv2')
        system_dirs = [Path(p) for p in ('/usr/lib','/usr/lib64','/lib','/lib64','/usr/lib/aarch64-linux-gnu')]
        libraries = [name for name in library_names if not any(next(p.glob(f'lib{name}.so*'), None)
                     for p in system_dirs) and not find_library(name)]
        missing = [r for r in runtimes if r.state != '可用']
        high = [f'{r.name} · {r.state} · {len(r.users)} 个游戏' for r in missing]
        low = core + (['Python 缺少 ' + '、'.join(modules)] if modules else []) + (
            ['系统库缺少 ' + '、'.join(libraries)] if libraries else [])
        available = shutil.disk_usage(self.files.root).free
        display = '×'.join(map(str, display_size)) if display_size else '未知'
        rows = [f'环境评分 {max(0,100-25*len(high)-2*len(low))}/100',
                *('影响游戏 · '+v for v in high), *('环境问题 · '+v for v in low),
                '系统  '+system+' '+version, '架构  '+self.arch, '显示  '+display,
                'PortMaster  '+str(self.core), 'Runtime  '+str(self.libs)]
        rows += ['Python '+('可用' if not modules else '需要检查'),
                 'SDL2 / GLES '+('可用' if not libraries else '需要检查'),
                 f'游戏声明的 Runtime {len(runtimes)} 项', f'TF 卡剩余 {available/1024**3:.1f} GiB']
        return rows

    def portmaster(self):
        version = '未知'
        try:
            version = (self.core / 'version').read_text().strip() or version
        except OSError:
            pass
        issues = self.core_issues()
        system, _ = self.system_details()
        return ['版本  '+version, '路径  '+str(self.core),
                '状态  '+('需要检查' if issues else '核心正常'), *issues,
                '系统托管 · 通过固件维护 PortMaster 本体' if system in ('AisOS','ROCKNIX','rocknix')
                else '通过当前固件的 PortMaster 管理入口维护本体',
                '共享 Runtime 可在「Runtime 补足」中单独修复']

    def runtimes(self, games):
        used = {}
        for game in games:
            try:
                need = declared(self.files.path(game.path), [self.files.path(p) for p in game.folders])
            except (OSError, RequestError):
                continue
            for name in need:
                used.setdefault(name, []).append(game.name)
        result = []
        for name, users in used.items():
            path = self.libs / name
            try:
                with path.open('rb') as data:
                    ready = data.read(4) == b'hsqs' and path.stat().st_size >= 96
                state = '可用' if ready else '损坏'
            except FileNotFoundError:
                state = '缺失'
            except OSError:
                state = '无法读取'
            result.append(Runtime(name, state, users))
        return sorted(result, key=lambda item: (item.state == '可用', item.name.casefold()))

    def metadata(self, names):
        known = {}
        try:
            with (self.core/'config/runtimes.json').open('rb') as data:
                cached = json.load(data)
            for name in names:
                item = cached.get(name, {}).get('remote', {}).get(self.arch)
                if item:
                    known[name] = item
        except (OSError, ValueError, AttributeError):
            pass
        if any(name not in known for name in names):
            with urlopen(OFFICIAL+'latest/download/ports.json', timeout=18) as response:
                all_items = json.loads(response.read(32*1024*1024))['utils']
            for item in all_items.values():
                if item.get('runtime_name') in names and item.get('runtime_arch') == self.arch:
                    known.setdefault(item['runtime_name'], item)
        return known

    def repair(self, names, report=lambda _:None):
        if not self.core.is_dir():
            raise RequestError(400, '请先通过固件恢复 PortMaster')
        libs = self.libs.relative_to(self.files.root)
        self.files.path(libs.as_posix())
        self.libs.mkdir(exist_ok=True)
        progress('正在读取 Runtime 清单')
        records = self.metadata({LEGACY_NAMES.get(name,name) for name in names})
        errors = []
        for name in names:
            try:
                if not NAME.fullmatch(name) or not name.endswith('.squashfs'):
                    raise ValueError('无效运行库名称')
                asset = LEGACY_NAMES.get(name,name)
                data = records.get(asset)
                if not data:
                    raise ValueError('官方清单未提供当前架构的镜像')
                url, size, md5 = data['url'], int(data['size']), data['md5'].lower()
                parsed = urlsplit(url)
                if not (url.startswith(OFFICIAL+'download/') and parsed.path.rsplit('/',1)[-1] == asset
                        and re.fullmatch('[0-9a-f]{32}',md5) and 96 <= size < 2**32):
                    raise ValueError('运行库清单条目无效')
                if size > shutil.disk_usage(self.libs).free:
                    raise ValueError('TF 卡空间不足')
                with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX, dir=self.libs) as temp:
                    partial = Path(temp)/name
                    cached = self.files.path((libs / asset).as_posix())
                    reused = False
                    if asset != name and cached.is_file():
                        report(f'{asset} · 正在校验本地镜像')
                        try:
                            with cached.open('rb') as response:
                                self.stage_image(response,partial,size,md5,name,report)
                            reused = True
                        except (OSError,ValueError):
                            pass
                    if not reused:
                        with urlopen(url,timeout=25) as response:
                            self.stage_image(response,partial,size,md5,name,report)
                    with self.files.lock:
                        self.files.path((libs / name).as_posix())
                        partial.replace(self.libs/name)
            except (OSError, ValueError, KeyError, RequestError) as exc:
                errors.append(f'{name} · {exc}')
        if errors:
            raise RequestError(400, '；'.join(errors))

    @staticmethod
    def stage_image(source, output, size, md5, name, report):
        digest, received = hashlib.md5(usedforsecurity=False), 0
        with output.open('wb') as target:
            while chunk := source.read(BUFFER):
                if received+len(chunk)>size:
                    raise ValueError('镜像大小超出清单')
                if received==0 and not chunk.startswith(b'hsqs'):
                    raise ValueError('SquashFS 文件头不匹配')
                target.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                progress(f'正在写入 {name}', received, size)
                report(f'{name} · {received*100//size}%')
        if received!=size or digest.hexdigest()!=md5:
            raise ValueError('运行库大小或 MD5 校验失败')
