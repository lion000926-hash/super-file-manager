"""Shared TF card operations and previews for the handheld and browser."""
import ctypes as C
import json
import os
import posixpath
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import threading
import uuid
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zlib import crc32

from operation_progress import progress
from platform_runtime import PORTS, ROMS, mount_points, storage_mount, tool

CARD = ROMS
SETTINGS_FILE = Path.home() / '.config/ais-tf-transfer-ui.json'
TEMP_PREFIX = '.ais-transfer-'
FAT_FILE_MAX = 2**32 - 1
BUFFER = 1024 * 1024
INVALID = re.compile(r'[<>:"\\|?*\x00-\x1f]')
TEXT_EXT = {'.txt', '.md', '.log', '.ini', '.cfg', '.json', '.xml', '.csv', '.sh', '.m3u', '.py', '.lua'}
IMAGE_EXT = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'}
ARCHIVE_EXT = {'.zip', '.7z'}
PREVIEW_LIMIT = 1024 * 1024


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def copy_with_progress(data, output, advance):
    while chunk := data.read(BUFFER):
        output.write(chunk)
        advance(len(chunk))


def copying(paths, label):
    def regular_size(path):
        info = path.lstat()
        return info.st_size if stat.S_ISREG(info.st_mode) else 0

    progress(label + ' · 正在计算大小')
    total = sum(sum(regular_size(entry) for entry in path.rglob('*')) if path.is_dir()
                else regular_size(path) for path in paths)
    done = 0
    progress(label, done, total)

    def advance(size):
        nonlocal done
        done += size
        progress(label, done, total)

    def copy(source, target):
        with open(source, 'rb') as data, open(target, 'wb') as output:
            copy_with_progress(data, output, advance)
        shutil.copystat(source, target)
        return target

    return copy


def archive_7z(source, action, password='', output=None):
    command = tool('7za', '7z', '7zz', bundled='7zz')
    if not command:
        raise RequestError(503, '本机缺少 7z 解包工具')
    command.extend([action, '-sccUTF-8', '-p' + password])
    command.extend(['-slt'] if action == 'l' else ['-y', '-o' + str(output), '-bso0', '-bsp0'])
    result = subprocess.run([*command, '--', str(source)], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, encoding='utf-8', errors='replace',
                            env=dict(os.environ,LC_ALL='en_US.UTF-8'))
    if result.returncode:
        error = (result.stdout + result.stderr).casefold()
        if 'password' in error or 'encrypted' in error:
            raise RequestError(422, '需要解包密码或密码错误')
        raise RequestError(400, '7z 无法读取或解包此文件')
    if action == 'x':
        return None
    _, boundary, entries = result.stdout.partition('----------')
    if not boundary:
        raise RequestError(400, '7z 未返回可识别的文件清单')
    files = []
    for block in entries.strip().split('\n\n'):
        if not block:
            continue
        fields = dict(line.split(' = ',1) for line in block.splitlines() if ' = ' in line)
        name = fields.get('Path','').rstrip('/')
        if not components(name) or fields.get('Symbolic Link') or fields.get('Hard Link') or (
                re.search(r'\bl[rwx-]{9}\b',fields.get('Attributes',''))):
            raise RequestError(400, '压缩包含有特殊文件或无效路径')
        files.append({'path':name,'size':int(fields.get('Size') or 0),'encrypted':fields.get('Encrypted')=='+'})
    if not files:
        raise RequestError(400, '压缩包为空')
    return files


def components(relative):
    parts = relative.split('/') if relative else []
    if any(not p or p in ('.', '..') or p.endswith(('.', ' ')) or INVALID.search(p)
           or p.casefold().startswith(TEMP_PREFIX) for p in parts):
        raise RequestError(400, '文件名或路径无效')
    return parts


def decode_gb18030(raw):
    try:
        return raw.decode('gb18030')
    except LookupError:
        libc = C.CDLL(None)
        pointer = C.POINTER(C.c_void_p)
        count = C.POINTER(C.c_size_t)
        libc.iconv_open.argtypes = (C.c_char_p, C.c_char_p)
        libc.iconv_open.restype = C.c_void_p
        libc.iconv.argtypes = (C.c_void_p, pointer, count, pointer, count)
        libc.iconv.restype = C.c_size_t
        libc.iconv_close.argtypes = (C.c_void_p,)
        invalid = C.c_void_p(-1).value
        converter = libc.iconv_open(b'UTF-8', b'GB18030')
        if converter == invalid:
            raise ValueError('GB18030 解码不可用') from None
        source = C.create_string_buffer(raw)
        output = C.create_string_buffer(len(raw) * 4 + 8)
        src, dst = C.c_void_p(C.addressof(source)), C.c_void_p(C.addressof(output))
        left, space = C.c_size_t(len(raw)), C.c_size_t(len(output))
        try:
            if libc.iconv(converter, C.byref(src), C.byref(left), C.byref(dst), C.byref(space)) == C.c_size_t(-1).value:
                raise ValueError('无效的 GB18030 字节')
            return output.raw[:len(output) - space.value].decode('utf-8')
        finally:
            libc.iconv_close(converter)


