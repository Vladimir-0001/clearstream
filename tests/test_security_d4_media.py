"""Day 4, security team: pentest PT-13 (docs/SECURITY.md "Day 4: PT-13").

Every per-id media route (``/api/media/{id}/…``, the resume-point save) answered for any file: a member could read
the release path of, follow the progress of, and stream another account's download in progress, which their media
list and availability hide. Now a member reaches a file still downloading only when they added or joined that
download, when their own availability answer handed them its id (Play on a title someone else is fetching streams
that download without joining it), or when they have a resume point on it. Anything else is the same 404 as an id
that names nothing. Finished library files and the administrator are unchanged; a member reads the catalog name, not
the release path, in ``GET /api/media/{id}``.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import pytest

from app import partial
from app.routers import media
from tests.test_accounts import create, member
from tests.test_watch_member_view import AVAILABILITY, RELEASE, THEIRS, _put, family  # noqa: F401 - fixture

FILE = f"{RELEASE}/{RELEASE}.mkv"
SITA = "Films/Sita Sings the Blues/Sita.Sings.the.Blues.mp4"
MISSING = 999_999


def _ids(client) -> dict[str, int]:
    state = client.app.state.cs
    with state.db.connect() as conn:
        return {r["rel_path"]: int(r["id"]) for r in conn.execute("SELECT id, rel_path FROM media")}


@pytest.fixture
def theirs(authed, family, media_root, fake_qbit) -> int:  # noqa: F811
    """The administrator's Inception download, 40 % in, with its file already in the library (as in the pentest:
    sbx-friend's Matrix copy, media 78540)."""
    folder = media_root / RELEASE
    folder.mkdir()
    (folder / f"{RELEASE}.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + bytes(range(256)) * 64)
    authed.app.state.cs.indexer.scan()
    return _ids(authed)[FILE]


def _fresh(client) -> None:
    client.app.state.cs.qbit._read_cache.clear()  # its one-second read cache


# What PT-13 asked, route by route (GET unless marked).
ROUTES = ["", "/display", "/playback-info", "/subtitles", "/subtitles/e0.vtt", "/transcode?start=0", "/hls",
          "/hls?native_vod=true", "/stream", "/poster", "/thumbnail", "/preview", "/credits", "/intro", "/trickplay.json",
          "/trickplay/k/0.jpg", "/health"]
POSTS = ["/warm", "/health/check"]


def _all(client, media_id: int) -> dict[str, tuple[int, object]]:
    seen = {path: client.get(f"/api/media/{media_id}{path}") for path in ROUTES}
    seen |= {f"POST {p}": client.post(f"/api/media/{media_id}{p}") for p in POSTS}
    seen["POST /diagnostic"] = client.post(f"/api/media/{media_id}/diagnostic", json={"event": "start"})
    seen["PUT playback"] = client.put(f"/api/playback/{media_id}", json={"position": 30, "duration": 100})

    def said(r: httpx.Response) -> object:  # the request id differs on every answer: compare the detail
        body = r.json() if r.headers.get("content-type") == "application/json" else r.content
        return body.get("detail") if isinstance(body, dict) else body

    return {k: (r.status_code, said(r)) for k, r in seen.items()}


def test_a_member_gets_the_same_404_as_no_file_for_someone_elses_download_in_progress(authed, family,  # noqa: F811
                                                                                      theirs) -> None:
    missing = _all(family, MISSING)
    hidden = _all(family, theirs)
    assert {k: v[0] for k, v in hidden.items()} == dict.fromkeys(hidden, 404)
    assert hidden == missing, "an id still downloading reads exactly like one that names nothing"
    assert all(detail == "Media not found" for _, detail in hidden.values()), "JSON, not a byte of the file"
    with authed.app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_playback").fetchone()[0] == 0, "no resume point was written"
    # The administrator is unchanged: the real path, and the file.
    got = authed.get(f"/api/media/{theirs}")
    assert got.status_code == 200 and got.json()["rel_path"] == FILE
    assert authed.get(f"/api/media/{theirs}/stream", headers={"range": "bytes=0-3"}).content == b"\x1a\x45\xdf\xa3"


def test_a_finished_library_file_is_unchanged_but_named_by_the_catalog(authed, family, theirs, fake_qbit) -> None:  # noqa: F811
    sita = _ids(authed)[SITA]
    assert family.get(f"/api/media/{sita}/stream", headers={"range": "bytes=0-3"}).status_code == 206
    assert family.put(f"/api/playback/{sita}", json={"position": 30, "duration": 100}).status_code == 204
    item = family.get(f"/api/media/{sita}").json()
    assert "Sita.Sings" not in item["rel_path"] and item["rel_path"] == item["title"]
    assert item["id"] == sita and item["mime"] == "video/mp4"  # what the clients read is still there
    assert authed.get(f"/api/media/{sita}").json()["rel_path"] == SITA  # the administrator: as before
    # The download, once finished, is a library file like any other.
    fake_qbit.torrents[THEIRS].update(progress=1.0, state="uploading")
    _fresh(authed)
    assert family.get(f"/api/media/{theirs}/stream", headers={"range": "bytes=0-3"}).status_code == 206
    item = family.get(f"/api/media/{theirs}").json()
    assert RELEASE not in repr(item) and "x264" not in repr(item)


def _stream(state: Any, media_id: int) -> Any:
    async def option(_state: Any, torrent: dict[str, Any], username: str, *, film: bool = True,
                     focus: bool = False) -> dict[str, Any]:
        with state.db.connect() as conn:
            row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
        return {"media": media._item(row).model_dump(), "position": 0, "duration": 0, "ready": True,
                "fraction": 0.05, "need_bytes": 1}
    return option


def test_play_on_a_title_someone_else_is_fetching_still_streams_it(authed, family, theirs,  # noqa: F811
                                                                   monkeypatch) -> None:
    """app.js pressPlay: a ready download already there is watched at once (``watch(dl)``), without an add; one
    still coming is waited on through availability. Either way the player opens the id the answer handed."""
    state = authed.app.state.cs
    monkeypatch.setattr(partial, "stream_option", _stream(state, theirs))
    create(authed, "sister")
    sister = member(authed, "sister")
    answer = family.get(AVAILABILITY)
    [row] = answer.json()["downloads"]
    assert row["stream"]["media"]["id"] == theirs and RELEASE not in answer.text  # Play's id, no release name
    assert family.get(f"/api/media/{theirs}/stream", headers={"range": "bytes=0-3"}).content == b"\x1a\x45\xdf\xa3"
    assert family.get(f"/api/media/{theirs}/playback-info").status_code == 200
    assert family.get(f"/api/media/{theirs}/display").status_code == 200
    assert family.put(f"/api/playback/{theirs}", json={"position": 30, "duration": 100}).status_code == 204
    item = family.get(f"/api/media/{theirs}").json()
    assert item["id"] == theirs and RELEASE not in repr(item), "the catalog name, never the release path"
    saved = family.head(f"/api/media/{theirs}/stream?download=1").headers["content-disposition"]
    assert saved.startswith("attachment;") and RELEASE not in saved and saved.endswith(".mkv")  # "Download file"
    assert RELEASE in authed.head(f"/api/media/{theirs}/stream?download=1").headers["content-disposition"]
    # Handed to member B, not to member S, who asked about nothing.
    assert sister.get(f"/api/media/{theirs}/stream").status_code == 404


def test_a_handed_id_lapses_but_a_resume_point_or_a_join_keeps_it_open(authed, family, theirs,  # noqa: F811
                                                                      monkeypatch) -> None:
    state = authed.app.state.cs
    monkeypatch.setattr(partial, "stream_option", _stream(state, theirs))
    family.get(AVAILABILITY)
    assert family.get(f"/api/media/{theirs}/display").status_code == 200
    state._handed_media["rowan"][theirs] = time.monotonic() - 1  # HANDED_SECONDS after its last use
    assert family.get(f"/api/media/{theirs}/display").status_code == 404
    # Continue watching: the resume point Play saved keeps the file open to its account.
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('rowan', ?, 300, 6000, ?)", (theirs, time.time()))
    assert family.get(f"/api/media/{theirs}/display").status_code == 200
    with state.db.connect() as conn:
        conn.execute("DELETE FROM user_playback")
    assert family.get(f"/api/media/{theirs}/display").status_code == 404
    # A Get & play add of the same release joins it (took_part): open for as long as it downloads.
    with state.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'joined', 'x', ?, 'Film', 'rowan')", (time.time(), THEIRS.upper()))
    assert family.get(f"/api/media/{theirs}/display").status_code == 200


