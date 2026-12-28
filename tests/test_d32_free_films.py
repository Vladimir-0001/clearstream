"""Day 32 (docs/FREE-FILMS.md): a fresh install has something to watch before anything is downloaded.

The stranger walkthrough of day 31 ended at "Downloads need a VPN": no library, no VPN, nothing to press. Now Home leads
with public-domain and open-licence films that play straight from the Internet Archive over HTTPS: no torrent, no VPN,
no download client. The film is fetched into a library folder of its own as an ordinary file (the same player, resume
point and hand-off as any other film), and every card says what it is: its licence and its source.

Off by default (``CLEARSTREAM_FREE_FILMS``), so production, which runs with the public-domain source off, is unchanged.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import re
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from app import freefilms, grab, volumes_init
from app.config import Settings
from app.entertainment import Title
from tests.conftest import FakeQbit, Upstream, login
from tests.helpers import wait_until
from tests.same_bytes import same_bytes
from tests.test_accounts import create, member

BBB = "tt1254207"
IA_ID = "BigBuckBunny_124"
IA_FILE = "Content/big_buck_bunny_720p_surround.mp4"
FILE_NAME = "Big Buck Bunny (2008).mp4"
# A "film": an MP4's first box (size, ftyp, brand) and bytes that differ along the way, 3 MiB, so ranges can be checked.
BODY = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + bytes((i * 7 + i // 251) % 256 for i in range(3 * 1024 * 1024))
STORAGE = f"ia800.us.archive.org/9/items/{IA_ID}/{IA_FILE}"


def _serve(upstream: Upstream, body: bytes = BODY, *, host: str = "ia800.us.archive.org") -> None:
    """The archive's download URL: a redirect to a storage host that answers ranges, as the real one does."""
    def ranged(request: httpx.Request) -> httpx.Response:
        span = re.fullmatch(r"bytes=(\d+)-(\d+)?", request.headers.get("range", ""))
        if span is None:
            return httpx.Response(200, content=body)
        first = int(span.group(1))
        last = min(int(span.group(2) or len(body) - 1), len(body) - 1)
        return httpx.Response(206, content=body[first:last + 1],
                              headers={"content-range": f"bytes {first}-{last}/{len(body)}"})

    upstream.routes[f"archive.org/download/{IA_ID}/{IA_FILE}"] = lambda r: httpx.Response(
        302, headers={"location": f"https://{host}/9/items/{IA_ID}/{IA_FILE}"})
    upstream.routes[f"{host}/9/items/{IA_ID}/{IA_FILE}"] = ranged


def _vouch(monkeypatch: pytest.MonkeyPatch, body: bytes = BODY) -> None:
    """The list vouches for one exact file (its size and SHA-1); the first film's pin is this test's stand-in film."""
    film = dataclasses.replace(freefilms.FILMS[0], size=len(body), sha1=hashlib.sha1(body, usedforsecurity=False).hexdigest())
    monkeypatch.setattr(freefilms, "FILMS", (film, *freefilms.FILMS[1:]))
    monkeypatch.setattr(freefilms, "BY_ID", {f.imdb: f for f in freefilms.FILMS})


