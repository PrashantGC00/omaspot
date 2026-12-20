"""Focus mode's "sleeve" scene for kitty, as three images (back to front):

  1. BARS   (redrawn every frame, small): a soft flat wash of the album's colours + the visualizer, a mirrored
            "horizon" of bars running the full width under the sleeve and the record, peak caps falling slowly.
  2. RECORD (every other frame, only the record's box, full resolution): the record pulled half out of the
            sleeve, spinning, drawn with the terminal font's own glyphs (fine ░▒▓ grooves at half-cell size),
            hollow centre, and the pixel-stepped tonearm (rests on the record while playing, lifts when paused).
            The disc is rendered once per rotation phase and cached, so a frame is a paste plus the arm.
  3. STATIC (only when the song, queue or window changes, full resolution): the cover as the sleeve, the big
            title and artist, and "up next".

Everything is flat: no shadow, glow or bevel. Geometry comes from layout(), shared by all three.
"""
import math
import random
import subprocess
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from . import theme as T
from .covers import DEFAULT_PALETTE

FONT = "/usr/share/fonts/TTF/JetBrainsMonoNerdFont-Regular.ttf"
FONT_BOLD = "/usr/share/fonts/TTF/JetBrainsMonoNerdFont-Bold.ttf"
TEXT_ROWS = 6.2                 # height of the stacked details under the sleeve, in cell rows
PHASES = 16                     # cached disc rotations over half a turn (the sheen repeats every π)
_fonts: dict = {}


def font(size: float, bold: bool = False):
    key = (max(6, int(size)), bold)
    f = _fonts.get(key)
    if f is None:
        try:
            f = ImageFont.truetype(FONT_BOLD if bold else FONT, key[0])
        except OSError:
            f = ImageFont.load_default()
        _fonts[key] = f
    return f


@dataclass(frozen=True)
class Layout:
    """Positions in full-resolution pixels of the canvas (W*cw x H*ch)."""
    FW: int
    FH: int
    sx: float          # sleeve left / top / side
    sy: float
    S: float
    cx: float          # record centre / radius / hole radius
    cy: float
    R: float
    hole: float
    pivot: tuple       # tonearm pivot, needle on the record, needle at rest
    on: tuple
    rest: tuple
    band_y: float      # bars: centre line, half height, left / right
    band_h: float
    bx0: float
    bx1: float
    text_y: float      # title block top
    right: float       # right edge of the sleeve + record group
    lyr: tuple | None = None   # lyrics area (x0, y0, x1, y1) while they show
    lyr_column: bool = False   # a column right of the record; else one line under the bars (narrow windows)


LYRIC_ROW = 1.7                 # rows the single lyric line takes under the bars


def layout(FW: int, FH: int, ch: float | None = None, lyrics: float = 0.0,
           lyr_width: float | None = None) -> Layout:
    """Everything centred in the canvas, by what you see:
    horizontally the sleeve's left edge to the record's right edge (the thin tonearm may stick out a little);
    vertically the stack of sleeve, bars (with their reflection) and the title / up-next block.
    lyrics (0..1, eased while they come and go) makes room for them: the group slides left and they get a
    column beside the record; when the window is too narrow for one, they get a line under the bars,
    the sleeve and bars moving up for it. The title block never moves: it's drawn with the layout without lyrics.
    lyr_width = the words' real width, so the group is centred by what you see (None: the most there is)."""
    ch = ch or FH / 34
    gap = FH * 0.03
    text_h = ch * TEXT_ROWS                # title, artist, then UP NEXT + the next song, stacked
    band_h = FH * 0.075                    # (was 0.09: room for a bigger sleeve)
    bars_h = band_h * 1.45                 # bars above the centre line + their reflection below it
    S = min(FH * 0.62, FW * 0.37, FH * 0.92 - (gap * 2 + bars_h + text_h))   # was 0.50 / 0.30 / 0.94
    S = max(S, ch * 4)
    lyr, lyr_gap, lyr_w, row = None, 0.0, 0.0, 0.0
    S0 = S
    if lyrics > 0:
        # the group is 1.54 S wide (below); the tonearm sticks out a little into the gap
        lyr_gap = ch * 2 + S * 0.08
        lyr_w = min(FW * 0.42, ch * 30, FW * 0.92 - S * 1.54 - lyr_gap)
        if lyr_w < ch * 13:                # too narrow: one line, below the bars
            lyr_gap = lyr_w = 0.0
            row = ch * LYRIC_ROW * lyrics
        elif lyr_width is not None:
            lyr_w = min(lyr_w, max(lyr_width, ch * 8))
    base = max(FH * 0.02, (FH - (S0 + gap + bars_h + gap + text_h)) / 2) + S0 + gap + bars_h + gap      # title block top
    if row:                                # what's above the title moves up, smaller if it must
        S = max(ch * 3, min(S, base - row - gap * 2 - bars_h - FH * 0.02))
    R = S * 0.46
    off = S * 0.58                         # record centre, right of the sleeve's centre: it's pulled half out
    visible_w = S / 2 + off + R            # sleeve left edge → record right edge
    sx = (FW - visible_w - (lyr_gap + lyr_w) * lyrics) / 2
    sy = max(FH * 0.02, base - row - gap - bars_h - gap - S)
    cx, cy = sx + S / 2 + off, sy + S / 2
    pivot = (cx + R * 1.05, cy - R * 0.92)
    on = (cx + R * 0.50, cy + R * 0.30)
    rest = (pivot[0] + R * 0.10, pivot[1] + R * 1.05)
    band_y = sy + S + gap + band_h         # the bars' centre line
    text_y = base
    if lyr_w:
        lyr = (cx + R + lyr_gap, sy, cx + R + lyr_gap + lyr_w, sy + S)
    elif lyrics > 0:
        x0 = (FW - S0 * 1.54) / 2          # in line with the title
        lyr = (x0, text_y - row - gap * 0.5, FW - x0, text_y - row - gap * 0.5 + ch * 1.4)
    return Layout(FW, FH, sx, sy, S, cx, cy, R, R * 0.30, pivot, on, rest,
                  band_y, band_h, FW * 0.06, FW * 0.94, text_y, cx + R, lyr, bool(lyr_w))


