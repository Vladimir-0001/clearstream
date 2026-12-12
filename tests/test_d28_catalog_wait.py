"""Day 28, the catalog-wait team (docs/CATALOG.md "Day 28: your library never waits on the catalog", docs/SECURITY.md
"Day 28: why a fetch failed").

1. With every catalog fetch 25 s late (the kit's ``--slow-catalog 25``), ``/api/library?q=`` took 16.0 s in every run:
   each Library read looked up the catalog title of every file group it had no cached title for, up to 8 s each, four
   at a time (the sandbox's five films: two rounds of 8 s). The search box's library results, Home's and the Library
   page waited with it. A read now waits LIBRARY_TITLE_SECONDS for all of them together; a lookup still out carries on
   and names its films on the next read.
2. A 37 s catalog 502 couldn't be explained: the app logged no reason for a failed upstream fetch. ``_fetch`` now logs
   one line with the error's kind, the host, the path's kind and the time taken, never the path (search words, ids).

Privacy (card rule 9): the lookups in flight (``library._lookups``) are the household's library, so the test counts
the work: a member's library search starts exactly the lookups any read starts, with the cap shrunk to 1."""

from __future__ import annotations

import asyncio
import logging
import socket
import ssl
import threading
import time
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from app.entertainment import EntertainmentCatalog
from app.providers import ProviderError
from app.releases import normalize
from app.routers import library
from tests.helpers import wait_until
from tests.test_accounts import MEMBER_PASSWORD, create
from tests.test_releases import _meta

FILMS = {"Alpha Film": "2001", "Bravo Film": "2002", "Charlie Film": "2003", "Delta Film": "2004", "Echo Film": "2005",
         "Sita Sings the Blues": "2008"}  # the last is conftest's media_root film
IDS = {name: f"tt90000{i}" for i, name in enumerate(FILMS)}
SEARCH_BOX = {"sort": "recent", "status": "all", "page": "1", "page_size": "24"}  # app.js librarySearchPath


def _films(client: Any, media_root: Any) -> None:
    for name, year in FILMS.items():
        if name != "Sita Sings the Blues":
            (media_root / f"{name} ({year}).mp4").write_bytes(b"video")
    client.app.state.cs.indexer.scan()


def _catalog(monkeypatch: pytest.MonkeyPatch, gate: threading.Event) -> list[str]:
    """Cinemeta for FILMS, each answer held until ``gate`` is set (the slow catalog). Returns every fetched path."""
    fetched: list[str] = []

    async def fetch(self: EntertainmentCatalog, path: str, row: Any, key: str | None = None) -> dict[str, Any]:
        fetched.append(path)
        await asyncio.to_thread(gate.wait, 60)
        if "search=" in path:
            name = unquote(path.split("search=", 1)[1].removesuffix(".json"))
            return {"metas": [{"id": IDS[name], "imdb_id": IDS[name], "type": "movie", "name": name,
                               "releaseInfo": FILMS[name]}] if name in FILMS else []}
        identity = path.rsplit("/", 1)[1].removesuffix(".json")
        name = next(n for n, i in IDS.items() if i == identity)
        return _meta(identity, name, "movie", FILMS[name])

    monkeypatch.setattr(EntertainmentCatalog, "_fetch", fetch)
    return fetched


def _timed(client: Any, **params: Any) -> tuple[int, httpx.Response]:
    start = time.monotonic_ns()
    response = client.get("/api/library", params=params)
    return (time.monotonic_ns() - start) // 1_000_000, response


def _signed_in(client: Any, username: str) -> Any:
    """``client`` signed in as ``username`` (its earlier session's cookie replaced)."""
    client.cookies.clear()
    resp = client.post("/api/auth/login", json={"username": username, "password": MEMBER_PASSWORD})
    assert resp.status_code == 200, resp.text
    client.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return client


def _movies(response: httpx.Response) -> list[dict[str, Any]]:
    """The answer's films (conftest's media_root also holds an audio track, which never asks the catalog)."""
    assert response.status_code == 200, response.text
    return [i for i in response.json()["items"] if i["kind"] == "movie"]


