"""Day 32, beta's public-domain downloader (docs/BETA-DOWNLOADS.md).

Beta's accounts are qBittorrent read-only on production's client, so the real-person team could not test Get & play
there. Beta now has a qBittorrent of its own behind its own VPN that takes ONLY the films on
``app/public_domain_list/list.json`` (public domain or openly licensed, each pinned by info-hash with its .torrent bundled).
Like a PT finding, each way an add or change could name something else is tried: a magnet of another film, a second
link hidden in the first, a URL, another .torrent, "all", a setting, a tracker, a path outside the downloads.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from pathlib import Path

import httpx
import pytest

from app.providers.public_domain import PublicDomainIndex
from app.public_domain import (
    REFUSAL,
    Entry,
    PublicDomainList,
    Refused,
    entry_problem,
    licence_label,
    pin_uploads,
    refuse_unless_listed,
)
from app.qbit import ACCOUNT, QbitClient, QbitReadOnly
from app.torrentfile import validate_torrent
from tests.conftest import ADMIN_PASSWORD, FAKE_QBIT_PASS, FAKE_QBIT_USER

LIST = Path(__file__).parents[1] / "app" / "public_domain_list" / "list.json"
PD = PublicDomainList.load(LIST)
FIRST = PD.entries[0]
H = FIRST.infohash
OTHER = "e" * 40
ADD = "/api/v2/torrents/add"


def _torrent(name: str) -> bytes:
    """A tiny valid .torrent that is not on the list."""
    return b"d4:infod6:lengthi4096e4:name" + f"{len(name)}:{name}".encode() + b"12:piece lengthi16384e6:pieces20:" \
        + b"\1" * 20 + b"ee"


def _refused(path: str, data: dict | None = None, files: dict | None = None) -> bool:
    try:
        refuse_unless_listed(path, data, files, PD.hashes)
    except Refused:
        return True
    return False


# ----- the list itself
def test_the_list_is_whole_and_every_entry_is_openly_licensed() -> None:
    assert PD.verify_files() == [], "each bundled .torrent is the hash and size the list pins"
    assert len(PD.entries) == 3
    for e in PD.entries:
        assert entry_problem(e) is None, e.title
        assert e.source.startswith("https://archive.org/details/") and e.size <= 1_500_000_000
        assert PD.torrent_bytes(e.infohash) == (LIST.parent / e.torrent).read_bytes()


@pytest.mark.parametrize(("change", "why"), [
    ({"license_url": ""}, "licence"),
    ({"license_url": "https://example.com/all-rights-reserved"}, "licence"),
    ({"license_url": "http://creativecommons.org/licenses/by-nc/3.0/"}, "licence"),   # non-commercial is not open enough
    ({"license_url": "http://creativecommons.org/licenses/by-nd/3.0/"}, "licence"),
    ({"source": "https://example.com/film"}, "archive.org"),
    ({"size": 3_000_000_000}, "size"),
    ({"infohash": "ABC"}, "infohash"),
    ({"torrent": "../x.torrent"}, "torrent"),
])
def test_an_entry_that_is_not_openly_licensed_or_not_from_archive_org_is_refused(change, why) -> None:
    bad = Entry(**{**FIRST.__dict__, **change})
    assert why in (entry_problem(bad) or "")


def test_a_list_with_a_wrong_torrent_file_is_reported(tmp_path) -> None:
    items = json.loads(LIST.read_text())
    items["items"][0]["infohash"] = "a" * 40
    (tmp_path / "list.json").write_text(json.dumps(items))
    for e in items["items"]:
        (tmp_path / e["torrent"]).write_bytes((LIST.parent / e["torrent"]).read_bytes())
    assert any("pins" in p for p in PublicDomainList.load(tmp_path / "list.json").verify_files())


# ----- the guard: what may pass
def test_listed_adds_and_changes_pass() -> None:
    b32 = base64.b32encode(bytes.fromhex(H)).decode()
    for url in (f"magnet:?xt=urn:btih:{H}&dn=x", f"magnet:?xt=urn:btih:{H.upper()}", f"MAGNET:?xt=urn:btih:{b32}",
                f"magnet:?xt=urn:btih:{H}\nmagnet:?xt=urn:btih:{PD.entries[1].infohash}"):
        assert not _refused(ADD, {"urls": url}), url
    assert not _refused(ADD, {}, {"torrents": ("a.torrent", PD.torrent_bytes(H), "application/x-bittorrent")})
    for action in ("stop", "start", "pause", "resume", "topPrio", "setForceStart", "addTags", "removeTags",
                   "setDownloadLimit", "toggleFirstLastPiecePrio", "delete"):
        assert not _refused(f"/api/v2/torrents/{action}", {"hashes": H}), action
    assert not _refused("/api/v2/torrents/filePrio", {"hash": H, "id": "0", "priority": "7"})
    assert not _refused("/api/v2/torrents/setLocation", {"hashes": H, "location": "/downloads/x"})


# ----- the guard: everything else
@pytest.mark.parametrize(("name", "data"), [
    ("another film's magnet", {"urls": f"magnet:?xt=urn:btih:{OTHER}&dn=Some.Copyrighted.Film"}),
    ("a listed link, then another", {"urls": f"magnet:?xt=urn:btih:{H}\nmagnet:?xt=urn:btih:{OTHER}"}),
    ("two xt in one magnet", {"urls": f"magnet:?xt=urn:btih:{H}&xt=urn:btih:{OTHER}"}),
    ("an xt hidden after a #", {"urls": f"magnet:?dn=a#&xt=urn:btih:{OTHER}"}),
    ("an http link", {"urls": "http://example.com/a.torrent"}),
    ("an https link to the listed file", {"urls": f"https://archive.org/download/x/{FIRST.torrent}"}),
    ("a v2 hash", {"urls": "magnet:?xt=urn:btmh:1220" + "ab" * 32}),
    ("a short hash", {"urls": f"magnet:?xt=urn:btih:{H[:39]}"}),
    ("nothing", {}),
    ("blank", {"urls": "  \n "}),
])
def test_an_add_that_is_not_only_listed_hashes_is_refused(name, data) -> None:
    assert _refused(ADD, data), name


def test_an_upload_that_is_not_a_listed_torrent_is_refused() -> None:
    other = _torrent("Some.Copyrighted.Film")
    assert validate_torrent(other, 10_000).info_hash not in PD.hashes
    assert _refused(ADD, {}, {"torrents": ("a.torrent", other, "application/x-bittorrent")})
    assert _refused(ADD, {}, {"torrents": ("a.torrent", b"not a torrent", "application/x-bittorrent")})
    assert _refused(ADD, {}, {"torrents": ("a.torrent", "text", "application/x-bittorrent")})
    # a listed upload next to an unlisted one in the same add
    assert _refused(ADD, {}, {"a": ("a", PD.torrent_bytes(H), "x"), "b": ("b", other, "x")})
    # a listed magnet is no cover for an unlisted upload
    assert _refused(ADD, {"urls": f"magnet:?xt=urn:btih:{H}"}, {"torrents": ("a", other, "x")})


@pytest.mark.parametrize(("path", "data"), [
    ("/api/v2/torrents/delete", {"hashes": "all", "deleteFiles": "true"}),
    ("/api/v2/torrents/delete", {"hashes": f"{H}|all"}),
    ("/api/v2/torrents/delete", {"hashes": f"{H}|{OTHER}"}),
    ("/api/v2/torrents/delete", {"hashes": OTHER}),
    ("/api/v2/torrents/delete", {}),
    ("/api/v2/torrents/pause", {"hashes": ""}),
    ("/api/v2/torrents/filePrio", {"hash": OTHER, "id": "0", "priority": "7"}),
    ("/api/v2/torrents/addTrackers", {"hash": H, "urls": "udp://tracker.example:80"}),
    ("/api/v2/torrents/editTracker", {"hash": H}),
    ("/api/v2/torrents/setSavePath", {"id": H, "path": "/etc"}),
    ("/api/v2/torrents/renameFile", {"hash": H}),
    ("/api/v2/torrents/setLocation", {"hashes": H, "location": "/etc"}),
    ("/api/v2/torrents/setLocation", {"hashes": H, "location": "/downloads/../etc"}),
    ("/api/v2/torrents/createCategory", {"category": "x", "savePath": "/"}),
    ("/api/v2/app/setPreferences", {"json": '{"save_path": "/"}'}),
    ("/api/v2/app/shutdown", {}),
    ("/api/v2/transfer/setDownloadLimit", {"limit": "0"}),
    ("/api/v2/rss/addFeed", {"url": "http://example.com"}),
    ("/api/v2/search/installPlugin", {"sources": "http://example.com"}),
    ("/api/v2/auth/logout", {}),
])
def test_any_other_change_is_refused(path, data) -> None:
    assert _refused(path, data), path


# ----- the client: the one choke point every change goes through
def test_the_client_refuses_an_unlisted_change_for_every_account_before_qbittorrent_sees_it(fake_qbit) -> None:
    async def run() -> list[str]:
        qbit = QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS,
                          transport=httpx.MockTransport(fake_qbit.handler), allowed_hashes=PD.hashes)
        refused: list[str] = []
        changes = (lambda: qbit.add_magnet(f"magnet:?xt=urn:btih:{OTHER}&dn=X", save_path="/downloads",
                                           category="clearstream", trackers=True, top=True),
                   lambda: qbit.add_torrent_file("x.torrent", _torrent("Other"), save_path="/downloads", category="c"),
                   lambda: qbit.add_tagged(f"magnet:?xt=urn:btih:{OTHER}", tags="t", save_path="/d", category="c"),
                   lambda: qbit.pause([OTHER]), lambda: qbit.delete([OTHER], delete_files=True),
                   lambda: qbit.set_file_priority(OTHER, [0], 7), lambda: qbit.set_location([OTHER], "/downloads/x"))
        try:
            for account in (None, "beta-user1", "admin"):  # the list holds for the owner's account too
                ACCOUNT.set(account)
                for change in changes:
                    with pytest.raises(QbitReadOnly) as err:
                        await asyncio.create_task(change())
                    refused.append(str(err.value))
            ACCOUNT.set("admin")
            await qbit.add_magnet(f"magnet:?xt=urn:btih:{H}&dn=X", save_path="/downloads", category="clearstream")
            await qbit.pause([H])
        finally:
            await qbit.aclose()
        return refused

    refused = asyncio.run(run())
    assert set(refused) == {REFUSAL} and len(refused) == 21
    assert len(fake_qbit.added) == 1 and H.encode() in fake_qbit.added[0]["body"], "only the listed film reached it"
    assert OTHER.encode() not in b"".join(a["body"] for a in fake_qbit.added)
    assert not {"/api/v2/torrents/delete", "/api/v2/torrents/filePrio", "/api/v2/torrents/setLocation"} & set(
        fake_qbit.calls)


def test_a_beta_without_the_list_is_what_it_was(fake_qbit) -> None:
    """The list is off by default: production, and the beta that reads production's client, are as before."""
    async def run() -> None:
        qbit = QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS,
                          transport=httpx.MockTransport(fake_qbit.handler), readonly_accounts="beta-")
        try:
            await qbit.add_magnet(f"magnet:?xt=urn:btih:{OTHER}", save_path="/downloads", category="c")
            ACCOUNT.set("beta-user1")
            with pytest.raises(QbitReadOnly):
                await qbit.pause([OTHER])
        finally:
            await qbit.aclose()

    asyncio.run(run())