def test_a_members_own_download_and_a_finished_episode_of_a_pack_stay_open(authed, family, media_root,  # noqa: F811
                                                                           fake_qbit, monkeypatch) -> None:
    mine, pack = "c" * 40, "Show.S01.1080p.WEB-DL-GRP"
    magnet = f"magnet:?xt=urn:btih:{mine}&dn=Mine.2020.1080p"
    assert family.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    for name, files in (("Mine.2020.1080p", ["Mine.2020.1080p.mkv"]), (pack, ["Show.S01E01.mkv", "Show.S01E02.mkv"])):
        (media_root / name).mkdir()
        for f in files:
            (media_root / name / f).write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 512)
    _put(fake_qbit, mine, "Mine.2020.1080p")
    _put(fake_qbit, "e" * 40, pack)  # the administrator's season pack: episode 1 done, episode 2 coming
    authed.app.state.cs.indexer.scan()
    ids = _ids(authed)

    async def files(info_hash: str) -> list[dict[str, Any]]:  # each download's own (day 18, PT-60: membership reads them)
        if info_hash == mine:
            return [{"name": "Mine.2020.1080p/Mine.2020.1080p.mkv", "progress": 0.4}]
        return [{"name": f"{pack}/Show.S01E01.mkv", "progress": 1.0}, {"name": f"{pack}/Show.S01E02.mkv", "progress": 0.1}]

    monkeypatch.setattr(authed.app.state.cs.qbit, "files", files)
    assert family.get(f"/api/media/{ids['Mine.2020.1080p/Mine.2020.1080p.mkv']}/display").status_code == 200
    assert family.get(f"/api/media/{ids[f'{pack}/Show.S01E01.mkv']}/display").status_code == 200
    assert family.get(f"/api/media/{ids[f'{pack}/Show.S01E02.mkv']}/display").status_code == 404


