"""The next file can always play, whether captions can be advertised or not."""
import asyncio
import json
import os

import pytest

from app import caretaker, health, subfinder, subsync, subtitle_warm, transcode
from app.routers import playback
from tests.test_accounts import create, member
from tests.test_d29_subs_p0 import _films
from tests.test_episodes_library import net  # noqa: F401
from tests.test_subtitle_recheck import EXACT, RAW, SOURCE, SPOKEN


@pytest.fixture(autouse=True)
def _indicator_read_untimed(monkeypatch):
    """These tests check what the caption indicator says. ``status`` bounds its read by a wall clock
    (``STATUS_LIMIT``, 50 ms) and answers ``{}`` past it, so on a loaded host the answer they check was missing
    (KeyError 'subtitle_language'). The read is untimed here; the bound itself is checked on its own, below."""
    monkeypatch.setattr(subtitle_warm, "STATUS_LIMIT", None)


def test_status_answers_nothing_while_its_read_is_stuck(show, monkeypatch):
    """The bound itself: a read that doesn't finish within STATUS_LIMIT costs only the indicator."""
    import threading

    state, first, _, _ = show
    stuck = threading.Event()

    def read(*args):
        stuck.wait()
        return {first: {"subtitle_ready": True, "subtitle_language": "en"}}

    monkeypatch.setattr(subtitle_warm, "STATUS_LIMIT", 0.05)
    monkeypatch.setattr(subtitle_warm, "_read", read)
    try:
        assert asyncio.run(subtitle_warm.status(state, "admin", {first: None})) == {}
    finally:
        stuck.set()  # the pool thread finishes its read


@pytest.fixture
def show(authed, media_root, monkeypatch):
    names = ["Show.S01E01.mkv", "Show.S01E02.mkv"]
    state, ids = _films(authed, media_root, dict.fromkeys(names, 0), monkeypatch, None)
    first, second = ids.values()
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 4)
    monkeypatch.setattr(caretaker, "_seen_lately", lambda *_: False)
    monkeypatch.setattr(health, "busy", lambda *_: None)
    return state, first, second, media_root / names[1]


def status(client, first, hint=""):
    response = client.get(f"/api/media/{first}/display" + (f"?subtitles={hint}" if hint else ""))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["next"]["media_id"] == result["next_status"]["media_id"]
    assert result["next_status"]["state"] == "ready"  # the byte contract for old players
    return result["next_status"]


def pick(state, mid, value, username="admin"):
    playback.keep_tracks(state.db, username, mid, None, value if value == "off" else json.dumps(value),
                         owner=(username == "admin", 0))


def test_off_is_not_confirmation_and_hint_is_read_only(authed, show):
    state, first, second, _ = show
    assert status(authed, first, "off")["subtitle_ready"] is None
    assert status(authed, first, "es")["subtitle_ready"] is False
    assert authed.get(f"/api/media/{first}/display?subtitles=bad").status_code == 422
    assert authed.get(f"/api/media/{first}/display?subtitles=zz").status_code == 422
    assert authed.get(f"/api/playback/{second}").json().get("tracks") is None
    pick(state, second, "off")
    assert status(authed, first, "es")["subtitle_ready"] is None


def test_missing_evidence_does_not_hold_next(authed, show):
    _, first, second, _ = show
    coming = status(authed, first, "en")
    assert coming["media_id"] == second
    assert coming["subtitle_ready"] is False and "subtitle_language" not in coming


def probe(monkeypatch, audio="jpn", captions=()):
    calls = []

    async def headers(path):
        calls.append(path)
        return [{"codec_type": "audio", "tags": {"language": audio}}, *captions]

    monkeypatch.setattr(subtitle_warm, "_probe", headers)
    return calls


def embedded(lang="eng", codec="subrip", **disposition):
    return {"codec_type": "subtitle", "codec_name": codec, "tags": {"language": lang}, "disposition": disposition}


