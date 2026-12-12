"""Day 28, the taken-name team: a press never takes over a file already in the downloads folder.

The warm-cleanup team's probe (docs/TORRENT-ENGINES.md "Day 28: qBittorrent's move keeps same-named files"): when a
torrent's files land on names already in its save folder, qBittorrent 5.1.0 keeps the file there and treats it as the
torrent's own, and a later removal with files deletes it (a library film). PT-60/62's rule (``torrents._names_land``)
refused that for a member's pasted or page-sent magnet and upload only. Two press paths still landed:
- the administrator's press (``/from-result`` passed ``member=None``, so no check), whose cancel, race clean-up and
  Downloads delete then remove "its" files with the film (the library rule is a member's only);
- a ``torrent_url`` press from any account (fetched from the source, so never checked): a .torrent, or a magnet the
  source answers with.

Now every new add in ``add_result`` gets the rule, and a source's magnet that names nothing (its names come only with
its metadata) gets a member's ``guard_metadata``. The administrator's override stays their paste and upload. The
page's press already moves on to the next copy on a 409 (``pressPlay``'s ``refused``).
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from app.qbit import QbitRequestError
from app.routers import torrents
from tests.conftest import bencode, info_hash_of, make_torrent
from tests.helpers import admin_search
from tests.test_accounts import create, member
from tests.test_d18_security import REFUSED, _spy_deletes, _until
from tests.test_readyahead import HASH, enable, ra, release, rows  # noqa: F401 - ra: a shared fixture
from tests.test_watch_member_view import _put

FILM = "Library.Film.2020.1080p.WEB-DL-GRP"  # a library film: its folder and file are already on disk
OTHER = "Other.Film.2021.1080p.WEB-DL-GRP"  # a name nothing has
INDEX = "index.example"


@pytest.fixture
def home(authed, media_root, fake_qbit, upstream, monkeypatch) -> dict[str, Any]:
    """A library film on disk and indexed, a member signed in, a Torznab source whose download answers ``answer``
    (a .torrent or a redirect to a magnet), and qBittorrent's per-download file lists in ``listing``."""
    (media_root / FILM).mkdir()
    film = media_root / FILM / f"{FILM}.mkv"
    film.write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 4096)
    os.utime(film, (time.time() - 86400,) * 2)  # in the library since yesterday: older than any add here
    create(authed)
    rowan = member(authed)
    answer: dict[str, httpx.Response] = {}
    upstream.routes[f"{INDEX}/api"] = lambda r: httpx.Response(200, text=(
        '<rss><channel><item><title>Library Film</title>'
        f'<enclosure url="http://{INDEX}/download"/></item></channel></rss>'))
    upstream.routes[f"{INDEX}/download"] = lambda r: answer["now"]
    assert authed.put("/api/catalogs", json={"id": "catalog_index", "name": "Index",
                                             "url": f"http://{INDEX}/api"}).status_code == 204
    assert authed.put("/api/catalogs", json={"id": "catalog_fam", "name": "Family list", "magnets": [
        f"magnet:?xt=urn:btih:{'d' * 40}&dn={FILM}"]}).status_code == 204
    state = authed.app.state.cs
    listing: dict[str, list[dict[str, Any]]] = {}

    async def files(info_hash: str) -> list[dict[str, Any]]:
        if info_hash not in listing:
            raise QbitRequestError("endpoint not found: /api/v2/torrents/files")  # qBittorrent: 404 for no such hash
        return listing[info_hash]

    monkeypatch.setattr(state.qbit, "files", files)
    state.indexer.scan()
    return {"admin": authed, "member": rowan, "state": state, "answer": answer, "listing": listing}


def _torrent_press(client, answer: dict[str, httpx.Response], response: httpx.Response):
    """Get & play of the source's result: the account's own search gives its own download token."""
    answer["now"] = response
    url = admin_search(client, {"provider": "catalog_index"})[0]["torrent_url"]
    return client.post("/api/torrents/from-result",
                       json={"provider": "catalog_index", "torrent_url": url, "title": "x", "attest_rights": True})


def _magnet_press(client, magnet: str):
    return client.post("/api/torrents/from-result",
                       json={"provider": "catalog_fam", "magnet_url": magnet, "title": "x", "attest_rights": True})


