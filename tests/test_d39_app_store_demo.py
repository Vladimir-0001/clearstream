"""Day 39 (docs/APP-STORE-DEMO.md): the public demo App Review signs in to, with the free films and nothing else.

``CLEARSTREAM_DEMO=true`` (off by default) makes the server answer only from a seed folder built once
(scripts/demo/seed.py): the free films' own details and artwork. No copyrighted title can reach a row, a search or
a poster; no torrent, indexer or download client is ever asked; the administrator's and the sources' pages are a 404.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import demo, main, security
from app.config import Settings
from app.db import Database
from app.demofilms import EPISODES, FILES, FILMS, SERIES, TITLES, DemoFilm
from app.ratelimit import address_key
from app.security import AuthService
from tests.conftest import login

DEMO_USER, DEMO_PASSWORD = "demo-reviewer", "a-long-demo-password-42"
COPYRIGHTED = "tt0111161"  # a title Cinemeta lists that is not a free film
POSTER = "https://images.metahub.space/poster/small/tt1254207/img"
# Three of the demo's films, as Cinemeta details them (Big Buck Bunny, Sintel: Animation; Coffee Run: Comedy).
SEEDED = {"tt1254207": ["Animation", "Comedy"], "tt1727587": ["Animation", "Fantasy"], "tt13716914": ["Comedy"]}
PNG = b"\x89PNG\r\n\x1a\n" + bytes(64)


def _seed(root: Path) -> Path:
    (root / "meta").mkdir(parents=True)
    (root / "art").mkdir()
    for film in FILMS:
        if film.imdb in SEEDED:
            meta = {"id": film.imdb, "imdb_id": film.imdb, "type": "movie", "name": film.title,
                    "releaseInfo": str(film.year), "year": str(film.year), "genres": SEEDED[film.imdb],
                    "poster": f"https://images.metahub.space/poster/small/{film.imdb}/img",
                    "description": f"{film.title}, a free film."}
            (root / "meta" / f"{film.imdb}.json").write_text(json.dumps({"meta": meta}))
    (root / "art" / "bbb.png").write_bytes(PNG)
    (root / "art" / "index.json").write_text(json.dumps({
        POSTER: {"file": "bbb.png", "type": "image/png"},
        "https://example.org/escape": {"file": "../meta/tt1254207.json", "type": "text/plain"},  # never served
    }))
    return root


@pytest.fixture
def seed_dir(tmp_path: Path) -> Path:
    return _seed(tmp_path / "seed")


@pytest.fixture
def demo_settings(settings: Settings, seed_dir: Path, tmp_path: Path) -> Settings:
    free = tmp_path / "free"
    free.mkdir()
    return Settings.model_validate({**settings.model_dump(), "demo": True, "demo_seed_dir": seed_dir,
                                    "free_dir": free, "downloads_dir": tmp_path / "no-downloads"})


@pytest.fixture
def reviewer(make_client: Callable[[Settings], TestClient], demo_settings: Settings,
             monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """App Review: the demo member (not the administrator), signed in. The start-up poster encode (demo.prewarm) is
    held: an ffmpeg left running past the test's loop is a leaked transport (tests/conftest.py); its own tests below."""
    monkeypatch.setattr(demo.artwork, "prewarm_household", lambda _state, _urls: True)
    db = Database(demo_settings.db_path)
    db.initialize(owner=demo_settings.admin_username)
    AuthService(demo_settings, db).create_demo_guest(DEMO_USER, DEMO_PASSWORD)
    db.close()
    client = make_client(demo_settings)
    resp = client.post("/api/auth/login", json={"username": DEMO_USER, "password": DEMO_PASSWORD})
    assert resp.status_code == 200, resp.text
    client.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return client


def _transport(client: TestClient) -> demo.SeedTransport:
    transport = client.app.state.cs.http._transport  # type: ignore[attr-defined]
    assert isinstance(transport, demo.SeedTransport)
    return transport


# ---------------------------------------------------------------------------------------------------- off by default

def test_the_demo_is_off_unless_asked_for(settings: Settings) -> None:
    assert Settings.model_fields["demo"].default is False
    assert settings.demo is False and settings.demo_seed_dir is None


def test_off_builds_none_of_it(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings)
    login(client)
    assert not isinstance(client.app.state.cs.http._transport, demo.SeedTransport)  # type: ignore[attr-defined]
    assert client.get("/api/admin/accounts").status_code == 200
    assert client.app.state.cs.entertainment.lists_may_be_empty is False  # type: ignore[attr-defined]


def test_the_demo_without_its_seed_refuses_to_start(settings: Settings) -> None:
    with pytest.raises(ValidationError, match="CLEARSTREAM_DEMO_SEED_DIR"):
        Settings.model_validate({**settings.model_dump(), "demo": True})


def test_the_demo_turns_off_every_download_path_and_key(demo_settings: Settings) -> None:
    s = demo_settings
    assert s.free_films is True
    assert not (s.deadline_engine or s.race or s.greedy or s.qbit_automation or s.warmup_enabled
                or s.trickplay_enabled)
    assert s.providers_enabled == [] and s.local_index_url == "" and s.public_domain_list is None
    assert s.qbit_url.startswith("http://demo.invalid")
    assert s.opensubtitles_api_key is None and s.tmdb_api_key is None and s.fanarttv_api_key is None
    assert s.mediux_api_key is None and s.host_helper_token is None


# ------------------------------------------------------------------------------------------------------ the guard

@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/"), ("GET", "/static/app.js"), ("GET", "/healthz"),
    ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"), ("GET", "/api/auth/session"),
    ("GET", "/api/entertainment/catalog"), ("GET", "/api/entertainment/title/movie/tt1254207"),
    ("PUT", "/api/entertainment/watchlist/movie/tt1254207"), ("POST", "/api/free/tt1254207/fetch"),
    ("PUT", "/api/playback/12"), ("POST", "/api/media/hls/abc/back"), ("GET", "/api/free"),
    ("POST", "/api/media/6/diagnostic"),
])
def test_the_guard_answers_what_a_reviewer_does(method: str, path: str) -> None:
    assert demo.allowed(method, path)


@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/api/admin/accounts"), ("POST", "/api/admin/accounts"), ("GET", "/api/search"),
    ("GET", "/api/search/results"), ("GET", "/api/sources"), ("GET", "/api/providers"),
    ("GET", "/api/entertainment/releases/movie/tt0111161"), ("POST", "/api/smart-get/movie/tt0111161"),
    ("POST", "/api/torrents"), ("DELETE", "/api/media/12"), ("PUT", "/api/entertainment/artwork/tt1254207"),
    ("POST", "/api/auth/password"), ("GET", "/api/auth/devices"), ("POST", "/api/auth/tv/start"),
    ("PATCH", "/api/playback/12"), ("POST", "/api/free/tt0111161x/fetch"),
])
def test_the_guard_refuses_everything_else(method: str, path: str) -> None:
    assert not demo.allowed(method, path)


