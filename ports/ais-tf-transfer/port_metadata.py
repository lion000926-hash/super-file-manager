"""Read and publish EmulationStation-compatible Ports game metadata."""
import json
import os
import re
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

PORT_PREFIX = re.compile(r'^/(?:storage/roms/|storage/games-external/|userdata/roms/|roms2?/|mnt/[^/]+/(?:roms/)?|opt/[^/]+/)?ports/', re.I)
IMAGE_EXT = {'.png', '.jpg', '.jpeg', '.webp', '.bmp'}
MEDIA_TAGS = ('image', 'thumbnail', 'cover', 'marquee', 'video', 'manual', 'directory', 'folder')
METADATA_LIMIT = 4 * 1024 * 1024
COVER_FOLDERS = ('images', 'downloaded_images', 'covers', 'boxart', 'imgs', 'artwork', 'media')


def relative_path(raw):
    if not raw:
        return None
    value = raw.strip().replace('\\', '/')
    if value.startswith('/'):
        prefix = PORT_PREFIX.match(value)
        if not prefix:
            return None
        value = value[prefix.end():]
    path = PurePosixPath(value)
    if not path.parts or '..' in path.parts:
        return None
    return path


def game_list(path, *, strict=False):
    if not path.is_file():
        return ET.Element('gameList')
    try:
        with path.open('rb') as source:
            raw = source.read(METADATA_LIMIT + 1)
        if len(raw) > METADATA_LIMIT:
            raise ValueError('gamelist.xml 超过处理大小上限')
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        root = ET.fromstring(raw, parser=parser)
        if root.tag != 'gameList':
            raise ValueError('gamelist.xml 缺少 gameList 根节点')
        return root
    except (ET.ParseError, ValueError) as error:
        if strict:
            raise ValueError(f'gamelist.xml 无法更新：{error}') from error
        return ET.Element('gameList')


def matching_game(tree, folder, launcher):
    target = launcher.relative_to(folder).as_posix().casefold()
    match = []
    for node in tree.findall('game'):
        listed = relative_path(node.findtext('path'))
        if listed:
            if listed.as_posix().casefold() == target:
                return node
            if listed.name.casefold() == launcher.name.casefold():
                match.append(node)
    return match[0] if len(match) == 1 else None


def local_media(root, path):
    relative = relative_path(path)
    if relative is None:
        return None
    media = root.joinpath(*relative.parts)
    return media if media.is_file() and not media.is_symlink() else None


def frontend_path(root, value):
    if not value or not value.strip() or '://' in value:
        return None
    path = Path(os.path.expandvars(value.strip())).expanduser()
    return (path if path.is_absolute() else root / path).resolve()


def rom_relative(path, root):
    path, root = path.resolve(), root.resolve()
    if path.is_relative_to(root):
        return path.relative_to(root)
    # Some firmwares mount the same TF filesystem at both /roms and a storage path.
    for parent in path.parents:
        try:
            if parent.samefile(root):
                return path.relative_to(parent)
        except OSError:
            continue
    return None


def frontend_config_dirs():
    home = Path.home()
    config = Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config')
    return tuple(dict.fromkeys((config / 'emulationstation', home / '.emulationstation',
                                Path('/storage/.config/emulationstation'),
                                Path('/userdata/system/configs/emulationstation'),
                                Path('/usr/config/emulationstation'), Path('/usr/share/emulationstation'),
                                Path('/etc/emulationstation'))))


@dataclass(frozen=True)
class FrontendLibrary:
    root: Path
    gamelist: Path

    def launcher_path(self, value):
        path = frontend_path(self.root, value)
        return rom_relative(path, self.root) if path is not None else None

    def row(self, tree, launcher):
        relative = rom_relative(launcher, self.root)
        if relative is None:
            return None
        target = relative.as_posix().casefold()
        return next((row for row in tree.findall('game')
                     if (path := self.launcher_path(row.findtext('path'))) is not None
                     and path.as_posix().casefold() == target), None)

    def image_path(self, row):
        image = frontend_path(self.root, row.findtext('image')) if row is not None else None
        return image if image is not None and image.suffix.casefold() in IMAGE_EXT else None

    def cover_path(self, tree, launcher, suffix):
        own_image = self.image_path(self.row(tree, launcher))
        if own_image is not None:
            # Keep manually chosen art and restore a missing file in the same folder.
            return own_image if own_image.is_file() else own_image.with_suffix(suffix)
        directories = Counter()
        for row in tree.findall('game'):
            path = self.launcher_path(row.findtext('path'))
            image = self.image_path(row)
            if path is not None and image is not None and image.parent.is_dir():
                directories[image.parent] += 1
        if directories:
            folder = directories.most_common(1)[0][0]
        else:
            folder = next((self.root / name for name in COVER_FOLDERS if (self.root / name).is_dir()),
                          self.root / 'images')
        return folder / (launcher.stem + suffix)

    def image_reference(self, path):
        relative = rom_relative(path, self.root)
        return './' + relative.as_posix() if relative is not None else path.as_posix()


