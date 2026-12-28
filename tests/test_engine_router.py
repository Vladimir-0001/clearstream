"""The torrent engine router (app/engine.py, docs/TORRENT-ENGINES.md): Play's adds go to the opening engine with
the flag on, later calls follow the hash, and during the engine's own hand-over qBittorrent's row and calls win while
a delete reaches both. The opening engine here is a fake of its Web API (docs/OPENING-ENGINE.md "The engine's API"),
driven through the real ``DeadlineEngine`` client; qBittorrent is conftest's ``FakeQbit``, extended to note changes.
Rule 13: what the engine holds stays its adder's, and another member's view is the one qBittorrent alone gives."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.engine import DeadlineEngine, EngineRouter, TorrentEngine
from app.main import build_state, create_app
from app.qbit import ACCOUNT, QbitClient, QbitReadOnly
from tests.conftest import FAKE_QBIT_PASS, FAKE_QBIT_USER, FakeQbit, info_hash_of, login, make_torrent
from tests.helpers import PATIENT, admin_search

TOKEN = "engine-test-token"  # test-only fixture value, not a real credential
QB_HASH = "a" * 40
FEED = ('<rss><channel><item><title>Example Linux</title>'
        '<enclosure url="http://index.example/download"/></item></channel></rss>')


def _form(request: httpx.Request) -> dict[str, str]:
    """A request's form fields, url-encoded or multipart (the file part left out)."""
    body = request.content
    if b"Content-Disposition" in body:
        fields = re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', body, re.S)
        return {k.decode(): v.decode("latin-1") for k, v in fields}
    return dict(httpx.QueryParams(body.decode()))


class NotingQbit(FakeQbit):
    """FakeQbit that notes each change with ``qbit.ACCOUNT`` (in ``order`` too, shared with the engine's fake)."""

    def __init__(self, order: list[str] | None = None) -> None:
        super().__init__()
        self.changes: list[tuple[str, dict[str, str], str | None]] = []
        self.order = order if order is not None else []
        self.pieces: dict[str, list[int]] = {}  # pieceStates by hash
        self.refuse_adds = False  # its add answers "Fails." (as qBittorrent 5.1.0 does for a duplicate or a bad one)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        signed_in = self.sid in request.headers.get("cookie", "")
        if request.method == "POST" and path != "/api/v2/auth/login" and signed_in:
            self.changes.append((path.rsplit("/", 1)[-1], _form(request), ACCOUNT.get()))
            self.order.append("qbittorrent " + path.rsplit("/", 1)[-1])
        action, form = path.rsplit("/", 1)[-1], _form(request) if request.method == "POST" else {}
        if signed_in and action == "add" and self.refuse_adds:
            return httpx.Response(200, text="Fails.")
        if signed_in and action == "pieceStates" and request.url.params.get("hash") in self.pieces:
            return httpx.Response(200, json=self.pieces[request.url.params["hash"]])
        if signed_in and action in {"setForceStart", "addTags", "removeTags"}:  # qBittorrent 5.1.0's queue and tags
            for h in form.get("hashes", "").split("|"):
                row = self.torrents.get(h)
                if row is None:
                    continue
                tags = {t for t in str(row.get("tags") or "").split(", ") if t}
                if action == "setForceStart":
                    row["force_start"] = form["value"] == "true"
                else:
                    row["tags"] = ", ".join(sorted(tags | {form["tags"]} if action == "addTags" else tags - {form["tags"]}))
            return httpx.Response(200)
        return super().handler(request)


class FakeOpening:
    """The opening engine's Web API: qBittorrent's shapes, the token header, ``clearstream_play``, ``focus`` and
    ``health``. Each request notes ``qbit.ACCOUNT``."""

    def __init__(self, order: list[str] | None = None) -> None:
        self.torrents: dict[str, dict[str, Any]] = {}
        self.files: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []
        self.order = order if order is not None else []
        self.vpn = "up"
        self.api: int | None = 1  # health's "api" (opening_engine.API_VERSION; None: an engine that doesn't say)
        self.down = False  # True: not reachable at all
        self.add_status: int | None = None  # an add answered with this status (an engine fault, a bad token)
        self.pieces: dict[str, list[int]] = {}  # pieceStates by hash ([2, 2, 1, 0] otherwise)

    def row(self, digest: str, **fields: Any) -> dict[str, Any]:
        row = {"hash": digest, "name": "engine film", "state": "downloading", "progress": 0.3, "dlspeed": 3_000_000,
               "upspeed": 1_000, "num_seeds": 9, "num_leechs": 2, "save_path": "/downloads", "category": "clearstream",
               "engine": "opening", "deadlines": 12, "overdue": 0, "added_on": int(time.time())}
        row.update(fields)
        self.torrents[digest] = row
        return row

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("engine down")
        if request.headers.get("x-engine-token") != TOKEN:
            return httpx.Response(403)
        path = request.url.path
        body: dict[str, Any] = (json.loads(request.content) if request.headers.get("content-type") == "application/json"
                                else _form(request) if request.method == "POST" else dict(request.url.params))
        self.calls.append((path.rsplit("/", 1)[-1], body, ACCOUNT.get()))
        self.order.append("engine " + path.rsplit("/", 1)[-1])
        digest = str(body.get("hash", "")).lower()
        if path == "/api/v2/clearstream/health":
            # As the real engine (phase 2's contract suite): 200 with "vpn": "down" while the kill switch holds; only
            # an add answers 503 vpn_down then.
            return httpx.Response(200, json={"vpn": self.vpn, "interface": "tun0", "torrents": len(self.torrents),
                                             **({"api": self.api} if self.api is not None else {})})
        if path == "/api/v2/torrents/info":
            return httpx.Response(200, json=list(self.torrents.values()))
        if path == "/api/v2/torrents/add":
            if self.add_status is not None:
                return httpx.Response(self.add_status, json={"error": "fault"})
            torrent = re.search(rb"application/x-bittorrent\r\n\r\n(.*)\r\n--", request.content, re.S)
            match = re.search(r"btih:([0-9a-f]{40})", str(body.get("urls", "")).lower())
            added = info_hash_of(torrent.group(1)) if torrent else match.group(1) if match else ""
            self.row(added, progress=0.0, state="metaDL", dlspeed=0)
            return httpx.Response(200, text="Ok.")
        if path == "/api/v2/torrents/delete":  # v1: 200, skipping a hash it doesn't hold (OPENING-ENGINE.md check #1)
            for h in str(body.get("hashes", "")).split("|"):
                self.torrents.pop(h, None)
            return httpx.Response(200)
        if digest and digest not in self.torrents:
            return httpx.Response(404, text="Not Found")
        if path == "/api/v2/torrents/files":
            if digest not in self.files:
                return httpx.Response(409, json={"error": "no_metadata"})
            return httpx.Response(200, json=self.files[digest])
        if path == "/api/v2/torrents/pieceStates":
            return httpx.Response(200, json=self.pieces.get(digest, [2, 2, 1, 0]))
        if path == "/api/v2/torrents/properties":
            return httpx.Response(200, json={"save_path": "/downloads", "piece_size": 16384})
        if path == "/api/v2/clearstream/focus":
            if digest not in self.files:
                return httpx.Response(409, json={"error": "no_metadata"})
            return httpx.Response(200, json={"ok": True, "deadlines": 3})
        if path.rsplit("/", 1)[-1] in {"stop", "start", "filePrio", "topPrio", "toggleFirstLastPiecePrio"}:
            return httpx.Response(200)
        return httpx.Response(404, text="Not Found")

    def paths(self) -> list[str]:
        return [path for path, _body, _account in self.calls]


def _router(qbit: NotingQbit, opening: FakeOpening, **kwargs: Any) -> EngineRouter:
    return EngineRouter(
        QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS, transport=httpx.MockTransport(qbit.handler),
                   **kwargs),
        DeadlineEngine(TOKEN, transport=httpx.MockTransport(opening.handler), **kwargs))


def _fresh(router: EngineRouter) -> None:
    """Past the shared reads' second (each list is shared for one second, qBittorrent's and the engine's alike)."""
    router.qbittorrent._read_cache.clear()
    router.opening._read_cache.clear()


def _magnet(digest: str) -> str:
    return f"magnet:?xt=urn:btih:{digest}&dn=film"


# ----- the interface


def test_both_engines_and_the_router_take_the_interfaces_full_signatures() -> None:
    for name, member in inspect.getmembers(TorrentEngine, inspect.isfunction):
        if name.startswith("_"):
            continue
        wanted = inspect.signature(member)
        for cls in (QbitClient, DeadlineEngine, EngineRouter):
            assert inspect.signature(getattr(cls, name)) == wanted, (cls.__name__, name)


def test_flag_off_state_qbit_is_qbittorrents_own_client(settings) -> None:
    off = build_state(settings)
    on = build_state(settings.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN)}))
    # Merge desk item 4: on without a token, every engine call would be refused: qBittorrent alone, as off.
    tokenless = build_state(settings.model_copy(update={"deadline_engine": True}))
    assert type(off.qbit) is QbitClient  # nothing of app/engine.py in the path
    assert type(tokenless.qbit) is QbitClient
    assert isinstance(on.qbit, EngineRouter) and type(on.qbit.qbittorrent) is QbitClient
    assert on.qbit.opening.base_url == "http://engine"  # on the socket (deadline_engine_socket)

    async def close() -> None:
        for state in (off, on, tokenless):
            await state.qbit.aclose()
            await state.http.aclose()
            await state.entertainment.aclose()

    asyncio.run(close())


def test_flag_off_a_missing_engine_token_file_never_stops_start_up(settings, tmp_path) -> None:
    """Review: a token file named before the engine exists (the flag still off) stopped start-up with "cannot read".
    Off, it is never read; on, an unreadable one still stops start-up with its path."""
    from pathlib import Path

    from app.config import Settings

    fields = {**settings.model_dump(), "deadline_engine_token_file": Path(tmp_path / "missing-token")}
    assert Settings.model_validate(fields).deadline_engine is False
    with pytest.raises(ValueError, match="DEADLINE_ENGINE_TOKEN_FILE: cannot read"):
        Settings.model_validate({**fields, "deadline_engine": True})


