"""Day 27 (docs/GET-AND-PLAY.md "Day 27: the greedy layer"): the copy Play would take is warmed before the press (a
title's Play lookup, and the next episode near the end of one playing), hidden until its member presses Play.

The fake qBittorrent keeps what each add asks for (save path, tags, queue place) and answers setLocation,
setDownloadLimit and the tags as qBittorrent 5.1.0's Web API does. Nothing is downloaded. The member-A/B tests count
work (qBittorrent's calls, adds and removals), never time."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from typing import Any

import httpx
import pytest

from app import display, greedy
from app.qbit import has_tag
from tests.conftest import FakeQbit
from tests.helpers import AppRequests, on_app_loop, wait_until
from tests.helpers import until as async_until
from tests.test_accounts import create, member
from tests.test_episodes_library import CH_FILES, KESTRELYN, _local, _media
from tests.test_episodes_library import net as episodes_net  # noqa: F401 - the shows' fixture
from tests.test_local_index import make_net

URL = "/api/entertainment/releases/movie/tt1375666"
AVAIL = "/api/entertainment/availability/movie/tt1375666"
PLAY = {"wait": 5, "play": "true"}
MUTATIONS = {"add", "delete", "setLocation", "setDownloadLimit", "addTags", "removeTags", "topPrio", "setForceStart"}


class GreedyQbit(FakeQbit):
    """FakeQbit whose adds become torrents (a magnet's hash, the add's save path and tags), with qBittorrent 5.1.0's
    setLocation (the data moves: ``save_path`` and ``content_path`` follow), setDownloadLimit and tags."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[tuple[str, dict[str, str]]] = []  # (action, form) of every change, in order
        self.name = "Inception.2010.1080p.BluRay.x264-GRP"  # what an add's metadata names (the film's availability)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        action = path.rsplit("/", 1)[-1]
        form = dict(httpx.QueryParams(request.content.decode())) if request.method == "POST" else {}
        if path.startswith("/api/v2/torrents/") and action in MUTATIONS:
            self.forms.append((action, form))
        if f"SID={self.sid}" in request.headers.get("cookie", ""):
            if action == "add" and form.get("urls", "").startswith("magnet:"):
                digest = form["urls"].split("btih:", 1)[1][:40].lower()
                if digest in self.torrents or getattr(self, "refuse_adds", False):  # (day 28 round 2: refusing)
                    return httpx.Response(200, text="Fails.")
                save, name = form.get("savepath", "/downloads"), self.name
                stopped = form.get("stopped") == "true" or form.get("paused") == "true"
                self.torrents[digest] = {
                    "hash": digest, "name": name, "state": "stoppedDL" if stopped else "downloading", "progress": 0.0,
                    "force_start": False,
                    "added_on": int(time.time()), "save_path": save, "content_path": f"{save}/{name}",
                    "size": 2 * 2**30, "dlspeed": 0, "downloaded": 0, "tags": form.get("tags", ""),
                    "category": form.get("category", ""), "f_l_piece_prio": True, "seq_dl": True,
                    "dl_limit": 0, "top": form.get("addToTopOfQueue") == "true",
                }
            elif action in {"setLocation", "setDownloadLimit", "addTags", "removeTags", "setForceStart"}:
                for digest in form.get("hashes", "").split("|"):
                    torrent = self.torrents.get(digest)
                    if torrent is None:
                        continue
                    if action == "setForceStart":
                        # qBittorrent 5.1.0: on starts a stopped torrent, outside the queue (forcedDL); off, it waits
                        torrent["force_start"] = form["value"] == "true"
                        torrent["state"] = "forcedDL" if torrent["force_start"] else "downloading"
                    elif action == "setLocation":
                        torrent["save_path"] = form["location"]
                        torrent["content_path"] = f"{form['location']}/{torrent['name']}"
                    elif action == "setDownloadLimit":
                        torrent["dl_limit"] = int(form["limit"])
                    else:
                        tags = {t.strip() for t in str(torrent.get("tags") or "").split(",") if t.strip()}
                        tags = tags | {form["tags"]} if action == "addTags" else tags - {form["tags"]}
                        torrent["tags"] = ", ".join(sorted(tags))
                return httpx.Response(200)
            elif action == "topPrio":
                return httpx.Response(200)
            elif action == "files" and (torrent := self.torrents.get(request.url.params.get("hash", "").lower())):
                # Day 28 warm-cleanup: a single-file torrent's list (an adoption looks at its names first)
                return httpx.Response(200, json=[{"index": 0, "name": torrent["name"], "size": torrent["size"],
                                                  "progress": 0.0, "priority": 1, "piece_range": [0, 0]}])
        return super().handler(request)

    def warms(self) -> list[dict[str, Any]]:
        return [t for t in self.torrents.values() if has_tag(t, greedy.TAG)]

    def actions(self) -> Counter[str]:
        return Counter(a for a, _ in self.forms)