def _redirect(magnet: str) -> httpx.Response:
    return httpx.Response(302, headers={"location": magnet})


def test_an_administrators_press_over_a_library_film_is_refused(home, fake_qbit) -> None:
    """Was 201: qBittorrent took the film as the copy's own, and the administrator's cancel (Play closed early) or a
    race clean-up deleted it with "its" files."""
    admin = home["admin"]
    added = len(fake_qbit.added)
    r = _magnet_press(admin, f"magnet:?xt=urn:btih:{'1' * 40}&dn={FILM}")
    assert (r.status_code, r.json().get("detail")) == (409, WORDS["admin"]), f"was 201 joined:false: {r.text}"
    assert len(fake_qbit.added) == added, "nothing reached qBittorrent"


# Round 2: the administrator is told their own way over the files (a paste or an upload), not "only an administrator"
WORDS = {"admin": "Files with these names are already in the downloads folder. To add this copy over them anyway, paste "
                  "its magnet link or upload its .torrent file in Downloads.", "member": REFUSED}


@pytest.mark.parametrize("who", ["admin", "member"])
def test_a_torrent_url_press_over_a_library_film_is_refused_for_any_account(home, fake_qbit, who) -> None:
    """The .torrent is fetched before the add, so its names are known then: refused before qBittorrent sees it."""
    added = len(fake_qbit.added)
    r = _torrent_press(home[who], home["answer"], httpx.Response(200, content=make_torrent(FILM)))
    assert (r.status_code, r.json().get("detail")) == (409, WORDS[who]), f"was 201 joined:false: {r.text}"
    assert len(fake_qbit.added) == added


@pytest.mark.parametrize("who", ["admin", "member"])
def test_a_torrent_url_press_answered_with_a_named_magnet_is_refused(home, fake_qbit, who) -> None:
    """A source that answers its download link with a magnet (Jackett's redirect): its ``dn`` is checked at the add."""
    added = len(fake_qbit.added)
    r = _torrent_press(home[who], home["answer"], _redirect(f"magnet:?xt=urn:btih:{'2' * 40}&dn={FILM}"))
    assert (r.status_code, r.json().get("detail")) == (409, WORDS[who]), f"was 201 joined:false: {r.text}"
    assert len(fake_qbit.added) == added


