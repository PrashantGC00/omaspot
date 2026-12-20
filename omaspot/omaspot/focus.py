"""Focus mode: the whole view is composed as one grid of terminal cells.

Back to front:
  1. cava visualizer, 24 bars in the album's 4 colours, blurred and half see-through (Pillow, half-block pixels)
  2. the song cover, centred (half-block pixels)
  3. the record, drawn with text symbols (░▒▓█, ◉│╯╭─■), its colours mixed with what's behind it so it
     reads as translucent and slightly soft. The label is the cover itself, turning with the record.

A terminal can't layer an image under text or blur anything, so all mixing happens here, per cell.
"""
import asyncio
import math
import time

from PIL import Image, ImageDraw, ImageFilter
from rich.segment import Segment
from rich.style import Style
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget

from . import config, kittygfx, scene
from . import theme as T
from .covers import DEFAULT_PALETTE, mix, to_hex
from .util import artist_text

OMEGA = 2 * math.pi / 1.8          # 33⅓ rpm
CAVA_CONF = config.CACHE / "cava.conf"


def _bg():
    """The theme background as RGB (read live, so a theme reload applies)."""
    return T.rgb(T.C.bg)


# ---------------- cava ----------------
class Cava:
    """Runs cava with raw ASCII output on stdout and keeps the latest 24 levels (0..1)."""

    def __init__(self, bars: int = 24):
        self.bars = bars
        self.levels = [0.0] * bars
        self.proc = None
        self.task = None

    def _write_conf(self):
        CAVA_CONF.parent.mkdir(parents=True, exist_ok=True)
        CAVA_CONF.write_text(
            "[general]\nbars = %d\nframerate = 30\n\n[input]\nmethod = pipewire\nsource = auto\n\n"
            "[output]\nmethod = raw\nraw_target = /dev/stdout\ndata_format = ascii\nascii_max_range = 100\n"
            "bar_delimiter = 59\nframe_delimiter = 10\n\n[smoothing]\nnoise_reduction = 70\n" % self.bars)

    async def start(self):
        if self.proc:
            return
        self._write_conf()
        try:
            self.proc = await asyncio.create_subprocess_exec(
                "cava", "-p", str(CAVA_CONF), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            self.proc = None
            return
        self.task = asyncio.create_task(self._read())

    async def _read(self):
        try:
            while self.proc and self.proc.stdout:
                line = await self.proc.stdout.readline()
                if not line:
                    break
                vals = [v for v in line.decode(errors="ignore").strip().split(";") if v]
                if len(vals) >= self.bars:
                    self.levels = [min(1.0, int(v) / 100) for v in vals[: self.bars]]
        except (asyncio.CancelledError, ValueError):
            pass

    async def stop(self):
        if self.task:
            self.task.cancel()
            self.task = None
        if self.proc:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), 2)
            except (ProcessLookupError, asyncio.TimeoutError):
                pass
            self.proc = None
        self.levels = [0.0] * self.bars