@pytest.fixture
def fake_qbit() -> GreedyQbit:
    return GreedyQbit()


def _on(client: Any) -> greedy.Greedy:
    """CLEARSTREAM_GREEDY=true for this app (its settings, and qBittorrent's client hiding warms, as build_state does)."""
    state = client.app.state.cs
    state.settings = state.settings.model_copy(update={"greedy": True})
    state.qbit.hidden_tag = greedy.TAG
    layer = greedy.of(state)
    assert layer is not None
    return layer


@pytest.fixture
def film(make_client, settings, upstream):
    """The film with a rich local-index answer (tests/test_local_index.py), signed in as the administrator."""
    return make_net(make_client, settings, upstream)


def _fresh(client: Any) -> None:
    client.app.state.cs.qbit._read_cache.clear()  # qBittorrent's reads are shared for a second


def _top(client: Any) -> dict[str, Any]:
    from app.routers.entertainment import play_order

    return play_order(client.get(URL, params={"wait": 5}).json())[0]


def _press(client: Any, release: dict[str, Any]) -> dict[str, Any]:
    resp = client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "torrent_url": release.get("torrent_url"),
        "magnet_url": release.get("magnet_url"), "title": release["title"], "attest_rights": True})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _tend(client: Any) -> None:
    layer = greedy.of(client.app.state.cs)
    assert layer is not None
    _fresh(client)
    client.portal.call(layer.tend)
    wait_until(lambda: not layer._tasks, 5)


def _start(client: Any, layer: greedy.Greedy, account: str, release: dict[str, Any],
           key: tuple[Any, ...] = ("movie", "tt0000002", None, None)) -> None:
    """``account``'s warm of ``release`` (another film's copy), as its offer starts one."""
    layer._starting[account] = token = object()
    client.portal.call(layer._start, account, key, "sheet", release, token)


def _seen(viewer: Any) -> int:
    """The rows this viewer is shown: its Downloads page and the film's availability (a member's hashes are opaque)."""
    _fresh(viewer)
    return len(viewer.get("/api/torrents").json()["torrents"]) + len(viewer.get(AVAIL).json()["downloads"])


# ------------------------------------------------------------------ the flag off


def test_with_the_flag_off_a_play_lookup_and_its_press_work_exactly_as_before(film, fake_qbit) -> None:
    """Zero change while off: a Play lookup adds nothing, and the press is one ordinary add (the save path, no tags,
    the front of the queue). A torrent tagged as a warm stays out of every answer, and start-up removes it: a flag
    turned off after it was on (the desk's review item 5; before: it was listed like any other)."""
    client = film.client
    state = client.app.state.cs
    assert state.settings.greedy is False and greedy.of(state) is None and state.qbit.hidden_tag == greedy.TAG
    release = _top(client)
    client.get(URL, params=PLAY)
    # Desk (timing lint): off, no greedy code runs at all; the press's exact calls below would show any stray add
    assert fake_qbit.actions()["add"] == 0, "a lookup never adds with the flag off"
    _press(client, release)
    assert [a for a, _ in fake_qbit.forms] == ["add", "topPrio"]
    add = fake_qbit.forms[0][1]
    assert add["savepath"] == state.settings.qbit_save_path and "tags" not in add and add["addToTopOfQueue"] == "true"
    assert not hasattr(state, "_greedy")
    digest = next(iter(fake_qbit.torrents))
    fake_qbit.torrents["ef" * 20] = {**fake_qbit.torrents[digest], "hash": "ef" * 20, "tags": greedy.TAG,
                                     "save_path": "/downloads/.cs-warm/1"}
    _fresh(client)
    assert [t["hash"] for t in client.portal.call(state.qbit.torrents)] == [digest], "a warm left over is hidden"
    # Desk review: a family torrent someone tagged cs-warm by hand, outside .cs-warm/, is never removed with its files
    fake_qbit.torrents["fa" * 20] = {**fake_qbit.torrents[digest], "hash": "fa" * 20, "tags": greedy.TAG,
                                     "save_path": "/downloads"}
    _fresh(client)
    assert client.portal.call(greedy.sweep_left, state) == 1, "start-up removes the warm whatever the flag"
    assert set(fake_qbit.torrents) == {digest, "fa" * 20}, "only the one inside .cs-warm/ went"