def test_a_members_torrent_url_magnet_naming_nothing_is_guarded_until_its_metadata(home, fake_qbit,
                                                                                    monkeypatch) -> None:
    """A source's magnet with no ``dn`` says its names only with its metadata. It was added unguarded; now the member's
    ``guard_metadata`` removes it, files kept, once its metadata lands it on the film."""
    rowan, state, listing = home["member"], home["state"], home["listing"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted = _spy_deletes(state, monkeypatch)
    digest = "3" * 40
    before = set(torrents._guarding)
    r = _torrent_press(rowan, home["answer"], _redirect(f"magnet:?xt=urn:btih:{digest}"))
    assert (r.status_code, r.json()["joined"]) == (201, False)
    assert torrents._guarding - before, "guarded (was: no guard)"
    _put(fake_qbit, digest, digest, state="metaDL")
    fake_qbit.torrents[digest].update(name=FILM, content_path=f"/downloads/{FILM}", state="downloading")
    listing[digest] = [{"name": f"{FILM}/{FILM}.mkv", "progress": 0.0}]
    assert _until(lambda: digest not in fake_qbit.torrents), "removed"
    assert deleted == [([digest], False)], "the film's files kept"


def test_member_a_b_a_guarded_source_magnet_counts_in_its_own_members_cap_only(home, fake_qbit, monkeypatch) -> None:
    """Shared state: PT-68's cap counts per member. A's guarded source magnet takes A's one place (cap shrunk to 1),
    never B's."""
    admin, rowan = home["admin"], home["member"]
    create(admin, "sister")
    sister = member(admin, "sister")
    monkeypatch.setattr(torrents, "GUARD_CAP", 1)
    assert _torrent_press(rowan, home["answer"], _redirect(f"magnet:?xt=urn:btih:{'4' * 40}")).status_code == 201
    again = _torrent_press(rowan, home["answer"], _redirect(f"magnet:?xt=urn:btih:{'5' * 40}"))
    assert again.status_code == 429, "A's place is taken (was 201: no guard, no cap)"
    added = len(fake_qbit.added)
    assert _torrent_press(sister, home["answer"], _redirect(f"magnet:?xt=urn:btih:{'6' * 40}")).status_code == 201
    assert len(fake_qbit.added) == added + 1, "B's press added: B's place is B's own"


def test_ready_ahead_and_follows_add_over_a_library_film_is_refused(home, fake_qbit) -> None:
    """The server's own adds (ready-ahead, Follow: ``member=None``) go through the same rule; each catches the 409 as
    a copy it skips. Follow's stalled-copy drop deletes with files and no library check."""
    state = home["state"]
    added = len(fake_qbit.added)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(torrents.add_result(state, "catalog_fam", None, f"magnet:?xt=urn:btih:{'7' * 40}&dn={FILM}"))
    assert (refused.value.status_code, refused.value.detail) == (409, REFUSED)
    assert len(fake_qbit.added) == added


# ---------------------------------------------------------------------------------------------- guards (may pass before)


def test_guard_a_members_magnet_press_is_unchanged(home, fake_qbit) -> None:
    """The family's ordinary path: a member's page-sent magnet of a name nothing has is added at once and guarded."""
    before, added = set(torrents._guarding), len(fake_qbit.added)
    r = _magnet_press(home["member"], f"magnet:?xt=urn:btih:{'8' * 40}&dn={OTHER}")
    assert (r.status_code, r.json()["joined"]) == (201, False)
    assert len(fake_qbit.added) == added + 1 and torrents._guarding - before


def test_guard_an_administrators_press_with_no_clash_is_unchanged(home, fake_qbit) -> None:
    admin, answer = home["admin"], home["answer"]
    before, added = set(torrents._guarding), len(fake_qbit.added)
    assert _magnet_press(admin, f"magnet:?xt=urn:btih:{'9' * 40}&dn={OTHER}").status_code == 201
    # (another name: day 37 round 4, the magnet above was just placed as OTHER; qBittorrent lists it so, this fake
    # never lists an add)
    content = make_torrent("Free.Film.2022.1080p.WEB-DL-GRP")
    r = _torrent_press(admin, answer, httpx.Response(200, content=content))
    assert (r.status_code, r.json()["info_hash"]) == (201, info_hash_of(content))
    assert len(fake_qbit.added) == added + 2
    assert torrents._guarding == before, "the administrator's adds are not guarded"


def test_guard_a_press_of_a_copy_already_here_joins_whatever_its_name(home, fake_qbit) -> None:
    """A copy qBittorrent already lists (the film's own torrent, seeding) is joined, never refused by its name."""
    digest = "e" * 40
    _put(fake_qbit, digest, FILM)
    added = len(fake_qbit.added)
    for who in ("admin", "member"):
        r = _magnet_press(home[who], f"magnet:?xt=urn:btih:{digest}&dn={FILM}")
        assert (r.status_code, r.json()["joined"]) == (201, True)
    assert len(fake_qbit.added) == added


def test_guard_the_administrators_paste_and_upload_still_add_over_a_name(home, fake_qbit) -> None:
    """The administrator's deliberate override (replacing a damaged library copy, SECURITY.md "Day 18: review
    fixes") stays: a paste or an upload, never a press."""
    admin = home["admin"]
    added = len(fake_qbit.added)
    pasted = admin.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{'f' * 40}&dn={FILM}",
                                                      "attest_rights": True})
    assert pasted.status_code == 201
    uploaded = admin.post("/api/torrents/file", data={"attest_rights": "true"},
                          files={"file": ("film.torrent", make_torrent(FILM, 2048), "application/x-bittorrent")})
    assert uploaded.status_code == 201
    assert len(fake_qbit.added) == added + 2


# ------------------------------------------------------------- round 2: the desk's review of #215 (59af52a)

LEFT = "Left.Behind.2022.1080p.WEB-DL-GRP"  # a copy this household downloaded, then removed keeping its files


def _pack(name: str, *paths: tuple[str, ...]) -> bytes:
    return bencode({"announce": "https://tracker.example/announce", "info": {
        "name": name, "piece length": 16384, "pieces": b"\0" * 20,
        "files": [{"length": 1024, "path": list(p)} for p in paths]}})