def test_without_qbittorrent_a_member_is_answered_as_the_library_page_is(authed, family, theirs, fake_qbit) -> None:  # noqa: F811
    """Nothing is known to be downloading (the media list and the Library page do the same): documented limit."""
    fake_qbit.fail_with = httpx.ConnectError("connection refused")
    _fresh(authed)
    assert family.get(f"/api/media/{theirs}/display").status_code == 200


def test_every_per_id_media_route_carries_the_check(authed) -> None:
    """A route added later under ``/api/media/{media_id}`` without ``media_access`` fails here."""
    open_ = {("GET", "/api/playback/{media_id}"), ("DELETE", "/api/playback/{media_id}"),
             ("POST", "/api/playback/{media_id}/restore")}  # the account's own rows only: nothing about the file
    checked = set()
    for route in authed.app.routes:
        path = getattr(route, "path", "")
        if "{media_id}" not in path:
            continue
        guarded = any(d.call is media.media_access for d in route.dependant.dependencies)
        for method in route.methods - {"HEAD"}:
            if (method, path) not in open_:
                assert guarded, (method, path)
                checked.add((method, path))
    # Listed by name (day 6, tools): a team adding a per-id route adds it here, after checking it carries the check.
    # A bare count said only "22 != 23"; the difference below names the route.
    assert checked == GUARDED, {"new (add to GUARDED)": sorted(checked - GUARDED),
                                "gone (remove from GUARDED)": sorted(GUARDED - checked)}


# Every per-id route that must carry ``media_access``: the 18 routes PT-13 lists (stream: GET and HEAD as one), the
# resume save, and (day-4 review) the administrator's DELETE of a file's player-reported spots, (day 5) the
# administrator's confirm of one, and (day-5 review) the administrator's clear of a copy_refused mark.
GUARDED = {
    ("GET", "/api/media/{media_id}"),
    ("GET", "/api/media/{media_id}/display"),
    ("GET", "/api/media/{media_id}/playback-info"),
    ("GET", "/api/media/{media_id}/subtitles"),
    ("GET", "/api/media/{media_id}/subtitles/{track}.vtt"),
    ("GET", "/api/media/{media_id}/transcode"),
    ("GET", "/api/media/{media_id}/hls"),
    ("GET", "/api/media/{media_id}/stream"),
    ("GET", "/api/media/{media_id}/poster"),
    ("GET", "/api/media/{media_id}/thumbnail"),
    ("GET", "/api/media/{media_id}/preview"),
    ("GET", "/api/media/{media_id}/credits"),
    ("GET", "/api/media/{media_id}/intro"),
    ("GET", "/api/media/{media_id}/trickplay.json"),
    ("GET", "/api/media/{media_id}/trickplay/{key}/{name}"),
    ("GET", "/api/media/{media_id}/health"),
    ("POST", "/api/media/{media_id}/warm"),
    ("POST", "/api/media/{media_id}/health/check"),
    ("POST", "/api/media/{media_id}/diagnostic"),
    ("PUT", "/api/playback/{media_id}"),
    ("DELETE", "/api/media/{media_id}/health/played"),
    ("POST", "/api/media/{media_id}/health/played/confirm"),
    ("DELETE", "/api/media/{media_id}/copy-refused"),
    # Day 28: the administrator's Find subtitles, and an account's track picks for the hand-off (round 2): both behind
    # media_access, as every per-id route.
    ("POST", "/api/media/{media_id}/subtitles/find"),
    ("PUT", "/api/playback/{media_id}/tracks"),
    # Bugfinder #156 1b: Switch copy's list of other copies and "Use again" (the listed copies pass _hidden_from too).
    ("GET", "/api/playback/{media_id}/copies"),
    ("PUT", "/api/playback/{media_id}/copy-kept"),
    ("POST", "/api/caretaker/unused/{media_id}"),
    ("DELETE", "/api/caretaker/unused/{media_id}"),
}