def test_a_refused_request_is_a_404_that_says_so(reviewer: TestClient) -> None:
    resp = reviewer.get("/api/admin/accounts")
    assert resp.status_code == 404
    assert resp.json()["detail"] == demo.NOT_IN_DEMO
    assert reviewer.post("/api/admin/accounts", json={"username": "x", "password": "y" * 12}).status_code == 404


def test_the_reviewer_is_not_the_administrator(reviewer: TestClient) -> None:
    assert reviewer.get("/api/auth/session").json()["admin"] is False


# -------------------------------------------------------------------------------------------- the seed's transport

# --------------------------------------------------------------------------------------------- "Look around"

def _look(client: TestClient) -> str:
    """Press "Look around" on another device; the name of the account it opened."""
    client.cookies.clear()
    resp = client.post("/api/auth/demo", json={})
    assert resp.status_code == 200, resp.text
    client.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return str(resp.json()["username"])


def test_look_around_opens_an_account_of_the_visitors_own(reviewer: TestClient) -> None:
    """A visitor needs no password: the button makes them a member account, never the reviewer's or administrator's."""
    reviewer.post("/api/auth/logout")
    reviewer.cookies.clear()
    assert reviewer.get("/api/entertainment/catalog").status_code == 401
    assert 'id="login-demo"' in reviewer.get("/").text
    resp = reviewer.post("/api/auth/demo", json={"app": True})
    assert resp.status_code == 200, resp.text
    first = resp.json()["username"]
    assert re.fullmatch(r"Guest \d{4}", first) and resp.json()["admin"] is False
    assert reviewer.get("/api/entertainment/catalog").status_code == 200
    assert reviewer.get("/api/admin/accounts").status_code == 404
    assert _look(reviewer) != first
    for password in ("", "demo-visitor", DEMO_PASSWORD):  # no password opens a visitor's account
        assert reviewer.post("/api/auth/login", json={"username": first, "password": password}).status_code in (401, 422)
    assert reviewer.post("/api/auth/login",
                         json={"username": DEMO_USER, "password": DEMO_PASSWORD}).status_code == 200


def test_a_visitor_never_sees_what_another_one_did(reviewer: TestClient) -> None:
    """One visitor saves films, hides one, watches one and changes the language. Another, who came earlier, and one who
    comes later read the same as before on every page they can open, and the first one's name is on none."""
    state = reviewer.app.state.cs  # type: ignore[attr-defined]
    film = "/api/entertainment/{}/movie/tt1254207"
    with state.db.connect() as conn:
        media = conn.execute("INSERT INTO media (root_index, rel_path, title, kind, mime, size, mtime, indexed_at) VALUES "
                             "(0, 'b.mp4', 'Big Buck Bunny', 'video', 'video/mp4', 1, 1, 1) RETURNING id").fetchone()[0]
    reads = [path.replace("{media_id}", str(media)).replace("{kind}", "movie").replace("{identity}", "tt1254207")
             .replace("{imdb}", "tt1254207") for path, *how in map(str.split, GUEST_ROUTES.strip().splitlines())
             if "GET" in how and "/hls" not in path and "/transcode" not in path and "/session" not in path]
    reads = [f"{r}?q=sintel" if r.endswith(("/suggest", "/catalog")) else r for r in reads if "{" not in r]

    def seen() -> dict[str, str]:
        return {r: re.sub(r'"(request_id|checked_at|waited|server_time)": ?[^,}]+', "", reviewer.get(r).text)
                for r in reads}

    early = _look(reviewer)
    early_cookies = dict(reviewer.cookies)
    seen()  # (whatever a first look makes is made)
    before = seen()
    busy = _look(reviewer)
    assert reviewer.put(film.format("watchlist")).status_code in (200, 201, 204)
    assert reviewer.put(film.format("recommendations/dismiss").replace("tt1254207", "tt1727587")).status_code < 300
    assert reviewer.put(f"/api/playback/{media}", json={"position": 60, "duration": 600}).status_code < 300
    assert reviewer.put("/api/auth/language", json={"language": "da"}).status_code < 300
    mine = seen()
    assert "tt1254207" in mine["/api/entertainment/watchlist"] and mine[f"/api/playback/{media}"] != \
        before[f"/api/playback/{media}"]
    late = _look(reviewer)
    after = seen()
    assert {r for r in reads if after[r] != before[r]} == set()
    assert not [r for r in reads if busy in after[r] or early in after[r]]
    reviewer.cookies.clear()
    reviewer.cookies.update(early_cookies)
    again = seen()
    assert {r for r in reads if again[r] != before[r]} == set()
    assert not [r for r in reads if busy in again[r] or late in again[r]]


def _visitors(state: Any) -> set[str]:
    with state.db.connect() as conn:
        return {row[0] for row in conn.execute("SELECT username FROM users WHERE username != ?", (DEMO_USER,))}


def _away(state: Any, seconds: float, *names: str) -> None:
    with state.db.connect() as conn:
        for name in names:
            conn.execute("UPDATE account_activity SET last_seen_at = ?, created_at = ? WHERE username = ?",
                         (time.time() - seconds, time.time() - seconds, name))


def test_a_visitors_account_goes_by_itself(reviewer: TestClient) -> None:
    """Two hours after they were last there, with everything it held, whether or not anybody else comes."""
    state = reviewer.app.state.cs  # type: ignore[attr-defined]
    left = _look(reviewer)
    assert reviewer.put("/api/entertainment/watchlist/movie/tt1254207").status_code < 300
    old = dict(reviewer.cookies)
    here = _look(reviewer)
    _away(state, 2 * 3600 + 5, left, DEMO_USER)
    asyncio.run(_one_sweep(state))
    assert _visitors(state) == {here}  # (and the reviewer's account stays, however long ago it was used)
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0] == 0
    assert reviewer.get("/api/entertainment/watchlist").status_code == 200
    reviewer.cookies.clear()
    reviewer.cookies.update(old)
    assert reviewer.get("/api/entertainment/watchlist").status_code == 401
    _away(state, 2 * 3600 + 5, here)
    new = _look(reviewer)
    assert _visitors(state) == {new}  # the next visitor sweeps as well


async def _one_sweep(state: Any) -> None:
    waits = iter([0.0])

    async def sleep(_seconds: float) -> None:
        if next(waits, None) is None:
            raise asyncio.CancelledError

    with pytest.MonkeyPatch.context() as patch, contextlib.suppress(asyncio.CancelledError):
        patch.setattr(demo.asyncio, "sleep", sleep)
        await demo.end_visitors_forever(state)