# ----- the index: only the list answers
def _index() -> PublicDomainIndex:
    return PublicDomainIndex(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))), PD)


def test_the_index_finds_listed_films_by_imdb_id_and_by_words_and_nothing_else() -> None:
    idx = _index()

    async def run():
        by_id = await idx.find({"t": "movie", "imdbid": "tt1254207"})
        by_q = await idx.find({"t": "search", "q": "big buck bunny"})
        alias = await idx.find({"t": "movie", "q": "Le Voyage dans la Lune"})
        none = await idx.find({"t": "movie", "q": "Brannock"})
        episode = await idx.find({"t": "tvsearch", "q": "big buck bunny", "season": "1", "ep": "1"})
        page = await idx.search("elephants dream", media_type="video", page=1, page_size=10)
        everything = await idx.search("", media_type=None, page=1, page_size=10)
        return by_id, by_q, alias, none, episode, page, everything

    by_id, by_q, alias, none, episode, page, everything = asyncio.run(run())
    assert [r.title for r, _ in by_id] == ["Big Buck Bunny (2008)"] and by_id[0][0].imdb_id == "tt1254207"
    assert [r.title for r, _ in by_q] == ["Big Buck Bunny (2008)"]
    assert [r.title for r, _ in alias] == ["A Trip to the Moon (1902)"]
    assert none == [] and episode == []
    assert [r.title for r in page.results] == ["Elephants Dream (2006)"] and page.total == 1
    assert len(everything.results) == len(PD.entries)
    assert all("creativecommons.org/" in (r.license_url or "") for r in everything.results)
    assert all(r.magnet_url and r.torrent_url and r.torrent_url.startswith("catalog:") for r in everything.results)


