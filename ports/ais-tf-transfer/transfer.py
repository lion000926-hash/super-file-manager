"""Temporary LAN file manager for the Pocket AIS external TF card."""
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import zipfile
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit
from filemanager import (ARCHIVE_EXT, BUFFER, CARD, FAT_FILE_MAX, IMAGE_EXT, SETTINGS_FILE,
                         TEMP_PREFIX, Files, RequestError, archive_info, components, expand_archive)
from operation_progress import Progress, current as current_progress, progress
from platform_runtime import tool
from port_environment import note_error
from ports_manager import PortLibrary, WORKSPACE

ASSETS = Path(__file__).resolve().parent
PAGE = (ASSETS / 'index.html').read_bytes()
ICONS = (ASSETS / 'icons.svg').read_bytes()
TOOLBOX = (ASSETS / 'toolbox.svg').read_bytes()


class TransferServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, address, root, card=None):
        self.root = root
        self.card = card or Files(root)
        self.ports = PortLibrary(self.card)
        self.device = self.card.device
        self.token = secrets.token_urlsafe(18)
        self.lock = threading.RLock()
        self.connections = set()
        self.active = 0
        self.operations = {}
        super().__init__(address, Handler)

    def process_request(self, request, address):
        with self.lock:
            self.connections.add(request)
        super().process_request(request, address)

    def shutdown_request(self, request):
        with self.lock:
            self.connections.discard(request)
        super().shutdown_request(request)

    def stop(self):
        self.shutdown()
        with self.lock:
            for connection in self.connections:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        self.server_close()

    def path(self, relative, *, root_ok=False):
        return self.card.path(relative, root_ok=root_ok)