def drain(client, state):
    async def finish():
        await asyncio.gather(*list(subtitle_warm.queue(state).pending.values()))
    client.portal.call(finish)


@pytest.mark.parametrize(("audio", "tracks", "wanted"), [
    ("jpn", [embedded()], True),
    ("eng", [embedded()], None),
    ("eng", [embedded(forced=1)], True),
    ("jpn", [embedded(forced=1)], False),
    ("jpn", [embedded("spa")], False),
    ("jpn", [embedded(codec="hdmv_pgs_subtitle")], False),
    ("jpn", [embedded(comment=1)], False),
    ("jpn", [embedded(hearing_impaired=1)], False),
    ("und", [embedded()], False),
])
def test_automatic_choice_uses_the_soundtrack(authed, show, monkeypatch, audio, tracks, wanted):
    state, first, second, path = show
    calls = probe(monkeypatch, audio, tracks)
    monkeypatch.setattr(health, "busy", lambda *_: "someone is watching")
    status(authed, first)
    drain(authed, state)
    answer = status(authed, first)
    assert calls == [path] and answer["media_id"] == second
    assert answer["subtitle_ready"] is wanted
    assert answer.get("subtitle_language") == ("en" if wanted else None)


def test_shared_inventory_private_choices_and_replacement(authed, show, monkeypatch):
    state, first, second, path = show
    create(authed, "kid")
    kid = member(authed, "kid")
    probe(monkeypatch, captions=[embedded(), embedded("spa")])
    status(authed, first)
    drain(authed, state)
    assert status(authed, first)["subtitle_language"] == "en"
    assert status(kid, first, "es")["subtitle_language"] == "es"
    assert status(kid, first, "off")["subtitle_ready"] is None
    assert status(kid, first, "de")["subtitle_ready"] is False
    pick(state, second, {"id": "e1", "language": "es"})
    assert status(authed, first, "off")["subtitle_language"] == "es"
    assert status(kid, first)["subtitle_language"] == "en"
    pick(state, second, {"id": "e1", "language": "en"})
    assert status(authed, first)["subtitle_ready"] is False  # that ID actually plays Spanish
    pick(state, second, {"id": "e0", "language": "en"})
    st = path.stat()
    path.unlink()
    path.write_bytes(b"x" * st.st_size)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert status(authed, first)["subtitle_ready"] is False


@pytest.mark.parametrize("spoken", [SOURCE, SPOKEN, []], ids=["in-time", "corrected", "inconclusive"])
def test_real_fit_to_next_and_continue(authed, show, monkeypatch, spoken):
    from tests.test_d16_upnext import EPISODE, _cards, _watch

    state, first, second, path = show
    probe(monkeypatch)
    srt = subfinder.folder(path) / "en.srt"
    subfinder._keep(srt, RAW, path.stat().st_size, EXACT)
    monkeypatch.setattr(subsync, "probe", lambda p: {"audio": [{"language": "eng"}]})
    calls = []

    def speech(p, audio, stop):
        calls.append(p)
        return subsync._bits(spoken), 0

    monkeypatch.setattr(subsync, "speech", speech)
    status(authed, first)
    drain(authed, state)
    assert calls == [path]
    assert status(authed, first)["subtitle_ready"] is bool(spoken)
    if spoken == SPOKEN:
        assert srt.read_bytes() != RAW and srt.with_suffix(".orig.srt").read_bytes() == RAW
    else:
        assert srt.read_bytes() == RAW
    _watch(authed, first, EPISODE, 2)
    [card] = _cards(authed)
    assert card["media"]["id"] == second
    assert card["subtitle_ready"] is bool(spoken) and card["up_next"]["subtitle_ready"] is bool(spoken)
    subtitle_warm.queue(state).retry.clear()  # a later warm offer, even after cooldown
    status(authed, first)
    drain(authed, state)
    assert calls == [path]
    srt.write_bytes(RAW)
    assert status(authed, first)["subtitle_ready"] is False


