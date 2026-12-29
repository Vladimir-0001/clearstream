"""#378 part 2 (docs/notes/get-and-play/real-copy.md): a copy's file list from the local index before Static lists or
adds it; a film only inside an archive is refused as a program is; a copy far shorter than the film is dead before its
first picture; and "No real copy yet." is said only with proof, the reason decided once here (``search_ending``).

Every name here is invented."""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from app import fakes, indexfiles, releases, watch
from app.routers import torrents
from tests.test_d21_download import film  # noqa: F401 - the 4:30 film fixture
from tests.test_local_index import AGGREGATE, RICH, URL, make_net, net  # noqa: F401 - the local-index fixture

MiB = 1024**2
FILM = ("Lantern.Field.2026.1080p/Lantern.Field.2026.1080p.mkv", 3 * 1024 * MiB)
NFO = ("Lantern.Field.2026.1080p/GRP.nfo", 3_000)
PROGRAM = ("Lantern.Field.2026.1080p/Lantern.Field.2026.1080p.exe", 890 * MiB)
SAMPLE = ("Lantern.Field.2026.1080p/Sample/sample.mkv", 30 * MiB)
RARS = [("Lantern.Field.2026.1080p/lf.rar", 1024 * MiB), ("Lantern.Field.2026.1080p/lf.r00", 1024 * MiB)]


@pytest.fixture(autouse=True)
def _forget():
    indexfiles.forget()
    yield
    indexfiles.forget()


# ----- archive-only, beside the program-file rule


@pytest.mark.parametrize(("files", "why"), [
    ([FILM, NFO], None),
    ([FILM, PROGRAM], fakes.PROGRAM_FILE),
    ([*RARS, NFO], fakes.ARCHIVE_ONLY),
    ([*RARS, SAMPLE], fakes.ARCHIVE_ONLY),  # a sample clip beside the .rar set is not the film
    ([("x/lf.7z", 2048 * MiB)], fakes.ARCHIVE_ONLY),
    ([("x/lf.part01.rar", 900 * MiB), ("x/lf.part02.rar", 900 * MiB)], fakes.ARCHIVE_ONLY),
    ([FILM, ("x/Extras.zip", 20 * MiB)], None),  # the film itself is there: an extras archive changes nothing
    ([*RARS, PROGRAM], fakes.PROGRAM_FILE),  # a program is said first
    ([], None),
])
def test_whole_copy_refusals(files, why) -> None:
    """Fails before: a film packed only in a .rar was taken (no ARCHIVE_ONLY)."""
    assert fakes.unsafe(files) == why


def test_an_archive_only_copy_is_refused_at_static_s_add(tmp_path) -> None:
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    assert fakes.refuse(db, "ab" * 20, [*RARS, NFO], ("Lantern.Field.2026.1080p",)) == fakes.ARCHIVE_ONLY
    # refused, never listed: the hash may be someone's download already under way (the sweep lists Static's own adds)
    assert not fakes.blocked(db, "ab" * 20)


# ----- the file list from the local index


@pytest.mark.parametrize(("url", "graphql"), [
    ("http://bitmagnet:3333/torznab/api", "http://bitmagnet:3333/graphql"),
    ("http://gluetun:3333/torznab/api/", "http://gluetun:3333/graphql"),
    ("http://bitmagnet:3333/torznab", "http://bitmagnet:3333/graphql"),
    ("http://bitmagnet:3333/api", None),
    ("", None),
])
def test_bitmagnet_s_graphql_sits_beside_its_torznab(url, graphql) -> None:
    assert indexfiles.endpoint(url) == graphql


class _Http:
    def __init__(self, answer: Any) -> None:
        self.answer, self.asked = answer, []

    async def post(self, url: str, json: dict[str, Any], timeout: float) -> Any:
        self.asked.append((url, json["variables"]["h"]))
        if isinstance(self.answer, BaseException):
            raise self.answer
        if callable(self.answer):
            return await self.answer()
        return httpx.Response(200, json=self.answer, request=httpx.Request("POST", url))


def _provider(answer: Any) -> Any:
    return SimpleNamespace(config=SimpleNamespace(url="http://bitmagnet:3333/torznab/api"), http=_Http(answer))


def _rows(h: str, files, more: bool = False) -> dict[str, Any]:
    items = [{"infoHash": h, "path": p, "size": s} for p, s in files]
    return {"data": {"torrent": {"files": {"hasNextPage": more, "items": items}}}}