# ------------------------------------------------------------------ the sheet's warm


def test_a_play_lookup_warms_the_top_copy_out_of_sight_and_the_press_adopts_it(film, fake_qbit) -> None:
    """The opened sheet's lookup adds the copy Play takes first: tagged, in a dot-folder the library never scans, at
    the queue's back. Nobody's Downloads or availability lists it, the administrator's included. The press then adds
    nothing: the warm moves into the save path, its limit is lifted and its tag goes, and it is that account's add."""
    client = film.client
    layer = _on(client)
    release = _top(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: fake_qbit.warms() and not layer._tasks, 5), "before: a lookup never added anything"
    (warm,) = fake_qbit.warms()
    add = fake_qbit.forms[0][1]
    assert add["savepath"].startswith("/downloads/.cs-warm/") and add["tags"] == greedy.TAG
    assert "addToTopOfQueue" not in add, "a warm never jumps the household's queue"
    assert release["magnet_url"].lower().split("btih:")[1][:40] == warm["hash"]
    create(client, "kid")
    kid = member(client, "kid")

    async def kid_seen(req: AppRequests) -> int:
        _fresh(client)
        torrents = await req.get("/api/torrents", as_=kid)
        avail = await req.get(AVAIL, as_=kid)
        return len(torrents.json()["torrents"]) + len(avail.json()["downloads"])

    assert _seen(client) == on_app_loop(client, kid_seen) == 0
    client.app.state.cs.qbit.hidden_tag = None
    assert _seen(client) == 2, "the test's own check: unhidden, Downloads and the film's availability list it"
    client.app.state.cs.qbit.hidden_tag = greedy.TAG
    before = fake_qbit.actions()["add"]
    pressed = _press(client, release)
    assert pressed["joined"] is False and pressed["info_hash"] == warm["hash"]
    assert fake_qbit.actions()["add"] == before, "the press adds nothing: it adopts the warm"
    adopted = fake_qbit.torrents[warm["hash"]]
    assert adopted["save_path"] == "/downloads" and adopted["dl_limit"] == 0 and not has_tag(adopted, greedy.TAG)
    assert _seen(client) == 2, "pressed, it is an ordinary download"
    assert not greedy.of(client.app.state.cs)._warms


def test_a_warm_is_limited_once_its_opening_is_in_and_goes_when_the_sheet_is_left(
        film, fake_qbit, monkeypatch: pytest.MonkeyPatch) -> None:
    client = film.client
    layer = _on(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: fake_qbit.warms(), 5)
    (warm,) = fake_qbit.warms()
    _tend(client)
    assert warm["dl_limit"] == 0, "the opening still coming: no limit"
    warm["downloaded"] = client.app.state.cs.settings.greedy_warm_bytes
    _tend(client)
    assert warm["dl_limit"] == greedy.TRICKLE
    monkeypatch.setattr(greedy, "SHEET_TTL", 0.0)
    _tend(client)
    assert fake_qbit.warms() == [] and ("delete", {"hashes": warm["hash"], "deleteFiles": "true"}) in fake_qbit.forms
    assert not layer._warms


def test_a_member_has_one_warm_the_newest(film, fake_qbit) -> None:
    client = film.client
    layer = _on(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: fake_qbit.warms(), 5)
    (first,) = fake_qbit.warms()
    other = {**_top(client), "magnet_url": "magnet:?xt=urn:btih:" + "cd" * 20, "title": "Another copy"}
    _start(client, layer, "admin", other)
    assert [t["hash"] for t in fake_qbit.warms()] == ["cd" * 20]
    assert first["hash"] not in fake_qbit.torrents, "the older warm went, with its files"