class Handler(BaseHTTPRequestHandler):
    timeout = 45

    def log_message(self, *_):
        pass

    def respond(self, status, data=b'', kind='application/json; charset=utf-8', *,
                headers=(), length=None):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                         "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for key, value in headers:
            self.send_header(key, value)
        if length is not None:
            self.send_header('Content-Length', str(length))
        self.end_headers()
        self.started = True
        if data:
            self.wfile.write(data)

    def json(self, value, status=200):
        data = json.dumps(value, ensure_ascii=False).encode()
        self.respond(status, data, length=len(data))

    def authorize(self, write=False):
        host, port = self.server.server_address
        if self.headers.get('Host') != f'{host}:{port}':
            raise RequestError(403, '请通过掌机地址访问')
        if write and self.headers.get('X-AIS-Transfer') != '1':
            raise RequestError(403, '请求来源无效')

    def authenticated(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie', ''))
            ticket = cookie.get('ais_session')
            return bool(ticket and hmac.compare_digest(ticket.value.encode(), self.server.token.encode()))
        except (CookieError, ValueError):
            return False

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)

    def dispatch(self, write):
        self.started = False
        self.uploaded_port = None
        url = urlsplit(self.path)
        progress_key = None
        progress_token = None
        try:
            self.authorize(write)
            if not write and hmac.compare_digest(url.path.encode(), f'/s/{self.server.token}'.encode()):
                self.respond(303, length=0, headers=(
                    ('Location', '/'), ('Set-Cookie',
                     f'ais_session={self.server.token}; Path=/; HttpOnly; SameSite=Lax')))
                return
            if not self.authenticated():
                raise RequestError(401, '会话已失效，请重新扫描掌机上的二维码')
            query = parse_qs(url.query, keep_blank_values=True)
            request_key = self.headers.get('X-AIS-Operation', '')
            if write and request_key:
                if len(request_key) != 32 or any(char not in '0123456789abcdef' for char in request_key):
                    raise RequestError(400, '操作编号无效')
                operation = Progress()
                with self.server.lock:
                    if request_key in self.server.operations:
                        raise RequestError(409, '操作已在进行')
                    self.server.operations[request_key] = operation
                progress_key = request_key
                progress_token = current_progress.set(operation)
            rel = query.get('path', [''])[0]
            dest = query.get('to', [''])[0]
            password = unquote(self.headers.get('X-Archive-Password', ''))
            replace = self.headers.get('X-Archive-Replace') == '1'
            if not write and url.path == '/':
                self.respond(200, PAGE, 'text/html; charset=utf-8', length=len(PAGE))
            elif not write and url.path == '/icons.svg':
                self.respond(200, ICONS, 'image/svg+xml', length=len(ICONS))
            elif not write and url.path == '/toolbox.svg':
                self.respond(200, TOOLBOX, 'image/svg+xml', length=len(TOOLBOX))
            elif not write and url.path == '/api/list':
                self.json(self.server.card.list(rel))
            elif not write and url.path == '/api/trash':
                self.json(self.server.card.trash_list())
            elif not write and url.path == '/api/progress':
                with self.server.lock:
                    operation = self.server.operations.get(query.get('id', [''])[0])
                self.json({'progress': operation.state if operation else None})
            elif not write and url.path == '/api/read':
                self.json(self.server.card.preview(rel, int(query.get('chapter', ['0'])[0])))
            elif not write and url.path == '/api/archive-info':
                self.json(archive_info(self.server.path(rel), password))
            elif not write and url.path == '/api/image':
                self.image(rel)
            elif not write and url.path == '/api/download':
                self.download(rel)
            elif write and url.path in ('/api/upload', '/api/unzip'):
                self.json(self.upload(rel, unzip=url.path == '/api/unzip', password=password, replace=replace))
            elif write and url.path == '/api/upload-install-port':
                parts = components(rel)
                if len(parts) != 1 or Path(parts[0]).suffix.casefold() not in ARCHIVE_EXT:
                    raise RequestError(400, '请选择 ZIP 或 7z 安装包')
                self.json(self.upload(f'{WORKSPACE}/{parts[0]}', install_port=True))
            elif write and url.path in ('/api/mkdir', '/api/delete', '/api/copy', '/api/move', '/api/rename', '/api/extract'):
                self.server.card.change(url.path.rsplit('/', 1)[1], rel, dest, password=password, replace=replace)
                self.json({'ok': True})
            elif write and url.path in ('/api/restore', '/api/purge'):
                self.server.card.trash_action(rel, url.path == '/api/restore')
                self.json({'ok': True})
            elif write and url.path == '/api/empty-trash':
                self.server.card.empty_trash()
                self.json({'ok': True})
            elif write and url.path == '/api/install-port':
                with self.server.lock:
                    self.server.active += 1
                try:
                    result = self.install_port(rel, password=password, replace=replace)
                finally:
                    with self.server.lock:
                        self.server.active -= 1
                self.json(result)
            else:
                raise RequestError(404, '找不到此操作')
        except (ConnectionError, TimeoutError):
            pass
        except RequestError as error:
            if write and url.path in ('/api/install-port', '/api/upload-install-port', '/api/extract', '/api/unzip') and error.status not in (409,422):
                note_error('网页压缩包',str(error))
            if not self.started:
                self.operation_error(str(error), error.status)
        except (OSError, ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile) as error:
            if not self.started:
                self.operation_error(str(error), 400)
        finally:
            if progress_token is not None:
                current_progress.reset(progress_token)
                with self.server.lock:
                    self.server.operations.pop(progress_key, None)

    def operation_error(self, message, status):
        result = {'error': message}
        if self.uploaded_port is not None:
            result['uploaded_path'] = self.uploaded_port
        self.json(result, status)

    def install_port(self, rel, *, password='', replace=False):
        try:
            settings = json.loads(SETTINGS_FILE.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            settings = {}
        delete_source = isinstance(settings, dict) and settings.get('delete_install_package') is True
        result = self.server.ports.install_path(rel, password=password, replace=replace,
                                               delete_source=delete_source)
        return {'ok': True, 'installed': result.installed, 'warning': result.warning}

    def image(self, rel):
        path = self.server.path(rel)
        if path.suffix.casefold() not in IMAGE_EXT:
            raise RequestError(400, '这个文件不支持图片预览')
        with path.open('rb') as data:
            self.respond(200, kind=mimetypes.guess_type(path.name)[0] or 'application/octet-stream',
                         length=os.fstat(data.fileno()).st_size)
            shutil.copyfileobj(data, self.wfile, BUFFER)

    def upload(self, rel, *, unzip=False, install_port=False, password='', replace=False):
        try:
            size = int(self.headers['Content-Length'])
        except (TypeError, ValueError):
            raise RequestError(411, '浏览器未提供文件大小') from None
        if not 0 <= size <= FAT_FILE_MAX:
            raise RequestError(413, '这张 FAT32 卡的单个文件必须小于 4 GiB')
        with self.server.lock:
            target = self.server.path(rel)
            if target.exists() and not (install_port or (unzip and replace)):
                raise RequestError(409, '已存在同名内容')
            if size > shutil.disk_usage(self.server.root).free:
                raise RequestError(507, 'TF 卡空间不足')
            self.server.active += 1
        # Stage on the same card so final publication is one rename.
        try:
            with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX, dir=self.server.root) as stage:
                incoming = Path(stage) / 'upload'
                with incoming.open('wb') as output:
                    remaining = size
                    progress('正在上传', 0, size)
                    while remaining:
                        chunk = self.rfile.read(min(BUFFER, remaining))
                        if not chunk:
                            raise RequestError(400, '上传中断')
                        output.write(chunk)
                        remaining -= len(chunk)
                        progress('正在上传', size - remaining, size)
                if unzip:
                    incoming = expand_archive(incoming, Path(stage) / 'folder',password)
                with self.server.card.lock:
                    target = self.server.path(rel)
                    if install_port:
                        original = target
                        number = 2
                        while target.exists():
                            rel = f'{WORKSPACE}/{original.stem} ({number}){original.suffix}'
                            target = self.server.path(rel)
                            number += 1
                    if target.exists() and not (unzip and replace):
                        raise RequestError(409, '已存在同名内容')
                    target.parent.mkdir(parents=True, exist_ok=True)
                    old = self.server.card.change('delete',rel) if unzip and replace and target.exists() else None
                    try:
                        incoming.rename(target)
                    except OSError:
                        if old:
                            self.server.card.trash_action(old,True)
                        raise
                    if install_port:
                        self.uploaded_port = rel
                        return self.install_port(rel)
        finally:
            with self.server.lock:
                self.server.active -= 1
        return {'ok': True}

    def download(self, rel):
        with self.server.lock:
            target = self.server.path(rel)
            info = target.stat()
            folder = stat.S_ISDIR(info.st_mode)
            self.server.active += 1
        try:
            filename = target.name + '.zip' if folder else target.name
            headers = (('Content-Disposition', "attachment; filename*=UTF-8''" + quote(filename, safe='')),)
            if folder:
                self.respond(200, kind='application/zip', headers=headers)
                with zipfile.ZipFile(self.wfile, 'w', compression=zipfile.ZIP_STORED) as archive:
                    for base, directories, files in os.walk(target):
                        base = Path(base)
                        directories[:] = [n for n in directories if not n.casefold().startswith(TEMP_PREFIX)
                                          and self.transferable(base / n, stat.S_ISDIR)]
                        archive.write(base, base.relative_to(target.parent).as_posix())
                        for name in files:
                            entry = base / name
                            if self.transferable(entry, stat.S_ISREG):
                                archive.write(entry, entry.relative_to(target.parent).as_posix())
            else:
                with target.open('rb') as data:
                    self.respond(200, kind=mimetypes.guess_type(filename)[0] or 'application/octet-stream',
                                 length=os.fstat(data.fileno()).st_size, headers=headers)
                    shutil.copyfileobj(data, self.wfile, BUFFER)
        finally:
            with self.server.lock:
                self.server.active -= 1

    def transferable(self, path, check):
        info = path.lstat()
        return info.st_dev == self.server.device and check(info.st_mode)


def lan_address():
    ip = tool('ip', bundled='ip')
    if not ip:
        raise RuntimeError('Missing the ip command.')
    interfaces = sorted(Path('/sys/class/net').iterdir(), key=lambda dev: not dev.name.startswith('wl'))
    for interface in interfaces:
        if interface.name in ('lo', 'gadget'):
            continue
        if (interface / 'operstate').read_text().strip() != 'up':
            continue
        output = subprocess.check_output([*ip, '-4', 'addr', 'show', 'dev', interface.name], text=True)
        address = re.search(r'^\s+inet ([0-9.]+)/\d+.*\bscope global\b', output, re.MULTILINE)
        if address:
            return address[1]
    raise RuntimeError('Connect the handheld to Wi-Fi first.')
