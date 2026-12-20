"""Small formatting helpers shared by the UI."""
from datetime import datetime, timezone

from rich.text import Text

from .theme import C
import re
from rich.style import Style



def fmt(ms) -> str:
    s = int((ms or 0) // 1000)
    return f"{s // 60}:{s % 60:02d}"


def hours(ms) -> str:
    m = int((ms or 0) // 60000)
    return f"{m // 60} hr {m % 60} min" if m >= 60 else f"{m} min"


def ago(iso: str) -> str:
    """Spotify-style 'Date added': '3 days ago' for the last month, '2 Nov 2026' before that."""
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    days = (datetime.now(timezone.utc) - d).days
    if days < 1:
        return "today"
    if days < 7:
        return f"{days} day{'s' * (days > 1)} ago"
    if days < 30:
        return f"{days // 7} week{'s' * (days >= 14)} ago"
    return f"{d.day} {d.strftime('%b %Y')}"


def pick_image(images, target: int = 300) -> str | None:
    """The image closest to target px from a Web API images list."""
    imgs = [i for i in (images or []) if i and i.get("url")]
    if not imgs:
        return None
    return min(imgs, key=lambda i: abs((i.get("width") or 300) - target))["url"]


def artists(t) -> str:
    return ", ".join(a.get("name", "") for a in (t or {}).get("artists", []) if a)


# "(with YUNGBLUD & Travis Barker)", "feat. X", "ft. X", "featuring X", "w/ X": guest artists named in a title
FEAT = re.compile(r"(?:^|[\s(\[\-–—])(?:feat\.?|ft\.?|featuring|with|w/)\s+", re.I)


def artist_spans(text: str, arts, title: bool = False) -> list[tuple[int, int, int]]:
    """(start, end, artist index) of each of the song's artists named in `text`. In a title only names after a
    "feat. / ft. / with / featuring" count (so a word in the song name that happens to match isn't a link)."""
    start = 0
    if title:
        m = FEAT.search(text)
        if not m:
            return []
        start = m.end()
    spans = []
    for i, a in enumerate(arts or []):
        name = (a or {}).get("name") or ""
        if not name:
            continue
        m = re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text[start:], re.I)
        if m:
            spans.append((start + m.start(), start + m.end(), i))
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    out, end = [], -1
    for s in spans:                      # drop overlaps (a name inside a longer one): first / longest wins
        if s[0] >= end:
            out.append(s)
            end = s[1]
    return out


def linked(text: str, spans, style: str = "", **kw) -> Text:
    """text with each span tagged meta {"artist": index}: a click reads event.style.meta["artist"]."""
    t = Text(text, style=style, **kw)
    for s, e, i in spans:
        t.stylize(Style(meta={"artist": i}), s, e)
    return t


def artist_text(t) -> tuple[str, list]:
    """("A, B, C", spans of each name): the artist line and where each artist sits in it."""
    text, spans = "", []
    for i, a in enumerate((t or {}).get("artists", []) or []):
        if not a:
            continue
        if text:
            text += ", "
        name = a.get("name", "")
        spans.append((len(text), len(text) + len(name), i))
        text += name
    return text, spans


def artist_line(t, style: str = "", **kw) -> Text:
    """"A, B, C" with each name tagged (see linked)."""
    return linked(*artist_text(t), style, **kw)


def bar(frac: float, cells: int) -> Text:
    """━━━━●──── slider. JetBrains Mono has no ▰▱, and fallback glyphs overflow their cells."""
    k = max(0, min(cells - 1, round(frac * (cells - 1))))
    return Text.assemble(("━" * k, C.acc), ("●", f"bold {C.hi}"), ("─" * (cells - 1 - k), C.dim))


def web_link(uri: str) -> str:
    parts = (uri or "").split(":")
    return f"https://open.spotify.com/{parts[1]}/{parts[2]}" if len(parts) == 3 else uri


def uri_id(uri: str | None) -> str | None:
    """spotify:artist:ID → ID"""
    parts = (uri or "").split(":")
    return parts[2] if len(parts) == 3 else None


def plain(text: str) -> str:
    """Text to put in Textual markup as it is: "Song [Live]" (textual.markup.escape misses capitalised tags)."""
    return text.replace("[", "\\[")