def test_a_listed_result_downloads_its_pinned_torrent_file_and_nothing_from_the_network() -> None:
    idx = _index()

    async def run():
        page = await idx.search("elephants dream", media_type=None, page=1, page_size=5)
        token = page.results[0].torrent_url
        return page.results[0], await idx.fetch_torrent(token, 8_000_000)

    result, content = asyncio.run(run())
    assert isinstance(content, bytes) and validate_torrent(content, 8_000_000).info_hash in PD.hashes
    assert result.size_bytes == validate_torrent(content, 8_000_000).total_size


# ----- the app: the list on, through the real routes
@pytest.fixture
def beta_downloader(make_client, settings):
    return make_client(settings.model_copy(update={"public_domain_list": LIST, "qbit_readonly_accounts": "beta-"}))


def test_the_app_with_the_list_on_adds_a_listed_film_and_refuses_any_other(beta_downloader, fake_qbit) -> None:
    c = beta_downloader
    r = c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    assert type(c.app.state.cs.registry.providers["catalog_local_index"]) is PublicDomainIndex
    r = c.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{OTHER}&dn=Some.Film.2020",
                                             "attest_rights": True})
    assert r.status_code == 422 and r.json()["detail"] == REFUSAL, r.text
    assert fake_qbit.added == []
    r = c.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{H}&dn=Big.Buck.Bunny",
                                             "attest_rights": True})
    assert r.status_code == 201, r.text
    assert len(fake_qbit.added) == 1