def text_decode(raw):
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw.decode('utf-16', errors='replace')
    try:
        return raw.decode('utf-8-sig')
    except UnicodeError:
        try:
            return decode_gb18030(raw)
        except (ValueError, UnicodeError):
            return raw.decode('utf-8', errors='replace')


def zip_name(info):
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode('cp437')
    extra = info.extra
    while len(extra) >= 4:
        tag, size = struct.unpack_from('<HH', extra)
        field, extra = extra[4:4 + size], extra[4 + size:]
        if tag == 0x7075 and len(field) >= 5 and field[0] == 1 and crc32(raw) == int.from_bytes(field[1:5], 'little'):
            try:
                return field[5:].decode('utf-8')
            except UnicodeError:
                break
    try:
        return raw.decode('utf-8')
    except UnicodeError:
        if any(0x2500 <= ord(char) <= 0x259f for char in info.filename):
            try:
                return decode_gb18030(raw)
            except (ValueError, UnicodeError):
                pass
    return info.filename


def archive_info(source, password=''):
    if zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as archive:
            entries = [{'path':zip_name(info),'size':info.file_size,'encrypted':bool(info.flag_bits & 1)}
                       for info in archive.infolist()]
    else:
        entries = archive_7z(source,'l',password)
    return {'count':len(entries),'bytes':sum(e['size'] for e in entries),
            'encrypted':any(e['encrypted'] for e in entries),'entries':entries[:120]}


def expand_archive(source, folder, password=''):
    progress('正在读取压缩包')
    if not zipfile.is_zipfile(source):
        return expand_7z(source, folder, password)
    with zipfile.ZipFile(source) as archive:
        use_7z = any(i.compress_type not in (0,8,12,14) for i in archive.infolist())
    if use_7z:
        return expand_7z(source, folder, password)
    return expand_zip(source, folder, password)


def expand_7z(source, folder, password):
    entries = archive_7z(source,'l',password)
    if any(e['encrypted'] for e in entries) and not password:
        raise RequestError(422, '需要解包密码')
    wanted = 0
    normalized = set()
    for entry in entries:
        key = entry['path'].casefold()
        if key in normalized or not 0 <= entry['size'] <= FAT_FILE_MAX:
            raise RequestError(400, '压缩包存在同名条目或超过 FAT32 的单文件上限')
        normalized.add(key)
        wanted += entry['size']
    if wanted > shutil.disk_usage(folder.parent).free:
        raise RequestError(507, 'TF 卡空间不足，无法解包')
    folder.mkdir()
    progress('正在解压 7z')
    archive_7z(source,'x',password,folder)
    for item in sorted(folder.rglob('*'), key=lambda p:len(p.parts), reverse=True):
        if item.is_symlink():
            raise RequestError(400,'压缩包含特殊文件')
        if '__MACOSX' in item.relative_to(folder).parts or item.name.startswith('._') or item.name == '.DS_Store':
            if item.is_dir():
                item.rmdir()
            else:
                item.unlink()
    return folder


def expand_zip(source, folder, password=''):
    folder.mkdir()
    with zipfile.ZipFile(source) as packed:
        entries = []
        used = set()
        for item in packed.infolist():
            name = zip_name(item).rstrip('/')
            parts = components(name)
            if not parts:
                raise RequestError(400, 'ZIP 内有空路径')
            if '__MACOSX' in parts or parts[-1].startswith('._') or parts[-1] == '.DS_Store':
                continue
            key = name.casefold()
            if key in used:
                raise RequestError(409, 'ZIP 内有同名路径')
            used.add(key)
            mode = stat.S_IFMT(item.external_attr >> 16)
            if mode not in (0, stat.S_IFDIR, stat.S_IFREG) or item.file_size > FAT_FILE_MAX:
                raise RequestError(400, 'ZIP 包含特殊文件或超过 FAT32 大小限制')
            entries.append((item, parts))
        total = sum(item.file_size for item, _ in entries)
        if total > shutil.disk_usage(folder).free:
            raise RequestError(507, 'TF 卡空间不足，无法解包')
        done = 0
        progress('正在解压', done, total)

        def advance(size):
            nonlocal done
            done += size
            progress('正在解压', done, total)

        for item, parts in entries:
            target = folder.joinpath(*parts)
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with packed.open(item,pwd=password.encode() or None) as data, target.open('xb') as out:
                        copy_with_progress(data, out, advance)
                    executable = (item.external_attr >> 16) & 0o111 if item.create_system == 3 else 0
                    if executable:
                        target.chmod(target.stat().st_mode | executable)
                except RuntimeError as exc:
                    if item.flag_bits & 1:
                        raise RequestError(422,'需要解包密码或密码错误') from exc
                    raise
    return folder


class ReaderHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'head'):
            self.hidden += 1
        if tag == 'br' and not self.hidden:
            self.lines.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'head') and self.hidden:
            self.hidden -= 1
        elif tag in ('p', 'div', 'section', 'li', 'h1', 'h2', 'h3', 'h4') and not self.hidden:
            self.lines.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.lines.append(re.sub(r'\s+', ' ', data))


def read_section(path, chapter):
    if path.suffix.casefold() != '.epub':
        with path.open('rb') as handle:
            data = handle.read(PREVIEW_LIMIT + 1)
        return {'text': text_decode(data[:PREVIEW_LIMIT]), 'chapter': 0, 'chapters': 1,
                'limited': len(data) > PREVIEW_LIMIT}
    with zipfile.ZipFile(path) as book:
        def member(name):
            with book.open(name) as handle:
                return handle.read(PREVIEW_LIMIT)
        container = ET.fromstring(member('META-INF/container.xml'))
        package_name = container.find('.//{*}rootfile').attrib['full-path']
        package = ET.fromstring(member(package_name))
        manifest = {e.attrib['id']: e for e in package.findall('.//{*}manifest/{*}item')}

        def resolve(base, href):
            return posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(href.split('#', 1)[0])))

        spine = package.find('.//{*}spine')
        chapters = [resolve(package_name, manifest[key].attrib['href'])
                    for entry in spine.findall('{*}itemref') if (key := entry.attrib.get('idref')) in manifest]
        if not chapters:
            raise RequestError(400, 'EPUB 没有可读章节')
        chapter = min(max(chapter, 0), len(chapters) - 1)
        name = chapters[chapter]
        labels = {}
        nav = next((item for item in manifest.values() if 'nav' in item.get('properties', '').split()), None)
        ncx = manifest.get(spine.get('toc'))
        try:
            if nav is not None:
                nav_path = resolve(package_name, nav.attrib['href'])
                navigation = ET.fromstring(member(nav_path))
                toc = next((node for node in navigation.iter() if node.tag.rsplit('}', 1)[-1] == 'nav'
                            and node.get('{http://www.idpf.org/2007/ops}type') == 'toc'), navigation)
                for link in toc.findall('.//{*}a'):
                    if link.get('href'):
                        labels.setdefault(resolve(nav_path, link.attrib['href']), ''.join(link.itertext()).strip())
            elif ncx is not None:
                nav_path = resolve(package_name, ncx.attrib['href'])
                for point in ET.fromstring(member(nav_path)).findall('.//{*}navPoint'):
                    content = point.find('{*}content')
                    title = point.findtext('{*}navLabel/{*}text', '').strip()
                    if content is not None and content.get('src') and title:
                        labels.setdefault(resolve(nav_path, content.attrib['src']), title)
        except (KeyError, ET.ParseError):
            pass
        reader = ReaderHTML()
        reader.feed(text_decode(member(name)))
        return {'text': '\n'.join(line.strip() for line in ''.join(reader.lines).splitlines() if line.strip()),
                'chapter': chapter, 'chapters': len(chapters), 'limited': book.getinfo(name).file_size > PREVIEW_LIMIT,
                'contents': [labels.get(item) or f'第 {i + 1} 章' for i, item in enumerate(chapters)]}


