"""Day 29 subtitles P0 (docs/PLAY-NOW.md "Day 29: finding subtitles that work").

2026-12-02: a film with "no subtitles" (production media 78753). The file's only subtitles are a VobSub picture track,
and every OpenSubtitles search the app made failed: the query's parameters weren't in alphabetical order, and
OpenSubtitles answers that with a 301 to the sorted URL, which the client didn't follow (HTTPStatusError, 47 times in
production's log from 23:13). The fake below answers as OpenSubtitles does.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import health, subfinder, subtitles, transcode

VOBSUB = [{"index": 6, "codec_type": "subtitle", "codec_name": "dvd_subtitle", "tags": {"language": "eng"},
           "disposition": {"default": 0, "forced": 0}}]
SRT = b"1\n00:00:01,000 --> 00:00:04,000\nA found line.\n"


class FakeOpenSubtitles:
    """api.opensubtitles.com as seen on 2026-12-02 (~/.local/state/clearstream/subs-p0/probe.py): a query whose
    parameters aren't sorted gets a 301 to the sorted one; ``status`` answers every request instead when set."""

    def __init__(self, status: int | None = None, headers: dict[str, str] | None = None,
                 redirect_to: str | None = None) -> None:
        self.status, self.headers, self.redirect_to = status, headers or {}, redirect_to
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status is not None:
            return httpx.Response(self.status, headers=self.headers, text='{"message":"refused"}')
        if self.redirect_to and len(self.requests) == 1:
            return httpx.Response(301, headers={"location": self.redirect_to})
        keys = [k for k, _ in request.url.params.multi_items()]
        if request.url.path.endswith("/subtitles") and keys != sorted(keys):
            canonical = "&".join(f"{k}={v}" for k, v in sorted(request.url.params.multi_items()))
            return httpx.Response(301, headers={"location": f"/api/v1/subtitles?{canonical}"}, text="<html>301</html>")
        return httpx.Response(200, json={"data": [{"attributes": {
            "language": "en", "download_count": 9, "moviehash_match": False, "files": [{"file_id": 7}]}}]})


def _provider(fake: FakeOpenSubtitles) -> subfinder.OpenSubtitles:
    provider = subfinder.OpenSubtitles("the-key", "user", "pw")

    async def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(fake), follow_redirects=False)

    provider._client = client  # type: ignore[method-assign]
    return provider


WANTED = subfinder.Wanted("5f3c1a9e7b2d4c60", 5_800_000_000, "tt0017136", None, None, ("en",))


def test_a_search_asks_in_the_order_opensubtitles_wants() -> None:
    """Fail-before: the app sent moviehash, languages, imdb_id; the answer was a 301 and the search raised."""
    fake = FakeOpenSubtitles()
    found = asyncio.run(_provider(fake).search(WANTED))
    assert [f.ref for f in found] == ["7"]
    assert len(fake.requests) == 1, "no redirect: the query is already the canonical one"
    assert fake.requests[0].url.query.decode() == "imdb_id=17136&languages=en&moviehash=5f3c1a9e7b2d4c60"


def test_a_redirect_to_an_opensubtitles_host_is_followed_once_with_the_key() -> None:
    fake = FakeOpenSubtitles(redirect_to="https://vip-api.opensubtitles.com/api/v1/subtitles?imdb_id=1&languages=en")
    assert [f.ref for f in asyncio.run(_provider(fake).search(WANTED))] == ["7"]
    assert [r.url.host for r in fake.requests] == ["api.opensubtitles.com", "vip-api.opensubtitles.com"]
    assert fake.requests[1].headers["api-key"] == "the-key"


def test_a_redirect_elsewhere_is_refused_and_the_key_never_goes_there() -> None:
    """Guard: httpx's own redirect following would carry the Api-Key header to any host."""
    for target in ("https://opensubtitles.com.evil.example/x", "http://api.opensubtitles.com/api/v1/subtitles"):
        fake = FakeOpenSubtitles(redirect_to=target)
        with pytest.raises(subfinder.ProviderError) as refused:
            asyncio.run(_provider(fake).search(WANTED))
        assert refused.value.status == 301 and len(fake.requests) == 1