def _searches(fetched: list[str]) -> list[str]:
    return [p for p in fetched if "search=" in p]


def test_a_slow_catalog_never_holds_your_library_search(authed, media_root, monkeypatch):
    gate = threading.Event()
    fetched = _catalog(monkeypatch, gate)
    _films(authed, media_root)
    try:
        # Before: 16 s (six films, four lookups at a time, each cut at 8 s). Now: the budget, then the files' names.
        took, found = _timed(authed, q="Alpha", **SEARCH_BOX)
        assert found.status_code == 200, found.text
        assert [(i["name"], i["title"]) for i in found.json()["items"]] == [("Alpha Film", None)]
        assert took < 5_000, took
        # Home's read, while those lookups are still out: at once again, every film by its own name, and no new asks.
        took, home = _timed(authed, page_size="24")
        assert sorted(i["name"] for i in _movies(home)) == sorted(FILMS) and took < 5_000, took
        assert len(_searches(fetched)) <= library.LOOKUPS_AT_ONCE
    finally:
        gate.set()
    # The catalog's answers went on: the next read names every film from the catalog, one search for each.
    assert wait_until(lambda: not library._lookups, 30)
    named = _movies(authed.get("/api/library", params={"page_size": "24"}))
    assert sorted((i["name"], (i["title"] or {}).get("id")) for i in named) == sorted(IDS.items())
    assert sorted(_searches(fetched)) == sorted(set(_searches(fetched))) and len(_searches(fetched)) == len(FILMS)


def test_shutdown_cancels_the_lookups_still_out_and_stores_no_miss(authed, media_root, monkeypatch):
    """The desk's review: the lookups outlive the read, and nothing ended them at shutdown. One left running met the
    catalog's closed client, read that as a failed fetch and stored an hour-long miss, so after a deploy its film
    showed by file name for an hour. ``drain_lookups`` (main.lifespan, before the client closes) cancels them, and a
    cancelled lookup stores nothing."""
    gate = threading.Event()
    _catalog(monkeypatch, gate)
    _films(authed, media_root)
    try:
        assert authed.get("/api/library", params={"page_size": "24"}).status_code == 200
        assert library._lookups, "lookups still out after the read"
        authed.portal.call(library.drain_lookups)
        assert wait_until(lambda: not library._lookups, 5)
        with authed.app.state.cs.db.connect() as conn:
            stored = [r[0] for r in conn.execute("SELECT value FROM settings WHERE key LIKE 'library:lookup:%'")]
        assert not [v for v in stored if v.startswith("miss:")], stored
    finally:
        gate.set()


def test_guard_a_quick_catalog_names_every_film_in_the_same_read(authed, media_root, monkeypatch):
    gate = threading.Event()
    gate.set()
    _catalog(monkeypatch, gate)
    _films(authed, media_root)
    items = authed.get("/api/library", params={"q": "Film", **SEARCH_BOX}).json()["items"]
    assert sorted((i["name"], i["title"]["id"]) for i in items) == sorted(
        (n, i) for n, i in IDS.items() if "Film" in n)
    # A complete read still teaches the search box's local index the library (titleindex, day 24).
    suggested = authed.get("/api/entertainment/suggest", params={"q": "Alpha"}).json()
    assert [t["key"] for t in suggested["library"]] == [f"movie:{IDS['Alpha Film']}"], suggested


