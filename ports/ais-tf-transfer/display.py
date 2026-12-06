"""SDL screen shown on the handheld while the file manager is running."""
import ctypes as C
import os
import signal
import subprocess
import threading
import time
from itertools import groupby
from pathlib import Path
from xml.etree import ElementTree as ET

from frontend import schedule_restart
from filemanager import Files
from handheld import Handheld, THEMES
from motion import Motion
from platform_runtime import RUNTIME, storage_mount
from port_environment import note_error
from port_metadata import install_bundled_cover
from transfer import CARD, TransferServer, lan_address
from vendor.qrcodegen import QrCode

FONT = (RUNTIME.parent / 'common/fonts/latin.ttf' if RUNTIME else
        Path('/usr/share/fonts/liberation/LiberationSans-Regular.ttf'))
CHINESE_FONT = (RUNTIME.parent / 'common/fonts/chinese.ttc' if RUNTIME else
                Path('/usr/config/emulationstation/resources/DroidSansFallbackFull.ttf'))
TOOLBOX = Path(__file__).with_name('toolbox.svg')
SPLASH_ART = Path(__file__).with_name('cover.png')
SPLASH_MIN_SECONDS = 0.75
DESIGN_WIDTH, DESIGN_HEIGHT = 1024, 768
CONTROLLER_BUTTONS = {
    0: 'A', 1: 'B', 2: 'X', 3: 'Y', 4: 'SELECT', 6: 'START', 9: 'L', 10: 'R',
    11: 'UP', 12: 'DOWN', 13: 'LEFT', 14: 'RIGHT',
}
RAW_BUTTONS = {
    0: 'B', 1: 'A', 2: 'X', 3: 'Y', 4: 'L', 5: 'R', 8: 'SELECT', 9: 'START',
    14: 'UP', 15: 'DOWN', 16: 'LEFT', 17: 'RIGHT',
}
HAT_DIRECTIONS = {1: 'UP', 2: 'RIGHT', 4: 'DOWN', 8: 'LEFT'}
KEYBOARD_KEYS = {
    27: 'B', 13: 'A', 120: 'X', 121: 'Y', 9: 'SELECT', 116: 'START',
    1073741906: 'UP', 1073741905: 'DOWN', 1073741904: 'LEFT', 1073741903: 'RIGHT',
    1073741899: 'L', 1073741902: 'R',
}


class Rect(C.Structure):
    _fields_ = [(name, C.c_int) for name in ('x', 'y', 'w', 'h')]


class Color(C.Structure):
    _fields_ = [(name, C.c_uint8) for name in ('r', 'g', 'b', 'a')]


class DisplayMode(C.Structure):
    _fields_ = [('format', C.c_uint32), ('w', C.c_int), ('h', C.c_int),
                ('refresh_rate', C.c_int), ('driverdata', C.c_void_p)]


class Layout:
    def __init__(self, width, height):
        self.size = width, height
        self.width, self.height = self.size
        self.scale_x, self.scale_y = width / DESIGN_WIDTH, height / DESIGN_HEIGHT
        self.icon_size = max(1, round(29 * min(self.scale_x, self.scale_y)))

    def x(self, value):
        return round(value * self.scale_x)

    def y(self, value):
        return round(value * self.scale_y)

    def font_size(self, size):
        return max(1, round(size * min(self.width / 800, self.scale_y)))

    def rect(self, x, y, w, h):
        left, top = self.x(x), self.y(y)
        return Rect(left, top, max(1, self.x(x + w) - left), max(1, self.y(y + h) - top))


