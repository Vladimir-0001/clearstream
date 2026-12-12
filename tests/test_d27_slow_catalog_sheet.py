"""Day 27, user team F2 and F3 (docs/GET-AND-PLAY.md "Day 27: the sheet never waits on a slow catalog", docs/DOWNLOADS.md
"Day 27: Settings says when free space pauses it").

F2: with every catalog fetch 25 s late (the kit's ``slow.json``), a search result's sheet held Get & play for 22-23 s
under "Checking your library…". The library answer (``availability?library=true``), the full availability and the
film's release lookup each awaited the catalog's full title first, though a film's library match and lookup need only
its id, name and year, which the member's own search had just given. They now wait KNOWN_WAIT for the catalog, then go
on with the title as this member already knows it (its My List copy, a shared title-index entry, or its own searched
titles), never another member's. The catalog's answer goes on and fills the member's own caches.

F3: ready-ahead added nothing with less than ``min_free_bytes + RESERVE_BYTES`` free while Settings said "Getting your
list ready…". Settings now gets the server's sentence (``note``), which says so.

Privacy (card rule 9): the A/B test counts work (B's answer needed the catalog's fetch) with OWN_ACCOUNTS shrunk to 1,
so an ask that made or reordered a member's own store would evict A's searched titles."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import readyahead, titleindex
from app.entertainment import EntertainmentCatalog, Title, TitleKind
from app.routers import entertainment as routes
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture
from tests.test_releases import _meta

ID = "tt1375666"
META = f"v3-cinemeta.strem.io/meta/movie/{ID}.json"
SEARCH = "v3-cinemeta.strem.io/catalog/movie/top/search=Inception.json"
AVAIL = f"/api/entertainment/availability/movie/{ID}"
SLOW_S = 5.0
KNOWN_S = 0.3


def _slow_meta(answered: list[float]):
    """Cinemeta's title for Inception, answered after SLOW_S."""

    async def later() -> httpx.Response:
        await asyncio.sleep(SLOW_S)
        answered.append(time.monotonic())
        return httpx.Response(200, json=_meta(ID, "Inception", "movie", "2010"))

    return lambda request: later()


def _search(client: Any, upstream: Any) -> None:
    """The member's own search for "Inception": Cinemeta answers it at once (only its title is slow)."""
    upstream.routes[SEARCH] = lambda r: httpx.Response(200, json={"metas": [
        {"id": ID, "imdb_id": ID, "type": "movie", "name": "Inception", "releaseInfo": "2010"}]})
    found = client.get("/api/entertainment/catalog", params={"kind": "movie", "q": "Inception"})
    assert found.status_code == 200 and [i["id"] for i in found.json()["items"]] == [ID], found.text


def _timed(client: Any, path: str, **params: Any) -> tuple[int, httpx.Response]:
    start = time.monotonic_ns()
    response = client.get(path, params=params)
    return (time.monotonic_ns() - start) // 1_000_000, response


def test_a_slow_catalog_title_never_holds_the_sheet_s_library_answer_or_get_and_play(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S, raising=False)
    answered: list[float] = []
    upstream.routes[META] = _slow_meta(answered)
    _search(net.client, upstream)
    # Before: each of these waited the catalog's SLOW_S for the full title (the sheet's 22 s "Checking your library…").
    took, library = _timed(net.client, AVAIL, library="true")
    assert library.status_code == 200 and library.json()["partial"] is True, library.text
    assert took < 2500 and not answered, took
    took, full = _timed(net.client, AVAIL)
    assert full.status_code == 200 and full.json()["local"] == [], full.text
    assert took < 2500 and not answered, took
    took, lookup = _timed(net.client, URL, wait=3, play="true")
    assert lookup.status_code == 200 and lookup.json()["choices"], lookup.text
    assert took < 2500 and not answered, took
    # The catalog's answer went on and filled the member's own cache: the sheet's full title is then at hand.
    assert wait_until(lambda: answered, SLOW_S + 15)
    took, title = _timed(net.client, f"/api/entertainment/title/movie/{ID}")
    assert title.status_code == 200 and title.json()["title"] == "Inception" and took < 2500, took
    assert len([r for r in upstream.requests if r.url.path.endswith(f"/meta/movie/{ID}.json")]) == 1


def _count_details(monkeypatch) -> list[str | None]:
    """Each EntertainmentCatalog.detail call's account (the real call, its full signature)."""
    calls: list[str | None] = []
    original = EntertainmentCatalog.detail

    async def detail(self: EntertainmentCatalog, kind: TitleKind, identity: str, account: str | None = None) -> Title:
        calls.append(account)
        return await original(self, kind, identity, account)

    monkeypatch.setattr(EntertainmentCatalog, "detail", detail)
    return calls