def test_the_demo_holds_only_so_many_visitors(reviewer: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Full: whoever has been away longest makes room, after ten minutes; before that the next one is told, in words."""
    monkeypatch.setattr(security, "VISITOR_MAX", 3)
    state = reviewer.app.state.cs  # type: ignore[attr-defined]
    names = [_look(reviewer) for _ in range(3)]
    reviewer.cookies.clear()
    resp = reviewer.post("/api/auth/demo", json={})
    assert (resp.status_code, resp.json()["detail"]) == (409, demo.FULL)
    assert "set-cookie" not in resp.headers and _visitors(state) == set(names)
    _away(state, 900, names[1])
    _away(state, 700, names[2])
    new = _look(reviewer)
    assert _visitors(state) == {names[0], names[2], new}
    # The reviewer's account: always in, however full it is, and never counted nor removed.
    _away(state, 9 * 3600, DEMO_USER)
    _away(state, 0, *_visitors(state))
    reviewer.cookies.clear()
    assert reviewer.post("/api/auth/demo", json={}).status_code == 409
    assert reviewer.post("/api/auth/login", json={"username": DEMO_USER, "password": DEMO_PASSWORD}).status_code == 200
    assert _visitors(state) == {names[0], names[2], new}


def test_one_address_never_takes_every_place(quiet_demo: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """A person, or a script, pressing "Look around" again and again uses up their own places only: the next one makes
    room for itself among them (the one away longest, after ten minutes), and everybody else still gets in."""
    monkeypatch.setattr(security, "VISITOR_PER_ADDRESS", 2)
    monkeypatch.setattr(security, "VISITOR_MAX", 4)
    _accounts(quiet_demo, True)
    db = Database(quiet_demo.db_path)
    auth = AuthService(quiet_demo, db)
    state = SimpleNamespace(db=db)

    def come(address: str) -> str:
        name = auth.new_demo_visitor(lambda _name: None, address)
        assert name
        return name

    other = come("192.0.2.1")
    first, second = come("192.0.2.9"), come("192.0.2.9")
    with pytest.raises(security.DemoFull):
        come("192.0.2.9")
    _away(state, 3000, other)
    _away(state, 900, second)
    third = come("192.0.2.9")
    assert _visitors(state) == {other, first, third}, "never somebody else's place, however long they are away"
    last = come("192.0.2.2")
    assert _visitors(state) == {other, first, third, last}
    assert come("192.0.2.3") not in {other} and other not in _visitors(state), "all four taken: the oldest of all goes"
    db.close()


def _film(reviewer: TestClient) -> str:
    """A film file in the library; its address."""
    state = reviewer.app.state.cs  # type: ignore[attr-defined]
    roots = state.settings.media_roots
    (roots[1] / "b.mp4").write_bytes(bytes(4096))
    with state.db.connect() as conn:
        media = conn.execute("INSERT INTO media (root_index, rel_path, title, kind, mime, size, mtime, indexed_at) VALUES "
                             "(1, 'b.mp4', 'Big Buck Bunny', 'video', 'video/mp4', 4096, 1, 1) RETURNING id").fetchone()[0]
    return f"/api/media/{media}/stream"


def test_the_reviewer_always_has_a_place_to_watch(reviewer: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    film = _film(reviewer)
    mine = dict(reviewer.cookies)
    _look(reviewer)
    assert reviewer.get(film).status_code == 200
    monkeypatch.setattr(demo, "VISITORS_FILMS", 0)
    for path in (film, film.replace("stream", "transcode"), "/api/media/hls/abc/index.m3u8",
                 film.replace("stream", "playback-info"), film.replace("stream", "hls")):  # (a player asks these first)
        resp = reviewer.get(path)
        assert (resp.status_code, resp.json()["detail"], resp.headers["retry-after"]) == (429, demo.SLOW, "5"), path
    assert reviewer.get("/api/entertainment/catalog").status_code == 200  # only the films wait
    reviewer.cookies.clear()
    assert reviewer.get(film).status_code == 429  # (nobody signed in is nobody's reviewer)
    reviewer.cookies.update(mine)
    assert reviewer.get(film).status_code == 200
    assert reviewer.get(film.replace("stream", "playback-info")).status_code != 429


def test_a_day_of_films_ends_for_visitors_and_not_for_the_reviewer(reviewer: TestClient) -> None:
    film = _film(reviewer)
    state = reviewer.app.state.cs  # type: ignore[attr-defined]
    mine = dict(reviewer.cookies)
    _look(reviewer)
    (state.settings.data_dir / "visitors-rest").touch()
    assert (reviewer.get(film).status_code, reviewer.get(film).json()["detail"]) == (429, demo.RESTING)
    reviewer.cookies.clear()
    resp = reviewer.post("/api/auth/demo", json={})
    assert (resp.status_code, resp.json()["detail"]) == (409, demo.RESTING)
    reviewer.cookies.update(mine)
    assert reviewer.get(film).status_code == 200
    reviewer.cookies.clear()
    assert reviewer.post("/api/auth/login", json={"username": DEMO_USER, "password": DEMO_PASSWORD}).status_code == 200
    (state.settings.data_dir / "visitors-rest").unlink()
    _look(reviewer)
    assert reviewer.get(film).status_code == 200


def test_a_film_gives_its_place_back_however_it_ends(reviewer: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(demo, "VISITORS_FILMS", 2)

    async def play() -> list[int]:
        go, begun, codes = asyncio.Event(), asyncio.Semaphore(0), []

        async def app(_scope: Any, _receive: Any, send: Any) -> None:
            begun.release()
            await go.wait()
            if len(codes) > 1:
                raise ConnectionError("the visitor left")
            await send({"type": "http.response.start", "status": 200, "headers": []})

        async def send(message: Any) -> None:
            if message["type"] == "http.response.start":
                codes.append(message["status"])

        guard = demo.DemoGuard(app)
        scope = {"type": "http", "method": "GET", "path": "/api/media/1/stream", "headers": [], "query_string": b"",
                 "app": reviewer.app, "client": ("192.0.2.1", 1)}
        films = [asyncio.create_task(guard(dict(scope), None, send)) for _ in range(2)]  # type: ignore[arg-type]
        for _ in films:
            await begun.acquire()
        await guard(dict(scope), None, send)  # type: ignore[arg-type]
        go.set()
        await asyncio.gather(*films, return_exceptions=True)
        assert guard.films == 0
        return codes

    assert asyncio.run(asyncio.wait_for(play(), 20))[0] == 429


def test_guessing_never_locks_the_reviewer_out(reviewer: TestClient) -> None:
    """Strangers can type wrong passwords at the reviewer's name all day (it is in no public place, but may be
    guessed): only their own address is stopped."""
    limits = reviewer.app.state.cs.settings  # type: ignore[attr-defined]
    assert (limits.login_failures_per_client, limits.login_failures_per_account) == (20, 100_000)


def test_a_real_account_closes_the_door_beside_visitors_too(quiet_demo: Settings) -> None:
    db = Database(quiet_demo.db_path)
    db.initialize(owner=quiet_demo.admin_username)
    auth = AuthService(quiet_demo, db)
    assert auth.new_demo_visitor(lambda _name: None) is None  # no guest, no visitors
    auth.create_demo_guest(DEMO_USER, DEMO_PASSWORD)
    assert auth.new_demo_visitor(lambda _name: None)
    auth.create_user("ann", DEMO_PASSWORD)
    assert auth.new_demo_visitor(lambda _name: None) is None
    db.close()


def _accounts(settings: Settings, guest: bool, *members: str) -> None:
    """A database with ``members``, and the demo's guest first when ``guest``."""
    db = Database(settings.db_path)
    db.initialize(owner=settings.admin_username)
    auth = AuthService(settings, db)
    if guest:
        auth.create_demo_guest(DEMO_USER, DEMO_PASSWORD)
    for name in members:
        auth.create_user(name, DEMO_PASSWORD)
    db.close()


