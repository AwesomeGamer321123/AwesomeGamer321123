# Discord Spotify bot

Play something on Spotify and the bot plays it in your Discord voice channel. It follows along when you skip, pause or seek.

**How it works:** Spotify's API says *what* is playing but never hands out the audio. The bot checks your Spotify every 3 seconds, finds the same song on YouTube and streams that, lined up with your position. Expect a delay of a few seconds when you suddenly change songs. The next song in your queue is looked up early, so normal song changes are quicker.

## Setup

You need **Python 3.10+**, a **Spotify Premium** account (Spotify requires it for API apps), and:

| | ffmpeg | Deno (yt-dlp needs it for YouTube) |
|---|---|---|
| Windows | `winget install Gyan.FFmpeg` | `winget install DenoLand.Deno` |
| macOS | `brew install ffmpeg opus` | `brew install deno` |
| Linux (Debian/Ubuntu) | `sudo apt install ffmpeg libopus0` | see [deno.com](https://deno.com) |

A recent Node.js works in place of Deno. Open a new terminal after installing.

**1. Install** (inside this folder)

```bash
pip install -r requirements.txt
```

**2. Create the Discord bot**
1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) and click **New Application**.
2. Open **Bot**, click **Reset Token** and copy the token.

**3. Create the Spotify app**
1. Go to the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and click **Create app**.
2. Set the redirect URI to exactly `http://127.0.0.1:8888/callback` and tick **Web API**.
3. Copy the **Client ID** from the app's settings.

**4. Fill in your settings:** copy `.env.example` to `.env` and paste in the token and client ID. Never share `.env` or the `data` folder.

**5. Connect Spotify** (once)

```bash
python login.py
```

If the bot runs on a server without a browser, use `python login.py --paste`.

**6. Start it**

```bash
python bot.py
```

Open the invite link it prints to add the bot to your server. Then join a voice channel, run `/join`, and play something on Spotify.

> **Tip:** Spotify has to keep playing on your device, so you'd hear everything twice. Run `/spotifyvolume 0` to hear only Discord (some devices, mostly phones, don't allow this).

## Commands

By default only you (the owner of the Discord app, or `OWNER_ID`) control the music. `/party` opens most controls to everyone in the voice channel.

| | |
|---|---|
| **Voice** | `/join` `/leave` `/sync` `/autojoin` `/party` `/announce` |
| **Info** | `/nowplaying` `/queue` `/lyrics` `/link` `/recent` `/top` `/status` `/help` |
| **Play** | `/play` `/add` `/search` `/playlist` |
| **Control** | `/pause` `/resume` `/skip` `/previous` `/restart` `/seek` `/forward` `/shuffle` `/repeat` |
| **Library and devices** | `/like` `/unlike` `/device` `/spotifyvolume` |
| **Sound** | `/volume` `/filter` |
| **Fix a song** | `/wrong` (try the next match) `/fix` (choose a YouTube video) `/offset` (shift the timing) |

Fixes are remembered per song.

## Problems?

- **Songs stop being found or won't play:** YouTube changes often. Run `pip install -U "yt-dlp[default]"` and restart.
- **YouTube blocks the bot on a rented server:** it often blocks data centers. Running at home usually works.
- **Request limit messages:** raise `POLL_SECONDS` in `.env`.
- **"Spotify login expired":** run `python login.py` again and restart.
- **Podcasts and ads** aren't played, only songs.

Streaming YouTube audio through a bot is against YouTube's terms, and Discord has shut down large public music bots over it. Keep this one to your own servers.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```