def test_play_s_polls_join_the_member_s_title_read_instead_of_waiting_again(net, upstream, monkeypatch):  # noqa: F811
    # The gate's first run: every availability poll of Play's wait took 1.5-1.7 s while the catalog was out.
    monkeypatch.setattr(routes, "KNOWN_WAIT", 2.0, raising=False)
    answered: list[float] = []
    upstream.routes[META] = _slow_meta(answered)
    _search(net.client, upstream)
    calls = _count_details(monkeypatch)
    first, library = _timed(net.client, AVAIL, library="true")
    assert library.status_code == 200 and first >= 2000, first
    second, full = _timed(net.client, AVAIL)
    assert full.status_code == 200 and not answered
    assert second < 2000, second  # before: KNOWN_WAIT again
    assert calls == ["admin"], "the second ask joined the first one's read"


def test_a_failing_catalog_still_answers_what_you_own_for_a_title_you_searched(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S, raising=False)
    upstream.routes[META] = lambda r: httpx.Response(502)
    _search(net.client, upstream)
    # Before: 502's ProviderError ended the sheet on "Couldn't check your library right now."
    library = net.client.get(AVAIL, params={"library": "true"})
    assert library.status_code == 200 and library.json()["partial"] is True, library.text


def test_a_title_nobody_has_shown_you_waits_for_the_catalog_as_before(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S, raising=False)
    answered: list[float] = []
    upstream.routes[META] = _slow_meta(answered)
    library = net.client.get(AVAIL, params={"library": "true"})
    assert library.status_code == 200 and answered, "nothing known: the catalog's answer, as before"


def test_member_b_never_gets_a_title_only_member_a_searched(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S, raising=False)
    monkeypatch.setattr(titleindex, "OWN_ACCOUNTS", 1)  # an ask that made B's own store would evict A's
    answered: list[float] = []
    upstream.routes[META] = _slow_meta(answered)
    _search(net.client, upstream)  # A (admin) searched "Inception": in A's own searched titles only
    create(net.client)
    rowan = member(net.client)
    calls = _count_details(monkeypatch)
    assert net.client.get(AVAIL, params={"library": "true"}).status_code == 200 and not answered  # A's read is out
    # B asks without having searched it: B's answer needs the catalog's own fetch for B (work, not time), never
    # A's searched title or A's read still in flight.
    library = rowan.get(AVAIL, params={"library": "true"})
    assert library.status_code == 200 and len(answered) == 2, "B's answer came from B's own catalog fetch"
    assert calls == ["admin", "rowan"]
    assert len([r for r in upstream.requests if r.url.path.endswith(f"/meta/movie/{ID}.json")]) == 2
    state = net.client.app.state.cs
    index = titleindex.of(state)
    assert "rowan" not in index.accounts, "B's ask made no store of B's own"
    assert index.known("movie", ID, "admin") is not None, "A's searched titles are still A's"
    assert index.known("movie", ID, "rowan") is None


def test_my_list_s_copy_answers_for_a_title_saved_before_a_restart(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S, raising=False)
    state = net.client.app.state.cs
    with state.db.connect() as conn:  # saved earlier; no search since (its own searched titles are in memory only)
        conn.execute("INSERT INTO user_watchlist(username,title_id,kind,payload,added_at) VALUES(?,?,?,?,?)",
                     ("admin", ID, "movie", '{"id": "tt1375666", "kind": "movie", "title": "Inception", "year": "2010"}',
                      time.time()))
    answered: list[float] = []
    upstream.routes[META] = _slow_meta(answered)
    took, library = _timed(net.client, AVAIL, library="true")
    assert library.status_code == 200 and took < 2500 and not answered, took


@pytest.mark.parametrize(("free", "primed", "words"), [
    (False, 0, "Paused: your library needs about 21 GB free to get openings ready."),
    (True, 0, "Getting your list ready…"),
    (False, 2, "2 titles are ready to play instantly."),
])
def test_settings_says_when_free_space_pauses_ready_ahead(authed, monkeypatch, free, primed, words):
    state = authed.app.state.cs
    asked: list[int] = []

    def has_free_space(path: Any, need: int) -> bool:
        asked.append(need)
        return free

    monkeypatch.setattr(readyahead, "has_free_space", has_free_space)
    monkeypatch.setattr(state.settings, "min_free_bytes", 1024**3)  # 1 GiB kept + the 20 GiB reserve
    assert authed.put("/api/ready-ahead", json={"enabled": True, "attest_rights": True}).status_code == 200
    with state.db.connect() as conn:
        for n in range(primed):
            conn.execute("INSERT INTO ready_ahead(username,kind,title_id,season,episode,info_hash,state,created_at) "
                         "VALUES(?,?,?,?,?,?,?,?)", ("admin", "movie", f"tt100000{n}", None, None, f"{n:040x}",
                                                     "primed", time.time()))
    # Before: no sentence from the server; the web said "Getting your list ready…" while _fill added nothing.
    assert authed.get("/api/ready-ahead").json()["note"] == words
    if not primed:
        assert asked[-1] == state.settings.min_free_bytes + readyahead.RESERVE_BYTES  # _fill's own threshold