# ---------------- 1. backdrop + bars ----------------
def _lum(c) -> float:
    """WCAG relative luminance of an (r, g, b)."""
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = c[:3]
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def readable(palette, bg, ratio: float = 3.0):
    """The album colours, each lightened (hue and saturation kept) until it stands out from the window's
    background by at least `ratio` (WCAG contrast; 3:1 is the bar for shapes). Colours already clear of it
    are left alone. Dark covers on a dark window otherwise give bars and particles that vanish into it."""
    import colorsys
    lb = _lum(bg)
    out = []
    for c in palette:
        c = tuple(int(v) for v in c[:3])
        h, l, sat = colorsys.rgb_to_hls(*(v / 255 for v in c))
        for _ in range(40):
            hi, lo = max(_lum(c), lb), min(_lum(c), lb)
            if (hi + 0.05) / (lo + 0.05) >= ratio or l >= 0.95:
                break
            l = min(0.95, l + 0.025)                     # lighter, same hue and saturation
            c = tuple(int(round(v * 255)) for v in colorsys.hls_to_rgb(h, l, sat))
        out.append(c)
    return out


_edges: dict = {}
_grad = None


def backdrop(size, palette, alpha: int = 46, angle: float = 45.0) -> Image.Image:
    """A flat wash between two album colours, mostly see-through. angle (degrees) turns the gradient:
    Turntable drifts it slowly, faster when the music is busy."""
    global _grad
    w, h = size
    if _grad is None:                                  # a big gradient, cropped after turning: no empty corners
        _grad = Image.linear_gradient("L").resize((512, 512))
    mask = _grad.rotate(angle - 45.0 + 90.0, Image.BILINEAR).crop((128, 128, 384, 384)).resize((w, h))
    img = Image.composite(Image.new("RGB", (w, h), tuple(palette[2])), Image.new("RGB", (w, h), tuple(palette[0])), mask)
    img = img.convert("RGBA")
    # fade out towards every edge, so the wash has no hard rectangle against the rows around the canvas
    edge = _edges.get((w, h, alpha))
    if edge is None:
        f = max(2, int(min(w, h) * 0.12))
        edge = Image.new("L", (w, h), 0)
        ImageDraw.Draw(edge).rectangle([f, f, w - 1 - f, h - 1 - f], fill=alpha)
        edge = _edges[(w, h, alpha)] = edge.filter(ImageFilter.GaussianBlur(f * 0.6))
    img.putalpha(edge)
    return img