# ----- routing


def test_a_play_add_goes_to_the_opening_engine_and_its_calls_follow_the_hash() -> None:
    qbit, opening = NotingQbit(), FakeOpening()
    qbit.torrents[QB_HASH] = {"hash": QB_HASH, "name": "library", "progress": 0.5, "state": "downloading",
                              "dlspeed": 1000}
    digest = "b" * 40

    async def run() -> None:
        router = _router(qbit, opening)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", trackers=True, top=True)
        assert opening.paths()[-2:] == ["health", "add"] and opening.calls[-1][1]["clearstream_play"] == "true"
        assert not qbit.added  # qBittorrent never saw it
        assert router.engine_for(digest) is router.opening and router.engine_for(QB_HASH) is router.qbittorrent
        assert await router.files(digest) == []  # 409 before the metadata: qBittorrent's empty answer
        opening.files[digest] = [{"index": 0, "name": "film.mkv", "size": 10, "priority": 1}]
        assert (await router.files(digest))[0]["name"] == "film.mkv"
        assert await router.piece_states(digest) == [2, 2, 1, 0]
        await router.focus(digest, file=0, index=[(100, 200)], need=8_388_608, position=0, bitrate=524_288)
        assert opening.calls[-1][1] == {"hash": digest, "file": 0, "index": [[100, 200]], "need": 8_388_608,
                                        "position": 0, "playing": False, "bitrate": 524_288}
        await router.focus(QB_HASH, file=0, index=[], need=1, position=0)  # qBittorrent: nothing asked
        assert not [c for c in qbit.calls if "focus" in c]
        listed = {t["hash"]: t for t in await router.torrents()}
        assert set(listed) == {QB_HASH, digest} and listed[digest]["engine"] == "opening"
        assert (await router.transfer_info())["dl_info_speed"] == 2048  # the engine's row is still metaDL
        opening.row(digest, dlspeed=3_000_000)
        _fresh(router)
        await router.torrents()
        assert (await router.transfer_info())["dl_info_speed"] == 2048 + 3_000_000
        await router.pause([QB_HASH, digest])  # one list, split by engine
        assert qbit.changes[-1][:2] == ("stop", {"hashes": QB_HASH})
        assert opening.calls[-1][:2] == ("stop", {"hashes": digest})
        await router.set_file_priority(digest, [0], 0)
        assert opening.calls[-1][0] == "filePrio"
        await router.aclose()

    asyncio.run(run())


def test_fetch_ahead_adds_and_files_stay_in_qbittorrent() -> None:
    qbit, opening = NotingQbit(), FakeOpening()
    torrent = make_torrent("ahead")

    async def run() -> None:
        router = _router(qbit, opening)
        await router.add_magnet(_magnet("c" * 40), save_path="/downloads", category="clearstream", trackers=True)
        await router.add_torrent_file("ahead.torrent", torrent, save_path="/downloads", category="clearstream")
        assert len(qbit.added) == 2 and "add" not in opening.paths() and "health" not in opening.paths()
        played = EngineRouter(router.qbittorrent, router.opening, play=False)  # the flag's Play part off
        await played.add_magnet(_magnet("d" * 40), save_path="/downloads", category="clearstream", top=True)
        assert len(qbit.added) == 3 and "add" not in opening.paths()
        await router.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("trouble", ["vpn_down", "unreachable"])
def test_with_the_engine_down_a_play_add_goes_to_qbittorrent(trouble: str) -> None:
    qbit, opening = NotingQbit(), FakeOpening()
    if trouble == "vpn_down":
        opening.vpn = "down"
    else:
        opening.down = True
    torrent = make_torrent("fallback")

    async def run() -> None:
        router = _router(qbit, opening)
        await router.add_torrent_file("f.torrent", torrent, save_path="/downloads", category="clearstream", top=True)
        assert len(qbit.added) == 1 and "add" not in opening.paths()
        assert router.engine_for(info_hash_of(torrent)) is router.qbittorrent
        await router.aclose()

    asyncio.run(run())


def test_an_engine_that_stops_answering_keeps_its_downloads_listed_without_speed() -> None:
    qbit, opening = NotingQbit(), FakeOpening()
    qbit.torrents[QB_HASH] = {"hash": QB_HASH, "name": "library", "progress": 0.5, "state": "downloading"}
    digest = "e" * 40

    async def run() -> None:
        router = _router(qbit, opening)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        await router.torrents()
        opening.down = True
        _fresh(router)
        listed = {t["hash"]: t for t in await router.torrents()}
        assert set(listed) == {QB_HASH, digest}  # never "removed": a Play waiting on it doesn't start another copy
        assert listed[digest]["dlspeed"] == 0 and listed[digest]["progress"] == 0.3
        # #150 B: the stand-in says so, for playback-info's "The download is restarting"; qBittorrent's own row doesn't
        assert listed[digest]["engine_away"] is True and "engine_away" not in listed[QB_HASH]
        await router.aclose()

    asyncio.run(run())


def test_a_beta_accounts_play_add_is_refused_and_never_falls_back_to_qbittorrent() -> None:
    """Beta's refusal of its agent accounts (CLEARSTREAM_QBIT_READONLY_ACCOUNTS) holds for the engine too."""
    qbit, opening = NotingQbit(), FakeOpening()

    async def run() -> None:
        router = _router(qbit, opening, readonly_accounts="beta-")
        ACCOUNT.set("beta-b")
        with pytest.raises(QbitReadOnly):
            await router.add_magnet(_magnet("f" * 40), save_path="/downloads", category="clearstream", top=True)
        assert "add" not in opening.paths() and not qbit.added
        await router.aclose()

    asyncio.run(run())


# ----- the engine's hand-over (the engine adds to qBittorrent itself, then forgets)


@pytest.mark.parametrize("checking", ["checkingUP", "checkingDL", "stoppedDL"])
def test_during_qbittorrents_recheck_the_engines_row_stands_and_once_it_seeds_qbittorrents_wins(checking: str) -> None:
    """OPENING-ENGINE.md check #3: a cut-down pack's hand-over rechecks in qBittorrent (added stopped, recheck, start)
    while the engine still lists it, and qBittorrent's piece map then reads half-checked. Fails before: qBittorrent's
    row and calls won as soon as it listed the hash, so a viewer's piece map went to the half-checked one."""
    qbit, opening = NotingQbit(), FakeOpening()
    digest = "1" * 40

    async def run() -> None:
        router = _router(qbit, opening)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest, progress=1.0, state="stoppedUP", dlspeed=0)
        qbit.torrents[digest] = {"hash": digest, "name": "film", "progress": 1.0 if checking == "checkingUP" else 0.4,
                                 "state": checking}  # the engine's hand-over, qBittorrent still taking it
        qbit.pieces[digest] = [2, 0, 0, 0]  # half-checked
        _fresh(router)
        listed = await router.torrents()
        assert [t["hash"] for t in listed] == [digest] and listed[0]["engine"] == "opening"  # one row: the engine's
        assert router.engine_for(digest) is router.opening
        assert await router.piece_states(digest) == [2, 2, 1, 0]  # the engine's map, not the half-checked one
        qbit.torrents[digest].update(progress=1.0, state="stalledUP")  # qBittorrent complete and seeding
        _fresh(router)
        listed = await router.torrents()
        assert [t["hash"] for t in listed] == [digest] and "engine" not in listed[0]  # one row: qBittorrent's
        assert router.engine_for(digest) is router.qbittorrent
        await router.resume([digest])
        assert qbit.changes[-1][:2] == ("start", {"hashes": digest}) and "start" not in opening.paths()
        qbit.torrents[digest]["state"] = "checkingUP"  # a later recheck someone asks for: still qBittorrent's
        _fresh(router)
        assert "engine" not in (await router.torrents())[0] and router.engine_for(digest) is router.qbittorrent
        del opening.torrents[digest]  # the engine forgets it
        _fresh(router)
        assert [t["hash"] for t in await router.torrents()] == [digest]
        assert router.engine_for(digest) is router.qbittorrent and not router._held and not router._both
        await router.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("when", ["engine only", "both list it", "engine already forgot"])
def test_deleting_an_engine_download_deletes_in_the_engine_first_then_in_qbittorrent(when: str) -> None:
    """The engine's delete cancels a hand-over in flight, so the engine never adds it back to qBittorrent after
    qBittorrent's delete; qBittorrent's delete takes the copy the hand-over may already have made."""
    order: list[str] = []
    qbit, opening = NotingQbit(order), FakeOpening(order)
    digest = "2" * 40

    async def run() -> None:
        router = _router(qbit, opening)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        if when != "engine only":
            qbit.torrents[digest] = {"hash": digest, "name": "film", "progress": 1.0, "state": "checkingUP"}
        if when == "engine already forgot":
            del opening.torrents[digest]
        order.clear()
        await router.delete([digest], delete_files=True)
        assert order == ["engine delete", "qbittorrent delete"]
        assert opening.calls[-1][1] == {"hashes": digest, "deleteFiles": "true"}
        assert qbit.changes[-1][1] == {"hashes": digest, "deleteFiles": "true"}
        assert digest not in opening.torrents and digest not in qbit.torrents
        assert router.engine_for(digest) is router.qbittorrent
        await router.aclose()

    asyncio.run(run())


# ----- through the app: Get & play with the flag on, and who sees the download


@pytest.fixture
def engine_clients(settings, upstream) -> Iterator[tuple[Callable[[], TestClient], NotingQbit, FakeOpening]]:
    qbit, opening = NotingQbit(), FakeOpening()
    on = settings.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN)})
    clients: list[TestClient] = []

    def factory() -> TestClient:
        state = build_state(on, qbit_transport=httpx.MockTransport(qbit.handler),
                            http_transport=httpx.MockTransport(upstream.handler),
                            engine_transport=httpx.MockTransport(opening.handler))
        client = TestClient(create_app(state=state, start_background=False))
        client.__enter__()
        clients.append(client)
        return client

    yield factory, qbit, opening
    for c in clients:
        c.__exit__(None, None, None)