def test_the_lookup_reads_lists_and_keeps_them() -> None:
    h = "c" * 40
    provider = _provider(_rows(h, [FILM, PROGRAM]))
    found = asyncio.run(indexfiles.lookup(provider, [h.upper(), "not-a-hash", None]))
    assert indexfiles.unsafe(found[h]) == fakes.PROGRAM_FILE
    asyncio.run(indexfiles.lookup(provider, [h, "d" * 40]))
    assert provider.http.asked == [("http://bitmagnet:3333/graphql", [h]), ("http://bitmagnet:3333/graphql", ["d" * 40])]


@pytest.mark.parametrize("answer", [httpx.ConnectError("refused"), ValueError("bad json")])
def test_an_index_that_fails_says_nothing_and_never_refuses(answer) -> None:
    assert asyncio.run(indexfiles.lookup(_provider(answer), ["e" * 40])) == {}


def test_a_slow_index_never_holds_the_lookup_past_its_budget() -> None:
    async def slow() -> Any:
        await asyncio.sleep(60)

    assert asyncio.run(asyncio.wait_for(indexfiles.lookup(_provider(slow), ["f" * 40]), 30)) == {}


def _as(who: str | None, provider: Any, hashes: list[str]) -> int:
    """How many hashes ``who``'s lookup asked the index for."""
    from app.providers.catalog import ASKING

    async def ask() -> int:
        ASKING.set(who)
        before = sum(len(h) for _u, h in provider.http.asked)
        await indexfiles.lookup(provider, hashes)
        return sum(len(h) for _u, h in provider.http.asked) - before

    return asyncio.run(ask())


def test_b_lookup_of_a_list_a_read_asks_the_index_itself(monkeypatch) -> None:
    """PT-88b / card rule 9: B's first lookup costs what it costs when A never asked, and B's lookups never push out
    A's (caps shrunk to 1)."""
    monkeypatch.setattr(indexfiles, "KEEP_MEMBER", 1)
    h, other = "1" * 40, "2" * 40
    provider = _provider(_rows(h, [FILM, PROGRAM]))
    assert _as("kid", provider, [other]) == 1  # B alone
    indexfiles.forget()
    assert _as("ana", provider, [h]) == 1
    assert _as("ana", provider, [h]) == 0  # A's own repeat
    assert _as("kid", provider, [h]) == 1  # B: its own ask, as if A never asked
    assert _as("kid", provider, [other]) == 1  # B's next pushes out only B's own
    assert _as("ana", provider, [h]) == 0  # A's is still kept


def test_a_cut_list_never_says_only_in_an_archive_but_still_says_program() -> None:
    cut = indexfiles.Listed([*RARS, NFO], complete=False)
    assert indexfiles.unsafe(cut) is None
    assert indexfiles.unsafe(indexfiles.Listed([*RARS, PROGRAM], complete=False)) == fakes.PROGRAM_FILE
    assert indexfiles.unsafe(None) is None


def test_static_s_magnet_add_is_refused_on_the_index_s_list(tmp_path) -> None:
    """Fails before: a magnet carries no list, so the program was seen only by the sweep, after the add."""
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    h = "a1" * 20
    provider = _provider(_rows(h, [FILM, PROGRAM]))
    state = SimpleNamespace(db=db, registry=SimpleNamespace(get_enabled=lambda _id: provider))
    with pytest.raises(HTTPException) as caught:
        asyncio.run(torrents._refuse_fake(state, h, None, ("Lantern.Field.2026.1080p",)))
    assert caught.value.status_code == 409 and caught.value.detail == fakes.REFUSED
    clean = "b2" * 20
    provider.http.answer = _rows(clean, [FILM, NFO])
    asyncio.run(torrents._refuse_fake(state, clean, None, ()))  # control: taken
    asyncio.run(torrents._refuse_fake(SimpleNamespace(db=db), "c3" * 20, None, ()))  # no index: as before


def _digest(title: str) -> str:
    return (format(abs(hash(title)) % 16**40, "040x"))[:40]  # tests/test_local_index.py's _feed


def test_the_release_lookup_hides_a_copy_the_index_lists_with_a_program(make_client, settings, upstream) -> None:
    """Fails before: it was offered (and Play's add was the first to refuse it)."""
    n = make_net(make_client, settings, upstream)
    bad = _digest(RICH[0][0])
    upstream.routes["bitmagnet/graphql"] = lambda request: httpx.Response(200, json=_rows(bad, [FILM, PROGRAM]))
    data = n.client.get(URL, params={"wait": 5}).json()
    titles = {r["title"] for c in data["choices"] for r in [c["release"], *c["alternates"]]}
    assert RICH[0][0] not in titles and RICH[1][0] in titles
    assert data["unsafe"] == {fakes.PROGRAM_FILE: 1}


