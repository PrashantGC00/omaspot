"""Timed lyrics from LRCLIB (https://lrclib.net: free, no account or key). No drawing here: Turntable draws them.

A lookup sends the song's title, artist, album and length, nothing about the user. Results are cached in
~/.cache/omaspot/lyrics (LRCLIB's whole answer, incl. `lyricsfile` with word timings when it has them);
"nothing found" is cached too, for a week. A version with word timings is preferred (karaoke). Only timed lyrics are used: anything else counts as no lyrics.
"""
import asyncio
import hashlib
import json
import re
import time
from bisect import bisect_right
from dataclasses import dataclass

from . import config, covers

API = "https://lrclib.net/api"
DIR = config.CACHE / "lyrics"
MISS_DAYS = 7                    # look again after this long when a song had none
CACHE_V = 2                      # 1: looked up before word timings were preferred
MAX_OFF_S = 3                    # another length = another version (live, remix): its timing would drift
_STAMP = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
_EXTRA = re.compile(r"\s*[(\[](?:feat|ft|with|w/|featuring)\b.*?[)\]]|\s+-\s+.*(?:remaster|version|edit|mix).*$", re.I)


@dataclass(frozen=True)
class Lyrics:
    uri: str
    lines: tuple                 # ((start ms, text), …) in order; text "" = an instrumental break
    words: tuple = ()            # per line: ((start ms, end ms, letters), …), or None without word timings

    def index(self, ms: float) -> int:
        """The line being sung at `ms`; -1 before the first."""
        return bisect_right(self.lines, ms, key=lambda line: line[0]) - 1

    def sung(self, i: int, ms: float) -> float | None:
        """Karaoke: how many letters (spaces not counted, so wrapping doesn't matter) of line i are sung at
        `ms`, gliding through each word; None when the line has no word timings."""
        words = self.words[i] if 0 <= i < len(self.words) else None
        if not words:
            return None
        n = 0.0
        for start, end, letters in words:
            if ms < start:
                break
            n += letters * min(1.0, (ms - start) / max(1, end - start))
        return n


def parse_lrc(text: str | None) -> tuple:
    """"[01:02.50] words" lines → ((62500, "words"), …). A line may carry several times; tags are skipped."""
    text = text or ""
    m = re.search(r"\[offset:\s*([+-]?\d+)\s*\]", text, re.I)
    shift = int(m.group(1)) if m else 0             # LRC: positive = lyrics come sooner
    out = []
    for raw in text.splitlines():
        raw, stamps = raw.strip(), []
        while (s := _STAMP.match(raw)):
            stamps.append(int(s[1]) * 60000 + round(float(s[2].replace(":", ".")) * 1000))
            raw = raw[s.end():].lstrip()
        out += [(max(0, t - shift), raw.strip()) for t in stamps]
    out.sort(key=lambda line: line[0])
    return tuple(out) if any(t for _ms, t in out) else ()


def letters(text: str) -> int:
    return len("".join(text.split()))


BREAK_MS = 5000                  # a longer silence between lines shows as an instrumental break
WORD_MAX_MS = 1500               # a pause after a word isn't part of it