def test_a_s_library_search_starts_the_lookups_any_read_starts(authed, media_root, monkeypatch):
    """Member A/B, the cap shrunk to 1: what A types never chooses which lookups run, and B's read joins them."""
    monkeypatch.setattr(library, "LOOKUPS_AT_ONCE", 1)
    gate = threading.Event()
    fetched = _catalog(monkeypatch, gate)
    _films(authed, media_root)
    create(authed, "rowan")
    create(authed, "sister")
    # One client signed in as A, then as B: the app's one event loop, as in production (member()'s screens are each
    # their own loop, so B's read could never join A's lookups there).
    a = b = _signed_in(authed, "rowan")
    try:
        assert a.get("/api/library", params={"q": "Alpha", **SEARCH_BOX}).status_code == 200
        assert a.get("/api/auth/session").json()["username"] == "rowan"
        keys = {k for _, k in library._lookups}
        assert keys == {f"movie:{n.lower()}:{FILMS[n] if n != 'Sita Sings the Blues' else ''}" for n in FILMS}, keys
        asked = list(fetched)
        assert len(_searches(asked)) == 1  # the cap of 1: one at a time, the rest queued, none for A's words alone
        b = _signed_in(authed, "sister")
        assert b.get("/api/auth/session").json()["username"] == "sister"
        listing = _movies(b.get("/api/library", params={"page_size": "24"}))
        assert sorted(i["name"] for i in listing) == sorted(FILMS)
        assert fetched == asked  # B's read joined the household's lookups: no work of its own, none chosen by A
    finally:
        gate.set()
    assert wait_until(lambda: not library._lookups, 30)
    assert len(_searches(fetched)) == len(FILMS)


def _upstream_fails(upstream: Any, how: str) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        if how == "refused":
            raise httpx.ConnectError("All connection attempts failed") from ConnectionRefusedError(111, "refused")
        if how == "dns":
            raise httpx.ConnectError("[Errno -2] Name or service not known") from socket.gaierror(-2, "unknown")
        if how == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(502, text="Bad Gateway")

    for kind in ("movie", "series"):
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search=Quiet Words Here.json"] = fail


@pytest.mark.parametrize(("how", "word"), [("refused", "refused"), ("dns", "dns"), ("timeout", "timeout"),
                                           ("status", "http_502")])
def test_a_failed_catalog_fetch_logs_why_and_never_the_search_words(authed, upstream, caplog, how, word):
    _upstream_fails(upstream, how)
    with caplog.at_level(logging.INFO):
        answer = authed.get("/api/entertainment/catalog", params={"kind": "movie", "q": "Quiet Words Here"})
    assert answer.status_code == 502, answer.text
    assert any("Quiet Words" in unquote(str(r.url)) for r in upstream.requests)  # the fetch really asked upstream for them
    failed = [r for r in caplog.records if r.getMessage() == "catalog fetch failed"]
    assert failed, [r.getMessage() for r in caplog.records]
    line = failed[0].__dict__
    assert (line["provider"], line["path_kind"], line["error_type"]) == ("v3-cinemeta.strem.io", "search", word)
    assert isinstance(line["elapsed_ms"], int) and line["elapsed_ms"] >= 0 and line["stored"] is False
    assert line["status"] == (502 if how == "status" else None)
    # Guard: no line of the whole request, this one's fields included, carries the search words.
    for record in caplog.records:
        text = f"{record.getMessage()} {record.__dict__}".lower()
        assert "quiet" not in text and "words here" not in text, record.getMessage()


def test_guard_a_title_cinemeta_has_no_details_for_is_not_a_failure(authed, upstream, caplog):
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt0000404.json"] = lambda r: httpx.Response(404)
    with caplog.at_level(logging.INFO):
        assert authed.get("/api/entertainment/title/movie/tt0000404").status_code == 404
    assert not [r for r in caplog.records if r.getMessage() == "catalog fetch failed"]


def test_guard_the_log_line_s_words_name_no_path():
    from app.entertainment import path_kind  # day 28's: imported here so the file's other tests run before it
    from app.providers.base import fetch_failure

    assert [path_kind(p) for p in ("/catalog/movie/top/search=a%20b.json", "/meta/series/tt1.json",
                                   "/catalog/movie/top.json")] == ["search", "title", "list"]
    tls = httpx.ConnectError("x")
    tls.__context__ = ssl.SSLError("bad")
    grouped = httpx.ConnectError("All connection attempts failed")
    each = OSError("All connection attempts failed")  # anyio's group of each address's error (3.10: exceptiongroup)
    each.exceptions = [OSError("one"), ConnectionRefusedError(111, "refused")]  # type: ignore[attr-defined]
    grouped.__cause__ = each
    assert [fetch_failure(tls), fetch_failure(grouped), fetch_failure(httpx.RemoteProtocolError("x")),
            fetch_failure(httpx.ConnectError("x"))] == ["tls", "refused", "dropped", "connect"]


