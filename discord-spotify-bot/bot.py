"""Discord bot that plays whatever you're playing on Spotify. Run: python bot.py"""

import asyncio
import functools
import logging
import os
import shutil
import sys

import aiohttp
import discord
import imageio_ffmpeg
from discord.ext import commands
from dotenv import load_dotenv

from spotibot.audio import Resolver, ffmpeg_source
from spotibot.mirror import Mirror
from spotibot.spotify import TOKEN_FILE, Spotify
from spotibot.storage import Settings

log = logging.getLogger("spotibot")
EMPTY_CHANNEL_SECONDS = 120


class SpotiBot(commands.Bot):
    def __init__(self, client_id: str, owner: int | None, poll: float, ffmpeg: str):
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=discord.Intents.default(),
            help_command=None,
            allowed_mentions=discord.AllowedMentions.none(),
            allowed_contexts=discord.app_commands.AppCommandContext(guild=True),
            allowed_installs=discord.app_commands.AppInstallationType(guild=True),
        )
        self.client_id, self.spotify_owner, self.poll = client_id, owner, poll
        self.make_source = functools.partial(ffmpeg_source, executable=ffmpeg)
        self.settings = Settings()
        self.mirror: Mirror | None = None
        self.voice_lock = asyncio.Lock()
        self.last_announcement: discord.Message | None = None
        self._empty_timer: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        self.http_session = aiohttp.ClientSession()
        self.spotify = Spotify(self.http_session, self.client_id)
        self.resolver = Resolver()
        if self.spotify_owner is None:
            app = await self.application_info()
            self.spotify_owner = app.team.owner_id if app.team else app.owner.id
        await self.load_extension("spotibot.commands")
        await self.tree.sync()

    async def on_ready(self) -> None:
        log.info("Logged in as %s", self.user)
        log.info("Invite link: %s", discord.utils.oauth_url(
            self.user.id, scopes=("bot", "applications.commands"),
            permissions=discord.Permissions(view_channel=True, send_messages=True, embed_links=True,
                                            read_message_history=True, connect=True, speak=True)))

    async def close(self) -> None:
        await self.leave_voice()
        if hasattr(self, "http_session"):
            await self.http_session.close()
        await super().close()

    # ---- voice ----

    async def join_voice(self, channel) -> None:
        async with self.voice_lock:
            if self.mirror and self.mirror.vc.is_connected() and self.mirror.vc.guild == channel.guild:
                if self.mirror.vc.channel != channel:
                    await self.mirror.vc.move_to(channel)
                self.mirror.poke()
                return
            await self._leave()
            vc = await channel.connect(self_deaf=True, timeout=20)
            self.mirror = Mirror(
                self.spotify, self.resolver, vc, self.make_source, self.announce, self.notify,
                volume=self.settings["volume"], filter_name=self.settings["filter"], interval=self.poll)
            self.mirror.start()

    async def leave_voice(self) -> None:
        async with self.voice_lock:
            await self._leave()

    async def _leave(self) -> None:
        mirror, self.mirror = self.mirror, None
        if mirror:
            await mirror.close()

    async def on_voice_state_update(self, member, before, after) -> None:
        if member.id == self.user.id:
            if before.channel and not after.channel:
                # Kicked from the channel. Brief drops are reconnected by the library, so wait first.
                mirror = self.mirror
                await asyncio.sleep(10)
                if mirror and mirror is self.mirror and not mirror.vc.is_connected():
                    await self.leave_voice()
            else:
                self._check_empty()
            return
        if (member.id == self.spotify_owner and self.settings["autojoin"]
                and after.channel and before.channel != after.channel):
            try:
                await self.join_voice(after.channel)
            except (discord.DiscordException, asyncio.TimeoutError) as e:
                log.warning("Couldn't auto-join %s: %s", after.channel, e)
        self._check_empty()

    def _is_empty(self) -> bool:
        return self.mirror is not None and all(m.bot for m in self.mirror.vc.channel.members)

    def _check_empty(self) -> None:
        empty = self._is_empty()
        if not empty and self._empty_timer:
            self._empty_timer.cancel()
            self._empty_timer = None
        elif empty and not self._empty_timer:
            self._empty_timer = asyncio.create_task(self._leave_if_still_empty())

    async def _leave_if_still_empty(self) -> None:
        await asyncio.sleep(EMPTY_CHANNEL_SECONDS)
        self._empty_timer = None
        if self._is_empty():
            await self.leave_voice()

    # ---- messages ----

    def text_channel(self):
        if not self.mirror:
            return None
        channel_id = self.settings["text_channels"].get(str(self.mirror.vc.guild.id))
        return self.get_channel(channel_id) if channel_id else None

    def set_text_channel(self, guild_id: int, channel_id: int) -> None:
        self.settings["text_channels"] = {**self.settings["text_channels"], str(guild_id): channel_id}

    async def announce(self, track, match) -> None:
        from spotibot.commands import Controls, track_embed
        channel = self.text_channel()
        if not channel or not self.settings["announce"]:
            return
        old, self.last_announcement = self.last_announcement, None
        try:
            if old:
                await old.delete()
        except discord.HTTPException:
            pass
        try:
            self.last_announcement = await channel.send(embed=track_embed(track, match), view=Controls(self))
        except discord.HTTPException as e:
            log.warning("Couldn't announce the song: %s", e)

    async def notify(self, message: str) -> None:
        log.warning(message)
        channel = self.text_channel()
        if channel:
            try:
                await channel.send(f"⚠️ {message}")
            except discord.HTTPException as e:
                log.warning("Couldn't send a notice: %s", e)


