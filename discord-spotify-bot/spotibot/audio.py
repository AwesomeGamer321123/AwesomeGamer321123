"""Finds a song's audio on YouTube and streams it through ffmpeg.

Spotify's API gives out song information but never the audio itself, so the
bot looks for the same recording elsewhere.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import discord
import yt_dlp

from .spotify import Track
from .storage import DATA_DIR, load_json, save_json

log = logging.getLogger(__name__)

FRAME_SECONDS = 0.02
STREAM_TTL = 3600  # YouTube stream links expire after a few hours
FAILURE_TTL = 60

# None of these change the tempo, so the bot stays in sync with Spotify.
FILTERS = {
    "off": None,
    "bassboost": "bass=g=10,alimiter=limit=0.95",
    "treble": "treble=g=6,alimiter=limit=0.95",
    "8d": "apulsator=hz=0.09",
    "karaoke": "stereotools=mlev=0.03",
    "soft": "lowpass=f=3000",
    "echo": "aecho=0.8:0.88:60:0.4",
}

# Versions people rarely mean, unless the Spotify title says so too.
WRONG_VERSION = ("live", "cover", "karaoke", "instrumental", "remix", "sped up", "slowed", "nightcore",
                 "8d", "reaction", "tutorial", "bass boosted", "acoustic", "1 hour", "10 hours", "loop")


class NoMatch(Exception):
    pass


@dataclass
class Match:
    video_id: str
    title: str
    duration: float
    stream_url: str
    user_agent: str = ""

    @property
    def page(self) -> str:
        return f"https://youtu.be/{self.video_id}"


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w\s]", " ", text.replace("'", "").replace("’", "")).split())


def score(track: Track, entry: dict) -> float:
    """Higher is a better match for the Spotify track."""
    title = _norm(entry.get("title") or "")
    channel = _norm(entry.get("channel") or entry.get("uploader") or "")
    wanted = _norm(track.name)
    points = 0.0

    if entry.get("duration") and track.duration:
        gap = abs(entry["duration"] - track.duration)
        points += 40 - min(gap, 40) * 2  # +40 for exact, down to -40

    main_title = _norm(re.split(r"\s[-–]\s|[(\[]", track.name)[0]) or wanted
    words = main_title.split()
    if words:
        points += 30 * sum(w in title.split() for w in words) / len(words)
    if track.artists:
        artist = _norm(track.artists[0])
        if artist and (artist in title or artist.replace(" ", "") in channel.replace(" ", "")):
            points += 20
    if channel.endswith(" topic"):
        points += 12  # auto-uploaded album audio: the same recording as Spotify
    elif "official audio" in title or "lyric" in title:
        points += 6
    for word in WRONG_VERSION:
        if re.search(rf"\b{word}\b", title) and not re.search(rf"\b{word}\b", wanted):
            points -= 30
    return points


def parse_video_id(text: str) -> str | None:
    """Accept only YouTube links, so nobody can point the bot at other hosts."""
    text = text.strip()
    url = urlparse(text if "//" in text else "https://" + text)
    host = (url.hostname or "").removeprefix("www.").removeprefix("m.").removeprefix("music.")
    parts = [p for p in url.path.split("/") if p]
    vid = None
    if host == "youtu.be" and parts:
        vid = parts[0]
    elif host == "youtube.com":
        if parts[:1] == ["watch"]:
            vid = parse_qs(url.query).get("v", [None])[0]
        elif len(parts) > 1 and parts[0] in ("shorts", "embed", "live"):
            vid = parts[1]
    return vid if vid and re.fullmatch(r"[\w-]{11}", vid) else None


YDL_OPTIONS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "format": "bestaudio/best",
    "js_runtimes": {"deno": {}, "node": {}},  # YouTube needs one of these
    "socket_timeout": 10,
}


def search_youtube(query: str) -> list[dict]:
    with yt_dlp.YoutubeDL({**YDL_OPTIONS, "extract_flat": True}) as ydl:
        info = ydl.extract_info(f"ytsearch8:{query}", download=False) or {}
    return [e for e in info.get("entries") or [] if e and e.get("id")]


def extract_stream(video_id: str) -> Match:
    with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    if not info or not info.get("url"):
        raise NoMatch("That video has no playable audio.")
    return Match(video_id, info.get("title") or video_id, info.get("duration") or 0,
                 info["url"], (info.get("http_headers") or {}).get("User-Agent", ""))


class Resolver:
    """Maps Spotify tracks to playable streams, remembering manual fixes."""

    def __init__(self, path: Path = DATA_DIR / "fixes.json", search=search_youtube, extract=extract_stream):
        self.path = path
        self.fixes: dict[str, dict] = load_json(path, {})  # uri -> {"video": id, "offset": seconds}
        self._search, self._extract = search, extract
        self._candidates: dict[str, list[str]] = {}
        self._rejected: dict[str, set[str]] = {}
        self._cache: dict[str, tuple[float, asyncio.Task]] = {}

    def offset(self, uri: str) -> float:
        return self.fixes.get(uri, {}).get("offset", 0.0)

    def _set_fix(self, uri: str, key: str, value) -> None:
        fix = self.fixes.setdefault(uri, {})
        fix[key] = value
        save_json(self.path, self.fixes)

    def set_offset(self, uri: str, seconds: float) -> None:
        self._set_fix(uri, "offset", seconds)

    def set_video(self, uri: str, video_id: str) -> None:
        self._set_fix(uri, "video", video_id)
        self.forget(uri)

    def forget(self, uri: str) -> None:
        """Drop the cached stream link (e.g. it expired)."""
        self._cache.pop(uri, None)

    def prefetch(self, track: Track) -> None:
        self._task(track)

    async def resolve(self, track: Track) -> Match:
        # shield: a cancelled caller must not kill a lookup others may be sharing
        return await asyncio.shield(self._task(track))

    def _task(self, track: Track) -> asyncio.Task:
        now = time.monotonic()
        for uri in [u for u, (expires, _) in self._cache.items() if expires < now]:
            del self._cache[uri]
        if track.uri not in self._cache:
            task = asyncio.create_task(self._lookup(track))
            self._cache[track.uri] = (now + STREAM_TTL, task)
            task.add_done_callback(lambda t: self._finished(track.uri, t))
        return self._cache[track.uri][1]

    def _finished(self, uri: str, task: asyncio.Task) -> None:
        if task.cancelled() or not task.exception():
            return
        log.warning("Lookup failed for %s: %s", uri, task.exception())
        if uri in self._cache and self._cache[uri][1] is task:
            self._cache[uri] = (time.monotonic() + FAILURE_TTL, task)

    async def _lookup(self, track: Track) -> Match:
        rejected = self._rejected.get(track.uri, set())
        fixed = self.fixes.get(track.uri, {}).get("video")
        order = [fixed] if fixed and fixed not in rejected else []
        if not order:
            order = await self._find(track)
        last: Exception | None = None
        for video_id in [v for v in order if v not in rejected][:3]:
            try:
                return await asyncio.to_thread(self._extract, video_id)
            except Exception as e:  # yt-dlp raises many kinds; try the next video
                log.info("Couldn't use video %s: %s", video_id, e)
                last = e
        raise NoMatch(f"Couldn't find playable audio for “{track.name}”.") from last

    async def _find(self, track: Track) -> list[str]:
        if track.uri not in self._candidates:
            try:
                entries = await asyncio.to_thread(self._search, f"{' '.join(track.artists[:2])} {track.name}")
            except Exception as e:
                raise NoMatch("The YouTube search failed.") from e
            entries.sort(key=lambda e: score(track, e), reverse=True)
            self._candidates[track.uri] = [e["id"] for e in entries]
        return self._candidates[track.uri]

    async def reject(self, track: Track, video_id: str) -> Match:
        """Current video is wrong: switch to the next best and remember it."""
        self._rejected.setdefault(track.uri, set()).add(video_id)
        self.forget(track.uri)
        try:
            match = await self.resolve(track)
        except NoMatch:
            self._rejected.pop(track.uri, None)  # ran out: start over next time
            self.forget(track.uri)
            raise
        self._set_fix(track.uri, "video", match.video_id)
        return match


class SyncedSource(discord.AudioSource):
    """Wraps a PCM source and knows its exact position in the song."""

    def __init__(self, inner: discord.AudioSource, start: float):
        self.inner = inner
        self.start = start
        self.frames = 0
        self.ended = False
        self._first: bytes | None = None

    @property
    def position(self) -> float:
        return self.start + self.frames * FRAME_SECONDS

    def _pull(self) -> bytes:
        data = self.inner.read()
        if data:
            self.frames += 1
        else:
            self.ended = True
        return data

    def prime(self, target) -> None:
        """Blocking: buffer the first frame, skipping whatever loading made us miss."""
        data = self._pull()
        while data and self.position < target():
            data = self._pull()
        self._first = data

    def read(self) -> bytes:
        if self._first is not None:
            data, self._first = self._first, None
            return data
        return self._pull()

    def is_opus(self) -> bool:
        return False

    def cleanup(self) -> None:
        self.inner.cleanup()


def ffmpeg_source(match: Match, start: float, filter_name: str, executable: str = "ffmpeg") -> SyncedSource:
    before = ["-ss", f"{start:.3f}"]
    if match.stream_url.startswith("http"):
        before = ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"] + before
        if match.user_agent:
            before = ["-user_agent", match.user_agent] + before
    chain = FILTERS.get(filter_name)
    return SyncedSource(discord.FFmpegPCMAudio(
        match.stream_url, executable=executable, before_options=shlex.join(before),
        options="-vn" + (f" -af {shlex.quote(chain)}" if chain else ""),
    ), start)