def _member(admin: TestClient, factory: Callable[[], TestClient], name: str) -> TestClient:
    assert admin.post("/api/admin/accounts", json={"username": name, "password": "member-password-1"}).status_code == 201
    other = factory()
    resp = other.post("/api/auth/login", json={"username": name, "password": "member-password-1"})
    assert resp.status_code == 200
    other.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return other


def test_get_and_play_through_the_engine_stays_the_adders_before_during_and_after_the_hand_over(engine_clients,
                                                                                                 upstream) -> None:
    factory, qbit, opening = engine_clients
    torrent = make_torrent("member film")
    digest = info_hash_of(torrent)
    upstream.routes["index.example/api"] = lambda request: httpx.Response(200, text=FEED)
    upstream.routes["index.example/download"] = lambda request: httpx.Response(200, content=torrent)
    admin = factory()
    login(admin)
    assert admin.put("/api/catalogs", json={"id": "catalog_index", "name": "Index",
                                            "url": "http://index.example/api"}).status_code == 204
    alice, bob = _member(admin, factory, "alice"), _member(admin, factory, "bob")
    result = admin_search(alice, {"provider": "catalog_index"})[0]
    added = alice.post("/api/torrents/from-result", json={"provider": "catalog_index",
                                                          "torrent_url": result["torrent_url"], "attest_rights": True})
    assert added.status_code == 201 and added.json()["joined"] is False
    assert "add" in opening.paths() and not qbit.added  # Get & play went to the opening engine
    assert opening.calls[opening.paths().index("add")][2] == "alice"  # as alice: beta's refusals apply
    with admin.app.state.cs.db.connect() as conn:
        audit = [tuple(r) for r in conn.execute("SELECT username, kind, info_hash FROM submissions")]
    assert audit == [("alice", "provider", digest)]

    def rows(client: TestClient) -> list[dict[str, Any]]:
        _fresh(client.app.state.cs.qbit)
        return [t for t in client.get("/api/torrents").json()["torrents"] if t["name"] == "member film"]

    opening.row(digest, name="member film", progress=0.4)
    assert len(rows(alice)) == 1 and rows(bob) == []  # another member's download in progress: not B's to see
    # The engine's hand-over: qBittorrent lists it (rechecking) while the engine still does.
    opening.row(digest, name="member film", progress=0.99, state="stoppedDL", dlspeed=0)
    qbit.torrents[digest] = {"hash": digest, "name": "member film", "progress": 0.99, "state": "checkingDL",
                             "save_path": "/downloads", "category": "clearstream", "added_on": int(time.time())}
    assert len(rows(alice)) == 1 and rows(bob) == []  # one row, never two; still alice's alone
    assert rows(alice)[0]["state"] == "stoppedDL"  # the engine's, while qBittorrent rechecks
    # The engine's own fields reach no answer, the member's own included (only the stage log may read them).
    assert not {"engine", "deadlines", "overdue"} & {k for t in alice.get("/api/torrents").json()["torrents"] for k in t}
    qbit.torrents[digest].update(progress=1.0, state="stalledUP")
    assert rows(alice)[0]["state"] == "stalledUP"  # qBittorrent's, once complete and seeding
    # Finished, it is the family's library file (list_torrents' rule, as qBittorrent alone gives it): B sees it, and
    # may not change it.
    assert [r["can_manage"] for r in rows(alice)] == [True] and [r["can_manage"] for r in rows(bob)] == [False]
    del opening.torrents[digest]  # the engine forgets it
    assert [r["can_manage"] for r in rows(alice)] == [True] and [r["can_manage"] for r in rows(bob)] == [False]
    with admin.app.state.cs.db.connect() as conn:
        assert [tuple(r) for r in conn.execute("SELECT username, kind, info_hash FROM submissions")] == audit
    assert not [c for c in qbit.changes if c[0] == "add"]  # the app never re-added it under anyone's name
    assert alice.app.state.cs.qbit.engine_for(digest) is alice.app.state.cs.qbit.qbittorrent


# ----- day 27, phase 1: the engine team's v1 check (docs/OPENING-ENGINE.md "Checked against the adapter")


@pytest.mark.parametrize("api", [None, 2])
def test_play_adds_go_to_the_engine_only_while_its_health_speaks_api_1(api: int | None) -> None:
    """Check #6: an engine that doesn't say ``api`` or says another one (an announced v2) never meets this v1 adapter
    silently: Play's add goes to qBittorrent. Fails before: health was read for ``vpn`` alone."""
    qbit, opening = NotingQbit(), FakeOpening()
    opening.api = api

    async def run() -> None:
        router = _router(qbit, opening)
        await router.add_magnet(_magnet("3" * 40), save_path="/downloads", category="clearstream", top=True)
        assert len(qbit.added) == 1 and "add" not in opening.paths()
        opening.api = 1
        router._health.clear()  # past HEALTH_TTL
        await router.add_magnet(_magnet("4" * 40), save_path="/downloads", category="clearstream", top=True)
        assert len(qbit.added) == 1 and "add" in opening.paths()
        await router.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("status", [500, 409, 403])
def test_any_engine_add_error_falls_back_to_qbittorrent_so_a_press_is_never_stranded(status: int) -> None:
    """An engine fault (500), a refusal of the add (409) or a token it no longer takes (403) after a good health
    answer: Play's add goes to qBittorrent. Fails before: only an unreachable engine fell back, and the press failed."""
    qbit, opening = NotingQbit(), FakeOpening()
    opening.add_status = status
    torrent = make_torrent("fault")

    async def run() -> None:
        router = _router(qbit, opening)
        await router.add_torrent_file("f.torrent", torrent, save_path="/downloads", category="clearstream", top=True)
        assert "add" in opening.paths() and len(qbit.added) == 1
        assert router.engine_for(info_hash_of(torrent)) is router.qbittorrent
        await router.aclose()

    asyncio.run(run())


def test_b_play_add_asks_the_engines_health_whether_or_not_a_just_pressed_play() -> None:
    """Health is reused for HEALTH_TTL, per account (rule 9, a member-A/B test that counts work). Fails before: every
    Play add asked health (no reuse). The A/B half: B's adds cost B the same asks whether or not A pressed Play just
    before, so B can't learn from its own add's timing that someone else just pressed Play."""

    def health_asks_for_b(a_presses: int) -> int:
        qbit, opening = NotingQbit(), FakeOpening()

        async def run() -> int:
            router = _router(qbit, opening)
            ACCOUNT.set("alice")
            for n in range(a_presses):
                await router.add_magnet(_magnet(f"{n:040x}"), save_path="/downloads", category="clearstream", top=True)
            assert opening.paths().count("health") == min(1, a_presses)  # A's second press reuses A's answer
            before = opening.paths().count("health")
            ACCOUNT.set("bob")
            for n in range(2):
                await router.add_magnet(_magnet(f"{n + 9:040x}"), save_path="/downloads", category="clearstream",
                                        top=True)
            asks = opening.paths().count("health") - before
            router._health = {who: (0.0, up) for who, (_at, up) in router._health.items()}  # past HEALTH_TTL
            await router.add_magnet(_magnet("e" * 40), save_path="/downloads", category="clearstream", top=True)
            assert opening.paths().count("health") - before == asks + 1  # asked again once it is old
            await router.aclose()
            return asks

        return asyncio.run(run())

    assert health_asks_for_b(2) == health_asks_for_b(1) == health_asks_for_b(0) == 1


def test_force_start_and_tags_reach_qbittorrent_for_its_copies_and_ask_nothing_of_the_engine() -> None:
    """Merge desk item 6: the router had no ``force_start``/``add_tags``/``remove_tags``, so with the flag on
    ``watch._force`` skipped every copy (a join in qBittorrent waited for a slot again) and ``sweep_forced`` raised.
    The engine has no queue and no tags: its share asks nothing (its API answers 404 for both)."""
    qbit, opening = NotingQbit(), FakeOpening()
    qbit.torrents[QB_HASH] = {"hash": QB_HASH, "name": "join", "progress": 0.2, "state": "queuedDL"}
    digest = "5" * 40

    async def run() -> None:
        router = _router(qbit, opening)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        asked = len(opening.calls)
        await router.add_tags([QB_HASH, digest], "cs-forced")
        await router.force_start([QB_HASH, digest], True)
        await router.force_start([digest], False)
        await router.remove_tags([digest], "cs-forced")
        assert [c[:2] for c in qbit.changes[-2:]] == [("addTags", {"hashes": QB_HASH, "tags": "cs-forced"}),
                                                      ("setForceStart", {"hashes": QB_HASH, "value": "true"})]
        assert len(opening.calls) == asked  # nothing asked of the engine
        await router.aclose()

    asyncio.run(run())


def _engine_state(qbit: NotingQbit, opening: FakeOpening, *, automation: bool = True) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(qbit=_router(qbit, opening), settings=SimpleNamespace(qbit_automation=automation))


def test_watchs_force_start_and_its_sweep_with_the_engine_on() -> None:
    """``watch.force_now`` on Play's engine copy asks nothing of either engine; on a qBittorrent copy (a join, a race
    partner taking over) it force-starts and tags it as with the flag off; ``sweep_forced`` releases a tagged copy.
    Fails before: the router had none of the three calls (AttributeError out of the sweep)."""
    from app import watch

    qbit, opening = NotingQbit(), FakeOpening()
    qbit.torrents[QB_HASH] = {"hash": QB_HASH, "name": "join", "progress": 0.2, "state": "queuedDL"}
    digest = "6" * 40
    state = _engine_state(qbit, opening)

    async def run() -> None:
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        changes, posts = len(qbit.changes), len([c for c in opening.calls if c[0] not in {"info", "health"}])
        await watch.force_now(state, digest, True)
        await watch.force_now(state, digest, False)
        assert len(qbit.changes) == changes
        assert len([c for c in opening.calls if c[0] not in {"info", "health"}]) == posts
        await watch.force_now(state, QB_HASH, True)
        assert qbit.torrents[QB_HASH]["force_start"] is True and qbit.torrents[QB_HASH]["tags"] == watch.FORCED_TAG
        _fresh(state.qbit)
        assert await watch.sweep_forced(state) == [QB_HASH]  # its wait unknown here: released
        assert qbit.torrents[QB_HASH]["force_start"] is False and not qbit.torrents[QB_HASH]["tags"]
        await state.qbit.aclose()

    asyncio.run(run())


