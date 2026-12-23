"""Keeps a Discord voice connection in step with what Spotify is playing."""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

import discord

from .audio import Match, NoMatch, Resolver, SyncedSource
from .spotify import Playback, RateLimited, Spotify, SpotifyError, Track

log = logging.getLogger(__name__)

MAX_DRIFT = 2.5  # seconds apart before jumping back into sync
MAX_RETRIES = 2


class Mirror:
    """One voice session. Every `tick` compares Spotify with Discord and fixes any gap."""

    def __init__(self, spotify: Spotify, resolver: Resolver, vc,
                 make_source: Callable[[Match, float, str], SyncedSource],
                 on_track: Callable[[Track, Match], Awaitable[None]],
                 on_notice: Callable[[str], Awaitable[None]],
                 volume: int = 60, filter_name: str = "off", interval: float = 3):
        self.spotify, self.resolver, self.vc = spotify, resolver, vc
        self.make_source, self.on_track, self.on_notice = make_source, on_track, on_notice
        self.volume, self.filter_name, self.interval = volume, filter_name, interval
        self.playback: Playback | None = None
        self.track: Track | None = None
        self.match: Match | None = None
        self.source: SyncedSource | None = None
        self._output: discord.PCMVolumeTransformer | None = None
        self._retries = 0
        self._notice: str | None = None
        self._prefetched_late = False
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._background: set[asyncio.Task] = set()

    # ---- lifecycle ----

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._stop_audio()
        if self.vc.is_connected():
            await self.vc.disconnect()

    def poke(self) -> None:
        """Check Spotify again right away, e.g. after a skip."""
        self._wake.set()

    async def _run(self) -> None:
        while True:
            delay = self.interval
            try:
                await self.tick()
                if not (self.playback and self.playback.is_playing):
                    delay = max(self.interval, 5)
            except RateLimited as e:
                delay = e.retry_after + 1
                if delay > 30:
                    await self._tell(f"Spotify's request limit was reached. Syncing resumes in about {int(delay / 60) + 1} min.")
            except SpotifyError as e:
                delay = 15
                await self._tell(str(e))
            except Exception:
                log.exception("Sync check failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), delay)
                await asyncio.sleep(0.6)  # give Spotify a moment to apply the change
            except asyncio.TimeoutError:
                pass

    async def _tell(self, message: str) -> None:
        if message != self._notice:
            self._notice = message
            await self.on_notice(message)

    # ---- syncing ----

    async def tick(self) -> None:
        async with self._lock:
            pb = self.playback = await self.spotify.playback()
            if not self.vc.is_connected():
                return
            if pb is None or pb.track is None:  # nothing, an ad or a podcast
                self._forget_track()
                return
            if not self.track or pb.track.uri != self.track.uri:
                self._forget_track()
                if not pb.is_playing:
                    self.resolver.prefetch(pb.track)
                    return
                pb = await self._change_track(pb.track)
                if pb is None:
                    return
            await self._align(pb)

    async def _change_track(self, track: Track) -> Playback | None:
        self.track = track
        try:
            self.match = await self.resolver.resolve(track)
        except NoMatch as e:
            await self._tell(str(e))
            return None
        # Finding the audio takes a few seconds, so Spotify may have moved on.
        pb = self.playback = await self.spotify.playback()
        if pb is None or pb.track is None or pb.track.uri != track.uri:
            self._forget_track()
            self.poke()
            return None
        self._notice = None
        self._spawn(self.on_track(track, self.match))
        self._spawn(self._prefetch_next())
        return pb

    def _target(self, pb: Playback) -> float:
        return pb.position() + self.resolver.offset(pb.track.uri)

    async def _align(self, pb: Playback) -> None:
        if not pb.is_playing:
            if self.vc.is_playing():
                self.vc.pause()
            return
        if self.match is None:
            return
        if not self._prefetched_late and 0 < pb.track.duration - pb.position() < 25:
            self._prefetched_late = True  # the queue may have changed since the song began
            self._spawn(self._prefetch_next())

        target, src = self._target(pb), self.source
        if target < 0:  # negative offset: hold until it's time to begin
            self._stop_audio()
            return
        length = self.match.duration or pb.track.duration
        if length and target >= length - 0.5:
            return  # this version is shorter than Spotify's; let it finish

        if src is not None and src.ended:
            if target < src.position - 2:  # seeked back, or the song is on repeat
                await self._play_from(pb)
            elif not length or src.position < length - 5:  # the stream broke
                if self._retries >= MAX_RETRIES:
                    await self._tell(f"The audio for “{pb.track.name}” keeps cutting out. Try `/wrong` for another version.")
                    return
                self._retries += 1
                self.resolver.forget(pb.track.uri)
                try:
                    self.match = await self.resolver.resolve(pb.track)
                except NoMatch as e:
                    self.match = None
                    await self._tell(str(e))
                    return
                await self._play_from(pb)
        elif src is None or not (self.vc.is_playing() or self.vc.is_paused()):
            await self._play_from(pb)
        elif abs(src.position - target) > MAX_DRIFT:
            await self._play_from(pb)
        elif self.vc.is_paused():
            self.vc.resume()

    async def _play_from(self, pb: Playback) -> None:
        src = self.make_source(self.match, max(0.0, self._target(pb)), self.filter_name)
        try:
            await asyncio.to_thread(src.prime, lambda: self._target(pb))
        except BaseException:
            src.cleanup()
            raise
        self._stop_audio()
        self.source = src
        if src.ended or not self.vc.is_connected():
            src.ended = True
            src.cleanup()
            return
        self._output = discord.PCMVolumeTransformer(src, self.volume / 100)
        self.vc.play(self._output, after=lambda e: e and log.warning("Playback error: %s", e))

    def _stop_audio(self) -> None:
        self.source = self._output = None
        if self.vc.is_playing() or self.vc.is_paused():
            self.vc.stop()

    def _forget_track(self) -> None:
        self._stop_audio()
        self.track = self.match = None
        self._retries = 0
        self._prefetched_late = False

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _prefetch_next(self) -> None:
        try:
            upcoming = await self.spotify.queue()
        except SpotifyError as e:
            log.info("Couldn't look ahead in the queue: %s", e)
            return
        if upcoming:
            self.resolver.prefetch(upcoming[0])

    # ---- used by commands ----

    async def resync(self) -> None:
        """Restart the audio at Spotify's position (also applies filter/offset changes)."""
        async with self._lock:
            self._stop_audio()
            self._retries = 0
        self.poke()

    def reload_track(self) -> None:
        """Look the current song up again, e.g. after its video was changed."""
        self._forget_track()
        self.poke()

    def set_volume(self, percent: int) -> None:
        self.volume = percent
        if self._output:
            self._output.volume = percent / 100
