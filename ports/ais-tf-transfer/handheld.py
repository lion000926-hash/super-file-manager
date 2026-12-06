"""Controller navigation for the TF manager and its reader."""
import json
import string
import threading
import time
import unicodedata
from pathlib import Path

from filemanager import ARCHIVE_EXT, IMAGE_EXT, SETTINGS_FILE, TEXT_EXT, RequestError, archive_info
from motion import EFFECTS, SPEEDS
from operation_progress import Progress, current as current_progress, progress
from port_environment import Environment, logs, note_error
from ports_manager import InstallResult, PortLibrary, WORKSPACE

THEMES = {
    'dark': ((15, 24, 36), (25, 38, 54), (233, 241, 250), (166, 188, 209), (105, 199, 227), (33, 68, 87)),
    'light': ((243, 248, 250), (255, 255, 255), (24, 45, 58), (71, 96, 111), (0, 105, 136), (205, 233, 241)),
    'red': ((253, 243, 245), (255, 250, 251), (77, 29, 43), (121, 66, 82), (161, 37, 73), (249, 212, 224)),
    'orange': ((254, 245, 235), (255, 251, 246), (75, 38, 23), (124, 76, 45), (154, 69, 24), (252, 220, 193)),
    'yellow': ((254, 249, 228), (255, 253, 243), (64, 48, 15), (103, 82, 37), (133, 91, 6), (249, 231, 158)),
    'green': ((240, 248, 237), (250, 253, 248), (29, 62, 34), (64, 101, 66), (42, 111, 58), (208, 235, 202)),
    'cyan': ((236, 249, 248), (248, 255, 254), (20, 61, 63), (54, 102, 104), (0, 112, 114), (196, 235, 232)),
    'blue': ((239, 246, 255), (249, 252, 255), (26, 49, 85), (61, 92, 137), (30, 92, 164), (204, 224, 250)),
    'violet': ((247, 241, 254), (253, 249, 255), (57, 35, 80), (94, 71, 123), (108, 66, 161), (230, 213, 250)),
}
CONFIG = SETTINGS_FILE
KEYS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_. '
PASSWORD_KEYS = KEYS + ''.join(key for key in string.punctuation if key not in KEYS)
NAVIGATION = (('files', 'folder', 'TF 卡 / ROMS', '浏览掌机里的文件'),
              ('qr', 'network', '局域网管理工具', '扫码上传、下载和管理文件'),
              ('settings', 'settings', '设置', '自定义你的管理器'),
              ('about', 'info', '关于软件', '版本、作者和捐赠'),
              ('trash', 'trash', '回收站', '恢复文件或清空回收站'),
              ('portsgamer', 'package', 'Ports 游戏管理', '安装和管理 TF 卡上的游戏'))
THEME_NAMES = (('dark', '深色'), ('light', '浅色'), ('red', '红色'),
               ('orange', '橙色'), ('yellow', '黄色'), ('green', '绿色'),
               ('cyan', '青色'), ('blue', '蓝色'), ('violet', '紫色'))
SETTINGS_PAGES = {'settings', 'themes', 'effects'}
TOGGLE_SETTINGS = (('swap_xy', '交换 X/Y 键'), ('swap_ab', '交换 A/B 键'),
                   ('delete_install_package', '安装后删除安装包'))
PORT_SECTIONS = (
    ('port_pending','待安装','ZIP / 7z / 启动脚本','package'),
    ('port_installed','已安装','详情与批量管理','folder'),
    ('port_environment','环境检测','系统库、Python 和运行状态','settings'),
    ('port_runtime','Runtime 补足','检查和修复所需依赖','package'),
    ('port_master','PortMaster 状态','核心版本和固件维护方式','info'),
    ('port_filter','筛选与诊断','筛选游戏和应用，查看故障记录','file'),
)
PORT_PAGES = {'portsgamer','port_detail','port_batch','port_leftovers'} | {row[0] for row in PORT_SECTIONS}
AUXILIARY_PAGES = SETTINGS_PAGES | PORT_PAGES | {'about', 'trash'}
PORT_FILTERS = ('全部','游戏','应用')


def human_size(size):
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if size < 1024 or unit == 'GiB':
            return f'{size:.1f} {unit}' if unit != 'B' else f'{size} B'
        size /= 1024


def joined(directory, name):
    return f'{directory}/{name}' if directory else name


def kind(name, is_dir=False):
    suffix = Path(name).suffix.casefold()
    if is_dir:
        return 'folder'
    if suffix in IMAGE_EXT:
        return 'image'
    if suffix in TEXT_EXT | {'.epub'}:
        return 'book'
    return 'zip' if suffix in ARCHIVE_EXT else 'file'


def wrap_text(text, columns):
    for row in text.expandtabs(4).splitlines():
        start = width = 0
        for index, char in enumerate(row):
            char_width = 2 if unicodedata.east_asian_width(char) in 'WFA' else 1
            if width + char_width > columns:
                yield row[start:index]
                start, width = index, 0
            width += char_width
        yield row[start:]


