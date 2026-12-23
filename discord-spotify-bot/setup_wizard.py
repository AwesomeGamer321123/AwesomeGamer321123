"""Asks for the Discord token and Spotify client ID, one step at a time."""

import json
import os
import re
import sys
import urllib.error
import urllib.request
import webbrowser
from getpass import getpass
from pathlib import Path

from dotenv import dotenv_values, set_key

import login
from spotibot.spotify import TOKEN_FILE

ENV = Path(__file__).resolve().parent / ".env"
DISCORD_API = "https://discord.com/api/v10"
# View channels, send messages, embed links, read history, connect, speak
PERMISSIONS = 1024 | 2048 | 16384 | 65536 | 1048576 | 2097152


def heading(text: str) -> None:
    print(f"\n{'=' * 60}\n{text}\n{'=' * 60}")


def save(key: str, value: str) -> None:
    if not ENV.exists():
        os.close(os.open(ENV, os.O_CREAT | os.O_WRONLY, 0o600))
    set_key(ENV, key, value, quote_mode="never")


def check_discord_token(token: str) -> dict | None:
    """Ask Discord which app this token belongs to. None if it's not a valid token."""
    request = urllib.request.Request(DISCORD_API + "/oauth2/applications/@me", headers={
        "Authorization": f"Bot {token}", "User-Agent": "DiscordBot (https://discord.com, 1.0)"})
    try:
        with urllib.request.urlopen(request, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return None
        raise


def invite_link(app_id: str) -> str:
    return (f"https://discord.com/oauth2/authorize?client_id={app_id}"
            f"&scope=bot+applications.commands&permissions={PERMISSIONS}")


def discord_step() -> None:
    heading("STEP 1 of 3: Make your Discord bot")
    print("I'll open Discord's website. There:\n"
          "  1. Click 'New Application', give it any name, click Create.\n"
          "  2. Click 'Bot' on the left.\n"
          "  3. Click 'Reset Token', then 'Copy'.\n"
          "The token is like a password. Don't show it to anyone.")
    input("\nPress Enter to open the website...")
    webbrowser.open("https://discord.com/developers/applications")
    while True:
        token = getpass("\nPaste the token here and press Enter (it stays invisible): ").strip()
        if not token:
            continue
        if not re.fullmatch(r"[\w.-]+", token):
            print("That doesn't look like a token. Copy it again and retry.")
            continue
        try:
            app = check_discord_token(token)
        except OSError as e:
            print(f"Couldn't reach Discord ({e}). Check your internet and try again.")
            continue
        if app is None:
            print("Discord says that token is wrong. Click 'Reset Token' and copy the new one.")
            continue
        break
    save("DISCORD_TOKEN", token)
    print(f"It works! Your bot is called {app['name']}.")
    link = invite_link(app["id"])
    input("\nPress Enter, then choose your server and click Authorize to add the bot...")
    webbrowser.open(link)
    print(f"(If nothing opened, use this link: {link})")
    input("Press Enter once the bot is in your server...")


def spotify_step() -> None:
    heading("STEP 2 of 3: Make a Spotify app")
    print("I'll open Spotify's developer website (Premium is needed). There:\n"
          "  1. Log in and click 'Create app'. Any name and description are fine.\n"
          f"  2. For 'Redirect URI' enter exactly:  {login.REDIRECT}\n"
          "     and click 'Add'.\n"
          "  3. Tick 'Web API' and save.\n"
          "  4. Copy the 'Client ID' (not the secret).")
    input("\nPress Enter to open the website...")
    webbrowser.open("https://developer.spotify.com/dashboard")
    while True:
        client_id = input("\nPaste the Client ID here and press Enter: ").strip()
        if re.fullmatch(r"[0-9a-fA-F]{32}", client_id):
            break
        print("That doesn't look right. A Client ID is 32 letters and numbers.")
    save("SPOTIFY_CLIENT_ID", client_id)


def main() -> None:
    values = dotenv_values(ENV) if ENV.exists() else {}
    if not values.get("DISCORD_TOKEN"):
        discord_step()
    if not values.get("SPOTIFY_CLIENT_ID"):
        spotify_step()
    if not TOKEN_FILE.exists():
        heading("STEP 3 of 3: Connect your Spotify")
        input("Press Enter, then click 'Agree' in your browser...")
        login.main()
        heading("ALL DONE! Now try it:")
        print("  1. Join a voice channel in Discord.\n"
              "  2. Type /join in a text channel.\n"
              "  3. Play a song on Spotify.\n\n"
              "Keep this window open. Closing it stops the bot.\n")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nSetup stopped. Start again any time; finished steps are remembered.")