def test_start_up_removes_warms_left_from_before_a_restart(film, fake_qbit) -> None:
    client = film.client
    layer = _on(client)
    fake_qbit.torrents["ef" * 20] = {"hash": "ef" * 20, "name": "left", "state": "downloading", "progress": 0.1,
                                     "save_path": "/downloads/.cs-warm/3", "tags": greedy.TAG}
    fake_qbit.torrents["aa" * 20] = {"hash": "aa" * 20, "name": "kept", "state": "downloading", "progress": 0.1,
                                     "save_path": "/downloads", "tags": ""}
    client.portal.call(layer.sweep)
    assert set(fake_qbit.torrents) == {"aa" * 20}


def test_the_library_scan_never_indexes_a_warm_s_folder(film, media_root) -> None:
    client = film.client
    warm = media_root / greedy.FOLDER / "0" / "Copy" / "Copy.mkv"
    warm.parent.mkdir(parents=True)
    warm.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    client.app.state.cs.indexer.scan()
    assert not [i for i in client.get("/api/media").json()["items"] if ".cs-warm" in i["rel_path"]]


# ------------------------------------------------------------------ privacy: member A and member B


async def _b_session(req: AppRequests, client: Any, fake_qbit: GreedyQbit, kid: Any,
                     release: dict[str, Any]) -> tuple[Counter[str], bool]:
    """B opens the film's sheet (its Play lookup) and presses Play on the app's single event loop: qBittorrent's
    changes made for B, and whether B's press found anything of A's (anything but its own add, made after B's lookup:
    a fresh add or B's own warm)."""
    layer = greedy.of(client.app.state.cs)
    assert layer is not None
    start = len(fake_qbit.forms)
    assert (await req.get(URL, params=PLAY, as_=kid)).status_code == 200
    await async_until(
        lambda: "kid" in layer._warms and len(fake_qbit.warms()) == 1 and not layer._tasks and not layer._removing,
        timeout=greedy.GONE_WAIT + 15,
    )
    resp = await req.post("/api/torrents/from-result", as_=kid, json={
        "provider": release["provider"], "torrent_url": release.get("torrent_url"),
        "magnet_url": release.get("magnet_url"), "title": release["title"], "attest_rights": True})
    assert resp.status_code == 201, resp.text
    pressed = resp.json()
    mine = fake_qbit.torrents[pressed["info_hash"]]
    work = Counter(a for a, _ in fake_qbit.forms[start:])
    return work, bool(pressed["joined"]) or work["add"] != 1 or mine["save_path"] != "/downloads"