# ----- the film-length check


@pytest.mark.parametrize(("seconds", "minutes", "short"), [
    (33 * 60, 120, True),  # the 12-28 still-frame clip for a two-hour film
    (60 * 60, 120, True),  # one disc of two
    (100 * 60, 120, False),  # a different cut, or long credits
    (75 * 60, 120, False),  # 62 %: not proof enough
    (15 * 60, 30, False),  # half an episode-length film, but under 20 minutes short: not proof enough
    (None, 120, False),
    (33 * 60, 0, False),  # no runtime known
])
def test_a_copy_far_shorter_than_the_film(seconds, minutes, short) -> None:
    assert watch.too_short(seconds, minutes) is short


# ----- "No real copy yet." only with proof (docs/notes/get-and-play/real-copy.md "Endings")


@pytest.mark.parametrize(("answered", "offered", "cinema", "unsure", "ending"), [
    (True, False, None, 0, watch.NO_REAL_COPY),  # every source answered: no copy, or every copy hidden as unsafe
    (False, False, None, 0, None),  # no source, or one out, failed, cut or not asked: its own words
    (True, True, None, 0, None),  # something to offer
    (True, False, {"note": "still only in cinemas"}, 0, None),  # the cinema words
    (True, False, None, 2, None),  # only copies set aside as unsure (they may be this film): no proof
])
def test_the_one_ending_table(answered, offered, cinema, unsure, ending) -> None:
    assert watch.search_ending(answered, offered, cinema, unsure) == ending


def test_a_lookup_where_every_source_answered_says_so(make_client, settings, upstream) -> None:
    """#1284 r2 (the lead), fails on 458ac132e: a good local answer skips the public sources, which were then never
    asked: no proof (its copies may all be fakes at the add). "More versions" asks them: then it is."""
    n = make_net(make_client, settings, upstream)
    data = n.client.get(URL, params={"wait": 5}).json()
    assert data["more"] == "available" and data["answered"] is False and data["ending"] is None
    more = n.client.get(URL, params={"wait": 5, "more": "true"}).json()
    assert more["complete"] is True and more["answered"] is True and more["ending"] is None


def test_a_lookup_with_a_failed_source_has_no_proof(make_client, settings, upstream) -> None:
    n = make_net(make_client, settings, upstream)
    n.local_mode = "down"
    data = n.client.get(URL, params={"wait": 5}).json()
    assert data["answered"] is False and data["ending"] is None


def test_a_dead_copy_that_is_not_the_film_says_so() -> None:
    assert {"fake", "too_short"} == watch.NOT_REAL


# ----- round 2 (desk review of #1284 r1)


def test_with_no_source_at_all_nothing_answered_so_no_proof(make_client, settings, upstream) -> None:
    """B1, fails before: zero sources gave {sources: 0, answered: True, ending: "no_real_copy"}, so Play said "No
    real copy yet." instead of "No sources are connected yet." (and the administrator lost "Add a source")."""
    from tests.conftest import login
    from tests.test_releases import _meta

    client = make_client(settings.model_copy(update={"providers_enabled": [], "local_index_url": ""}))
    login(client)
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1375666.json"] = lambda r: httpx.Response(
        200, json=_meta("tt1375666", "Inception", "movie", "2010"))
    data = client.get(URL, params={"wait": 5}).json()
    assert data["sources"] == 0 and data["answered"] is False and data["ending"] is None, data


def test_static_s_add_reads_the_list_the_members_lookup_already_read(tmp_path) -> None:
    """S2, fails before: the add route set no ASKING, so every magnet add (each of a race's 2-3) asked the index
    again, in the server's bucket rather than the member's."""
    h = "d4" * 20
    provider = _provider(_rows(h, [FILM, PROGRAM]))
    assert _as("ana", provider, [h]) == 1  # the member's release lookup read it
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    state = SimpleNamespace(db=db, registry=SimpleNamespace(get_enabled=lambda _id: provider))
    asked = len(provider.http.asked)
    from app.providers.catalog import ASKING

    async def add_as(who: str | None) -> None:
        ASKING.set(who)  # as /from-result and the race set it for the press's adds
        await torrents._refuse_fake(state, h, None, ())

    with pytest.raises(HTTPException):
        asyncio.run(add_as("ana"))
    assert len(provider.http.asked) == asked, "no second POST for the press's add"
    with pytest.raises(HTTPException):
        asyncio.run(add_as("kid"))
    assert len(provider.http.asked) == asked + 1, "another member's add is its own ask (PT-88b)"


