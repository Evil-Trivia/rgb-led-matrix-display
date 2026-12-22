#!/usr/bin/env python3
"""Procedural 64x32 RGB LED matrix animations (pure Python stdlib, ~15 FPS)."""

import math
import random

W = 64
H = 32

SCENES = (
    'ny_skyline',
    'subway_train',
    'matrix',
    'fire',
    'lava',
    'starfield',
    'rain',
    'plasma',
    'aquarium',
)

SPEED_DT = {
    'slow': 0.095,
    'normal': 0.06,
    'fast': 0.035,
}

# NYC-inspired skyline silhouette: (x, width, height, spire_height)
_BUILDINGS = (
    (0, 6, 12, 0),
    (5, 5, 16, 0),
    (10, 6, 20, 4),   # One WTC-ish
    (16, 5, 13, 0),
    (21, 7, 17, 0),
    (28, 5, 11, 0),
    (33, 6, 22, 5),   # Empire State-ish
    (39, 5, 14, 0),
    (44, 7, 18, 2),
    (51, 5, 12, 0),
    (56, 4, 15, 0),
    (60, 4, 10, 0),
)

_FIRE_PALETTE = [
    (0, 0, 0), (16, 0, 0), (36, 4, 0), (68, 8, 0),
    (108, 16, 0), (150, 28, 0), (190, 44, 0), (225, 68, 0),
    (248, 98, 4), (255, 132, 12), (255, 166, 28), (255, 198, 58),
    (255, 224, 105), (255, 242, 168), (255, 252, 220), (255, 255, 255),
]


def _parse_hex(val, fallback=(0, 255, 120)):
    s = str(val or '').strip().lstrip('#')
    if len(s) == 3:
        s = ''.join(c * 2 for c in s)
    if len(s) != 6:
        return fallback
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return fallback


def _clamp(v):
    if v <= 0:
        return 0
    if v >= 255:
        return 255
    return int(v)


def _hsv_to_rgb(h, s, v):
    h = h % 1.0
    i = int(h * 6.0)
    f = h * 6.0 - i
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    r, g, b = (
        (v, t, p), (q, v, p), (p, v, t),
        (p, q, v), (t, p, v), (v, p, q),
    )[i % 6]
    return (_clamp(r * 255), _clamp(g * 255), _clamp(b * 255))