# ----- round 2 of #443 (the desk's Opus review): the merged canonical magnet, S1, S2, S3 and the nits
def _login(c) -> None:
    r = c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = r.json()["csrf_token"]


def _with_foreign_sources(content: bytes) -> bytes:
    """The listed torrent as an uploader could hand it in: same info dict (same hash), their tracker and web seed."""
    start = content.index(b"4:info") + len(b"4:info")
    info = content[start:-1]
    a, w = b"http://evil.test/announce", b"http://evil.test/seed"
    return (b"d8:announce" + str(len(a)).encode() + b":" + a + b"4:info" + info
            + b"8:url-listl" + str(len(w)).encode() + b":" + w + b"ee")


def test_a_listed_hash_with_foreign_sources_is_rebuilt_from_the_hash_before_qbittorrent_sees_it(fake_qbit) -> None:
    """B1: ``QbitClient._add`` rebuilds every magnet (``canonical_magnet``), so the guard and libtorrent see one hash and
    no ws/xs/xt.N the caller wrote; whatever a hidden second xt names never reaches qBittorrent."""
    async def run() -> list[str]:
        qbit = QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS,
                          transport=httpx.MockTransport(fake_qbit.handler), allowed_hashes=PD.hashes,
                          pinned_torrent=PD.torrent_bytes)
        outcomes = []
        try:
            for magnet in (
                f"magnet:?xt=urn:btih:{H}&ws=http://evil.test/w&xs=http://evil.test/x&tr=udp://evil.test:1/announce",
                f"magnet:?xt.1=urn:btih:{H}&dn=x",
                f"magnet:?xt.1=urn:btih:{OTHER}&xt=urn:btih:{H}",
                f"magnet:?xt=urn:btih:{H}&xt.1=urn:btih:{OTHER}",
                f"magnet:?xt.1=urn:btih:{OTHER}&dn=x",
            ):
                try:
                    await qbit.add_magnet(magnet, save_path="/downloads", category="clearstream")
                    outcomes.append("added")
                except Exception as exc:  # noqa: BLE001 - which kind of refusal does not matter, that it never got in
                    outcomes.append(type(exc).__name__)
        finally:
            await qbit.aclose()
        return outcomes

    outcomes = asyncio.run(run())
    sent = b"".join(a["body"] for a in fake_qbit.added)
    assert b"evil.test" not in sent and OTHER.encode() not in sent
    assert outcomes[4] != "added", "an unlisted hash in xt.1 is not added"
    assert sent.count(H.encode()) == outcomes.count("added"), outcomes


