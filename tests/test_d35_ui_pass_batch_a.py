"""UI Pass Batch A (2026-12-07): backend truth tests for bugs 7 and 9.

- Bug 7 (subtitle truth): GET /api/media/{id}/health reconciles stored subtitle facts against the player's
  live track list (GET /api/media/{id}/subtitles), so the title sheet never promises "English subtitles"
  when playback only offers a forced track in another language (e.g. Portuguese (Forced)).
- Bug 9a (trickplay 404 noise): GET /api/media/{id}/playback-info reports ``trickplay: false`` when scrub
  thumbnails are disabled so players skip requesting /trickplay.json.
- Bug 9b (metahub 404 poster noise): HTTP 404/410 from artwork hosts is marked ``missing`` and recorded in
  Tints so dead catalog poster URLs are omitted (``poster: None``) rather than repeatedly 404ing in browsers.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import arttint, artwork, entertainment, health, transcode
from app.routers import media


def test_bug7_media_health_reconciles_stale_subtitles_against_live_tracks(
    authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stale media_health claiming English subtitles must be reconciled against live tracks (Portuguese Forced only)."""
    state = authed.app.state.cs  # type: ignore[attr-defined]
    video = media_root / "Drive.2011.mkv"
    video.write_bytes(b"\1" * 200_000)
    state.indexer.scan()
    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE rel_path = 'Drive.2011.mkv'").fetchone()
    mid = int(row["id"])
    # Seed stale media_health claiming English subtitles exist (e.g. fetched sub removed or copied DB).
    health.store(
        state.db, mid, "Drive.2011.mkv", row["size"], row["mtime"],
        {
            "status": "ok",
            "issues": [],
            "checked_at": time.time(),
            "version": health.VERSION,
            "subtitles": {"languages": ["en"], "forced": [], "unknown": 0, "pictures": 0},
        },
    )
    # The actual file only has a forced Portuguese embedded track (no English).
    pt_forced = [{
        "codec_type": "subtitle",
        "codec_name": "subrip",
        "disposition": {"forced": 1, "default": 0},
        "tags": {"language": "por", "title": "GuiVGA"},
    }]
    monkeypatch.setattr(transcode, "subtitle_streams", lambda *_a, **_kw: pt_forced)
    monkeypatch.setattr(transcode, "cached_subtitle_streams", lambda *_a, **_kw: pt_forced)
    media._subtitle_tracks.clear()

    player_tracks = authed.get(f"/api/media/{mid}/subtitles").json()
    assert [t["language"] for t in player_tracks if not t.get("action") and not t.get("unavailable")] == ["pt"]

    health_resp = authed.get(f"/api/media/{mid}/health")
    assert health_resp.status_code == 200
    subs = health_resp.json()["subtitles"]
    assert subs["languages"] == [], f"title sheet lied about English subtitles: {subs}"
    assert subs["forced"] == ["pt"]

    # Stored row in SQLite is updated so Library health agrees too.
    stored = health.stored(state.db, mid)
    assert stored["subtitles"]["languages"] == []
    assert stored["subtitles"]["forced"] == ["pt"]