def test_a_failed_index_is_left_alone_for_a_while(monkeypatch) -> None:
    """Nit, fails before: a failed or timed-out lookup was not remembered, so a slow index cost WAIT per source per
    search."""
    provider = _provider(httpx.ConnectError("refused"))
    assert _as("ana", provider, ["5" * 40]) == 1
    assert _as("ana", provider, ["6" * 40]) == 0, "quiet for QUIET_SECONDS: unknown, as before, at no cost"
    monkeypatch.setattr(indexfiles, "QUIET_SECONDS", 0.0)
    assert _as("ana", provider, ["6" * 40]) == 1


def test_a_copy_that_comes_back_on_the_re_judge_is_still_checked(net, upstream, monkeypatch):  # noqa: F811
    """Nit, fails before: a magnet dropped on the stand-in title that matched once the catalog's title landed was
    offered with no list check (Search.rejudge), though _collect had read its list."""
    from tests.test_d50_provisional_rejudge import (
        GOOD,
        NEAR,
        _ambiguous_until_landing,
        _ask,
        _asks_until_ready,
        _landed,
        _local,
        _offered,
        _setup,
    )

    net.public_delay = 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    _local(net, upstream, [GOOD], [NEAR])
    near = _digest(NEAR[0])
    upstream.routes["bitmagnet/graphql"] = lambda request: httpx.Response(200, json=_rows(near, [FILM, PROGRAM]))
    _ambiguous_until_landing(finder, monkeypatch)
    first = _ask(net)
    assert first["provisional"] is True and NEAR[0] not in _offered(first), first
    _landed(net, landed)
    _asks, after = _asks_until_ready(net, 5.0)
    assert after["provisional"] is False, after
    assert NEAR[0] not in _offered(after) and after["unsafe"] == {fakes.PROGRAM_FILE: 1}, after


def test_a_local_answer_before_the_source_list_still_counts_its_source(make_client, settings, upstream) -> None:
    """#1284 r3 (desk N1), fails on 31120abc3: the local index was enough while the aggregate's indexer list was still
    on its way, and the answer offered copies with "sources: 0": a press whose copies all failed said "No sources are
    connected yet." (and "Add a source" to the administrator)."""
    n = make_net(make_client, settings, upstream)
    inner = upstream.routes[AGGREGATE.format("all")]

    def slow(request: httpx.Request) -> Any:
        if dict(request.url.params).get("t") == "indexers":
            async def later() -> httpx.Response:
                await asyncio.sleep(3.0)
                return inner(request)
            return later()
        return inner(request)

    upstream.routes[AGGREGATE.format("all")] = slow
    data = n.client.get(URL, params={"wait": 5}).json()
    assert data["complete"] and data["choices"], data
    assert data["sources"] > 0, "copies offered by a source"


def _asked_as(monkeypatch) -> list[str | None]:
    """Whose index list each of Static's adds reads (``ASKING`` in the add's own context); each add then fails."""
    from app.providers.catalog import ASKING

    seen: list[str | None] = []

    async def add_result(*_args: Any, **_kwargs: Any) -> Any:
        seen.append(ASKING.get())
        raise HTTPException(409, "That copy was a fake.")

    monkeypatch.setattr(torrents, "add_result", add_result)
    return seen


def test_the_race_s_partners_read_the_presser_s_list(monkeypatch) -> None:
    """#1284 r3 (desk test gap): the race sets ASKING in its own task, so its partners' adds read the presser's list
    (one index call per press). The S2 test above set ASKING itself and passed without it."""
    from app import race

    seen = _asked_as(monkeypatch)
    state = SimpleNamespace(settings=SimpleNamespace(), db=None, auth=SimpleNamespace(is_admin=lambda _who: False))
    press = race.Race(account="ana", kind="movie", identity="tt1", handle="a" * 40)
    partner = {"provider": "local_index", "magnet_url": "magnet:?xt=urn:btih:" + "b" * 40, "title": "Film 2020"}
    with contextlib.suppress(Exception):
        asyncio.run(race._start(state, press, [partner]))
    assert seen == ["ana"]