class AnimationEngine:
    def __init__(self, seed=None):
        self.rng = random.Random(seed)
        self.tick = 0
        # Matrix rain columns: [y_float, speed, length]
        self._matrix_cols = [
            [self.rng.uniform(-H, H), self.rng.uniform(0.35, 1.05), self.rng.randint(5, 14)]
            for _ in range(W)
        ]
        # Fire heat grid (W x (H + 2))
        self._fire = [[0] * W for _ in range(H + 2)]
        # Starfield: [x, y, z] in [-1, 1] x [-1, 1] x (0.05, 1.0]
        self._stars = [self._new_star(random_z=True) for _ in range(42)]
        # Rain drops: [x, y, speed] and ripples: [x, y, radius, max_r]
        self._drops = [
            [self.rng.uniform(0, W), self.rng.uniform(-H, H), self.rng.uniform(0.9, 1.7)]
            for _ in range(28)
        ]
        self._ripples = []
        # Skyline stars & flickering windows
        self._sky_stars = [
            (self.rng.randint(0, W - 1), self.rng.randint(0, 12), self.rng.uniform(0, 6.28))
            for _ in range(22)
        ]
        self._windows = []
        for bx, bw, bh, _ in _BUILDINGS:
            top = H - bh
            for wy in range(top + 2, H - 1, 2):
                for wx in range(bx + 1, min(W, bx + bw - 1), 2):
                    self._windows.append([wx, wy, self.rng.random() < 0.42, self.rng.randint(0, 2)])
        # Aquarium fish: [x, y, vx, body_rgb, fin_rgb] and bubbles
        palettes = [
            ((255, 120, 30), (255, 220, 120)),
            ((60, 200, 255), (255, 255, 100)),
            ((255, 80, 160), (255, 190, 230)),
            ((255, 215, 40), (255, 120, 20)),
            ((120, 240, 140), (40, 160, 120)),
        ]
        self._fish = []
        for i in range(5):
            direction = 1 if i % 2 == 0 else -1
            c1, c2 = palettes[i % len(palettes)]
            self._fish.append([
                self.rng.uniform(4, W - 4),
                self.rng.uniform(5, H - 8),
                direction * self.rng.uniform(0.18, 0.36),
                c1,
                c2,
                self.rng.uniform(0, 6.28),
            ])
        self._bubbles = [
            [self.rng.uniform(2, W - 2), self.rng.uniform(6, H - 2), self.rng.uniform(0.15, 0.35)]
            for _ in range(9)
        ]

    def _new_star(self, random_z=False):
        return [
            self.rng.uniform(-1.0, 1.0),
            self.rng.uniform(-0.6, 0.6),
            self.rng.uniform(0.08, 1.0) if random_z else 1.0,
        ]

    @staticmethod
    def frame_interval(cfg):
        speed = str((cfg or {}).get('speed') or 'normal').lower()
        return SPEED_DT.get(speed, 0.06)

    def render(self, display, cfg, line_colors=None, now_dt=None, draw_clock_overlay=None):
        cfg = cfg or {}
        scene = str(cfg.get('scene') or 'ny_skyline').lower()
        if scene not in SCENES:
            scene = 'ny_skyline'
        display.clear()
        if scene == 'matrix':
            self._render_matrix(display, _parse_hex(cfg.get('color'), (0, 255, 110)))
        elif scene == 'ny_skyline':
            self._render_ny_skyline(display)
        elif scene == 'subway_train':
            line = str(cfg.get('line') or 'A').upper()[:1]
            lc = (line_colors or {}).get(line, (0, 90, 255))
            self._render_subway_train(display, line, lc)
        elif scene == 'fire':
            self._render_fire(display)
        elif scene == 'lava':
            self._render_lava(display, _parse_hex(cfg.get('color'), (255, 80, 180)))
        elif scene == 'starfield':
            self._render_starfield(display)
        elif scene == 'rain':
            self._render_rain(display, _parse_hex(cfg.get('color'), (70, 190, 255)))
        elif scene == 'plasma':
            self._render_plasma(display)
        elif scene == 'aquarium':
            self._render_aquarium(display)

        if cfg.get('showClock') and callable(draw_clock_overlay):
            draw_clock_overlay(display, now_dt)
        display.show()
        self.tick += 1

    def _render_matrix(self, display, tint):
        tr, tg, tb = tint
        for x, col in enumerate(self._matrix_cols):
            head_y = int(col[0])
            length = col[2]
            for d in range(length):
                y = head_y - d
                if 0 <= y < H:
                    if d == 0:
                        display.set_pixel(x, y, _clamp(tr * 0.5 + 128), _clamp(tg * 0.5 + 128), _clamp(tb * 0.5 + 128))
                    else:
                        fade = (1.0 - d / length) ** 1.6
                        display.set_pixel(x, y, _clamp(tr * fade), _clamp(tg * fade), _clamp(tb * fade))
            col[0] += col[1]
            if col[0] - length > H:
                col[0] = self.rng.uniform(-10, -1)
                col[1] = self.rng.uniform(0.35, 1.05)
                col[2] = self.rng.randint(5, 14)

    def _render_ny_skyline(self, display):
        # Deep indigo twilight gradient
        for y in range(H):
            t = y / (H - 1)
            sr = _clamp(4 + t * 18)
            sg = _clamp(6 + t * 14)
            sb = _clamp(22 + t * 36)
            for x in range(W):
                display.set_pixel(x, y, sr, sg, sb)
        # Twinkling stars
        for sx, sy, phase in self._sky_stars:
            tw = 0.45 + 0.55 * math.sin(self.tick * 0.12 + phase)
            if tw > 0.35:
                v = _clamp(90 + tw * 165)
                display.set_pixel(sx, sy, v, v, _clamp(v * 0.95))
        # Crescent moon at (52, 4)
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                if dx * dx + dy * dy <= 5:
                    if (dx - 1) * (dx - 1) + dy * dy > 3:
                        display.set_pixel(52 + dx, 4 + dy, 255, 240, 175)
        # Buildings
        for bx, bw, bh, spire in _BUILDINGS:
            top = H - bh
            for y in range(top, H):
                for x in range(bx, min(W, bx + bw)):
                    display.set_pixel(x, y, 7, 10, 16)
            if spire > 0:
                sx = bx + bw // 2
                for sy in range(max(0, top - spire), top):
                    display.set_pixel(sx, sy, 28, 34, 48)
                if (self.tick // 8) % 2 == 0 and top - spire >= 0:
                    display.set_pixel(sx, top - spire, 255, 50, 50)
        # Flickering warm windows
        if self.tick % 12 == 0 and self._windows:
            win = self.rng.choice(self._windows)
            win[2] = not win[2]
        win_colors = ((255, 205, 90), (255, 235, 165), (150, 210, 255))
        for wx, wy, lit, kind in self._windows:
            if lit:
                r, g, b = win_colors[kind]
                display.set_pixel(wx, wy, r, g, b)

    def _render_subway_train(self, display, line, line_color):
        lr, lg, lb = line_color
        # Dark tunnel wall with subtle station tile stripe & rushing pillars
        for y in range(H):
            for x in range(W):
                display.set_pixel(x, y, 6, 8, 12)
        for x in range(W):
            display.set_pixel(x, 6, _clamp(lr * 0.45), _clamp(lg * 0.45), _clamp(lb * 0.45))
            display.set_pixel(x, 7, 22, 26, 32)
        pillar_off = (self.tick * 2) % 24
        for px in range(-pillar_off, W + 24, 24):
            for y in range(0, H - 5):
                for dx in (0, 1):
                    display.set_pixel(px + dx, y, 16, 20, 26)
        # Train car gliding smoothly across (repeats every 110px)
        car_len = 46
        car_x = W + 8 - ((self.tick * 2) % (W + car_len + 24))
        bob = 0 if (self.tick // 6) % 2 == 0 else 1
        top_y = 12 + bob
        for cx in range(car_len):
            x = car_x + cx
            if x < 0 or x >= W:
                continue
            # Roof
            if 1 <= cx <= car_len - 2:
                display.set_pixel(x, top_y, 130, 140, 155)
            # Stainless steel body
            for y in range(top_y + 1, top_y + 12):
                display.set_pixel(x, y, 165, 175, 190)
            # MTA line accent stripe
            display.set_pixel(x, top_y + 7, lr, lg, lb)
            display.set_pixel(x, top_y + 8, lr, lg, lb)
            # Undercarriage
            display.set_pixel(x, top_y + 12, 48, 52, 60)
        # Lit warm windows + dark doors
        for wx0 in (5, 11, 20, 26, 35, 40):
            for dx in range(4 if wx0 not in (40,) else 3):
                for dy in (2, 3, 4, 5):
                    display.set_pixel(car_x + wx0 + dx, top_y + dy, 255, 224, 120)
        for dx0 in (16, 31):
            for dx in (0, 1, 2):
                for dy in range(2, 11):
                    display.set_pixel(car_x + dx0 + dx, top_y + dy, 95, 105, 120)
                for dy in (3, 4):
                    display.set_pixel(car_x + dx0 + 1, top_y + dy, 255, 230, 145)
        # Headlight beam on front (left) + red tail lights on back (right)
        display.set_pixel(car_x, top_y + 9, 255, 255, 210)
        display.set_pixel(car_x - 1, top_y + 9, 120, 120, 80)
        display.set_pixel(car_x - 2, top_y + 9, 55, 55, 35)
        display.set_pixel(car_x + car_len - 1, top_y + 9, 255, 40, 40)
        # Wheels & occasional rail spark
        for wx in (6, 8, car_len - 9, car_len - 7):
            display.set_pixel(car_x + wx, top_y + 13, 30, 34, 40)
            if self.rng.random() < 0.08:
                display.set_pixel(car_x + wx + 1, 26, 255, 220, 90)
        # Rails & ties
        for x in range(W):
            display.set_pixel(x, 26, 80, 86, 98)
            display.set_pixel(x, 27, 40, 34, 28 if (x + self.tick * 2) % 4 else 58)
            for y in range(28, H):
                display.set_pixel(x, y, 14, 12, 10)
        # Small glowing MTA bullet badge at top-left
        if hasattr(display, 'draw_circle'):
            display.draw_circle(1, 1, line, lr, lg, lb)

    def _render_fire(self, display):
        # Seed bottom two rows with bright coals
        for x in range(W):
            self._fire[H + 1][x] = self.rng.randint(12, 15) if self.rng.random() < 0.85 else self.rng.randint(6, 11)
            self._fire[H][x] = self.rng.randint(10, 15)
        for y in range(H):
            row = self._fire[y]
            below = self._fire[y + 1]
            for x in range(W):
                src_x = (x + self.rng.randint(-1, 1)) % W
                decay = self.rng.choice((0, 0, 1, 1, 2))
                val = max(0, below[src_x] - decay)
                row[x] = val
                if val > 0:
                    r, g, b = _FIRE_PALETTE[min(15, val)]
                    display.set_pixel(x, y, r, g, b)

    def _render_lava(self, display, tint):
        tr, tg, tb = tint
        t = self.tick * 0.045
        blobs = (
            (32 + 20 * math.sin(t * 0.9), 16 + 10 * math.cos(t * 1.1), 58.0),
            (32 + 22 * math.cos(t * 0.7 + 1.5), 16 + 11 * math.sin(t * 0.8 + 0.7), 68.0),
            (32 + 16 * math.sin(t * 1.2 + 3.1), 16 + 9 * math.cos(t * 0.6 + 2.2), 46.0),
            (32 + 18 * math.cos(t * 0.5 + 4.4), 16 + 8 * math.sin(t * 1.0 + 3.9), 52.0),
        )
        # Render at 2x1 step? 64x32 is only 2048 pixels — fast on Pi 4 (~3ms)
        for y in range(H):
            for x in range(W):
                field = 0.0
                for bx, by, r2 in blobs:
                    dx = x - bx
                    dy = y - by
                    field += r2 / (dx * dx + dy * dy + 6.0)
                if field >= 1.15:
                    hi = min(1.0, (field - 1.15) * 1.3)
                    r = _clamp(tr * (0.7 + 0.3 * hi) + 255 * hi * 0.45)
                    g = _clamp(tg * (0.6 + 0.4 * hi) + 220 * hi * 0.35)
                    b = _clamp(tb * (0.7 + 0.3 * hi) + 120 * hi * 0.2)
                    display.set_pixel(x, y, r, g, b)
                elif field >= 0.75:
                    fade = (field - 0.75) / 0.4
                    display.set_pixel(x, y, _clamp(tr * fade * 0.35), _clamp(tg * fade * 0.25), _clamp(tb * fade * 0.4 + 18))
                else:
                    display.set_pixel(x, y, 8, 4, 18)

    def _render_starfield(self, display):
        cx = W / 2.0
        cy = H / 2.0
        for s in self._stars:
            s[2] -= 0.028
            if s[2] <= 0.05:
                s[:] = self._new_star(random_z=False)
            sx = int(cx + (s[0] / s[2]) * 26.0)
            sy = int(cy + (s[1] / s[2]) * 26.0)
            if not (0 <= sx < W and 0 <= sy < H):
                s[:] = self._new_star(random_z=False)
                continue
            bright = _clamp((1.0 - s[2]) * 255)
            display.set_pixel(sx, sy, _clamp(bright * 0.9), _clamp(bright * 0.95), bright)
            if s[2] < 0.35:
                px = int(cx + (s[0] / (s[2] + 0.04)) * 26.0)
                py = int(cy + (s[1] / (s[2] + 0.04)) * 26.0)
                dim = _clamp(bright * 0.4)
                display.set_pixel(px, py, dim, dim, _clamp(dim * 1.1))

    def _render_rain(self, display, tint):
        tr, tg, tb = tint
        for y in range(25, H):
            for x in range(W):
                display.set_pixel(x, y, 8, 12, 22)
        for d in self._drops:
            x, y, sp = d
            ix, iy = int(x), int(y)
            if 0 <= iy < 27:
                display.set_pixel(ix, iy, _clamp(tr * 0.9 + 25), _clamp(tg * 0.9 + 25), _clamp(tb * 0.9 + 25))
                if iy - 1 >= 0:
                    display.set_pixel(ix + 1, iy - 1, _clamp(tr * 0.45), _clamp(tg * 0.45), _clamp(tb * 0.45))
                if iy - 2 >= 0:
                    display.set_pixel(ix + 1, iy - 2, _clamp(tr * 0.2), _clamp(tg * 0.2), _clamp(tb * 0.2))
            d[0] -= sp * 0.22
            d[1] += sp
            if d[1] >= 26:
                if len(self._ripples) < 12 and 1 <= ix < W - 1:
                    self._ripples.append([ix, self.rng.randint(26, H - 2), 0.2, self.rng.uniform(2.5, 5.0)])
                d[0] = self.rng.uniform(0, W + 8)
                d[1] = self.rng.uniform(-12, -1)
                d[2] = self.rng.uniform(0.9, 1.7)
        alive = []
        for rp in self._ripples:
            rx, ry, rad, max_r = rp
            fade = max(0.0, 1.0 - rad / max_r)
            ir = int(rad)
            c = (_clamp(tr * fade), _clamp(tg * fade), _clamp(tb * fade))
            display.set_pixel(rx - ir, ry, *c)
            display.set_pixel(rx + ir, ry, *c)
            rp[2] += 0.35
            if rp[2] < max_r:
                alive.append(rp)
        self._ripples = alive

    def _render_plasma(self, display):
        t = self.tick * 0.08
        for y in range(H):
            vy = math.sin(y * 0.22 + t * 0.7)
            for x in range(W):
                v = (
                    math.sin(x * 0.14 + t)
                    + vy
                    + math.sin((x * 0.12 + y * 0.16) - t * 0.6)
                ) / 3.0
                r, g, b = _hsv_to_rgb(0.5 + 0.5 * v + t * 0.03, 0.9, 0.75)
                display.set_pixel(x, y, r, g, b)

    def _render_aquarium(self, display):
        # Water gradient + sandy floor
        for y in range(H - 3):
            v = y / H
            r, g, b = 4, _clamp(18 + v * 20), _clamp(42 + v * 32)
            for x in range(W):
                display.set_pixel(x, y, r, g, b)
        for y in range(H - 3, H):
            for x in range(W):
                display.set_pixel(x, y, 78, 66, 38 if (x + y) % 3 else 48)
        # Swaying seaweed
        for sx, sh in ((6, 11), (9, 8), (22, 9), (47, 12), (55, 7)):
            for i in range(sh):
                sway = int(round(math.sin(self.tick * 0.08 + sx + i * 0.55) * 0.9))
                display.set_pixel(sx + sway, H - 4 - i, 20, _clamp(110 + i * 8), 46)
        # Rising bubbles
        for b in self._bubbles:
            bx = int(b[0] + math.sin(self.tick * 0.15 + b[1]) * 0.6)
            by = int(b[1])
            display.set_pixel(bx, by, 140, 225, 255)
            b[1] -= b[2]
            if b[1] < 1:
                b[0] = self.rng.uniform(2, W - 2)
                b[1] = H - 4
        # Tropical pixel fish
        for f in self._fish:
            fx, fy, vx, c1, c2, phase = f
            d = 1 if vx >= 0 else -1
            ix = int(fx)
            iy = int(fy + math.sin(self.tick * 0.09 + phase) * 0.9)
            # Tail
            display.set_pixel(ix - 2 * d, iy - 1, *c2)
            display.set_pixel(ix - 2 * d, iy, *c2)
            display.set_pixel(ix - 2 * d, iy + 1, *c2)
            # Body
            display.set_pixel(ix - d, iy - 1, *c1)
            display.set_pixel(ix - d, iy, *c1)
            display.set_pixel(ix - d, iy + 1, *c1)
            display.set_pixel(ix, iy - 1, *c1)
            display.set_pixel(ix, iy, *c1)
            display.set_pixel(ix, iy + 1, *c1)
            display.set_pixel(ix + d, iy, *c1)
            # Eye
            display.set_pixel(ix, iy - 1, 15, 15, 20)
            f[0] += vx
            if d == 1 and f[0] > W + 4:
                f[0] = -4
                f[1] = self.rng.uniform(4, H - 8)
            elif d == -1 and f[0] < -4:
                f[0] = W + 4
                f[1] = self.rng.uniform(4, H - 8)