@pytest.fixture
def fresh(tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """A stranger's install: free films on, a downloads folder with nothing in it, the stand-in film vouched for."""
    _vouch(monkeypatch)
    empty = tmp_path / "empty-downloads"
    empty.mkdir()
    return settings.model_copy(update={"free_films": True, "downloads_dir": empty})


@pytest.fixture
def stranger(make_client: Callable[[Settings], TestClient], fresh: Settings, upstream: Upstream) -> TestClient:
    _serve(upstream)
    client = make_client(fresh)
    login(client)
    return client


def _fetched(client: TestClient, imdb: str = BBB) -> dict:
    assert client.post(f"/api/free/{imdb}/fetch").status_code in (200, 202)
    return wait_until(lambda: (s := client.get(f"/api/free/{imdb}").json())["state"] in ("ready", "failed") and s, 20)


def _title_of(monkeypatch: pytest.MonkeyPatch, title: Title) -> None:
    async def soon(*_a: object, **_k: object) -> tuple[Title, None]:
        return title, None

    monkeypatch.setattr("app.routers.entertainment.title_soon", soon)


BBB_TITLE = Title(id=BBB, kind="movie", title="Big Buck Bunny", year="2008")


# ----------------------------------------------------------------------------------------------- the curated list


def test_every_film_is_marked_public_domain_or_openly_licensed_and_says_where_it_comes_from() -> None:
    assert 8 <= len(freefilms.FILMS) <= 14
    seen = set()
    for film in freefilms.FILMS:
        assert re.fullmatch(r"tt\d{5,9}", film.imdb) and film.imdb not in seen
        seen.add(film.imdb)
        assert film.licence.startswith(("Public domain", "CC BY", "CC0")), film.licence
        assert urlsplit(film.licence_url).scheme == "https" and film.licence_url
        assert film.source_url == f"https://archive.org/details/{film.ia}"
        assert film.file.endswith(".mp4") and film.title and re.fullmatch(r"\d{4}", film.year)
        assert re.fullmatch(r"[0-9a-f]{40}", film.sha1), "the list vouches for one exact file (the archive's SHA-1)"
        if film.licence.startswith("CC BY"):
            assert film.credit.startswith("©"), "a CC BY licence asks for the author's credit to be shown"
            assert film.credit in film.licence_line
        assert 20 * 1024**2 < film.size < 1024**3, "a size a phone can wait for"


def test_the_first_film_is_a_quick_one() -> None:
    """The stranger's first Play sets the mood: lead with a film that arrives in seconds."""
    assert freefilms.FILMS[0].imdb == BBB and freefilms.FILMS[0].size < 100 * 1024**2


def test_the_file_name_is_one_the_library_matches_to_its_film() -> None:
    from app.releases import Match, Target, match_release

    for film in freefilms.FILMS:
        verdict = match_release(film.file_name, Target("movie", film.imdb, film.title, film.year), strict=False)
        assert isinstance(verdict, Match), (film.file_name, verdict)
        assert "/" not in film.file_name and film.file_name.endswith(".mp4")


# ----------------------------------------------------------------------------------------------------- settings


def test_free_films_are_off_unless_asked_for() -> None:
    s = Settings()
    assert s.free_films is False
    assert s.free_root not in s.media_roots, "off: the library has no extra folder (production)"


def test_the_free_folder_is_a_library_root_only_when_on(tmp_path: Path) -> None:
    s = Settings(data_dir=tmp_path / "d", downloads_dir=tmp_path / "dl", free_films=True)
    assert s.media_roots[-1] == tmp_path / "d" / "free-films"
    custom = Settings(data_dir=tmp_path / "d", downloads_dir=tmp_path / "dl", free_films=True, free_dir=tmp_path / "f")
    assert custom.media_roots[-1] == tmp_path / "f"


def test_the_compose_init_step_makes_the_folder() -> None:
    assert ("data/free-films", False) in volumes_init.FOLDERS


def test_off_means_inert(authed: TestClient) -> None:
    """The default install (the `authed` fixture has it off): no routes answer."""
    assert authed.get("/api/free").status_code == 404
    assert authed.post(f"/api/free/{BBB}/fetch").status_code == 404


# ------------------------------------------------------------------------------------------------------ the routes


def test_the_list_says_what_each_film_is(stranger: TestClient) -> None:
    body = stranger.get("/api/free").json()
    assert body["enabled"] is True
    first = body["films"][0]
    assert first["id"] == BBB and first["state"] == "available"
    assert first["licence"].startswith("CC BY") and first["source_url"].endswith(f"/details/{IA_ID}")
    assert first["size"] > 0 and first["title"] == "Big Buck Bunny" and first["year"] == "2008"
    assert "path" not in first and "file" not in first, "no server paths or file names in an answer"


def test_signed_out_gets_nothing(stranger: TestClient) -> None:
    stranger.cookies.clear()
    assert stranger.get("/api/free").status_code == 401
    assert stranger.post(f"/api/free/{BBB}/fetch").status_code in (401, 403)


def test_a_fetch_needs_the_csrf_token(stranger: TestClient) -> None:
    stranger.headers.pop("X-CSRF-Token")
    assert stranger.post(f"/api/free/{BBB}/fetch").status_code == 403


def test_a_film_that_isnt_on_the_list_is_a_404_and_asks_the_archive_for_nothing(stranger: TestClient,
                                                                                 upstream: Upstream) -> None:
    before = len(upstream.requests)
    for bad in ("tt0000001", "tt1254207x", "nope"):
        assert stranger.post(f"/api/free/{bad}/fetch").status_code in (404, 422)
        assert stranger.get(f"/api/free/{bad}").status_code in (404, 422)
    assert len(upstream.requests) == before


def test_a_member_can_fetch_a_free_film_too(stranger: TestClient) -> None:
    create(stranger)
    other = member(stranger)
    assert other.get("/api/free").status_code == 200
    assert _fetched(other)["state"] == "ready"


# ------------------------------------------------------------------------------------------------------- fetching


def test_a_fetch_becomes_an_ordinary_library_file_that_plays(stranger: TestClient, fresh: Settings,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    answer = _fetched(stranger)
    assert answer["state"] == "ready" and answer["pct"] == 100
    path = fresh.data_dir / "free-films" / FILE_NAME
    same_bytes(path, BODY, "every range landed where it belongs")
    assert not list(path.parent.glob("*.part")), "no half file is left beside it"

    _title_of(monkeypatch, BBB_TITLE)
    answer = stranger.get(f"/api/entertainment/availability/movie/{BBB}?library=true").json()
    assert len(answer["local"]) == 1, "the title sheet finds it as a copy in the library at once"
    media = answer["local"][0]["media"]
    played = stranger.get(f"/api/media/{media['id']}/stream", headers={"Range": "bytes=100-199"})
    assert played.status_code == 206 and played.content == BODY[100:200]


def test_the_progress_is_reported_while_it_arrives(stranger: TestClient, upstream: Upstream) -> None:
    seen: list[int] = []
    inner = upstream.routes[STORAGE]

    def watching(request: httpx.Request) -> httpx.Response:
        seen.append(freefilms.progress_of(stranger.app.state.cs, freefilms.FILMS[0]))
        return inner(request)

    upstream.routes[STORAGE] = watching
    _fetched(stranger)
    assert seen and all(0 <= p <= 100 for p in seen)


def test_asking_again_while_it_arrives_starts_nothing_new(stranger: TestClient, upstream: Upstream) -> None:
    first = stranger.post(f"/api/free/{BBB}/fetch")
    second = stranger.post(f"/api/free/{BBB}/fetch")
    assert first.status_code in (200, 202) and second.status_code in (200, 202)
    wait_until(lambda: stranger.get(f"/api/free/{BBB}").json()["state"] == "ready", 20)

    def asks() -> int:
        return len([r for r in upstream.requests if r.url.host == "archive.org" and IA_FILE in r.url.path])

    assert asks() == 1, "one look at the archive for the two presses"
    assert stranger.post(f"/api/free/{BBB}/fetch").json()["state"] == "ready", "a film already here isn't fetched again"
    assert asks() == 1


def test_a_redirect_off_the_archive_is_refused_and_leaves_nothing(make_client: Callable[[Settings], TestClient],
                                                                  fresh: Settings, upstream: Upstream) -> None:
    _serve(upstream, host="evil.example")
    client = make_client(fresh)
    login(client)
    answer = _fetched(client)
    assert answer["state"] == "failed" and answer["words"]
    assert not any(r.url.host == "evil.example" for r in upstream.requests), "never asked the other host"
    assert not list((fresh.data_dir / "free-films").glob("*")), "nothing in the library folder"


def test_a_plain_http_redirect_is_refused(make_client: Callable[[Settings], TestClient], fresh: Settings,
                                          upstream: Upstream) -> None:
    upstream.routes[f"archive.org/download/{IA_ID}/{IA_FILE}"] = lambda r: httpx.Response(
        302, headers={"location": f"http://ia800.us.archive.org/9/items/{IA_ID}/{IA_FILE}"})
    client = make_client(fresh)
    login(client)
    assert _fetched(client)["state"] == "failed"
    assert not [r for r in upstream.requests if r.url.scheme == "http"]


def test_something_that_is_not_a_video_never_reaches_the_library(make_client: Callable[[Settings], TestClient],
                                                                 fresh: Settings, upstream: Upstream,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    html = b"<html>archive.org is down for maintenance</html>" * 70_000
    _vouch(monkeypatch, html)
    _serve(upstream, html)
    client = make_client(fresh)
    login(client)
    answer = _fetched(client)
    assert answer["state"] == "failed" and "video" in answer["words"].lower()
    assert not list((fresh.data_dir / "free-films").glob("*"))
    assert client.get("/api/free").json()["films"][0]["state"] == "failed", "the list says so too"
    assert client.post(f"/api/free/{BBB}/fetch").status_code == 202, "and Play can try again"


def test_a_failed_fetch_can_be_tried_again(make_client: Callable[[Settings], TestClient], fresh: Settings,
                                           upstream: Upstream) -> None:
    upstream.routes[f"archive.org/download/{IA_ID}/{IA_FILE}"] = lambda r: httpx.Response(503)
    client = make_client(fresh)
    login(client)
    failed = _fetched(client)
    assert failed["state"] == "failed" and "archive" in failed["words"].lower()
    assert "503" not in failed["words"] and "Traceback" not in failed["words"], "words, not codes"
    _serve(upstream)
    assert _fetched(client)["state"] == "ready"


def test_a_short_answer_from_the_archive_is_not_kept(make_client: Callable[[Settings], TestClient], fresh: Settings,
                                                     upstream: Upstream) -> None:
    """The archive drops the line half way: the file isn't whole, so it isn't a copy of the film."""
    _serve(upstream)
    inner = upstream.routes[STORAGE]

    def short(request: httpx.Request) -> httpx.Response:
        full = inner(request)
        if request.headers.get("range", "").startswith("bytes=0-0"):
            return full
        return httpx.Response(206, content=full.content[: len(full.content) // 2], headers=full.headers)

    upstream.routes[STORAGE] = short
    client = make_client(fresh)
    login(client)
    assert _fetched(client)["state"] == "failed"
    assert not list((fresh.data_dir / "free-films").glob("*"))


def test_no_room_says_so_before_anything_is_written(make_client: Callable[[Settings], TestClient], fresh: Settings,
                                                    upstream: Upstream) -> None:
    _serve(upstream)
    client = make_client(fresh.model_copy(update={"data_min_free_bytes": 1 << 60}))
    login(client)
    refused = client.post(f"/api/free/{BBB}/fetch")
    assert refused.status_code == 507 and "room" in refused.json()["detail"].lower()
    assert not any(r.url.host == "ia800.us.archive.org" for r in upstream.requests)


def test_a_fetch_never_runs_past_the_cap(stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(freefilms, "MAX_RUNNING", 0)
    refused = stranger.post(f"/api/free/{BBB}/fetch")
    assert refused.status_code == 429 and refused.json()["detail"]


# ------------------------------------------------------------------------------------------------- Home and Play


def _home(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> dict:
    async def slate(_state: object, _user: str, *, refresh: bool = False) -> dict:
        return {"hero": {"id": "tt1375666", "title": "Inception"}, "for_you": [], "explore": []}

    monkeypatch.setattr("app.recommend.recommendations", slate)
    return client.get("/api/entertainment/recommendations").json()


def test_a_fresh_install_s_home_leads_with_films_it_can_play_now(stranger: TestClient,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    shelf = _home(stranger, monkeypatch)["free"]
    assert shelf["title"] and "Internet Archive" in shelf["text"] and shelf["source_url"].startswith("https://archive.org")
    first = shelf["films"][0]
    assert first["id"] == BBB and first["kind"] == "movie" and first["poster"].startswith("https://images.metahub.space/")
    assert "CC BY" in first["reason"], "the card says what it is: its licence"
    assert {f["id"] for f in shelf["films"]} == {f.imdb for f in freefilms.FILMS}


def test_home_has_no_free_shelf_when_off(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "free" not in _home(authed, monkeypatch)


def test_home_has_no_free_shelf_once_the_household_has_its_own_films(
        make_client: Callable[[Settings], TestClient], fresh: Settings, media_root: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The household's own film (the media_root fixture has one): Discover is for their kind of films, not ours."""
    client = make_client(fresh.model_copy(update={"downloads_dir": media_root}))
    login(client)
    client.app.state.cs.indexer.scan()
    assert "free" not in _home(client, monkeypatch)


def test_a_fetched_free_film_alone_doesnt_hide_the_shelf(stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _fetched(stranger)
    stranger.app.state.cs.indexer.scan()
    shelf = _home(stranger, monkeypatch)["free"]
    assert next(f for f in shelf["films"] if f["id"] == BBB)["state"] == "ready"


def test_the_title_sheet_s_answer_offers_the_free_copy(stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _title_of(monkeypatch, BBB_TITLE)
    offer = stranger.get(f"/api/entertainment/availability/movie/{BBB}").json()["free"]
    assert offer["id"] == BBB and offer["state"] == "available" and offer["licence"].startswith("CC BY")
    quick = stranger.get(f"/api/entertainment/availability/movie/{BBB}?library=true").json()
    assert quick["partial"] and "free" not in quick, "the quick answer can't see a download, so it never offers one"
    _title_of(monkeypatch, Title(id="tt1375666", kind="movie", title="Inception", year="2010"))
    assert "free" not in stranger.get("/api/entertainment/availability/movie/tt1375666?library=true").json()


# -------------------------------------------------------------------- the hero a stranger meets (user team P1-1)


def test_the_hero_on_a_fresh_install_says_what_plays_now_and_opens_the_first_film(
        stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.grab.hero", lambda _state, _admin: {
        "title": "Add something to grab from", "text": "t", "actions": [{"label": "Play your files", "href": "#/library"}]})
    home = _home(stranger, monkeypatch)
    setup = home["setup"]
    assert home["hero"] is None and "free" in setup["title"].lower()
    assert setup["actions"][0] == {"label": "Play Big Buck Bunny", "href": f"#/title/movie/{BBB}"}
    assert all(a["label"] != "Play your files" for a in setup["actions"]), "an empty library has no files to play"


def test_a_member_s_hero_says_whom_to_ask_and_has_no_unexplained_button(
        stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.freefilms import setup_hero
    member = {"title": "x", "text": "t", "actions": [{"label": "Play your files", "href": "#/library"}]}
    shown = setup_hero(member, _home(stranger, monkeypatch)["free"], empty=True)
    assert "ask whoever runs Static" in shown["text"]
    assert [a["label"] for a in shown["actions"]] == ["Play Big Buck Bunny"]
    # without the free films the words stay the server's, but still no button into an empty library
    assert setup_hero(member, None, empty=True)["actions"] == []
    assert setup_hero(member, None, empty=False)["actions"] == member["actions"]


def test_an_administrator_s_hero_keeps_add_a_source(stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.freefilms import setup_hero
    admin = {"title": "x", "text": "t", "actions": [{"label": "Add a source", "href": "#/connections"},
                                                    {"label": "Play your files", "href": "#/library"}]}
    shown = setup_hero(admin, _home(stranger, monkeypatch)["free"], empty=True)
    assert [a["label"] for a in shown["actions"]] == ["Play Big Buck Bunny", "Add a source"]
    assert "ask whoever" not in shown["text"]


# ------------------------------------------------------------------------------ round 2 (the desk's review)


def test_a_file_that_is_not_the_one_the_list_vouches_for_is_thrown_away(
        make_client: Callable[[Settings], TestClient], fresh: Settings, upstream: Upstream) -> None:
    """An item's file can be replaced by its uploader: the same length but other bytes is refused, nothing is kept."""
    changed = bytearray(BODY)
    changed[-5] ^= 0xFF
    _serve(upstream, bytes(changed))
    client = make_client(fresh)
    login(client)
    answer = _fetched(client)
    assert answer["state"] == "failed" and "expected" in answer["words"] and "403" not in answer["words"]
    assert not list((fresh.data_dir / "free-films").glob("*")), "no film and no half file"
    assert client.get(f"/api/free/{BBB}").json()["state"] == "failed"


def test_a_file_of_another_length_is_refused_before_it_is_downloaded(
        make_client: Callable[[Settings], TestClient], fresh: Settings, upstream: Upstream) -> None:
    _serve(upstream, BODY + b"x" * 4096)
    client = make_client(fresh)
    login(client)
    assert _fetched(client)["state"] == "failed"
    assert not [r for r in upstream.requests if r.url.host == "ia800.us.archive.org"
                and r.headers.get("range", "") not in ("", "bytes=0-0")], "no part was asked for"


def test_the_probe_never_reads_a_film_into_memory(make_client: Callable[[Settings], TestClient], fresh: Settings,
                                                  upstream: Upstream) -> None:
    """A host that ignores ``Range`` answers 200 with the whole film: the look at it closes without reading a byte."""
    read: list[int] = []

    async def chunks():  # type: ignore[no-untyped-def]
        read.append(1)
        yield BODY

    _serve(upstream)
    upstream.routes[STORAGE] = lambda r: httpx.Response(200, content=chunks())
    client = make_client(fresh)
    login(client)
    assert _fetched(client)["state"] == "failed"
    assert not read, "the body was never pulled"


def test_the_free_copy_is_offered_only_while_nothing_better_is_there(
        make_client: Callable[[Settings], TestClient], fresh: Settings, media_root: Path,
        monkeypatch: pytest.MonkeyPatch, upstream: Upstream) -> None:
    """On an install with its own films, Get & play's usual path wins: no soft 512 kbit/s copy, and "Choose a
    version" stays. The same for a title that is downloading."""
    _title_of(monkeypatch, BBB_TITLE)
    client = make_client(fresh.model_copy(update={"downloads_dir": media_root}))
    login(client)
    client.app.state.cs.indexer.scan()
    for query in ("?library=true", ""):
        assert "free" not in client.get(f"/api/entertainment/availability/movie/{BBB}{query}").json(), query


def test_a_download_for_the_title_wins_over_the_free_copy(stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _title_of(monkeypatch, BBB_TITLE)
    state = stranger.app.state.cs
    answer = {"local": [], "downloads": [{"hash": "a" * 40}]}
    assert asyncio.run(freefilms.offer(state, BBB, answer)) is None
    assert asyncio.run(freefilms.offer(state, BBB, {"local": [], "downloads": []}))["state"] == "available"


def test_a_partial_answer_never_offers_a_copy_that_is_not_here(stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Round 3: a no-films install that is downloading one of the ten. The quick library answer always says
    `downloads: []`, so offering on it put a free copy beside the download (Play skipped the real answer)."""
    _title_of(monkeypatch, BBB_TITLE)
    state = stranger.app.state.cs
    partial = {"local": [], "downloads": [], "partial": True}
    assert asyncio.run(freefilms.offer(state, BBB, partial)) is None
    full = {"local": [], "downloads": [{"hash": "a" * 40}]}
    assert asyncio.run(freefilms.offer(state, BBB, full)) is None
    assert asyncio.run(freefilms.offer(state, BBB, {"local": [], "downloads": []}))["state"] == "available"


def test_a_copy_already_here_is_still_offered_to_play(stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _fetched(stranger)
    _title_of(monkeypatch, BBB_TITLE)
    stranger.app.state.cs.indexer.scan()
    offer = stranger.get(f"/api/entertainment/availability/movie/{BBB}?library=true").json()["free"]
    assert offer["state"] == "ready"


def test_the_licence_says_who_to_credit(stranger: TestClient) -> None:
    films = {f["id"]: f for f in stranger.get("/api/free").json()["films"]}
    assert "© Blender Foundation" in films[BBB]["licence"] and films[BBB]["licence"].startswith("CC BY")
    elephants = films["tt0807840"]["licence"]
    assert elephants.startswith("CC BY") and "©" in elephants
    assert films["tt0010323"]["licence"] == "Public domain in the US", "nothing to credit"


def test_half_files_a_stopped_server_left_are_swept_at_start(
        make_client: Callable[[Settings], TestClient], fresh: Settings) -> None:
    folder = fresh.data_dir / "free-films"
    folder.mkdir(parents=True)
    (folder / "Big Buck Bunny (2008).mp4.part").write_bytes(b"half")
    (folder / "notes.txt").write_text("not ours to remove")
    login(make_client(fresh))
    assert not list(folder.glob("*.part"))
    assert (folder / "notes.txt").exists(), "only half files, by exact name"


def test_play_your_files_returns_once_a_free_film_is_in_the_library(
        stranger: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.grab.hero", lambda _state, _admin: {
        "title": "Add something to grab from", "text": "t", "actions": [{"label": "Play your files", "href": "#/library"}]})
    assert all(a["label"] != "Play your files" for a in _home(stranger, monkeypatch)["setup"]["actions"])
    _fetched(stranger)
    stranger.app.state.cs.indexer.scan()
    labels = [a["label"] for a in _home(stranger, monkeypatch)["setup"]["actions"]]
    assert labels == ["Play Big Buck Bunny", "Play your files"], "the library now has a film to open"


def test_a_press_that_arrives_while_the_disk_is_looked_at_is_seen(stranger: TestClient,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """Follow-up to round 3: start() looks at the disk in a worker thread, so another press can begin a run (or the
    film can land) meanwhile; it is decided after that wait, with no wait before the task is made."""
    import asyncio

    state = stranger.app.state.cs
    film = freefilms.BY_ID[BBB]
    held = freefilms.runs(state)
    held.clear()
    real = freefilms.look

    def other_press_wins(settings: object, which: freefilms.Film) -> tuple[bool, bool]:
        held[BBB] = freefilms.Run(film)  # a run another press began while this one waited
        return real(settings, which)

    monkeypatch.setattr(freefilms, "look", other_press_wins)
    answer = asyncio.run(freefilms.start(state, film))
    assert answer["state"] != "failed"
    assert held[BBB].task is None, "no second fetch was made"

    held.clear()
    monkeypatch.setattr(freefilms, "look", lambda _s, _f: (True, True))
    asyncio.run(freefilms.start(state, film))
    assert BBB not in held, "the film is already here: nothing is fetched"


def test_status_never_reports_ready_before_indexing_finishes(
        stranger: TestClient, fresh: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """CI Turbo Slice 1 regression: ``fetch()`` renames ``half -> final`` before calling ``indexer.index_file()``.
    ``status()`` must keep reporting ``fetching`` while ``index_file()`` is in flight so callers never see ``ready``
    before the library row exists in SQLite."""
    import threading

    state = stranger.app.state.cs
    entered, release = threading.Event(), threading.Event()
    real_index_file = state.indexer.index_file

    def slow_index_file(root_index: int, path: Path) -> bool:
        entered.set()
        assert release.wait(10), "test timed out releasing slow_index_file"
        return real_index_file(root_index, path)

    monkeypatch.setattr(state.indexer, "index_file", slow_index_file)
    try:
        assert stranger.post(f"/api/free/{BBB}/fetch").status_code in (200, 202)
        assert entered.wait(10), "fetch never reached index_file"
        assert (fresh.data_dir / "free-films" / FILE_NAME).is_file(), "file is already renamed on disk"
        mid = stranger.get(f"/api/free/{BBB}").json()
        assert mid["state"] == "fetching" and mid["pct"] < 100, mid
    finally:
        release.set()

    def _ready() -> dict[str, object] | None:
        body: dict[str, object] = stranger.get(f"/api/free/{BBB}").json()
        return body if body["state"] == "ready" else None

    done = wait_until(_ready, 20)
    assert done and done["state"] == "ready" and done["pct"] == 100
    _title_of(monkeypatch, BBB_TITLE)
    avail = stranger.get(f"/api/entertainment/availability/movie/{BBB}?library=true").json()
    assert len(avail["local"]) == 1, "once ready is reported, the library row is already indexed"


# --------------------------------------- no VPN set up: nothing offers what can't work (docs/NEWCOMER-TEST.md, 3)

OTHER = Title(id="tt1375666", kind="movie", title="Inception", year="2010")


def _downloads_are(client: TestClient, verdict: str) -> None:
    """The last reading of the download client (app/grab.py), as fresh as one just made."""
    client.app.state.cs._grab_downloads = (time.monotonic(), verdict)


def _sheet(client: TestClient, monkeypatch: pytest.MonkeyPatch, title: Title, *, quick: bool = False) -> dict:
    _title_of(monkeypatch, title)
    return client.get(f"/api/entertainment/availability/{title.kind}/{title.id}{'?library=true' if quick else ''}").json()


@pytest.mark.parametrize("quick", [True, False])
def test_without_a_vpn_a_free_film_s_play_is_the_free_copy_at_once(stranger: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                                   quick: bool) -> None:
    """The newcomer pressed Get & play on a public-domain film and got a full screen about a VPN."""
    _downloads_are(stranger, "vpn")
    assert _sheet(stranger, monkeypatch, BBB_TITLE, quick=quick)["free"]["state"] == "available"


def test_without_a_vpn_the_free_copy_is_offered_beside_the_household_s_own_films(
        make_client: Callable[[Settings], TestClient], fresh: Settings, media_root: Path,
        monkeypatch: pytest.MonkeyPatch, upstream: Upstream) -> None:
    client = make_client(fresh.model_copy(update={"downloads_dir": media_root}))
    login(client)
    client.app.state.cs.indexer.scan()
    _downloads_are(client, "vpn")
    answer = _sheet(client, monkeypatch, BBB_TITLE, quick=True)
    assert answer["free"]["state"] == "available", "there is no usual path to win over it"
    assert answer["no_vpn"]["free"] is False, "Home has no free shelf on this install, so nothing points there"


def test_without_a_vpn_a_title_that_is_downloading_still_has_no_free_copy(stranger: TestClient) -> None:
    _downloads_are(stranger, "vpn")
    answer = {"local": [], "downloads": [{"hash": "a" * 40}]}
    assert asyncio.run(freefilms.offer(stranger.app.state.cs, BBB, answer)) is None


@pytest.mark.parametrize("quick", [True, False])
def test_without_a_vpn_the_sheet_is_told_what_is_missing(stranger: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                         quick: bool) -> None:
    create(stranger)
    other = member(stranger)
    _downloads_are(stranger, "vpn")
    answer = _sheet(stranger, monkeypatch, OTHER, quick=quick)
    assert "free" not in answer
    assert answer["no_vpn"] == {"words": "Downloads are off until a VPN is set up", "admin": True, "free": True}
    assert _sheet(other, monkeypatch, OTHER, quick=quick)["no_vpn"] == {
        "words": grab.VPN_MEMBER, "admin": False, "free": True}


@pytest.mark.parametrize("verdict", ["ok", "down"])
def test_an_install_with_a_vpn_gets_the_answer_it_always_had(stranger: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                             verdict: str) -> None:
    """Working, or a VPN that is out for now: no new key, and the free copy only by the old rule."""
    _downloads_are(stranger, verdict)
    for title in (OTHER, BBB_TITLE):
        for quick in (True, False):
            assert "no_vpn" not in _sheet(stranger, monkeypatch, title, quick=quick), (title.title, quick)
    assert "free" not in _sheet(stranger, monkeypatch, BBB_TITLE, quick=True)


@pytest.mark.parametrize("quick", [True, False])
def test_an_install_that_had_a_vpn_never_loses_get_and_play_to_an_unconfigured_card(
        stranger: TestClient, monkeypatch: pytest.MonkeyPatch, quick: bool) -> None:
    """Desk round 1 of #880: while gluetun is being recreated the helper's card says "unconfigured", so the reading is
    "vpn" for that moment. Get & play, Choose a version and Auto-get must stay: this install has a VPN."""
    state = stranger.app.state.cs
    state.db.set_setting(grab.SEEN, "1")
    assert grab.vpn_missing(state, {"state": "unconfigured"}) is True, "the words still follow the helper"
    _downloads_are(stranger, "vpn")
    assert "no_vpn" not in _sheet(stranger, monkeypatch, OTHER, quick=quick)
    free = _sheet(stranger, monkeypatch, BBB_TITLE, quick=quick)
    assert "no_vpn" not in free
    assert ("free" in free) is not quick, "the free copy by the usual rule: never in the quick answer"


@pytest.mark.parametrize(("had_one", "never"), [(False, True), (True, False)])
def test_the_status_tells_never_set_up_from_not_there_now(stranger: TestClient, fake_qbit: FakeQbit, had_one: bool,
                                                          never: bool) -> None:
    """The page says Play in place of Get & play, and hides "Get N missing episodes", by ``no_vpn``. ``vpn_off`` (the
    header's words) is true both times."""
    fake_qbit.fail_with = httpx.ConnectError("gluetun is being recreated")
    if had_one:
        stranger.app.state.cs.db.set_setting(grab.SEEN, "1")
    _downloads_are(stranger, "vpn")
    status = stranger.get("/api/system/status").json()
    assert status["vpn_off"] is True and status["no_vpn"] is never


def test_an_install_without_free_films_is_told_too_and_pointed_nowhere(authed: TestClient,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    _downloads_are(authed, "vpn")
    answer = _sheet(authed, monkeypatch, BBB_TITLE, quick=True)
    assert "free" not in answer and answer["no_vpn"]["free"] is False


def test_the_empty_library_names_the_free_films_first_and_no_missing_status(stranger: TestClient, fake_qbit: FakeQbit) -> None:
    fake_qbit.fail_with = httpx.ConnectError("no VPN, so no client")
    _downloads_are(stranger, "vpn")
    answer = stranger.get("/api/library").json()
    assert answer["stats"]["empty"].startswith("The free films on Home play now. To add your own, put a film file in ")
    assert "Download status is unavailable" not in str(answer), "downloads nobody set up have no status to miss"
    _downloads_are(stranger, "down")
    answer = stranger.get("/api/library").json()
    assert "Download status is unavailable" in str(answer), "a real outage still says so"
    assert "free films" not in answer["stats"]["empty"], "with a VPN that is only out for now, the words are today's"


def test_the_player_knows_a_missing_drive_by_the_server_s_own_words() -> None:
    """The player tells a folder that is gone from a busy disk by how the server's sentence starts (finding 7)."""
    root = Path(__file__).parents[1] / "app"
    assert "Your library drive isn’t answering" in (root / "routers/media.py").read_text(encoding="utf-8")
    assert "Your library drive" in (root / "static/app.js").read_text(encoding="utf-8")
