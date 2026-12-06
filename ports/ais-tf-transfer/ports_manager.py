"""Manage Ports packages and infer their data folders without running launchers."""
import re
import os
import shlex
import shutil
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from filemanager import ARCHIVE_EXT, RequestError, TEMP_PREFIX, copying, expand_archive, text_decode
from operation_progress import progress
from port_metadata import (MEDIA_TAGS, PORT_PREFIX, game_list, matching_game, read_port_manifest,
                           frontend_library, frontend_path, package_cover, package_title,
                           relative_path, rom_relative, stage_game_list)

WORKSPACE = 'portsgamer'
SYSTEM_ITEMS = {'portmaster', 'portmaster.sh', 'images', 'media', 'imgs', '_saves',
                'gamelist.xml', '.assets', '超级文件管理器.sh', 'ais-tf-transfer',
                'covers', 'artwork', 'screenshots', 'runtimes', 'runtime'}
DATA_VARS = {'GAMEDIR', 'GAMEDIRECTORY', 'PORTDIR', 'GAME_DIR', 'PORT_DIR',
             'APPDIR', 'APP_DIR', 'BASEDIR', 'BASE_DIR', 'BASE', 'ROOTDIR', 'DOOMDIR'}
ASSIGNMENT = re.compile(r'^\s*(?:export\s+|local\s+)?([A-Za-z_]\w*)=(.*)$')
PORT_HEADER = re.compile(r'^\s*#\s*PORTMASTER:\s*([^,]+),\s*(.+?)\s*$', re.I)
SHELL_DELIMITERS = re.compile(r'''\\.|"(?:\\.|[^"\\])*"|'[^']*'|`(?:\\.|[^`\\])*`|[();#]''')
VAR = re.compile(r'\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)')
DIRNAME = re.compile(r'''\$\(\s*dirname\s+(?:--\s+)?["']?\$\{?0\}?["']?\s*\)''')
CD_PWD = re.compile(r'''\$\(\s*(?:CDPATH=\s+)?cd\s+(?:--\s+)?(.+?)\s*(?:2>/dev/null\s*)?&&\s*pwd(?:\s+-[LP])?\s*\)''')
LAUNCHER_BASE = '/__launcher_dir__'


@dataclass
class Game:
    path: str
    name: str
    folders: tuple = ()
    archive: bool = False
    evidence: str = ''


@dataclass
class InstallResult:
    installed: int
    warning: str = ''


def name_allowed(path):
    name = path.name.casefold()
    return not (name in SYSTEM_ITEMS or name.startswith(('.', 'gmloader')))


def path_expression(raw, variables):
    raw = DIRNAME.sub(LAUNCHER_BASE, raw)
    raw = CD_PWD.sub(lambda m: m[1].strip().strip('"\''), raw)
    raw = raw.strip().strip('"\'')
    raw = VAR.sub(lambda m: variables.get(m[1] or m[2], m[0]), raw)
    if not raw or '$' in raw or '`' in raw or raw.startswith('~'):
        return ''
    return raw.replace('\\ ', ' ')


def shell_statements(line):
    """Split commands on unquoted semicolons outside subshells."""
    start = depth = 0
    for match in SHELL_DELIMITERS.finditer(line):
        char = match[0]
        if char == '#' and (match.start() == 0 or line[match.start() - 1] in ' \t;'):
            line = line[:match.start()]
            break
        if char == '(':
            depth += 1
        elif char == ')':
            depth = max(0, depth - 1)
        elif char == ';' and depth == 0:
            yield line[start:match.start()].strip()
            start = match.end()
    yield line[start:].strip()