def test_b_never_meets_a_s_warm_and_b_s_work_is_the_same_whatever_a_warmed(film, fake_qbit,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """A (the administrator) opens a title; B, a member, then opens a title and presses Play. A's warm goes once B's
    Play lookup is under way, and none of it reaches B: B's press adopts B's own warm, added after B's lookup, never
    A's and never a join. B's work is the same whether A had warmed this film or another one (caps at one: one slot
    folder), so it shows that someone had opened a title, not which. Day 27, presence channels: B's warm starts with
    A's lookup just before B's (before: none started within QUIET of A's)."""
    monkeypatch.setattr(greedy, "SLOTS", 1)
    client = film.client
    layer = _on(client)
    create(client, "kid")
    kid = member(client, "kid")
    release = _top(client)

    def scenario(same: bool) -> tuple[Counter[str], bool]:
        async def run(req: AppRequests) -> tuple[Counter[str], bool]:
            fake_qbit.torrents.clear()
            fake_qbit.forms.clear()
            layer._lost.clear()
            layer._claimed.clear()  # day 29 P0: B's press of the run before holds B's warms off that copy for 60 s
            _fresh(client)
            if same:
                assert (await req.get(URL, params=PLAY)).status_code == 200
            else:
                other = {**release, "magnet_url": "magnet:?xt=urn:btih:" + "cd" * 20, "title": "Another film's copy"}
                layer._starting["admin"] = token = object()
                await layer._start("admin", ("movie", "tt0000002", None, None), "sheet", other, token)
            await async_until(lambda: fake_qbit.warms() and "admin" in layer._warms and not layer._tasks, timeout=15)
            return await _b_session(req, client, fake_qbit, kid, release)

        return on_app_loop(client, run)

    work_same, met_same = scenario(True)
    work_other, met_other = scenario(False)
    assert not met_same and not met_other, "B's press adopts B's own warm, at the save path"
    assert work_same == work_other, (work_same, work_other)
    assert work_same["delete"] == 1 and work_same["add"] == 1, "A's warm removed, B's own warm added"
    assert work_same["setLocation"] == 1 and "admin" not in layer._warms


def test_another_member_s_play_lookup_removes_a_warm_its_prefetch_and_plain_lookups_never_do(film, fake_qbit) -> None:
    """Day 27, presence channels: a warm starts at its member's own Play lookup whoever browsed before (before: none
    within QUIET of another account's lookup), and only another account's Play lookup removes it: a prefetch (a
    hover, the sheet's local-index ask) or a plain lookup can neither offer a warm nor meet one (an add is
    ``claim``'s), so they say nothing about anyone's warm (before: any lookup removed every other account's warm)."""
    client = film.client
    layer = _on(client)
    create(client, "kid")
    kid = member(client, "kid")

    async def scenario(req: AppRequests) -> None:
        # Run both accounts on the app's single event loop (matching production) so Greedy._lock(), _tasks and
        # _removing serialize cleanly across accounts without cross-loop lock splits or orphan background tasks.
        assert (await req.get(URL, params=PLAY, as_=kid)).status_code == 200  # B opened a title just now
        await async_until(lambda: "kid" in layer._warms and not layer._tasks, timeout=15)
        assert (await req.get(URL, params=PLAY)).status_code == 200
        # A's lookup removes B's warm (started in the background by B's lookup) and qBittorrent may take up to
        # GONE_WAIT to stop listing it before A's warm of the same copy can start (desk, CI 3557).
        await async_until(
            lambda: "admin" in layer._warms and "kid" not in layer._warms and not layer._tasks
            and not layer._removing,
            timeout=greedy.GONE_WAIT + 15,
        )
        assert (await req.get(URL, params={"prefetch": "true"}, as_=kid)).status_code == 200
        assert (await req.get(URL, params={"wait": 5}, as_=kid)).status_code == 200
        # (timing lint) ``browse`` takes the warms in the request itself: none left in ``_warms`` would be a removal
        assert "admin" in layer._warms and not layer._removing, "B's prefetch and plain lookup leave A's warm"
        assert (await req.get(URL, params=PLAY, as_=kid)).status_code == 200
        await async_until(
            lambda: "admin" not in layer._warms and "kid" in layer._warms and not layer._tasks
            and not layer._removing,
            timeout=greedy.GONE_WAIT + 15,
        )

    on_app_loop(client, scenario)


def test_ready_ahead_s_add_of_a_warmed_copy_removes_the_warm_first(film, fake_qbit) -> None:
    """A server add (ready-ahead, Follow: no account) of a copy someone warmed never joins the warm: it goes, and the
    add is an ordinary one at the save path."""
    from app.routers import torrents

    client = film.client
    _on(client)
    release = _top(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: fake_qbit.warms(), 5)
    _fresh(client)
    added = client.portal.call(torrents.add_result, client.app.state.cs, release["provider"], None,
                               release["magnet_url"], release["title"])
    assert added.joined is False and fake_qbit.warms() == []
    assert fake_qbit.torrents[added.info_hash]["save_path"] == "/downloads"


# ------------------------------------------------------------------ the next episode


class NextFinder:
    """The release finder for the next episode: one well-shared copy, as the member's own lookup answers."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.asked: list[tuple[Any, ...]] = []

    async def find(self, title: Any, season: int | None, episode: int | None, *, refresh: bool = False,
                   wait: float | None = None, prefetch: bool = False, more: bool = False, settled: bool = False,
                   account: str | None = None, provisional: bool = False) -> dict[str, Any]:
        self.asked.append((title.id, season, episode, account))
        return {"complete": True, "choices": [{"recommended": True, "alternates": [], "release": {
            "title": f"Kestrelyn.S01E0{episode}.1080p.WEB.h264", "provider": "catalog_local_index",
            "magnet_url": "magnet:?xt=urn:btih:" + "4e" * 20, "torrent_url": None, "size_bytes": 2**30,
            "availability": {"level": "fast"}, "quality": {"resolution": 1080}, "compat": {"level": "direct"},
            "confidence": {}}}]}

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)


@pytest.fixture
def named_afresh():
    display._cache.clear()
    yield
    display._cache.clear()


def test_near_an_episode_s_end_its_missing_next_one_is_warmed_and_goes_when_playing_stops(
        episodes_net, named_afresh, fake_qbit, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """/display says E04 is missing while E03 plays; E03's progress saves start E04's warm (looked up as the member)
    within NEXT_LEAD of its end, not before; the press adopts it; unpressed, it goes once the saves stop."""
    client = episodes_net.client
    layer = _on(client)
    finder = NextFinder(client.app.state.cs.releases)
    client.app.state.cs.releases = finder
    _local(client, KESTRELYN)
    e03 = _media(client)[CH_FILES[2]]
    assert client.get(f"/api/media/{e03}/display").json()["next_status"]["state"] == "missing"
    assert layer._watching["admin"].episode == 4

    def save(position: float) -> None:
        resp = client.put(f"/api/playback/{e03}", json={"position": position, "duration": 3600})
        assert resp.status_code == 204, resp.text

    save(600)
    _tend(client)
    assert finder.asked == [] and fake_qbit.warms() == [], "far from the end: nothing yet"
    save(3600 - greedy.NEXT_LEAD + 5)
    _tend(client)
    assert finder.asked == [(KESTRELYN, 1, 4, "admin")], "before: nothing looked ahead"
    assert [t["hash"] for t in fake_qbit.warms()] == ["4e" * 20]
    assert layer._warms["admin"].kind == "next"
    monkeypatch.setattr(greedy, "NEXT_IDLE", 0.0)
    _tend(client)
    assert fake_qbit.warms() == [] and "4e" * 20 not in fake_qbit.torrents, "playing stopped: it goes, files and all"


def test_the_next_episode_s_warm_is_the_press_s_own_add(episodes_net, named_afresh, fake_qbit) -> None:  # noqa: F811
    client = episodes_net.client
    layer = _on(client)
    client.app.state.cs.releases = finder = NextFinder(client.app.state.cs.releases)
    _local(client, KESTRELYN)
    e03 = _media(client)[CH_FILES[2]]
    client.get(f"/api/media/{e03}/display")
    client.put(f"/api/playback/{e03}", json={"position": 3500, "duration": 3600})
    _tend(client)
    assert fake_qbit.warms()
    release = asyncio.run(finder.find(type("T", (), {"id": KESTRELYN})(), 1, 4))["choices"][0]["release"]
    pressed = _press(client, release)
    assert pressed["joined"] is False and fake_qbit.actions()["add"] == 1
    assert fake_qbit.torrents["4e" * 20]["save_path"] == "/downloads" and not layer._warms


def test_a_fake_copy_is_never_warmed(film, fake_qbit, caplog: pytest.LogCaptureFixture) -> None:
    """P0 #167 (app/fakes.py): a copy on the household's fake list is never warmed, not even out of sight; the film's
    good copy still is. The name is invented; the hash is the one fake the list starts with."""
    from app import fakes

    client = film.client
    layer = _on(client)
    release = _top(client)
    fake = {**release, "torrent_url": None, "title": "Quiet.Harbor.2019.1080p.WEB-DL",
            "magnet_url": "magnet:?xt=urn:btih:" + next(iter(fakes.SEEDED))}
    with caplog.at_level("INFO", logger="clearstream.greedy"):
        _start(client, layer, "admin", fake)
    assert not fake_qbit.warms() and not fake_qbit.actions()["add"], "before: the fake was warmed"
    assert "greedy warm skipped a fake copy" in [r.getMessage() for r in caplog.records]
    _start(client, layer, "admin", release)
    assert wait_until(lambda: fake_qbit.warms(), 5), "the test's own check: a good copy is warmed"
