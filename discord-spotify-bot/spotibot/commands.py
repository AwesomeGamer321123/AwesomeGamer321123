"""All slash commands and buttons."""

from __future__ import annotations

import asyncio
import logging
import re
import time

import aiohttp
import discord
from discord import app_commands
from discord.app_commands import Choice, Range
from discord.ext import commands

from .audio import FILTERS, NoMatch, parse_video_id
from .spotify import SpotifyError, Track, parse_link

log = logging.getLogger(__name__)
GREEN = discord.Color(0x1DB954)
LRCLIB = "https://lrclib.net/api/search"
esc = discord.utils.escape_markdown


class UserError(app_commands.AppCommandError):
    """A problem to show to the person who ran the command."""


def clock(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


def parse_time(text: str) -> int:
    """'1:30', '90' or '1:02:03' -> seconds."""
    if not re.fullmatch(r"\d{1,5}(:[0-5]?\d){0,2}", text.strip()):
        raise UserError("Write the time like `1:30` or `90`.")
    total = 0
    for part in text.strip().split(":"):
        total = total * 60 + int(part)
    return total


def progress_bar(position: float, duration: float, width: int = 16) -> str:
    done = min(width - 1, int(width * position / duration)) if duration else 0
    return "▬" * done + "🔘" + "▬" * (width - 1 - done)


def line(track: Track) -> str:
    name = esc(track.name)
    return f"{f'[{name}]({track.url})' if track.url else f'**{name}**'} · {esc(track.artist)}"


def numbered(tracks: list[Track]) -> str:
    return "\n".join(f"`{i}.` {line(t)}" for i, t in enumerate(tracks, 1))


def track_embed(track: Track, match=None, title: str = "Now playing") -> discord.Embed:
    e = discord.Embed(title=title, description=line(track), color=GREEN)
    if track.album:
        e.add_field(name="Album", value=esc(track.album)[:1024])
    e.add_field(name="Length", value=clock(track.duration))
    if match:
        e.add_field(name="Audio from", value=f"[YouTube]({match.page})")
    if track.art:
        e.set_thumbnail(url=track.art)
    return e


def is_owner(bot, user) -> bool:
    return user.id == bot.spotify_owner


def can_control(bot, user) -> bool:
    """The Spotify owner always; others only in party mode while listening along."""
    if is_owner(bot, user):
        return True
    voice = getattr(user, "voice", None)
    return bool(bot.settings["party"] and bot.mirror and voice and voice.channel == bot.mirror.vc.channel)


def owner_only():
    def check(i: discord.Interaction) -> bool:
        if not is_owner(i.client, i.user):
            raise UserError("Only the owner of the connected Spotify account can do that.")
        return True
    return app_commands.check(check)


def controller():
    def check(i: discord.Interaction) -> bool:
        if not can_control(i.client, i.user):
            raise UserError("Only the Spotify owner can do that. They can let everyone in the voice channel "
                            "help out with `/party`.")
        return True
    return app_commands.check(check)


async def report(i: discord.Interaction, error: Exception) -> None:
    error = getattr(error, "original", error)
    if isinstance(error, (UserError, SpotifyError, NoMatch)):
        message = str(error)
    else:
        log.error("Command failed", exc_info=error)
        message = "Something went wrong. The details are in the bot's console."
    try:
        send = i.followup.send if i.response.is_done() else i.response.send_message
        await send(f"❌ {message}", ephemeral=True)
    except discord.HTTPException:
        pass


class Controls(discord.ui.View):
    """Buttons under the "Now playing" message."""

    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    async def interaction_check(self, i: discord.Interaction) -> bool:
        if can_control(self.bot, i.user):
            return True
        await i.response.send_message("Only the Spotify owner can use these (unless `/party` is on).", ephemeral=True)
        return False

    async def on_error(self, i: discord.Interaction, error: Exception, item) -> None:
        await report(i, error)

    def poke(self):
        if self.bot.mirror:
            self.bot.mirror.poke()

    @discord.ui.button(emoji="⏮️")
    async def previous(self, i: discord.Interaction, _):
        await i.response.defer()
        await self.bot.spotify.previous()
        self.poke()

    @discord.ui.button(emoji="⏯️")
    async def toggle(self, i: discord.Interaction, _):
        await i.response.defer()
        pb = await self.bot.spotify.playback()
        await (self.bot.spotify.pause() if pb and pb.is_playing else self.bot.spotify.resume())
        self.poke()

    @discord.ui.button(emoji="⏭️")
    async def skip(self, i: discord.Interaction, _):
        await i.response.defer()
        await self.bot.spotify.next()
        self.poke()

    @discord.ui.button(emoji="❤️")
    async def like(self, i: discord.Interaction, _):
        if not is_owner(self.bot, i.user):
            raise UserError("Only the Spotify owner can save songs to their library.")
        await i.response.defer()
        pb = await self.bot.spotify.playback()
        if not pb or not pb.track:
            raise UserError("Nothing is playing on Spotify.")
        await self.bot.spotify.like(pb.track.uri)
        await i.followup.send(f"❤️ Saved **{esc(pb.track.name)}**.", ephemeral=True)


class SearchPicker(discord.ui.View):
    def __init__(self, bot, user_id: int, tracks: list[Track]):
        super().__init__(timeout=120)
        self.bot, self.user_id, self.tracks = bot, user_id, tracks
        for number, track in enumerate(tracks):
            self.pick.add_option(label=track.name[:100], description=track.artist[:100] or None, value=str(number))

    async def interaction_check(self, i: discord.Interaction) -> bool:
        if i.user.id == self.user_id and can_control(self.bot, i.user):
            return True
        await i.response.send_message("Run `/search` yourself to pick a song.", ephemeral=True)
        return False

    async def on_error(self, i: discord.Interaction, error: Exception, item) -> None:
        await report(i, error)

    @discord.ui.select(placeholder="Add a song to the queue")
    async def pick(self, i: discord.Interaction, select: discord.ui.Select):
        await i.response.defer()
        track = self.tracks[int(select.values[0])]
        await self.bot.spotify.add_to_queue(track.uri)
        await i.followup.send(f"➕ Queued {line(track)}")


class Music(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._playlists: tuple[float, list[dict]] = (0, [])

    @property
    def spotify(self):
        return self.bot.spotify

    async def cog_app_command_error(self, i: discord.Interaction, error: app_commands.AppCommandError) -> None:
        await report(i, error)

    def mirror(self):
        if not self.bot.mirror:
            raise UserError("I'm not in a voice channel. Use `/join` first.")
        return self.bot.mirror

    def mirrored(self):
        """The active mirror, if it has a song matched to audio."""
        m = self.mirror()
        if not m.track or not m.match:
            raise UserError("I'm not playing a song right now.")
        return m

    def poke(self):
        if self.bot.mirror:
            self.bot.mirror.poke()

    async def current(self):
        pb = await self.spotify.playback()
        if not pb or not pb.track:
            raise UserError("No song is playing on Spotify right now.")
        return pb

    async def find(self, query: str) -> Track:
        tracks = await self.spotify.search(query)
        if not tracks:
            raise UserError("Spotify found nothing for that.")
        return tracks[0]

    # ---- voice channel ----

    @app_commands.command(description="Join your voice channel and play along with Spotify")
    @controller()
    async def join(self, i: discord.Interaction):
        if not i.user.voice or not i.user.voice.channel:
            raise UserError("Join a voice channel first.")
        channel = i.user.voice.channel
        mine = channel.permissions_for(i.guild.me)
        if not (mine.view_channel and mine.connect and mine.speak):
            raise UserError(f"I need permission to view, connect and speak in {channel.mention}.")
        await i.response.defer()
        self.bot.set_text_channel(i.guild_id, i.channel_id)
        try:
            await self.bot.join_voice(channel)
        except asyncio.TimeoutError:
            raise UserError("Discord took too long to connect. Try again.")
        await i.followup.send(f"🎧 Joined {channel.mention}. Play something on Spotify and you'll hear it here!")

    @app_commands.command(description="Stop playing and leave the voice channel")
    @controller()
    async def leave(self, i: discord.Interaction):
        self.mirror()
        await i.response.defer()
        await self.bot.leave_voice()
        await i.followup.send("👋 Left the voice channel.")

    @app_commands.command(description="Jump back to exactly where Spotify is")
    @controller()
    async def sync(self, i: discord.Interaction):
        m = self.mirror()
        await i.response.defer()
        await m.resync()
        await i.followup.send("🔄 Syncing with Spotify.")

    @app_commands.command(description="Join automatically whenever you enter a voice channel")
    @owner_only()
    async def autojoin(self, i: discord.Interaction, enabled: bool):
        self.bot.settings["autojoin"] = enabled
        if enabled:
            self.bot.set_text_channel(i.guild_id, i.channel_id)
        await i.response.send_message(f"Auto-join is **{'on' if enabled else 'off'}**.")

    @app_commands.command(description="Let everyone in the voice channel control the music")
    @owner_only()
    async def party(self, i: discord.Interaction, enabled: bool):
        self.bot.settings["party"] = enabled
        await i.response.send_message(
            "🎉 Party mode is **on**. Everyone in my voice channel can control the music."
            if enabled else "Party mode is **off**. Only the Spotify owner can control the music.")

    @app_commands.command(description="Turn the message for each new song on or off")
    @owner_only()
    async def announce(self, i: discord.Interaction, enabled: bool):
        self.bot.settings["announce"] = enabled
        if enabled:
            self.bot.set_text_channel(i.guild_id, i.channel_id)
        await i.response.send_message(
            f"Song announcements are **{'on** in this channel' if enabled else 'off**'}.")

    # ---- what's playing ----

    @app_commands.command(description="Show the current song")
    async def nowplaying(self, i: discord.Interaction):
        await i.response.defer()
        pb = await self.current()
        m = self.bot.mirror
        match = m.match if m and m.track and m.track.uri == pb.track.uri else None
        e = track_embed(pb.track, match, "Now playing" if pb.is_playing else "Paused")
        e.description += (f"\n\n{progress_bar(pb.position(), pb.track.duration)}\n"
                          f"`{clock(min(pb.position(), pb.track.duration))} / {clock(pb.track.duration)}`")
        e.set_footer(text=f"{pb.device} · shuffle {'on' if pb.shuffle else 'off'} · repeat {pb.repeat}")
        await i.followup.send(embed=e, view=Controls(self.bot))

    @app_commands.command(description="Show the next songs")
    async def queue(self, i: discord.Interaction):
        await i.response.defer()
        tracks = (await self.spotify.queue())[:10]
        if not tracks:
            raise UserError("The Spotify queue is empty.")
        await i.followup.send(embed=discord.Embed(title="Up next", description=numbered(tracks), color=GREEN))

    @app_commands.command(description="Show lyrics for the current song")
    async def lyrics(self, i: discord.Interaction):
        await i.response.defer()
        track = (await self.current()).track
        params = {"track_name": track.name, "artist_name": track.artists[0] if track.artists else ""}
        try:
            async with self.bot.http_session.get(
                LRCLIB, params=params, timeout=aiohttp.ClientTimeout(total=15),
                headers={"User-Agent": "discord-spotify-bot"},
            ) as r:
                r.raise_for_status()
                results = await r.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            raise UserError("The lyrics site isn't responding. Try again later.") from e
        results = [x for x in results if x.get("plainLyrics")]
        if not results:
            raise UserError(f"No lyrics found for **{esc(track.name)}**.")
        text = min(results, key=lambda x: abs((x.get("duration") or 0) - track.duration))["plainLyrics"]
        text = esc(text)
        if len(text) > 4000:
            text = text[:4000].rsplit("\n", 1)[0] + "\n…"
        e = discord.Embed(title=f"{track.name} · {track.artist}"[:256], description=text, color=GREEN)
        e.set_footer(text="Lyrics from LRCLIB")
        await i.followup.send(embed=e)

    @app_commands.command(description="Get the Spotify link for the current song")
    async def link(self, i: discord.Interaction):
        await i.response.defer()
        track = (await self.current()).track
        await i.followup.send(track.url or "This song has no Spotify link (it's probably a local file).")

    @app_commands.command(description="Show your recently played songs")
    @owner_only()
    async def recent(self, i: discord.Interaction):
        await i.response.defer()
        tracks = await self.spotify.recent()
        await i.followup.send(embed=discord.Embed(
            title="Recently played", description=numbered(tracks) or "Nothing yet.", color=GREEN))

    @app_commands.command(description="Show your top songs or artists")
    @app_commands.choices(
        kind=[Choice(name="Songs", value="tracks"), Choice(name="Artists", value="artists")],
        period=[Choice(name="Last 4 weeks", value="short_term"), Choice(name="Last 6 months", value="medium_term"),
                Choice(name="Last year", value="long_term")])
    @owner_only()
    async def top(self, i: discord.Interaction, kind: Choice[str], period: Choice[str]):
        await i.response.defer()
        items = await self.spotify.top(kind.value, period.value)
        text = (numbered([Track.parse(t) for t in items]) if kind.value == "tracks"
                else "\n".join(f"`{n}.` {esc(a['name'])}" for n, a in enumerate(items, 1)))
        await i.followup.send(embed=discord.Embed(
            title=f"Top {kind.name.lower()} · {period.name.lower()}", description=text or "Nothing yet.", color=GREEN))

    # ---- controlling Spotify ----

    @app_commands.command(description="Play a song, or a Spotify song/album/playlist/artist link")
    @app_commands.describe(query="Song name or Spotify link")
    @controller()
    async def play(self, i: discord.Interaction, query: str):
        await i.response.defer()
        found = parse_link(query)
        if found:
            await self.spotify.play(found[1])
            message = f"▶️ Playing that {found[0]}."
        else:
            track = await self.find(query)
            await self.spotify.play(track.uri)
            message = f"▶️ Playing {line(track)}"
        self.poke()
        await i.followup.send(message)

    @app_commands.command(description="Add a song to the Spotify queue")
    @app_commands.describe(query="Song name or Spotify song link")
    @controller()
    async def add(self, i: discord.Interaction, query: str):
        await i.response.defer()
        found = parse_link(query)
        if found and found[0] != "track":
            raise UserError("Only songs can be queued. Use `/play` for albums, playlists and artists.")
        if found:
            await self.spotify.add_to_queue(found[1])
            await i.followup.send("➕ Added that song to the queue.")
        else:
            track = await self.find(query)
            await self.spotify.add_to_queue(track.uri)
            await i.followup.send(f"➕ Queued {line(track)}")

    @app_commands.command(description="Search Spotify and pick a song to queue")
    @controller()
    async def search(self, i: discord.Interaction, query: str):
        await i.response.defer()
        tracks = await self.spotify.search(query)
        if not tracks:
            raise UserError("Spotify found nothing for that.")
        await i.followup.send(
            embed=discord.Embed(title="Search results", description=numbered(tracks), color=GREEN),
            view=SearchPicker(self.bot, i.user.id, tracks))

    async def my_playlists(self) -> list[dict]:
        fetched, items = self._playlists
        if time.monotonic() - fetched > 300 or not items:
            items = await self.spotify.playlists()
            self._playlists = (time.monotonic(), items)
        return items

    @app_commands.command(description="Play one of your playlists")
    @controller()
    async def playlist(self, i: discord.Interaction, name: str):
        await i.response.defer()
        items = await self.my_playlists()
        wanted = name.casefold()
        pick = (next((p for p in items if p["uri"] == name), None)
                or next((p for p in items if wanted in (p.get("name") or "").casefold()), None))
        if not pick:
            raise UserError("You have no playlist with that name.")
        await self.spotify.play(pick["uri"])
        self.poke()
        await i.followup.send(f"▶️ Playing the playlist **{esc(pick['name'])}**.")

    @playlist.autocomplete("name")
    async def playlist_names(self, i: discord.Interaction, typed: str):
        if not can_control(self.bot, i.user):
            return []
        try:
            items = await self.my_playlists()
        except SpotifyError:
            return []
        return [Choice(name=p["name"][:100], value=p["uri"]) for p in items
                if p.get("name") and typed.casefold() in p["name"].casefold()][:25]

    async def _do(self, i: discord.Interaction, action, message: str):
        await i.response.defer()
        await action
        self.poke()
        await i.followup.send(message)

    @app_commands.command(description="Pause Spotify")
    @controller()
    async def pause(self, i: discord.Interaction):
        await self._do(i, self.spotify.pause(), "⏸️ Paused.")

    @app_commands.command(description="Resume Spotify")
    @controller()
    async def resume(self, i: discord.Interaction):
        await self._do(i, self.spotify.resume(), "▶️ Resumed.")

    @app_commands.command(description="Skip to the next song")
    @controller()
    async def skip(self, i: discord.Interaction):
        await self._do(i, self.spotify.next(), "⏭️ Skipped.")

    @app_commands.command(description="Go back to the previous song")
    @controller()
    async def previous(self, i: discord.Interaction):
        await self._do(i, self.spotify.previous(), "⏮️ Went back.")

    @app_commands.command(description="Start the current song over")
    @controller()
    async def restart(self, i: discord.Interaction):
        await self._do(i, self.spotify.seek(0), "⏪ Starting over.")

    @app_commands.command(description="Jump to a point in the song")
    @app_commands.describe(time="Like 1:30 or 90")
    @controller()
    async def seek(self, i: discord.Interaction, time: str):
        seconds = parse_time(time)
        await self._do(i, self.spotify.seek(seconds), f"⏩ Jumped to {clock(seconds)}.")

    @app_commands.command(description="Jump forward, or back with a negative number")
    @controller()
    async def forward(self, i: discord.Interaction, seconds: Range[int, -600, 600]):
        await i.response.defer()
        pb = await self.current()
        spot = max(0.0, pb.position() + seconds)
        await self.spotify.seek(spot)
        self.poke()
        await i.followup.send(f"⏩ Jumped to {clock(spot)}.")

    @app_commands.command(description="Turn shuffle on or off")
    @controller()
    async def shuffle(self, i: discord.Interaction, enabled: bool):
        await self._do(i, self.spotify.set_shuffle(enabled), f"🔀 Shuffle is **{'on' if enabled else 'off'}**.")

    @app_commands.command(description="Set repeat mode")
    @app_commands.choices(mode=[Choice(name="Off", value="off"), Choice(name="This song", value="track"),
                                Choice(name="Whole playlist or album", value="context")])
    @controller()
    async def repeat(self, i: discord.Interaction, mode: Choice[str]):
        await self._do(i, self.spotify.set_repeat(mode.value), f"🔁 Repeat: **{mode.name}**.")

    @app_commands.command(description="Save the current song to your library")
    @owner_only()
    async def like(self, i: discord.Interaction):
        await i.response.defer()
        track = (await self.current()).track
        await self.spotify.like(track.uri)
        await i.followup.send(f"❤️ Saved {line(track)}")

    @app_commands.command(description="Remove the current song from your library")
    @owner_only()
    async def unlike(self, i: discord.Interaction):
        await i.response.defer()
        track = (await self.current()).track
        await self.spotify.unlike(track.uri)
        await i.followup.send(f"💔 Removed {line(track)}")

    @app_commands.command(description="Set the volume of your own Spotify app (0 = only hear Discord)")
    @owner_only()
    async def spotifyvolume(self, i: discord.Interaction, percent: Range[int, 0, 100]):
        await self._do(i, self.spotify.set_volume(percent), f"🔈 Spotify app volume: **{percent}%**.")

    @app_commands.command(description="List your Spotify devices, or move playback to one")
    @app_commands.describe(name="Device to switch to. Leave empty to list them.")
    @owner_only()
    async def device(self, i: discord.Interaction, name: str | None = None):
        await i.response.defer(ephemeral=True)
        devices = [d for d in await self.spotify.devices() if d.get("id")]
        if not devices:
            raise UserError("No Spotify devices are online. Open Spotify somewhere first.")
        if name is None:
            await i.followup.send("\n".join(
                f"{'🟢' if d.get('is_active') else '⚪'} {esc(d['name'])} ({d.get('type', 'device')})" for d in devices))
            return
        pick = next((d for d in devices if name.casefold() in d["name"].casefold()), None)
        if not pick:
            raise UserError("No online device has that name. Run `/device` with no name to list them.")
        await self.spotify.transfer(pick["id"])
        self.poke()
        await i.followup.send(f"📲 Moved playback to **{esc(pick['name'])}**.")

    # ---- Discord audio ----

    @app_commands.command(description="Set how loud I am in the voice channel")
    @controller()
    async def volume(self, i: discord.Interaction, percent: Range[int, 0, 150]):
        self.bot.settings["volume"] = percent
        if self.bot.mirror:
            self.bot.mirror.set_volume(percent)
        await i.response.send_message(f"🔊 Volume: **{percent}%**.")

    @app_commands.command(description="Add a sound effect")
    @app_commands.choices(effect=[Choice(name=n, value=n) for n in FILTERS])
    @controller()
    async def filter(self, i: discord.Interaction, effect: Choice[str]):
        await i.response.defer()
        self.bot.settings["filter"] = effect.value
        if self.bot.mirror:
            self.bot.mirror.filter_name = effect.value
            await self.bot.mirror.resync()
        await i.followup.send(f"🎛️ Effect: **{effect.value}**.")

    @app_commands.command(description="Wrong version of the song? Try the next match")
    @controller()
    async def wrong(self, i: discord.Interaction):
        m = self.mirrored()
        await i.response.defer()
        track = m.track
        match = await self.bot.resolver.reject(track, m.match.video_id)
        if m.track and m.track.uri == track.uri:
            m.reload_track()
        await i.followup.send(f"🔁 Switched to [{esc(match.title)}]({match.page}). I'll remember that.")

    @app_commands.command(description="Use a specific YouTube video for the current song")
    @controller()
    async def fix(self, i: discord.Interaction, youtube_link: str):
        m = self.mirror()
        if not m.track:
            raise UserError("Play the song on Spotify first, then use this command.")
        video = parse_video_id(youtube_link)
        if not video:
            raise UserError("That isn't a YouTube video link.")
        self.bot.resolver.set_video(m.track.uri, video)
        name = m.track.name
        m.reload_track()
        await i.response.send_message(f"📌 I'll use that video for **{esc(name)}** from now on.")

    @app_commands.command(description="Shift the current song's audio if it's ahead or behind")
    @app_commands.describe(seconds="Positive skips ahead (long intro), negative waits")
    @controller()
    async def offset(self, i: discord.Interaction, seconds: Range[float, -60.0, 60.0]):
        m = self.mirrored()
        await i.response.defer()
        name = m.track.name
        self.bot.resolver.set_offset(m.track.uri, seconds)
        await m.resync()
        await i.followup.send(f"⏱️ **{esc(name)}** is now shifted by {seconds:+g}s. I'll remember that.")

    # ---- other ----

    @app_commands.command(description="Check that everything is working")
    async def status(self, i: discord.Interaction):
        await i.response.defer(ephemeral=True)
        try:
            pb = await self.spotify.playback()
            state = f"connected ({'playing' if pb and pb.is_playing else 'not playing'})"
        except SpotifyError as e:
            state = str(e)
        m = self.bot.mirror
        lines = [f"**Discord:** {self.bot.latency * 1000:.0f} ms", f"**Spotify:** {state}",
                 f"**Voice:** {m.vc.channel.mention if m else 'not connected'}"]
        if m and m.source and m.playback and m.playback.track and not m.source.ended:
            gap = m.source.position - m.playback.position() - self.bot.resolver.offset(m.playback.track.uri)
            lines.append(f"**Sync:** {gap:+.1f}s from Spotify")
        s = self.bot.settings
        lines.append(f"**Settings:** volume {s['volume']}%, effect {s['filter']}, party "
                     f"{'on' if s['party'] else 'off'}, auto-join {'on' if s['autojoin'] else 'off'}")
        await i.followup.send("\n".join(lines))

    @app_commands.command(description="List all commands")
    async def help(self, i: discord.Interaction):
        text = "\n".join(f"**/{c.name}** · {c.description}" for c in
                         sorted(self.get_app_commands(), key=lambda c: c.name))
        await i.response.send_message(
            embed=discord.Embed(title="Commands", description=text, color=GREEN), ephemeral=True)


async def setup(bot):
    await bot.add_cog(Music(bot))