def infer_folders(script, fallback=None, *, missing=False):
    """Collect existing sibling data roots reached by a launcher's path expressions."""
    relative_to = script.parent
    variables = {'directory': 'storage/roms', 'romdir': '/storage/roms', 'ROMS': '/storage/roms'}
    found = {}
    with script.open('rb') as handle:
        lines = text_decode(handle.read(128 * 1024)).splitlines()

    def record(expr):
        if not expr:
            return
        alias = PORT_PREFIX.match(expr)
        if alias:
            name = PurePosixPath(expr[alias.end():]).parts
        elif expr.startswith(LAUNCHER_BASE + '/'):
            name = PurePosixPath(expr[len(LAUNCHER_BASE) + 1:]).parts
        elif not expr.startswith('/'):
            name = PurePosixPath(expr).parts
        else:
            return
        if not name or any(part == '..' for part in name):
            return
        folder = relative_to / name[0]
        if not folder.is_dir() and alias and fallback is not None:
            folder = fallback / name[0]
        if name_allowed(folder) and not folder.is_symlink() and (not folder.exists() if missing else folder.is_dir()):
            found[folder] = None

    for source in lines:
        header = PORT_HEADER.match(source)
        if header and header[2].casefold() == script.name.casefold():
            name = header[1].strip()
            record(name[:-4] if name.casefold().endswith('.zip') else name)

    for line in (statement for source in lines for statement in shell_statements(source)):
        match = ASSIGNMENT.match(line)
        if match:
            variable, value = match.groups()
            for separator in (' #', ' ||', ' &&'):
                if separator in value and '$(' not in value:
                    value = value.split(separator, 1)[0]
            current = path_expression(value, variables)
            if current:
                variables[variable] = current
                if variable.upper() in DATA_VARS:
                    record(current)
            continue
        if line.startswith(('cd ', 'exec ', 'bash ', 'sh ', './', '"./', '$')):
            try:
                args = shlex.split(line, comments=True)
            except ValueError:
                continue
            if not args:
                continue
            if args[0] == 'cd':
                index = 2 if len(args) > 1 and args[1] == '--' else 1
            elif args[0] in ('exec', 'bash', 'sh'):
                index = 1
            else:
                index = 0
            if len(args) > index:
                record(path_expression(args[index], variables))
    return tuple(found)


def manifest_folders(launcher, root):
    declared = {}
    for parent in dict.fromkeys((launcher.parent, root)):
        for folder in parent.iterdir():
            if not (name_allowed(folder) and folder.is_dir() and not folder.is_symlink()):
                continue
            items = read_port_manifest(folder).get('items') or []
            if not isinstance(items, list):
                continue
            names = {p.name.casefold() for item in items if isinstance(item, str) and (p := relative_path(item))}
            if {launcher.name.casefold(), folder.name.casefold()} <= names:
                declared[folder] = None
    return tuple(declared)


def game_folders(launcher, root, metadata):
    folders = infer_folders(launcher, root)
    if folders:
        return folders, '启动脚本'
    for parent in dict.fromkeys((launcher.parent, root)):
        same_name = next((p for p in parent.iterdir() if p.name.casefold() == launcher.stem.casefold()
                          and name_allowed(p) and p.is_dir() and not p.is_symlink()), None)
        if same_name:
            return (same_name,), '同名文件夹'
    row = matching_game(metadata, root, launcher)
    if row is None:
        return (), ''
    found = {}
    for tag in MEDIA_TAGS:
        path = relative_path(row.findtext(tag))
        if path is None or (len(path.parts) < 2 and tag not in ('folder', 'directory')):
            continue
        for parent in dict.fromkeys((root, launcher.parent)):
            value = parent.joinpath(*path.parts)
            if not value.exists():
                continue
            base = launcher.parent if value.is_relative_to(launcher.parent) and value != launcher.parent else root
            first = value.relative_to(base).parts[0]
            folder = base / first
            if name_allowed(folder) and folder.is_dir() and not folder.is_symlink():
                found[folder] = None
                break
    if not found:
        listed = relative_path(row.findtext('path'))
        if listed and len(listed.parts) > 1 and root.joinpath(*listed.parts) == launcher and name_allowed(launcher.parent):
            found[launcher.parent] = None
    return tuple(found), 'gamelist' if found else ''


def scripts_under(folder, metadata):
    """Scan launchers at the top and in one display wrapper, not through game data."""
    direct = [item for item in folder.iterdir() if name_allowed(item)]
    for item in direct:
        if item.is_file() and item.suffix.casefold() == '.sh':
            yield item
        elif item.is_dir() and not item.is_symlink():
            scoped = game_list(item / 'gamelist.xml')
            for child in item.iterdir():
                if not (child.is_file() and child.suffix.casefold() == '.sh' and name_allowed(child)):
                    continue
                if game_folders(child, folder, metadata)[0] or game_folders(child, item, scoped)[0]:
                    yield child