# ----------------------------------------------------------------- round 2 (the merge desk's review of #218)

SITA = "library:lookup:movie:sita sings the blues:"  # conftest's media_root film: no year in its file name
AMELIE = "tt0211915"


def _upstream(client: Any, monkeypatch: pytest.MonkeyPatch, how: str, gate: threading.Event) -> list[str]:
    """conftest's one film in the library, and every catalog fetch: ``hang`` until ``gate`` (past LOOKUP_WAIT),
    ``fail`` as a down catalog, or ``empty`` (the catalog's real "no such film"). Returns every fetched path."""
    client.app.state.cs.indexer.scan()
    fetched: list[str] = []

    async def fetch(self: EntertainmentCatalog, path: str, row: Any, key: str | None = None) -> dict[str, Any]:
        fetched.append(path)
        if how == "hang":
            await asyncio.to_thread(gate.wait, 60)
        if how != "empty":
            raise ProviderError("Movie catalog is unavailable. Your watchlist and local library still work.")
        return {"metas": []}

    monkeypatch.setattr(EntertainmentCatalog, "_fetch", fetch)
    return fetched


def _setting(client: Any, key: str) -> str | None:
    return client.app.state.cs.db.get_setting(key)


def test_a_partial_read_says_so_and_names_a_film_by_the_title_already_known(authed, media_root, monkeypatch):
    """MAJOR 1: on a partial read "Your library" missed a film whose catalog title isn't its file's name, and the page
    kept that answer 30 s. A film an earlier lookup named, whose title is cached, is named at once (so ``q`` finds it
    by its title), and the answer says ``naming`` while other films still wait."""
    gate = threading.Event()
    _catalog(monkeypatch, gate)
    _films(authed, media_root)
    (media_root / "Zz Le Fabuleux Destin (2001).mp4").write_bytes(b"video")
    state = authed.app.state.cs
    state.indexer.scan()
    state.entertainment._write_cache(f"/meta/movie/{AMELIE}.json", _meta(AMELIE, "Amélie", "movie", "2001"))
    state.db.set_setting(f"library:lookup:movie:{normalize('Zz Le Fabuleux Destin')}:2001", AMELIE)
    try:
        found = authed.get("/api/library", params={"q": "Amélie", **SEARCH_BOX}).json()
        assert [(i["name"], i["title"]["id"]) for i in found["items"]] == [("Amélie", AMELIE)], found["items"]
        assert found["naming"] is True  # the six other films are still out: the page doesn't keep this answer
    finally:
        gate.set()
    assert wait_until(lambda: not library._lookups, 30)
    assert authed.get("/api/library", params={"page_size": "24"}).json()["naming"] is False


