"""PR A, "a film link ends when it should" (docs/notes/security/link-ends.md; the 12-28 security read, F1-F3, F5,
F8, F9). A film's playback token (its ``?playback_token=`` link: AirPlay, a shared TV, the player) ends with what it
was handed out under, and opens only what it is for.

F1: a sign-in that expired and was purged ends its links; deleting, disabling, a password reset and signing an account
out everywhere end every film of that account, by name. F2: a new ratings level ends the films it forbids. F3: a link
born on the plain-HTTP home door opens nothing on the internet door. F5: the site guard lets a token through only for
a GET of a file the token opens, with one token. F8: a switch of account ends that sign-in's links (decided 12-28).
F9: a revoked film is out of both tables, its fragment in the making is not served.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from app import middleware, ratings, vod
from app.routers import media
from tests.helpers import screen
from tests.test_accounts import MEMBER_PASSWORD, create, member
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

URL = "/api/media/{mid}/hls?native_vod=true&force=true"


@pytest.fixture
def house(mkv_client):  # noqa: F811
    """The administrator, a member signed in on their phone, their film started there, and a cookie-less receiver."""
    admin, mid = mkv_client
    create(admin)
    rowan = member(admin)
    tv = screen(admin)
    sid = rowan.get(URL.format(mid=mid)).json()["session"]
    movie = vod.get(sid)
    assert movie is not None
    try:
        yield admin, rowan, tv, mid, movie
    finally:
        for client in (rowan, tv):
            client.__exit__(None, None, None)
        vod._sessions.clear()
        vod._parked.clear()
        vod._reaper = None


def plays(tv: Any, movie: vod.VodSession) -> int:
    return tv.get(f"/api/media/hls/{movie.id}/index.m3u8", params={"playback_token": movie.token}).status_code


def test_a_link_plays_as_before(house) -> None:
    """The living room: the receiver plays it; another person's sign-in and a park and its revival change nothing."""
    admin, rowan, tv, _mid, movie = house
    assert plays(tv, movie) == 200
    create(admin, "sister")
    member(admin, "sister").__exit__(None, None, None)  # a sign-in purges expired rows: none of theirs
    assert plays(tv, movie) == 200, "nobody's sign-in ended"
    assert rowan.post(f"/api/media/hls/{movie.id}/park").status_code == 204 and movie.id in vod._parked
    assert plays(tv, movie) == 200 and vod.get(movie.id) is not None, "the token revives it, as before"


def test_f1_an_expired_sign_in_purged_by_another_ends_its_links(house) -> None:
    """Fails before: the purge at someone else's sign-in took the row without telling anyone; the link played on."""
    admin, _brother, tv, _mid, movie = house
    with admin.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE sessions SET expires_at = ? WHERE username = 'rowan'", (time.time() - 60,))
    assert plays(tv, movie) == 200, "a token isn't its sign-in: it still plays until the row goes"
    create(admin, "sister")
    member(admin, "sister").__exit__(None, None, None)
    assert plays(tv, movie) == 401 and vod.get(movie.id) is None and movie.id not in vod._parked


@pytest.mark.parametrize("how", ["delete", "disable", "password", "sign-out"])
def test_f1_an_account_ended_ends_every_film_of_it_by_name(house, how: str) -> None:
    """Fails before: only the sign-ins whose rows were deleted ended theirs. A film whose sign-in row is already gone
    (purged, as above, here: a digest no row names) played on after the account was deleted, disabled, given a new
    password or signed out everywhere."""
    admin, _brother, tv, _mid, movie = house
    movie.owner = "f" * 64  # no sign-in row names it any more
    asked = {"delete": lambda: admin.delete("/api/admin/accounts/rowan"),
             "disable": lambda: admin.patch("/api/admin/accounts/rowan", json={"disabled": True}),
             "password": lambda: admin.patch("/api/admin/accounts/rowan", json={"password": MEMBER_PASSWORD + "x"}),
             "sign-out": lambda: admin.post("/api/admin/accounts/rowan/sign-out")}[how]()
    assert asked.status_code == 204, asked.text
    assert plays(tv, movie) == 401 and vod.get(movie.id) is None and movie.id not in vod._parked


def test_f1_a_parked_film_of_an_ended_account_never_revives(house) -> None:
    admin, rowan, tv, _mid, movie = house
    assert rowan.post(f"/api/media/hls/{movie.id}/park").status_code == 204
    movie.owner = "f" * 64
    assert admin.post("/api/admin/accounts/rowan/sign-out").status_code == 204
    assert movie.id not in vod._parked and plays(tv, movie) == 401


def test_f2_a_lower_level_ends_the_films_it_forbids(house) -> None:
    """Fails before: the level changed and the film (and its parked twin) played on by its link and by the cookie."""
    admin, _brother, tv, _mid, movie = house
    got = admin.patch("/api/admin/accounts/rowan", json={"ratings": "kids"})
    assert got.status_code == 204, got.text
    assert plays(tv, movie) == 401 and vod.get(movie.id) is None, "an unrated file is above Kids (fail closed)"


