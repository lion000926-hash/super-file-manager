"""GPU-composited UIS transitions using snapshots of the previous and next views."""
import ctypes as C
import time

EFFECTS = (('fade-out', '淡出'), ('fade-in', '淡入'), ('slide', '滑动'), ('rotate', '转盘'))
SPEEDS = (1.0, 0.5, 1.5, 2.0)


def eased(value):
    return value * value * (3 - 2 * value)


class Motion:
    def __init__(self, sdl, renderer, rect, native, size):
        self.renderer, self.rect = renderer, rect
        self.width, self.height = size
        ptr, integer = C.c_void_p, C.c_int
        create = native(sdl, 'SDL_CreateTexture', ptr, ptr, C.c_uint32, integer, integer, integer)
        self.target = native(sdl, 'SDL_SetRenderTarget', integer, ptr, ptr)
        self.destroy = native(sdl, 'SDL_DestroyTexture', None, ptr)
        self.copy = native(sdl, 'SDL_RenderCopyEx', integer, ptr, ptr, ptr, C.POINTER(rect), C.c_double, ptr, integer)
        self.color = native(sdl, 'SDL_SetRenderDrawColor', integer, ptr, *([C.c_uint8] * 4))
        self.alpha = native(sdl, 'SDL_SetTextureAlphaMod', integer, ptr, C.c_uint8)
        self.blend = native(sdl, 'SDL_SetTextureBlendMode', integer, ptr, integer)
        self.clear = native(sdl, 'SDL_RenderClear', integer, ptr)
        self.present = native(sdl, 'SDL_RenderPresent', None, ptr)
        self.frames = [create(renderer, 0x16362004, 2, *size) for _ in range(3)]
        self.available = all(self.frames) and self.target(renderer, self.frames[0]) == 0
        self.target(renderer, None)
        self.current = self.previous = None
        self.animation = None
        self.background = (0, 0, 0)

    def update(self, draw, animate, effect, speed, direction, background):
        if not self.available:
            draw()
            self.present(self.renderer)
            return
        now = time.monotonic()
        self.progress(now)
        if self.current is None:
            self.current = self.frames[0]
        elif animate:
            spare = next(frame for frame in self.frames if frame not in (self.current, self.previous))
            if self.animation:
                self.target(self.renderer, spare)
                self.compose(now)
                self.previous = spare
            else:
                self.previous, self.current = self.current, spare
            self.animation = (effect, now, 0.36 / speed, direction)
        self.background = background
        self.target(self.renderer, self.current)
        draw()
        self.target(self.renderer, None)

    def progress(self, now):
        if self.animation:
            _, start, duration, _ = self.animation
            value = max(0, (now - start) / duration)
            if value < 1:
                return value
            self.animation = self.previous = None
        return 1

    def draw(self, texture, *, x=0, scale=1, angle=0, opacity=255):
        w, h = round(self.width * scale), round(self.height * scale)
        rectangle = self.rect(round(x) + (self.width - w) // 2, (self.height - h) // 2, w, h)
        self.blend(texture, 1 if opacity < 255 else 0)
        self.alpha(texture, opacity)
        self.copy(self.renderer, texture, None, C.byref(rectangle), angle, None, 0)
        if opacity < 255:
            self.alpha(texture, 255)

    def compose(self, now):
        t = self.progress(now)
        self.color(self.renderer, *self.background, 255)
        self.clear(self.renderer)
        if not self.animation:
            self.draw(self.current)
            return
        effect, _, _, direction = self.animation
        p = eased(t)
        if effect == 'slide':
            self.draw(self.previous, x=-direction * self.width * p)
            self.draw(self.current, x=direction * self.width * (1 - p))
        elif effect == 'rotate':
            self.draw(self.previous, scale=1 - .18 * p, angle=-direction * 45 * p, opacity=round(255 * (1 - p)))
            self.draw(self.current, scale=.83 + .17 * p, angle=direction * 52 * (1 - p), opacity=round(255 * p))
        elif effect == 'fade-out':
            if t < .62:
                self.draw(self.previous, opacity=round(255 * (1 - eased(t / .62))))
            else:
                self.draw(self.current, opacity=round(255 * eased((t - .62) / .38)))
        else:
            self.draw(self.previous)
            self.draw(self.current, opacity=round(255 * p))

    def show(self):
        if self.available and self.current:
            self.compose(time.monotonic())
            self.present(self.renderer)

    def close(self):
        for frame in self.frames:
            if frame:
                self.destroy(frame)