def test_the_stuck_piece_restart_never_stops_a_torrent_the_engine_holds() -> None:
    """Check #4: ``Pieces._unstick`` stopped and started an engine-held torrent whose first missing piece sat
    requested: that drops its peers for nothing, since its deadlines already ask a second peer for a late piece. Fails
    before: the engine got stop and start. The same stuck piece in qBittorrent still restarts (the control)."""
    from app import partial

    qbit, opening = NotingQbit(), FakeOpening()
    digest = "7" * 40
    qbit.torrents[QB_HASH] = {"hash": QB_HASH, "name": "qb film", "progress": 0.3, "state": "downloading",
                              "num_seeds": 9, "num_leechs": 2, "dlspeed": 3_000_000}
    state = _engine_state(qbit, opening)

    async def run() -> None:
        router = state.qbit
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)  # 9 seeds, 2 peers, 3 MB/s: every condition of a restart holds
        await router.torrents()
        pieces = partial.Pieces(router)
        pieces.playing = lambda _h: True
        for held in (digest, QB_HASH):
            pieces._first_gap[held] = (2, time.monotonic() - 10 * partial.STUCK_SECONDS)  # piece 2 stuck for long
            _fresh(router)
            await pieces._unstick(held, [2, 2, 1, 0])
        assert not {"stop", "start"} & set(opening.paths())
        assert [c[0] for c in qbit.changes] == ["stop", "start"] and qbit.changes[0][1] == {"hashes": QB_HASH}
        await router.aclose()

    asyncio.run(run())


PIECE = 16384  # FakeOpening's properties


def _film(tmp_path: Any, digest: str, pieces: int = 8, *, name: str = "film.mp4", index: int = 0) -> Any:
    """An MP4 with its moov (its index) in the last piece, as most releases are, on disk as a download. ``index``:
    its place in a pack of such files, each ``pieces`` pieces long."""
    from app import partial

    path, size, moov = tmp_path / name, pieces * PIECE, 2048
    with path.open("wb") as fh:
        fh.write((24).to_bytes(4, "big") + b"ftypisom" + b"\x00" * 12)
        fh.write((size - 24 - moov).to_bytes(4, "big") + b"mdat")
        fh.seek(size - moov)
        fh.write(moov.to_bytes(4, "big") + b"moov" + b"\x00" * (moov - 8))
    return partial.PartialFile(digest, index, path, size, index * size, PIECE)


def _focuses(opening: FakeOpening) -> list[dict[str, Any]]:
    return [body for path, body, _account in opening.calls if path == "focus"]


def test_plays_wait_tells_the_engine_the_index_and_the_opening(tmp_path, monkeypatch) -> None:
    """Check #7: nothing called ``focus``, so with the engine on a pack episode's index came late again (the engine
    only guesses the largest file's ends). Play's wait (``opening`` with ``focus``) now sends the file, its index
    ranges and its opening. Fails before: no focus at all. A look without ``focus`` (a title sheet, another
    account's poll) sends nothing, and neither does the wait once the gate plays the file (its reads place the window)."""
    from app import partial
    from tests.helpers import until

    monkeypatch.setattr(partial, "_ranges", {})
    qbit, opening = NotingQbit(), FakeOpening()
    digest = "8" * 40
    state = _engine_state(qbit, opening)
    pf = _film(tmp_path, digest)

    async def run() -> None:
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        opening.files[digest] = [{"index": 0, "name": "film.mp4", "size": pf.size, "priority": 1}]
        opening.pieces[digest] = [2, 2, 0, 0, 0, 0, 0, 2]
        gate = partial.gate_for(state)
        gate.warm = lambda _pf: None  # no ffprobe here: the bytes decide
        await partial.opening(state, pf, 3_000_000)  # a title sheet's look
        assert _focuses(opening) == []
        found = await partial.opening(state, pf, 3_000_000, focus=True)
        sent = await until(lambda: _focuses(opening), timeout=PATIENT)
        moov = (pf.size - 2048, pf.size)
        assert sent == [{"hash": digest, "file": 0, "index": [list(moov)], "need": found["need_bytes"], "position": 0,
                         "playing": False}]
        gate._reading[pf.key] = 1  # the gate plays it now
        gate.pieces._cache.clear()
        await partial.opening(state, pf, 3_000_000, focus=True)
        assert len(_focuses(opening)) == 1
        await gate.close()
        await state.qbit.aclose()

    asyncio.run(run())


def test_the_gates_reads_move_the_engines_window_and_the_last_close_stops_it(tmp_path, monkeypatch) -> None:
    """Check #7, the gate's part: a playing read that opens (or seeks) sends its offset with ``playing: true``; the
    last read's close sends ``playing: false``, so the engine stops moving the window on its own. The warm-up probe's
    reads (``playing=False`` tokens) send nothing. Fails before: no focus."""
    from app import partial
    from tests.helpers import until

    monkeypatch.setattr(partial, "_ranges", {})
    qbit, opening = NotingQbit(), FakeOpening()
    digest = "9" * 40
    state = _engine_state(qbit, opening)
    pf = _film(tmp_path, digest)

    async def run() -> None:
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        opening.files[digest] = [{"index": 0, "name": "film.mp4", "size": pf.size, "priority": 1}]
        opening.pieces[digest] = [2] * 8
        gate = partial.gate_for(state)
        async with httpx.AsyncClient() as http:
            await http.get(await gate.url(pf, playing=False), headers={"Range": "bytes=0-99"})
            assert _focuses(opening) == []  # the warm-up probe moves nothing
            got = await http.get(await gate.url(pf), headers={"Range": f"bytes={3 * PIECE}-{3 * PIECE + 99}"})
            assert got.status_code == 206
        sent = await until(lambda: [f for f in _focuses(opening) if not f["playing"]], timeout=PATIENT)
        first = _focuses(opening)[0]
        assert first["position"] == 3 * PIECE and first["playing"] is True and first["file"] == 0
        assert first["index"] == [[pf.size - 2048, pf.size]] and first["need"] == partial.start_bytes(pf)
        assert sent[-1]["playing"] is False and sent[-1]["position"] >= 3 * PIECE
        assert not gate._focused and not gate._focus_next  # nothing left behind for the file
        await gate.close()
        await state.qbit.aclose()

    asyncio.run(run())


def test_flag_off_focus_and_the_engine_paths_cost_nothing(tmp_path, monkeypatch) -> None:
    """With CLEARSTREAM_DEADLINE_ENGINE off, ``state.qbit`` is qBittorrent's own client: Play's wait and the gate's
    reads call no ``focus`` (not even qBittorrent's no-op), start no task and keep nothing; the stuck-piece restart
    still restarts a qBittorrent torrent (zero behaviour change)."""
    from types import SimpleNamespace

    from app import partial

    monkeypatch.setattr(partial, "_ranges", {})
    called: list[str] = []

    async def focus(self: Any, info_hash: str, **_kwargs: Any) -> None:
        called.append(info_hash)

    monkeypatch.setattr(QbitClient, "focus", focus)
    qbit = NotingQbit()
    client = QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS,
                        transport=httpx.MockTransport(qbit.handler))
    state = SimpleNamespace(qbit=client, settings=SimpleNamespace(qbit_automation=True))
    pf = _film(tmp_path, QB_HASH)
    qbit.torrents[QB_HASH] = {"hash": QB_HASH, "name": "film", "progress": 0.3, "state": "downloading",
                              "num_seeds": 9, "num_leechs": 2, "dlspeed": 3_000_000}
    qbit.pieces[QB_HASH] = [2] * 8

    async def run() -> None:
        gate = partial.gate_for(state)
        gate.warm = lambda _pf: None
        await partial.opening(state, pf, 3_000_000, focus=True)
        async with httpx.AsyncClient() as http:
            assert (await http.get(await gate.url(pf), headers={"Range": "bytes=0-99"})).status_code == 206
        gate.pieces._first_gap[QB_HASH] = (2, time.monotonic() - 10 * partial.STUCK_SECONDS)
        gate.pieces.playing = lambda _h: True
        await gate.pieces._unstick(QB_HASH, [2, 2, 1, 0])
        assert called == [] and not gate._focusing and not gate._focused and not gate._focus_next
        assert [c[0] for c in qbit.changes] == ["stop", "start"]  # qBittorrent's stuck piece: restarted as before
        await gate.close()
        await client.aclose()

    asyncio.run(run())


def test_only_plays_wait_for_the_askers_own_copy_moves_the_engines_window(engine_clients, upstream,
                                                                            monkeypatch) -> None:
    """Rule 9: the deadline window is work on a download, and the availability answer is read by every member. Only
    Play's own wait (``plan=true``) for a copy this account added or joined asks for it (``focus``); a title sheet's
    look, and another member's Play on the same title, ask nothing, so B's poll costs the engine no work for A's
    download, and A's download's deadlines never move for B. Fails before: no poll ever asked for it."""
    from app import partial
    from app.routers.torrents import record_submission
    from tests.test_releases import _meta

    factory, qbit, opening = engine_clients
    digest = "c" * 40
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1375666.json"] = lambda r: httpx.Response(
        200, json=_meta("tt1375666", "Inception", "movie", "2010"))
    asked: list[tuple[str, bool]] = []

    async def stream_option(state: Any, torrent: dict[str, Any], username: str, *, film: bool = True,
                            focus: bool = False) -> dict[str, Any] | None:
        asked.append((username, focus))
        return None

    monkeypatch.setattr(partial, "stream_option", stream_option)
    admin = factory()
    login(admin)
    alice, bob = _member(admin, factory, "alice"), _member(admin, factory, "bob")
    opening.row(digest, name="Inception.2010.1080p.BluRay.x264-GRP")
    record_submission(admin.app.state.cs, "alice", "provider", _magnet(digest), digest, "Inception")
    url = "/api/entertainment/availability/movie/tt1375666"

    def poll(client: TestClient, **params: str) -> list[tuple[str, bool]]:
        asked.clear()
        _fresh(client.app.state.cs.qbit)
        assert client.get(url, params=params).status_code == 200
        return list(asked)

    assert poll(alice, hashes=digest, plan="true") == [("alice", True)]
    assert poll(alice, hashes=digest) == [("alice", False)]  # the title sheet's look
    assert poll(bob, plan="true") == [("bob", False)]  # B sees A's download as a copy of the title, moves nothing
    assert poll(bob, hashes=digest, plan="true") == [("bob", False)]  # naming A's hash changes nothing (PT-5)