def _removed_keeping_files(fake_qbit, digest: str, state=None) -> None:
    """Downloads' Remove (``delete_files=False``, the default): qBittorrent lists it no more, its files stay (and, day
    37 round 4, its placement record goes: ``torrents.unplaced``; this fake never lists an add, so it never would)."""
    fake_qbit.torrents.pop(digest, None)
    if state is not None:
        torrents.unplaced(state, digest)


@pytest.mark.parametrize("who", ["admin", "member"])
def test_round2_the_same_copy_re_pressed_over_its_own_leftovers_goes_through(home, fake_qbit, media_root, who) -> None:
    """The desk's MAJOR: before, it re-added over its data and played in seconds; #215 refused it over its own folder
    and Play fell to a worse copy. A different copy (another info hash) of that name is still refused."""
    client, answer = home[who], home["answer"]
    content = make_torrent(LEFT)
    first = _torrent_press(client, answer, httpx.Response(200, content=content))
    assert first.status_code == 201
    digest = first.json()["info_hash"]
    (media_root / LEFT).write_bytes(b"\0" * 1024)  # what it downloaded (a single-file copy: the file is the name)
    _removed_keeping_files(fake_qbit, digest)
    added = len(fake_qbit.added)
    again = _torrent_press(client, answer, httpx.Response(200, content=content))
    assert (again.status_code, again.json().get("joined")) == (201, False), f"was 409: {again.text}"
    assert len(fake_qbit.added) == added + 1
    other = _torrent_press(client, answer, httpx.Response(200, content=make_torrent(LEFT, 2048)))
    assert (other.status_code, other.json().get("detail")) == (409, WORDS[who]), "another hash: never its own"
    assert len(fake_qbit.added) == added + 1


def test_round2_a_name_match_alone_never_makes_a_library_film_its_own(home, fake_qbit) -> None:
    """Guard: the audit has this very hash naming the film (it landed there before day 28), but the film's file is
    older than that add: someone else's, still refused."""
    state = home["state"]
    content = make_torrent(FILM)
    torrents.record_submission(state, "rowan", "provider", "catalog:x", info_hash_of(content), FILM, "catalog_index")
    r = _torrent_press(home["member"], home["answer"], httpx.Response(200, content=content))
    assert (r.status_code, r.json().get("detail")) == (409, REFUSED)


def test_round3_a_named_magnet_re_press_over_its_own_leftovers_is_refused(home, fake_qbit, media_root) -> None:
    """Round 3 (the desk's MAJOR): a magnet has no file list before its metadata, so its leftovers can't be proven
    its own: refused, as before #215 for a member (round 2 let it through on the audit and file times alone)."""
    rowan = home["member"]
    digest, magnet = "c" * 40, f"magnet:?xt=urn:btih:{'c' * 40}&dn={LEFT}"
    assert _magnet_press(rowan, magnet).status_code == 201
    (media_root / LEFT).mkdir()
    (media_root / LEFT / f"{LEFT}.mkv").write_bytes(b"\0" * 1024)
    _removed_keeping_files(fake_qbit, digest)
    again = _magnet_press(rowan, magnet)
    assert (again.status_code, again.json().get("detail")) == (409, REFUSED), f"was 201: {again.text}"