def frontend_library(launcher, fallback_root, *, configs=None):
    """Find the configured EmulationStation system which contains this launcher."""
    configs = frontend_config_dirs() if configs is None else configs
    root, system = fallback_root, fallback_root.name.casefold()
    for directory in configs:
        matches = []
        for config in (*sorted(directory.glob('es_systems_*.cfg')), directory / 'es_systems.cfg'):
            try:
                systems = ET.parse(config).getroot().findall('system')
            except (OSError, ET.ParseError):
                continue
            for entry in systems:
                name = entry.findtext('name', '').strip()
                path = frontend_path(directory, entry.findtext('path'))
                extensions = entry.findtext('extension', '').casefold().split()
                if not name or Path(name).name != name or name in ('.', '..') or path is None:
                    continue
                if extensions and launcher.suffix.casefold() not in extensions:
                    continue
                relative = rom_relative(launcher, path)
                if relative is not None:
                    matches.append((len(relative.parts), not name.casefold().startswith('ports'), path, name))
        if matches:
            _, _, root, system = min(matches, key=lambda match: match[:2])
            break
    local = root / 'gamelist.xml'
    if local.is_file():
        return FrontendLibrary(root, local.resolve())
    for directory in configs:
        candidate = directory / 'gamelists' / system / 'gamelist.xml'
        if candidate.is_file():
            return FrontendLibrary(root, candidate.resolve())
    return FrontendLibrary(root, local)


def normalized_name(name):
    return ''.join(char.casefold() for char in name if char.isalnum())


def read_port_manifest(folder):
    try:
        with (folder / 'port.json').open('rb') as source:
            manifest = json.loads(source.read(65536))
        return manifest if isinstance(manifest, dict) else {}
    except (OSError, ValueError):
        return {}


def package_cover(root, script, folders, tree, single):
    row = matching_game(tree, root, script)
    if row is not None:
        for tag in ('image', 'thumbnail', 'cover', 'marquee'):
            file = local_media(root, row.findtext(tag))
            if file and file.suffix.casefold() in IMAGE_EXT:
                return file
    for folder in folders:
        attr = read_port_manifest(folder).get('attr') or {}
        images = attr.get('image') if isinstance(attr, dict) else None
        if not isinstance(images, dict):
            continue
        for field in ('covers', 'names', 'thumbnail'):
            names = images.get(field) or []
            for name in names if isinstance(names, list) else [names]:
                if isinstance(name, str):
                    file = local_media(folder, name)
                    if file and file.suffix.casefold() in IMAGE_EXT:
                        return file
    candidates = {}
    basename = normalized_name(script.stem)
    for search in dict.fromkeys((*folders, script.parent, root) if single else (*folders, script.parent)):
        if not search.is_relative_to(root):
            continue
        for base, dirs, files in os.walk(search):
            base = Path(base)
            depth = len(base.relative_to(search).parts)
            inside = any(base.is_relative_to(p) for p in folders)
            if depth >= 2:
                dirs.clear()
            else:
                dirs[:] = [d for d in dirs if not d.startswith('.') and
                           (inside or d.casefold() in ('images', 'imgs', 'media', 'artwork', 'covers'))]
            for name in files:
                file = base / name
                if file.suffix.casefold() not in IMAGE_EXT or file.is_symlink():
                    continue
                stem = normalized_name(file.stem)
                if stem == basename:
                    score = 120
                elif stem in (basename + 'cover', basename + 'boxart'):
                    score = 110
                elif (inside or single and (base == script.parent or base.name.casefold() in
                      ('images', 'imgs', 'media', 'artwork', 'covers'))) and stem in (
                        'cover', 'boxart', 'folder', 'front', 'icon', 'screenshot', 'thumbnail'):
                    score = {'cover': 96, 'boxart': 94, 'front': 92, 'folder': 88, 'icon': 76,
                             'thumbnail': 74, 'screenshot': 65}[stem]
                else:
                    continue
                candidates[file] = max(candidates.get(file, 0), score - depth)
    return min(candidates, key=lambda p: (-candidates[p], p.as_posix().casefold()), default=None)