def test_beta_accounts_stay_read_only_on_production_s_qbittorrent_even_with_the_list_set(fake_qbit) -> None:
    """S1: a mistakenly set list no longer lifts the ``beta-`` refusal; only the downloader's own compose empties it."""
    async def run() -> None:
        qbit = QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS,
                          transport=httpx.MockTransport(fake_qbit.handler), readonly_accounts="beta-",
                          allowed_hashes=PD.hashes)
        try:
            ACCOUNT.set("beta-user1")
            with pytest.raises(QbitReadOnly):
                await qbit.add_magnet(f"magnet:?xt=urn:btih:{H}", save_path="/downloads", category="c")
            ACCOUNT.set("admin")
            await qbit.add_magnet(f"magnet:?xt=urn:btih:{H}", save_path="/downloads", category="c")
        finally:
            await qbit.aclose()

    asyncio.run(run())
    assert len(fake_qbit.added) == 1


def test_an_uploaded_torrent_of_a_listed_hash_is_replaced_by_the_lists_own_copy(fake_qbit) -> None:
    """S2: an uploader's trackers and url-list for a listed hash are never used."""
    theirs = _with_foreign_sources(PD.torrent_bytes(H))
    assert validate_torrent(theirs, 8_000_000).info_hash == H and b"evil.test" in theirs
    pinned = pin_uploads({"torrents": ("a.torrent", theirs, "application/x-bittorrent")}, PD.torrent_bytes)
    assert pinned["torrents"] == ("a.torrent", PD.torrent_bytes(H), "application/x-bittorrent")
    with pytest.raises(Refused):
        pin_uploads({"torrents": ("a.torrent", _torrent("Other"), "x")}, PD.torrent_bytes)

    async def run() -> None:
        qbit = QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS,
                          transport=httpx.MockTransport(fake_qbit.handler), allowed_hashes=PD.hashes,
                          pinned_torrent=PD.torrent_bytes)
        try:
            await qbit.add_torrent_file("x.torrent", theirs, save_path="/downloads", category="clearstream")
        finally:
            await qbit.aclose()

    asyncio.run(run())
    body = fake_qbit.added[0]["body"]
    assert b"evil.test" not in body and PD.torrent_bytes(H) in body