def test_f2_a_level_that_still_allows_the_film_ends_nothing(house, monkeypatch) -> None:
    admin, _brother, tv, _mid, movie = house
    monkeypatch.setattr(ratings, "allowed", lambda _state, _who, _identity: True)
    assert admin.patch("/api/admin/accounts/rowan", json={"ratings": "teens"}).status_code == 204
    assert plays(tv, movie) == 200 and vod.get(movie.id) is movie


def test_f2_a_parked_film_above_the_new_level_ends_too(house) -> None:
    admin, rowan, tv, _mid, movie = house
    assert rowan.post(f"/api/media/hls/{movie.id}/park").status_code == 204
    assert admin.patch("/api/admin/accounts/rowan", json={"ratings": "kids"}).status_code == 204
    assert movie.id not in vod._parked and plays(tv, movie) == 401


def test_f3_a_home_door_link_opens_nothing_on_the_internet_door(house, monkeypatch) -> None:
    """Fails before: a link started on the plain-HTTP LAN port (PT-65: its cookie is refused on HTTPS) played over
    the internet door by its token alone."""
    _admin, _brother, tv, _mid, movie = house
    movie.lan = True  # as a start on the home door sets it (below)
    assert plays(tv, movie) == 401, "asked on the internet door"
    monkeypatch.setattr(media, "lan_http", lambda _request, _settings: True)
    assert plays(tv, movie) == 200, "on the home door it plays"


def test_f3_a_start_on_the_home_door_marks_its_film(mkv_client, monkeypatch) -> None:  # noqa: F811
    admin, mid = mkv_client
    monkeypatch.setattr(media, "lan_http", lambda _request, _settings: True)
    try:
        sid = admin.get(URL.format(mid=mid)).json()["session"]
        assert vod.get(sid).lan is True  # type: ignore[union-attr]
        # Never monkeypatch.undo() here: it would undo mkv_client's stand-in ffprobe too (12-29 rented red: the second
        # start then needed the machine's own ffmpeg).
        assert admin.delete(f"/api/media/hls/{sid}").status_code == 204
        monkeypatch.setattr(media, "lan_http", lambda _request, _settings: False)
        other = admin.get(URL.format(mid=mid))
        assert other.status_code == 200, other.text
        assert other.json()["session"] != sid and not vod.get(other.json()["session"]).lan  # type: ignore[union-attr]
    finally:
        vod._sessions.clear()
        vod._parked.clear()
        vod._reaper = None


def _scope(movie: vod.VodSession, name: str = "index.m3u8", method: str = "GET", query: str | None = None) -> dict:
    query = f"playback_token={movie.token}" if query is None else query
    return {"type": "http", "method": method, "path": f"/api/media/hls/{movie.id}/{name}",
            "query_string": query.encode(), "headers": []}


def test_f5_the_site_guard_passes_a_token_only_for_its_files(house) -> None:
    """Fails before: any method and any path below the session (/stats, /park, /back, a DELETE) passed, and of two
    tokens the guard read the first while the route read the last, then ran on the cookie."""
    *_, movie = house
    passes = middleware._plays_with_token
    for name in ("index.m3u8", "init00000.mp4", "seg00001.m4s", "master.m3u8", "subs/eng-1.m3u8", "subs/eng-1/3.vtt"):
        assert passes(_scope(movie, name)), name
    for name in ("stats", "park", "back", "seg1.m4s", "subs/../x.vtt", "index.m3u8/x", "x"):
        assert not passes(_scope(movie, name)), name
    for method in ("POST", "DELETE", "PUT", "HEAD"):
        assert not passes(_scope(movie, method=method)), method
    assert not passes(_scope(movie, query=f"playback_token={movie.token}&playback_token=x"))
    assert not passes(_scope(movie, query=f"playback_token=x&playback_token={movie.token}"))
    assert not passes(_scope(movie, query="playback_token=x"))


def test_f5_two_tokens_never_open_a_file(house) -> None:
    _admin, _brother, tv, _mid, movie = house
    got = tv.get(f"/api/media/hls/{movie.id}/index.m3u8?playback_token={movie.token}&playback_token={movie.token}")
    assert got.status_code == 401


def test_f5_a_same_site_page_gets_no_cookie_request_through_by_a_token(house) -> None:
    """Fails before: a same-site page (another *.ts.net host) passed the guard with the token on /stats, and with a
    second, wrong token on the playlist, and the route ran on the signed-in viewer's cookie."""
    _admin, rowan, _tv, _mid, movie = house
    same_site = {"Sec-Fetch-Site": "same-site"}
    stats = rowan.get(f"/api/media/hls/{movie.id}/stats", params={"playback_token": movie.token}, headers=same_site)
    two = rowan.get(f"/api/media/hls/{movie.id}/index.m3u8?playback_token={movie.token}&playback_token=x",
                      headers=same_site)
    assert (stats.status_code, two.status_code) == (403, 403)
    one = rowan.get(f"/api/media/hls/{movie.id}/index.m3u8", params={"playback_token": movie.token},
                      headers=same_site)
    assert one.status_code == 200, "its own file with its own token still plays (a receiver's own ask)"