@pytest.mark.parametrize("stray", [False, True])
def test_round3_a_magnet_naming_nothing_is_kept_over_its_leftovers_only_when_its_file_list_proves_them(
        home, fake_qbit, media_root, monkeypatch, stray) -> None:
    """A magnet naming nothing is added, and its metadata check reads its file list: its own leftovers (the files of
    that list, no bigger) keep it; one file more in the folder (a copy, a remux) removes it, files kept."""
    rowan, state, listing = home["member"], home["state"], home["listing"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted = _spy_deletes(state, monkeypatch)
    digest = "c" * 40

    def press(magnet: str):  # the page sends the release's title, which an add without a name records
        return rowan.post("/api/torrents/from-result", json={"provider": "catalog_fam", "magnet_url": magnet,
                                                                "title": LEFT, "attest_rights": True})

    assert press(f"magnet:?xt=urn:btih:{digest}&dn={LEFT}").status_code == 201
    (media_root / LEFT).mkdir()
    (media_root / LEFT / f"{LEFT}.mkv").write_bytes(b"\0" * 1024)
    if stray:
        (media_root / LEFT / "Remux.mkv").write_bytes(b"\0" * 512)
    state.indexer.scan()  # its file is a library file now
    _removed_keeping_files(fake_qbit, digest)
    before = set(torrents._guarding)
    assert press(f"magnet:?xt=urn:btih:{digest}").status_code == 201  # no name: judged by its metadata
    _put(fake_qbit, digest, LEFT)
    fake_qbit.torrents[digest]["added_on"] = int(time.time()) + 120  # re-added after the files were written
    listing[digest] = [{"name": f"{LEFT}/{LEFT}.mkv", "size": 1024, "progress": 0.0}]
    guards = torrents._guarding - before
    assert guards and _until(lambda: all(t.done() for t in guards), 30), "the metadata check finished"
    if stray:
        # (the first add's guard watches the same hash too: one removal or two, never with files)
        assert deleted and set(map(str, deleted)) == {str(([digest], False))}, "not its own: removed, files kept"
    else:
        assert digest in fake_qbit.torrents and deleted == [], "kept: its own files"


def test_round2_a_nested_episode_beside_episodes_already_there_is_compared_file_by_file(home, fake_qbit,
                                                                                          media_root) -> None:
    """The desk's MINOR: Follow and ready-ahead fetch single episodes nested under "Show/Season 01/"; every episode
    after the first was refused by the top-level name although no file overlaps."""
    member_, answer = home["member"], home["answer"]
    season = media_root / "Family.Show" / "Season 01"
    season.mkdir(parents=True)
    (season / "Family.Show.S01E01.mkv").write_bytes(b"\0" * 1024)
    added = len(fake_qbit.added)
    e2 = _torrent_press(member_, answer, httpx.Response(200, content=_pack(
        "Family.Show", ("Season 01", "Family.Show.S01E02.mkv"))))
    assert e2.status_code == 201, f"was 409: {e2.text}"
    assert len(fake_qbit.added) == added + 1
    # Guards: a file that is already there, or a file where one of its folders goes, is still refused.
    e1 = _torrent_press(member_, answer, httpx.Response(200, content=_pack(
        "Family.Show", ("Season 01", "Family.Show.S01E01.mkv"))))
    assert e1.status_code == 409
    (media_root / "Odd.Show").write_bytes(b"\0")
    odd = _torrent_press(member_, answer, httpx.Response(200, content=_pack("Odd.Show", ("Season 01", "x.mkv"))))
    assert odd.status_code == 409
    marked = _torrent_press(member_, answer, httpx.Response(200, content=_pack(  # PT-62: as libtorrent writes it
        "Family.Show", ("Season 01‎", "Family.Show.S01E01.mkv"))))
    assert marked.status_code == 409
    assert len(fake_qbit.added) == added + 1


def test_round2_ready_ahead_tries_the_next_copy_when_one_is_refused_for_a_taken_name(authed, ra,  # noqa: F811
                                                                                      monkeypatch) -> None:
    """The desk's MINOR: ready-ahead marked the title failed at the first refused copy; Play and Follow move on."""
    tried: list[str | None] = []

    async def find(title, season, episode, **_):
        return {"choices": [release("taken", "fast", recommended=True), release("free", "good")]}

    async def add_result(state, provider, torrent_url, magnet_url, title="", *, top=False, member=None, forced=False):
        tried.append(torrent_url)
        if torrent_url == "tok-taken":
            raise HTTPException(409, torrents.ALREADY_ON_DISK)
        return torrents.Added(HASH, title, "provider", torrent_url, provider)

    monkeypatch.setattr(ra.state.releases, "find", find)
    monkeypatch.setattr(torrents, "add_result", add_result)
    enable(authed)
    ra.run()
    assert tried == ["tok-taken", "tok-free"], "was: only tok-taken, then failed"
    assert [(r["state"], r["info_hash"]) for r in rows(ra.state)] == [("fetching", HASH)]


def test_round2_guard_ready_ahead_still_stops_at_another_failure(authed, ra, monkeypatch) -> None:  # noqa: F811
    """Guard: a failure that isn't a taken name (a dead link, a full disk) ends the try as before."""
    tried: list[str | None] = []

    async def find(title, season, episode, **_):
        return {"choices": [release("dead", "fast", recommended=True), release("free", "good")]}

    async def add_result(state, provider, torrent_url, magnet_url, title="", *, top=False, member=None, forced=False):
        tried.append(torrent_url)
        raise HTTPException(502, "Source returned HTTP 404")

    monkeypatch.setattr(ra.state.releases, "find", find)
    monkeypatch.setattr(torrents, "add_result", add_result)
    enable(authed)
    ra.run()
    assert tried == ["tok-dead"]
    assert [r["state"] for r in rows(ra.state)] == ["failed"]


def test_round3_guard_ready_ahead_stops_at_a_409_that_isnt_a_taken_name(authed, ra, monkeypatch) -> None:  # noqa: F811
    """The desk's NIT: only ``ALREADY_ON_DISK`` moves on to the next copy; another 409 ends the try."""
    tried: list[str | None] = []

    async def find(title, season, episode, **_):
        return {"choices": [release("other", "fast", recommended=True), release("free", "good")]}

    async def add_result(state, provider, torrent_url, magnet_url, title="", *, top=False, member=None, forced=False):
        tried.append(torrent_url)
        raise HTTPException(409, "Not a download this account just started")

    monkeypatch.setattr(ra.state.releases, "find", find)
    monkeypatch.setattr(torrents, "add_result", add_result)
    enable(authed)
    ra.run()
    assert tried == ["tok-other"], "was: both copies tried"


# ------------------------------------------------------------- round 3: the desk's review of round 2 (09a4262)

SHOW = "Family.Show"
E01, E02 = (f"{SHOW}/Season 01/{SHOW}.S01E0{n}.mkv" for n in (1, 2))


def _media_id(state, rel: str) -> int | None:
    with state.db.connect() as conn:
        row = conn.execute("SELECT id FROM media WHERE rel_path = ?", (rel,)).fetchone()
    return int(row[0]) if row else None


def test_round3_removing_one_episode_with_its_files_keeps_the_shows_other_rows_and_everyones_history(
        home, fake_qbit, media_root) -> None:
    """BLOCKER 1, member A/B: E01 is in the library, A has a position on it and B a watched mark. The administrator
    adds E02 into the same show folder (file by file, round 2) and later deletes it with its files in Downloads.
    ``forget_files`` dropped every row under "Family.Show/", and the cascade A's position and B's mark."""
    admin, state, listing = home["admin"], home["state"], home["listing"]
    (media_root / E01).parent.mkdir(parents=True)
    (media_root / E01).write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 4096)
    state.indexer.scan()
    e1 = _media_id(state, E01)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES ('rowan', ?, 600, 2400, ?)", (e1, time.time()))
        conn.execute("INSERT INTO media_finished(media_id, rel_path, size, mtime, seen_at) VALUES (?, ?, 4100, 0, ?)",
                     (e1, E01, time.time()))
    content = _pack(SHOW, ("Season 01", f"{SHOW}.S01E02.mkv"))
    r = _torrent_press(admin, home["answer"], httpx.Response(200, content=content))
    assert r.status_code == 201, r.text
    digest = r.json()["info_hash"]
    (media_root / E02).write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 1020)  # what it downloaded
    state.indexer.scan()
    assert _media_id(state, E02) is not None
    _put(fake_qbit, digest, SHOW)
    fake_qbit.torrents[digest]["progress"] = 1.0
    listing[digest] = [{"name": E02, "size": 1024, "progress": 1.0}]
    assert admin.delete(f"/api/torrents/{digest}?delete_files=true").status_code == 204
    assert _media_id(state, E02) is None, "its own file's row goes at once"
    assert _media_id(state, E01) == e1, "was: every row under Family.Show/ deleted"
    with state.db.connect() as conn:
        assert conn.execute("SELECT position FROM user_playback WHERE media_id = ?", (e1,)).fetchone()[0] == 600
        assert conn.execute("SELECT COUNT(*) FROM media_finished WHERE media_id = ?", (e1,)).fetchone()[0] == 1