def parse_words(lyricsfile: str | None) -> tuple:
    """LRCLIB's `lyricsfile` (YAML) → (lines, words) as in Lyrics, or ((), ()) when it has no word timings.
    The file's own lines are used: `syncedLyrics` is often split, worded or timed differently."""
    if not lyricsfile or "words:" not in lyricsfile:
        return (), ()
    try:
        import yaml
    except ImportError:
        return (), ()
    lines, words, end = [], [], None
    try:
        # the base loader: every value stays text ("505", "no" and "yes" are lyrics, not numbers or booleans)
        data = yaml.load(lyricsfile, Loader=getattr(yaml, "CBaseLoader", yaml.BaseLoader))
        for ln in sorted(data["lines"], key=lambda ln: int(ln["start_ms"])):
            start, text = int(ln["start_ms"]), str(ln["text"]).strip()
            if end is not None and start - end > BREAK_MS:
                lines.append((end, ""))
                words.append(None)
            ws = [(int(w["start_ms"]), str(w["text"])) for w in ln.get("words") or [] if str(w["text"]).strip()]
            end = int(ln.get("end_ms") or (ws[-1][0] if ws else start) + 500)
            lines.append((start, text))
            if letters("".join(t for _s, t in ws)) != letters(text):
                words.append(None)                    # incomplete: this line lights up as a whole
                continue
            ends = [w[0] for w in ws[1:]] + [end]
            words.append(tuple((s, min(max(e, s + 1), s + WORD_MAX_MS), letters(t)) for (s, t), e in zip(ws, ends)))
    except (yaml.YAMLError, KeyError, TypeError, ValueError, AttributeError):
        return (), ()
    return (tuple(lines), tuple(words)) if any(words) else ((), ())


def has_words(row: dict | None) -> bool:
    return bool(row and row.get("syncedLyrics") and "words:" in (row.get("lyricsfile") or ""))


def pick(rows, seconds: float) -> dict | None:
    """The timed search result closest in length to the song, if it's close enough to be the same version."""
    rows = [r for r in rows if isinstance(r, dict) and r.get("syncedLyrics") and r.get("duration")]
    best = min(rows, key=lambda r: abs(r["duration"] - seconds), default=None)
    return best if best and abs(best["duration"] - seconds) <= MAX_OFF_S else None


def _path(uri: str):
    return DIR / f"{hashlib.sha1(uri.encode()).hexdigest()[:16]}.json"


def _cached(uri: str) -> dict | None:
    try:
        d = json.loads(_path(uri).read_text())
        if d.get("v") != CACHE_V and not has_words(d["found"]):
            return None
        return d if d["found"] or time.time() - d["at"] < MISS_DAYS * 86400 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


async def _ask(path: str, params: dict):
    r = await covers._http().get(f"{API}/{path}", params=params)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


async def _lookup(item: dict) -> dict | None:
    title = item.get("name") or ""
    artist = next((a.get("name") for a in item.get("artists") or [] if a and a.get("name")), "")
    album, seconds = (item.get("album") or {}).get("name") or "", (item.get("duration_ms") or 0) / 1000
    if not (title and artist and seconds):
        return None
    row = await _ask("get", {"track_name": title, "artist_name": artist, "album_name": album,
                             "duration": round(seconds)})
    if has_words(row):
        return row
    lines_only = row if row and row.get("syncedLyrics") else None
    for name in dict.fromkeys((title, _EXTRA.sub("", title).strip() or title)):
        try:
            rows = await _ask("search", {"track_name": name, "artist_name": artist}) or []
        except Exception:
            if lines_only:
                return lines_only            # the search was only for something better
            raise
        row = pick([r for r in rows if isinstance(r, dict) and has_words(r)], seconds)
        if row:
            return row
        lines_only = lines_only or pick(rows, seconds)
    return lines_only


async def load(item: dict) -> Lyrics | None:
    """The song's timed lyrics, or None when there are none. Network trouble raises (and isn't cached)."""
    uri = item.get("uri") or ""
    if not uri.startswith("spotify:track:"):         # podcasts, local files
        return None
    d = _cached(uri)
    if d is None:
        row = await _lookup(item)
        d = {"v": CACHE_V, "at": time.time(), "found": row}
        DIR.mkdir(parents=True, exist_ok=True)
        tmp = _path(uri).with_suffix(".part")
        tmp.write_text(json.dumps(d))
        tmp.replace(_path(uri))
    found = d["found"] or {}
    lines, words = await asyncio.to_thread(parse_words, found.get("lyricsfile"))
    lines = lines or parse_lrc(found.get("syncedLyrics"))
    return Lyrics(uri, lines, words) if lines else None