def test_play_cancels_probe_and_never_waits_for_it(authed, show, monkeypatch):
    import threading

    from app.routers import media

    state, first, second, _ = show
    began, cancelled = threading.Event(), threading.Event()
    calls = []

    async def blocked(path):
        calls.append(path)
        began.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def plan(**kwargs):
        return {"mode": "direct", "id": kwargs["media_id"]}

    monkeypatch.setattr(subtitle_warm, "_probe", blocked)
    monkeypatch.setattr(media, "_playback_info", plan)
    assert status(authed, first, "en")["media_id"] == second
    assert began.wait(2)
    assert status(authed, first, "en")["subtitle_ready"] is False
    assert not cancelled.is_set() and len(calls) == 1
    assert authed.get(f"/api/media/{second}/playback-info?play=true").json() == {"mode": "direct", "id": second}
    assert cancelled.wait(2)
    drain(authed, state)
    assert not subtitle_warm.queue(state).pending


def test_completed_binge_warms_only_exact_episode(authed, show, monkeypatch, fake_qbit):
    import time

    from app import readyahead
    from tests.test_d14_server import _downloading

    state, first, second, path = show
    calls = probe(monkeypatch, captions=[embedded()])
    _downloading(authed, fake_qbit, path.name, 1)
    digest = next(iter(fake_qbit.torrents))
    entry = dict(username="admin", kind="series", title_id="tt1234567", season=1, episode=2, state="whole",
                 info_hash=digest, created_at=time.time())
    svc = readyahead.service(state)
    svc.set_binge("admin", True)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead VALUES(:username,:kind,:title_id,:season,:episode,:info_hash,"
                     ":state,:created_at)", entry)
    authed.portal.call(svc._tend, entry, fake_qbit.torrents)
    drain(authed, state)
    assert calls == [path]
    assert status(authed, first)["subtitle_language"] == "en"
    assert not any(call.endswith(("/resume", "/filePrio", "/setDownloadLimit")) for call in fake_qbit.calls)
    fake_qbit.torrents[digest]["progress"] = .97
    state.qbit._read_cache.clear()
    answer = authed.get(f"/api/media/{first}/display").json()["next_status"]
    assert answer["media_id"] == second and answer["state"] == "downloading"
    assert answer["subtitle_ready"] is False


def test_previous_selection_only_on_catalog_edge(net, monkeypatch):  # noqa: F811
    from tests.test_episodes_library import CH_FILES, KESTRELYN, _media

    client = net.client
    state = client.app.state.cs
    ids = _media(client)
    first, second = [ids[n] for n in CH_FILES[:2]]
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 4)
    probe(monkeypatch, captions=[embedded(), embedded("spa")])
    create(client, "kid")
    kid = member(client, "kid")
    monkeypatch.setattr(subtitle_warm, "MAX_CACHED", 1)
    pick(state, first, {"id": "e0", "language": "es"})
    status(client, first)
    drain(client, state)
    assert status(client, first)["subtitle_language"] == "es"  # never carry a stream number
    assert status(client, first, "en")["subtitle_language"] == "en"
    assert status(kid, first)["subtitle_language"] == "en"
    url = f"/api/entertainment/availability/series/{KESTRELYN}"
    other = kid.get(url).json()
    assert next(m for m in other["local"] if m["media"]["id"] == second)["subtitle_language"] == "en"
    avail = client.get(url).json()
    assert next(m for m in avail["local"] if m["media"]["id"] == second)["subtitle_language"] == "es"
    assert next(e for e in avail["episodes"] if second in e["media_ids"])["subtitle_language"] == "es"
    pick(state, first, "off")
    assert status(client, first)["subtitle_ready"] is None
    assert status(client, first, "en")["subtitle_language"] == "en"