class Handheld:
    def __init__(self, card, *, display_size=None):
        self.card = card
        self.display_size = display_size
        self.ports = PortLibrary(card) if card else None
        self.environment = Environment(card) if card else None
        self.port_header = 0
        self.port_filter = 0
        self.port_selection = set()
        self.detail_game = None
        self.detail_cursor = 0
        self.info_lines = []
        self.info_back = 'files'
        self.launch_path = None
        self.job_followup = None
        self.preview_return = 'files'
        self.directory = ''
        self.entries = []
        self.selected = set()
        self.clipboard = None
        self.cursor = 0
        self.mode = 'files'
        self.free = 0
        self.navigation = None
        self.return_view = 'files'
        self.theme_choice = 0
        self.settings_choice = 0
        self.swap_xy = self.swap_ab = False
        self.delete_install_package = False
        self.effect_choice = 1
        self.speed_choice = 0
        self.effect_row = 0
        self.effect = 'fade-in'
        self.speed = 1.0
        self.exit_choice = None
        self.notice = ''
        self.job = None
        self.operation = None
        self.operation_started = 0
        self.done = None
        self.modal = None
        self.theme = 'dark'
        self.bookmarks = {}
        self.text_size = 23
        if self.ports:
            try:
                self.ports.ensure_workspace()
            except (OSError, ValueError) as exc:
                self.notice = str(exc)
        try:
            saved = json.loads(CONFIG.read_text(encoding='utf-8'))
            if not isinstance(saved, dict):
                saved = {}
            if saved.get('theme') in THEMES:
                self.theme = saved['theme']
            if saved.get('effect') in dict(EFFECTS):
                self.effect = saved['effect']
            if saved.get('speed') in SPEEDS:
                self.speed = saved['speed']
            if saved.get('port_filter') in (0,1,2):
                self.port_filter=saved['port_filter']
            if isinstance(saved.get('bookmarks'), dict):
                self.bookmarks = saved['bookmarks']
            self.swap_xy = saved.get('swap_xy') is True
            self.swap_ab = saved.get('swap_ab') is True
            self.delete_install_package = saved.get('delete_install_package') is True
        except (OSError, ValueError):
            pass

    def save(self):
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        temporary = CONFIG.with_suffix('.tmp')
        temporary.write_text(json.dumps({'theme': self.theme, 'effect': self.effect, 'speed': self.speed,
                                         'bookmarks': self.bookmarks, 'port_filter':self.port_filter,
                                         'swap_xy': self.swap_xy, 'swap_ab': self.swap_ab,
                                         'delete_install_package': self.delete_install_package}, ensure_ascii=False),
                             encoding='utf-8')
        temporary.replace(CONFIG)

    def controller_key(self, key):
        if self.swap_xy and key in ('X', 'Y'):
            return 'Y' if key == 'X' else 'X'
        if self.swap_ab and key in ('A', 'B'):
            return 'B' if key == 'A' else 'A'
        return key

    def set_theme(self):
        self.theme = THEME_NAMES[self.theme_choice][0]
        self.save()

    def scene(self):
        location = self.directory if self.mode == 'files' else (
            (self.preview_rel, self.section['chapter'], self.page) if self.mode == 'reader' else
            self.preview_path if self.mode == 'image' else self.port_filter if self.mode == 'port_installed' else None)
        return (self.mode, location, self.navigation is not None, self.modal['type'] if self.modal else None,
                self.exit_choice is not None, self.theme, self.effect, self.speed)

    def refresh(self, top=False):
        if self.mode == 'trash':
            self.entries = self.card.trash_list()
        elif self.mode in PORT_PAGES:
            if self.mode == 'port_detail' and self.detail_game:
                self.detail = self.ports.details(self.detail_game)
                self.detail_runtime = self.environment.runtimes([self.detail_game])
                self.detail_cursor = min(self.detail_cursor, len(self.detail_actions()) - 1)
            elif self.mode in ('port_pending','port_installed','port_batch','port_leftovers','port_runtime','port_environment'):
                if self.mode == 'port_pending':
                    self.entries = self.ports.scan()
                else:
                    games = self.ports.scan(installed=True)
                    if self.mode in ('port_installed','port_batch'):
                        target = PORT_FILTERS[self.port_filter] if self.port_filter else ''
                        self.entries = [g for g in games if not target or self.ports.details(g,load_cover=False)['category']==target]
                    elif self.mode == 'port_leftovers':
                        self.entries = self.ports.leftovers(games)
                    else:
                        self.entries = self.environment.runtimes(games)
                        if self.mode == 'port_environment':
                            self.entries = self.environment.summary(self.entries, self.display_size)
            elif self.mode == 'port_master':
                self.entries = self.environment.portmaster()
            elif self.mode == 'port_filter':
                self.entries = [PORT_FILTERS[self.port_filter], *logs()]
            elif self.mode == 'portsgamer':
                self.entries = []
        else:
            data = self.card.list(self.directory)
            self.entries, self.free = data['files'], data['free']
        self.cursor = 0 if top else max(0, min(self.cursor, len(self.entries) - 1))
        self.selected.clear()

    def start_job(self, action):
        self.notice = '正在处理…'
        self.operation = Progress()
        self.operation_started = time.monotonic()
        def run():
            token = current_progress.set(self.operation)
            try:
                result = action()
                progress('操作完成', 1, 1)
                self.done = (result.warning or f'已安装 {result.installed} 项，游戏列表已更新'
                             if isinstance(result, InstallResult) else '操作完成')
            except Exception as exc:
                self.done = str(exc)
                if not isinstance(exc,RequestError) or exc.status not in (409,422):
                    note_error(self.mode,str(exc))
            finally:
                current_progress.reset(token)
        self.job = threading.Thread(target=run)
        self.job.start()

    def update(self):
        if self.done is None or time.monotonic() - self.operation_started < .24:
            return False
        self.job.join()
        self.job = None
        self.operation = None
        self.notice, self.done = self.done, None
        try:
            if self.card:
                self.refresh()
        except (OSError, ValueError, RequestError) as exc:
            self.notice = str(exc)
        if self.job_followup:
            followup, self.job_followup = self.job_followup, None
            followup()
        return True

    def targets(self):
        if self.selected:
            return sorted(self.selected)
        if self.entries:
            return [joined(self.directory, self.entries[self.cursor]['name'])]
        return []

    def action_menu(self):
        actions = []
        targets = self.targets()
        if self.mode == 'trash':
            if self.entries:
                key = self.entries[self.cursor]['id']
                actions = [('恢复文件', self.restore_prompt),
                           ('永久删除', lambda: self.confirm('永久删除所选内容？',
                            lambda: self.card.trash_action(key, False))),
                           ('清空回收站', self.empty_trash_prompt)]
        else:
            actions = [('新建文件夹', lambda: self.keyboard('', lambda name: self.card.change('mkdir', joined(self.directory, name))))]
            if targets:
                actions.extend([
                    ('复制', lambda: self.hold('copy', targets)),
                    ('剪切', lambda: self.hold('move', targets)),
                    ('删除', lambda: self.confirm(f'将 {len(targets)} 项移到回收站？',
                     lambda: self.delete(targets)))])
            if self.clipboard:
                mode, pending = self.clipboard
                actions.insert(0, (f'粘贴 {len(pending)} 项', lambda: self.start_job(lambda: self.paste(mode, pending))))
            if len(targets) == 1:
                source = targets[0]
                path = Path(source)
                actions.append(('重命名', lambda: self.keyboard(path.name, lambda name: self.card.change(
                    'rename', source, joined(self.directory, name)))))
                if path.suffix.casefold() in ARCHIVE_EXT:
                    actions.append(('预览压缩包', lambda: self.start_job(self.archive_task(
                        lambda pw, overwrite:self.show_archive(source,pw)))))
                    actions.append(('解压压缩包', lambda: self.start_job(self.archive_task(
                        lambda pw, overwrite:self.card.change('extract',source,joined(self.directory,path.stem),
                                                               password=pw,replace=overwrite)))))
        if actions:
            self.modal = {'type': 'menu', 'items': actions, 'cursor': 0}

    def browse(self, directory):
        self.mode, self.directory = 'files', directory
        self.refresh(top=True)

    def game_actions(self):
        if not self.entries:
            return
        game = self.entries[self.cursor]
        actions = []
        if self.mode == 'port_installed':
            actions.append(('卸载并移到回收站', lambda: self.uninstall_prompt({game.path}, game.name)))
        else:
            if game.archive:
                actions.append(('预览压缩包', lambda: self.start_job(self.archive_task(
                    lambda pw,overwrite:self.show_archive(game.path,pw)))))
            actions.append(('安装到 Ports', lambda: self.confirm(
                '安装 ' + game.name + '？', self.archive_task(
                    lambda pw,overwrite:self.ports.install(game,password=pw,replace=overwrite,
                        delete_source=self.delete_install_package)), '目标目录 /ports')))
        if not game.archive:
            view = self.mode
            actions.append(('查看启动脚本', lambda: self.open_book(game.path, view)))
        for folder in game.folders[:5]:
            actions.append(('打开 /' + folder, lambda folder=folder: self.browse(folder)))
        if game.archive:
            actions.append(('浏览安装包目录', lambda: self.browse(WORKSPACE)))
        self.modal = {'type': 'menu', 'items': actions, 'cursor': 0}

    def archive_task(self, operation, password='', replace=False):
        def run():
            try:
                return operation(password,replace)
            except RequestError as exc:
                if exc.status == 422:
                    self.job_followup=lambda:self.password_entry(operation,replace)
                elif exc.status == 409 and not replace and '同名内容' in str(exc):
                    message=str(exc)
                    self.job_followup=lambda:self.confirm('是否覆盖同名内容？',
                        self.archive_task(operation,password,True),message)
                raise
        return run

    def password_entry(self, operation, replace):
        self.modal={'type':'keyboard','value':'','cursor':0,'secret':True,
                    'action':lambda value:self.archive_task(operation,value,replace)()}

    def show_archive(self, relative, password):
        info=archive_info(self.card.path(relative),password)
        self.info_lines=[f'{info["count"]} 项 · {human_size(info["bytes"])}' +
                         (' · 有密码' if info['encrypted'] else ''),
                         *[f'{row["path"]}  {human_size(row["size"])}' for row in info['entries']]]
        self.job_followup=lambda:self.open_info()

    def open_info(self):
        self.info_back,self.mode,self.cursor=self.mode,'archive_info',0

    def choose_detail(self):
        self.detail_game=self.entries[self.cursor]
        self.detail=self.ports.details(self.detail_game)
        self.detail_runtime=self.environment.runtimes([self.detail_game])
        self.detail_cursor=0
        self.mode='port_detail'

    def detail_actions(self):
        game=self.detail_game
        actions=[('启动',lambda:self.request_launch()),
                 ('查看启动脚本',lambda:self.open_book(game.path,'port_detail'))]
        if game.folders:
            actions.append(('打开游戏目录',lambda:self.browse(game.folders[0])))
        if any(r.state!='可用' for r in self.detail_runtime):
            actions.append(('补齐本游戏 Runtime',lambda:self.repair([r.name for r in self.detail_runtime if r.state!='可用'])))
        actions.append(('卸载',self.uninstall_detail))
        return actions

    def uninstall_detail(self):
        game=self.detail_game
        self.uninstall_prompt({game.path}, game.name, return_to_list=True)

    def uninstall_prompt(self, selected, name='', *, return_to_list=False):
        games = self.ports.scan(installed=True)
        plan, retained = self.ports.batch_plan(selected, games)
        if not plan:
            raise RequestError(409, '选中的游戏已不在安装列表中')
        unknown = sum(not game.folders for game in games if game.path in selected)
        moves_data = any(folder in plan for game in games if game.path in selected for folder in game.folders)
        if moves_data:
            label = f'卸载 {name}？' if name else '批量卸载所选游戏？'
        else:
            label = '只移除游戏入口和关联封面？'
        details = ['清单中的文件移入回收站']
        if retained:
            details.append(f'保留 {len(retained)} 个共用目录')
        if unknown:
            details.append(f'{unknown} 项的游戏目录未识别')

        def remove():
            self.ports.uninstall_many(selected, plan)
            if return_to_list:
                self.job_followup = lambda: self.open_port_page('port_installed')

        self.confirm(label, remove, ' · '.join(details), paths=plan)

    def request_launch(self):
        path=self.card.path(self.detail_game.path)
        self.modal={'type':'launch','text':'启动 '+self.detail_game.name+'？',
                    'detail':'文件管理器会先退出', 'cursor':0, 'path':str(path)}

    def repair(self, names):
        if names:
            self.confirm('下载并修复运行库？',lambda:self.environment.repair(names,
                         lambda report:setattr(self,'notice',report)),paths=names)

    def open_port_page(self, page):
        self.mode=page
        self.port_selection.clear()
        self.notice=''
        self.refresh(top=True)

    def port_input(self, key):
        if self.mode == 'port_detail':
            actions=self.detail_actions()
            if key=='B':
                self.mode='port_installed'
            elif key in ('UP','DOWN'):
                self.detail_cursor=(self.detail_cursor+(1 if key=='DOWN' else -1))%len(actions)
            elif key=='A':
                actions[self.detail_cursor][1]()
            return
        if key == 'B':
            if self.mode in ('port_batch','port_leftovers'):
                self.open_port_page('port_installed')
            elif self.mode != 'portsgamer':
                self.open_port_page('portsgamer')
            else:
                self.navigation = len(NAVIGATION) - 1
                self.mode = self.return_view
                if self.mode == 'files':
                    self.refresh(top=True)
        elif self.mode == 'portsgamer':
            if key in ('UP', 'DOWN'):
                self.port_header = (self.port_header+(1 if key=='DOWN' else -1))%len(PORT_SECTIONS)
            elif key == 'A':
                self.open_port_page(PORT_SECTIONS[self.port_header][0])
            elif key=='Y':
                self.browse(WORKSPACE)
        elif key in ('UP', 'DOWN', 'L', 'R'):
            step = {'UP': -1, 'DOWN': 1, 'L': -6, 'R': 6}[key]
            self.cursor = max(0, min(len(self.entries) - 1, self.cursor + step))
        elif (self.mode in ('port_filter','port_installed') and key in ('LEFT','RIGHT')
              or self.mode=='port_filter' and key=='A'):
            self.change_port_filter(-1 if key=='LEFT' else 1)
        elif self.mode=='port_installed' and key=='Y':
            self.modal={'type':'menu','cursor':0,'items':[
                ('批量卸载',lambda:self.open_port_page('port_batch')),
                ('扫描残留',lambda:self.open_port_page('port_leftovers')),
                ('筛选 · '+PORT_FILTERS[self.port_filter],lambda:self.change_port_filter(1)),
                ('筛选与诊断',lambda:self.open_port_page('port_filter'))]}
        elif self.mode in ('port_batch','port_leftovers','port_runtime') and key in ('A','X','Y'):
            if key=='A' and self.mode=='port_runtime' and self.entries:
                row=self.entries[self.cursor]
                self.info_lines=[row.name,row.state,f'{len(row.users)} 个游戏使用',*row.users]
                self.open_info()
            elif key=='Y':
                if self.mode=='port_runtime':
                    self.repair(sorted(self.port_selection) or [r.name for r in self.entries if r.state!='可用'])
                elif self.mode=='port_batch' and self.port_selection:
                    self.uninstall_prompt(set(self.port_selection))
                elif self.mode=='port_leftovers' and self.port_selection:
                    chosen=tuple(sorted(self.port_selection))
                    self.confirm('移到回收站？',lambda:self.clean_leftovers(chosen),paths=chosen)
            elif self.entries:
                row=self.entries[self.cursor]
                identity=row.path if self.mode=='port_batch' else row[0] if self.mode=='port_leftovers' else row.name
                self.port_selection.symmetric_difference_update({identity})
        elif key == 'X':
            self.refresh()
        elif key == 'Y' and self.mode=='port_pending':
            self.browse(WORKSPACE)
        elif key == 'A':
            if self.mode=='port_installed' and self.entries:
                self.choose_detail()
            elif self.mode=='port_pending':
                self.game_actions()
            elif self.mode in ('port_environment','port_master') and self.entries:
                self.info_lines=self.entries[:]
                self.open_info()

    def change_port_filter(self, step):
        self.port_filter = (self.port_filter+step) % len(PORT_FILTERS)
        self.save()
        self.refresh(top=True)

    def clean_leftovers(self, paths):
        valid={p for p,_ in self.ports.leftovers(self.ports.scan(installed=True))}
        if not set(paths)<=valid:
            raise RequestError(409,'文件关联已经变化，请重新扫描')
        self.ports.recycle(paths)

    def settings_input(self, key):
        if key == 'B':
            if self.mode in ('themes', 'effects'):
                self.mode = 'settings'
            else:
                self.navigation = 2
                self.mode = self.return_view
                if self.mode == 'files' and self.card:
                    self.refresh()
            return
        if self.mode == 'settings':
            if key in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                step = 1 if key in ('DOWN', 'RIGHT') else -1
                self.settings_choice = (self.settings_choice + step) % (2 + len(TOGGLE_SETTINGS))
            elif key == 'A':
                if self.settings_choice == 0:
                    self.theme_choice = next(i for i, (name, _) in enumerate(THEME_NAMES) if name == self.theme)
                    self.mode = 'themes'
                elif self.settings_choice == 1:
                    self.effect_choice = next(i for i, (name, _) in enumerate(EFFECTS) if name == self.effect)
                    self.speed_choice = SPEEDS.index(self.speed)
                    self.effect_row = 0
                    self.mode = 'effects'
                else:
                    setting, _ = TOGGLE_SETTINGS[self.settings_choice - 2]
                    setattr(self, setting, not getattr(self, setting))
                    self.save()
        elif self.mode == 'themes':
            if key in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                row, col = divmod(self.theme_choice, 3)
                row = (row + int(key == 'DOWN') - int(key == 'UP')) % 3
                col = (col + int(key == 'RIGHT') - int(key == 'LEFT')) % 3
                self.theme_choice = row * 3 + col
            elif key == 'A':
                self.set_theme()
        elif key in ('UP', 'DOWN'):
            self.effect_row = 1 - self.effect_row
        elif key in ('LEFT', 'RIGHT'):
            step = 1 if key == 'RIGHT' else -1
            if self.effect_row == 0:
                self.effect_choice = (self.effect_choice + step) % len(EFFECTS)
            else:
                self.speed_choice = (self.speed_choice + step) % len(SPEEDS)
        elif key == 'A':
            if self.effect_row == 0:
                self.effect = EFFECTS[self.effect_choice][0]
            else:
                self.speed = SPEEDS[self.speed_choice]
            self.save()

    def batch(self, action, targets, destination=None):
        failures = []
        for index, source in enumerate(targets):
            try:
                self.card.change(action, source, joined(destination, Path(source).name) if destination is not None else '')
            except Exception as exc:
                failures.append((source, str(exc)))
            progress('正在处理所选文件', index + 1, len(targets))
        return failures

    def paste(self, action, targets):
        failures = self.batch(action, targets, self.directory)
        self.clipboard = (action, [source for source, _ in failures]) if failures else None
        if failures:
            raise ValueError(f'{len(failures)} 项未完成 · {failures[0][1]}')

    def delete(self, targets):
        failures = self.batch('delete', targets)
        if failures:
            raise ValueError(f'{len(failures)} 项未完成 · {failures[0][1]}')

    def hold(self, action, sources):
        self.clipboard = (action, sources)
        self.notice = f'已选 {len(sources)} 项 · 到目标目录按 Y 粘贴'

    def restore_prompt(self):
        if self.entries:
            entry = self.entries[self.cursor]
            self.confirm('是否恢复到原位置？', lambda: self.card.trash_action(entry['id'], True), entry['path'])

    def empty_trash_prompt(self):
        if self.entries:
            self.confirm('是否清空回收站？', self.card.empty_trash, f'{len(self.entries)} 项将永久删除')

    def confirm(self, label, action, detail='', paths=()):
        self.modal = {'type': 'confirm', 'text': label, 'detail': detail, 'action': action,
                      'cursor': 0,'paths':paths,'scroll':0}

    def keyboard(self, initial, action):
        self.modal = {'type': 'keyboard', 'value': initial, 'cursor': 0, 'action': action}

    def open_file(self, entry):
        relative = joined(self.directory, entry['name'])
        file_kind = kind(entry['name'], entry['dir'])
        if entry['dir']:
            self.directory = relative
            self.refresh(top=True)
        elif file_kind == 'image':
            self.preview_path = self.card.path(relative)
            self.mode = 'image'
        elif file_kind == 'book':
            self.open_book(relative, 'files')
        elif file_kind == 'zip':
            self.start_job(self.archive_task(lambda pw, overwrite:self.show_archive(relative,pw)))
        else:
            self.notice = '此文件没有预览 · 按 Y 管理'

    def open_book(self, path, back):
        self.preview_rel, self.preview_return = path, back
        position = self.bookmarks.get(path)
        chapter, page = position if (isinstance(position, list) and len(position) == 2
                                     and all(type(value) is int for value in position)) else (0, 0)
        self.open_section(chapter, page)
        self.mode = 'reader'

    def open_section(self, chapter, page=0):
        self.section = self.card.preview(self.preview_rel, chapter)
        self.lines = list(wrap_text(self.section['text'], 83 if self.text_size == 23 else 67))
        self.page = min(max(0, page), self.last_page)

    @property
    def page_size(self):
        return 15 if self.text_size == 23 else 12

    @property
    def last_page(self):
        return max(0, (len(self.lines) - 1) // self.page_size)

    def save_reading_position(self):
        self.bookmarks[self.preview_rel] = [self.section['chapter'], self.page]
        self.save()

    def reader_input(self, key):
        if key == 'B':
            self.save_reading_position()
            self.mode = self.preview_return
        elif key == 'X':
            self.text_size = 28 if self.text_size == 23 else 23
            self.open_section(self.section['chapter'], self.page)
        elif key == 'Y' and self.section['chapters'] > 1:
            self.modal = {'type': 'chapters', 'cursor': self.section['chapter']}
        elif key in ('LEFT', 'UP', 'L'):
            if self.page:
                self.page -= 1
            elif self.section['chapter']:
                self.open_section(self.section['chapter'] - 1, 1000000)
        elif key in ('RIGHT', 'DOWN', 'R', 'A'):
            if self.page < self.last_page:
                self.page += 1
            elif self.section['chapter'] + 1 < self.section['chapters']:
                self.open_section(self.section['chapter'] + 1)

    def modal_input(self, key):
        modal = self.modal
        if key == 'B':
            self.modal = None
        elif modal['type'] == 'chapters':
            if key in ('UP', 'DOWN', 'L', 'R'):
                step = {'UP': -1, 'DOWN': 1, 'L': -8, 'R': 8}[key]
                modal['cursor'] = max(0, min(self.section['chapters'] - 1, modal['cursor'] + step))
            elif key == 'A':
                self.open_section(modal['cursor'])
                self.modal = None
        elif modal['type'] in ('confirm','launch'):
            if modal.get('paths') and key in ('DOWN','UP','L','R'):
                step={'DOWN':1,'UP':-1,'L':-3,'R':3}[key]
                modal['scroll']=max(0,min(len(modal['paths'])-1,modal['scroll']+step))
                return
            if key in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                modal['cursor'] = 1 - modal['cursor']
            elif key == 'A':
                self.modal = None
                if modal['cursor'] == 1:
                    if modal['type']=='launch':
                        self.launch_path=modal['path']
                    else:
                        self.start_job(modal['action'])
        elif modal['type'] == 'menu':
            if key in ('UP', 'DOWN'):
                modal['cursor'] = (modal['cursor'] + (1 if key == 'DOWN' else -1)) % len(modal['items'])
            elif key == 'A':
                self.modal = None
                modal['items'][modal['cursor']][1]()
        else:
            keys=PASSWORD_KEYS if modal.get('secret') else KEYS
            if key in ('LEFT', 'RIGHT', 'UP', 'DOWN', 'L','R'):
                modal['cursor'] = (modal['cursor'] + {'LEFT': -1, 'RIGHT': 1, 'UP': -12, 'DOWN': 12,'L':-60,'R':60}[key]) % len(keys)
            elif key == 'A':
                modal['value'] += keys[modal['cursor']]
            elif key == 'X':
                modal['value'] = modal['value'][:-1]
            elif key == 'Y':
                name = modal['value']
                if not name or ('/' in name and not modal.get('secret')):
                    self.notice = '请输入有效名称'
                    return
                self.modal = None
                self.start_job(lambda: modal['action'](name))

    def input(self, key):
        """Return true after the player explicitly confirms exit."""
        if self.job:
            return False
        if self.exit_choice is not None:
            if key in ('B', 'START'):
                self.exit_choice = None
            elif key in ('LEFT', 'RIGHT', 'UP', 'DOWN'):
                self.exit_choice = 1 - self.exit_choice
            elif key == 'A':
                confirmed = self.exit_choice == 1
                if confirmed and self.mode == 'reader':
                    self.save_reading_position()
                self.exit_choice = None
                return confirmed
            return False
        if key == 'START':
            self.exit_choice = 0
            return False
        if self.modal:
            self.modal_input(key)
            return bool(self.launch_path)
        if self.navigation is not None:
            if key in ('SELECT', 'B', 'LEFT'):
                self.navigation = None
            elif key in ('UP', 'DOWN'):
                step = 1 if key == 'DOWN' else -1
                self.navigation = (self.navigation + step) % len(NAVIGATION)
            elif key in ('A', 'RIGHT'):
                target = NAVIGATION[self.navigation][0]
                self.navigation = None
                self.notice = ''
                if target == 'files':
                    self.mode = 'files'
                    self.directory = ''
                    if self.card:
                        self.refresh(top=True)
                elif target not in ('trash', 'portsgamer') or self.card:
                    if target in AUXILIARY_PAGES and self.mode not in AUXILIARY_PAGES:
                        self.return_view = self.mode
                    self.mode = target
                    if target in ('trash', 'portsgamer'):
                        if target == 'portsgamer':
                            self.ports.ensure_workspace()
                            self.port_header = 0
                        self.refresh(top=True)
            return False
        if key == 'SELECT':
            page = 'portsgamer' if self.mode in PORT_PAGES else 'settings' if self.mode in SETTINGS_PAGES else self.mode
            self.navigation = next((i for i, item in enumerate(NAVIGATION) if item[0] == page), 0)
            return False
        if self.mode in SETTINGS_PAGES:
            self.settings_input(key)
        elif self.mode == 'about':
            if key == 'B':
                self.navigation = 3
                self.mode = self.return_view
                if self.mode == 'files' and self.card:
                    self.refresh()
        elif self.mode == 'qr':
            if key == 'B':
                self.mode = 'files'
                if self.card:
                    self.refresh(top=True)
        elif self.mode == 'reader':
            self.reader_input(key)
        elif self.mode == 'image':
            if key == 'B':
                self.mode = 'files'
        elif self.mode == 'archive_info':
            if key=='B':
                self.mode=self.info_back
                self.refresh(top=True)
            elif key in ('UP','DOWN','L','R'):
                step={'UP':-1,'DOWN':1,'L':-10,'R':10}[key]
                self.cursor=max(0,min(len(self.info_lines)-1,self.cursor+step))
        elif self.mode in PORT_PAGES:
            self.port_input(key)
        elif key == 'B':
            if self.mode == 'trash':
                self.mode = self.return_view
                self.navigation = 4
                if self.mode == 'files':
                    self.refresh(top=True)
            elif self.directory:
                self.directory = self.directory.rpartition('/')[0]
                self.refresh(top=True)
        elif key in ('UP', 'DOWN', 'L', 'R'):
            step = {'UP': -1, 'DOWN': 1, 'L': -8, 'R': 8}[key]
            self.cursor = max(0, min(len(self.entries) - 1, self.cursor + step))
        elif key == 'Y':
            if self.card:
                self.action_menu()
        elif self.entries and key in ('X', 'A'):
            if self.mode == 'trash':
                if key == 'A':
                    self.restore_prompt()
                else:
                    self.empty_trash_prompt()
            elif key == 'A':
                self.open_file(self.entries[self.cursor])
            else:
                rel = joined(self.directory, self.entries[self.cursor]['name'])
                self.selected.symmetric_difference_update({rel})
        return False

    def render(self, text, rectangle, icon, picture):
        if self.mode in PORT_PAGES:
            self.render_ports(text, rectangle, icon, picture)
            if self.modal:
                self.render_modal(text, rectangle)
            return
        if self.mode=='archive_info':
            _,panel,ink,muted,_,_=THEMES[self.theme]
            rectangle(36,27,952,98,panel)
            text('文件详情',28,54,ink,x=65)
            start=self.cursor//10*10
            for i,line in enumerate(self.info_lines[start:start+10]):
                text(line,23,150+i*49,ink,x=63,max_width=890)
            text('方向键 翻页    B 返回    START 退出',23,720,muted)
            return
        if self.mode in SETTINGS_PAGES or self.mode == 'about':
            self.render_page(text, rectangle, icon, picture)
            return
        _, panel, ink, muted, accent, selected = THEMES[self.theme]
        rectangle(36, 27, 952, 102, panel)
        title = {'files': '超级文件管理器', 'trash': '回收站', 'reader': '阅读预览', 'image': '图片预览'}[self.mode]
        text(title, 28, 43, ink, x=67)
        subtitle = '/' + self.directory if self.mode == 'files' else (
            '删除的文件保留在 TF 卡上' if self.mode == 'trash' else
            Path(self.preview_rel).name if self.mode == 'reader' else self.preview_path.name)
        text(subtitle, 23, 83, muted, x=67, max_width=875)
        if self.mode == 'image':
            picture(self.preview_path, (52, 150, 920, 506))
        elif self.mode == 'reader':
            start = self.page * self.page_size
            step = 33 if self.text_size == 23 else 40
            for row, line in enumerate(self.lines[start:start + self.page_size]):
                text(line, self.text_size, 148 + step * row, ink, x=66, max_width=891)
            tag = f'{self.section["chapter"]+1}/{self.section["chapters"]} 章 · {self.page+1}/{self.last_page+1} 页'
            text(tag + (' · 预览已截断' if self.section['limited'] else ''), 23, 657, muted)
        else:
            start = (self.cursor // 8) * 8
            for index, entry in enumerate(self.entries[start:start + 8], start):
                y = 148 + 60 * (index - start)
                rectangle(36, y, 952, 53, selected if index == self.cursor else panel)
                name = entry.get('name', entry.get('path', ''))
                checked = joined(self.directory, name) in self.selected
                icon('check' if checked else kind(name, entry['dir']), 55, y + 12, accent)
                text(name, 23, y + 13, ink, x=99, max_width=746)
                if not entry['dir'] and self.mode == 'files':
                    text(human_size(entry['size']), 23, y + 13, muted, x=854, max_width=107)
            if not self.entries:
                text('此处没有文件' if self.card else '未检测到 TF 卡', 28, 315, muted)
            if self.mode == 'files' and self.card:
                text(f'{len(self.entries)} 项 · 已选 {len(self.selected)} · 剩余 {human_size(self.free)}', 23, 640, muted)
        back = '    B 返回' if self.directory else ''
        contents_hint = '    Y 目录' if self.mode == 'reader' and self.section['chapters'] > 1 else ''
        footer = {'files': f'A 打开{back}    X 多选    Y 操作    L/R 翻页    SELECT 菜单    START 退出',
                  'trash': 'A 恢复    X 清空    Y 操作    B 返回    START 退出',
                  'reader': '方向键 / L/R 翻页    B 返回    X 字号' +
                            contents_hint + '    START 退出',
                  'image': 'B 返回    START 退出'}[self.mode]
        if self.notice and self.mode != 'reader':
            text(self.notice, 23, 676, accent)
        text(footer, 23, 720, muted)
        if self.modal:
            self.render_modal(text, rectangle)

    def render_ports(self, text, rectangle, icon, picture):
        _, panel, ink, muted, accent, selected = THEMES[self.theme]
        rectangle(36, 27, 952, 102, panel)
        icon('package', 66, 49, accent)
        if self.mode=='port_detail':
            game=self.detail_game
            text(self.detail['title'],28,43,ink,x=108,max_width=850)
            text(self.detail['category']+' · '+game.path,23,83,muted,x=108,max_width=850)
            rectangle(36,148,416,527,panel)
            if self.detail['cover']:
                picture(self.detail['cover'],(55,166,378,249))
            else:
                icon('image',229,263,muted)
                text('暂无缩略图',23,306,muted,x=179)
            text('简介',23,435,accent,x=58)
            for row,line in enumerate(list(wrap_text(self.detail['desc'],36))[:6]):
                text(line,23,471+row*29,ink,x=58,max_width=367)
            for i,(label,_) in enumerate(self.detail_actions()):
                y=148+i*52
                rectangle(469,y,519,46,selected if self.detail_cursor==i else panel)
                text(label,23,y+8,ink,x=491)
            y=426
            for line in ([f'游戏目录 /{p}' for p in game.folders] +
                         [f'{r.state} · {r.name}' for r in self.detail_runtime])[:7]:
                text(line,23,y,muted,x=477,max_width=500)
                y+=32
            text('上下 选择    A 操作    B 返回    START 退出',23,720,muted)
            return
        if self.mode == 'portsgamer':
            text('Ports 游戏管理', 28, 57, ink, x=108)
            for i, (_, label, location, glyph) in enumerate(PORT_SECTIONS):
                y = 149 + i * 81
                rectangle(36, y, 952, 72, selected if self.port_header == i else panel)
                icon(glyph, 66, y + 23, accent)
                text(label, 28, y + 4, ink, x=110)
                text(location, 23, y + 40, muted, x=110)
                text('>', 28, y + 20, accent, x=923)
            text('上下 选择    A 进入    Y 安装目录    B 返回    START 退出', 23, 720, muted)
            return
        if self.mode not in ('port_pending','port_installed'):
            name={'port_environment':'环境检测','port_runtime':'Runtime 补足','port_master':'PortMaster 状态',
                  'port_filter':'筛选与诊断','port_batch':'批量卸载','port_leftovers':'扫描残留'}[self.mode]
            text(name,28,43,ink,x=108)
            text('当前筛选 · '+PORT_FILTERS[self.port_filter] if self.mode=='port_filter'
                 else f'{len(self.entries)} 项 · 已选 {len(self.port_selection)}',23,83,muted,x=108)
            start=self.cursor//8*8
            for i,row in enumerate(self.entries[start:start+8],start):
                if self.mode=='port_runtime':
                    identity=row.name
                    label=f'{row.state} · {row.name} · {len(row.users)} 个游戏'
                elif self.mode=='port_leftovers':
                    identity,label=row[0],row[1]+' · '+row[0]
                elif self.mode=='port_batch':
                    identity,label=row.path,row.name
                else:
                    identity,label='',row
                y=148+(i-start)*60
                rectangle(36,y,952,52,selected if i==self.cursor else panel)
                if identity and identity in self.port_selection:
                    icon('check',53,y+10,accent)
                text(label,23,y+12,ink,x=91 if identity else 61,max_width=865)
            if not self.entries:
                text('没有待处理项目',28,355,muted)
            if self.notice:
                text(self.notice,23,664,accent,max_width=925)
            hint={'port_runtime':'A 查看依赖游戏    X 勾选    Y 下载修复    B 返回',
                  'port_leftovers':'X 勾选    Y 移到回收站    B 返回',
                  'port_batch':'X 勾选    Y 批量卸载    B 返回','port_filter':'左右 筛选    上下 查看日志    B 返回'}.get(
                  self.mode,'X 重新检测    A 查看全部    B 返回')
            text(hint,23,720,muted)
            return
        installed = self.mode == 'port_installed'
        text('已安装' if installed else '待安装', 28, 43, ink, x=108)
        sub = f'/ports · {PORT_FILTERS[self.port_filter]}' if installed else '/portsgamer'
        text(sub + f' · {len(self.entries)} 项', 23, 83, muted, x=108)
        start = self.cursor // 6 * 6
        for i, game in enumerate(self.entries[start:start + 6], start):
            y = 151 + 75 * (i - start)
            rectangle(36, y, 952, 66, selected if i == self.cursor else panel)
            icon('zip' if game.archive else 'file', 72, y + 17, accent)
            text(game.name, 23, y + 6, ink, x=119, max_width=839)
            subtitle = Path(game.path).suffix.upper().lstrip('.')+' 安装包' if game.archive else (
                f'{game.evidence} · /{game.folders[0]}' + (f' 等 {len(game.folders)} 个' if len(game.folders) > 1 else '')
                if game.folders else '未识别到游戏目录')
            text(subtitle, 23, y + 33, muted, x=119, max_width=839)
        if not self.entries:
            text(('当前筛选没有项目' if self.port_filter else '未找到 Ports 启动脚本') if installed
                 else '把 ZIP、7z 或解包后的游戏放到 /portsgamer',
                 28, 378, muted)
        if self.notice:
            text(self.notice, 23, 660, muted, max_width=905)
        text('上下 选择    左右 筛选    A 详情    X 刷新    Y 操作    B 返回    START 退出' if installed else
             '上下 选择    A 操作    X 刷新    Y 安装目录    B 返回    START 退出', 23, 720, muted)

    def render_navigation(self, text, rectangle, icon, picture, toolbox):
        background, panel, ink, muted, accent, selected = THEMES[self.theme]
        rectangle(0, 0, 450, 768, panel)
        rectangle(449, 0, 3, 768, accent)
        picture(toolbox, (22, 20, 96, 96))
        text('超级文件管理器', 28, 52, ink, x=125, max_width=300)
        rectangle(22, 133, 408, 1, muted)
        for index, (_, glyph, label, detail) in enumerate(NAVIGATION):
            y = 151 + 87 * index
            rectangle(20, y, 410, 76, selected if self.navigation == index else background)
            if self.navigation == index:
                rectangle(20, y, 4, 76, accent)
            icon(glyph, 38, y + 23, accent)
            text(label, 28, y + 6, ink, x=83, max_width=325)
            text(detail, 23, y + 43, muted, x=83, max_width=325)
        text('A 打开    B / SELECT 关闭', 23, 708, muted, x=24, max_width=397)

    def render_page(self, text, rectangle, icon, picture):
        background, panel, ink, muted, accent, selected = THEMES[self.theme]
        rectangle(36, 27, 952, 98, panel)
        title = {'settings': '设置', 'themes': '外观主题', 'effects': '切换特效', 'about': '关于软件'}[self.mode]
        icon('info' if self.mode == 'about' else 'settings', 66, 59, accent)
        text(title, 28, 47 if self.mode == 'settings' else 57, ink, x=110)
        if self.mode == 'settings':
            text('自定义你的管理器', 23, 84, muted, x=110)
            theme = dict(THEME_NAMES)[self.theme]
            effect = dict(EFFECTS)[self.effect]
            rows = [('外观主题', theme, 'theme'), ('切换特效', f'{effect} · {self.speed:.1f}X', 'motion')]
            rows.extend((label, '开启' if getattr(self, setting) else '关闭', 'settings')
                        for setting, label in TOGGLE_SETTINGS)
            for i, (label, value, glyph) in enumerate(rows):
                y = 162 + i * 107
                rectangle(36, y, 952, 90, selected if self.settings_choice == i else panel)
                icon(glyph, 66, y + 28, accent)
                text(label, 28, y + 10, ink, x=110)
                text(value, 23, y + 48, muted, x=110)
                if i < 2:
                    text('>', 28, y + 27, accent, x=923)
            confirm, back = self.controller_key('A'), self.controller_key('B')
            action = '进入' if self.settings_choice < 2 else '切换'
            text(f'上下 选择    {confirm} {action}    {back} 返回    START 退出', 23, 720, muted)
        elif self.mode == 'themes':
            text('外观主题', 23, 145, ink, x=65)
            for index, (theme, label) in enumerate(THEME_NAMES):
                row, col = divmod(index, 3)
                x, y = 65 + col * 301, 185 + row * 155
                rectangle(x, y, 282, 135, selected if self.theme_choice == index else panel)
                if self.theme_choice == index:
                    rectangle(x, y, 4, 135, accent)
                preview_bg, preview_panel, _, _, preview_accent, _ = THEMES[theme]
                rectangle(x + 18, y + 46, 246, 72, preview_bg)
                rectangle(x + 29, y + 56, 224, 13, preview_panel)
                rectangle(x + 29, y + 77, 224, 10, preview_accent)
                rectangle(x + 29, y + 95, 224, 13, preview_panel)
                text(label, 23, y + 10, ink, x=x + 19)
                if theme == self.theme:
                    icon('check', x + 234, y + 8, accent)
            text('方向键 选择    A 应用    B 返回    START 退出', 23, 720, muted)
        elif self.mode == 'effects':
            text('切换效果', 23, 157, ink, x=65)
            for i, (effect, label) in enumerate(EFFECTS):
                x = 65 + 226 * i
                focused = self.effect_row == 0 and self.effect_choice == i
                rectangle(x, 198, 216, 174, selected if focused else panel)
                if focused:
                    rectangle(x, 198, 4, 174, accent)
                icon(effect, x + 18, 219, accent)
                text(label, 28, 222, ink, x=x + 60)
                for step in range(3):
                    px, py = x + 25 + step * 48, 286 - step * (8 if effect == 'rotate' else 0)
                    if effect == 'fade-out':
                        color = (accent, selected, muted)[step]
                    elif effect == 'fade-in':
                        color = (muted, selected, accent)[step]
                    else:
                        color = (muted, selected, accent)[step]
                    rectangle(px, py, 62, 40, color)
                if effect == self.effect:
                    icon('check', x + 175, 333, accent)
            text('动效速度', 23, 424, ink, x=65)
            for i, value in enumerate(SPEEDS):
                x = 65 + i * 226
                focused = self.effect_row == 1 and self.speed_choice == i
                rectangle(x, 464, 216, 72, selected if focused else panel)
                if focused:
                    rectangle(x, 464, 4, 72, accent)
                text(f'{value:.1f}X', 28, 484, ink, x=x + 24)
                if value == self.speed:
                    icon('check', x + 172, 486, accent)
            text('方向键 选择    A 应用    B 返回    START 退出', 23, 720, muted)
        else:
            rectangle(36, 150, 952, 499, panel)
            text('版本号：0.9.6ver261206', 28, 177, ink, x=66)
            text('作者：B站阿良Lion', 28, 227, ink, x=66)
            text('捐赠地址：', 28, 277, ink, x=66)
            for x, name in ((164, 'donation-wechat.jpg'), (588, 'donation-alipay.jpg')):
                picture(Path(__file__).with_name(name), (x, 320, 272, 272))
            text('——您的捐赠都会为UP添上一碗白饭，以致力于更多开源移植项目。',
                 23, 610, muted, max_width=880)
            text('B 返回    START 退出', 23, 720, muted)

    def render_exit(self, text, rectangle):
        _, panel, ink, muted, accent, selected = THEMES[self.theme]
        rectangle(221, 258, 582, 252, accent)
        rectangle(224, 261, 576, 246, panel)
        text('是否退出超级文件管理器？', 28, 295, ink)
        for index, label in enumerate(('取消', '退出')):
            x = 262 + index * 257
            rectangle(x, 359, 239, 57, selected if self.exit_choice == index else THEMES[self.theme][0])
            text(label, 23, 373, ink, x=x + 93)
        text('方向键 选择    A 确认    B 取消', 23, 451, muted)

    def render_modal(self, text, rectangle):
        _, panel, ink, muted, accent, selected = THEMES[self.theme]
        modal = self.modal
        rectangle(120, 163, 784, 457, panel)
        if modal['type'] == 'chapters':
            cursor = modal['cursor']
            text('章节目录', 28, 179, ink)
            first = cursor // 8 * 8
            for index, title in enumerate(self.section['contents'][first:first + 8], first):
                y = 224 + (index - first) * 41
                if index == cursor:
                    rectangle(150, y - 3, 724, 37, selected)
                text(f'{index + 1}. {title}', 23, y, ink, x=165, max_width=694)
            text(f'{cursor + 1}/{self.section["chapters"]}    A 跳转    B 返回', 23, 569, muted)
        elif modal['type'] == 'menu':
            text('文件操作', 28, 176, ink)
            for i, (label, _) in enumerate(modal['items']):
                y = 221 + i * 41
                if i == modal['cursor']:
                    rectangle(151, y - 3, 722, 37, selected)
                text(label, 23, y, ink)
        elif modal['type'] in ('confirm','launch'):
            text(modal['text'], 28, 213 if modal.get('paths') else 274, ink)
            if modal['detail']:
                text(modal['detail'], 23, 255 if modal.get('paths') else 322, muted, max_width=705)
            if modal.get('paths'):
                for i, path in enumerate(modal['paths'][modal['scroll']:modal['scroll']+3]):
                    text('/'+path,23,286+i*28,ink,x=154,max_width=714)
            for index, label in enumerate(('否', '是')):
                x = 248 + index * 273
                rectangle(x, 386, 255, 52, selected if modal['cursor'] == index else THEMES[self.theme][0])
                text(label, 23, 398, ink, x=x + 116)
            text('左右 选择    上下 滚动    A 确认    B 取消' if modal.get('paths')
                 else '方向键 选择    A 确认    B 取消', 23, 482, muted)
        else:
            secret=modal.get('secret')
            value='*'*len(modal['value']) if secret else modal['value']
            text(value or ('输入解包密码' if secret else '请输入名称'), 28, 183, ink, max_width=730)
            keys=PASSWORD_KEYS if secret else KEYS
            first=modal['cursor']//60*60
            for i, key in enumerate(keys[first:first+60]):
                x, y = 160 + (i % 12) * 59, 243 + (i // 12) * 48
                rectangle(x, y, 49, 40, selected if i+first == modal['cursor'] else THEMES[self.theme][0])
                text(key if key != ' ' else '空', 23, y + 5, accent, x=x + 14)
            text('A 输入    X 删除末字    L/R 翻页    Y 确认    B 取消', 23, 569, muted)