def test_round3_forget_files_without_a_file_list_drops_only_rows_whose_files_are_gone(home, media_root) -> None:
    """Every caller is safe: without the download's own list (qBittorrent couldn't say), a row under its folder goes
    only once its file is gone from the disk."""
    state = home["state"]
    (media_root / E01).parent.mkdir(parents=True)
    for rel in (E01, E02):
        (media_root / rel).write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 1020)
    state.indexer.scan()
    (media_root / E02).unlink()
    torrents.forget_files(state, {"content_path": f"/downloads/{SHOW}", "name": SHOW})
    assert _media_id(state, E01) is not None and _media_id(state, E02) is None


def test_a_disk_error_or_a_missing_disk_never_reads_as_files_gone(home, media_root, monkeypatch) -> None:
    """The desk's review of round 3: ``os.path.lexists`` is False on any OSError, so a disk error (EIO, ESTALE) while a
    clean-up forgot E02 dropped E01's row too, and the cascade every member's position on it. Now only "no such
    file" is gone, and with the downloads disk not there nothing is forgotten until a scan."""
    import errno

    state = home["state"]
    (media_root / E01).parent.mkdir(parents=True)
    for rel in (E01, E02):
        (media_root / rel).write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 1020)
    state.indexer.scan()
    real = os.lstat

    def failing(path, *a, **k):
        if str(path).endswith(E01):
            raise OSError(errno.EIO, "I/O error")
        return real(path, *a, **k)

    monkeypatch.setattr(os, "lstat", failing)
    (media_root / E02).unlink()
    torrents.forget_files(state, {"content_path": f"/downloads/{SHOW}", "name": SHOW})
    assert _media_id(state, E01) is not None, "a disk error is not a file gone"
    assert _media_id(state, E02) is None
    monkeypatch.setattr(os, "lstat", real)
    monkeypatch.setattr(type(state.settings.downloads_dir), "is_dir", lambda self: False)
    torrents.forget_files(state, {"content_path": f"/downloads/{SHOW}", "name": SHOW}, [E01])
    assert _media_id(state, E01) is not None, "no downloads disk: nothing forgotten"