def test_provider_only_for_played_found_language_then_positive_fit(authed, show, monkeypatch):
    from app.routers import media
    from tests.test_d29_subs_p0 import Provider

    class Fake(Provider):
        async def download(self, found):
            self.downloads.append(found)
            return RAW

    state, first, second, path = show
    provider = Fake(("en", "es"))
    monkeypatch.setattr(subfinder, "provider_from", lambda *_: provider)
    monkeypatch.setattr(subsync, "probe", lambda p: {"audio": [{"language": "spa"}]})
    monkeypatch.setattr(subsync, "speech", lambda *args: (subsync._bits(SOURCE), 0))
    probe(monkeypatch)
    pick(state, first, {"id": "fes", "language": "es"})
    pick(state, second, {"id": "fes", "language": "es"})
    assert status(authed, first, "es")["subtitle_ready"] is False
    drain(authed, state)
    assert not provider.searched
    assert authed.portal.call(media._find_ahead, state, first, "admin", 0, "es") == ["es"]
    drain(authed, state)
    assert status(authed, first)["subtitle_language"] == "es"
    assert [ask.languages for ask in provider.searched] == [("es",)]
    assert len(provider.downloads) == 1
    assert (subfinder.folder(path) / "es.srt").read_bytes() == RAW


@pytest.mark.parametrize("reason", ["off", "gap", "disk", "cpu", "foreground", "generation"])
def test_find_ahead_guards(authed, show, monkeypatch, reason):
    from app import diskguard
    from app.routers import media
    from tests.test_d29_subs_p0 import Provider

    state, first, second, path = show
    provider = Provider()
    monkeypatch.setattr(subfinder, "provider_from", lambda *_: provider)
    monkeypatch.setattr(media, "FIND_AHEAD_LOOKS", 1)
    if reason == "off":
        pick(state, second, "off")
    if reason == "gap":
        path.rename(path.with_name("Show.S01E03.mkv"))
        state.indexer.scan()
    if reason == "disk":
        monkeypatch.setattr(diskguard.service(state), "low", True)
    if reason == "cpu":
        monkeypatch.setattr(transcode, "cpu_spare", lambda: .2)
    if reason == "foreground":
        authed.portal.call(subtitle_warm.foreground, state)
    who = "previous_account" if reason == "generation" else "admin"
    assert authed.portal.call(media._find_ahead, state, first, who, 0, "en") == []
    assert provider.searched == []


def test_warm_post_audio_choice_quiet_retry_and_no_probe_for_off(authed, show, monkeypatch):
    state, first, second, path = show
    calls = []

    async def headers(p):
        calls.append(p)
        return [{"codec_type": "audio", "tags": {"language": code}} for code in ("jpn", "eng")] + [embedded()]

    monkeypatch.setattr(subtitle_warm, "_probe", headers)
    pick(state, second, "off")
    assert authed.post(f"/api/media/{second}/warm").status_code == 204
    drain(authed, state)
    assert calls == []
    with state.db.connect() as conn:
        conn.execute("UPDATE user_tracks SET subtitle=NULL, audio=? WHERE media_id=?",
                     (json.dumps({"language": "ja"}), second))
    assert authed.post(f"/api/media/{second}/warm").status_code == 204
    drain(authed, state)
    assert calls == [path]
    assert status(authed, first)["subtitle_language"] == "en"
    playback.keep_tracks(state.db, "admin", second, json.dumps({"language": "en"}), None, owner=(True, 0))
    assert status(authed, first)["subtitle_ready"] is None
    assert calls == [path]