@pytest.mark.parametrize("how", ["hang", "fail"])
def test_an_unanswered_lookup_stores_no_miss_and_waits_a_backoff(authed, monkeypatch, how):
    """MAJOR 2: a timeout (or a failed fetch) stored the hour-long miss, so the film showed by file name for an hour
    after the catalog came back. Now nothing is stored; the lookup waits RETRY_FIRST, then twice that, in memory."""
    monkeypatch.setattr(library, "LOOKUP_WAIT", 1.0, raising=False)  # before: the literal 8 s
    clock = [1_000.0]
    monkeypatch.setattr(library, "_now", lambda: clock[0], raising=False)
    gate = threading.Event()
    fetched = _upstream(authed, monkeypatch, how, gate)
    try:
        assert authed.get("/api/library", params={"page_size": "24"}).status_code == 200
        assert wait_until(lambda: not library._lookups, 30)
        assert _setting(authed, SITA) is None, "an unanswered lookup stored a miss"
        tried = len(fetched)
        assert tried >= 1
        # Within the backoff: no new ask, and the read is complete (the film by its file's name).
        again = authed.get("/api/library", params={"page_size": "24"}).json()
        assert len(fetched) == tried and again["naming"] is False
        assert [i["name"] for i in _movies(authed.get("/api/library"))] == ["Sita Sings the Blues"]
        # The hung fetch ends (the catalog's one fetch per row would join it otherwise), still failing; wait for its
        # inflight entry in ``_refreshes`` to clear before advancing the injected clock and asserting the retry ask.
        gate.set()
        assert wait_until(lambda: not authed.app.state.cs.entertainment._refreshes, 10)
        clock[0] += library.RETRY_FIRST + 1
        assert authed.get("/api/library", params={"page_size": "24"}).status_code == 200
        assert wait_until(lambda: not library._lookups, 30)
        assert len(fetched) > tried, "asked again once the backoff ended"
        until, failures = authed.app.state.cs._title_retry[SITA]
        assert failures == 2 and round(until - clock[0]) == round(2 * library.RETRY_FIRST)
        assert _setting(authed, SITA) is None
    finally:
        gate.set()
        wait_until(lambda: not authed.app.state.cs.entertainment._refreshes, 10)


def test_guard_the_catalog_s_real_no_match_still_stores_the_miss(authed, monkeypatch):
    gate = threading.Event()
    _upstream(authed, monkeypatch, "empty", gate)
    assert authed.get("/api/library", params={"page_size": "24"}).status_code == 200
    assert wait_until(lambda: not library._lookups, 30)
    assert (_setting(authed, SITA) or "").startswith("miss:")
    assert SITA not in getattr(authed.app.state.cs, "_title_retry", {})


def test_a_stored_title_id_is_never_overwritten_by_a_timeout(authed, monkeypatch):
    monkeypatch.setattr(library, "LOOKUP_WAIT", 1.0, raising=False)
    authed.app.state.cs.db.set_setting(SITA, "tt0000777")  # named once; its title has left the cache since
    gate = threading.Event()
    fetched = _upstream(authed, monkeypatch, "hang", gate)
    try:
        assert authed.get("/api/library", params={"page_size": "24"}).status_code == 200
        assert wait_until(lambda: not library._lookups, 30)
        assert fetched == ["/meta/movie/tt0000777.json"]
        assert _setting(authed, SITA) == "tt0000777"  # before: "miss:…" for an hour
    finally:
        gate.set()
        wait_until(lambda: not authed.app.state.cs.entertainment._refreshes, 10)


def test_the_lookups_take_two_of_the_catalog_s_slots_whatever_the_reads(authed, media_root, monkeypatch):
    """MINOR: each read had its own cap of 4, so reads together could take all 6 of the catalog's fetch slots from
    search and Get & play. One cap of LOOKUPS_AT_ONCE (2) holds across reads; and the title cache is matched once a
    read, off the event loop (``known_titles``), never again in each lookup."""
    matched: list[str] = []
    real = library.cached_match
    # A match against a non-empty cache (a lookup's own, with the read's titles) is the second pass.
    monkeypatch.setattr(library, "cached_match", lambda *a: (a[3] and matched.append(a[1])) or real(*a))
    gate = threading.Event()
    fetched = _catalog(monkeypatch, gate)
    _films(authed, media_root)
    try:
        assert authed.get("/api/library", params={"page_size": "24"}).status_code == 200
        (media_root / "Foxtrot Film (2006).mp4").write_bytes(b"video")  # a new download: its own new lookup
        authed.app.state.cs.indexer.scan()
        assert authed.get("/api/library", params={"q": "Foxtrot", **SEARCH_BOX}).status_code == 200
        assert library.LOOKUPS_AT_ONCE == 2 and len(_searches(fetched)) == 2, _searches(fetched)
        assert matched == [], "the title cache was matched again per group"
    finally:
        gate.set()
    assert wait_until(lambda: not library._lookups, 30)