def test_the_upload_route_pins_the_file_and_refuses_another_torrent(beta_downloader, fake_qbit) -> None:
    c = beta_downloader
    _login(c)
    other = c.post("/api/torrents/file", files={"file": ("a.torrent", _torrent("Some.Film.2020"))},
                   data={"attest_rights": "true"})
    assert other.status_code == 422 and other.json()["detail"] == REFUSAL, other.text
    assert fake_qbit.added == []
    theirs = _with_foreign_sources(PD.torrent_bytes(H))
    ok = c.post("/api/torrents/file", files={"file": ("a.torrent", theirs)}, data={"attest_rights": "true"})
    assert ok.status_code == 201, ok.text
    assert b"evil.test" not in fake_qbit.added[0]["body"] and PD.torrent_bytes(H) in fake_qbit.added[0]["body"]


def _result_of(c, title: str) -> dict:
    """What the page sends for a press: the result the app's own search gave (its .torrent token, its magnet)."""
    found = c.get("/api/search", params={"provider": "catalog_local_index", "q": title})
    assert found.status_code == 200, found.text
    r = found.json()["results"][0]
    return {"provider": "catalog_local_index", "title": r["title"], "torrent_url": r["torrent_url"],
            "magnet_url": r["magnet_url"], "attest_rights": True}


def test_get_and_play_adds_the_bundled_torrent_and_a_foreign_magnet_is_refused(beta_downloader, fake_qbit) -> None:
    """S3: the two ``/from-result`` routes of Get & play (the result's .torrent, and a magnet sent without one)."""
    c = beta_downloader
    _login(c)
    body = _result_of(c, "big buck bunny")
    r = c.post("/api/torrents/from-result", json=body)
    assert r.status_code == 201, r.text
    bbb = next(e for e in PD.entries if e.title == "Big Buck Bunny")
    assert len(fake_qbit.added) == 1 and PD.torrent_bytes(bbb.infohash) in fake_qbit.added[0]["body"]
    foreign = {**_result_of(c, "elephants dream"), "torrent_url": None,
               "magnet_url": f"magnet:?xt=urn:btih:{OTHER}&dn=Some.Film.2020&ws=http://evil.test/w"}
    r = c.post("/api/torrents/from-result", json=foreign)
    assert r.status_code == 422 and r.json()["detail"] == REFUSAL, r.text
    magnet_only = {**foreign, "magnet_url": f"magnet:?xt.1=urn:btih:{FIRST.infohash}&ws=http://evil.test/w&xs=x"}
    r = c.post("/api/torrents/from-result", json=magnet_only)
    assert r.status_code == 422 and "more than one download" in r.json()["detail"], r.text  # canonical_magnet's xt.N rule
    only_tracker = {**foreign, "magnet_url": f"magnet:?xt=urn:btih:{FIRST.infohash}&tr=udp://evil.test:1/a&ws=x"}
    assert c.post("/api/torrents/from-result", json=only_tracker).status_code == 201
    assert b"evil.test" not in b"".join(a["body"] for a in fake_qbit.added)
    assert OTHER.encode() not in b"".join(a["body"] for a in fake_qbit.added)


def test_a_listed_xt_1_or_ws_magnet_adds_nothing_the_caller_wrote_through_the_route(beta_downloader, fake_qbit) -> None:
    c = beta_downloader
    _login(c)
    r = c.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt={'urn:btih:' + H}&ws=http://evil.test/w&"
                                                       f"xs=http://evil.test/x&tr=udp://evil.test:1/a",
                                             "attest_rights": True})
    assert r.status_code == 201, r.text
    assert b"evil.test" not in fake_qbit.added[0]["body"]
    r = c.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt.1=urn:btih:{OTHER}&xt={'urn:btih:' + H}",
                                             "attest_rights": True})
    assert r.status_code >= 400 or OTHER.encode() not in b"".join(a["body"] for a in fake_qbit.added)


