import asyncio
import time

import pytest
from aiohttp import ClientSession, web

import login
from spotibot import audio, commands, spotify
from spotibot.audio import Match, NoMatch, Resolver, SyncedSource
from spotibot.mirror import Mirror
from spotibot.spotify import Playback, Track
from spotibot.storage import load_json, save_json

A = Track("spotify:track:a", "Song A", ("Artist",), duration=200)
B = Track("spotify:track:b", "Song B", ("Artist",), duration=200)


# ---------- matching ----------

def entry(id, title, duration, channel="Someone"):
    return {"id": id, "title": title, "duration": duration, "channel": channel}


def test_score_prefers_the_studio_recording():
    best = entry("1", "Song A", 200, "Artist - Topic")
    others = [entry("2", "Artist - Song A (Live)", 200), entry("3", "Artist - Song A", 260),
              entry("4", "Song A karaoke", 200), entry("5", "Other thing", 200)]
    assert all(audio.score(A, best) > audio.score(A, o) for o in others)


def test_score_keeps_live_when_spotify_says_live():
    live = Track("x", "Song A - Live", ("Artist",), duration=200)
    assert audio.score(live, entry("1", "Artist - Song A (Live)", 200)) > 80


@pytest.mark.parametrize("text,expected", [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=3", "dQw4w9WgXcQ"),
    ("youtu.be/dQw4w9WgXcQ?si=x", "dQw4w9WgXcQ"),
    ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("https://evil.com/watch?v=dQw4w9WgXcQ", None),
    ("http://127.0.0.1/", None),
    ("hello", None),
])
def test_video_links(text, expected):
    assert audio.parse_video_id(text) == expected


def make_resolver(tmp_path, broken=()):
    def extract(v):
        if v in broken:
            raise RuntimeError("unavailable")
        return Match(v, v, 200, "x")
    return Resolver(tmp_path / "fixes.json", search=lambda q: [
        entry("live", "Artist - Song A live", 200), entry("good", "Artist - Song A", 200),
        entry("ok", "Artist - Song A", 210)], extract=extract)


async def test_resolver_fallback_reject_and_memory(tmp_path):
    assert (await make_resolver(tmp_path, {"good"}).resolve(A)).video_id == "ok"
    r = make_resolver(tmp_path)
    assert (await r.resolve(A)).video_id == "good"
    assert (await r.reject(A, "good")).video_id == "ok"
    assert (await r.reject(A, "ok")).video_id == "live"
    with pytest.raises(NoMatch):
        await r.reject(A, "live")
    r.set_offset(A.uri, 2)
    again = make_resolver(tmp_path)
    assert (await again.resolve(A)).video_id == "live" and again.offset(A.uri) == 2


# ---------- real ffmpeg ----------

@pytest.mark.parametrize("name", audio.FILTERS)
async def test_ffmpeg_source_and_filters(tmp_path, name):
    wav = tmp_path / "t.wav"
    p = await asyncio.create_subprocess_exec(
        "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=10", str(wav))
    assert await p.wait() == 0
    src = audio.ffmpeg_source(Match("v", "t", 10, str(wav)), 4, name)
    await asyncio.to_thread(src.prime, lambda: 6.0)  # loading "cost" two seconds
    assert src.position == pytest.approx(6, abs=0.05)
    while src.read():
        pass
    assert src.ended and src.position == pytest.approx(10, abs=0.2)
    src.cleanup()


# ---------- syncing ----------

class FakeAudio:
    def __init__(self, frames=100000):
        self.left = frames

    def read(self):
        self.left -= 1
        return b"\0" * 3840 if self.left >= 0 else b""

    def cleanup(self):
        pass


class FakeVC:
    state = "idle"
    connected = True

    def is_connected(self): return self.connected
    def is_playing(self): return self.state == "playing"
    def is_paused(self): return self.state == "paused"
    def pause(self): self.state = "paused"
    def resume(self): self.state = "playing"
    def stop(self): self.state = "idle"
    def play(self, source, after): self.state = "playing"
    async def disconnect(self): self.connected = False


class FakeSpotify:
    def __init__(self):
        self.now = None
        self.upcoming = []

    def set(self, track, at, playing=True):
        self.now = Playback(track, playing, at)

    async def playback(self): return self.now
    async def queue(self): return self.upcoming