# ----- the safety net (the owner, 2026-11-27: the engine is Get & play's default path, qBittorrent its fallback)


class HungOpening(FakeOpening):
    """An engine that accepts the connection and never answers ``hung`` paths (a wedged process)."""

    def __init__(self, hung: set[str], *, takes_first: bool = False) -> None:
        super().__init__()
        self.hung = hung
        self.takes_first = takes_first  # a hung path is done at once and only its answer hangs (an add taken, then slow)
        self.release = asyncio.Event()
        self.seen: list[str] = []  # every path asked, answered or not

    async def async_handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request.url.path.rsplit("/", 1)[-1])
        if request.url.path.rsplit("/", 1)[-1] in self.hung:
            if self.takes_first:
                answer = self.handler(request)
                await self.release.wait()
                return answer
            await self.release.wait()
        return self.handler(request)


def _hung_router(qbit: NotingQbit, opening: HungOpening) -> EngineRouter:
    return EngineRouter(
        QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS, transport=httpx.MockTransport(qbit.handler)),
        DeadlineEngine(TOKEN, transport=httpx.MockTransport(opening.async_handler)))


def test_a_hung_engine_costs_one_list_its_bound_and_never_every_list(monkeypatch) -> None:
    """Merge desk item 1: the engine's list was asked after qBittorrent's with the client's 10 s timeout, so a hung
    engine added 10 s to every list (34 call sites, Get & play's polls included). Now beside qBittorrent's, at most
    HEALTH_WAIT, then skipped for ENGINE_QUIET with its last rows standing in. Fails before: the list waited it out."""
    from app import engine as engine_mod

    monkeypatch.setattr(engine_mod, "HEALTH_WAIT", 1.0)
    qbit, opening = NotingQbit(), HungOpening(set())
    qbit.torrents[QB_HASH] = {"hash": QB_HASH, "name": "library", "progress": 0.5, "state": "downloading"}
    digest = "d" * 40

    async def run() -> None:
        router = _hung_router(qbit, opening)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        await router.torrents()
        opening.hung.add("info")
        asked = opening.seen.count("info")
        for _ in range(3):  # each list answers (the hung engine never does): bounded, never waited out
            _fresh(router)
            listed = {t["hash"]: t for t in await router.torrents()}
            assert set(listed) == {QB_HASH, digest} and listed[digest]["dlspeed"] == 0  # its last row, no speed
        assert opening.seen.count("info") == asked + 1  # asked once, then quiet (ENGINE_QUIET)
        opening.release.set()
        await router.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))


def test_an_engine_add_that_never_answers_goes_to_qbittorrent_within_its_bound(monkeypatch) -> None:
    """Health answered, then the add hangs: the press goes to qBittorrent after ADD_WAIT, and the next press of that
    account goes straight there. Fails before: the press waited the client's 10 s timeout."""
    from app import engine as engine_mod

    monkeypatch.setattr(engine_mod, "ADD_WAIT", 1.0, raising=False)  # (before: no bound, the press hung)
    qbit, opening = NotingQbit(), HungOpening({"add"})

    async def run() -> None:
        router = _hung_router(qbit, opening)
        await router.add_magnet(_magnet("0" * 40), save_path="/downloads", category="clearstream", top=True)
        assert len(qbit.added) == 1  # answered (the hung engine never does): in qBittorrent
        await router.add_magnet(_magnet("1" * 40), save_path="/downloads", category="clearstream", top=True)
        # The second: straight to qBittorrent (the first's fall-back also asked the engine to drop any copy: item 8).
        assert len(qbit.added) == 2 and [p for p in opening.seen if p != "delete"] == ["health", "add"]
        opening.release.set()
        await router.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))


def test_with_the_engine_dead_a_handed_over_copy_is_still_deleted_in_qbittorrent() -> None:
    """Merge desk item 2: a hash the engine handed over (``_both``) asked the engine first, which raised, so
    qBittorrent's delete never ran (a member's delete, PT-60's removal, the kept-copy sweep). Fails before: raised with
    qBittorrent's copy still there. A copy only the engine holds stays, and the delete says so."""
    from app.qbit import QbitUnavailable

    qbit, opening = NotingQbit(), FakeOpening()
    done, alone = "2" * 40, "3" * 40

    async def run() -> None:
        router = _router(qbit, opening)
        for digest in (done, alone):
            await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
            opening.row(digest)
        qbit.torrents[done] = {"hash": done, "name": "film", "progress": 1.0, "state": "stalledUP"}
        await router.torrents()
        opening.down = True
        await router.delete([done], delete_files=True)
        assert done not in qbit.torrents and router.engine_for(done) is router.qbittorrent
        with pytest.raises(QbitUnavailable):
            await router.delete([alone], delete_files=True)
        assert router.engine_for(alone) is router.opening  # still the engine's: its next delete asks it again
        await router.aclose()

    asyncio.run(run())


# ----- round 2: the desk's flag-on MAJORs (TORRENT-ENGINES.md items 7-9) and the per-hash bound (item 10)


def _adds(qbit: NotingQbit) -> list[tuple[dict[str, str], str | None]]:
    return [(form, account) for action, form, account in qbit.changes if action == "add"]


@pytest.mark.parametrize("how", ["dies", "forgets"])
def test_a_play_add_the_engine_took_and_never_listed_is_re_added_to_qbittorrent_as_the_adder(how: str) -> None:
    """Item 7: the engine takes Play's add, then dies before its next list (or answers lists without it). Fails before:
    the hash stayed in ``_held`` with no row, every call went to the engine, and nothing re-added it: a stranded press.
    Now the same add, same save path, goes to qBittorrent as the adder (alice), whoever's list noticed (bob's here)."""
    from app import engine as engine_mod
    from tests.helpers import until

    qbit, opening = NotingQbit(), FakeOpening()
    digest = "a1" * 20

    async def run() -> None:
        router = _router(qbit, opening)
        ACCOUNT.set("alice")
        await router.add_magnet(_magnet(digest), save_path="/downloads/films", category="clearstream", trackers=True,
                                top=True)
        assert "add" in opening.paths() and not _adds(qbit)
        ACCOUNT.set("bob")
        if how == "dies":
            opening.down = True  # gone at once: its connection fails, so no PENDING_WAIT to sit out
        else:
            del opening.torrents[digest]  # answering, but without it
            _fresh(router)
            await router.torrents()
            assert not _adds(qbit), "not before PENDING_WAIT"
            pending = getattr(router, "_pending", {})  # (before the fix: nothing kept, the add stranded)
            if digest in pending:
                at, who, add = pending[digest]
                pending[digest] = (at - engine_mod.PENDING_WAIT, who, add)  # PENDING_WAIT has passed
        _fresh(router)
        await router.torrents()
        [(form, account)] = await until(lambda: _adds(qbit), timeout=PATIENT)
        assert account == "alice" and digest in form["urls"] and form["savepath"] == "/downloads/films"
        assert form["category"] == "clearstream" and form.get("sequentialDownload") == "true"  # Play's add, as before
        assert router.engine_for(digest) is router.qbittorrent and digest not in router._held
        opening.down = False  # the engine back, with the copy it had: removed from it, without its files
        router.opening._down_until = 0.0  # (its client's breaker time has passed)
        opening.row(digest)
        _fresh(router)
        listed = [r for r in await router.torrents() if r["hash"] == digest]
        assert listed == []  # (qBittorrent's fake lists nothing it was asked to add) never the engine's row
        await until(lambda: digest not in opening.torrents, timeout=PATIENT)
        assert [b for p, b, _a in opening.calls if p == "delete"][-1] == {"hashes": digest, "deleteFiles": "false"}
        await router.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))


@pytest.mark.parametrize("order", ["taken before the fall-back", "taken after the fall-back"])
def test_an_add_the_engine_takes_late_never_lives_in_both_clients(order: str, monkeypatch) -> None:
    """Item 8: Play's add timed out (ADD_WAIT) and went to qBittorrent, but the engine took it too, before the
    router gave up or after. Fails before: the engine's copy lived on, its row in the list and every call its own,
    while qBittorrent downloaded the same files. Now it is removed from the engine without the files (qBittorrent's
    now), in either order, and the hash stays qBittorrent's."""
    from app import engine as engine_mod
    from tests.helpers import until

    monkeypatch.setattr(engine_mod, "ADD_WAIT", 1.0)
    qbit = NotingQbit()
    opening = HungOpening({"add"}, takes_first=order == "taken before the fall-back")
    digest = "b2" * 20

    async def run() -> None:
        router = _hung_router(qbit, opening)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        assert len(qbit.added) == 1  # the press went to qBittorrent
        if order == "taken after the fall-back":
            await until(lambda: "delete" in opening.seen, timeout=PATIENT)  # the drop found nothing yet
            opening.row(digest)  # the engine finishes taking the add the router gave up on
        _fresh(router)
        assert not [r for r in await router.torrents() if r.get("engine")]  # never the engine's row
        await until(lambda: digest not in opening.torrents, timeout=PATIENT)
        drops = [b for p, b, _a in opening.calls if p == "delete"]
        assert drops and all(b == {"hashes": digest, "deleteFiles": "false"} for b in drops)  # never its files
        assert not [c for c in qbit.changes if c[0] == "delete"]  # qBittorrent's copy untouched
        assert router.engine_for(digest) is router.qbittorrent
        await router.pause([digest])
        assert qbit.changes[-1][:2] == ("stop", {"hashes": digest})  # its calls are qBittorrent's
        opening.release.set()
        await router.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))