@pytest.mark.parametrize("change", ["replace", "language"])
def test_change_during_alignment_never_publishes(authed, show, monkeypatch, change):
    state, first, second, path = show
    probe(monkeypatch)
    srt = subfinder.folder(path) / "en.srt"
    subfinder._keep(srt, RAW, path.stat().st_size, EXACT)
    monkeypatch.setattr(subsync, "probe", lambda p: {"audio": [{"language": "eng"}]})
    calls = []

    def speech(p, audio, stop):
        if change == "replace":
            st = p.stat()
            p.unlink()
            p.write_bytes(b"b" * st.st_size)
            os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        else:
            pick(state, second, {"id": "fes", "language": "es"})
        calls.append(stop())
        return subsync._bits(SPOKEN), 0

    monkeypatch.setattr(subsync, "speech", speech)
    status(authed, first)
    drain(authed, state)
    assert calls == [True]
    assert status(authed, first)["subtitle_ready"] is False
    assert srt.read_bytes() == RAW and subsync.record(srt) == EXACT


def test_unsupported_stale_or_missing_parked_pack_never_claims_confidence(net, monkeypatch, fake_qbit):  # noqa: F811
    from tests.test_d14_server import _downloading
    from tests.test_episodes_library import CH_DIR, CH_FILES, _media

    client = net.client
    state = client.app.state.cs
    ids = _media(client)
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 4)
    probe(monkeypatch, captions=[embedded()])
    first = ids[CH_FILES[0]]
    status(client, first)
    drain(client, state)
    assert status(client, first)["subtitle_ready"] is True
    _downloading(client, fake_qbit, CH_DIR, 1)
    next(iter(fake_qbit.torrents.values())).update(size=100, total_size=300)
    # qBittorrent has no per-file answer. Its legacy optimistic byte state stays available.
    assert status(client, first)["subtitle_ready"] is False


@pytest.mark.parametrize("interrupt", ["off", "play"])
def test_late_download_cannot_publish_after_interrupt(authed, show, monkeypatch, interrupt):
    from app.routers import media
    from tests.test_d29_subs_p0 import Provider

    state, first, second, path = show

    class Delayed(Provider):
        async def download(self, found):
            self.downloads.append(found)
            if interrupt == "off":
                pick(state, second, "off")
            else:
                health.notify_play()
            return RAW

    provider = Delayed(("en",))
    monkeypatch.setattr(subfinder, "provider_from", lambda *_: provider)
    assert authed.portal.call(media._find_ahead, state, first, "admin", 0, "en") == []
    assert len(provider.downloads) == 1
    assert not (subfinder.folder(path) / "en.srt").exists()


def test_speech_yields_to_play_without_installing(authed, show, monkeypatch):
    import threading

    state, first, _, path = show
    probe(monkeypatch)
    srt = subfinder.folder(path) / "en.srt"
    subfinder._keep(srt, RAW, path.stat().st_size, EXACT)
    monkeypatch.setattr(subsync, "probe", lambda p: {"audio": [{"language": "eng"}]})
    started = threading.Event()
    resumed = threading.Event()
    stopped = []

    def speech(p, audio, stop):
        started.set()
        assert resumed.wait(3)
        stopped.append(stop())
        return subsync._bits(SPOKEN), 0

    monkeypatch.setattr(subsync, "speech", speech)
    status(authed, first)
    assert started.wait(3)
    authed.portal.call(health.notify_play)
    resumed.set()
    drain(authed, state)
    assert stopped == [True]
    assert srt.read_bytes() == RAW and subsync.record(srt) == EXACT
    assert status(authed, first)["subtitle_ready"] is False


def test_played_windows_share_a_single_limited_find(authed, show, monkeypatch):
    from app.routers import media

    state, first, _, _ = show
    calls = []

    async def missing(*args):
        calls.append(args)
        await asyncio.sleep(0)
        return []

    async def windows():
        for _ in range(2):
            for _window in range(20):
                media._schedule_find_ahead(state, first, "admin", 0, "en")
            await asyncio.gather(*list(media._ahead_tasks.values()))

    monkeypatch.setattr(media, "_find_ahead", missing)
    authed.portal.call(windows)
    assert len(calls) == 1