@pytest.fixture
def rig(tmp_path):
    class Rig:
        starts, tracks, notices, frames = [], [], [], 100000
    rig = Rig()
    rig.starts, rig.tracks, rig.notices = [], [], []
    rig.sp, rig.vc, rig.res = FakeSpotify(), FakeVC(), make_resolver(tmp_path)

    def make(match, start, filt):
        rig.starts.append((match.video_id, round(start)))
        return SyncedSource(FakeAudio(rig.frames), start)

    async def on_track(t, m): rig.tracks.append(t.name)
    async def on_notice(m): rig.notices.append(m)
    rig.m = Mirror(rig.sp, rig.res, rig.vc, make, on_track, on_notice)
    return rig


async def test_follows_song_pause_seek_and_change(rig):
    rig.sp.upcoming = [B]
    rig.sp.set(A, 30)
    await rig.m.tick()
    await asyncio.sleep(0.05)
    assert rig.starts == [("good", 30)] and rig.vc.is_playing() and rig.tracks == ["Song A"]
    assert B.uri in rig.res._cache  # next song is already being looked up

    await rig.m.tick()
    assert len(rig.starts) == 1  # in sync: left alone

    rig.sp.set(A, 30, playing=False)
    await rig.m.tick()
    assert rig.vc.is_paused()
    rig.sp.set(A, 30.5)
    await rig.m.tick()
    assert rig.vc.is_playing() and len(rig.starts) == 1

    rig.sp.set(A, 100)  # seek
    await rig.m.tick()
    assert rig.starts[-1][1] == 100

    rig.sp.set(B, 0)
    await rig.m.tick()
    await asyncio.sleep(0)
    assert rig.starts[-1][1] == 0 and rig.m.track == B and rig.tracks == ["Song A", "Song B"]

    rig.sp.now = Playback(None, True, 0, "ad")
    await rig.m.tick()
    assert rig.vc.state == "idle" and rig.m.track is None


async def test_broken_stream_retries_then_reports(rig):
    rig.frames = 0
    rig.sp.set(A, 10)
    for _ in range(6):
        await rig.m.tick()
    assert len(rig.starts) == 3 and len(rig.notices) == 1


async def test_repeat_one_restarts_after_the_end(rig):
    rig.sp.set(A, 190)
    await rig.m.tick()
    rig.m.source.frames, rig.m.source.ended, rig.vc.state = 500, True, "idle"  # reached 200s
    rig.sp.set(A, 199.8)
    await rig.m.tick()
    assert len(rig.starts) == 1
    rig.sp.set(A, 1)
    await rig.m.tick()
    assert rig.starts[-1][1] == 1


async def test_song_without_audio_can_be_fixed(rig):
    rig.res._search = lambda q: []
    rig.sp.set(A, 10)
    await rig.m.tick()
    await rig.m.tick()
    assert rig.starts == [] and len(rig.notices) == 1 and rig.m.track == A
    rig.res.set_video(A.uri, "chosen")
    rig.m.reload_track()
    await rig.m.tick()
    assert rig.starts == [("chosen", 10)]


async def test_offsets(rig):
    rig.res.set_offset(A.uri, 5)
    rig.sp.set(A, 10)
    await rig.m.tick()
    assert rig.starts[-1][1] == 15
    rig.res.set_offset(A.uri, -20)
    await rig.m.tick()
    assert rig.vc.state == "idle"  # not time to begin yet


async def test_run_loop_and_close(rig):
    rig.sp.set(A, 0)
    rig.m.start()
    await asyncio.sleep(0.2)
    assert rig.vc.is_playing()
    await rig.m.close()
    assert rig.vc.state == "idle" and not rig.vc.connected


# ---------- Spotify client ----------