async def _hold_read(url: str, start: int) -> asyncio.StreamWriter:
    """A playback read that stays open (it waits at a missing piece, as ffmpeg's does)."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
    writer.write(f"GET {parts.path} HTTP/1.1\r\nHost: localhost\r\nRange: bytes={start}-\r\n\r\n".encode())
    await writer.drain()
    await reader.readuntil(b"\r\n\r\n")
    return writer


@pytest.mark.parametrize("engine", ["one window per torrent (v1)", "one window per file"])
def test_two_members_on_two_episodes_of_one_pack_never_reset_each_others_window(engine: str, tmp_path,
                                                                               monkeypatch) -> None:
    """Item 9: A plays E1 of a pack while B waits for, then plays, E2. The v1 engine keeps one window per torrent and
    a focus naming another file clears it, so before this they reset each other every poll and both stalled. Fails
    before: B's wait and B's reads sent E2's window while A read E1. Now, with v1, E1 holds it while A reads, and E2
    takes it once A stops. With an engine that announces ``"focus": "file"`` both windows are sent. Rule 9: A's
    window is the same whether or not B is there (B moves nothing of A's)."""
    from app import partial
    from tests.helpers import until

    monkeypatch.setattr(partial, "_ranges", {})
    qbit, opening = NotingQbit(), FakeOpening()
    digest = "c3" * 20
    state = _engine_state(qbit, opening)
    e1 = _film(tmp_path, digest, name="E01.mp4", index=0)
    e2 = _film(tmp_path, digest, name="E02.mp4", index=1)

    async def run() -> None:
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        opening.files[digest] = [{"index": i, "name": f.path.name, "size": f.size, "priority": 1}
                                 for i, f in enumerate((e1, e2))]
        opening.pieces[digest] = [2, 2, 2, 0, 0, 0, 0, 2] + [0] * 8  # E1 waits at piece 3, E2 at its start
        state.qbit.opening.focus_per_file = engine == "one window per file"
        gate = partial.gate_for(state)
        gate.warm = lambda _pf: None
        a = await _hold_read(await gate.url(e1), 0)  # A plays E1
        await until(lambda: _focuses(opening), timeout=PATIENT)
        await partial.opening(state, e2, 3_000_000, focus=True)  # B's Play waits for E2
        b = await _hold_read(await gate.url(e2), 0)  # ... then plays it
        await until(lambda: gate.reading(digest) == {0, 1}, timeout=PATIENT)
        if engine == "one window per file":
            await until(lambda: {f["file"] for f in _focuses(opening)} == {0, 1}, timeout=PATIENT)
        else:
            gate._focused.pop(e2.key, None)  # B's read asks at its next chunk or wait, not FOCUS_EVERY later
            for _ in range(3):
                await asyncio.sleep(partial.WAIT_POLL * 4)  # B's waiting read asks again every WAIT_POLL
            assert {f["file"] for f in _focuses(opening)} == {0}, "E2 never moved E1's window while A read"
            a.close()  # A stops: E1's last read closes and frees the window
            await until(lambda: any(f["file"] == 1 and f["playing"] for f in _focuses(opening)), timeout=PATIENT)
            files = [f["file"] for f in _focuses(opening)]
            assert files[files.index(1):] == [1] * len(files[files.index(1):]), files  # then only E2's, no ping-pong
        a.close()
        b.close()
        await gate.close()
        await state.qbit.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))


def test_a_hung_engine_holds_a_piece_map_ask_only_its_bound(monkeypatch) -> None:
    """Item 10: a hung engine made each piece-map, files or properties ask wait the client's 10 s. Now HEALTH_WAIT,
    then ``QbitUnavailable`` (the gate serves the last map; a poll answers without the stream). Fails before: hung."""
    from app import engine as engine_mod
    from app.qbit import QbitUnavailable

    monkeypatch.setattr(engine_mod, "HEALTH_WAIT", 1.0)
    qbit, opening = NotingQbit(), HungOpening({"pieceStates", "files", "properties"})
    digest = "d4" * 20

    async def run() -> None:
        router = _hung_router(qbit, opening)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        for read in (router.piece_states, router.files, router.properties):
            with pytest.raises(QbitUnavailable):
                await read(digest)
        opening.release.set()
        await router.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))


def test_a_delete_with_files_of_a_fallen_back_add_takes_the_engines_late_copy_with_its_files(monkeypatch) -> None:
    """Desk review of round 2: a fallen-back Play add (``_fallen``) deleted with its files sent the engine's late copy
    a delete WITHOUT files, so whatever the engine wrote stayed on disk after qBittorrent's files went. Now the engine's
    copy goes with the files the caller deletes; without files, it still goes without them. The delete also forgets a
    pending rescue, so a cancelled press never comes back in qBittorrent."""
    from app import engine as engine_mod
    from tests.helpers import until

    monkeypatch.setattr(engine_mod, "ADD_WAIT", 1.0)
    qbit = NotingQbit()
    opening = HungOpening({"add"}, takes_first=True)
    digest = "d4" * 20

    async def run() -> None:
        router = _hung_router(qbit, opening)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        assert digest in router._fallen
        await until(lambda: "delete" in opening.seen, timeout=PATIENT)  # the fall-back's own drop, without files
        router._pending[digest] = (0.0, "member-a", qbit.added.__len__)  # (as a rescue still to come would hold it)
        await router.delete([digest], delete_files=True)
        assert digest not in router._pending
        drops = [b for p, b, _a in opening.calls if p == "delete"]
        assert drops[-1] == {"hashes": digest, "deleteFiles": "true"}, drops
        opening.release.set()
        await router.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))


def test_a_second_press_of_a_fallen_back_hash_goes_to_qbittorrent() -> None:
    """Desk review of round 2: while a hash is qBittorrent's (``_fallen``), another press of it went to a live engine
    and cleared the guard, so both clients downloaded the same files (item 8 again). Now it goes to qBittorrent."""
    qbit, opening = NotingQbit(), FakeOpening()
    digest = "e5" * 20

    async def run() -> None:
        router = _router(qbit, opening)
        router._fallen[digest] = time.monotonic() + 600
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        assert not [c for c in opening.calls if c[0] == "add"]
        assert len(qbit.added) == 1 and digest in router._fallen
        await router.aclose()

    asyncio.run(run())


# ----- round 3: the desk's step-4 conditions (TORRENT-ENGINES.md "Round 3")


@pytest.mark.parametrize("case", ["remove, keep files", "remove with files", "another account added it since"])
def test_a_removal_during_a_hand_over_follows_the_copy_into_qbittorrent_unless_someone_wants_it(case: str) -> None:
    """Round 3, item 1: a member removes an engine copy while the engine hands it over, before the hand-over's
    qBittorrent add. The app's qBittorrent delete finds nothing, and the engine's delete without files leaves the
    hand-over to finish (the router's own drop needs that), so qBittorrent kept seeding what the member removed. Fails
    before: nothing removed it from qBittorrent. Now the removal follows the copy there as the member (with or without
    files, as asked), unless another account added or joined it since (``torrents.claimed_since``, the P0 rule)."""
    from tests.helpers import until

    qbit, opening = NotingQbit(), FakeOpening()
    digest = "f6" * 20
    asked: list[tuple[str, str | None, float]] = []

    async def run() -> None:
        router = _router(qbit, opening)

        def claimed(info_hash: str, account: str | None, since: float) -> bool:
            asked.append((info_hash, account, since))
            return case == "another account added it since"

        router.claimed = claimed
        ACCOUNT.set("alice")
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest, progress=1.0, state="stoppedUP")  # complete: the engine is handing it over
        await router.torrents()
        began = time.time()
        await router.delete([digest], delete_files=case == "remove with files")
        assert digest not in opening.torrents and digest not in qbit.torrents  # qBittorrent's delete found nothing
        ACCOUNT.set("bob")  # whoever's list sees the hand-over land
        qbit.torrents[digest] = {"hash": digest, "name": "film", "progress": 1.0, "state": "checkingUP"}
        _fresh(router)
        await router.torrents()
        if case == "another account added it since":
            await until(lambda: asked, timeout=PATIENT)  # the ownership rule was asked, as alice, since her removal
            await until(lambda: not router._following, timeout=PATIENT)
        else:
            await until(lambda: digest not in qbit.torrents, timeout=PATIENT)
        assert asked and asked[0][:2] == (digest, "alice") and asked[0][2] >= began - 1
        deletes = [(form, who) for action, form, who in qbit.changes if action == "delete"]
        if case == "another account added it since":
            assert digest in qbit.torrents and len(deletes) == 1  # theirs now: only the app's first delete
        else:
            assert digest not in qbit.torrents
            # Desk review: always without files: the route's file guards were judged at removal time, and the
            # engine's own with-files job takes the files it wrote
            assert deletes[-1] == ({"hashes": digest, "deleteFiles": "false"}, "alice")
        await router.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))


def test_adding_a_removed_hash_again_stops_its_removal_from_following_it() -> None:
    """Round 3, item 1 (a guard on the fix, passing before it too): a fresh add of the hash (any account, any engine)
    is a new download; an earlier removal never takes it out of qBittorrent."""
    from tests.helpers import until

    qbit, opening = NotingQbit(), FakeOpening()
    digest = "a7" * 20

    async def run() -> None:
        router = _router(qbit, opening)
        router.claimed = lambda *_args: False
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        await router.torrents()
        await router.delete([digest], delete_files=False)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream")  # ready-ahead's
        qbit.torrents[digest] = {"hash": digest, "name": "film", "progress": 0.1, "state": "downloading"}
        _fresh(router)
        await router.torrents()
        await until(lambda: not router._tasks, timeout=PATIENT)
        assert digest in qbit.torrents and len([c for c in qbit.changes if c[0] == "delete"]) == 1
        await router.aclose()

    asyncio.run(run())