# ---------------- the canvas ----------------
class FocusCanvas(Widget):
    DEFAULT_CSS = "FocusCanvas { width: 1fr; height: 1fr; }"

    def __init__(self, **kw):
        super().__init__(**kw)
        self.playing = False
        self.cover: Image.Image | None = None
        self.sleeve: Image.Image | None = None   # a playlist's cover: the sleeve, with the song's by the title
        self.sleeve_name = ""
        self.sleeve_key = None                   # the playlist's page (clicking the sleeve opens it)
        self.position = None                     # (12, 48): where the song sits in the playlist
        self.links = {}                          # page keys: album, artist (clicks in the scene)
        self.uri = None
        self.liked = None                        # the playing song is in Liked Songs (None: not known yet)
        self.hover = None                        # the clickable spot under the mouse (scene.targets)
        self._swap_t, self._swap_prev = 1.0, None   # song change: the record slides into the sleeve and back
        self._labels = (None, {})                # the song cover in the record's hole, by rotation phase
        self.lyrics = None                       # lyrics.Lyrics of the playing song (None: not shown)
        self.clock = lambda: 0                   # playback position in ms (set by the app)
        self._lyr_want = False                   # room for lyrics: they're there, or still loading after a song with some
        self._lyr_t = 0.0                        # 0..1, how far the scene has made room for them
        self._lyr_i, self._lyr_pos = -1, -1.0    # the current line, and the eased position gliding to it
        self._lyr_rows = (None, None, None)      # (key, font, (rows, first rows, widest): scene.lyric_rows)
        self._lyr_w = None                       # the column's width, gliding to the song's widest row
        self._lyr_hits, self._lyr_key = [], None
        self._sung = self._sung_drawn = None     # karaoke: (line, letters sung) now / as last drawn
        self._gliding, self._odd = False, False  # the column's width is gliding; every other 60 fps tick
        self._dx, self._placed = 0, {}           # the group's slide in px; {image: (its px at dx 0, row, z)}
        self._L = None                           # last layout + cell size, for clicks
        self._thumb_prev, self._thumb_t, self._thumb_sent = None, 1.0, None   # the thumbnail's change animation
        self.palette = list(DEFAULT_PALETTE)
        self.cava = Cava(bars=40)
        self.rot = 0.0
        self.speed = 0.0
        self.arm = 0.42
        self.peaks = [0.0] * 40
        self.shown = [0.0] * 40
        self.title, self.sub, self.up_next = "", "", []
        self._static_key = None    # what the sleeve layer was last drawn for
        self._text_key = None      # and the text under it
        self._still = None         # the layout without lyrics, where the text sits
        self._discs = (None, {})   # (size key, {phase: disc image})
        self._backdrop = None
        self.pulse = scene.Pulse()  # the album-colour wash beats with the bass
        self.fx = scene.Fx()        # needle shake, dust, sparkling caps, drifting wash
        self._last = time.monotonic()
        self._rows: list[Strip] = []
        self._styles: dict = {}
        self._timer = None
        self._cover_fit = None   # (size, image) resized cover cache
        self.gfx = kittygfx.supported()   # kitty: draw the scene as one real image (crisp); else half-block cells
        self._font = None
        self.visible = True      # False while the overlay is hidden (app lost focus): nothing is drawn
        self._idle_frames = 0

    # lifecycle, driven by the app when focus mode opens/closes
    async def activate(self):
        await self.cava.start()
        if not self._timer:
            self._timer = self.set_interval(1 / (60 if self.gfx else 20), self._tick_frame)

    async def deactivate(self):
        if self._timer:
            self._timer.stop()
            self._timer = None
        if self.gfx:
            self._write(kittygfx.clear)
            self._static_key = self._text_key = self._title_key = self._thumb_sent = self._lyr_key = None
            self._placed = {}
        await self.cava.stop()

    def _write(self, fn, *args):
        drv = getattr(self.app, "_driver", None)
        if drv is not None:
            fn(drv.write, *args)

    def set_cover(self, img, palette):
        # drop both resized-cover caches, or a new song with a same-size cover keeps showing the old one
        if img is not self.cover and self.sleeve is not None:
            self._thumb_prev, self._thumb_t = self.cover, 0.0     # the thumbnail by the title animates to the new one
        if img is not None and self.cover is not None and img is not self.cover and self._timer:
            self._swap_prev, self._swap_t = self.cover, 0.0       # swap the record (Turntable showing)
        self.cover, self.palette, self._cover_fit = img, palette, None
        self._idle_frames = 0

    class Open(Message):
        """A page to open from Turntable (the sleeve's playlist, the album, the artist)."""
        def __init__(self, key):
            super().__init__()
            self.key = key

    class Seek(Message):
        """A lyric line was clicked: play from its time."""
        def __init__(self, ms: int):
            super().__init__()
            self.ms = ms

    class Like(Message):
        """The heart by "artist · album" was clicked."""
        def __init__(self, uri):
            super().__init__()
            self.uri = uri

    def set_links(self, item):
        """The playing song's album / artist pages and uri, for clicks in the scene."""
        item = item or {}
        al = item.get("album") or {}
        ar = next((a for a in item.get("artists") or [] if a and a.get("id")), None)
        self.links = {"album": ("album", al["id"]) if al.get("id") else None,
                      "artist": ("artist", ar["id"], ar.get("name", "")) if ar else None,
                      "artists": [("artist", a["id"], a.get("name", "")) if a.get("id") else None
                                  for a in item.get("artists") or [] if a]}
        self.artist_text, self.artist_spans = artist_text(item)
        if item.get("uri") != self.uri:
            self.uri, self.liked = item.get("uri"), None

    def set_lyrics(self, lyr, loading: bool = False):
        """The song's timed lyrics; None = none, and the scene is centred as without them. While the next
        song's are loading, the room stays as it is, so the record doesn't slide back and forth."""
        want = lyr is not None or (loading and self._lyr_want)
        self._gliding = False                    # (_wrap_lyrics sets it while the column changes width)
        if lyr is self.lyrics and want == self._lyr_want:
            return
        self.lyrics, self._lyr_want, self._idle_frames = lyr, want, 0
        if lyr is not None:
            self._lyr_i = lyr.index(self.clock())
            self._lyr_pos = float(self._lyr_i)

    def set_liked(self, uri, liked):
        if uri == self.uri and liked != self.liked:
            self.liked, self._idle_frames = liked, 0

    def open_target(self, name: str | None = "sleeve"):
        """The page a spot in the scene opens: the sleeve opens its playlist (or the album when the sleeve is
        the album cover), the thumbnail the album, the artist line the artist."""
        if name == "sleeve":
            return self.sleeve_key if self.sleeve is not None else self.links.get("album")
        if name in ("thumb", "album"):
            return self.links.get("album")
        if name == "artist":
            return self.links.get("artist")
        if name and name.startswith("artist:"):          # one of several artists on the line
            arts = self.links.get("artists") or []
            i = int(name.split(":")[1])
            return arts[i] if i < len(arts) else None
        return None

    def _hit(self, event):
        if self._L is None or self.cover is None:
            return None
        L, cw, ch = self._L
        px, py = (event.x + 0.5) * cw, (event.y + 0.5) * ch
        if self.lyrics and L.lyr and L.lyr_column and L.lyr[0] <= px <= L.lyr[2]:
            for y0, y1, i in self._lyr_hits:
                if y0 <= py <= y1:
                    return f"lyric:{i}"
        thumb = self.sleeve is not None
        if L.sx <= px <= L.sx + L.S and L.sy <= py <= L.sy + L.S:
            return "sleeve"
        for name, (x0, y0, x1, y1) in scene.targets(self._still, ch, thumb, self.sub, getattr(self, "artist_text", ""),
                                                    self.liked is not None, getattr(self, "artist_spans", None)):
            if name != "sleeve" and x0 <= px <= x1 and y0 <= py <= y1:
                return name
        return None

    def on_mouse_move(self, event):
        name = self._hit(event)
        if name == "sleeve" and not self.open_target("sleeve"):
            name = None
        if name != self.hover:
            self.hover, self._idle_frames = name, 0
            try:
                self.styles.pointer = "pointer" if name else "default"
            except Exception:
                pass

    def on_leave(self, event):
        if self.hover is not None:
            self.hover, self._idle_frames = None, 0
            try:
                self.styles.pointer = "default"
            except Exception:
                pass

    def set_sleeve(self, img, name: str = "", key=None):
        self.sleeve_key = key
        if img is not self.sleeve or name != self.sleeve_name:
            if self.sleeve is None and img is not None:
                self._thumb_prev, self._thumb_t = None, 0.0       # the thumbnail fades in
            self.sleeve, self.sleeve_name, self._idle_frames = img, name, 0

    def set_position(self, pos):
        if pos != self.position:
            self.position, self._idle_frames = pos, 0

    def on_click(self, event):
        name = self._hit(event)
        if name == "heart":
            if self.uri:
                self.post_message(self.Like(self.uri))
            return
        if name and name.startswith("lyric:"):
            i = int(name.split(":")[1])
            if self.lyrics and i < len(self.lyrics.lines):
                self.post_message(self.Seek(self.lyrics.lines[i][0]))
            return
        key = self.open_target(name) if name else None
        if key:
            self.post_message(self.Open(key))

    def _label(self, L, phase_i: int):
        """The song's cover, round, in the record's hole, at one of scene.LABEL_PHASES rotations (cached)."""
        cover = self._swap_prev if self._swap_t < 0.5 and self._swap_prev is not None else self.cover
        if self.sleeve is None or cover is None:
            return None
        key = (id(cover), round(L.hole, 1))
        if self._labels[0] != key:
            self._labels = (key, {})
        img = self._labels[1].get(phase_i)
        if img is None:
            img = self._labels[1][phase_i] = scene.label(cover, L.hole, phase_i)
        return img

    def redraw(self):
        """Force the next frames to draw (window shown again, resized, track changed)."""
        self._idle_frames = 0

    def _style(self, fg, bg):
        k = (fg, bg)
        s = self._styles.get(k)
        if s is None:
            if len(self._styles) > 20000:
                self._styles.clear()
            s = self._styles[k] = Style(color=to_hex(fg), bgcolor=to_hex(bg))
        return s

    def _karaoke(self) -> bool:
        return getattr(getattr(self.app, "settings", None), "karaoke", True)

    def _sliding(self) -> bool:
        """The scene is making room for lyrics (or taking it back): the only time it draws at 60 fps."""
        return self._lyr_t != float(self._lyr_want) or self._gliding

    async def _tick_frame(self):
        self._odd = not self._odd
        if not self.gfx or self._odd or self._sliding():      # 30 fps otherwise
            await self._frame()

    async def _frame(self):
        # drawing happens in a worker thread (Pillow releases the GIL), so keys and clicks stay responsive
        if getattr(self, "_busy", False):
            return
        self._busy = True
        try:
            await self._frame_inner()
        finally:
            self._busy = False

    async def _frame_inner(self):
        now = time.monotonic()
        dt, self._last = min(0.1, now - self._last), now
        self.speed += ((OMEGA if self.playing else 0.0) - self.speed) * (0.06 if self.playing else 0.1)
        self.rot += self.speed * dt
        self.arm += ((0.42 if self.playing else 0.08) - self.arm) * 0.08
        w, h = self.size.width, self.size.height
        if w < 20 or h < 8 or not self.visible:
            return
        if self.lyrics:                          # also while paused: a seek moves the current line
            ms = self.clock()
            self._lyr_i, n = self.lyrics.index(ms), None
            if self._karaoke():
                n = self.lyrics.sung(self._lyr_i, ms)
            self._sung = None if n is None else (self._lyr_i, round(n, 1))
        # paused and settled (record stopped, bars down): draw a few more frames, then stop until something moves
        moving = (self.playing or self.speed > 0.02 or self.pulse.value > 0.01 or getattr(self, "marquee", False)
                  or self._lyr_t != float(self._lyr_want)
                  or (self.lyrics is not None and (self._lyr_pos != self._lyr_i or self._sung != self._sung_drawn
                                                   or self._lyr_w != math.ceil((self._lyr_rows[2] or (0, 0, 0))[2])))
                  or self._thumb_t < 1 or self._swap_t < 1 or bool(self.fx.parts)
                  or any(v > 0.01 for v in self.shown) or any(v > 0.01 for v in self.peaks))
        self._idle_frames = 0 if moving else self._idle_frames + 1
        if self._idle_frames > 6:
            return
        if self.gfx:
            cell = kittygfx.cell_size()
            if cell:
                await self._frame_kitty(w, h, dt, cell[0], cell[1])
                return
            self.gfx = False
        else:
            self._cell_dt = dt
        self._rows = await asyncio.to_thread(self._paint, w, h)
        self.refresh()

    def render_line(self, y: int) -> Strip:
        if not self.gfx and 0 <= y < len(self._rows):
            return self._rows[y]
        return Strip.blank(self.size.width, Style(bgcolor=to_hex(_bg())))

    def _glyph(self, glyph, fg, alpha, font, tw, th):
        key = (glyph, fg, alpha, tw, th)
        cache = self.__dict__.setdefault("_tiles", {})
        tile = cache.get(key)
        if tile is None:
            if len(cache) > 4000:
                cache.clear()
            tile = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
            ImageDraw.Draw(tile).text((0, 0), glyph, font=font, fill=fg + (alpha,))
            cache[key] = tile
        return tile

    # ---- kitty renderer: the sleeve scene (scene.py), three images ----
    def set_info(self, title: str, sub: str):
        if (title, sub) != (self.title, self.sub):
            self.title, self.sub, self._idle_frames = title, sub, 0

    def set_up_next(self, items):
        items = list(items)[:1]                # focus mode shows just the next song
        if items != self.up_next:
            self.up_next, self._idle_frames = items, 0

    def _step_levels(self, dt: float):
        n = len(self.shown)
        levels = self.cava.levels if self.playing else [0.0] * n
        rise, fall = 1 - math.exp(-dt * 22), 1 - math.exp(-dt * 7)
        for i in range(n):
            target = levels[i] if i < len(levels) else 0.0
            self.shown[i] += (target - self.shown[i]) * (rise if target > self.shown[i] else fall)
            if self.shown[i] > self.peaks[i] + 0.015:
                self.fx.new_peak(i)                    # the cap is pushed up: it sparkles
            self.peaks[i] = max(self.shown[i], self.peaks[i] - 0.18 * dt)

    def _pref(self, name: str, default=True):
        """A Turntable setting; the effects only count while the master "Music effects" switch is on
        (the full-window wash is layout, not an effect: it stays as set)."""
        st = getattr(self.app, "settings", None)
        if st is None:
            return default
        if name not in ("focus_pulse", "full_wash") and isinstance(default, bool) and not st.focus_pulse:
            return False
        return getattr(st, name, default)

    def _paint_bars_k(self, L, dt: float, full=None, off=(0, 0)):
        """The back layer at quarter resolution: the album-colour wash + its pulse over `full` (the whole
        window, in pixels; default just the canvas), with the bars and particles at the canvas's offset `off`."""
        self._step_levels(dt)
        FW, FH = full or (L.FW, L.FH)
        size = (max(1, FW // 4), max(1, FH // 4))
        levels = self.cava.levels if self.playing else [0.0] * len(self.shown)
        on = self._pref("focus_pulse")
        strength = self._pref("pulse_strength", 0.5) if on else 0.0
        beat = self.pulse.step(levels, dt) if on else 0.0     # the beat itself (particles use it at full)
        shown_beat = beat * strength                            # what the wash and bars show
        # bars, caps and particles use the album colours lifted clear of the window's background
        rkey = (tuple(map(tuple, self.palette)), T.C.bg)
        if getattr(self, "_readable", (None,))[0] != rkey:
            self._readable = (rkey, scene.readable(self.palette, _rgb(T.C.bg)))
        vis = self._readable[1]
        self.fx.step(levels, dt, L, self._pref("fx_particles"), beat, vis)
        angle = round(self.fx.angle / 2) * 2 if self._pref("fx_drift") else 45.0   # the wash drifts (2° steps)
        if self._backdrop and self._sliding() and self._backdrop[0][:2] == (size, tuple(map(tuple, self.palette))):
            angle = self._backdrop[0][2]          # hold the wash still during a slide: redrawing it costs frames
        key = (size, tuple(map(tuple, self.palette)), angle)
        if not self._backdrop or self._backdrop[0] != key:
            self._backdrop = (key, scene.backdrop(size, self.palette, alpha=64, angle=angle))
        wash = scene.pulse_backdrop(self._backdrop[1], shown_beat)
        if wash is self._backdrop[1]:
            wash = wash.copy()                     # the cached wash: don't draw the bars into it
        clear = Image.new("RGBA", (max(1, L.FW // 4), max(1, L.FH // 4)), (0, 0, 0, 0))
        img = scene.paint_bars(clear, L, self.shown, self.peaks, vis, 0.25, shown_beat,
                               self.fx.flash if self._pref("fx_sparkle") else None)
        # (the particles are their own layer above the sleeve and record: see _frame_kitty)
        wash.alpha_composite(img, dest=(max(0, round(off[0] / 4)), max(0, round(off[1] / 4))))
        return wash

    def _paint_record_k(self, L, box, cw: float, ch: float, shift: float = 0.0):
        tw, th = cw / 2, ch / 2                       # grooves at half-cell size
        tint = _rgb(T.C.acc)                          # a faint coloured-vinyl cast from the album
        key = (round(L.R, 1), round(tw, 2), round(th, 2), tint)
        if self._discs[0] != key:
            self._discs = (key, {})
        idx = int((self.rot % math.pi) / math.pi * scene.PHASES) % scene.PHASES
        img = self._discs[1].get(idx)
        if img is None and self._sliding() and self._discs[1]:     # ~40 ms to draw: not in the middle of a slide
            img = self._discs[1][min(self._discs[1], key=lambda i: abs(i - idx))]
        if img is None:
            tile = lambda g, fg, a, w, h: self._glyph(g, fg, a, scene.font(h * 0.86), w, h)
            img = self._discs[1][idx] = scene.disc(L.R, L.hole, tw, th, idx * math.pi / scene.PHASES, tile, tint)
        lift = max(0.0, min(1.0, (0.42 - self.arm) / 0.34))     # 0 = on the record, 1 = lifted
        if self._swap_t < 1:                                     # the arm lifts off while the record is swapped
            lift = max(lift, min(1.0, 5 * min(self._swap_t, 1 - self._swap_t)))
        li = int((self.rot % (2 * math.pi)) / (2 * math.pi) * scene.LABEL_PHASES) % scene.LABEL_PHASES
        return scene.paint_record(L, box, cw, ch, img, lift, self._label(L, li), shift,
                                  self.fx.needle(ch) if self._pref("fx_needle") and self.playing else (0.0, 0.0))

    async def _frame_kitty(self, w: int, h: int, dt: float, cw: float, ch: float):
        sliding = self._sliding()
        goal = float(self._lyr_want)               # the scene makes room for lyrics in ~0.5 s
        if self._lyr_t != goal:
            step = min(dt, 0.04) / 0.5             # a slow frame must not skip part of the slide
            self._lyr_t = min(goal, self._lyr_t + step) if goal else max(goal, self._lyr_t - step)
        t = self._lyr_t
        FW, FH = int(w * cw), int(h * ch)
        if self.lyrics is not None:
            await self._wrap_lyrics(FW, FH, ch, dt)
        still = scene.layout(FW, FH, ch)           # without lyrics; the title block always stays here
        full = scene.layout(FW, FH, ch, 1.0, self._lyr_w) if t > 0 else None      # with all the room made
        if full is None or not full.lyr_column:    # (the single line's room appears at once)
            L = G = full or still
        else:
            # The sleeve and record are drawn where they sit without lyrics (G) and slid as images:
            # kitty moves what it already has. Redrawing them for each step made the slide choppy.
            L, G = scene.layout(FW, FH, ch, t * t * (3 - 2 * t), self._lyr_w), still
        self._L, self._still = (L, cw, ch), still
        r = self.region
        dx = round(L.sx - G.sx)
        if dx != self._dx:
            self._dx = dx
            if self._placed:
                self._write(kittygfx.move, [(i, px + dx, row, z) for i, (px, row, z) in self._placed.items()], cw)
        if sliding and self._odd and self._static_key:     # between two drawn frames: only the slide
            return
        # the wash and its pulse cover the whole window (title bar and controls too, under their text);
        # the bars and particles stay in the canvas
        if self._pref("full_wash"):
            sw, sh = self.app.size.width, self.app.size.height
            bars = await asyncio.to_thread(self._paint_bars_k, L, dt, (int(sw * cw), int(sh * ch)),
                                           (int(r.x * cw), int(r.y * ch)))
            self._write(kittygfx.place, bars, 0, 0, sw, sh, kittygfx.BARS_ID, -4)
        else:
            bars = await asyncio.to_thread(self._paint_bars_k, L, dt)
            self._write(kittygfx.place, bars, r.x, r.y, w, h, kittygfx.BARS_ID, -4)
        if self._swap_t < 1:
            self._swap_t = min(1.0, self._swap_t + dt / 0.9)
            if self._swap_t >= 1:
                self._swap_prev = None
        # the album sleeve changes once the old record is back inside it
        cover = self._swap_prev if self._swap_t < 0.5 and self._swap_prev is not None and self.sleeve is None else self.cover
        hint = {"sleeve": "Open playlist" if self.sleeve is not None else "Open album"}.get(self.hover, "")
        colors = (T.C.hi, T.C.soft, T.C.acc, T.C.dim)
        place = (r.x, r.y, w, h, id(self.sleeve), self.position, T.C.acc, T.C.hi)
        skey = (G.sx, G.sy, G.S, id(cover), hint, place)
        if skey != self._static_key:
            self._static_key = skey
            st = await asyncio.to_thread(scene.paint_static, G, cw, ch, cover, "", "", (), colors,
                                         self.sleeve, self.sleeve_name, self.position, None, hint, "sleeve")
            x0, width = scene.static_box(G, cw)
            self._place_group(st.crop((x0, 0, x0 + width, st.height)), r.x * cw + x0, r.y, cw, kittygfx.STATIC_ID, -2)
        # the text: drawn where it is without lyrics, and left there
        tkey = (still.sx, still.text_y, cover is None, self.sleeve_name, self.title, self.sub, self.liked, place,
                tuple((e[0], e[1], id(e[2]) if len(e) > 2 else 0) for e in self.up_next))
        if tkey != self._text_key:
            self._text_key = tkey
            st = await asyncio.to_thread(scene.paint_static, still, cw, ch, cover, self.title, self.sub, self.up_next,
                                         colors, self.sleeve, self.sleeve_name, self.position, self.liked, "", "text")
            x0, width = scene.static_box(still, cw)
            row = max(0, int((still.text_y - ch) // ch))
            self._write(kittygfx.place_px, st.crop((x0, int(row * ch), x0 + width, st.height)), round(r.x * cw + x0),
                        r.y + row, cw, kittygfx.TEXT_ID, -2)
        await self._title_k(still, r, dt, cw, ch)
        await self._thumb_k(still, r, dt, cw, ch)
        await self._lyrics_k(full, r, dt, cw, ch)
        self._tick = getattr(self, "_tick", 0) + 1
        if self._tick % 2 == 0 or self._idle_frames or self._swap_t < 1:   # record + arm at 15 fps (30 mid-swap)
            shift = scene.swap_shift(G, self._swap_t)
            box = scene.record_box(G, cw, ch, shift)
            rec = await asyncio.to_thread(self._paint_record_k, G, box, cw, ch, shift)
            self._place_group(rec, (r.x + box[0]) * cw, r.y + box[1], cw, kittygfx.IMAGE_ID, -3)
        # the particles, on top of the sleeve and the record (z -1; still under the text)
        parts = scene.particles_layer(L, self.fx, cw, ch) if self.fx.parts else None
        if parts:
            img, (c0, r0, cols, rows) = parts
            self._write(kittygfx.place, img, r.x + c0, r.y + r0, cols, rows, kittygfx.PARTS_ID, -1)
            self._parts_shown = True
        elif getattr(self, "_parts_shown", False):
            self._write(kittygfx.delete, kittygfx.PARTS_ID)
            self._parts_shown = False

    def _place_group(self, img, px: float, row: int, cw: float, image_id: int, z: int):
        """Show one of the images that slide together (px: where it sits without lyrics)."""
        self._placed[image_id] = (round(px), row, z)
        self._write(kittygfx.place_px, img, round(px) + self._dx, row, cw, image_id, z)

    async def _title_k(self, L, r, dt: float, cw: float, ch: float):
        """The big title: drawn once when it fits; a long one slides left (~70 px/s), holds 2 s at the start of
        each pass, and loops. Its own small image, so the rest of the scene isn't redrawn for it."""
        thumb = self.sleeve is not None and self.cover is not None
        box = scene.title_box(L, cw, ch, thumb)
        text = self.title or "Nothing playing"
        self.marquee = scene.title_overflows(L, text, ch, thumb)
        key = (L.sx, L.text_y, r.x, r.y, box, text, T.C.hi, thumb)
        if key != getattr(self, "_title_key", None):
            self._title_key, self._title_off, self._title_hold = key, 0.0, 2.0
        elif not self.marquee:
            return                                     # fits and already shown
        if self.marquee:
            if self._title_hold > 0:
                self._title_hold -= dt
                if getattr(self, "_title_sent", None) == key:
                    return
            else:
                loop = scene.title_font(ch).getlength(text) + scene.TITLE_GAP * cw * 2
                self._title_off += 70 * dt
                if self._title_off >= loop:
                    self._title_off, self._title_hold = 0.0, 2.0
        img = await asyncio.to_thread(scene.paint_title, L, box, cw, ch, text, T.C.hi, self._title_off, thumb)
        self._write(kittygfx.place_px, img, round((r.x + box[0]) * cw), r.y + box[1], cw, kittygfx.TITLE_ID, -2)
        self._title_sent = key

    async def _thumb_k(self, L, r, dt: float, cw: float, ch: float):
        """The song's cover by the title (only while a playlist is the sleeve). Sent once when settled;
        on a song change it cross-fades, the new cover sliding up into place (~0.35 s)."""
        if self.sleeve is None or self.cover is None:
            self._thumb_t, self._thumb_prev = 1.0, None         # nothing to animate: let frames settle
            if self._thumb_sent is not None:
                self._write(kittygfx.delete, kittygfx.THUMB_ID)
                self._thumb_sent = None
            return
        box = scene.thumb_box(L, cw, ch)
        key = (L.sx, L.text_y, r.x, r.y, box, id(self.cover))
        if self._thumb_t >= 1 and self._thumb_sent == key:
            return
        self._thumb_t = min(1.0, self._thumb_t + dt / 0.35)
        img = await asyncio.to_thread(scene.paint_thumb, L, box, cw, ch, self.cover, self._thumb_prev, self._thumb_t)
        self._write(kittygfx.place_px, img, round((r.x + box[0]) * cw), r.y + box[1], cw, kittygfx.THUMB_ID, -2)
        self._thumb_sent = key if self._thumb_t >= 1 else None
        if self._thumb_t >= 1:
            self._thumb_prev = None

    async def _wrap_lyrics(self, FW: int, FH: int, ch: float, dt: float):
        """Wrap the song's lines to the room there is (once per song and size), and glide the column to their width."""
        lyr, room = self.lyrics, scene.layout(FW, FH, ch, 1.0).lyr
        width = room[2] - room[0]
        key = (lyr, round(width), ch)
        if self._lyr_rows[0] != key:
            def prepare():
                f = scene.lyric_font(lyr.lines, ch * 0.95)
                return f, scene.lyric_rows(lyr.lines, f, width)
            self._lyr_rows = (key, *await asyncio.to_thread(prepare))
        goal = float(math.ceil(self._lyr_rows[2][2]))
        if self._lyr_w is None or self._lyr_t <= 0 or abs(goal - self._lyr_w) < 1:
            self._lyr_w, self._gliding = goal, False
        else:
            self._gliding = True
            self._lyr_w += (goal - self._lyr_w) * (1 - math.exp(-dt * 8))

    async def _lyrics_k(self, L, r, dt: float, cw: float, ch: float):
        """The lyrics, their own image: redrawn only while they glide to another line, fade in or are hovered."""
        if self.lyrics is None or L is None or L.lyr is None or self._lyr_t < 0.7:      # fades in once there is room
            if self._lyr_key is not None:
                self._write(kittygfx.delete, kittygfx.LYRICS_ID)
                self._lyr_key, self._lyr_hits = None, []
            return
        gap = self._lyr_i - self._lyr_pos
        self._lyr_pos = float(self._lyr_i) if abs(gap) < 0.01 else self._lyr_pos + gap * (1 - math.exp(-dt * 9))
        lyr, (rkey, f, wrapped) = self.lyrics, self._lyr_rows
        if rkey is None or rkey[0] != lyr:      # a new song arrived mid-frame: wrapped on the next one
            return
        hover = int(self.hover.split(":")[1]) if (self.hover or "").startswith("lyric:") else None
        box, sung = scene.lyrics_box(L, cw, ch), self._sung
        self._sung_drawn = sung
        # songs with word timings light up in the cover's colour; others keep the plain bright line
        lit = scene.karaoke_colour(self.palette, T.C.bg, T.C.hi) if lyr.words and self._karaoke() else T.C.hi
        key = (lyr, lit, L.lyr, r.x, r.y, box, round(self._lyr_pos, 3), self._lyr_t, hover, sung, T.C.hi, T.C.soft)
        if key == self._lyr_key:
            return
        img, self._lyr_hits = await asyncio.to_thread(
            scene.paint_lyrics, L, box, cw, ch, lyr.lines, wrapped[0], wrapped[1], f, self._lyr_pos,
            (T.C.hi, T.C.soft), (self._lyr_t - 0.7) / 0.3, hover, sung, lit)
        if lyr is not self.lyrics:                  # the song changed while this was drawn
            return
        self._write(kittygfx.place, img, r.x + box[0], r.y + box[1], box[2], box[3], kittygfx.LYRICS_ID, -2)
        self._lyr_key = key

    # ---- composition ----
    def _paint(self, W: int, H: int):
        PW, PH = W, H * 2                       # one pixel per column, two per row (▀ top / bottom)
        pal = self.palette

        # 1. visualizer: bars drawn on the background colour, blurred, then mixed in at ~55%
        viz = Image.new("RGB", (PW, PH), _bg())
        d = ImageDraw.Draw(viz)
        n = len(self.shown)
        levels = self.cava.levels if self.playing else [0.0] * n
        inset = PW * 0.08                         # bars stop short of the edges, as in the design
        slot = (PW - 2 * inset) / n
        bar_w = max(1, int(round(slot * 0.55)))
        top_limit = PH * 0.70
        for i in range(n):
            target = levels[i] if i < len(levels) else 0.0
            self.shown[i] += (target - self.shown[i]) * (0.5 if target > self.shown[i] else 0.2)
            self.peaks[i] = max(self.shown[i], self.peaks[i] - 0.012)
            bh = self.shown[i] * top_limit
            x0 = int(inset + i * slot + (slot - bar_w) / 2)
            col = pal[min(3, i * 4 // n)]
            if bh >= 1:
                d.rectangle([x0, PH - bh, x0 + bar_w - 1, PH - 1], fill=col)
            ph = self.peaks[i] * top_limit
            if ph > bh + 2:
                d.rectangle([x0, PH - ph - 1, x0 + bar_w - 1, PH - ph], fill=pal[3])
        viz = viz.filter(ImageFilter.GaussianBlur(0.9))     # soft, but still clearly bars
        base = Image.blend(Image.new("RGB", (PW, PH), _bg()), viz, 0.62)

        # 2. cover: a crisp square, centred, in full colour
        side = int(min(PH * 0.78, PW * 0.6))
        side -= side % 2
        cx_px, cy_px = PW // 2, int(PH * 0.47)
        if self.cover is not None and side > 4:
            if not self._cover_fit or self._cover_fit[0] != side:
                fit = self.cover.resize((side, side), Image.LANCZOS)
                self._cover_fit = (side, fit)
            base.paste(self._cover_fit[1], (cx_px - side // 2, cy_px - side // 2))
        px = base.load()

        # cells: ▀ with fg = top pixel, bg = bottom pixel
        grid = [[("▀", px[x, 2 * y], px[x, 2 * y + 1]) for x in range(W)] for y in range(H)]

        # 3. record, in text symbols, centred over the cover
        R = (side / 2) * 0.86 / 2               # radius in rows (a row is 2 px tall)
        ccx, ccy = cx_px / 1.0, cy_px / 2.0   # record centred on the cover
        label_r = R * 0.36
        for y in range(max(0, int(ccy - R) - 1), min(H, int(ccy + R) + 2)):
            for x in range(max(0, int(ccx - 2 * R) - 1), min(W, int(ccx + 2 * R) + 2)):
                dx, dy = (x + 0.5 - ccx) / 2.0, (y + 0.5 - ccy)
                r = math.hypot(dx, dy)
                if r > R or r < label_r:                         # hollow centre
                    continue
                under = mix(grid[y][x][1], grid[y][x][2], 0.5)
                t = (math.atan2(dy, dx) - self.rot) % (2 * math.pi)
                edge = max(0.0, (r - (R - 1.2)) / 1.2)           # soft rim: blends into what's behind
                sheen = math.cos(2 * t)                          # two highlight bands that turn with the record
                if sheen > 0.86:
                    ch, fg = "▓", (160, 166, 170)
                elif sheen > 0.62:
                    ch, fg = "▒", (104, 111, 116)
                else:
                    ch, fg = ("░", (78, 84, 88)) if int(r * 2) % 2 else ("▒", (50, 56, 60))
                body = mix((12, 13, 14), under, 0.45 + 0.45 * edge)   # ~55% opaque: the cover shows through
                fg = mix(fg, under, 0.30 + 0.45 * edge)               # translucent and soft, more so at the rim
                grid[y][x] = (ch, fg, body)


        # tonearm: pivot top-right of the record, one cell per row, ╯──╭ where it steps left
        arm_col = (195, 199, 201)
        px0, py0 = int(ccx + 2 * R * 0.95), max(0, int(ccy - R) - 1)
        length = int(R * 1.15)
        if 0 <= px0 < W:
            grid[py0][px0] = ("◉", (157, 162, 165), grid[py0][px0][2])
        last = px0
        for ay in range(1, length + 1):
            yy = py0 + ay
            if yy >= H:
                break
            ax = max(0, min(W - 1, round(px0 - math.tan(self.arm) * ay * 2)))
            if ax < last:
                if not (ay == 1):
                    grid[yy - 1][last] = ("╯", arm_col, grid[yy - 1][last][2])
                for k in range(ax + 1, last):
                    grid[yy - 1][k] = ("─", arm_col, grid[yy - 1][k][2])
                grid[yy - 1][ax] = ("╭", arm_col, grid[yy - 1][ax][2])
            grid[yy][ax] = ("■" if ay == length else "│", arm_col if ay < length else (157, 162, 165), grid[yy][ax][2])
            last = ax

        return [Strip([Segment(ch, self._style(fg, bg)) for ch, fg, bg in row], W) for row in grid]

    def _label_colour(self, rr: float, t: float, pal):
        """The label is the cover, sampled in polar coordinates so it turns with the record."""
        if self.cover is None:
            return pal[int(t / (math.pi / 2)) % 4]
        sw, sh = self.cover.size
        u = 0.5 + 0.5 * rr * math.cos(t)
        v = 0.5 + 0.5 * rr * math.sin(t)
        return self.cover.getpixel((min(sw - 1, int(u * sw)), min(sh - 1, int(v * sh))))


def _rgb(hex_colour: str):
    h = hex_colour.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
