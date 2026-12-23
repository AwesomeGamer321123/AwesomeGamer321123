"""Connect the bot to your Spotify account. Run once: python login.py"""

import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

from dotenv import load_dotenv

from spotibot.spotify import SCOPES, TOKEN_FILE, TOKEN_URL
from spotibot.storage import save_json

REDIRECT = "http://127.0.0.1:8888/callback"


def make_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def read_code(url: str, state: str) -> str:
    """Pull the login code out of the address Spotify redirected to."""
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    if query.get("state") != [state]:
        raise ValueError("That address is not from this login attempt. Run login.py again.")
    if "code" not in query:
        raise ValueError(f"Spotify did not approve the login: {query.get('error', ['unknown error'])[0]}")
    return query["code"][0]


def wait_for_browser() -> str:
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if not self.path.startswith("/callback"):
                self.send_error(404)
                return
            result["url"] = self.path
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<h1>Done!</h1><p>You can close this tab and go back to the terminal.</p>")

        def log_message(self, *args):
            pass

    with http.server.HTTPServer(("127.0.0.1", 8888), Handler) as server:
        while "url" not in result:
            server.handle_request()
    return result["url"]


def main() -> None:
    load_dotenv()
    client_id = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
    if not client_id:
        sys.exit("Put SPOTIFY_CLIENT_ID in your .env file first (see README).")

    verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(16)
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES,
        "state": state, "code_challenge_method": "S256", "code_challenge": make_challenge(verifier),
    })
    print(f"Open this link and approve access:\n\n{url}\n")
    try:
        if "--paste" in sys.argv:
            print("Afterwards the browser shows a page that won't load. That's expected.")
            landed = input("Paste that page's full address here: ")
        else:
            webbrowser.open(url)
            print("Waiting for you to approve... (bot on another computer? use: python login.py --paste)")
            landed = wait_for_browser()
        code = read_code(landed, state)
        data = urllib.parse.urlencode({
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": client_id, "code_verifier": verifier,
        }).encode()
        with urllib.request.urlopen(TOKEN_URL, data, timeout=15) as r:
            token = json.load(r)
    except ValueError as e:
        sys.exit(str(e))
    except urllib.error.HTTPError as e:
        sys.exit(f"Spotify refused the login: {e.read().decode(errors='replace')}")
    save_json(TOKEN_FILE, {
        "access_token": token["access_token"], "refresh_token": token["refresh_token"],
        "expires_at": time.time() + token["expires_in"],
    }, private=True)
    print("Spotify connected! Now start the bot with: python bot.py")


if __name__ == "__main__":
    main()