def test_f8_a_switch_of_account_ends_that_sign_in_s_links(house) -> None:
    """Fails before: "Someone else…" (and a switch) parked the sign-in, whose cookie then failed, while its link
    played on. Decided 12-28: switching accounts ends that sign-in's links, always."""
    _admin, rowan, tv, _mid, movie = house
    assert rowan.post("/api/auth/add").status_code == 200
    assert plays(tv, movie) == 401 and vod.get(movie.id) is None


@pytest.mark.anyio
async def test_f9_a_revoked_film_is_ended_at_once(anyio_backend, tmp_path) -> None:
    """Fails before: revoke only set ``expires``: the session stayed in the table with its encoder and its waiting
    fragments until the idle limit."""
    movie = vod.VodSession("rev-1", tmp_path / "film.mkv", {}, 0, tmp_path, (0.0, 6.0, 12.0), 0.0, (0.0, 6.0),
                           owner="a" * 64, account="ellis")
    parked = vod.VodSession("rev-2", tmp_path / "film.mkv", {}, 0, tmp_path, (0.0, 6.0, 12.0), 0.0, (0.0, 6.0),
                            owner="a" * 64, account="ellis")
    other = vod.VodSession("rev-3", tmp_path / "film.mkv", {}, 0, tmp_path, (0.0, 6.0, 12.0), 0.0, (0.0, 6.0),
                           owner="b" * 64, account="dad")
    vod._sessions.update({movie.id: movie, other.id: other})
    vod._parked[parked.id] = parked
    try:
        vod.revoke({"a" * 64})
        assert movie.id not in vod._sessions and parked.id not in vod._parked and movie.closed and parked.closed
        assert vod.get(other.id) is other and not other.closed, "another sign-in's film plays on"
        assert vod.revive(parked.id, token=parked.token) is None
    finally:
        vod._sessions.clear()
        vod._parked.clear()


def test_f9_a_fragment_made_while_its_link_ended_is_not_served(house, monkeypatch) -> None:
    _admin, _brother, tv, _mid, movie = house
    made = vod.file

    async def file(session: vod.VodSession, name: str, **kwargs: Any) -> bytes:
        vod.revoke({session.owner})  # the sign-out lands while the fragment is made
        return b"\x00" * 16

    monkeypatch.setattr(vod, "file", file)
    got = tv.get(f"/api/media/hls/{movie.id}/seg00000.m4s", params={"playback_token": movie.token})
    assert got.status_code == 404 and got.content != b"\x00" * 16
    assert made is not file


def test_round2_a_film_past_its_token_life_still_plays_for_its_signed_in_viewer(house, monkeypatch) -> None:
    """Desk round 1 blocker: ``expires`` is start + 6 h and never moves; a paused player keeps the film on and the
    cookie still opens it. The fragment check after making it must end only a film ``_end_now`` ended."""
    _admin, phone, _tv, _mid, movie = house

    async def file(session: vod.VodSession, name: str, **kwargs: Any) -> bytes:
        return b"\x00" * 16

    monkeypatch.setattr(vod, "file", file)
    url = f"/api/media/hls/{movie.id}/seg00001.m4s"
    movie.expires = time.monotonic() - 1  # 6 h on
    late = phone.get(url, params={"playback_token": movie.token})
    assert late.status_code == 200, late.text
    assert late.content == b"\x00" * 16


def test_round2_a_purge_forgets_only_the_purged_sign_ins(house, monkeypatch) -> None:
    """Desk round 1 should-fix 2: every sign-in purges expired rows; that must not forget every viewer's sign-in."""
    admin, _brother, tv, _mid, movie = house
    auth = admin.app.state.cs.auth  # type: ignore[attr-defined]
    with admin.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE sessions SET expires_at = ? WHERE username = 'rowan'", (time.time() - 60,))
    forgot: list[int] = []
    monkeypatch.setattr(auth, "_forget_valid", lambda: forgot.append(1))
    create(admin, "sister")
    member(admin, "sister").__exit__(None, None, None)
    assert forgot == [], "a purge forgets the purged sign-ins only"
    assert movie.owner not in auth._valid and plays(tv, movie) == 401, "and the purged one's links end"


def test_round2_an_end_from_a_worker_thread_leaves_the_tables_to_the_loop(house) -> None:
    """Desk round 1 should-fix 1: a sign-out route runs in a worker thread while loop code walks the tables; the
    thread only marks the film ended (refused at once), and the loop takes it out."""
    import threading

    _admin, _brother, tv, _mid, movie = house
    worker = threading.Thread(target=vod.revoke, args=({movie.owner},))
    worker.start()
    worker.join()
    assert movie.expires == 0.0 and movie.closed, "ended for every reader at once"
    assert plays(tv, movie) == 401
    assert movie.id not in vod._sessions and movie.id not in vod._parked, "the loop took it out"