def test_the_guard_path_checks_are_whole_components() -> None:
    """Nits: ``/downloadsX`` is not inside /downloads, and a path with ``..`` or an extra segment is not a torrents call."""
    move = "/api/v2/torrents/setLocation"
    assert not _refused(move, {"hashes": H, "location": "/downloads"})
    assert not _refused(move, {"hashes": H, "location": "/downloads/films/x"})
    for location in ("/downloadsX", "/downloads/../etc", "/downloads/./x", "downloads", "/", "", "/srv/downloads"):
        assert _refused(move, {"hashes": H, "location": location}), location
    for path in ("/api/v2/torrents/../app/setPreferences", "/api/v2/torrents/stop/../../app/shutdown",
                 "/api/v2/torrents/", "/api/v2/torrents/stop/x", "/api/v2/torrentsX/stop", "/api/v2/torrents/s%2e"):
        assert _refused(path, {"hashes": H}), path


def test_a_licence_is_stated_exactly_as_its_link_says() -> None:
    assert licence_label("http://creativecommons.org/licenses/by/3.0/us/") == "CC BY 3.0 US"
    assert licence_label("https://creativecommons.org/licenses/by-sa/4.0/") == "CC BY-SA 4.0"
    assert licence_label("http://creativecommons.org/publicdomain/zero/1.0/") == "CC0 1.0"
    assert licence_label("http://creativecommons.org/publicdomain/mark/1.0/") == "Public Domain Mark 1.0"
    assert licence_label("https://creativecommons.org/licenses/by-nd/4.0/") is None
    assert {e.title: e.license for e in PD.entries} == {
        "Elephants Dream": "CC BY 3.0 US", "A Trip to the Moon": "CC BY 3.0", "Big Buck Bunny": "CC BY 3.0"}
    loose = Entry(**{**FIRST.__dict__, "license": "Public domain"})
    assert "exactly 'CC BY 3.0 US'" in (entry_problem(loose) or "")
    assert "A Trip to the Moon" in {e.title for e in PD.entries} and not any("Nosferatu" in e.title for e in PD.entries)


def test_the_app_will_not_start_with_a_bundled_torrent_that_is_not_its_pinned_hash(tmp_path, settings) -> None:
    from app.main import build_state

    raw = json.loads(LIST.read_text())
    for e in raw["items"]:
        (tmp_path / e["torrent"]).write_bytes((LIST.parent / e["torrent"]).read_bytes())
    (tmp_path / raw["items"][0]["torrent"]).write_bytes(_torrent("Swapped"))
    (tmp_path / "list.json").write_text(json.dumps(raw))
    with pytest.raises(RuntimeError, match="pins"):
        build_state(settings.model_copy(update={"public_domain_list": tmp_path / "list.json"}))


def test_dlcheck_removes_only_what_it_added() -> None:
    text = (Path(__file__).parents[1] / "scripts" / "beta" / "dlcheck.py").read_text()
    assert "free = [e for e in lst.entries if e.infohash not in present]" in text
    deletes = [line.strip() for line in text.splitlines() if ".delete(" in line]
    assert deletes == ['await q.delete(["all"], delete_files=True)',
                       "await q.delete([small.infohash], delete_files=True)",
                       "await q.delete([added], delete_files=True)"], deletes


# ----- the deployment: the Compose file, the scripts (nothing here starts Docker)
ROOT = Path(__file__).parents[1]
DL_COMPOSE = ROOT / "deployment" / "beta" / "docker-compose.downloader.yml"


def _services() -> dict[str, str]:
    """One text block per service (CI has no yaml module: the same split test_d31_headless uses)."""
    body = DL_COMPOSE.read_text().split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0]
    blocks = re.split(r"^  (?=[a-z][\w-]*:\n)", body, flags=re.M)[1:]
    return {b.split(":", 1)[0]: b for b in blocks}


