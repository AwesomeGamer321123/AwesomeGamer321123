# Discord Spotify bot

Play something on Spotify and the bot plays it in your Discord voice channel. It follows along when you skip, pause or seek.

**How it works:** Spotify's API says *what* is playing but never hands out the audio. The bot checks your Spotify every 3 seconds, finds the same song on YouTube and streams that, lined up with your position. Expect a delay of a few seconds when you suddenly change songs. The next song in your queue is looked up early, so normal song changes are quicker.

## Setup (about 10 minutes, once)

You need a computer and **Spotify Premium** (Spotify requires it for this).

1. **Download:** on GitHub click the green **Code** button, then **Download ZIP**. Right-click the ZIP and choose **Extract All** (on a Mac, double-click it).
2. **Open the `discord-spotify-bot` folder and double-click:**
   - Windows: **START-WINDOWS**. If Windows warns you, click **More info**, then **Run anyway**.
   - Mac: **START-MAC**. If it's blocked, allow it in System Settings > Privacy & Security. If it asks for Homebrew, follow the message.
   - Linux: run `./START-MAC.command`
3. **Follow the steps in the window.** It installs everything, opens the right websites and tells you what to click.
4. **Try it:** join a voice channel, type `/join`, and play a song on Spotify.

Next time, just double-click the same file. Keep its window open while you use the bot; closing it stops the bot.

**Never share the `.env` file or the `data` folder.** They work like passwords.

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

- **Songs stop being found or won't play:** YouTube changes often. Close the bot and start it again. It updates itself each time.
- **YouTube blocks the bot on a rented server:** it often blocks data centers. Running at home usually works.
- **Request limit messages:** raise `POLL_SECONDS` in `.env`.
- **"Spotify login has expired":** close the bot and start it again.
- **Start setup over:** delete the `.env` file and the `data` folder, then start the bot.
- **Server without a browser:** put the values from `.env.example` in `.env`, then run `.venv/bin/python login.py --paste`.
- **Podcasts and ads** aren't played, only songs.

Streaming YouTube audio through a bot is against YouTube's terms, and Discord has shut down large public music bots over it. Keep this one to your own servers.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```