def test_a_refusal_carries_its_http_status_and_never_the_key() -> None:
    fake = FakeOpenSubtitles(status=429, headers={"retry-after": "30"})
    with pytest.raises(subfinder.ProviderError) as refused:
        asyncio.run(_provider(fake).search(WANTED))
    assert (refused.value.status, refused.value.retry_after) == (429, 30.0)
    assert "429" in str(refused.value) and "the-key" not in str(refused.value)


def test_a_download_refused_for_the_day_counts_today_s_downloads_used(authed: TestClient, tmp_path: Path) -> None:
    db = authed.app.state.cs.db  # type: ignore[attr-defined]

    class Spent:
        name = "fake"

        async def search(self, wanted: subfinder.Wanted) -> list[subfinder.Found]:
            return [subfinder.Found("en", "7", False)]

        async def download(self, found: subfinder.Found) -> bytes:
            raise subfinder.ProviderError(406, "allowed downloads reached")

    with pytest.raises(subfinder.OutOfDownloads):
        asyncio.run(subfinder.find(db, Spent(), tmp_path / "Film.mkv", WANTED))
    assert subfinder.remaining(db) == 0


# ----- the sweep (health.find_pass) and the administrator's press


class Provider:
    """A provider with the real signatures: finds ``languages``, or raises ``error`` on every search."""

    name = "fake"

    def __init__(self, languages: tuple[str, ...] = ("en",), error: Exception | None = None) -> None:
        self.languages, self.error = languages, error
        self.searched: list[subfinder.Wanted] = []
        self.downloads: list[subfinder.Found] = []

    async def search(self, wanted: subfinder.Wanted) -> list[subfinder.Found]:
        self.searched.append(wanted)
        if self.error:
            raise self.error
        return [subfinder.Found(code, f"{code}-1", False) for code in wanted.languages if code in self.languages]

    async def download(self, found: subfinder.Found) -> bytes:
        self.downloads.append(found)
        return SRT


def _films(authed: TestClient, media_root: Path, names: dict[str, int], monkeypatch: pytest.MonkeyPatch,
           provider: Any) -> tuple[Any, dict[str, int]]:
    """Films with no text subtitles (``names``: file -> picture tracks), checked, and ``provider`` set up."""
    state = authed.app.state.cs  # type: ignore[attr-defined]
    for name in names:
        (media_root / name).write_bytes(b"\1" * 200_000)
    state.indexer.scan()
    ids = {}
    with state.db.connect() as conn:
        for name, pictures in names.items():
            row = conn.execute("SELECT * FROM media WHERE rel_path = ?", (name,)).fetchone()
            ids[name] = int(row["id"])
            health.store(state.db, row["id"], name, row["size"], row["mtime"],
                         {"status": "ok", "issues": [], "checked_at": time.time(), "version": health.VERSION,
                          "subtitles": {"languages": [], "forced": [], "unknown": 0, "pictures": pictures}})
    pictures_of = {(media_root / n).name: p for n, p in names.items()}
    monkeypatch.setattr(health, "_subtitle_streams", lambda path: VOBSUB * pictures_of.get(path.name, 0))
    monkeypatch.setattr(subfinder, "provider_from", lambda *a, **k: provider)
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0.0)
    return state, ids