def native(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


def input_control(kind, data, raw_joysticks):
    if kind == 0x300:  # SDL_KEYDOWN
        return KEYBOARD_KEYS.get(int.from_bytes(data[20:24], 'little'))
    if kind == 0x651:  # SDL_CONTROLLERBUTTONDOWN
        return CONTROLLER_BUTTONS.get(data[12])
    # A mapped controller can emit both controller and raw joystick events.
    if kind in (0x602, 0x603) and int.from_bytes(data[8:12], 'little') in raw_joysticks:
        if kind == 0x602:  # SDL_JOYHATMOTION
            return HAT_DIRECTIONS.get(data[13])
        return RAW_BUTTONS.get(data[12])
    return None


def display():
    sdl = C.CDLL('libSDL2-2.0.so.0')
    ttf = C.CDLL('libSDL2_ttf-2.0.so.0')
    image_lib = C.CDLL('libSDL2_image-2.0.so.0')
    ptr, integer = C.c_void_p, C.c_int
    color_type = [C.c_uint8] * 4
    init = native(sdl, 'SDL_Init', integer, C.c_uint32)
    window = native(sdl, 'SDL_CreateWindow', ptr, C.c_char_p, integer, integer, integer, integer, C.c_uint32)
    create = native(sdl, 'SDL_CreateRenderer', ptr, ptr, integer, C.c_uint32)
    desktop_mode = native(sdl, 'SDL_GetDesktopDisplayMode', integer, integer, C.POINTER(DisplayMode))
    output_size = native(sdl, 'SDL_GetRendererOutputSize', integer, ptr, C.POINTER(integer), C.POINTER(integer))
    set_color = native(sdl, 'SDL_SetRenderDrawColor', integer, ptr, *color_type)
    clear = native(sdl, 'SDL_RenderClear', integer, ptr)
    present = native(sdl, 'SDL_RenderPresent', None, ptr)
    fill = native(sdl, 'SDL_RenderFillRect', integer, ptr, C.POINTER(Rect))
    poll = native(sdl, 'SDL_WaitEventTimeout', integer, ptr, integer)
    texture = native(sdl, 'SDL_CreateTextureFromSurface', ptr, ptr, ptr)
    dimensions = native(sdl, 'SDL_QueryTexture', integer, ptr, ptr, ptr, C.POINTER(integer), C.POINTER(integer))
    copy = native(sdl, 'SDL_RenderCopy', integer, ptr, ptr, ptr, C.POINTER(Rect))
    free_surface = native(sdl, 'SDL_FreeSurface', None, ptr)
    destroy_texture = native(sdl, 'SDL_DestroyTexture', None, ptr)
    joystick = native(sdl, 'SDL_JoystickOpen', ptr, integer)
    joystick_id = native(sdl, 'SDL_JoystickInstanceID', C.c_int32, ptr)
    is_controller = native(sdl, 'SDL_IsGameController', integer, integer)
    controller = native(sdl, 'SDL_GameControllerOpen', ptr, integer)
    open_font = native(ttf, 'TTF_OpenFont', ptr, C.c_char_p, integer)
    close_font = native(ttf, 'TTF_CloseFont', None, ptr)
    measure_text = native(ttf, 'TTF_SizeUTF8', integer, ptr, C.c_char_p, C.POINTER(integer), C.POINTER(integer))
    render_text = native(ttf, 'TTF_RenderUTF8_Blended', ptr, ptr, C.c_char_p, Color)
    get_error = native(sdl, 'SDL_GetError', C.c_char_p)
    rw_memory = native(sdl, 'SDL_RWFromConstMem', ptr, ptr, integer)
    svg_load = native(image_lib, 'IMG_Load_RW', ptr, ptr, integer)
    image_load = native(image_lib, 'IMG_Load', ptr, C.c_char_p)

    if init(0x20 | 0x2000) < 0 or ttf.TTF_Init() < 0:  # VIDEO | GAMECONTROLLER
        raise RuntimeError(get_error().decode())
    mode = DisplayMode()
    initial_size = (mode.w, mode.h) if desktop_mode(0, C.byref(mode)) == 0 else (DESIGN_WIDTH, DESIGN_HEIGHT)
    screen = window('超级文件管理器'.encode(), 0, 0, *initial_size, 0x1001 | 0x2000)
    renderer = (create(screen, -1, 0x8) or create(screen, -1, 0)) if screen else None
    if not renderer:
        raise RuntimeError(get_error().decode())
    def renderer_size():
        width, height = integer(), integer()
        if output_size(renderer, C.byref(width), C.byref(height)) == 0 and min(width.value, height.value) > 0:
            return width.value, height.value
        return None

    layout = Layout(*(renderer_size() or initial_size))

    # Fit the transparent artwork to the actual output.
    splash_until = 0
    surface = image_load(os.fsencode(SPLASH_ART))
    if surface:
        splash = texture(renderer, surface)
        free_surface(surface)
        if splash:
            art_w, art_h = integer(), integer()
            if dimensions(splash, None, None, C.byref(art_w), C.byref(art_h)) == 0:
                scale = min(layout.width * .9 / art_w.value, layout.height * .9 / art_h.value)
                width, height = round(art_w.value * scale), round(art_h.value * scale)
                dest = Rect((layout.width - width) // 2, (layout.height - height) // 2, width, height)
                set_color(renderer, 240, 237, 236, 255)
                clear(renderer)
                if copy(renderer, splash, None, C.byref(dest)) == 0:
                    present(renderer)
                    splash_until = time.monotonic() + SPLASH_MIN_SECONDS
            destroy_texture(splash)

    if hasattr(sdl, 'SDL_RenderSetVSync'):
        native(sdl, 'SDL_RenderSetVSync', integer, ptr, integer)(renderer, 1)
    motion = Motion(sdl, renderer, Rect, native, layout.size)
    sdl.SDL_DisableScreenSaver()
    raw_joysticks = set()
    for index in range(sdl.SDL_NumJoysticks()):
        if is_controller(index) and controller(index):
            continue
        handle = joystick(index)
        if handle:
            raw_joysticks.add(joystick_id(handle))

    cn = CHINESE_FONT.is_file()
    fonts = {}

    def font(face, size):
        if (face, size) not in fonts:
            handle = open_font(os.fsencode(face), size)
            if not handle:
                raise RuntimeError(get_error().decode())
            fonts[face, size] = handle
        return fonts[face, size]

    def text(label, size, y, rgb=(243, 246, 255), *, x=None, max_width=970):
        segments = []
        for latin, chars in groupby(label, lambda char: ord(char) < 0x250 or char in '…–—'):
            face = FONT if latin or not cn else CHINESE_FONT
            segments.append((face, ''.join(chars).encode()))
        pixels = layout.font_size(size)
        x = layout.x(x) if x is not None else None
        limit = min(layout.x(max_width), layout.width - (x or 0))

        def text_width(pixels):
            width = integer()
            total = 0
            for face, chars in segments:
                if measure_text(font(face, pixels), chars, C.byref(width), None) == 0:
                    total += width.value
            return total

        width = text_width(pixels)
        if width > limit:
            pixels = max(1, int(pixels * limit / width))
            while pixels > 1 and text_width(pixels) > limit:
                pixels -= 1

        runs = []
        for face, chars in segments:
            surface = render_text(font(face, pixels), chars, Color(*rgb, 255))
            if not surface:
                continue
            image = texture(renderer, surface)
            free_surface(surface)
            if not image:
                continue
            width, height = integer(), integer()
            dimensions(image, None, None, C.byref(width), C.byref(height))
            runs.append((image, width.value, height.value))
        total = sum(width for _, width, _ in runs)
        if x is None:
            x = (layout.width - total) // 2
        y = layout.y(y)
        line_height = max((height for _, _, height in runs), default=0)
        for image, width, height in runs:
            copy(renderer, image, None, C.byref(Rect(x, y + (line_height - height) // 2, width, height)))
            x += width
            destroy_texture(image)

    def rectangle(x, y, w, h, rgb):
        set_color(renderer, *rgb, 255)
        fill(renderer, C.byref(layout.rect(x, y, w, h)))

    svg_icons = {}
    namespace = 'http://www.w3.org/2000/svg'
    ET.register_namespace('', namespace)
    for symbol in ET.parse(Path(__file__).with_name('icons.svg')).iter(f'{{{namespace}}}symbol'):
        svg_icons[symbol.attrib['id']] = ''.join(ET.tostring(node, encoding='unicode') for node in symbol)
    icon_cache = {}
    cached_picture = None
    picture_source = None

    def icon(name, x, y, rgb):
        cache_key = (name, rgb)
        if cache_key not in icon_cache:
            color = '#%02x%02x%02x' % rgb
            size = layout.icon_size
            data = (f'<svg xmlns="{namespace}" width="{size}" height="{size}" viewBox="0 0 24 24" '
                    f'fill="none" stroke="{color}" stroke-width="1.6" stroke-linecap="round" '
                    f'stroke-linejoin="round">{svg_icons.get(name, "")}</svg>').encode()
            buffer = C.create_string_buffer(data)
            rw = rw_memory(buffer, len(data))
            surface = svg_load(rw, 1) if rw else None
            icon_cache[cache_key] = texture(renderer, surface) if surface else None
            if surface:
                free_surface(surface)
        image = icon_cache[cache_key]
        if image:
            size = layout.icon_size
            copy(renderer, image, None, C.byref(Rect(layout.x(x), layout.y(y), size, size)))

    def picture(path, bounds):
        nonlocal cached_picture, picture_source
        if picture_source != path:
            if cached_picture:
                destroy_texture(cached_picture)
            surface = image_load(os.fsencode(path))
            cached_picture = texture(renderer, surface) if surface else None
            if surface:
                free_surface(surface)
            picture_source = path
        if not cached_picture:
            text('打不开这张图片', 28, 355)
            return
        w, h = integer(), integer()
        dimensions(cached_picture, None, None, C.byref(w), C.byref(h))
        area = layout.rect(*bounds)
        x, y, max_w, max_h = area.x, area.y, area.w, area.h
        scale = min(max_w / w.value, max_h / h.value, 1)
        width, height = round(w.value * scale), round(h.value * scale)
        copy(renderer, cached_picture, None, C.byref(Rect(x + (max_w-width)//2, y + (max_h-height)//2, width, height)))

    server = None
    error = None
    card = Files(CARD) if storage_mount(CARD) else None
    manager = Handheld(card, display_size=layout.size)
    if card:
        manager.refresh(top=True)
    cover_pending = True
    try:
        cover_pending = install_bundled_cover()
    except (OSError, ValueError) as exc:
        manager.notice = f'封面登记失败，下次启动重试：{exc}'
        note_error('封面登记', str(exc))

    def start_lan():
        nonlocal server, error, url, qr
        if server:
            return
        error = None
        if not card:
            error = '未检测到 TF 卡' if cn else 'TF card is not mounted'
            return
        try:
            try:
                address = lan_address()
            except (OSError, RuntimeError, ValueError):
                raise RuntimeError('请先连接 Wi-Fi' if cn else 'Connect the handheld to Wi-Fi') from None
            server = TransferServer((address, 0), CARD, card)
            url = f'http://{address}:{server.server_port}/s/{server.token}'
            qr = QrCode.encode_text(url, QrCode.Ecc.MEDIUM)
            threading.Thread(target=server.serve_forever, daemon=True).start()
        except (RuntimeError, OSError) as exc:
            error = str(exc)
            if server:
                server.server_close()
                server = None

    def draw_lan(active, ink, muted, accent):
        text('局域网管理工具' if cn else 'LAN File Manager', 46, 38, ink)
        if error:
            text(error, 28, 345, ink)
        else:
            text('用手机相机扫码，手机和掌机需在同一局域网'
                 if cn else 'Scan with your phone on the same Wi-Fi', 28, 108, muted)
            scale = max(1, min(layout.x(400), layout.y(400)) // (qr.get_size() + 8))
            extent = (qr.get_size() + 8) * scale
            left, top = (layout.width - extent) // 2, layout.y(179)
            set_color(renderer, 255, 255, 255, 255)
            fill(renderer, C.byref(Rect(left, top, extent, extent)))
            set_color(renderer, 0, 0, 0, 255)
            for y in range(qr.get_size()):
                for x in range(qr.get_size()):
                    if qr.get_module(x, y):
                        fill(renderer, C.byref(Rect(left + (x + 4) * scale, top + (y + 4) * scale,
                                                   scale, scale)))
            text(url, 23, 565, accent)
            text((f'正在传输 {active} 项' if active else '等待传输') if cn
                 else (f'{active} active transfers' if active else 'Ready to transfer'), 23, 605, muted)
        text('B 返回    SELECT 菜单    START 退出' if cn else 'B Back    SELECT Menu    START Exit', 23, 715, muted)

    url, qr = None, None
    running = True
    restart_frontend = False

    def exit_signal(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, exit_signal)
    event = C.create_string_buffer(64)
    last_active = None
    last_scene = None
    last_notice = None
    last_operation = None
    direction = 1
    try:
        # Count file listing and frontend registration toward the display time.
        remaining = splash_until - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        while running:
            active = server.active if server else 0
            changed = manager.update()
            state = manager.operation.state if manager.operation else None
            pulse = int(time.monotonic() * 18) if state and state[2] is None else 0
            operation = state, pulse
            redraw = changed or active != last_active or manager.notice != last_notice or operation != last_operation
            if redraw:
                last_active = active
                last_notice = manager.notice
                last_operation = operation
                background, panel, ink, muted, accent, selected = THEMES[manager.theme]
                def draw():
                    set_color(renderer, *background, 255)
                    clear(renderer)
                    if manager.mode == 'qr':
                        draw_lan(active, ink, muted, accent)
                    else:
                        manager.render(text, rectangle, icon, picture)
                    if manager.navigation is not None:
                        manager.render_navigation(text, rectangle, icon, picture, TOOLBOX)
                    if manager.exit_choice is not None:
                        manager.render_exit(text, rectangle)
                    if state:
                        label, done, total = state
                        rectangle(155, 289, 714, 185, accent)
                        rectangle(158, 292, 708, 179, panel)
                        text(label, 28, 315, ink, max_width=650)
                        rectangle(196, 372, 632, 19, selected)
                        if total is None:
                            step = pulse % 90
                            x = 196 + min(step, 90 - step) * 11
                            rectangle(x, 372, 137, 19, accent)
                        else:
                            fraction = min(done / total, 1) if total else 1
                            if fraction > 0:
                                rectangle(196, 372, max(1, round(632 * fraction)), 19, accent)
                            text(f'{fraction:.0%}', 23, 410, muted)
                scene = manager.scene()
                motion.update(draw, last_scene is not None and last_scene != scene, manager.effect,
                              manager.speed, direction, background)
                last_scene = scene
            if redraw or motion.animation:
                motion.show()
            if poll(event, 8 if motion.animation else 50 if state else 200):
                data = event.raw
                kind = int.from_bytes(data[:4], 'little')
                control = input_control(kind, data, raw_joysticks)
                if kind in (0x603, 0x651):  # Raw and mapped controller button presses
                    control = manager.controller_key(control)
                quit_pressed = False
                if control:
                    try:
                        previous = manager.mode
                        navigation = manager.navigation
                        quit_pressed = manager.input(control)
                        direction = -1 if control in ('B', 'LEFT') or (
                            control == 'SELECT' and navigation is not None) else 1
                        if previous != 'qr' and manager.mode == 'qr':
                            start_lan()
                    except Exception as exc:
                        manager.notice = str(exc)
                    last_active = None
                if quit_pressed or kind == 0x100:
                    restart_frontend = quit_pressed and (card is not None or cover_pending)
                    running = False
                if kind == 0x200:
                    last_active = None
                    size = renderer_size()
                    if size and size != layout.size:
                        motion.close()
                        layout = Layout(*size)
                        motion = Motion(sdl, renderer, Rect, native, size)
                        manager.display_size = size
                        for image in icon_cache.values():
                            if image:
                                destroy_texture(image)
                        icon_cache.clear()
                        last_scene = None
    finally:
        if manager.job:
            manager.job.join()
        if server:
            server.stop()
        motion.close()
        for handle in fonts.values():
            close_font(handle)
        ttf.TTF_Quit()
        sdl.SDL_Quit()
    if restart_frontend:
        try:
            schedule_restart(manager.launch_path, refresh_cover=cover_pending)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f'AIS TF Transfer: cannot schedule frontend restart: {exc}')


if __name__ == '__main__':
    display()