def test_round3_the_administrators_cancel_of_a_re_add_over_its_own_leftovers_keeps_them(home, fake_qbit, media_root,
                                                                                          monkeypatch) -> None:
    """BLOCKER 2: the re-add rechecks from 0 %, so Play's cancel may delete it, and the administrator's cancel
    skipped the library rule: its leftovers, never indexed, went with "its" files."""
    admin, state = home["admin"], home["state"]
    deleted = _spy_deletes(state, monkeypatch)
    content = make_torrent(LEFT)
    assert _torrent_press(admin, home["answer"], httpx.Response(200, content=content)).status_code == 201
    digest = info_hash_of(content)
    (media_root / LEFT).write_bytes(b"\0" * 1024)  # what it downloaded, finished: never indexed (not a video name)
    os.utime(media_root / LEFT, (time.time() - 3,) * 2)
    _removed_keeping_files(fake_qbit, digest)
    assert _torrent_press(admin, home["answer"], httpx.Response(200, content=content)).status_code == 201
    _put(fake_qbit, digest, LEFT)
    fake_qbit.torrents[digest].update(progress=0.0, state="checkingDL", content_path=f"/downloads/{LEFT}")
    assert admin.post(f"/api/torrents/{digest}/cancel").status_code == 204
    assert deleted == [([digest], False)], "was: removed with its files (the leftovers)"
    assert (media_root / LEFT).exists()


def test_round3_guard_a_cancel_of_a_fresh_copy_still_deletes_its_own_partial_data(home, fake_qbit, media_root,
                                                                                   monkeypatch) -> None:
    """Guard: a copy over nothing, whose file it wrote itself after its add, still goes with its files."""
    admin, state = home["admin"], home["state"]
    deleted = _spy_deletes(state, monkeypatch)
    content = make_torrent(OTHER)
    assert _torrent_press(admin, home["answer"], httpx.Response(200, content=content)).status_code == 201
    digest = info_hash_of(content)
    _put(fake_qbit, digest, OTHER)
    fake_qbit.torrents[digest].update(progress=0.2, added_on=int(time.time()) - 5, content_path=f"/downloads/{OTHER}")
    (media_root / OTHER).write_bytes(b"\0" * 200)
    assert admin.post(f"/api/torrents/{digest}/cancel").status_code == 204
    assert deleted == [([digest], True)]


@pytest.mark.parametrize("spoil", ["a stray file", "bigger than its length", "a second hard link",
                                   "a symlinked folder"])