def _refused(client: TestClient, **request: Any) -> None:
    resp = client.post("/api/auth/demo", **{"json": {}, **request})
    assert (resp.status_code, resp.json()["detail"]) == (404, "Not Found")
    assert "set-cookie" not in resp.headers and not client.cookies


@pytest.fixture
def quiet_demo(demo_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(demo.artwork, "prewarm_household", lambda _state, _urls: True)
    return demo_settings


@pytest.mark.parametrize("guest", [False, True])
def test_look_around_is_a_404_anywhere_else(make_client: Callable[[Settings], TestClient], settings: Settings,
                                            guest: bool) -> None:
    """An ordinary server has no such door, in no app, and no such button; not even with the demo's own database."""
    _accounts(settings, guest, *([] if guest else [DEMO_USER]))
    client = make_client(settings)
    for agent in ("Safari", "StaticPlayer/1.0"):
        _refused(client, headers={"User-Agent": agent})
        assert "login-demo" not in client.get("/", headers={"User-Agent": agent}).text
    door, nowhere = (client.post(f"/api/auth/{name}", json={}) for name in ("demo", "nowhere"))
    assert (door.status_code, {**door.json(), "request_id": ""}) == (nowhere.status_code,
                                                                  {**nowhere.json(), "request_id": ""})


def test_no_request_turns_look_around_on(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    _accounts(settings, True)
    client = make_client(settings)
    _refused(client, params={"demo": "true", "CLEARSTREAM_DEMO": "true"})
    _refused(client, json={"app": True, "demo": True, "username": DEMO_USER, "admin": True})
    _refused(client, headers={"X-Static-Demo": "1", "CLEARSTREAM-DEMO": "true", "Host": "demo.example"})


def test_nothing_the_server_runs_can_make_a_guest_or_a_demo() -> None:
    """Only the set-up script marks a guest, and only the environment says demo: no route, page or setting does."""
    app = Path(demo.__file__).parent
    source = {p.relative_to(app).as_posix(): p.read_text(encoding="utf-8") for p in app.rglob("*.py")}
    assert [n for n, text in source.items() if "create_demo_guest(" in text] == ["security.py"]
    assert source["security.py"].count("create_demo_guest(") == 1  # its own definition
    assert [n for n, text in source.items() if "_DEMO_GUEST_KEY" in text or '"demo_guest"' in text] == ["security.py"]
    assert [n for n, text in source.items() if re.search(r"settings\.demo\s*=[^=]", text)] == []


@pytest.mark.parametrize(("guest", "members"), [
    (False, []), (False, ["ann"]), (False, ["ann", "bob"]), (False, [DEMO_USER]), (True, ["ann"])])
def test_a_demo_setting_by_mistake_opens_nobodys_account(make_client: Callable[[Settings], TestClient],
                                                          quiet_demo: Settings, guest: bool,
                                                          members: list[str]) -> None:
    """The demo setting on a server with real people: no session, whoever they are and however few."""
    _accounts(quiet_demo, guest, *members)
    client = make_client(quiet_demo)
    _refused(client)
    for name in members:
        _refused(client, json={"username": name})
    _refused(client, json={"username": quiet_demo.admin_username})


def test_a_disabled_or_replaced_account_closes_the_door(quiet_demo: Settings) -> None:
    _accounts(quiet_demo, True)
    db = Database(quiet_demo.db_path)
    auth = AuthService(quiet_demo, db)
    assert auth.demo_guest() == DEMO_USER
    auth.create_user("ann", DEMO_PASSWORD)
    auth.set_disabled("ann", True)
    assert auth.demo_guest() is None  # a real account, even one that can't sign in
    auth.delete_user("ann")
    auth.set_disabled(DEMO_USER, True)
    assert auth.demo_guest() is None
    auth.delete_user(DEMO_USER)
    auth.create_user(DEMO_USER, DEMO_PASSWORD)
    assert auth.demo_guest() is None  # another person's account of the same name
    db.close()


def test_the_guest_is_never_the_administrator_nor_beside_anyone(quiet_demo: Settings) -> None:
    db = Database(quiet_demo.db_path)
    db.initialize(owner=quiet_demo.admin_username)
    auth = AuthService(quiet_demo, db)
    with pytest.raises(ValueError, match="administrator"):
        auth.create_demo_guest(quiet_demo.admin_username, DEMO_PASSWORD)
    auth.create_user("ann", DEMO_PASSWORD)
    for name in ("ann", DEMO_USER):
        with pytest.raises(ValueError, match="without accounts"):
            auth.create_demo_guest(name, DEMO_PASSWORD)
    # The administrator renamed to the guest's name afterwards (CLEARSTREAM_ADMIN_USERNAME): closed too.
    auth.delete_user("ann")
    auth.create_demo_guest(DEMO_USER, DEMO_PASSWORD)
    renamed = quiet_demo.model_copy(update={"admin_username": DEMO_USER})
    assert AuthService(renamed, db).demo_guest() is None
    db.close()


# Every route the guest can reach (app/demo.py): a new one is refused until it is added there, and then here.
GUEST_ROUTES = """
/api/app/hello GET
/api/app/pair GET
/api/auth/demo POST
/api/auth/language PUT
/api/auth/login POST
/api/auth/logout POST
/api/auth/session GET
/api/entertainment/art GET
/api/entertainment/artwork/{identity} GET
/api/entertainment/availability/{kind}/{identity} GET
/api/entertainment/catalog GET
/api/entertainment/episodes GET
/api/entertainment/genres GET
/api/entertainment/idle GET
/api/entertainment/recommendations GET
/api/entertainment/recommendations/dismiss/{kind}/{identity} PUT DELETE
/api/entertainment/recommendations/refresh POST
/api/entertainment/suggest GET
/api/entertainment/title/{kind}/{identity} GET
/api/entertainment/watchlist GET
/api/entertainment/watchlist/{kind}/{identity} PUT DELETE
/api/firstrun GET
/api/firstrun/again POST
/api/firstrun/done POST
/api/follows GET
/api/follows/new GET
/api/follows/{identity} GET
/api/free GET
/api/free/{imdb} GET
/api/free/{imdb}/fetch POST
/api/health GET
/api/library GET
/api/library/series/{identity}/episodes GET
/api/library/series/{identity}/plan GET
/api/media GET
/api/media/hls/{session_id} DELETE
/api/media/hls/{session_id}/back POST
/api/media/hls/{session_id}/park POST
/api/media/hls/{session_id}/stats GET
/api/media/hls/{session_id}/{name} GET
/api/media/screens/take-back POST
/api/media/screens/taken GET
/api/media/{media_id} GET
/api/media/{media_id}/credits GET
/api/media/{media_id}/diagnostic POST
/api/media/{media_id}/display GET
/api/media/{media_id}/health GET
/api/media/{media_id}/health/check POST
/api/media/{media_id}/health/played DELETE
/api/media/{media_id}/health/played/confirm POST
/api/media/{media_id}/hls GET
/api/media/{media_id}/intro GET
/api/media/{media_id}/playback-info GET
/api/media/{media_id}/poster GET
/api/media/{media_id}/preview GET
/api/media/{media_id}/stream GET
/api/media/{media_id}/subtitles GET
/api/media/{media_id}/subtitles/{track}.vtt GET
/api/media/{media_id}/thumbnail GET
/api/media/{media_id}/transcode GET
/api/media/{media_id}/trickplay.json GET
/api/media/{media_id}/trickplay/{key}/{name} GET
/api/media/{media_id}/warm POST
/api/playback GET
/api/playback/next-up GET
/api/playback/{media_id} PUT GET DELETE
/api/playback/{media_id}/restore POST
/api/playback/{media_id}/tracks PUT
/api/system/legal GET
/api/system/release GET
/api/system/report GET
/api/system/status GET
/api/title-pick GET
/api/torrents GET
/api/torrents/submissions GET
"""


def test_the_guest_reaches_these_routes_and_no_other() -> None:
    """No administration, settings, invites, accounts, passwords, devices, search, sources or downloads."""
    routes = {(method, route.path) for route in main._COMPILED_ROUTES  # type: ignore[attr-defined]
              if route.path.startswith("/api/")
              for method in getattr(route, "methods", None) or () if method != "HEAD"}
    open_ = {(m, p) for m, p in routes
             if any(demo.allowed(m, re.sub(r"\{\w+(:\w+)?\}", v, p)) for v in ("1", "tt1254207"))}
    listed = {(method, path) for path, *methods in map(str.split, GUEST_ROUTES.strip().splitlines())
              for method in methods}
    assert open_ == listed


def test_what_a_visitor_is_refused_answers_404(reviewer: TestClient) -> None:
    """A throwaway account watches the free films and keeps its own list and language, and that is all."""
    _look(reviewer)
    for method, path in [
        ("GET", "/api/entertainment/releases/movie/tt1254207"), ("GET", "/api/smart-get"), ("POST", "/api/smart-get"),
        ("GET", "/api/ready-ahead"), ("GET", "/api/providers"), ("GET", "/api/catalogs"), ("POST", "/api/uploads"),
        ("POST", "/api/torrents/upload"), ("POST", "/api/torrents/magnet"), ("POST", "/api/library/scan"),
        ("GET", "/api/admin/settings"), ("GET", "/api/admin/activity"), ("POST", "/api/invites/abc"),
        ("POST", "/api/auth/tv/approve"), ("GET", "/api/auth/tv/abc"), ("POST", "/api/auth/device/start"),
        ("DELETE", "/api/auth/devices/1"), ("POST", "/api/auth/recover"), ("PUT", "/api/follows/tt1254207"),
        ("PUT", "/api/media/1"), ("POST", "/api/media/1/subtitles"), ("POST", "/api/system/restart"),
        ("GET", "/api/admin/accounts"), ("POST", "/api/admin/accounts"), ("GET", "/api/admin/invites"),
        ("POST", "/api/admin/invites"), ("DELETE", "/api/admin/accounts/ann"), ("PUT", "/api/admin/settings"),
        ("POST", "/api/auth/password"), ("POST", "/api/auth/switch"), ("POST", "/api/setup"),
        ("POST", "/api/torrents"), ("DELETE", "/api/torrents/abc"), ("GET", "/api/search"), ("GET", "/api/sources"),
        ("DELETE", "/api/media/1"), ("GET", "/api/auth/devices"), ("GET", "/api/caretaker"),
    ]:
        resp = reviewer.request(method, path)
        assert (resp.status_code, resp.json()["detail"]) == (404, demo.NOT_IN_DEMO), (method, path)
    assert reviewer.get("/api/torrents").json()["torrents"] == []


def test_a_visitor_reads_nobodys_name_and_nothing_of_the_server(reviewer: TestClient) -> None:
    """Every page a visitor can read: no other visitor, not the reviewer, not the administrator, no address, no path."""
    state = reviewer.app.state.cs  # type: ignore[attr-defined]
    film = _film(reviewer)
    media = film.split("/")[3]
    other = _look(reviewer)
    assert reviewer.put(f"/api/playback/{media}", json={"position": 60, "duration": 600}).status_code < 300
    me = _look(reviewer)
    settings = state.settings
    secrets = [other, DEMO_USER, f'"{settings.admin_username}"', "demo.invalid", "10.239.", "127.0.0.1", "192.168.",
               str(settings.data_dir), *map(str, settings.media_roots), str(settings.demo_seed_dir), "/data/", "ts.net"]
    asked = 0
    for path, *how in map(str.split, GUEST_ROUTES.strip().splitlines()):
        path = re.sub(r"\{(media_id|kind|identity|imdb)\}",
                      lambda m: {"media_id": media, "kind": "movie"}.get(m[1], "tt1254207"), path)
        if "GET" not in how or "{" in path or path.endswith(("/stream", "/transcode", "/hls")):
            continue
        resp = reviewer.get(path, params={"q": "sintel"} if path.endswith("/suggest") else None)
        asked += 1
        said = resp.text.replace('"admin":', "") + str(dict(resp.headers))
        assert not [secret for secret in secrets if secret in said], path
    assert asked > 40 and reviewer.get("/api/auth/session").json()["username"] == me


def test_look_around_is_rate_limited_like_a_sign_in(make_client: Callable[[Settings], TestClient],
                                                    quiet_demo: Settings) -> None:
    _accounts(quiet_demo, True)
    client = make_client(quiet_demo.model_copy(update={"rate_limit_login_per_minute": 3}))
    codes = []
    for _ in range(5):
        client.cookies.clear()
        codes.append(client.post("/api/auth/demo", json={}).status_code)
    assert codes == [200, 200, 200, 429, 429]


def _ask(transport: httpx.AsyncBaseTransport, url: str, method: str = "GET") -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=transport) as client:
            return await client.request(method, url)
    return asyncio.run(go())


def test_the_seed_answers_cinemeta_from_the_free_films_alone(seed_dir: Path) -> None:
    seed = demo.Seed.load(seed_dir)
    t = demo.SeedTransport(seed)
    assert [m["id"] for m in seed.metas] == ["tt1254207", "tt1727587", "tt13716914"]  # FILMS order
    assert _ask(t, "https://v3-cinemeta.strem.io/meta/movie/tt1254207.json").json()["meta"]["name"] == "Big Buck Bunny"
    # The page of each film ends with its licence and credit
    about = {m["id"]: m["description"] for m in seed.metas}
    assert about["tt1254207"].startswith("Big Buck Bunny, a free film. Free film: ") and "CC BY" in about["tt1254207"]
    assert about["tt13716914"].endswith("Free film: CC BY 4.0 · © Blender Foundation · studio.blender.org/coffee-run.")
    assert _ask(t, f"https://v3-cinemeta.strem.io/meta/movie/{COPYRIGHTED}.json").status_code == 404
    assert _ask(t, "https://v3-cinemeta.strem.io/meta/series/tt1254207.json").status_code == 404
    top = "https://cinemeta-catalogs.strem.io/top/catalog/movie/top"
    assert [m["id"] for m in _ask(t, f"{top}.json").json()["metas"]] == list(SEEDED)
    assert [m["id"] for m in _ask(t, f"{top}/genre=Comedy.json").json()["metas"]] == ["tt1254207", "tt13716914"]
    assert _ask(t, f"{top}/genre=Comedy&skip=50.json").json()["metas"] == []
    assert _ask(t, "https://cinemeta-catalogs.strem.io/top/catalog/series/top.json").json()["metas"] == []
    found = _ask(t, "https://v3-cinemeta.strem.io/catalog/movie/top/search=big%20bunny.json").json()["metas"]
    assert [m["id"] for m in found] == ["tt1254207"]
    assert _ask(t, "https://v3-cinemeta.strem.io/catalog/movie/top/search=shawshank.json").json()["metas"] == []


def test_the_seed_serves_its_artwork_and_nothing_outside_its_folder(seed_dir: Path) -> None:
    t = demo.SeedTransport(demo.Seed.load(seed_dir))
    resp = _ask(t, POSTER)
    assert resp.content == PNG and resp.headers["content-type"] == "image/png"
    with pytest.raises(httpx.ConnectError):
        _ask(t, "https://example.org/escape")


@pytest.mark.parametrize("url", [
    "https://images.metahub.space/poster/small/tt0111161/img",
    "https://archive.org/download/BigBuckBunny_124/x.mp4",
    "https://api.themoviedb.org/3/movie/1",
    "http://rackett:9117/api",
    "https://v3-cinemeta.strem.io/catalog/movie/top.json",  # a POST below; a GET of an unknown list shape
])
def test_anything_else_never_leaves_the_box(seed_dir: Path, url: str) -> None:
    t = demo.SeedTransport(demo.Seed.load(seed_dir))
    with pytest.raises(httpx.ConnectError):
        _ask(t, url, "POST")
    assert t.refused == 1


def test_the_empty_qbittorrent_reads_empty_and_refuses_every_change() -> None:
    t = demo.EmptyQbitTransport()
    assert _ask(t, "http://demo.invalid:9/api/v2/torrents/info").json() == []
    assert _ask(t, "http://demo.invalid:9/api/v2/transfer/info").json()["dl_info_speed"] == 0
    assert _ask(t, "http://demo.invalid:9/api/v2/torrents/add", "POST").status_code == 403
    assert _ask(t, "http://demo.invalid:9/api/v2/app/setPreferences", "POST").status_code == 403


# ------------------------------------------------------------------------------------------------- the whole demo

def test_browse_and_search_show_only_free_films(reviewer: TestClient) -> None:
    page = reviewer.get("/api/entertainment/catalog").json()
    ids = {t["id"] for t in page["items"]}
    assert ids and ids <= set(SEEDED)
    assert {t["id"] for t in reviewer.get("/api/entertainment/catalog?genre=Comedy").json()["items"]} \
        <= {"tt1254207", "tt13716914"}
    assert {t["id"] for t in reviewer.get("/api/entertainment/catalog?q=sintel").json()["items"]} == {"tt1727587"}
    for q in ("shawshank", "the godfather"):
        assert all(t["id"] in SEEDED for t in reviewer.get(f"/api/entertainment/catalog?q={q}").json()["items"])


def test_a_genre_with_no_free_film_is_an_empty_page_not_an_error(reviewer: TestClient) -> None:
    resp = reviewer.get("/api/entertainment/catalog?genre=Horror")
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []


def test_a_copyrighted_title_is_never_shown(reviewer: TestClient) -> None:
    assert reviewer.get(f"/api/entertainment/title/movie/{COPYRIGHTED}").status_code == 404
    assert reviewer.get(f"/api/entertainment/releases/movie/{COPYRIGHTED}").status_code == 404
    assert reviewer.get("/api/entertainment/title/movie/tt1254207").json()["title"] == "Big Buck Bunny"


def test_the_free_films_list_answers(reviewer: TestClient) -> None:
    films = reviewer.get("/api/free").json()
    assert {f["id"] for f in films["films"]} == {f.imdb for f in TITLES}


def test_a_review_session_asks_nothing_outside_the_seed(reviewer: TestClient) -> None:
    """Home, Browse, a genre, search, suggestions, a title, its availability, the free list, the status page: every
    outbound request the server makes is answered from the seed (none refused, so none would have left the box)."""
    for path in ("/api/entertainment/recommendations", "/api/entertainment/catalog", "/api/entertainment/genres",
                 "/api/entertainment/catalog?genre=Animation", "/api/entertainment/catalog?q=bunny",
                 "/api/entertainment/suggest?q=bun", "/api/entertainment/title/movie/tt1254207",
                 "/api/entertainment/availability/movie/tt1254207", "/api/entertainment/watchlist", "/api/free",
                 "/api/system/status"):
        assert reviewer.get(path).status_code == 200, path
    assert _transport(reviewer).refused == 0


def test_home_is_an_ordinary_one_and_never_mentions_downloads(reviewer: TestClient) -> None:
    home = reviewer.get("/api/entertainment/recommendations").json()
    assert home["hero"] and "setup" not in home  # day 48: a film, not a notice
    words = json.dumps(home).lower()
    assert "download" not in words and "vpn" not in words and "ask whoever" not in words
    assert not home.get("free")  # no film is saved here (the seed's are), and none is offered to fetch


def test_a_member_off_the_demo_is_still_told_whom_to_ask() -> None:
    from app import freefilms
    free = {"films": [{"id": "tt1254207", "title": "Big Buck Bunny"}]}
    hero = freefilms.setup_hero({"actions": []}, free, False)
    assert "ask whoever runs Static" in hero["text"]


def test_start_up_makes_every_seeded_picture_once(make_client: Callable[[Settings], TestClient],
                                                  demo_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reviewer's first Home shows posters made on this box: the seed's pictures go to the household folder at
    start-up (a miss would 307 the browser to the picture's own site)."""
    asked: list[list[str]] = []
    monkeypatch.setattr(demo.artwork, "prewarm_household", lambda _state, urls: asked.append(list(urls)) or True)
    make_client(demo_settings)
    assert asked == [[POSTER]]  # the escape entry was never loaded, so it is never made either


def test_off_makes_no_demo_pictures(make_client: Callable[[Settings], TestClient], settings: Settings,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[object] = []
    monkeypatch.setattr(demo.artwork, "prewarm_household", lambda *a: asked.append(a) or True)
    assert demo.prewarm(make_client(settings).app.state.cs) is False
    assert asked == []


# ----- the deployment: the Compose file (text only: CI has no yaml module; nothing here starts Docker)
DEMO_COMPOSE = Path(__file__).parents[1] / "deployment" / "demo" / "docker-compose.yml"


def test_the_demo_app_has_no_way_out_of_its_box() -> None:
    """The app is on `inside` alone: internal (no route out) and with no host address on its bridge (the isolation probe
    reached the host's KDE Connect at 10.239.0.1:1716 before inhibit_ipv4). Only the door is published, on 127.0.0.1."""
    text = DEMO_COMPOSE.read_text()
    services = text.split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0]
    app, door = services.split("\n  door:\n", 1)
    networks = text.split("\nnetworks:\n", 1)[1]
    inside = networks.split("  inside:\n", 1)[1].split("\n  edge:\n", 1)[0]
    assert "internal: true" in inside and "com.docker.network.bridge.inhibit_ipv4: 'true'" in inside
    assert "ports:" not in app and "edge" not in app and "network_mode" not in app
    assert "CLEARSTREAM_DEMO: 'true'" in app and "read_only: true" in app and "- ALL" in app
    assert "- 127.0.0.1:${DEMO_PORT:?}:8080" in door
    for family in ("clearstream_backend", "qbittorrent:", "gluetun", "/srv/", "/mnt/", "docker.sock"):
        assert family not in text, family


DOOR_CONF = DEMO_COMPOSE.with_name("door.conf")


def test_the_door_caps_every_film_download_and_nothing_else() -> None:
    """The stream caps (2 a person, 24 in all, 160 KB/s after 1 MB) are on a film's bytes: direct play's /stream,
    /transcode and the HLS pieces. Not on the details, pictures or resume point (/api/playback/ID is JSON), which a
    player asks for while its two downloads run. Day 39: the bare /api/media list once got nginx's own 301."""
    text = DOOR_CONF.read_text()
    block = "^/api/media/" + text.split("location ~ ^/api/media/", 1)[1].split("}", 1)[0]
    films = re.compile(block.split(" {", 1)[0])
    assert "limit_conn media_all 24;" in block and "limit_conn media_person 2;" in block
    assert "limit_rate_after 1m;" in block and "limit_rate 160k;" in block
    for path in ("/api/media/12/stream", "/api/media/12/transcode", "/api/media/hls/abc/index.m3u8",
                 "/api/media/hls/abc/seg-3.m4s"):
        assert films.match(path), path
    for path in ("/api/media", "/api/media/12", "/api/media/12/playback-info", "/api/media/12/poster",
                 "/api/media/12/trickplay/a/b.jpg", "/api/media/hls/abc/stats", "/api/playback/12",
                 "/api/playback/next-up"):
        assert not films.match(path), path
    assert "location /api/media/" not in text and "absolute_redirect off;" in text
    for path, zone in (("/api/auth/login", "signin"), ("/api/auth/demo", "look")):
        assert f"limit_req zone={zone} " in text.split(f"location = {path} ", 1)[1].split("}", 1)[0], path


def test_one_home_is_one_person_at_the_door() -> None:
    """A phone has a whole /64 of IPv6 addresses and changes them at will: the door's limits count the /64."""
    rules = re.findall(r'"~(\S+)"\s+\$(\w+);', DOOR_CONF.read_text().split("map $visitor $person {", 1)[1].split("    }\n", 1)[0])
    assert len(rules) == 2

    def person(address: str) -> str:
        for pattern, name in rules:
            if found := re.search(pattern.replace("(?<", "(?P<"), address):
                return found.group(name)
        return address

    assert person("2001:db8:1:2:a:b:c:d") == person("2001:db8:1:2:ffff::9") != person("2001:db8:1:3:a:b:c:d")
    assert person("2001:db8:1::5") == person("2001:db8:1::6") != person("2001:db8:2::5")
    assert person("203.0.113.9") == "203.0.113.9"


def test_the_demo_never_learns_a_visitors_address() -> None:
    """The app writes the address it is given into its access log, so the door gives it a made-up one: 256 addresses
    nobody has (kept for documentation), from its last digits. The door's own limits still use the real one, in memory."""
    text = DOOR_CONF.read_text()
    assert "proxy_set_header X-Forwarded-For $masked;" in text and "access_log off;" in text
    assert not re.search(r"proxy_set_header [^;]*\$(person|visitor|remote_addr|http_cf_connecting_ip)", text)
    rules = re.findall(r'"~(\S+)"\s+(\S+);', text.split("map $visitor $masked {", 1)[1].split("}\n", 1)[0])
    assert len(rules) == 2

    def masked(address: str) -> str:
        for pattern, answer in rules:
            if found := re.search(pattern.replace("(?<", "(?P<"), address):
                name, value = next(iter(found.groupdict().items()))
                return str(answer).replace(f"${name}", value)
        return "192.0.2.0"

    for address, told in (("203.0.113.9", "192.0.2.9"), ("2001:db8:1::abcd", "2001:db8:0:1::"), ("fe80::abc", "192.0.2.0"),
                          ("2a02:4780:75:6782::1", "2001:db8:0:75::"), ("2a02:4780:75:1::9", "2001:db8:0:75::"),
                          ("2a02:4780:ab12::1", "2001:db8:0:12::"), ("::7", "192.0.2.0"), ("::ffff:198.51.100.77", "192.0.2.77"), ("2606:4700::", "192.0.2.0"),
                          ("junk", "192.0.2.0")):
        assert masked(address) == told, address
    # (the app counts by address_key, a whole /64 for IPv6: two networks must stay two there)
    assert address_key(masked("2a02:4780:75::1")) != address_key(masked("2a02:4780:76::1"))


def test_a_busy_day_ends_the_demo_and_only_the_demo(tmp_path: Path) -> None:
    """host.sh traffic adds up what left the host. Past the day's limit the app is told to let visitors rest (the
    reviewer carries on); past the last one it closes the demo's name, never the website's. The next day both are open
    again. It never touches the door a person opens or closes by hand."""
    script = (SEED_FILES / "host.sh").read_text()
    front = (DEMO_COMPOSE.parent / "host" / "front.conf").read_text()
    website, demo = front.split("server_name demo.@DOMAIN@;")[0], front.split("server_name demo.@DOMAIN@;")[-1]
    assert "demo-spent" in demo and "demo-spent" not in website
    counter, doors, count = tmp_path / "tx_bytes", tmp_path / "doors", tmp_path / "state" / "traffic"
    data = tmp_path / "data"
    doors.mkdir()
    (doors / "demo").touch()
    step = "step_traffic() {" + script.split("\nstep_traffic() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
    step = step.replace('"/sys/class/net/$nic/statistics/tx_bytes"', f'"{counter}"')

    def run(sent: int, day: str) -> list[str]:
        counter.write_text(f"{sent}\n")
        bash = (f"set -euo pipefail; date() {{ echo {day}; }}; ip() {{ echo 'default via 192.0.2.1 dev eth0'; }}; "
                'runuser() { [[ "$1 $2 $3" == "-u static --" ]] && "${@:4}"; }; '
                f"WHO=static; REST={data}; DOORS={doors}; COUNT={count}; DAY_BYTES=800; STOP_BYTES=1000\n{step}step_traffic")
        subprocess.run(["bash", "-c", bash], check=True, capture_output=True, timeout=20)  # noqa: S603, S607
        return sorted(path.name for folder in (doors, data) if folder.is_dir() for path in folder.iterdir())

    assert run(5000, "2026-12-26") == ["demo"], "what was sent before the first count is not today's"
    assert run(5700, "2026-12-26") == ["demo"]
    assert run(5900, "2026-12-26") == ["demo"] and not data.exists(), "no demo installed: nothing to tell"
    data.mkdir()
    assert run(5900, "2026-12-26") == ["demo", "visitors-rest"]
    assert run(100, "2026-12-26") == ["demo", "demo-spent", "visitors-rest"], "a restart sets the card's count to 0; 900 + 100"
    assert run(200, "2026-12-27") == ["demo"], "a new day"
    (doors / "demo").unlink()
    assert run(300, "2026-12-27") == [], "closed by hand stays closed"


def test_the_demo_has_no_public_address_until_it_is_given_one() -> None:
    """No hostname is written down anywhere: DEMO_ORIGIN (demo.sh env) names it, and without it the app accepts a
    sign-in from this machine only. The door answers any name, because the app checks the origin itself."""
    origins = re.search(r"CLEARSTREAM_PUBLIC_ORIGINS: (\S+)", DEMO_COMPOSE.read_text())
    assert origins and origins.group(1) == "${DEMO_ORIGIN:+${DEMO_ORIGIN:-},}http://127.0.0.1:${DEMO_PORT:?}"
    assert "server_name _;" in DOOR_CONF.read_text()


def test_the_demos_tunnel_is_its_own_and_needs_its_own_token() -> None:
    """The review demo never rides on the family's tunnel, and installing the unit alone can't open anything."""
    text = DEMO_COMPOSE.with_name("clearstream-demo-tunnel.service").read_text()
    token = "%h/.config/clearstream-demo/tunnel.token"
    assert f"ConditionPathExists={token}" in text and f"run --token-file {token}" in text
    assert "enable --now clearstream-demo-tunnel" not in (SEED_FILES / "demo.sh").read_text()


# ----- the seed itself: its words and pictures come from Git, each with a source and a licence that lets us show it
SEED_FILES = Path(__file__).parents[1] / "scripts" / "demo"


def test_the_demo_shows_only_what_its_owner_gives_away_everywhere() -> None:
    """The demo is open to the whole world, so "public domain in the US" is not enough (lead, 26 December)."""
    for film in (*FILES, SERIES):
        assert re.fullmatch(r"CC BY( [34]\.0)?", film.licence), film.title  # Share Alike or No Derivatives: not here
        assert "Blender Foundation" in film.credit and film.page.startswith("https://"), film.title
        assert "archive.org" not in film.page, film.title


def test_every_demo_picture_is_a_still_of_its_own_film() -> None:
    """App Review, and anybody, may ask by what right a picture is shown (guideline 2.3.9): films.json answers."""
    films = json.loads((SEED_FILES / "films.json").read_text(encoding="utf-8"))
    assert sorted(films) == sorted(f.imdb for f in TITLES)
    for imdb, about in films.items():
        for picture in (about["poster"], about["backdrop"]):
            assert picture["at"] > 0 and set(picture) <= {"at", "file"}, imdb
            assert picture.get("file") in {None, *(e.file for e in EPISODES)}, imdb
    assert {p.name for p in (SEED_FILES / "art").iterdir()} == \
        {f"{f.imdb}-{kind}.jpg" for f in TITLES for kind in ("poster", "backdrop")}


def test_the_seed_is_made_from_git_and_the_demo_can_serve_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``--skip-films`` asks nothing of the internet; what an older seed held is no longer there afterwards."""
    from scripts.demo import seed as builder

    old = [tmp_path / "art" / "tt0063350-poster.jpg", tmp_path / "meta" / "tt0063350.json",
           tmp_path / "free-films" / "Night of the Living Dead (1968).mp4"]
    for path in old:
        path.parent.mkdir()
        path.write_bytes(b"old")
    (tmp_path / "art" / "index.json").write_text(json.dumps({POSTER: {"file": "old.png", "type": "image/png"}}))
    assert builder.main(["--out", str(tmp_path), "--skip-films"]) == 0
    said = json.loads(capsys.readouterr().out)
    assert (said["metas"], said["images"], said["missing"]) == (len(TITLES), 4 * len(TITLES), {})
    assert sorted(said["removed"]) == sorted(p.name for p in old) and not any(p.exists() for p in old)
    seed = demo.Seed.load(tmp_path)
    assert [m["id"] for m in seed.metas] == [f.imdb for f in TITLES]
    assert (tmp_path / "free-films" / "Sintel (2010).en.srt").is_file()
    assert "old.png" not in (tmp_path / "art" / "index.json").read_text()
    # The show has its card, and its page lists the episodes the seed makes
    t = demo.SeedTransport(seed)
    shows = _ask(t, "https://cinemeta-catalogs.strem.io/top/catalog/series/top.json").json()["metas"]
    assert [m["id"] for m in shows] == [SERIES.imdb]
    show = _ask(t, f"https://v3-cinemeta.strem.io/meta/series/{SERIES.imdb}.json").json()["meta"]
    assert [(v["season"], v["episode"], v["title"]) for v in show["videos"]] == \
        [(e.season, e.episode, e.title) for e in EPISODES]


def test_home_opens_with_a_bright_film() -> None:
    """Every title is in the library there, so Home's hero is one of the shelf's first three (d20_pickup.cjs)."""
    assert [f.title for f in FILMS[:3]] == ["Big Buck Bunny", "Spring", "Sintel"]


def test_a_film_is_made_once_and_made_again_if_it_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.demo import seed as builder

    film = FILMS[0]
    films = tmp_path / "free-films"
    films.mkdir()
    (films / film.file_name).write_bytes(b"made")
    (tmp_path / "made.json").write_text(json.dumps({film.file_name: {
        "size": 4, "sha1": builder.sha1_of(films / film.file_name),
        "how": [film.sha1, *builder.ENCODE, *builder.SOUND]}}))
    asked: list[str] = []

    def fetch(_http: object, film: DemoFilm, _part: Path) -> str:
        asked.append(film.title)
        return "the source answered 503"

    monkeypatch.setattr(builder, "fetch", fetch)
    monkeypatch.setattr(builder.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    with httpx.Client() as http:
        assert builder.make(http, film, films, None) is None and asked == []
        with monkeypatch.context() as other:
            other.setattr(builder, "ENCODE", ("-b:v", "1"))  # other settings make it again too
            assert builder.make(http, film, films, None) == "the source answered 503" and len(asked) == 1
        (films / film.file_name).write_bytes(b"cut!")
        assert builder.make(http, film, films, None) == "the source answered 503" and len(asked) == 2
        source = tmp_path / "sources"  # a file of ours in ``--from`` that isn't the one we checked is not used
        source.mkdir()
        (source / film.file).write_bytes(b"something else")
        assert "differs" in str(builder.make(http, film, films, source)) and len(asked) == 2
    assert (films / film.file_name).read_bytes() == b"cut!"  # a failed remake leaves what was there