class Files:
    def __init__(self, root):
        self.root = root.resolve()
        self.mount = storage_mount(self.root)
        self.ports = PORTS if PORTS.parent == self.root else self.root / 'ports'
        self.device = root.stat().st_dev
        self.lock = threading.RLock()
        self.trash = root / (TEMP_PREFIX + 'trash')

    def path(self, relative, *, root_ok=False):
        parts = components(relative)
        if not parts and not root_ok:
            raise RequestError(400, '请选择文件或文件夹')
        if self.mount not in mount_points() or self.root.stat().st_dev != self.device:
            raise RequestError(503, 'TF 卡已断开')
        value = self.root
        for part in parts:
            value = value / part
            try:
                info = value.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or info.st_dev != self.device:
                raise RequestError(403, '路径不在 TF 卡内')
        return value

    def list(self, rel):
        with self.lock:
            folder = self.path(rel, root_ok=True)
            entries = []
            for entry in folder.iterdir():
                if entry.name.casefold().startswith(TEMP_PREFIX):
                    continue
                try:
                    info = entry.lstat()
                except FileNotFoundError:
                    continue
                if info.st_dev == self.device and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                    entries.append({'name': entry.name, 'dir': stat.S_ISDIR(info.st_mode),
                                    'size': info.st_size, 'mtime': info.st_mtime})
            return {'files': sorted(entries, key=lambda f: (not f['dir'], f['name'].casefold())),
                    'free': shutil.disk_usage(folder).free}

    def available(self, rel):
        target = self.path(rel)
        if target.exists():
            raise RequestError(409, '已存在同名内容')
        return target

    def change(self, action, rel, destination='', *, password='', replace=False):
        label = {'mkdir': '正在新建文件夹', 'copy': '正在复制', 'move': '正在移动',
                 'rename': '正在重命名', 'delete': '正在移到回收站', 'extract': '正在准备解压'}.get(action)
        progress(label or '正在处理')
        with self.lock:
            source = self.path(rel)
            if action == 'mkdir':
                self.available(rel).mkdir()
            elif action in ('copy', 'move', 'rename'):
                target = self.available(destination)
                if source.is_dir() and source in target.parents:
                    raise RequestError(400, '不能把文件夹放进自身')
                if action == 'copy':
                    copy = copying([source], label)
                    with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX, dir=self.root) as temporary:
                        staged = Path(temporary) / 'item'
                        if source.is_dir():
                            shutil.copytree(source, staged, symlinks=True, copy_function=copy)
                        else:
                            copy(source, staged)
                        staged.rename(target)
                else:
                    source.rename(target)
            elif action == 'delete':
                if not source.exists():
                    raise RequestError(404, '文件不存在')
                self.trash.mkdir(exist_ok=True)
                item = self.trash / uuid.uuid4().hex
                item.mkdir()
                try:
                    (item / 'info.json').write_text(json.dumps({'path': rel, 'dir': source.is_dir()}), encoding='utf-8')
                    source.rename(item / 'item')
                except OSError:
                    shutil.rmtree(item)
                    raise
                return item.name
            elif action == 'extract':
                target = self.path(destination)
                if target.exists() and not replace:
                    raise RequestError(409, '已存在同名内容')
                with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX, dir=self.root) as temporary:
                    prepared = expand_archive(source, Path(temporary) / 'folder', password)
                    backup = self.change('delete',destination) if target.exists() else None
                    try:
                        progress('正在保存解压结果')
                        prepared.rename(target)
                    except OSError:
                        if backup:
                            self.trash_action(backup,True)
                        raise
            else:
                raise RequestError(400, '未知操作')

    def trash_list(self):
        with self.lock:
            self.path('', root_ok=True)
            if not self.trash.is_dir():
                return []
            entries = []
            for folder in self.trash.iterdir():
                if (folder / 'item').exists():
                    data = json.loads((folder / 'info.json').read_text(encoding='utf-8'))
                    entries.append(dict(data, id=folder.name, mtime=folder.stat().st_mtime))
            return sorted(entries, key=lambda entry: entry['mtime'], reverse=True)

    def trash_action(self, key, restore):
        progress('正在恢复文件' if restore else '正在永久删除')
        if not re.fullmatch('[a-f0-9]{32}', key):
            raise RequestError(400, '回收站条目无效')
        with self.lock:
            self.path('', root_ok=True)
            folder = self.trash / key
            if restore:
                data = json.loads((folder / 'info.json').read_text(encoding='utf-8'))
                target = self.available(data['path'])
                target.parent.mkdir(parents=True, exist_ok=True)
                (folder / 'item').rename(target)
            shutil.rmtree(folder)

    def empty_trash(self):
        progress('正在清空回收站')
        with self.lock:
            self.path('', root_ok=True)
            try:
                info = self.trash.lstat()
            except FileNotFoundError:
                return
            if not stat.S_ISDIR(info.st_mode) or info.st_dev != self.device or self.trash.is_mount():
                raise RequestError(403, '回收站路径无效')
            contents = list(self.trash.iterdir())
            for index, item in enumerate(contents):
                progress('正在清空回收站', index, len(contents))
                if item.is_dir() and not item.is_symlink():
                    shutil.rmtree(item)
                else:
                    item.unlink()
            self.trash.rmdir()

    def preview(self, rel, chapter=0):
        with self.lock:
            path = self.path(rel)
            if not path.is_file() or path.suffix.casefold() not in TEXT_EXT | {'.epub'}:
                raise RequestError(400, '这个文件不支持阅读预览')
            try:
                return read_section(path, chapter)
            except (KeyError, AttributeError, ET.ParseError, zipfile.BadZipFile) as exc:
                raise RequestError(400, 'EPUB 目录格式无效') from exc
