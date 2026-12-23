"""Async Spotify Web API client (Authorization Code + PKCE, no secret needed)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

from .storage import DATA_DIR, load_json, save_json

API = "https://api.spotify.com/v1"
TOKEN_URL = "https://accounts.spotify.com/api/token"
TOKEN_FILE = DATA_DIR / "spotify_token.json"
SCOPES = " ".join([
    "user-read-playback-state",
    "user-modify-playback-state",
    "user-read-currently-playing",
    "user-read-recently-played",
    "user-top-read",
    "user-library-modify",
    "playlist-read-private",
])


class SpotifyError(Exception):
    """An error with a message that is fine to show to users."""


class AuthError(SpotifyError):
    pass


class NoDevice(SpotifyError):
    pass


class RateLimited(SpotifyError):
    def __init__(self, retry_after: float):
        self.retry_after = retry_after
        super().__init__(f"Spotify is rate limiting the bot. Try again in {int(retry_after) + 1}s.")


@dataclass(frozen=True)
class Track:
    uri: str
    name: str
    artists: tuple[str, ...]
    album: str = ""
    duration: float = 0.0  # seconds
    art: str | None = None
    url: str | None = None

    @property
    def artist(self) -> str:
        return ", ".join(self.artists)

    @classmethod
    def parse(cls, item: dict) -> "Track":
        album = item.get("album") or {}
        images = album.get("images") or []
        return cls(
            uri=item["uri"],
            name=item.get("name") or "Unknown",
            artists=tuple(a["name"] for a in item.get("artists") or [] if a.get("name")),
            album=album.get("name") or "",
            duration=(item.get("duration_ms") or 0) / 1000,
            art=images[0]["url"] if images else None,
            url=(item.get("external_urls") or {}).get("spotify"),
        )


@dataclass
class Playback:
    track: Track | None  # None for ads and podcasts
    is_playing: bool
    progress: float  # seconds, as of `at`
    kind: str = "track"
    shuffle: bool = False
    repeat: str = "off"
    volume: int | None = None
    device: str = "Unknown device"
    at: float = field(default_factory=time.monotonic)

    def position(self) -> float:
        """Where Spotify is right now, extrapolated from the last check."""
        return self.progress + (time.monotonic() - self.at if self.is_playing else 0)


LINK_RE = re.compile(
    r"(?:https?://open\.spotify\.com/(?:intl-[\w-]+/)?|spotify:)"
    r"(track|album|playlist|artist)[/:]([A-Za-z0-9]{22})(?![A-Za-z0-9])"
)


def parse_link(text: str) -> tuple[str, str] | None:
    """Return (kind, uri) if text is a Spotify link or URI."""
    m = LINK_RE.match(text.strip())
    return (m[1], f"spotify:{m[1]}:{m[2]}") if m else None


class Spotify:
    def __init__(self, session: aiohttp.ClientSession, client_id: str,
                 token_file: Path = TOKEN_FILE, api: str = API, token_url: str = TOKEN_URL):
        self.http = session
        self.client_id = client_id
        self.token_file = token_file
        self.api = api
        self.token_url = token_url
        self.token = load_json(token_file, {})
        self._refresh_lock = asyncio.Lock()
        self._blocked_until = 0.0

    # ---- auth ----

    async def _refresh(self, stale: str | None) -> None:
        async with self._refresh_lock:
            if self.token.get("access_token") != stale:
                return  # someone else refreshed while we waited
            if not self.token.get("refresh_token"):
                raise AuthError("Spotify isn't connected. Run `python login.py` on the bot's computer, then restart it.")
            async with self.http.post(self.token_url, data={
                "grant_type": "refresh_token",
                "refresh_token": self.token["refresh_token"],
                "client_id": self.client_id,
            }) as r:
                body = await self._json(r)
                if r.status in (400, 401):
                    raise AuthError("The Spotify login expired. Run `python login.py` again, then restart the bot.")
                if r.status != 200:
                    raise SpotifyError(f"Spotify's login server returned an error ({r.status}).")
            # PKCE refresh tokens rotate: always keep the newest one.
            self.token = {
                "access_token": body["access_token"],
                "refresh_token": body.get("refresh_token") or self.token["refresh_token"],
                "expires_at": time.time() + body.get("expires_in", 3600),
            }
            save_json(self.token_file, self.token, private=True)

    # ---- requests ----

    @staticmethod
    async def _json(r: aiohttp.ClientResponse) -> dict:
        try:
            body = json.loads(await r.text())
        except ValueError:
            return {}  # some player endpoints answer with an empty or non-JSON body
        return body if isinstance(body, dict) else {}

    async def request(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        wait = self._blocked_until - time.monotonic()
        if wait > 0:
            raise RateLimited(wait)
        try:
            return await self._request(method, path, params, body)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise SpotifyError("Couldn't reach Spotify. Check the bot's internet connection.") from e

    async def _request(self, method, path, params, body) -> dict:
        for attempt in range(2):
            token = self.token.get("access_token")
            if not token or self.token.get("expires_at", 0) < time.time() + 30:
                await self._refresh(token)
                token = self.token["access_token"]
            async with self.http.request(
                method, self.api + path, params=params, json=body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as r:
                data = await self._json(r)
                if r.status < 300:
                    return data
                if r.status == 401 and attempt == 0:
                    await self._refresh(token)
                    continue
                self._raise(r, data)
        raise AuthError("Spotify rejected the login. Run `python login.py` again, then restart the bot.")

    def _raise(self, r: aiohttp.ClientResponse, data: dict):
        err = data.get("error")
        err = err if isinstance(err, dict) else {}
        reason = err.get("reason") or data.get("reason") or ""
        message = err.get("message") or r.reason
        if r.status == 429:
            # A used-up quota lasts far longer than an ordinary rate limit.
            fallback = 600 if reason == "QUOTA_EXCEEDED" else 5
            try:
                delay = float(r.headers.get("Retry-After", fallback))
            except ValueError:
                delay = fallback
            self._blocked_until = time.monotonic() + delay
            raise RateLimited(delay)
        if r.status == 401:
            raise AuthError("Spotify rejected the login. Run `python login.py` again, then restart the bot.")
        if reason == "NO_ACTIVE_DEVICE" or (r.status == 404 and "device" in str(message).lower()):
            raise NoDevice("Spotify isn't active anywhere. Open Spotify and press play on something first.")
        if reason == "PREMIUM_REQUIRED":
            raise SpotifyError("Spotify only allows that with a Premium account.")
        if r.status == 403 and "restriction" in str(message).lower():
            raise SpotifyError("Spotify won't allow that right now (for example, it's already paused or playing).")
        raise SpotifyError(f"Spotify said: {message} ({r.status})")

    # ---- reading ----

    async def playback(self) -> Playback | None:
        started = time.monotonic()
        data = await self.request("GET", "/me/player", {"additional_types": "track,episode"})
        if not data:
            return None
        item, kind = data.get("item"), data.get("currently_playing_type", "track")
        device = data.get("device") or {}
        return Playback(
            track=Track.parse(item) if item and item.get("type", "track") == "track" else None,
            is_playing=bool(data.get("is_playing")),
            progress=(data.get("progress_ms") or 0) / 1000,
            kind=kind,
            shuffle=bool(data.get("shuffle_state")),
            repeat=data.get("repeat_state") or "off",
            volume=device.get("volume_percent"),
            device=device.get("name") or "Unknown device",
            at=(started + time.monotonic()) / 2,  # assume the reading is from mid-request
        )

    async def queue(self) -> list[Track]:
        data = await self.request("GET", "/me/player/queue")
        return [Track.parse(i) for i in data.get("queue") or [] if i.get("type", "track") == "track"]

    async def search(self, query: str) -> list[Track]:
        data = await self.request("GET", "/search", {"q": query, "type": "track", "limit": 5})
        return [Track.parse(i) for i in (data.get("tracks") or {}).get("items") or [] if i]

    async def recent(self) -> list[Track]:
        data = await self.request("GET", "/me/player/recently-played", {"limit": 10})
        return [Track.parse(i["track"]) for i in data.get("items") or [] if i.get("track")]

    async def top(self, kind: str, time_range: str) -> list[dict]:
        data = await self.request("GET", f"/me/top/{kind}", {"time_range": time_range, "limit": 10})
        return data.get("items") or []

    async def playlists(self) -> list[dict]:
        data = await self.request("GET", "/me/playlists", {"limit": 50})
        return [p for p in data.get("items") or [] if p]

    async def devices(self) -> list[dict]:
        return (await self.request("GET", "/me/player/devices")).get("devices") or []

    # ---- controlling ----

    async def play(self, uri: str) -> None:
        """Play a track, album, playlist or artist, waking a device if none is active."""
        body = {"uris": [uri]} if ":track:" in uri else {"context_uri": uri}
        try:
            await self.request("PUT", "/me/player/play", body=body)
        except NoDevice:
            usable = [d for d in await self.devices() if d.get("id") and not d.get("is_restricted")]
            if not usable:
                raise
            await self.request("PUT", "/me/player/play", {"device_id": usable[0]["id"]}, body)

    async def resume(self):
        await self.request("PUT", "/me/player/play")

    async def pause(self):
        await self.request("PUT", "/me/player/pause")

    async def next(self):
        await self.request("POST", "/me/player/next")

    async def previous(self):
        await self.request("POST", "/me/player/previous")

    async def seek(self, seconds: float):
        await self.request("PUT", "/me/player/seek", {"position_ms": int(seconds * 1000)})

    async def add_to_queue(self, uri: str):
        await self.request("POST", "/me/player/queue", {"uri": uri})

    async def set_shuffle(self, on: bool):
        await self.request("PUT", "/me/player/shuffle", {"state": "true" if on else "false"})

    async def set_repeat(self, mode: str):
        await self.request("PUT", "/me/player/repeat", {"state": mode})

    async def set_volume(self, percent: int):
        await self.request("PUT", "/me/player/volume", {"volume_percent": percent})

    async def transfer(self, device_id: str):
        await self.request("PUT", "/me/player", body={"device_ids": [device_id], "play": True})

    async def like(self, uri: str):
        await self.request("PUT", "/me/library", {"uris": uri})

    async def unlike(self, uri: str):
        await self.request("DELETE", "/me/library", {"uris": uri})