@pytest.mark.parametrize("change", ["recreate", "off", "play", "unchanged"])
def test_waiting_to_publish_rechecks_the_viewer_inside_lock(authed, show, monkeypatch, change):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from app.routers import media
    from tests.test_d29_subs_p0 import Provider

    state, first, second, path = show
    create(authed, "reader")

    def generation():
        with state.db.connect() as conn:
            return conn.execute("SELECT generation FROM users WHERE username='reader'").fetchone()[0]

    old = generation()
    provider = Provider()
    monkeypatch.setattr(subfinder, "provider_from", lambda *_: provider)
    waiting = threading.Event()
    keep = subfinder._keep

    def publish(*args, **kwargs):
        waiting.set()
        return keep(*args, **kwargs)

    monkeypatch.setattr(subfinder, "_keep", publish)
    with ThreadPoolExecutor(1) as workers:
        with subsync.publication:
            job = workers.submit(authed.portal.call, media._find_ahead, state, first, "reader", old, "en")
            assert waiting.wait(5)
            if change == "recreate":
                assert authed.delete("/api/admin/accounts/reader").status_code == 204
                create(authed, "reader")
                assert old != generation()
            elif change == "off":
                playback.keep_tracks(state.db, "reader", second, None, "off", owner=(False, old))
            elif change == "play":
                authed.portal.call(health.notify_play)
        assert job.result(5) == (["en"] if change == "unchanged" else [])
    drain(authed, state)
    assert len(provider.downloads) == 1
    assert bool(subfinder.fetched(path)) is (change == "unchanged")


def test_combined_successor_plays_without_provider_query(authed, show, monkeypatch):
    from app.routers import media
    from tests.test_d29_subs_p0 import Provider

    state, first, _, path = show
    combined = path.rename(path.with_name("Show.S01E02E03.mkv"))
    state.indexer.scan()
    provider = Provider()
    monkeypatch.setattr(subfinder, "provider_from", lambda *_: provider)
    monkeypatch.setattr(media, "FIND_AHEAD_LOOKS", 1)
    assert status(authed, first)["episode"] == 2
    assert authed.portal.call(media._find_ahead, state, first, "admin", 0, "en") == []
    assert not provider.searched and not subfinder.fetched(combined)