def test_round3_leftovers_are_its_own_only_when_its_file_list_covers_everything_there(home, fake_qbit, media_root,
                                                                                       tmp_path, spoil) -> None:
    """The MAJOR: a newer file time proved nothing (a cp, an rsync without -t or a remux at that name read as its
    own, and qBittorrent's recheck then wrote over it). Every file under the name must be one of this torrent's,
    no bigger than its length, with nothing else there."""
    member_, answer = home["member"], home["answer"]
    content = _pack(LEFT, (f"{LEFT}.mkv",), ("Subs", "en.srt"))
    first = _torrent_press(member_, answer, httpx.Response(200, content=content))
    assert first.status_code == 201
    _removed_keeping_files(fake_qbit, first.json()["info_hash"])
    folder = media_root / LEFT
    if spoil == "a symlinked folder":
        real = tmp_path / "elsewhere"
        real.mkdir()
        (real / f"{LEFT}.mkv").write_bytes(b"\0" * 1024)
        folder.symlink_to(real, target_is_directory=True)
    else:
        folder.mkdir()
        (folder / f"{LEFT}.mkv").write_bytes(b"\0" * (2048 if spoil == "bigger than its length" else 1024))
        if spoil == "a stray file":
            (folder / f"{LEFT}.remux.mkv").write_bytes(b"\0" * 10)
        if spoil == "a second hard link":
            os.link(folder / f"{LEFT}.mkv", tmp_path / "library-copy.mkv")
    again = _torrent_press(member_, answer, httpx.Response(200, content=content))
    assert (again.status_code, again.json().get("detail")) == (409, REFUSED), f"was 201: {again.text}"


def test_round3_guard_its_own_files_alone_still_go_through(home, fake_qbit, media_root) -> None:
    """Guard: exactly its own files (one of them only part-written), nothing else: the re-add goes through."""
    member_, answer = home["member"], home["answer"]
    content = _pack(LEFT, (f"{LEFT}.mkv",), ("Subs", "en.srt"))
    first = _torrent_press(member_, answer, httpx.Response(200, content=content))
    _removed_keeping_files(fake_qbit, first.json()["info_hash"])
    (media_root / LEFT / "Subs").mkdir(parents=True)
    (media_root / LEFT / f"{LEFT}.mkv").write_bytes(b"\0" * 1024)
    (media_root / LEFT / "Subs" / "en.srt").write_bytes(b"\0" * 300)
    assert _torrent_press(member_, answer, httpx.Response(200, content=content)).status_code == 201


def test_round3_a_re_pressed_episode_whose_show_folder_another_episode_recorded_is_refused(home, fake_qbit,
                                                                                            media_root) -> None:
    """The desk's MINOR, said: every episode torrent records the show's folder as its name, so E02 re-pressed over its
    own leftovers is refused while E01's add (another hash) claims "Family.Show" too. Safe: Play tries the next copy."""
    member_, answer = home["member"], home["answer"]
    for n in (1, 2):
        r = _torrent_press(member_, answer, httpx.Response(200, content=_pack(SHOW, ("Season 01", f"{SHOW}.S01E0{n}.mkv"))))
        assert r.status_code == 201
        _removed_keeping_files(fake_qbit, r.json()["info_hash"], home["state"])
        (media_root / f"{SHOW}/Season 01").mkdir(parents=True, exist_ok=True)
        (media_root / f"{SHOW}/Season 01/{SHOW}.S01E0{n}.mkv").write_bytes(b"\0" * 1024)
    again = _torrent_press(member_, answer, httpx.Response(200, content=_pack(SHOW, ("Season 01", f"{SHOW}.S01E02.mkv"))))
    assert again.status_code == 409


def test_round3_a_single_file_under_create_subfolder_is_checked(home, fake_qbit, media_root) -> None:
    """The desk's MINOR: qBittorrent's "Create subfolder" writes a single file into a folder named after it without
    its extension; a file there was never checked."""
    name = "Single.Film.2019.mkv"
    (media_root / "Single.Film.2019").mkdir()
    (media_root / "Single.Film.2019" / name).write_bytes(b"\0" * 64)
    r = _torrent_press(home["member"], home["answer"], httpx.Response(200, content=make_torrent(name)))
    assert r.status_code == 409, f"was 201: {r.text}"