def test_bug7_media_health_reports_english_when_sidecar_exists(
    authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guard: when a real English sidecar exists, /health and /subtitles both report English."""
    state = authed.app.state.cs  # type: ignore[attr-defined]
    video = media_root / "Drive.2011.mkv"
    video.write_bytes(b"\1" * 200_000)
    (media_root / "Drive.2011.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    state.indexer.scan()
    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE rel_path = 'Drive.2011.mkv'").fetchone()
    mid = int(row["id"])
    health.store(
        state.db, mid, "Drive.2011.mkv", row["size"], row["mtime"],
        {
            "status": "ok",
            "issues": [],
            "checked_at": time.time(),
            "version": health.VERSION,
            "subtitles": {"languages": [], "forced": [], "unknown": 0, "pictures": 0},
        },
    )
    monkeypatch.setattr(transcode, "subtitle_streams", lambda *_a, **_kw: [])
    monkeypatch.setattr(transcode, "cached_subtitle_streams", lambda *_a, **_kw: [])
    media._subtitle_tracks.clear()

    subs = authed.get(f"/api/media/{mid}/health").json()["subtitles"]
    assert subs["languages"] == ["en"]


def test_bug9a_playback_info_reports_trickplay_flag(
    settings: Any, make_client: Any, media_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """playback-info advertises trickplay=False when scrub thumbnails are disabled, True when enabled."""
    video = media_root / "Film.2024.mp4"
    video.write_bytes(b"\0" * 64_000)
    fake_info = {
        "mode": "direct",
        "reason": "",
        "duration": 120.0,
        "audio": [],
        "video": {"codec": "h264", "width": 1920, "height": 1080},
    }

    async def fake_probe(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return dict(fake_info)

    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "probe", fake_probe)

    from tests.conftest import login

    for enabled in (False, True):
        c = make_client(settings.model_copy(update={"trickplay_enabled": enabled}))
        login(c)
        c.app.state.cs.indexer.scan()
        with c.app.state.cs.db.connect() as conn:
            mid = int(conn.execute("SELECT id FROM media WHERE rel_path = 'Film.2024.mp4'").fetchone()["id"])
        res = c.get(f"/api/media/{mid}/playback-info")
        assert res.status_code == 200
        assert res.json().get("trickplay") is enabled


def test_bug9b_missing_metahub_poster_marked_and_omitted_from_titles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """404 from live.metahub.space is recorded as missing in Tints and omitted when serializing Title."""
    url = "https://images.metahub.space/poster/small/tt0108754/img"
    live = "https://live.metahub.space/poster/small/tt0108754/img"

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == url:
            return httpx.Response(307, headers={"location": live})
        return httpx.Response(404)

    cache = artwork.ArtCache(httpx.AsyncClient(transport=httpx.MockTransport(handler)), tmp_path / "art")
    tints = arttint.Tints(tmp_path / "tints.json")
    asyncio.run(tints.make(cache, url))
    asyncio.run(cache.http.aclose())

    assert tints.is_missing(url) is True
    assert tints.lookup(url) == ""
    assert not tints._want

    # Persists across save/load.
    tints.save()
    reloaded = arttint.Tints(tmp_path / "tints.json")
    reloaded.load()
    assert reloaded.is_missing(url) is True

    monkeypatch.setattr(entertainment, "poster_missing", reloaded.is_missing)
    title = entertainment.Title(id="tt0108754", kind="movie", title="Dead Poster Film", poster=url)
    assert title.model_dump()["poster"] is None
    assert title.model_dump(context={"raw_poster": True})["poster"] == url
    # artwork() stays a pure SSRF allowlist validator (never flips to None on missing posters).
    assert entertainment.artwork(url) == url
    assert artwork.allowed(url) is True


def test_bug9b_art_proxy_and_watchlist_preserve_ssrf_and_poster_after_missing(
    authed: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PT-88 & persistence guard: marking a poster missing never turns /art into 400 and never strips
    user_watchlist.payload in SQLite, while API responses still omit the missing poster."""
    state = authed.app.state.cs  # type: ignore[attr-defined]
    url = "https://images.metahub.space/poster/small/tt0108754/img"
    tints = arttint.of(state)
    tints._by[artwork.canonical(url)] = f"{arttint.MISSING_PREFIX}{int(time.time() + arttint.MISSING_TTL)}"

    # /api/entertainment/art must never turn 400 "Not a catalog image" (PT-88 oracle); day 38: an upstream that has
    # no picture is a 404 (the page's placeholder), never a redirect to it.
    async def fail_get(*_a: Any, **_kw: Any) -> Path:
        raise artwork.ArtUnavailable("404 upstream", missing=True)

    monkeypatch.setattr(artwork.cache(state), "get", fail_get)
    art_res = authed.get("/api/entertainment/art", params={"u": url, "w": 300}, follow_redirects=False)
    assert art_res.status_code == 404 and "location" not in art_res.headers, f"got {art_res.status_code}"

    # Saving to watchlist preserves the original poster URL in SQLite while GET /watchlist omits it.
    fake_title = entertainment.Title(id="tt0108754", kind="movie", title="Dead Poster Film", poster=url)

    async def fake_detail(*_a: Any, **_kw: Any) -> entertainment.Title:
        return fake_title

    monkeypatch.setattr(state.entertainment, "detail", fake_detail)
    csrf = authed.get("/api/auth/session").json()["csrf_token"]
    put_res = authed.put("/api/entertainment/watchlist/movie/tt0108754", headers={"X-CSRF-Token": csrf})
    assert put_res.status_code == 204
    with state.db.connect() as conn:
        raw_payload = json.loads(
            conn.execute("SELECT payload FROM user_watchlist WHERE title_id = 'tt0108754'").fetchone()["payload"],
        )
    assert raw_payload["poster"] == url, "user_watchlist.payload must preserve the raw poster URL"
    wl = authed.get("/api/entertainment/watchlist").json()
    assert wl[0]["poster"] is None


def test_bug9b_missing_ttl_expiry_and_admin_clear(
    authed: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MISSING markers expire after MISSING_TTL and are cleared immediately when admin clicks 'Show the poster again'."""
    url = "https://images.metahub.space/poster/small/tt0108754/img"
    now = time.time()
    tints = arttint.Tints(tmp_path / "tints.json")
    tints._by[artwork.canonical(url)] = f"{arttint.MISSING_PREFIX}{int(now + 60)}"
    tints.save()
    assert tints.is_missing(url) is True

    # Past TTL: is_missing returns False, lookup re-queues, and reload skips expired marker.
    monkeypatch.setattr(arttint.time, "time", lambda: now + 120)
    assert tints.is_missing(url) is False
    reloaded = arttint.Tints(tmp_path / "tints.json")
    reloaded.load()
    assert reloaded.is_missing(url) is False
    assert reloaded.lookup(url) == ""
    assert artwork.canonical(url) in reloaded._want

    # Admin clicking "Show the poster again" (poster=False) clears active MISSING markers immediately,
    # even when _details, _browsed, and _members[...].details are all populated (round 3 regression guard).
    assert arttint._missing_until("none:inf") is None
    assert arttint._missing_until("none:nan") is None
    monkeypatch.setattr(arttint.time, "time", lambda: now)
    state = authed.app.state.cs  # type: ignore[attr-defined]
    path = "/meta/movie/tt0108754.json"
    tmdb_detail = "https://image.tmdb.org/t/p/w500/detail.jpg"
    tmdb_browsed = "https://image.tmdb.org/t/p/w500/browsed.jpg"
    tmdb_member = "https://image.tmdb.org/t/p/w500/member.jpg"
    t_detail = entertainment.Title(id="tt0108754", kind="movie", title="Dead Poster Film", poster=tmdb_detail)
    t_browsed = entertainment.Title(id="tt0108754", kind="movie", title="Dead Poster Film", poster=tmdb_browsed)
    t_member = entertainment.Title(id="tt0108754", kind="movie", title="Dead Poster Film", poster=tmdb_member)
    state.entertainment._details[path] = (now, t_detail)
    state.entertainment._browsed[path] = t_browsed
    member = entertainment.Member()
    member.remember(path, ("member:alice:" + path, now, t_member))
    state.entertainment._members["alice"] = member

    app_tints = arttint.of(state)
    for u in (url, tmdb_detail, tmdb_browsed, tmdb_member):
        app_tints._by[artwork.canonical(u)] = f"{arttint.MISSING_PREFIX}{int(now + arttint.MISSING_TTL)}"
        assert app_tints.is_missing(u) is True
    csrf = authed.get("/api/auth/session").json()["csrf_token"]
    res = authed.put("/api/entertainment/artwork/tt0108754", json={"poster": False}, headers={"X-CSRF-Token": csrf})
    assert res.status_code == 200
    for u in (url, tmdb_detail, tmdb_browsed, tmdb_member):
        assert app_tints.is_missing(u) is False, f"expected {u} MISSING marker cleared"


def test_bug9b_refresh_recommendations_scrubs_missing_posters(
    authed: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/entertainment/recommendations/refresh scrubs known-missing posters just like GET /recommendations."""
    from app import recommend

    state = authed.app.state.cs  # type: ignore[attr-defined]
    url = "https://images.metahub.space/poster/small/tt0108754/img"
    app_tints = arttint.of(state)
    app_tints._by[artwork.canonical(url)] = f"{arttint.MISSING_PREFIX}{int(time.time() + arttint.MISSING_TTL)}"

    async def fake_recs(*_a: Any, **_kw: Any) -> dict[str, Any]:
        card = {"id": "tt0108754", "kind": "movie", "title": "Dead Poster Film", "poster": url, "backdrop": None}
        return {"hero": dict(card), "for_you": [dict(card)], "explore": [], "because": None, "stale": False, "personalized": False}

    monkeypatch.setattr(recommend, "recommendations", fake_recs)
    csrf = authed.get("/api/auth/session").json()["csrf_token"]
    res = authed.post("/api/entertainment/recommendations/refresh", headers={"X-CSRF-Token": csrf})
    assert res.status_code == 200
    body = res.json()
    assert body["hero"]["poster"] is None
    assert body["for_you"][0]["poster"] is None


def test_bug7_transient_ffprobe_failure_does_not_wipe_health_subtitles(
    authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transient ffprobe failure must NOT wipe stored media_health.subtitles, and i-find is not a picture track."""
    # Guard: synthetic "i-find" entry never counts as a picture track; real "i2" does.
    facts = health.facts_from_tracks([
        {"id": "i-find", "language": "", "forced": False, "unavailable": "Library health looks for them every day"},
        {"id": "i2", "language": "", "forced": False, "unavailable": "PGS picture track"},
    ])
    assert facts["pictures"] == 1

    state = authed.app.state.cs  # type: ignore[attr-defined]
    video = media_root / "Drive.2011.mkv"
    video.write_bytes(b"\1" * 200_000)
    state.indexer.scan()
    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE rel_path = 'Drive.2011.mkv'").fetchone()
    mid = int(row["id"])
    health.store(
        state.db, mid, "Drive.2011.mkv", row["size"], row["mtime"],
        {
            "status": "ok",
            "issues": [],
            "checked_at": time.time(),
            "version": health.VERSION,
            "subtitles": {"languages": ["en"], "forced": [], "unknown": 0, "pictures": 0},
        },
    )
    monkeypatch.setattr(transcode, "subtitle_streams", lambda *_a, **_kw: None)
    monkeypatch.setattr(transcode, "cached_subtitle_streams", lambda *_a, **_kw: None)

    def fail_probe(_path: Path) -> dict[str, Any]:
        raise transcode.TranscodeUnavailable("transient disk stall")

    monkeypatch.setattr(transcode, "_run_ffprobe", fail_probe)
    media._subtitle_tracks.clear()

    resp = authed.get(f"/api/media/{mid}/health")
    assert resp.status_code == 200
    assert resp.json()["subtitles"]["languages"] == ["en"]
    assert health.stored(state.db, mid)["subtitles"]["languages"] == ["en"]
    # Incomplete probe result must not poison _subtitle_tracks cache.
    assert not media._subtitle_tracks


def test_bug7_update_subtitles_busy_db_and_stale_stamp_guard(
    authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """update_subtitles must reject stale (rel_path, size, mtime) stamps and never 500 when SQLite is busy."""
    state = authed.app.state.cs  # type: ignore[attr-defined]
    video = media_root / "Drive.2011.mkv"
    video.write_bytes(b"\1" * 200_000)
    state.indexer.scan()
    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE rel_path = 'Drive.2011.mkv'").fetchone()
    mid = int(row["id"])
    health.store(
        state.db, mid, "Drive.2011.mkv", row["size"], row["mtime"],
        {
            "status": "ok",
            "issues": [],
            "checked_at": time.time(),
            "version": health.VERSION,
            "subtitles": {"languages": ["en"], "forced": [], "unknown": 0, "pictures": 0},
        },
    )
    # 1. Stale stamp guard: mismatched size/mtime refuses to overwrite newer health row.
    wrote = health.update_subtitles(
        state.db, mid, {"languages": [], "forced": [], "unknown": 0, "pictures": 0},
        stamp=("Drive.2011.mkv", int(row["size"]) - 1, float(row["mtime"])),
    )
    assert wrote is False
    assert health.stored(state.db, mid)["subtitles"]["languages"] == ["en"]

    # 2. Busy DB guard: locked database must not raise 500 on GET /api/media/{id}/health.
    monkeypatch.setattr(transcode, "subtitle_streams", lambda *_a, **_kw: [])
    monkeypatch.setattr(transcode, "cached_subtitle_streams", lambda *_a, **_kw: [])
    media._subtitle_tracks.clear()
    locker = sqlite3.connect(state.db.path, isolation_level=None)
    try:
        locker.execute("BEGIN IMMEDIATE")
        resp = authed.get(f"/api/media/{mid}/health")
        direct = health.update_subtitles(
            state.db, mid, {"languages": [], "forced": [], "unknown": 0, "pictures": 0},
            stamp=("Drive.2011.mkv", int(row["size"]), float(row["mtime"])),
        )
    finally:
        locker.execute("ROLLBACK")
        locker.close()
    assert resp.status_code == 200
    assert resp.json()["subtitles"]["languages"] == []
    assert direct is False
    assert health.REPORT_WRITE_WAIT_MS == 250