def load_opus() -> None:
    """Discord voice needs the Opus library. Windows has it built in; elsewhere help find it."""
    try:
        discord.opus.Encoder()
        return
    except discord.opus.OpusNotLoaded:
        pass
    for path in ("/opt/homebrew/lib/libopus.dylib", "/usr/local/lib/libopus.dylib"):
        if os.path.exists(path):
            discord.opus.load_opus(path)
            return
    sys.exit("One more thing is needed for sound. On a Mac, install Homebrew from https://brew.sh and run: "
             "brew install opus\nOn Linux, run: sudo apt install libopus0\nThen start the bot again.")


def main() -> None:
    load_dotenv()
    # Lets yt-dlp find the copy of Deno that pip installed next to this Python.
    os.environ["PATH"] = os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")
    token, client_id = os.getenv("DISCORD_TOKEN", "").strip(), os.getenv("SPOTIFY_CLIENT_ID", "").strip()
    ffmpeg = os.getenv("FFMPEG_PATH", "").strip() or "ffmpeg"
    if not token or not client_id:
        sys.exit("Fill in DISCORD_TOKEN and SPOTIFY_CLIENT_ID in your .env file first, or run start.py to be guided through it.")
    if not TOKEN_FILE.exists():
        sys.exit("Spotify isn't connected yet. Run start.py (or login.py).")
    if not shutil.which(ffmpeg):
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()  # the copy that pip installed
    load_opus()
    if not (shutil.which("deno") or shutil.which("node")):
        print("Warning: neither Deno nor Node.js was found. YouTube audio will probably fail without one (see README).")
    try:
        owner = int(os.getenv("OWNER_ID", "").strip() or 0) or None
        poll = max(1.0, float(os.getenv("POLL_SECONDS", "").strip() or 3))
    except ValueError:
        sys.exit("OWNER_ID and POLL_SECONDS in .env must be numbers.")
    try:
        SpotiBot(client_id, owner, poll, ffmpeg).run(token, root_logger=True)
    except discord.LoginFailure:
        sys.exit("Discord rejected DISCORD_TOKEN. Reset it in the Developer Portal and update .env.")


if __name__ == "__main__":
    main()