def _deletes(opening: FakeOpening, digest: str) -> list[str]:
    return [b["deleteFiles"] for p, b, _a in opening.calls if p == "delete" and b.get("hashes") == digest]


@pytest.mark.parametrize("case", ["taken before the fall-back", "taken after the fall-back", "its files are shared",
                                  "qBittorrent holds it after all", "the rescue's add"])
def test_when_qbittorrent_refuses_the_fall_back_too_only_the_engines_own_files_go_and_the_press_fails(
        case: str, monkeypatch) -> None:
    """Round 3, item 2: the fall-back's (or a rescue's) own qBittorrent add fails. Before, the engine's copy was
    dropped WITHOUT its files first, so the partial files it wrote for that press stayed on disk with nobody holding
    them, and a rescue's failure was only logged. Fails before: the engine got deleteFiles=false. Now its copy goes
    with the files it wrote, but never files anyone else holds: shared ones (``shares_files``: another download's, a
    library file's) stay, and a hash qBittorrent lists after all is qBittorrent's. The press's add raises (it says it
    failed, or the page starts its next copy)."""
    from app import engine as engine_mod
    from app.qbit import QbitError
    from tests.helpers import until

    monkeypatch.setattr(engine_mod, "ADD_WAIT", 1.0)
    qbit = NotingQbit()
    qbit.refuse_adds = True
    opening = HungOpening({"add"}, takes_first=case != "taken after the fall-back")
    digest = "b8" * 20
    shared: list[tuple[str, int, list[str] | None]] = []

    async def run() -> None:
        router = _hung_router(qbit, opening)

        def shares(row: dict[str, Any], others: list[dict[str, Any]], files: list[str] | None) -> bool:
            shared.append((row["hash"], len(others), files))
            return case == "its files are shared"

        router.shares_files = shares
        if case == "qBittorrent holds it after all":
            qbit.torrents[digest] = {"hash": digest, "name": "film", "progress": 0.5, "state": "downloading"}
        if case == "the rescue's add":
            opening.hung = set()  # the engine takes the add, then dies before its next list
            await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
            opening.down = True
            _fresh(router)
            await router.torrents()  # the rescue: its qBittorrent add is refused, in the background
            await until(lambda: _adds(qbit), timeout=PATIENT)  # the rescue's add, refused
            await until(lambda: not router._tasks, timeout=PATIENT)
            opening.down, router.opening._down_until = False, 0.0  # the engine back, with what it wrote
        else:
            with pytest.raises(QbitError):  # the press is told: qBittorrent refused it too
                await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
            if case == "taken after the fall-back":
                opening.row(digest)  # the engine finishes taking the add the router gave up on
        _fresh(router)
        listed = await router.torrents()
        assert not [r for r in listed if r.get("engine")]  # never the engine's row
        await until(lambda: digest not in opening.torrents, timeout=PATIENT)
        if case == "qBittorrent holds it after all":
            assert _deletes(opening, digest)[-1] == "false" and not shared  # qBittorrent's files: never deleted
        elif case == "its files are shared":
            assert _deletes(opening, digest)[-1] == "false" and shared[-1][0] == digest
        else:
            assert _deletes(opening, digest) == ["true"], _deletes(opening, digest)  # what it wrote, once
            assert shared and shared[-1][0] == digest
        assert not [c for c in qbit.changes if c[0] == "delete"]  # nothing of qBittorrent's touched
        opening.release.set()
        await router.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))


def test_build_state_wires_the_routers_ownership_rules(engine_clients) -> None:
    """The router's round-3 hooks are the app's own rules: ``claimed_since`` reads the submissions (anyone's add or
    join since the removal, the remover's too), ``shares_files`` the downloads and the library."""
    from app.routers.torrents import record_submission

    factory, _qbit, _opening = engine_clients
    client = factory()
    state = client.app.state.cs
    router = state.qbit
    digest = "c9" * 20
    before = time.time()
    record_submission(state, "alice", "provider", _magnet(digest), digest, "Film")
    assert router.claimed(digest, "alice", before - 1) is True  # desk review: alice's own new press counts too
    assert router.claimed(digest, "bob", before - 1) is True  # alice added it since bob's removal
    assert router.claimed(digest, "bob", time.time() + 1) is False  # not since
    row = {"hash": digest, "name": "Film", "content_path": "/downloads/Film", "save_path": "/downloads",
           "added_on": int(before)}
    other = {"hash": "d0" * 20, "name": "Film", "content_path": "/downloads/Film", "save_path": "/downloads"}
    assert router.shares_files(row, [other], None) is True and router.shares_files(row, [], None) is False


# ----- round 4: an app restart in the middle of each flow (TORRENT-ENGINES.md "Round 4")


def _recover(client: TestClient) -> dict[str, list[str]]:
    """The restarted app's start-up recovery (``engine.recover``, run by the lifespan with its background tasks), on
    the app's own loop. Before round 4 there was none: nothing is rebuilt."""
    from app import engine as engine_mod

    recover = getattr(engine_mod, "recover", None)
    if recover is None:
        return {}
    return client.portal.call(recover, client.app.state.cs)  # type: ignore[union-attr]


def _get_and_play(engine_clients, upstream, name: str = "member film") -> tuple[Any, TestClient, str, bytes]:
    factory, qbit, opening = engine_clients
    torrent = make_torrent(name)
    upstream.routes["index.example/api"] = lambda request: httpx.Response(200, text=FEED)
    upstream.routes["index.example/download"] = lambda request: httpx.Response(200, content=torrent)
    admin = factory()
    login(admin)
    assert admin.put("/api/catalogs", json={"id": "catalog_index", "name": "Index",
                                            "url": "http://index.example/api"}).status_code == 204
    alice = _member(admin, factory, "alice")
    result = admin_search(alice, {"provider": "catalog_index"})[0]
    added = alice.post("/api/torrents/from-result", json={"provider": "catalog_index",
                                                          "torrent_url": result["torrent_url"], "attest_rights": True})
    assert added.status_code == 201 and "add" in opening.paths() and not qbit.added  # the engine took it
    return admin, alice, info_hash_of(torrent), torrent


def test_a_restart_after_the_engine_lost_a_play_add_still_re_adds_it_to_qbittorrent(engine_clients, upstream) -> None:
    """Round 4, item 7 across a restart: the engine took alice's Play add and lost it (it died before writing its
    resume data), then the app restarted (a deploy) before its rescue. Fails before: the new app knew nothing of the
    add, so the press stayed stranded. Now the start-up rebuilds it from the press kept on disk and the two lists (the
    ``submissions`` row alone can't: its catalog link is a search's in-memory token, "Search result expired"), and
    the same .torrent goes to qBittorrent as alice."""
    from tests.helpers import wait_until

    factory, qbit, opening = engine_clients
    _admin, alice, digest, torrent = _get_and_play(engine_clients, upstream)
    kept = alice.app.state.cs.settings.data_dir / "engine-pending" / f"{digest}.json"
    assert wait_until(kept.exists)  # (round 5: written beside the press, not in its path)
    del opening.torrents[digest]  # the engine lost it ...
    opening.down = True  # ... and is down while the app restarts
    restarted = factory()
    rebuilt = _recover(restarted)
    adds = wait_until(lambda: [c for c in qbit.changes if c[0] == "add"])
    assert len(adds) == 1 and adds[0][2] == "alice"  # as the adder
    assert torrent in qbit.added[0]["body"]  # the very same .torrent (its catalog link died with the old app)
    # settled: the kept press is dropped just after qBittorrent's add returns (``_rescue_add``), so wait on it (day 28
    # round 4: read at once, it was still there on the Jetson's arm64 CI image, one run of two)
    kept_dir = restarted.app.state.cs.settings.data_dir / "engine-pending"
    assert wait_until(lambda: not list(kept_dir.glob("*.json"))), list(kept_dir.glob("*.json"))
    assert restarted.app.state.cs.qbit.engine_for(digest) is restarted.app.state.cs.qbit.qbittorrent
    assert rebuilt.get("pending") == [digest]


def test_a_restart_never_resurrects_a_play_add_its_member_cancelled(engine_clients, upstream) -> None:
    """A guard on round 4 (passes before too): a press cancelled before the restart is gone from both lists with an
    audit row after its add, so the start-up never makes it again."""
    factory, qbit, opening = engine_clients
    _admin, alice, digest, _torrent = _get_and_play(engine_clients, upstream)
    assert alice.post(f"/api/torrents/{digest}/cancel").status_code == 204
    opening.down = True  # (a down engine rescues at once: the strongest case for a wrong re-add)
    restarted = factory()
    assert not _recover(restarted).get("pending")
    router = restarted.app.state.cs.qbit
    restarted.portal.call(router.torrents)  # type: ignore[union-attr]
    from tests.helpers import wait_until

    wait_until(lambda: not router._tasks)
    assert not [c for c in qbit.changes if c[0] == "add"]
    assert not list((restarted.app.state.cs.settings.data_dir / "engine-pending").glob("*.json"))  # dropped