def package_title(root, script, folders, tree):
    row = matching_game(tree, root, script)
    if row is not None and row.findtext('name', '').strip():
        return row.findtext('name').strip()
    for directory in (*folders, script.parent):
        attr = read_port_manifest(directory).get('attr') or {}
        title = attr.get('title') if isinstance(attr, dict) else None
        if isinstance(title, str) and title.strip():
            return title.strip()
    return script.stem


def stage_game_list(path, output, records, *, library=None):
    existing = game_list(path, strict=True)
    by_path = {}
    for row in existing.findall('game'):
        relative = (library.launcher_path(row.findtext('path')) if library else
                    relative_path(row.findtext('path')))
        if relative:
            by_path.setdefault(relative.as_posix().casefold(), row)
    new = []
    updated = False
    for launcher, title, image in records:
        row = by_path.get(launcher.casefold())
        was_present = row is not None
        if row is None:
            row = ET.Element('game')
            ET.SubElement(row, 'path').text = './' + launcher
            ET.SubElement(row, 'name').text = title
            new.append(row)
        elif not row.findtext('name', '').strip():
            name = row.find('name')
            if name is None:
                name = ET.SubElement(row, 'name')
            name.text = title
            updated = True
        image_ref = (image if library else './' + image) if image else None
        if image_ref and row.findtext('image') != image_ref:
            cover = row.find('image')
            if cover is None:
                cover = ET.SubElement(row, 'image')
            cover.text = image_ref
            updated = updated or was_present
    if path.is_file() and not updated:
        original = path.read_bytes()
        closing = b'</gameList>'
        if original.count(closing) == 1:
            for row in new:
                ET.indent(row, space='\t', level=1)
            addition = b''.join(b'\t' + ET.tostring(row, encoding='utf-8') + b'\n' for row in new)
            output.write_bytes(original.replace(closing, addition + closing))
            return
    existing.extend(new)
    ET.indent(existing, space='\t')
    ET.ElementTree(existing).write(output, encoding='utf-8', xml_declaration=True)


def install_launcher_cover(ports, launcher, cover, *, configs=None, previous_covers=()):
    """Publish a bundled launcher cover the first time the app starts."""
    launcher = ports / launcher
    if not launcher.is_file():
        raise FileNotFoundError(launcher)
    library = frontend_library(launcher, ports, configs=configs)
    gamelist = library.gamelist
    previous = gamelist.read_bytes() if gamelist.is_file() else None
    tree = game_list(gamelist, strict=True)
    row = library.row(tree, launcher)
    image = library.image_path(row)

    def is_previous(path):
        if not path.is_file() or path.suffix.casefold() != cover.suffix.casefold():
            return False
        size = path.stat().st_size
        return (any(size == previous_size for previous_size, _ in previous_covers)
                and (size, sha256(path.read_bytes()).hexdigest()) in previous_covers)

    if image is not None and image.is_file() and row.findtext('name', '').strip() and not is_previous(image):
        return False
    destination = library.cover_path(tree, launcher, cover.suffix)
    if destination.exists() and not destination.is_file():
        raise ValueError(f'封面路径已被目录占用：{destination}')
    relative = rom_relative(launcher, library.root).as_posix()
    image_ref = library.image_reference(destination)
    with tempfile.TemporaryDirectory(prefix='.ais-transfer-', dir=gamelist.parent) as temporary:
        pending = Path(temporary) / 'gamelist.xml'
        stage_game_list(gamelist, pending, [(relative, launcher.stem, image_ref)], library=library)
        if (gamelist.read_bytes() if gamelist.is_file() else None) != previous:
            raise ValueError('游戏列表正在更新，请下次启动时重试')
        if not destination.is_file() or is_previous(destination):
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='.ais-transfer-', dir=destination.parent) as image_stage:
                pending_image = Path(image_stage) / 'cover'
                shutil.copyfile(cover, pending_image)
                if not destination.exists() or is_previous(destination):
                    pending_image.replace(destination)
        pending.replace(gamelist)
    return True


def install_bundled_cover():
    asset = Path(__file__).resolve().with_name('cover.png')
    previous = (
        (40539, 'ff6fdf4dae3c81656e5a89ed18f0b36dfa609549ac0692ff72bd3d5e84f86729'),
        (556613, '00ec2ef5f07e274cf730f8168edd8e817b51f76cab399759931a97682ed7c4a3'),
    )
    return install_launcher_cover(asset.parent.parent, '超级文件管理器.sh', asset, previous_covers=previous)