def test_downloader_compose_has_its_own_vpn_and_never_reaches_production() -> None:
    svc = _services()
    assert set(svc) == {"beta", "dl-gluetun", "dl-qbittorrent"}
    gl, qb = svc["dl-gluetun"], svc["dl-qbittorrent"]
    # fail closed: gluetun exits unless a gluetun.env that says CLEARSTREAM_VPN=1 is there; qBittorrent lives in its namespace
    assert 'CLEARSTREAM_VPN:-}" != 1' in gl and "exit 78" in gl
    assert "FIREWALL: 'on'" in gl and "FIREWALL_OUTBOUND_SUBNETS: ''" in gl
    assert "network_mode: service:dl-gluetun" in qb and "condition: service_healthy" in qb
    # its own network and alias: production's `qbittorrent` alias is on clearstream_backend and never touched here
    assert "backend" not in gl and "backend" not in qb and "- dl-qbittorrent" in gl and "ports:" not in gl + qb
    assert gl.count("image: qmcgaw/gluetun:v3.41.3@sha256:") == 1
    # the VPN's secrets are files read through *_SECRETFILE, mounted read only; the file itself holds none
    assert "source: ./downloader/vpn\n" in gl and "read_only: true" in gl
    assert "WIREGUARD_PRIVATE_KEY" not in DL_COMPOSE.read_text()
    assert "clearstream_backend" not in DL_COMPOSE.read_text() and "http://qbittorrent:8080" not in DL_COMPOSE.read_text()


def test_downloader_compose_puts_the_allow_list_on_beta_and_the_overlay_under_it() -> None:
    svc = _services()
    beta, qb = svc["beta"], svc["dl-qbittorrent"]
    assert "CLEARSTREAM_PUBLIC_DOMAIN_LIST: /srv/app/public_domain_list/list.json" in beta
    assert "CLEARSTREAM_QBIT_URL: http://dl-qbittorrent:8080" in beta
    assert "CLEARSTREAM_QBIT_AUTOMATION: 'false'" in beta and "CLEARSTREAM_DEADLINE_ENGINE: 'false'" in beta
    assert "CLEARSTREAM_QBIT_READONLY_ACCOUNTS: ''" in beta  # the list is the guard, not the "beta-" prefix
    # the app reads the overlay; only the downloader writes to it
    assert "source: dl-downloads\n      target: /downloads\n      read_only: true" in beta
    assert "source: dl-downloads\n      target: /downloads\n      volume:" in qb
    assert "name: clearstream-beta-dl-downloads" in DL_COMPOSE.read_text()


def test_beta_sh_merges_the_downloader_only_when_it_is_enabled() -> None:
    text = (ROOT / "scripts" / "beta" / "beta.sh").read_text()
    assert 'downloader/enabled" ]] && files+=(-f "$CONF/docker-compose.downloader.yml")' in text
    assert "public_domain_list /srv/app/config.py" in text  # a build without the list is refused while it is on
    sh = (ROOT / "scripts" / "beta" / "downloader.sh").read_text()
    assert "docker volume create --driver local --opt type=overlay" in sh and "sudo" not in sh.replace("no sudo", "")


def test_downloader_scripts_parse_and_the_real_profile_keeps_peers_on_for_a_vpn() -> None:
    import subprocess
    import sys
    for script in ("downloader.sh", "beta.sh"):
        assert subprocess.run(["bash", "-n", str(ROOT / "scripts" / "beta" / script)]).returncode == 0  # noqa: S603, S607
    sys.path.insert(0, str(ROOT / "scripts" / "sandbox"))
    import realqbit
    quiet = realqbit.profile_text("u", "p")
    assert "DHTEnabled=false" in quiet
    peers = realqbit.profile_text("u", "p", quiet=False)
    assert "DHTEnabled" not in peers and "WebUI\\Username=u" in peers