def test_a_restart_with_a_late_engine_copy_beside_qbittorrents_drops_it_without_its_files(engine_clients,
                                                                                         upstream) -> None:
    """Round 4, item 8 across a restart: alice's add fell back to qBittorrent, the engine took it late, and the app
    restarted before dropping it (``_fallen`` was in memory). Fails before: the new app adopted the engine's copy and,
    qBittorrent's row not seeding, listed the engine's row and sent it every call, while both wrote the same files.
    Now it is qBittorrent's: the engine's copy goes without its files. An engine copy nobody's press recorded is
    left to the engine (merge desk review: no row is no proof, so recovery never deletes files on it)."""
    from tests.helpers import wait_until

    factory, qbit, opening = engine_clients
    _admin, alice, digest, _torrent = _get_and_play(engine_clients, upstream)
    opening.row(digest, name="member film", progress=0.3)  # the engine's late copy, unfinished
    qbit.torrents[digest] = {"hash": digest, "name": "member film", "progress": 0.2, "state": "downloading",
                             "save_path": "/downloads", "category": "clearstream", "added_on": int(time.time())}
    orphan = "ab" * 20
    opening.row(orphan, name="orphan film", progress=0.1, content_path="/downloads/orphan film",
                added_on=int(time.time()) - 600)  # (round 5: from before the restart, and old enough to judge)
    restarted = factory()
    rebuilt = _recover(restarted)
    wait_until(lambda: digest not in opening.torrents)
    drops = {b["hashes"]: b["deleteFiles"] for p, b, _a in opening.calls if p == "delete"}
    assert drops == {digest: "false"} and orphan in opening.torrents
    assert rebuilt.get("fallen") == [digest] and rebuilt.get("abandoned") == [] and rebuilt.get("unknown") == [orphan]
    router = restarted.app.state.cs.qbit
    _fresh(router)
    assert router.engine_for(digest) is router.qbittorrent
    resp = restarted.post("/api/auth/login", json={"username": "alice", "password": "member-password-1"})
    restarted.headers["X-CSRF-Token"] = resp.json()["csrf_token"]  # alice, on the restarted app
    rows = [t for t in restarted.get("/api/torrents").json()["torrents"] if t["name"] == "member film"]
    assert [t["state"] for t in rows] == ["downloading"] and rows[0]["progress"] == 0.2  # qBittorrent's row


def test_a_restart_between_a_removal_and_its_hand_over_still_removes_the_copy(engine_clients, upstream) -> None:
    """Round 3's removal across a restart: alice removed her copy (keep files) while the engine handed it over, then
    the app restarted, then the hand-over's add landed in qBittorrent. Fails before: the new app forgot the removal
    and qBittorrent kept seeding it. Now the start-up rebuilds it from the audit row, and the copy goes from
    qBittorrent, without its files, as alice asked."""
    from tests.helpers import wait_until

    factory, qbit, opening = engine_clients
    _admin, alice, digest, _torrent = _get_and_play(engine_clients, upstream)
    opening.row(digest, name="member film", progress=1.0, state="stoppedUP")  # handing over
    assert alice.delete(f"/api/torrents/{digest}", params={"delete_files": "false"}).status_code == 204
    restarted = factory()
    rebuilt = _recover(restarted)
    qbit.torrents[digest] = {"hash": digest, "name": "member film", "progress": 1.0, "state": "checkingUP",
                             "save_path": "/downloads", "category": "clearstream", "added_on": int(time.time())}
    _fresh(restarted.app.state.cs.qbit)
    restarted.portal.call(restarted.app.state.cs.qbit.torrents)  # type: ignore[union-attr]  # its next list (any loop's)
    wait_until(lambda: digest not in qbit.torrents)
    assert digest not in qbit.torrents, "qBittorrent kept seeding what alice removed"
    assert [(f["deleteFiles"], who) for action, f, who in qbit.changes if action == "delete"][-1] == ("false", "alice")
    assert rebuilt.get("removed") == [digest]


def test_a_removals_follow_up_yields_to_anyone_who_took_the_copy_after_it(engine_clients) -> None:
    """Round 4 asked ``claimed_since`` to read ``torrents.ownership`` (PT-81: a re-paste never renews a claim). The
    merge desk kept its own query (TORRENT-ENGINES.md "Round 3: the merge desk's review"): this is not who holds a copy
    against its adder but whether anyone wanted it after a removal, and the follow-up removes a copy. Bob joined before
    alice's removal and pressed again after: bob wants it now, so the removal doesn't follow it (it fails safe: a copy
    kept, never one taken from someone who just pressed Play)."""
    factory, _qbit, _opening = engine_clients
    state = factory().app.state.cs
    digest = "e1" * 20
    now = time.time()
    with state.db.connect() as conn:
        for at, who, kind in ((now - 60, "alice", "provider"), (now - 50, "bob", "joined"), (now - 5, "bob", "joined")):
            conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                         "VALUES(?,?,?,?,?,?)", (at, kind, "x", digest, "Film", who))
    assert state.qbit.claimed(digest, "alice", now - 30) is True  # bob's press after the removal
    assert state.qbit.claimed(digest, "alice", now - 1) is False  # nobody's since


# ----- round 5: the desk's round-4 MAJORs (TORRENT-ENGINES.md "Round 5"); the clock is injected, nothing waits


def _restarted_router(engine_clients, now: float) -> tuple[TestClient, EngineRouter]:
    factory, _qbit, _opening = engine_clients
    client = factory()
    router = client.app.state.cs.qbit
    router.wall = lambda: now
    router.started_at = now - 30  # this process began 30 s ago
    return client, router


@pytest.mark.parametrize("case", ["added after the restart", "in the router since the restart",
                                  "a young copy from before", "no added_on", "an old copy nobody pressed"])
def test_recovery_never_abandons_a_press_it_cannot_be_sure_of(case: str, engine_clients) -> None:
    """Round 5, MAJOR 1: recovery runs beside live requests, and the Play route writes its submissions row only after
    the add returns (or never, on "database is locked"). Fails before: a press made just after the restart, with no
    row yet, was abandoned and deleted WITH its files. Now only a copy added before this process began, over
    ABANDON_AFTER old and known to nobody, is abandoned (the last case, the control); unsure, nothing is deleted."""
    from tests.helpers import wait_until

    _factory, _qbit, opening = engine_clients
    now = time.time()
    client, router = _restarted_router(engine_clients, now)
    digest = "d5" * 20
    added = {"added after the restart": now - 5, "in the router since the restart": now - 600,
             "a young copy from before": now - 40, "no added_on": 0, "an old copy nobody pressed": now - 600}[case]
    opening.row(digest, name="film", progress=0.2, added_on=int(added), content_path="/downloads/film")
    if case == "in the router since the restart":
        router._held.add(digest)  # this process's router took it (its submissions row not written yet)
    rebuilt = client.portal.call(recover_of(), client.app.state.cs)  # type: ignore[union-attr]
    if case == "an old copy nobody pressed":  # merge desk review: kept too, said as unknown (no row is no proof)
        assert rebuilt["abandoned"] == [] and rebuilt["unknown"] == [digest]
        wait_until(lambda: not router._tasks)
        assert digest in opening.torrents and not [c for c in opening.calls if c[0] == "delete"]
    else:
        assert rebuilt["abandoned"] == []
        wait_until(lambda: not router._tasks)
        assert digest in opening.torrents and not [c for c in opening.calls if c[0] == "delete"]


def recover_of() -> Any:
    from app import engine as engine_mod

    return engine_mod.recover


def _keep(client: TestClient, digest: str, at: float) -> Any:
    folder = client.app.state.cs.settings.data_dir / "engine-pending"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{digest}.json"
    path.write_text(json.dumps({"hash": digest, "magnet": _magnet(digest), "trackers": True, "save_path": "/downloads",
                                "category": "clearstream", "account": "alice", "at": at}))
    return path


def test_a_kept_press_older_than_the_window_expires_instead_of_coming_back(engine_clients) -> None:
    """Round 5, MAJOR 2: journal entries never expired, so days later a press the member had long given up came back
    as a rescue, at the front of the queue, as that member. Fails before: the old entry was made pending. Now an entry
    older than RECOVER_WINDOW is deleted at read time; a fresh one is still rescued."""
    from app import engine as engine_mod

    now = time.time()
    client, router = _restarted_router(engine_clients, now)
    old, fresh = "e6" * 20, "f7" * 20
    stale = _keep(client, old, now - engine_mod.RECOVER_WINDOW - 1)
    _keep(client, fresh, now - 10)
    rebuilt = client.portal.call(recover_of(), client.app.state.cs)  # type: ignore[union-attr]
    assert rebuilt["pending"] == [fresh] and old not in router._pending
    assert not stale.exists()


def test_recovery_asks_again_while_qbittorrent_is_down_and_gives_up_with_the_window(engine_clients) -> None:
    """Round 5, MAJOR 2: when qBittorrent didn't answer at start-up, recovery kept the journal for the next start-up
    and never asked again. Fails before: one try, nothing rebuilt. Now it asks again with a doubling wait (an
    injected sleep that moves the injected clock: no real wait) until qBittorrent answers, and stops once
    RECOVER_WINDOW has passed."""
    from app import engine as engine_mod
    from app.qbit import QbitUnavailable

    _factory, qbit, _opening = engine_clients
    now = [time.time()]
    client, router = _restarted_router(engine_clients, now[0])
    router.wall = lambda: now[0]
    digest = "a8" * 20
    _keep(client, digest, now[0] - 10)
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds
        if len(waits) == 3:
            qbit.fail_with = None  # qBittorrent answers again

    recover_soon = getattr(engine_mod, "recover_soon", None)

    async def start_up() -> None:  # what the lifespan runs (before round 5: recover once)
        if recover_soon is None:
            await engine_mod.recover(client.app.state.cs)
        else:
            await recover_soon(client.app.state.cs, sleep=sleep)

    qbit.fail_with = QbitUnavailable("qBittorrent is restarting")
    client.portal.call(start_up)  # type: ignore[union-attr]
    from tests.helpers import wait_until

    # Rebuilt once qBittorrent answered, and (45 s after the press by then, past PENDING_WAIT) rescued as alice.
    adds = wait_until(lambda: [c for c in qbit.changes if c[0] == "add"])
    assert adds and digest in adds[0][1]["urls"] and adds[0][2] == "alice"
    assert waits == [engine_mod.RECOVER_TRY * 2 ** n for n in range(3)]
    # And with qBittorrent down for good: it stops within the window.
    router._pending.clear()
    waits.clear()
    qbit.fail_with = QbitUnavailable("qBittorrent is down")
    begun = now[0]
    client.portal.call(start_up)  # type: ignore[union-attr]
    assert waits and now[0] - begun <= engine_mod.RECOVER_WINDOW and digest not in router._pending
    qbit.fail_with = None