class Fx:
    """Turntable's small reactions to the music, from cava's 40 levels (left = bass, right = treble):
    particles rise from the bars that are sounding (a burst of big specks on each kick, quick white sparks
    with the highs, slow dust in loud parts); the highs shake the needle and make the bars' caps flash;
    the wash turns, faster when the music is busy. Pure state, stepped once a frame."""
    MAX = 180

    def __init__(self, seed: int = 7):
        self.high = self.energy = 0.0
        # particles: [x, y, vx, vy, phase, age, life, colour (rgb), size (quarter-res px), wobble]
        self.parts: list[list] = []
        self.flash = [0.0] * 40            # per bar: the cap's white flash (1 on a new peak)
        self.angle = 45.0                  # the wash's direction (degrees)
        self._due = 0.0
        self._beat_was = 0.0
        self._since_kick = 9.0
        self.rng = random.Random(seed)

    def _spawn(self, L: "Layout", levels, palette, kind: str):
        """One particle from a bar picked by how loud it is (bass bars on the left, treble on the right)."""
        n = len(levels)
        rng = self.rng
        if kind == "kick":
            lo, hi = 0, max(1, n // 4)
        elif kind == "spark":
            lo, hi = n // 2, n
        else:
            lo, hi = 0, n
        w = [max(0.0, levels[i]) ** 2 + 1e-4 for i in range(lo, hi)]
        i = lo + rng.choices(range(hi - lo), weights=w)[0]
        slot = (L.bx1 - L.bx0) / max(1, n)
        x = L.bx0 + (i + rng.random()) * slot
        top = L.band_y - levels[i] * L.band_h               # from the top of that bar
        col = tuple(palette[min(3, i * 4 // max(1, n))])
        if kind == "kick":
            self.parts.append([x, top, rng.uniform(-1, 1) * L.FW * 0.02, -L.FH * rng.uniform(0.18, 0.32),
                               rng.random() * 6.28, 0.0, rng.uniform(1.0, 1.6), col, 2, 0.4])
        elif kind == "spark":
            white = tuple(int(c + (255 - c) * 0.6) for c in col)
            self.parts.append([x, top, rng.uniform(-1, 1) * L.FW * 0.01, -L.FH * rng.uniform(0.10, 0.22),
                               rng.random() * 6.28, 0.0, rng.uniform(0.5, 0.9), white, 1, 0.2])
        else:
            self.parts.append([x, top, 0.0, -L.FH * rng.uniform(0.03, 0.08),
                               rng.random() * 6.28, 0.0, rng.uniform(2.0, 3.0), col, 1, 1.0])

    def step(self, levels, dt: float, L: "Layout", enabled: bool = True, beat: float = 0.0, palette=None):
        n = len(levels)
        m = max(2, n * 2 // 3)
        raw_high = sum(levels[m:]) / max(1, n - m) if n else 0.0
        raw_energy = sum(levels) / n if n else 0.0
        self.high += (raw_high - self.high) * (1 - math.exp(-dt * (25 if raw_high > self.high else 6)))
        self.energy += (raw_energy - self.energy) * (1 - math.exp(-dt * (25 if raw_energy > self.energy else 6)))
        self.angle = (self.angle + dt * (6 + 80 * self.energy)) % 360      # slow when quiet, turning when busy
        for i in range(len(self.flash)):
            self.flash[i] = max(0.0, self.flash[i] - dt * 2.5)
        self._since_kick += dt
        if enabled and n and palette:
            if beat > 0.45 and self._beat_was <= 0.45 and self._since_kick > 0.15:   # a kick: a burst
                self._since_kick = 0.0
                for _ in range(int(8 + 10 * beat)):
                    if len(self.parts) < self.MAX:
                        self._spawn(L, levels, palette, "kick")
            self._due += dt * (110 * self.high + 18 * self.energy)            # sparks with the highs + dust
            while self._due >= 1 and len(self.parts) < self.MAX:
                self._due -= 1
                self._spawn(L, levels, palette, "spark" if self.rng.random() < self.high / (self.high + 0.15 * self.energy + 1e-6) else "dust")
            self._due = min(self._due, 1.0)
        self._beat_was = beat
        for p in self.parts:
            p[5] += dt
            p[0] += (p[2] + math.sin(p[4] + p[5] * 2.2) * L.FW * 0.006 * p[9]) * dt
            p[1] += p[3] * dt
            p[3] *= (1 - 0.8 * dt)                          # they slow as they rise
        self.parts = [p for p in self.parts if p[5] < p[6]]

    def new_peak(self, i: int):
        if i < len(self.flash):
            self.flash[i] = 1.0                             # full white, fading over ~0.4 s

    def needle(self, ch: float) -> tuple[float, float]:
        """The tonearm tip shaking with the highs (hi-hats, cymbals)."""
        a = min(1.0, self.high * 2.5) * ch * 0.09
        return (self.rng.uniform(-a, a), self.rng.uniform(-a, a))


def particles_layer(L: "Layout", fx: Fx, cw: float, ch: float, scale: float = 0.25):
    """The particles as their own small image over just the cells they're in, so Turntable can put them above
    the sleeve and the record: (image, (col, row, cols, rows)) in canvas cells, or None when there are none.
    Same look as before: 1 or 2 quarter-res pixels each, popping in and fading out."""
    pts = []
    for x, y, _vx, _vy, _ph, age, life, col, size, _w in fx.parts:
        t = age / life
        a = int(220 * (1 - t) if t > 0.15 else 220 * t / 0.15)
        if a > 3:
            pts.append((x, y, size, col + (a,)))
    if not pts:
        return None
    px = 1 / scale                                     # one particle pixel in canvas pixels
    x0 = min(p[0] for p in pts); y0 = min(p[1] for p in pts)
    x1 = max(p[0] + p[2] * px for p in pts); y1 = max(p[1] + p[2] * px for p in pts)
    c0, r0 = max(0, int(x0 // cw)), max(0, int(y0 // ch))
    c1, r1 = int(math.ceil(x1 / cw)), int(math.ceil(y1 / ch))
    if c1 <= c0 or r1 <= r0:
        return None
    img = Image.new("RGBA", (max(1, int((c1 - c0) * cw * scale)), max(1, int((r1 - r0) * ch * scale))), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for x, y, size, fill in pts:
        qx, qy = int((x - c0 * cw) * scale), int((y - r0 * ch) * scale)
        d.rectangle([qx, qy, qx + size - 1, qy + size - 1], fill=fill)
    return img, (c0, r0, c1 - c0, r1 - r0)


def paint_dust(img: Image.Image, L: "Layout", fx: Fx, palette, scale: float):
    """The particles, on the backdrop layer (1 or 2 quarter-res pixels each, flat). Drawn on their own layer and
    blended in: drawing straight onto the wash replaced its pixels, so they came out dark and see-through."""
    if not fx.parts:
        return img
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for x, y, _vx, _vy, _ph, age, life, col, size, _w in fx.parts:
        t = age / life
        a = int(220 * (1 - t) if t > 0.15 else 220 * t / 0.15)     # pop in, fade out
        if a > 3:
            px, py = int(x * scale), int(y * scale)
            d.rectangle([px, py, px + size - 1, py + size - 1], fill=col + (a,))
    img.alpha_composite(layer)
    return img


class Pulse:
    """A 0..1 beat from cava's low bars (bass and kick, the left of the 40). It flashes when the bass jumps
    above its recent level, so a loud song isn't simply brighter but beats, and decays in ~0.25 s."""

    def __init__(self):
        self.avg = 0.0          # the bass's recent level (~0.4 s memory)
        self.value = 0.0
        self.age = 0.0          # seconds of audio seen: eases in, so cava starting from silence isn't a "beat"

    def step(self, levels, dt: float) -> float:
        n = max(1, len(levels) // 6)
        bass = sum(levels[:n]) / n if levels else 0.0
        if bass > 0.01 and self.age == 0.0:
            self.avg = bass                  # first sound: start from its level, or the catch-up reads as a beat
        self.age = self.age + dt if bass > 0.01 else 0.0
        self.avg += (bass - self.avg) * (1 - math.exp(-dt * 2.5))
        onset = max(0.0, bass - self.avg)
        target = min(1.0, bass * 0.45 + onset * 3.4) * min(1.0, self.age / 0.6)
        rate = 40 if target > self.value else 11            # sharper hits             # fast attack, quick release
        self.value += (target - self.value) * (1 - math.exp(-dt * rate))
        return self.value


_pulse_luts: dict = {}


def pulse_backdrop(base: Image.Image, pulse: float, gain: float = 3.6) -> Image.Image:
    """The wash, stronger by up to (1 + gain)x on a beat. Flat: only its opacity changes (no glow or blur)."""
    step = round(pulse * 20)                                 # 21 levels, so the lookup tables are reused
    if step == 0:
        return base
    lut = _pulse_luts.get(step)
    if lut is None:
        k = 1 + gain * step / 20
        lut = _pulse_luts[step] = [min(255, int(v * k)) for v in range(256)]
    img = base.copy()
    img.putalpha(base.getchannel("A").point(lut))
    return img


def paint_bars(base: Image.Image, L: Layout, shown, peaks, palette, scale: float, beat: float = 0.0,
               flash=None) -> Image.Image:
    """Mirrored bars on the horizon: up from the centre line in the album's colours, a fainter reflection down."""
    img = base.copy()
    bars = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(bars)
    n = len(shown)
    x0, x1 = L.bx0 * scale, L.bx1 * scale
    cy, hh = L.band_y * scale, L.band_h * scale
    slot = (x1 - x0) / n
    bw = max(1.0, slot * 0.55)
    a_up, a_down = int(170 + 85 * beat), int(60 + 50 * beat)      # on a beat the bars flash brighter and jump
    for i in range(n):
        col = tuple(palette[min(3, i * 4 // n)])
        x = x0 + i * slot + (slot - bw) / 2
        bh = min(1.0, shown[i] * (1 + 0.35 * beat)) * hh
        if bh >= 0.5:
            d.rectangle([x, cy - bh, x + bw, cy], fill=col + (a_up,))
            d.rectangle([x, cy + 1, x + bw, cy + 1 + bh * 0.45], fill=col + (a_down,))
        ph = peaks[i] * hh
        if ph > bh + 1:
            cap = tuple(palette[3])
            fl = flash[i] if flash and i < len(flash) else 0.0
            if fl > 0.01:                                        # a new peak: the cap flashes white
                cap = tuple(int(c + (255 - c) * fl) for c in cap)
            thick = 1 + 1.5 * fl                                  # and grows while it flashes
            d.rectangle([x, cy - ph - thick, x + bw, cy - ph], fill=cap + (int(170 + 85 * fl),))
    bars = bars.convert("RGBa").filter(ImageFilter.GaussianBlur(0.8)).convert("RGBA")   # soft edges, premultiplied
    img.alpha_composite(bars)
    return img


# ---------------- 2. record ----------------
def swap_distance(L: Layout) -> float:
    """How far the record slides left to go fully back into the sleeve (centre on the sleeve's centre)."""
    return L.cx - (L.sx + L.S / 2)


def swap_shift(L: Layout, t: float) -> float:
    """The record's slide at swap time t (0..1): in behind the sleeve, then back out with the new song."""
    if t >= 1:
        return 0.0
    u = t / 0.5 if t < 0.5 else (1 - t) / 0.5
    e = u * u * (3 - 2 * u)                                 # smoothstep
    return swap_distance(L) * e


def record_box(L: Layout, cw: float, ch: float, shift: float = 0.0):
    """The cell box (col, row, cols, rows) holding the record and the tonearm at any lift
    (and, mid-swap, the record slid `shift` px left)."""
    xs = [L.cx - shift - L.R, L.cx + L.R, L.pivot[0] + cw, L.rest[0] + cw]
    ys = [L.cy - L.R, L.cy + L.R, L.pivot[1] - ch, L.rest[1] + ch]
    c0, r0 = int(min(xs) // cw), int(min(ys) // ch)
    c1, r1 = int(math.ceil(max(xs) / cw)), int(math.ceil(max(ys) / ch))
    return c0, r0, c1 - c0, r1 - r0


def groove_glyph(angle: float, heavy: bool) -> str:
    """The box-drawing stroke along a circle at `angle` (radians, screen coordinates, y down)."""
    t = math.degrees(angle + math.pi / 2) % 180            # direction of the tangent, 0-180°
    if t < 22.5 or t >= 157.5:
        return "━" if heavy else "─"
    if t < 67.5:
        return "╲"
    if t < 112.5:
        return "┃" if heavy else "│"
    return "╱"


def _tinted(c, tint, k: float):
    return c if tint is None else tuple(int(a + (b - a) * k) for a, b in zip(c, tint))


def disc(R: float, hole: float, tw: float, th: float, phase: float, glyph_tile, tint=None) -> Image.Image:
    """The record at one rotation: grooves drawn as box-drawing strokes along each ring (─ │ ╱ ╲), shades
    alternating ring by ring, a sheen of heavy strokes (━ ┃) that turns with the record, a brighter rim,
    edges fading out. Hollow centre."""
    size = int(math.ceil(R * 2)) + 2
    c = size / 2
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    # one smooth translucent body; tint (the album's colour) gives a faint coloured-vinyl cast, flat
    ImageDraw.Draw(img).ellipse([c - R, c - R, c + R, c + R], fill=_tinted((14, 15, 16), tint, 0.10) + (215,))
    grooves = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    cols, rows = int(size / tw) + 1, int(size / th) + 1
    shades = tuple(_tinted(x, tint, 0.18) for x in ((92, 98, 102), (58, 64, 68), (76, 82, 86)))
    for gy in range(rows):
        for gx in range(cols):
            px, py = (gx + 0.5) * tw, (gy + 0.5) * th
            dx, dy = px - c, py - c
            r = math.hypot(dx, dy)
            if r > R or r < hole:
                continue
            a = math.atan2(dy, dx)
            sheen = math.cos(2 * ((a - phase) % (2 * math.pi)))
            if r > R - th * 0.8:
                glyph, fg = groove_glyph(a, False), (118, 124, 128)          # rim
            elif sheen > 0.93:
                glyph, fg = groove_glyph(a, True), (196, 202, 206)
            elif sheen > 0.78:
                glyph, fg = groove_glyph(a, False), (142, 148, 152)
            else:
                ring = int(r / min(tw, th) * 0.9) % 3
                glyph, fg = groove_glyph(a, False), shades[ring]
            edge = max(0.0, (r - (R - th)) / th)
            alpha = 235 if edge < 0.34 else 170 if edge < 0.67 else 110
            grooves.alpha_composite(glyph_tile(glyph, fg, alpha, int(math.ceil(tw)), int(math.ceil(th))),
                                    (int(gx * tw), int(gy * th)))
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse([c - R, c - R, c + R, c + R], fill=255)
    md.ellipse([c - hole, c - hole, c + hole, c + hole], fill=0)
    grooves.putalpha(ImageChops.multiply(grooves.getchannel("A"), mask))
    img.alpha_composite(grooves)
    hole_mask = Image.new("L", (size, size), 255)
    ImageDraw.Draw(hole_mask).ellipse([c - hole, c - hole, c + hole, c + hole], fill=0)
    img.putalpha(ImageChops.multiply(img.getchannel("A"), hole_mask))   # hollow centre (user's choice)
    return img.filter(ImageFilter.GaussianBlur(0.3))


LABEL_PHASES = 48              # rotations of the cover in the record's hole, over one full turn


def label(cover, hole: float, phase_i: int) -> Image.Image:
    """The song's cover as a round record label filling the hole, turned phase_i / LABEL_PHASES of a turn
    (clockwise, with the record's sheen)."""
    d = max(2, int(hole * 2))
    k = 3                                                  # drawn 3x and scaled down: a smooth round edge
    big = cover.resize((d * k, d * k), Image.LANCZOS).rotate(-360 * phase_i / LABEL_PHASES, Image.BICUBIC)
    mask = Image.new("L", big.size, 0)
    ImageDraw.Draw(mask).ellipse([0, 0, d * k - 1, d * k - 1], fill=255)
    big = big.convert("RGBA")
    big.putalpha(mask)
    return big.resize((d, d), Image.LANCZOS)


def paint_record(L: Layout, box, cw: float, ch: float, disc_img, lift: float, label_img=None,
                 shift: float = 0.0, jitter=(0.0, 0.0)) -> Image.Image:
    """The record's box: the cached disc phase plus the tonearm (0 = on the record, 1 = lifted to rest).
    label_img (the song's cover, round) fills the hollow centre while a playlist is the sleeve."""
    c0, r0, cols, rows = box
    ox, oy = c0 * cw, r0 * ch
    img = Image.new("RGBA", (int(round(cols * cw)), int(round(rows * ch))), (0, 0, 0, 0))
    if label_img is not None:
        img.alpha_composite(label_img, (int(L.cx - shift - ox - label_img.width / 2), int(L.cy - oy - label_img.height / 2)))
    if disc_img is not None:
        img.alpha_composite(disc_img, (int(L.cx - shift - ox - disc_img.width / 2), int(L.cy - oy - disc_img.height / 2)))
    px, py = L.pivot[0] - ox, L.pivot[1] - oy
    ex = L.on[0] + (L.rest[0] - L.on[0]) * lift - ox + jitter[0] * (1 - lift)     # the tip shakes with the highs
    ey = L.on[1] + (L.rest[1] - L.on[1]) * lift - oy + jitter[1] * (1 - lift)
    k = max(2, int(cw * 0.45))             # one "pixel" of the stepped arm
    coarse = Image.new("RGBA", (img.width // k + 1, img.height // k + 1), (0, 0, 0, 0))
    ImageDraw.Draw(coarse).line([(px / k, py / k), (ex / k, ey / k)], fill=(200, 204, 206, 255), width=1)
    img.alpha_composite(coarse.resize((coarse.width * k, coarse.height * k), Image.NEAREST).crop((0, 0, img.width, img.height)))
    d = ImageDraw.Draw(img)
    f = font(ch * 0.86)
    d.text((px - cw / 2, py - ch / 2), "◉", font=f, fill=(157, 162, 165, 255))
    d.text((ex - cw / 2, ey - ch / 2), "■", font=f, fill=(200, 204, 206, 255))
    return img


# ---------------- 3b. the big title (its own layer, so a long one can scroll) ----------------
TITLE_GAP = 3.0                 # cells between the end of a scrolling title and its next pass


def title_font(ch: float):
    return font(ch * 2.1, bold=True)


def thumb_side(ch: float) -> float:
    """The song cover beside the title (when the sleeve is a playlist's): as tall as title + artist."""
    return ch * 3.5


def text_x(L: Layout, ch: float, thumb: bool) -> float:
    """Where the title / artist / up next start: the sleeve's left edge, or right of the song thumbnail."""
    return L.sx + (thumb_side(ch) + ch * 0.6 if thumb else 0.0)


THUMB_RISE = 0.5               # rows the new song's cover slides up while it fades in


def thumb_box(L: Layout, cw: float, ch: float):
    """The cell box of the song thumbnail's layer: the thumbnail plus room to slide up into place."""
    top = L.text_y + ch * 0.1
    c0, r0 = int(L.sx // cw), int(top // ch)
    c1 = int(math.ceil((L.sx + thumb_side(ch)) / cw))
    r1 = int(math.ceil((top + thumb_side(ch) + ch * THUMB_RISE) / ch))
    return c0, r0, c1 - c0, r1 - r0


def paint_thumb(L: Layout, box, cw: float, ch: float, cover, prev=None, t: float = 1.0) -> Image.Image:
    """The song's cover by the title. Mid-change (t < 1) the old one fades out while the new one
    fades in, sliding up THUMB_RISE rows into place (eased)."""
    c0, r0, cols, rows = box
    img = Image.new("RGBA", (int(round(cols * cw)), int(round(rows * ch))), (0, 0, 0, 0))
    ts = int(thumb_side(ch))
    x, y = int(L.sx - c0 * cw), int(L.text_y + ch * 0.1 - r0 * ch)
    e = 1 - (1 - max(0.0, min(1.0, t))) ** 3           # ease-out
    for im, a, dy in ((prev, 1 - e, 0.0), (cover, e, (1 - e) * ch * THUMB_RISE)):
        if im is None or a <= 0.01:
            continue
        tile = im.resize((ts, ts), Image.LANCZOS).convert("RGBA")
        if a < 1:
            tile.putalpha(int(255 * a))
        img.alpha_composite(tile, (x, int(y + dy)))
    return img


def title_box(L: Layout, cw: float, ch: float, thumb: bool = False):
    """The cell box (col, row, cols, rows) of the title band: the text's left edge to the record's right."""
    c0, r0 = int(text_x(L, ch, thumb) // cw), int(L.text_y // ch)
    c1, r1 = int(math.ceil(L.right / cw)), int(math.ceil((L.text_y + ch * 2.45) / ch))
    return c0, r0, c1 - c0, r1 - r0


def title_overflows(L: Layout, title: str, ch: float, thumb: bool = False) -> bool:
    return title_font(ch).getlength(title) > (L.right - text_x(L, ch, thumb))


def paint_title(L: Layout, box, cw: float, ch: float, title: str, hi: str, offset: float = 0.0,
                thumb: bool = False) -> Image.Image:
    """The title band. offset (px) slides a long title left; it loops with a gap and fades at the right edge."""
    c0, r0, cols, rows = box
    img = Image.new("RGBA", (int(round(cols * cw)), int(round(rows * ch))), (0, 0, 0, 0))
    f = title_font(ch)
    tx = text_x(L, ch, thumb)
    x0, y0 = tx - c0 * cw, L.text_y - r0 * ch
    band = L.right - tx
    text = title or "Nothing playing"
    d = ImageDraw.Draw(img)
    if f.getlength(text) <= band:
        d.text((x0, y0), text, font=f, fill=hi)
        return img
    loop = f.getlength(text) + TITLE_GAP * cw * 2
    for k in (0, 1):
        d.text((x0 - offset + k * loop, y0), text, font=f, fill=hi)
    # clip to the band, with a soft fade where the text runs out of it
    mask = Image.new("L", img.size, 0)
    fade = int(cw * 3)
    md = ImageDraw.Draw(mask)
    md.rectangle([x0, 0, x0 + band - fade, img.height], fill=255)
    for i in range(fade):
        md.line([(x0 + band - fade + i, 0), (x0 + band - fade + i, img.height)], fill=int(255 * (1 - i / fade)))
        if offset > 0:                                   # mid-scroll: soft on the left too
            md.line([(x0 + i, 0), (x0 + i, img.height)], fill=int(255 * i / fade))
    img.putalpha(ImageChops.multiply(img.getchannel("A"), mask))
    return img


# ---------------- 3. sleeve + type ----------------
def fit(text: str, f, width: float) -> str:
    """Shorten with … to fit a pixel width."""
    if f.getlength(text) <= width:
        return text
    while text and f.getlength(text + "…") > width:
        text = text[:-1]
    return text.rstrip() + "…"


HEART, HEART_OFF = "\uf004", "\uf08a"   # Nerd Font hearts: saved / not saved


def sub_line(L: Layout, ch: float, thumb: bool):
    """(x, y, width) of the "artist · album" line; the heart sits at its right end."""
    x = text_x(L, ch, thumb)
    return x, L.text_y + ch * 2.5, L.right - x - ch * 1.6


def upnext_thumb(ch: float) -> float:
    return ch * 1.75


def targets(L: Layout, ch: float, thumb: bool, sub: str, artist: str, heart: bool, spans=None):
    """Clickable spots, as (name, (x0, y0, x1, y1)) in canvas pixels: the sleeve, the song thumbnail,
    the artist and album parts of the "artist · album" line, and the heart."""
    out = [("sleeve", (L.sx, L.sy, L.sx + L.S, L.sy + L.S))]
    if thumb:
        ts = thumb_side(ch)
        out.append(("thumb", (L.sx, L.text_y + ch * 0.1, L.sx + ts, L.text_y + ch * 0.1 + ts)))
    x, y, w = sub_line(L, ch, thumb)
    small = font(ch * 0.95)
    shown = fit(sub, small, w)
    a_w = min(small.getlength(artist), small.getlength(shown)) if artist else 0.0
    if spans:                                          # each name on its own: "artist:<index>"
        for s, e, i in spans:
            x0, x1 = x + small.getlength(shown[:s]), x + min(small.getlength(shown[:e]), a_w)
            if x1 > x0:
                out.append((f"artist:{i}", (x0, y, x1, y + ch * 1.15)))
    elif a_w:
        out.append(("artist", (x, y, x + a_w, y + ch * 1.15)))
    rest = small.getlength(shown)
    if rest > a_w + small.getlength(" · "):
        out.append(("album", (x + a_w + small.getlength(" · "), y, x + rest, y + ch * 1.15)))
    if heart:
        out.append(("heart", (L.right - ch * 1.3, y, L.right, y + ch * 1.15)))
    return out


def paint_static(L: Layout, cw: float, ch: float, cover, title: str, sub: str, up_next, colors,
                 sleeve=None, playlist: str = "", position=None, liked=None, hint: str = "",
                 part: str = "all") -> Image.Image:
    """Full-resolution layer: the sleeve (flat), the big title and artist, and up next.
    The sleeve is the cover, or the playlist's cover (sleeve) with "PLAYLIST · name · 12 / 48" over the text
    block and a thin progress line under the sleeve; the song's cover then sits by the title (its own layer,
    paint_thumb). position = (i, n); liked = True / False / None (unknown: no heart); hint = a caption
    shown on the sleeve while the mouse is over it ("Open playlist").
    part: "sleeve" or "text" draws just that: the sleeve slides for lyrics, the text stays put."""
    hi, soft, acc, dim = colors
    img = Image.new("RGBA", (L.FW, L.FH), (0, 0, 0, 0))
    side = int(L.S)
    front = None if part == "text" else sleeve if sleeve is not None else cover
    if front is not None and side > 8:                 # nothing playing: no placeholder sleeve
        img.paste(front.resize((side, side), Image.LANCZOS), (int(L.sx), int(L.sy)))
    thumb = sleeve is not None and cover is not None
    d = ImageDraw.Draw(img)
    if hint and front is not None:                     # bottom-left of the sleeve, a small dark chip
        hf = font(ch * 0.66, bold=True)
        pad = ch * 0.35
        hw, hh = hf.getlength(hint) + pad * 2, ch * 1.1
        hx, hy = L.sx + pad, L.sy + L.S - hh - pad
        chip = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(chip).rounded_rectangle([hx, hy, hx + hw, hy + hh], radius=hh / 2, fill=(10, 11, 12, 190))
        img.alpha_composite(chip)
        d.text((hx + pad, hy + (hh - ch * 0.66) / 2 - ch * 0.08), hint, font=hf, fill=hi)
    if part != "text" and sleeve is not None and position and position[1]:     # the playlist's progress, a thin line under the sleeve
        ly0 = L.sy + L.S + ch * 0.35
        lh = max(2.0, ch * 0.12)
        d.rectangle([L.sx, ly0, L.sx + L.S, ly0 + lh], fill=_rgba(soft, 60))
        d.rectangle([L.sx, ly0, L.sx + L.S * position[0] / position[1], ly0 + lh], fill=acc)
    if part == "sleeve":
        return img
    if sleeve is not None and playlist:                # in the gap between the bars' reflection and the title
        lab = font(ch * 0.62, bold=True)
        ly = L.text_y - ch * 0.8
        d.text((L.sx, ly), "PLAYLIST", font=lab, fill=acc)
        nx = L.sx + lab.getlength("PLAYLIST  ")
        tail = f"  ·  {position[0]} / {position[1]}" if position else ""   # where the song sits in it
        name = fit(playlist, lab, L.right - nx - lab.getlength(tail))
        d.text((nx, ly), name, font=lab, fill=soft)
        if tail:
            d.text((nx + lab.getlength(name), ly), tail, font=lab, fill=soft)
    # stacked, left-aligned with the sleeve (or the thumbnail's right), as wide as the sleeve + record:
    #   Title (big) / artist · album  ♥ / UP NEXT / the next song (small)
    x, sy_, sw = sub_line(L, ch, thumb)
    w = L.right - x
    small = font(ch * 0.95)
    y = L.text_y                      # the big title itself is its own layer (paint_title): long ones scroll
    d.text((x, sy_), fit(sub, small, sw), font=small, fill=soft)
    if liked is not None:
        hf = font(ch * 1.0)
        glyph = HEART if liked else HEART_OFF
        d.text((L.right - hf.getlength(glyph), sy_), glyph, font=hf, fill=acc if liked else soft)
    if up_next:
        label, line = font(ch * 0.65, bold=True), font(ch * 0.72)
        top = y + ch * 4.0
        entry = up_next[0]
        name, artist = entry[0], entry[1]
        nimg = entry[2] if len(entry) > 2 else None
        ux = x
        if nimg is not None:                           # the next song's cover, left of UP NEXT + its line
            us = int(upnext_thumb(ch))
            img.paste(nimg.resize((us, us), Image.LANCZOS), (int(x), int(top + ch * 0.1)))
            ux = x + us + ch * 0.5
        uw = L.right - ux
        d.text((ux, top), "UP NEXT", font=label, fill=acc)
        yy = top + ch * 0.95
        n_txt = fit(name, line, uw * 0.7)                       # the song name gets the room first
        d.text((ux, yy), n_txt, font=line, fill=hi)
        if artist:                                               # Title • Artist
            dot_x = ux + line.getlength(n_txt + " ")
            d.text((dot_x, yy), "•", font=line, fill=acc)
            a_x = dot_x + line.getlength("• ")
            d.text((a_x, yy), fit(artist, line, ux + uw - a_x), font=line, fill=soft)   # dim vanished on the see-through window
    return img


# ---------------- 4. lyrics ----------------
_karaoke: dict = {}


def _raw_spread(c) -> float:
    """How far apart a palette colour's channels were on the cover itself. covers.extract_palette mixes
    dark colours (channel sum < 120) 35% toward (200, 200, 200), which shrinks a deep navy's spread to
    0.65x; such a colour (every channel ≥ 70, sum < 288) is measured as it was before the mix."""
    spread = max(c) - min(c)
    if min(c) >= 70 and sum(c) < 0.65 * 120 + 3 * 70:
        return spread / 0.65
    return spread


def karaoke_colour(palette, bg: str, hi: str) -> str:
    """The colour sung words light up in: the cover's most colourful colour, its lightness moved toward the
    theme's text colour (lighter on a dark window, darker on a light one) until it reads as text (4.5:1).
    Only real, coloured cover colours count: greys and faint tints (JPEG noise, cream paper) are left out
    before the pick, and so is the default palette that pads covers with few colours (or stands in for no
    cover). Nothing left, or no way to reach 4.5:1: `hi`. Cached: it runs every Turntable frame."""
    import colorsys
    key = (tuple(tuple(int(v) for v in c[:3]) for c in palette or []), bg, hi)
    if key in _karaoke:
        return _karaoke[key]
    pad = {tuple(c) for c in DEFAULT_PALETTE}
    best = T.most_colourful([c for c in key[0] if c not in pad and _raw_spread(c) >= 40])
    out = hi
    if best is not None:
        lb = _lum(T.rgb(bg))
        up = _lum(T.rgb(hi)) >= lb                     # which way text goes on this window
        h, l, s = colorsys.rgb_to_hls(*(v / 255 for v in best))
        s = min(1.0, max(s, 0.35))
        l = max(l, 0.58) if up else min(l, 0.42)
        for _ in range(40):
            c = tuple(int(round(v * 255)) for v in colorsys.hls_to_rgb(h, l, s))
            a, b = max(_lum(c), lb), min(_lum(c), lb)
            if (a + 0.05) / (b + 0.05) >= 4.5:
                out = T.hexc(c)
                break
            l += 0.025 if up else -0.025
            if not 0.0 <= l <= 1.0:
                break
    if len(_karaoke) > 64:
        _karaoke.clear()
    _karaoke[key] = out
    return out


BREAK = "\uf001"                # an instrumental break: a music note


def lyric_font(lines, size: float):
    """The bold UI font, or one that has the song's script (JetBrains Mono has no Japanese, Korean, …)."""
    ch = next((c for _ms, t in lines for c in t if ord(c) >= 0x0590 and not 0x1E00 <= ord(c) < 0x2E80), None)
    if ch is None:
        return font(size, bold=True)
    key = ("script", ord(ch), max(6, int(size)))
    if key not in _fonts:
        _fonts[key] = font(size, bold=True)
        try:
            out = subprocess.run(["fc-list", f":charset={ord(ch):x}", "file", "index", "style"], capture_output=True,
                                 text=True, timeout=3).stdout.splitlines()
            out.sort(key=lambda s: ("Bold" not in s, "Sans" not in s, s))
            path, rest = out[0].split(":", 1)
            index = int(rest.split("index=")[1].split(":")[0]) & 0xFFFF
            _fonts[key] = ImageFont.truetype(path, key[2], index=index)
        except (OSError, IndexError, ValueError, subprocess.SubprocessError):
            pass
    return _fonts[key]


def wrap(text: str, f, width: float) -> list[str]:
    """Break a line to fit a pixel width: between words, or inside one that is too long (or has no spaces)."""
    rows, row = [], ""
    for word in text.split():
        if row and f.getlength(f"{row} {word}") > width:
            rows.append(row)
            row = word
        else:
            row = f"{row} {word}" if row else word
        while f.getlength(row) > width and len(row) > 1:
            n = next((i for i in range(len(row) - 1, 1, -1) if f.getlength(row[:i]) <= width), 1)
            rows.append(row[:n])
            row = row[n:]
    return rows + [row] if row else rows


def lyric_rows(lines, f, width: float):
    """Every line wrapped into one even list of rows: ([(line, text)], [each line's first row], widest row in px)."""
    rows, first = [], []
    for i, (_ms, text) in enumerate(lines):
        first.append(len(rows))
        rows += [(i, r) for r in wrap(text, f, width) or [BREAK]]
    return rows, first, max((f.getlength(r) for _i, r in rows), default=0.0)


def lyric_grid(L: Layout, ch: float):
    """(rows shown, row height): evenly spaced from the record's top to its bottom; an odd number, so there is
    a middle row level with the record's centre."""
    n = max(3, round(2 * L.R / (ch * 1.7)))
    n -= 1 - n % 2
    return n, 2 * L.R / n


_masks: dict = {}


def _row_mask(text: str, f):
    """(a row's letters as a mask, its top relative to the middle of the row). Cached: drawing the text
    itself is the slow part, and the same rows are drawn again in every frame of a glide or fade."""
    key = (text, id(f))
    m = _masks.get(key)
    if m is None:
        if len(_masks) > 600:
            _masks.clear()
        x0, y0, x1, y1 = f.getbbox(text, anchor="lm")
        mask = Image.new("L", (max(1, math.ceil(x1)), max(1, math.ceil(y1 - y0))), 0)
        ImageDraw.Draw(mask).text((0, -y0), text, font=f, fill=255, anchor="lm")
        m = _masks[key] = (mask, y0)
    return m


def _draw_row(img, text: str, f, x: int, mid: float, fill, sung_fill=None, sung: float = 0.0):
    """One row of lyrics, its middle at `mid`. sung_fill colours its first `sung` letters (karaoke)."""
    mask, dy = _row_mask(text, f)
    parts = [(fill, 0, mask.width)]
    if sung_fill is not None:
        split, left = 0.0, sung                        # letters sung → a pixel column in this row
        for i, c in enumerate(text):
            if left <= 0:
                break
            if not c.isspace():
                x0, x1 = f.getlength(text[:i]), f.getlength(text[:i + 1])
                split, left = x0 + (x1 - x0) * min(1.0, left), left - 1
        cut = min(mask.width, round(split)) if left <= 0 else mask.width
        parts = [(sung_fill, 0, cut), (fill, cut, mask.width)]
    y = round(mid + dy)
    top = max(0, -y)                                   # a row sliding past the image's top
    for colour, a, b in parts:
        b = min(b, img.width - x)
        if b <= a or y >= img.height or top >= mask.height:
            continue
        m = mask.crop((a, top, b, mask.height))
        tile = Image.new("RGBA", m.size, colour[:3] + (0,))
        tile.putalpha(m.point([v * colour[3] // 255 for v in range(256)]))
        img.alpha_composite(tile, (x + a, y + top))


def static_box(L: Layout, cw: float):
    """(first pixel, width) of the sleeve + type layer: just the columns it draws in."""
    x0 = int(L.sx // cw * cw)
    return x0, min(L.FW, math.ceil(L.right + cw)) - x0


def lyrics_box(L: Layout, cw: float, ch: float):
    """The cells the lyrics cover: (col, row, cols, rows), inside the canvas."""
    x0, y0, x1, y1 = L.lyr
    c0, r0 = int(x0 // cw), max(0, int(y0 // ch))
    c1, r1 = min(math.ceil(x1 / cw), int(L.FW // cw)), min(math.ceil(y1 / ch), int(L.FH // ch))
    return c0, r0, max(1, c1 - c0), max(1, r1 - r0)


def paint_lyrics(L: Layout, box, cw: float, ch: float, lines, rows, first, f, pos: float, colors,
                 alpha: float = 1.0, hover: int | None = None, sung=None, lit: str | None = None):
    """(image, [(y0, y1, line)] for clicks). pos is the current line, fractional while it glides to the next.
    The rows always fill the record's height: the current line is bright and level with the record's centre,
    except near the song's start and end, where the column stays full and the bright line moves instead.
    sung = (line, letters sung) while karaoke runs: that line lights up letter by letter.
    lit = the colour of the current line instead of `hi` (karaoke: from the cover)."""
    hi, soft = colors
    lit = lit or hi
    c0, r0, cols, nrows = box
    img = Image.new("RGBA", (int(round(cols * cw)), int(round(nrows * ch))), (0, 0, 0, 0))
    ox, oy = c0 * cw, r0 * ch
    x0, y0, x1, y1 = L.lyr
    if not L.lyr_column:                                # narrow window: just the current line
        i = round(pos)
        if i >= 0:
            text, bright = fit(lines[i][1] or BREAK, f, x1 - x0), _rgba(lit, int(255 * alpha))
            if sung and sung[0] == i:
                _draw_row(img, text, f, int(x0 - ox), y0 - oy + ch * 0.6, _rgba(soft, int(165 * alpha)), bright, sung[1])
            else:
                _draw_row(img, text, f, int(x0 - ox), y0 - oy + ch * 0.6, bright)
        return img, []
    n, pitch = lyric_grid(L, ch)
    at = max(0.0, min(len(first) - 1, pos))
    i0 = int(at)
    i1 = min(i0 + 1, len(first) - 1)
    cur = first[i0] + (first[i1] - first[i0]) * (at - i0)            # the current line's first row
    last = len(rows) - n                                             # scrolled this far, the last row is at the bottom
    scroll = min(max(cur - n // 2, 0.0), last) if last > 0 else last / 2     # a short song is centred
    hits = []
    for k in range(max(0, int(scroll) - 1), min(len(rows), int(scroll) + n + 2)):
        i, text = rows[k]
        slot = k - scroll                                            # 0 = the top row, n - 1 = the bottom one
        fade = min(1.0, 1 + slot, n - slot)                          # sliding in or out at the ends
        # the outer rows are dimmer only where more lyrics follow
        fade *= 1 - 0.6 * max(0.0, 1 - max(0.0, slot) / 2) * min(1.0, max(0.0, scroll))
        fade *= 1 - 0.6 * max(0.0, 1 - max(0.0, n - 1 - slot) / 2) * min(1.0, max(0.0, last - scroll))
        if fade <= 0.03:
            continue
        on = 1.0 if i == hover else max(0.0, 1 - abs(i - pos))       # how much it's the current line
        s, h = _rgba(soft, 0), _rgba(hi if i == hover and abs(i - pos) >= 1 else lit, 0)
        shade = lambda on: tuple(int(s[c] + (h[c] - s[c]) * on) for c in range(3)) \
            + (int(255 * alpha * fade * (0.62 + 0.38 * on)),)
        cy = L.cy - L.R + (slot + 0.5) * pitch
        if sung and sung[0] == i:                                    # karaoke: the letters of earlier rows are done
            before = sum(len("".join(rows[j][1].split())) for j in range(first[i], k))
            _draw_row(img, text, f, int(x0 - ox), cy - oy, shade(on * 0.15), shade(on), sung[1] - before)
        else:
            _draw_row(img, text, f, int(x0 - ox), cy - oy, shade(on))
        hits.append((cy - pitch / 2, cy + pitch / 2, i))
    return img, hits


def _rgba(hex_colour: str, a: int):
    h = hex_colour.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)