def test_an_early_copy_reads_the_presser_s_list(monkeypatch) -> None:
    from app import linkwarm, race

    seen = _asked_as(monkeypatch)
    monkeypatch.setattr(race, "EARLY_AFTER", 0.0)
    monkeypatch.setattr(linkwarm, "in_hand", lambda _state, _r: True)
    partner = {"provider": "local_index", "magnet_url": "magnet:?xt=urn:btih:" + "c" * 40, "title": "Film 2020"}
    early = race.Early(account="ana", kind="movie", identity="tt1", tier="1080", fits=[partner])
    with contextlib.suppress(Exception):
        asyncio.run(race._early_task(SimpleNamespace(settings=SimpleNamespace(), db=None, auth=SimpleNamespace(is_admin=lambda _who: False)), early))
    assert seen == ["ana"]


def test_the_add_route_reads_the_member_s_list(make_client, settings, upstream, monkeypatch) -> None:
    """/from-result sets ASKING for its add (this request's context only)."""
    n = make_net(make_client, settings, upstream)
    seen = _asked_as(monkeypatch)
    got = n.client.post("/api/torrents/from-result", json={
        "provider": "local_index", "magnet_url": "magnet:?xt=urn:btih:" + "e" * 40, "title": "Film 2020",
        "attest_rights": True})
    assert got.status_code == 409, got.text
    assert seen == ["admin"]


KNOWN_WAIT_TEST = 30.0  # s: the catalog answer always lands (a fake upstream, in ms when the PC is calm)


@pytest.mark.parametrize("sandbox", [False, True])
def test_the_sandbox_s_films_keep_their_runtime_and_aren_t_clips(sandbox, film, upstream, authed, tmp_path,  # noqa: F811
                                                                 monkeypatch) -> None:
    """Desk rounds 3-4: the kit fills every film download from its 4:30 long film under the real catalog's runtime, so
    every gate film became a clip (too_short) at its first probe; round 4's fix gave films a 5-minute catalog runtime,
    which the app throws away (under 10 min), so picks and bitrates lost the runtime. Now only the too-short check
    reads the sandbox's film length. Fails before: r4 has no "film" rule (the stream is None), r5's 5 min reaches the
    title (its runtime "5 min")."""
    import re
    import sys
    from pathlib import Path

    from tests.test_d21_download import MOVIE
    from tests.test_releases import _meta

    kit_dir = Path(__file__).resolve().parents[1] / "scripts" / "sandbox"
    shell = (kit_dir / "sandbox.sh").read_text()
    found = re.search(r"^FILM_MINUTES_DEFAULT=(\d+)$", shell, re.M)
    assert found is not None, "sandbox.sh up has a film length for the too-short check"
    sys.path.insert(0, str(kit_dir))
    import kit
    import sbx_serve

    minutes = int(found.group(1))
    assert minutes * 60 >= kit.LONG_FILM_SECONDS, "at least the kit's long film"
    assert '"film\\": $FILM_MINUTES_DEFAULT}" > "$dir/catalog/runtime.json"' in shell, "sandbox.sh up writes it"
    from app.routers import entertainment as routes

    # The catalog's title, never the title index's stand-in (title_soon: no runtime, so no smooth flag and no too-short
    # check): at load 20+ the fake catalog's answer can miss KNOWN_WAIT's 1.5 s (12-29: one run saw smooth None).
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_WAIT_TEST)
    meta = _meta("tt1375666", "Inception", "movie", "2010")
    meta["meta"]["runtime"] = "142 min"  # the real one: the 4:30 file is a clip of it
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1375666.json"] = lambda r: httpx.Response(200, json=meta)
    if sandbox:
        monkeypatch.setattr(watch, "too_short", watch.too_short)  # undone after the test
        (tmp_path / "upcoming.json").write_text("")
        (tmp_path / "runtime.json").write_text(json.dumps({"film": minutes}))
        monkeypatch.setenv("SBX_CATALOG", str(tmp_path / "upcoming.json"))
        from app import entertainment

        monkeypatch.setattr(entertainment.EntertainmentCatalog, "detail", entertainment.EntertainmentCatalog.detail)
        assert sbx_serve.runtimes() is not None
    smooth, _found = film
    got = authed.get(MOVIE).json()  # probed: the file says 4:30
    if not sandbox:
        assert got["downloads"][0]["stream"] is None, "production: a 4:30 file of a 142-minute film is a clip"
        assert got["downloads"][0]["wait"]["dead"] == "too_short"
        return
    assert got["downloads"][0]["stream"] is not None, "the sandbox: the kit's film is the film"
    assert got["downloads"][0]["wait"].get("dead") is None
    assert smooth(100_000, probed=False) is True, "before the probe: the real 142 min judges (8.4 kB/s of film)"
    assert releases.runtime_minutes(meta["meta"]["runtime"], "movie") == 142, "a runtime the app keeps (not < 10 min)"