def test_progress_before_search_is_retryable(authed, show, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from app.routers import media
    from tests.test_d16_upnext import _watch
    from tests.test_d29_subs_p0 import Provider

    state, first, _, _ = show
    started, release = threading.Event(), threading.Event()
    read = health.add_subtitles

    def hold(*args):
        started.set()
        assert release.wait(5)
        return read(*args)

    provider = Provider()
    monkeypatch.setattr(subfinder, "provider_from", lambda *_: provider)
    monkeypatch.setattr(health, "add_subtitles", hold)
    with ThreadPoolExecutor(1) as workers:
        job = workers.submit(authed.portal.call, media._find_ahead, state, first, "admin", 0, "en")
        try:
            assert started.wait(5)
            _watch(authed, first, 180, 0)
        finally:
            release.set()
        assert job.result(5) == [] and not provider.searched
    assert authed.portal.call(media._find_ahead, state, first, "admin", 0, "en") == ["en"]
    assert len(provider.searched) == 1


@pytest.mark.parametrize("reason", ["retry-after", "language", "replacement"])
def test_search_retry_scope(authed, show, monkeypatch, reason):
    import time

    from app.routers import media
    from tests.test_d29_subs_p0 import Provider

    state, first, second, path = show
    now = time.time()
    provider = Provider(())
    monkeypatch.setattr(subfinder, "provider_from", lambda *_: provider)
    if reason == "retry-after":
        provider.error = subfinder.ProviderError(429, "retry", retry_after=120)

    def look(code="en"):
        return authed.portal.call(media._find_ahead, state, first, "admin", 0, code)

    assert look() == []
    assert look() == [] and len(provider.searched) == 1
    provider.error = None
    provider.languages = ("en", "es")
    if reason == "retry-after":
        assert 110 < subfinder.paused_for(state.db) <= 120
        assert not subfinder.searched_lately(state.db, second)
        monkeypatch.setattr(time, "time", lambda: now + 121)
    elif reason == "language":
        pick(state, second, {"id": "fes", "language": "es"})
    else:
        st = path.stat()
        path.unlink()
        path.write_bytes(b"b" * st.st_size)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    code = "es" if reason == "language" else "en"
    assert look(code) == [code]
    assert [q.languages for q in provider.searched] == [("en",), (code,)]


@pytest.fixture
def generated_series(authed, media_root, tmp_path, monkeypatch):
    import shutil
    import subprocess

    if not transcode.available():
        pytest.skip("real MKV fixture requires ffmpeg and ffprobe")
    first = media_root / "Show.S01E01.mkv"
    path = media_root / "Show.S01E02.mkv"
    captions = tmp_path / "captions.srt"
    captions.write_text("1\n00:00:00,000 --> 00:00:00,900\nHello\n")
    exe = shutil.which("ffmpeg")
    assert exe is not None
    subprocess.run([exe, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=128x96:d=1",  # noqa: S603
                    "-f", "lavfi", "-i", "anullsrc=d=1", "-i", str(captions), "-c:v", "libx264", "-threads", "1",
                    "-c:a", "aac", "-c:s", "srt", "-metadata:s:a:0", "language=jpn", "-metadata:s:s:0",
                    "language=spa", str(path)], check=True)
    first.write_bytes(path.read_bytes())
    state = authed.app.state.cs
    state.indexer.scan()
    with state.db.connect() as conn:
        ids = [conn.execute("SELECT id FROM media WHERE rel_path=?", (p.name,)).fetchone()[0] for p in (first, path)]
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 4)
    return state, *ids, path


def swap_language(path):
    st = path.stat()
    original = path.read_bytes()
    assert original.count(b"spa") == 1
    path.unlink()
    path.write_bytes(original.replace(b"spa", b"eng"))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


@pytest.mark.parametrize("cached", ["menu", "memory", "sqlite"])
def test_real_menu_and_warm_agree_after_replacement(authed, generated_series, cached):
    from app.routers import media

    state, first, second, path = generated_series
    url = f"/api/media/{second}/subtitles"
    if cached != "menu":
        assert authed.get(f"/api/media/{second}/playback-info").status_code == 200
    assert authed.get(url).json()[0]["language"] == "es"
    if cached != "menu":
        media._subtitle_tracks.clear()
    if cached == "sqlite":
        transcode._probe_cache.clear()
    swap_language(path)
    assert authed.get(url).json()[0]["language"] == "en"
    status(authed, first)
    drain(authed, state)
    after = status(authed, first)
    assert after["subtitle_ready"] is True and after["subtitle_language"] == "en"
    assert authed.get(url).json()[0]["language"] == "en"


def test_real_planner_cancels_blocked_warm_probe(authed, generated_series, monkeypatch):
    import threading
    import time

    state, first, second, _ = generated_series
    started, stopped = threading.Event(), threading.Event()

    async def blocked(path):
        started.set()
        try:
            await asyncio.sleep(8)
        finally:
            stopped.set()

    monkeypatch.setattr(subtitle_warm, "_probe", blocked)
    status(authed, first)
    assert started.wait(3)
    before = time.monotonic()
    response = authed.get(f"/api/media/{second}/playback-info?play=true")
    assert time.monotonic() - before < 5 and stopped.wait(1)
    assert response.status_code == 200 and response.json()["mode"] != "unreadable"
    drain(authed, state)