def test_the_sweep_searches_a_file_once_a_day_even_across_a_restart(authed: TestClient, media_root: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: the 'looked for lately' memory was the monitor's own, so the 23:11 restart searched all 47 again."""
    fake = Provider(languages=())
    state, _ids = _films(authed, media_root, {"A.mkv": 0, "B.mkv": 0}, monkeypatch, fake)
    asyncio.run(health.HealthMonitor(state).find_pass())
    assert len(fake.searched) == 2
    asyncio.run(health.HealthMonitor(state).find_pass())  # a new monitor: the app restarted
    assert len(fake.searched) == 2, "searched again within subfinder.SEARCH_AGAIN"
    later = time.time() + subfinder.SEARCH_AGAIN + 1
    monkeypatch.setattr(subfinder.time, "time", lambda: later)
    asyncio.run(health.HealthMonitor(state).find_pass())
    assert len(fake.searched) == 4, "and again once the day is over"


def test_a_429_stops_the_sweep_for_the_provider_s_time_and_logs_the_status(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    fake = Provider(error=subfinder.ProviderError(429, "slow down", retry_after=120.0))
    state, _ids = _films(authed, media_root, {"A.mkv": 0, "B.mkv": 0, "C.mkv": 0}, monkeypatch, fake)
    with caplog.at_level(logging.INFO, logger="clearstream.health"):
        asyncio.run(health.HealthMonitor(state).find_pass())
    assert len(fake.searched) == 1, "the 429 stops the pass, not just that file"
    failed = [r for r in caplog.records if r.getMessage() == "subtitle search failed"]
    assert failed and failed[0].status == 429  # type: ignore[attr-defined]
    assert 100 < subfinder.paused_for(state.db) <= 120
    asyncio.run(health.HealthMonitor(state).find_pass())  # a restart doesn't end the pause
    assert len(fake.searched) == 1


def test_a_429_s_wait_is_capped_at_a_day_whatever_the_header_says(authed: TestClient) -> None:
    """Round 2 (desk): a reset time (unix seconds) read as a Retry-After paused the sweep for decades, across restarts."""
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    day = 24 * 3600.0
    assert subfinder.pause(db, subfinder.ProviderError(429, "", retry_after=1_796_256_000.0)) == day
    assert day - 5 < subfinder.paused_for(db) <= day


def test_a_file_the_provider_refused_is_not_counted_as_searched(authed: TestClient, media_root: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """Round 2 (desk): a 429 is about the provider, not the file: once the pause ends, the file is asked first, not
    a day later."""
    fake = Provider(error=subfinder.ProviderError(429, "slow down", retry_after=120.0))
    state, ids = _films(authed, media_root, {"A.mkv": 1, "B.mkv": 0}, monkeypatch, fake)
    asyncio.run(health.HealthMonitor(state).find_pass())
    assert not subfinder.searched_lately(state.db, ids["A.mkv"])
    fake.error = None
    later = time.time() + 121
    monkeypatch.setattr(subfinder.time, "time", lambda: later)
    asyncio.run(health.HealthMonitor(state).find_pass())
    assert [w.size for w in fake.searched] == [200_000] * 3 and len(fake.downloads) == 2, "A again, then B"
    assert subfinder.searched_lately(state.db, ids["A.mkv"], later)


def test_the_sweep_leaves_downloads_for_the_administrator_s_press(authed: TestClient, media_root: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: the sweep could spend all 20 of today's downloads, and a press then had none."""
    fake = Provider()
    state, ids = _films(authed, media_root, {"A.mkv": 0}, monkeypatch, fake)
    for _ in range(subfinder.DAILY_DOWNLOADS - subfinder.PRESS_RESERVE):
        subfinder._spend(state.db)
    asyncio.run(health.HealthMonitor(state).find_pass())
    assert fake.downloads == [] and subfinder.remaining(state.db) == subfinder.PRESS_RESERVE
    answer = authed.post(f"/api/media/{ids['A.mkv']}/subtitles/find")
    assert answer.status_code == 200 and answer.json() == {"found": ["en"]}


def test_files_with_only_picture_subtitles_are_searched_first(authed: TestClient, media_root: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: the sweep went by title, and a picture-only film could wait days behind the 20-a-day cap."""
    fake = Provider(languages=())
    state, _ids = _films(authed, media_root, {"A Film.mkv": 0, "Zed Film.mkv": 1}, monkeypatch, fake)
    seen: list[str] = []
    real = health.find_for

    async def spy(state: Any, media_id: int, provider: Any = None, reserve: int = 0, **kwargs: Any) -> list[str]:
        with state.db.connect() as conn:
            seen.append(conn.execute("SELECT rel_path FROM media WHERE id = ?", (media_id,)).fetchone()[0])
        return await real(state, media_id, provider, reserve, **kwargs)

    monkeypatch.setattr(health, "find_for", spy)
    asyncio.run(health.HealthMonitor(state).find_pass())
    assert seen == ["Zed Film.mkv", "A Film.mkv"]


def test_a_press_that_finds_nothing_says_so_and_why(authed: TestClient, media_root: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: 200 {"found": []}, which the page toasted as "None found yet." with no reason."""
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider(languages=()))
    answer = authed.post(f"/api/media/{ids['Film.mkv']}/subtitles/find")
    assert answer.status_code == 404
    assert answer.json()["detail"] == ("No English subtitles found for this file. Its own subtitles are pictures, "
                                       "which the players can’t show. Try again tomorrow.")


def test_a_press_while_the_service_refuses_says_it_is_busy(authed: TestClient, media_root: Path,
                                                           monkeypatch: pytest.MonkeyPatch,
                                                           caplog: pytest.LogCaptureFixture) -> None:
    fake = Provider(error=subfinder.ProviderError(429, "slow down"))
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, fake)
    with caplog.at_level(logging.INFO, logger="app.routers.health"):
        answer = authed.post(f"/api/media/{ids['Film.mkv']}/subtitles/find")
    # 4xx: the page's toast shows a 4xx answer's words and a 5xx's never (tests/d29_subs_web.cjs, same words)
    assert (answer.status_code, answer.json()["detail"]) == (409, "The subtitle service is busy. Try again in a few "
                                                                  "minutes.")
    assert [r.status for r in caplog.records if r.getMessage() == "subtitle search failed"] == [429]  # type: ignore[attr-defined]


def test_a_press_with_today_s_downloads_used_up_says_so_in_words_the_page_shows(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: 503, which the page's toast replaced with "The server had a problem. Try again."."""
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    for _ in range(subfinder.DAILY_DOWNLOADS):
        subfinder._spend(state.db)
    answer = authed.post(f"/api/media/{ids['Film.mkv']}/subtitles/find")
    assert (answer.status_code, answer.json()["detail"]) == (409, "Today’s subtitle downloads are used up. More "
                                                                  "tomorrow.")


def test_the_press_ignores_the_sweep_s_memory_and_pause(authed: TestClient, media_root: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard: the administrator's press always asks, even for a file the sweep searched or during its pause."""
    fake = Provider()
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, fake)
    subfinder.mark_searched(state.db, ids["Film.mkv"])
    subfinder.pause(state.db, subfinder.ProviderError(429, "", 600.0))
    assert authed.post(f"/api/media/{ids['Film.mkv']}/subtitles/find").json() == {"found": ["en"]}


def test_a_vobsub_only_film_gets_a_text_track_once_found(authed: TestClient, media_root: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """The reported case end to end on the server: the menu offers the picture track only as "can't be shown"; after
    the press, an English text track every player can show, served as WebVTT."""
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path, *a, **k: {"streams": VOBSUB})
    listed = authed.get(f"/api/media/{ids['Film.mkv']}/subtitles").json()
    before = [t for t in listed if not t.get("unavailable")]
    # day 30: the administrator's menu also offers finding them (tests/test_d30_subs_r3.py)
    assert [t["id"] for t in before] == ["find"]
    assert [t["label"] for t in listed if t.get("unavailable")] == [f"English – {subtitles.PICTURE_NOTE}"]
    assert authed.post(f"/api/media/{ids['Film.mkv']}/subtitles/find").json() == {"found": ["en"]}
    after = [t for t in authed.get(f"/api/media/{ids['Film.mkv']}/subtitles").json() if not t.get("unavailable")]
    # A successful Find makes it playable immediately, before any speech check.
    # #50: "Try another subtitle" (an action) is left out here; tests/test_d43_another_subtitle.py covers it
    assert [(t["id"], t["language"], t["label"], t["timing_unverified"]) for t in after if not t.get("action")] == [
        ("fen", "en", f"English ({subtitles.OUT_OF_SYNC})", True)
    ]
    facts = json.loads(state.db.get_setting(subfinder.DAY_KEY) or "{}")
    assert facts.get("used") == 1