@pytest.fixture
async def server(tmp_path):
    calls, replies = [], []

    async def handle(req):
        calls.append((req.method, req.path, dict(req.query), await req.text(), req.headers.get("Authorization")))
        if req.path == "/token":
            return web.json_response({"access_token": "new", "refresh_token": "r2", "expires_in": 3600})
        status, body, headers = replies.pop(0)
        return web.json_response(body, status=status, headers=headers) if body is not None else web.Response(status=status)

    app = web.Application()
    app.router.add_route("*", "/{p:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    tok = tmp_path / "tok.json"
    save_json(tok, {"access_token": "old", "refresh_token": "r1", "expires_at": time.time() + 999}, private=True)
    async with ClientSession() as s:
        yield spotify.Spotify(s, "cid", tok, base, base + "/token"), calls, replies, tok
    await runner.cleanup()


async def test_client_refreshes_and_keeps_rotated_token(server):
    sp, calls, replies, tok = server
    replies += [(401, {}, {}), (200, {
        "is_playing": True, "progress_ms": 5000, "currently_playing_type": "track",
        "device": {"name": "PC", "volume_percent": 40},
        "item": {"type": "track", "uri": "spotify:track:z", "name": "Z", "duration_ms": 1000,
                 "artists": [{"name": "Q"}], "album": {"name": "L", "images": []}}}, {})]
    pb = await sp.playback()
    assert pb.track.name == "Z" and 5 <= pb.position() < 6 and pb.device == "PC"
    assert calls[-1][4] == "Bearer new"
    assert load_json(tok, {})["refresh_token"] == "r2" and tok.stat().st_mode & 0o77 == 0


async def test_client_nothing_playing_and_errors(server):
    sp, calls, replies, _ = server
    replies.append((204, None, {}))
    assert await sp.playback() is None
    replies.append((429, {}, {"Retry-After": "7"}))
    with pytest.raises(spotify.RateLimited):
        await sp.pause()
    count = len(calls)
    with pytest.raises(spotify.RateLimited):  # doesn't hit Spotify while blocked
        await sp.pause()
    assert len(calls) == count


async def test_play_wakes_a_device(server):
    sp, calls, replies, _ = server
    replies += [(404, {"error": {"reason": "NO_ACTIVE_DEVICE"}}, {}),
                (200, {"devices": [{"id": "d1", "name": "PC"}]}, {}), (204, None, {})]
    await sp.play("spotify:track:z")
    assert calls[-1][2] == {"device_id": "d1"} and "uris" in calls[-1][3]


def test_spotify_links():
    i = "4uLU6hMCjMI75M1A2tKUQC"
    assert spotify.parse_link(f"https://open.spotify.com/intl-de/track/{i}?si=1") == ("track", f"spotify:track:{i}")
    assert spotify.parse_link(f"spotify:album:{i}") == ("album", f"spotify:album:{i}")
    assert spotify.parse_link("never gonna give you up") is None


# ---------- commands ----------

async def test_commands_register(monkeypatch, tmp_path):
    import bot as botmod
    monkeypatch.setattr(botmod, "Settings", lambda: {"party": False, "announce": True, "volume": 1, "filter": "off"})
    b = botmod.SpotiBot("cid", 1, 3, "ffmpeg")
    await b.load_extension("spotibot.commands")
    cmds = b.tree.get_commands()
    assert 30 <= len(cmds) <= 100
    for c in cmds:
        c.to_dict(b.tree)
        assert len(c.description) <= 100
    text = "\n".join(f"**/{c.name}** · {c.description}" for c in cmds)
    assert len(text) < 4096
    commands.Controls(b)
    assert len(commands.SearchPicker(b, 1, [A, B]).pick.options) == 2


def test_helpers():
    assert commands.parse_time("1:30") == 90 and commands.parse_time("1:02:03") == 3723
    with pytest.raises(commands.UserError):
        commands.parse_time("abc")
    assert commands.clock(3723) == "1:02:03"
    assert len(commands.progress_bar(500, 200)) == 16


async def test_expired_login_is_cleared(server):
    sp, _, _, tok = server
    sp.token["expires_at"] = 0
    sp.token_url = sp.api + "/bad"
    server[2].append((400, {"error": "invalid_grant"}, {}))
    with pytest.raises(spotify.AuthError):
        await sp.pause()
    assert not tok.exists()


def test_wizard(monkeypatch, tmp_path):
    import setup_wizard as w
    env, opened = tmp_path / ".env", []
    answers = iter(["", "", "", "", "oops", "a" * 32, "", ""])
    tokens = iter(["", "wrong", "abc.def-g_h"])
    monkeypatch.setattr(w, "ENV", env)
    monkeypatch.setattr(w, "TOKEN_FILE", tmp_path / "none")
    monkeypatch.setattr(w.webbrowser, "open", opened.append)
    monkeypatch.setattr("builtins.input", lambda p="": next(answers))
    monkeypatch.setattr(w, "getpass", lambda p: next(tokens))
    monkeypatch.setattr(w, "check_discord_token", lambda t: None if t == "wrong" else {"id": "42", "name": "Bot"})
    monkeypatch.setattr(w.login, "main", lambda: opened.append("login"))
    w.main()
    assert w.dotenv_values(env) == {"DISCORD_TOKEN": "abc.def-g_h", "SPOTIFY_CLIENT_ID": "a" * 32}
    assert "client_id=42" in opened[1] and opened[-1] == "login"
    w.main()  # finished steps aren't asked again (only the Spotify login is still missing)


def test_login_code():
    assert login.read_code("/callback?code=c&state=s", "s") == "c"
    for bad in ("/callback?code=c&state=x", "/callback?error=access_denied&state=s"):
        with pytest.raises(ValueError):
            login.read_code(bad, "s")
    # Example from RFC 7636
    assert login.make_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == \
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