class PortLibrary:
    def __init__(self, files):
        self.files = files
        self.workspace = files.root / WORKSPACE
        self.installed = files.ports

    def ensure_workspace(self):
        with self.files.lock:
            self.files.path(WORKSPACE).mkdir(exist_ok=True)

    def metadata_library(self, launcher=None):
        return frontend_library(launcher or self.installed / '__ports__.sh', self.installed)

    def scan(self, installed=False):
        with self.files.lock:
            root = self.files.path(self.installed.name if installed else WORKSPACE)
            if not root.is_dir():
                return []
            metadata = game_list(self.metadata_library().gamelist if installed else root / 'gamelist.xml')
            candidates = []
            for launcher in scripts_under(root, metadata):
                folders, evidence = game_folders(launcher, root, metadata)
                if not folders and launcher.parent != root:
                    scoped = game_list(launcher.parent / 'gamelist.xml')
                    folders, evidence = game_folders(launcher, launcher.parent, scoped)
                if installed and evidence != '启动脚本':
                    declared = manifest_folders(launcher, root)
                    if declared:
                        folders, evidence = declared, 'port.json'
                candidates.append(Game(launcher.relative_to(self.files.root).as_posix(), launcher.stem,
                                       tuple(p.relative_to(self.files.root).as_posix() for p in folders), evidence=evidence))
            if not installed:
                for path in root.iterdir():
                    if name_allowed(path) and path.is_file() and path.suffix.casefold() in ARCHIVE_EXT:
                        candidates.append(Game(str(path.relative_to(self.files.root)), path.stem, archive=True))
            return sorted(candidates, key=lambda game: (game.name.casefold(), game.path))

    def install_path(self, relative, *, password='', replace=False, delete_source=False):
        path = self.files.path(relative)
        if path.suffix.casefold() not in ARCHIVE_EXT | {'.sh'} or not path.is_file():
            raise RequestError(400, '请选择 ZIP、7z 或 .sh 启动脚本')
        return self.install(Game(relative, path.stem, archive=path.suffix.casefold() in ARCHIVE_EXT),
                            password=password, replace=replace, delete_source=delete_source)

    def install(self, game, *, password='', replace=False, delete_source=False):
        progress('正在准备安装')
        with (self.files.lock, tempfile.TemporaryDirectory(prefix=TEMP_PREFIX, dir=self.files.root) as stage,
              ExitStack() as staging):
            source = self.files.path(game.path)
            if not source.is_relative_to(self.workspace):
                raise RequestError(400, '请选择 portsgamer 中的安装包')
            temp = Path(stage)
            if game.archive:
                unpacked = expand_archive(source, temp / 'unpacked', password)
                children = [p for p in unpacked.iterdir() if name_allowed(p)]
                root = children[0] if len(children) == 1 and children[0].is_dir() else unpacked
                metadata_root = root if (root / 'gamelist.xml').is_file() else unpacked
                metadata = game_list(metadata_root / 'gamelist.xml')
                launchers = list(scripts_under(root, metadata))
            else:
                root = metadata_root = source.parent
                metadata = game_list(root / 'gamelist.xml')
                launchers = [source]
            if not launchers:
                raise RequestError(400, '安装包中未找到 Ports 启动脚本')

            progress('正在识别启动脚本和数据目录')
            objects = {}
            associations = {}
            for launcher in launchers:
                folders, evidence = game_folders(launcher, root, metadata)
                if evidence != '启动脚本':
                    folders = manifest_folders(launcher, root) or folders
                folders = tuple(p for p in folders if not any(item.is_relative_to(p) for item in launchers))
                associations[launcher] = folders
                for item in (launcher, *folders):
                    sibling = objects.setdefault(item.name.casefold(), item)
                    if sibling != item:
                        raise RequestError(409, '安装包包含同名文件或目录')
            if game.archive:
                unlinked = [p for p in root.iterdir()
                            if p.is_dir() and name_allowed(p) and p not in objects.values()
                            and not any(p in launcher.parents for launcher in launchers)]
                if unlinked:
                    raise RequestError(400, '未确认以下数据目录的归属：' + '、'.join(p.name for p in unlinked))

            self.files.path(self.installed.name).mkdir(exist_ok=True)
            plan = [(item, self.files.path(self.installed.name + '/' + item.name)) for item in objects.values()]
            collisions = {str(dest.relative_to(self.files.root)):dest for _,dest in plan if dest.exists()}
            if collisions and not replace:
                raise RequestError(409, '同名内容：' + '、'.join(collisions))
            if collisions:
                launch_names = {p.name.casefold() for p in launchers}
                for existing in self.scan(installed=True):
                    if Path(existing.path).name.casefold() not in launch_names and any(
                            folder in collisions for folder in existing.folders):
                        raise RequestError(409, '覆盖范围包含其他游戏共用的目录')
            staged_files = []
            if not game.archive:
                ready = temp / 'ready'
                ready.mkdir()
                copy = copying(objects.values(), '正在复制安装文件')
            for item, destination in plan:
                staged = item
                if not game.archive:
                    staged = ready / item.name
                    if item.is_dir():
                        shutil.copytree(item, staged, symlinks=True, copy_function=copy)
                    else:
                        copy(item, staged)
                if staged.is_file() and staged.suffix.casefold() == '.sh':
                    staged.chmod(staged.stat().st_mode | 0o111)
                staged_files.append((staged, destination))

            records = []
            library = self.metadata_library(self.installed / launchers[0].name)
            gamelist = library.gamelist
            previous = gamelist.read_bytes() if gamelist.is_file() else None
            existing = game_list(gamelist, strict=True)
            progress('正在查找封面')
            for launcher, folders in associations.items():
                title = package_title(metadata_root, launcher, folders, metadata)
                cover = package_cover(metadata_root, launcher, folders, metadata,
                                      len(launchers) == 1 and root != self.workspace)
                installed_launcher = self.installed / launcher.name
                image = None
                if cover:
                    destination = library.cover_path(existing, installed_launcher, cover.suffix.casefold())
                    if not destination.exists():
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        directory = staging.enter_context(
                            tempfile.TemporaryDirectory(prefix=TEMP_PREFIX, dir=destination.parent))
                        staged = Path(directory) / 'cover'
                        shutil.copy2(cover, staged)
                        staged_files.append((staged, destination))
                    if not destination.exists() or destination.is_file():
                        image = library.image_reference(destination)
                relative = rom_relative(installed_launcher, library.root).as_posix()
                records.append((relative, title, image))

            directory = staging.enter_context(tempfile.TemporaryDirectory(prefix=TEMP_PREFIX, dir=gamelist.parent))
            pending = Path(directory) / 'gamelist.xml'
            progress('正在更新游戏列表')
            stage_game_list(gamelist, pending, records, library=library)
            moved, backups = [], []
            replacements = {destination: relative for relative, destination in collisions.items()}
            try:
                for index, (item, destination) in enumerate(staged_files):
                    progress('正在写入 Ports', index, len(staged_files) + 1)
                    if destination.exists():
                        key = replacements.get(destination)
                        if key is None:
                            raise RequestError(409, '安装期间出现同名内容')
                        backups.append(self.files.change('delete',key))
                    item.rename(destination)
                    moved.append((item, destination))
                if (gamelist.read_bytes() if gamelist.exists() else None) != previous:
                    raise RequestError(409, '游戏列表在安装期间有改动，请重新安装')
                pending.replace(gamelist)
            except (OSError, RequestError):
                for item, destination in reversed(moved):
                    destination.rename(item)
                for key in reversed(backups):
                    self.files.trash_action(key,True)
                raise
            if game.archive and delete_source:
                progress('正在删除已安装的压缩包')
                try:
                    source.unlink()
                except OSError as error:
                    return InstallResult(len(launchers), '安装成功，但未能删除安装包：' + str(error))
            return InstallResult(len(launchers))

    def details(self, game, *, load_cover=True):
        import json
        from xml.etree import ElementTree as ET
        script = self.files.path(game.path)
        folders = tuple(self.files.path(p) for p in game.folders)
        root = self.installed
        library = self.metadata_library(script)
        tree = game_list(library.gamelist)
        row = library.row(tree, script)
        title = row.findtext('name') if row is not None else None
        description = row.findtext('desc') if row is not None else None
        cover = next((image for tag in ('image','thumbnail','cover') if row is not None
                      and (image:=frontend_path(library.root, row.findtext(tag))) and image.is_file()), None)
        category = '应用' if any(v in game.name.casefold() for v in
                   ('app manager','mreader','在线商店','超级文件管理器','播放器','theme master','风扇','色温','工具')) else '游戏'
        for folder in folders:
            try:
                with (folder/'port.json').open('rb') as source:
                    attr=json.loads(source.read(65536)).get('attr',{})
                title=title or attr.get('title')
                description=description or attr.get('desc')
                if attr.get('type') in ('app','application'):
                    category='应用'
            except (OSError, ValueError, AttributeError):
                pass
            if not description:
                try:
                    with (folder/'gameinfo.xml').open('rb') as source:
                        info=ET.fromstring(source.read(65536))
                    description=info.findtext('desc') or info.findtext('.//desc') or description
                except (OSError, ET.ParseError):
                    pass
        if load_cover:
            cover = cover or package_cover(root,script,folders,tree,False)
        return {'title':title or game.name,'desc':description or '暂无简介','cover':cover,'category':category}

    def batch_plan(self, selection, games):
        choices = set(selection)
        result = []
        covers = {}
        library = self.metadata_library()
        data = game_list(library.gamelist)
        for entry in games:
            record = library.row(data, self.files.path(entry.path))
            cover = library.image_path(record)
            if cover and cover.is_file() and cover.parent.name.casefold() in ('images','imgs','media'):
                relative = rom_relative(cover, self.files.root)
                if relative is not None:
                    covers.setdefault(relative.as_posix(),set()).add(entry.path)
        active = [(PurePosixPath(game.path.casefold()), tuple(PurePosixPath(folder.casefold()) for folder in game.folders))
                  for game in games if game.path not in choices]
        retained = set()
        removable = set()
        for game in games:
            if game.path not in choices:
                continue
            result.append(game.path)
            for value in game.folders:
                folder = PurePosixPath(value.casefold())
                shared = any(script.is_relative_to(folder) or any(
                    other.is_relative_to(folder) or folder.is_relative_to(other) for other in folders
                ) for script, folders in active)
                if shared:
                    retained.add(value)
                else:
                    removable.add(folder)
                    result.append(value)
        result.extend(path for path, owners in covers.items() if owners <= choices)
        # One recycle entry for a directory already includes all files inside it.
        unique = {}
        for path in result:
            unique.setdefault(path.casefold(), path)
        paths = tuple(path for key, path in unique.items()
                      if not any(folder in PurePosixPath(key).parents for folder in removable))
        return paths, tuple(sorted(retained))

    def leftovers(self, games):
        if not self.installed.is_dir():
            return []
        used = {p for game in games for p in (game.path,*game.folders)}
        library = self.metadata_library()
        data = game_list(library.gamelist)
        for game in data.findall('game'):
            for tag in MEDIA_TAGS:
                path = frontend_path(library.root, game.findtext(tag))
                if path is not None and (rel := rom_relative(path, self.files.root)) is not None:
                    used.add(rel.as_posix())
        recognized = {Path(game.path).stem.casefold() for game in games}
        items=[]
        for game in games:
            if not game.folders and infer_folders(self.files.path(game.path),self.installed,missing=True):
                items.append((game.path,'疑似缺少数据的启动脚本'))
        for base, directories, files in os.walk(self.installed):
            base=Path(base)
            depth=len(base.relative_to(self.installed).parts)
            if depth>=3:
                directories.clear()
            else:
                directories[:] = [d for d in directories if not d.casefold().startswith(('gmloader','portmaster',TEMP_PREFIX))]
            for entry in (base/name for name in files):
                rel=str(entry.relative_to(self.files.root))
                if entry.name.startswith('._'):
                    items.append((rel,'AppleDouble 残留'))
                elif base.name.casefold() in ('images','imgs','media') and rel not in used and entry.stem.casefold() not in recognized:
                    items.append((rel,'疑似无主媒体'))
        if games and all(game.folders and game.evidence == '启动脚本' for game in games):
            for entry in self.installed.iterdir():
                relative=str(entry.relative_to(self.files.root))
                if entry.is_dir() and name_allowed(entry) and not any(p==relative or p.startswith(relative+'/') for p in used):
                    items.append((relative,'疑似无主数据目录'))
        return sorted(items)

    def recycle(self, paths):
        trashed = []
        with self.files.lock:
            try:
                for path in paths:
                    trashed.append(self.files.change('delete',path))
            except (OSError, RequestError):
                for key in reversed(trashed):
                    self.files.trash_action(key,True)
                raise

    def uninstall_many(self, selection, expected):
        with self.files.lock:
            current, _ = self.batch_plan(selection, self.scan(installed=True))
            if current != expected:
                raise RequestError(409,'游戏文件或归属已变化，请重新确认')
            self.recycle(current)