def test_late_menu_probe_never_seeds_replacement(authed, show, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from app.routers import media

    state, _, second, path = show
    url = f"/api/media/{second}/subtitles"
    before = subsync.identity(path)
    started, release = threading.Event(), threading.Event()
    stamp = path.stat()
    # Simulate both variants of a legacy playback plan without stream summaries.
    for key in transcode._stored_keys(path, (stamp.st_size, stamp.st_mtime), "video/x-matroska"):
        transcode._store_plan(state.db, key, {"mode": "direct"})

    def headers(p):
        if subsync.identity(p) == before:
            started.set()
            assert release.wait(5)
            return {"streams": [embedded("spa")]}
        return {"streams": [embedded()]}

    monkeypatch.setattr(transcode, "_run_ffprobe", headers)
    with ThreadPoolExecutor(1) as workers:
        job = workers.submit(authed.get, url)
        try:
            assert started.wait(5)
            path.unlink()
            path.write_bytes(b"b" * stamp.st_size)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        finally:
            release.set()
        response = job.result(5)
    assert response.status_code == 200 and response.json()[0]["language"] == "en"
    assert authed.get(url).json()[0]["language"] == "en"
    media._subtitle_tracks.clear()
    transcode._probe_cache.clear()
    assert authed.get(url).json()[0]["language"] == "en"


@pytest.mark.parametrize("pressure", ["gate", "wait", "race"])
def test_pressure_before_ready_ahead_exists(authed, show, monkeypatch, pressure):
    import time
    from types import SimpleNamespace

    state, first, _, _ = show
    monkeypatch.delattr(state, "_ready_ahead", raising=False)
    if pressure == "gate":
        from app import partial

        partial.gate_for(state)._reading["file"] = 1
    elif pressure == "wait":
        state._play_waits = {"admin": {"hash": time.monotonic() + 30}}
    else:
        state._races = {"test": SimpleNamespace(ended=False)}
    assert subtitle_warm._busy(state)
    assert state._ready_ahead._playback_active()


def test_attachment_is_per_app_and_missing_work_is_neutral(authed, show, monkeypatch):
    from types import SimpleNamespace

    from app import subtitle_recheck
    from app.routers import media

    state, first, second, path = show
    calls = probe(monkeypatch, captions=[embedded()])
    other = SimpleNamespace()
    worker = subtitle_recheck.attach(health.HealthMonitor(other)).captions
    worker.foreground()
    assert subtitle_warm.queue(other).quiet_until > 0
    assert subtitle_warm.queue(state).quiet_until == 0
    status(authed, first)
    drain(authed, state)
    assert calls == [path] and status(authed, first)["subtitle_ready"] is True
    monkeypatch.setattr(health.service(state), "captions", None)
    assert status(authed, first)["subtitle_ready"] is False

    async def plan(**kwargs):
        return {"mode": "direct", "id": kwargs["media_id"]}

    monkeypatch.setattr(media, "_playback_info", plan)
    assert authed.get(f"/api/media/{second}/playback-info?play=true").json() == {"mode": "direct", "id": second}
    assert calls == [path]


def test_shutdown_reaps_active_probe_and_late_offer(authed, show, monkeypatch):
    import sys

    from app.routers import media

    state, first, second, _ = show
    spawned = []
    spawn = asyncio.create_subprocess_exec

    async def scenario():
        running = asyncio.Event()

        async def blocked(*args, **kwargs):
            proc = await spawn(sys.executable, "-c", "import time; time.sleep(30)", **kwargs)
            spawned.append(proc)
            running.set()
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", blocked)
        worker = health.service(state).captions
        worker.offer(second, "admin")
        await asyncio.wait_for(running.wait(), 3)

        async def late():
            await asyncio.sleep(0)
            worker.offer(first, "admin")
            assert first in subtitle_warm.queue(state).pending

        producer = asyncio.create_task(late())
        media._background.add(producer)
        producer.add_done_callback(media._finish)
        await asyncio.wait_for(media.drain_background(), 3)
        producer.result()
        assert not subtitle_warm.queue(state).pending
        assert spawned and all(proc.returncode is not None for proc in spawned)

    authed.portal.call(scenario)
