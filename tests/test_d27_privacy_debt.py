"""Day 27 (docs/SECURITY.md "Day 27: the manifest's debt"): the stores app/privacy_manifest.py listed as
``member-unproven``. For each, what does member B's request cost, or answer, with and without member A's?

Every test counts work (the fake upstream's requests, qBittorrent's file-list reads, catalog searches, lookups started),
never time, and the stores that keep entries are also asked with their caps shrunk to one: B's requests must never
push A's out. "alone": the same ask by a member nobody asked before."""

from __future__ import annotations

import asyncio
import contextvars
from collections import Counter
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import partial, qbit, watch
from app.entertainment import Title
from app.providers import catalog as catalog_providers
from app.providers import declarative
from app.providers.catalog import ASKING, CatalogConfig, CatalogProvider
from app.qbit import ACCOUNT
from app.routers import entertainment as routes
from app.routers import media
from tests import test_local_index, test_watch_pack_episode
from tests.test_accounts import create, member
from tests.test_library_pack_episode import _pack_fetching_episode_2
from tests.test_local_index import make_net
from tests.test_security_r5_releases import SHOW, _series
from tests.test_watch_namesakes import HOLLOWMERE, _finder

# The pack fixtures: the local index, a show whose season 2 it has only as a pack, a qBittorrent with file lists.
net, show, fake_qbit = test_local_index.net, test_watch_pack_episode.show, test_watch_pack_episode.fake_qbit
FILES = "/api/v2/torrents/files"
MAGNET = "magnet:?xt=urn:btih:" + "ab" * 20 + "&dn=Night"


def as_account(who: str | None, coro: Any) -> Any:
    """Run ``coro`` as ``who``'s request would: ASKING (searches) and qbit.ACCOUNT (Downloads) set to it."""
    context = contextvars.copy_context()
    context.run(ASKING.set, who)
    context.run(ACCOUNT.set, who)
    return context.run(asyncio.run, coro)


# ------------------------------------------------------------------ 1. the public sources' pages


def test_b_public_source_search_costs_the_same_with_or_without_a_s(authed: TestClient, upstream: Any,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """TTLCache._data and DeclarativeProvider._locks: a source's pages were kept by query for its cache TTL (5 minutes
    for the Internet Archive) for every account, so B's typed search, or Get & play lookup, of a term A had searched
    came back without the source's wait. Counted in the Internet Archive's requests. Day 32 (docs/FAMILY-SAFE.md): the
    typed search route is the administrator's alone (a member gets 403), so each account's pages are asked of the
    source itself under its ``ASKING``, as a member's Get & play lookup asks it."""
    create(authed, "kid")
    kid = member(authed, "kid")
    assert kid.get("/api/search", params={"q": "night", "scope": "public"}).status_code == 403
    provider = authed.app.state.cs.registry.providers["internet_archive"]

    def asks(who: str, q: str) -> int:
        before = sum(r.url.host == "archive.org" for r in upstream.requests)

        async def ask() -> None:
            ASKING.set(who)
            await provider.search(q, media_type=None, page=1, page_size=24)

        authed.portal.call(ask)
        return sum(r.url.host == "archive.org" for r in upstream.requests) - before

    alone = asks("sib", "nosferatu")
    assert asks("admin", "night") == alone == 1
    assert asks("admin", "night") == 0  # A's own repeat: its own page
    assert asks("kid", "night") == alone
    monkeypatch.setattr(declarative, "MEMBER_PAGES", 1)  # every cap shrunk to one page
    monkeypatch.setattr(provider.cache, "max_entries", 1)
    asks("kid", "metropolis")
    asks("kid", "sherlock")
    assert asks("admin", "night") == 0  # B's searches never pushed A's out


def test_b_public_source_search_never_joins_a_s_in_flight() -> None:
    """DeclarativeProvider._locks: one fetch per query at a time, so B's search of a term A's search was still fetching
    waited on A's and read its answer: one request to the source for both. Counted in the source's requests."""
    from tests.test_sources import PAYLOAD, base_config, make_provider

    async def scenario() -> int:
        release = asyncio.Event()
        entered: asyncio.Queue[None] = asyncio.Queue()

        async def slow(request: httpx.Request) -> httpx.Response:
            entered.put_nowait(None)
            await release.wait()
            return httpx.Response(200, json=PAYLOAD)

        provider, rec = make_provider(base_config(), slow)  # type: ignore[arg-type]

        def search(who: str) -> asyncio.Task[Any]:
            context = contextvars.copy_context()
            context.run(ASKING.set, who)
            return context.run(asyncio.ensure_future, provider.search("night", media_type=None, page=1, page_size=10))

        searches = []
        try:
            for who in ("admin", "kid"):
                searches.append(search(who))
                # Both requests must reach the source before either answer is released.
                await asyncio.wait_for(entered.get(), timeout=10)
        finally:
            release.set()
            await asyncio.gather(*searches)
        return len(rec.requests)

    assert asyncio.run(scenario()) == 2


# ------------------------------------------------------------------ 2. the namesake verdicts


def test_b_namesake_checks_never_spare_or_push_out_a_s(monkeypatch: pytest.MonkeyPatch) -> None:
    """ReleaseFinder._namesakes: keyed per member since PT-88b, but trimmed from one list for everyone, so B's checks
    pushed A's verdicts out and A's next Get & play searched the catalog again. Counted in catalog searches and
    namesake details."""
    finder, catalog = _finder()

    def cost(account: str | None, title: Title) -> tuple[int, int]:
        before = (catalog.browses, catalog.details)
        asyncio.run(finder._ambiguous(title, account))
        return catalog.browses - before[0], catalog.details - before[1]

    alone = cost("sib", HOLLOWMERE)
    assert cost("admin", HOLLOWMERE) == alone == (1, 2)
    assert cost("admin", HOLLOWMERE) == (0, 0)  # A's own verdict, kept
    assert cost("kid", HOLLOWMERE) == alone
    assert cost(None, HOLLOWMERE) == alone  # the server's own (Follow, ready-ahead) are its own too
    for name in ("NAMESAKE_ENTRIES", "NAMESAKE_MEMBER"):  # every cap shrunk to one verdict
        monkeypatch.setattr(watch, name, 1)
    for identity, name in (("tt8100012", "Skälvan"), ("tt0000002", "Nanook")):
        assert cost("kid", Title(id=identity, kind="movie", title=name, year="1922")) == (1, 0)
    assert cost(None, Title(id="tt0000003", kind="movie", title="Greed", year="1924")) == (1, 0)
    assert cost("admin", HOLLOWMERE) == (0, 0)  # neither B's checks nor the server's pushed A's out


# ------------------------------------------------------------------ 3. the indexer's download tokens


def test_b_release_tokens_never_reach_spare_or_push_out_a_s(monkeypatch: pytest.MonkeyPatch) -> None:
    """CatalogProvider.download_refs and _resolved: B never reaches A's resolution (a token is made per search, and
    only its searcher is sent it: this part held before day 27), but both were one list for everyone, 1,000 tokens
    and 64 resolutions: B's searches pushed A's out, so A's Play waited for the indexer again or found its result
    expired. Counted in the indexer's download requests."""
    fetched: list[str] = []

    def indexer(request: httpx.Request) -> httpx.Response:
        fetched.append(request.url.path)
        return httpx.Response(302, headers={"location": MAGNET})

    async def scenario() -> None:
        http = httpx.AsyncClient(transport=httpx.MockTransport(indexer))
        provider = CatalogProvider(http, CatalogConfig(id="catalog_test", name="Test", url="https://idx.example/api"))

        def token(who: str | None, path: str) -> str:
            context = contextvars.copy_context()
            context.run(ASKING.set, who)
            made = context.run(provider.register_download, f"https://idx.example/dl/{path}")
            assert made is not None
            return made

        async def resolves(name: str) -> int:
            before = len(fetched)
            assert await provider.fetch_torrent(name, 10_000) == MAGNET
            return len(fetched) - before

        mine = token("admin", "night")
        await provider.warm_torrent(mine, 10_000)  # A's search result, resolved ahead of Play
        assert await resolves(mine) == 0  # A's Play: its own resolution
        assert await resolves(token("kid", "night")) == 1  # B's Play of the same release asks the indexer
        for name in ("REFS_KEPT", "REFS_MEMBER", "RESOLVED_MAX", "RESOLVED_MEMBER"):  # every cap shrunk to one
            monkeypatch.setattr(catalog_providers, name, 1, raising=False)
        mine = token("admin", "metropolis")
        await provider.warm_torrent(mine, 10_000)
        for path in ("nosferatu", "sherlock"):
            await provider.warm_torrent(token("kid", path), 10_000)
        await provider.warm_torrent(token(None, "follow"), 10_000)  # the server's own (Follow, ready-ahead)
        assert await resolves(mine) == 0  # neither B's nor the server's pushed A's token or resolution out
        await http.aclose()

    asyncio.run(scenario())


# ------------------------------------------------------------------ 4. Downloads: what a look at a download kept


def test_a_member_s_tokens_outlast_the_lookups_kept_for_them() -> None:
    """Review: each cached lookup tokenizes up to two IMDb pages and a name query; a member's token budget holds them
    all, so a poster opened from the cache never finds its copies expired."""
    per_lookup = watch.LOCAL_PAGES * watch.LOCAL_LIMIT + watch.LOCAL_LIMIT
    assert watch.MEMBER_ENTRIES * per_lookup <= catalog_providers.REFS_MEMBER


def test_b_library_reads_a_download_as_if_nobody_had_looked(
    show: Any, fake_qbit: Any, media_root: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """state._finished_cache and _files_cache: the Library page asks qBittorrent for the file list of each download
    holding a library file (which of its files are finished, and, for a member, which it lists: PT-60), kept per
    download for 30 s for everyone (and qBittorrent's read for a second). B's page found A's look's work and asked
    nothing, so B could tell that someone had just looked at that download. Counted in qBittorrent's file-list reads."""
    client = show.client  # the administrator, who Get & played the pack: episode 1 done, episode 2 coming
    # Turning episode 2's file on also schedules qBittorrent's first/last-piece raises 1 s and 5 s later, in real
    # time. Each is a change, and a change drops qBittorrent's raw reads (app/qbit.py), so on a slow host one landed
    # between a member's two reads and counted 2. This test counts what the Library page reads, not those raises.
    monkeypatch.setattr(watch, "FIRST_LAST_AGAIN", ())
    _pack_fetching_episode_2(client, fake_qbit, media_root)
    for name in ("kid", "sib", "pal"):
        create(client, name)
    kid, sib, pal = (member(client, name) for name in ("kid", "sib", "pal"))

    # A member's page checks both completion and visibility. Keep both calls in
    # one raw-read window even if the worker gets descheduled between them.
    # Replace only qbit's module binding, never the event loop's clock.
    now = qbit.time.monotonic()
    monkeypatch.setattr(qbit, "time", SimpleNamespace(monotonic=lambda: now))

    def reads(viewer: TestClient) -> int:
        before = fake_qbit.calls.count(FILES)
        assert viewer.get("/api/library", params={"kind": "series"}).status_code == 200
        return fake_qbit.calls.count(FILES) - before

    alone = reads(pal)
    assert reads(sib) == alone == 1  # A
    assert reads(sib) == 0  # A's own repeat: its own looks
    assert reads(kid) == alone  # B, right after A
    assert reads(client) == alone  # the administrator's view: its own looks, as before
    now += 2  # the raw read expired, but the member's two higher-level caches still cover the pack
    assert reads(sib) == 0


def test_a_handed_download_is_named_by_the_catalog_not_its_release(show: Any, fake_qbit: Any, media_root: Any) -> None:
    """PT-93 (pentest cycle 27): a member handed another account's download in progress (its availability answer
    carried the file) read the release's name and folder in the Library's ``downloading``, while GET /api/media/{id}
    names it "Crown of Embers · S2 · E2" (PT-13). The administrator, who added it, still reads the release."""
    client = show.client
    _, ids = _pack_fetching_episode_2(client, fake_qbit, media_root)
    create(client, "kid")
    kid = member(client, "kid")
    state = client.app.state.cs
    episode_2 = ids[f"{test_watch_pack_episode.PACK}/Crown.of.Embers.S02E02.mkv"]
    media.hand_media(state, "kid", [episode_2])  # as kid's availability answer does for the file its Play streams

    def coming(viewer: TestClient) -> dict[str, Any]:
        items = viewer.get("/api/library", params={"kind": "series"}).json()["items"]
        return next(d["media"] for g in items for d in g.get("downloading", []) if d["media"]["id"] == episode_2)

    named = coming(kid)
    assert test_watch_pack_episode.PACK not in str(named) and "GRP" not in str(named)
    assert named["title"] == named["rel_path"] == kid.get(f"/api/media/{episode_2}").json()["title"]
    assert coming(client)["rel_path"].startswith(test_watch_pack_episode.PACK)  # the adder's own view


def test_b_pack_progress_and_file_lists_cost_the_same_with_or_without_a_s(monkeypatch: pytest.MonkeyPatch) -> None:
    """_pack_progress_cache, _files_cache and _finished_cache, by their own functions, each with its caps shrunk to one:
    a look of B's never finds A's, and never pushes A's out. Counted in file-list reads."""
    asked: Counter[str] = Counter()

    class Qbit:
        async def files(self, info_hash: str) -> list[dict[str, Any]]:  # QbitClient.files's signature
            asked[info_hash] += 1
            return [{"name": "Pack/E01.mkv", "progress": 1.0}, {"name": "Pack/E02.mkv", "progress": 0.5}]

    state = SimpleNamespace(qbit=Qbit(), settings=SimpleNamespace(qbit_save_path="/downloads"))

    def pack(digest: str) -> dict[str, Any]:
        return {"hash": digest, "progress": 0.5, "state": "downloading", "save_path": "/downloads",
                "content_path": "/downloads/Pack", "name": "Pack"}

    looks = {
        "_finished_cache": lambda raw: watch._finished_in(state, raw, "/downloads"),
        "_files_cache": lambda raw: media._lists_file(state, raw, "Pack/E01.mkv", "/downloads"),
        "_pack_progress_cache": lambda raw: media._pack_progress(state, raw, "/downloads"),
    }
    for name, look in looks.items():
        def cost(who: str | None, digest: str, look: Any = look) -> int:
            before = sum(asked.values())
            as_account(who, look(pack(digest)))
            return sum(asked.values()) - before

        assert cost("sib", "a" * 40) == 1, name  # A
        assert cost("sib", "a" * 40) == 0, name  # A's own repeat
        assert cost("kid", "a" * 40) == 1, name  # B, right after A
        assert cost(None, "a" * 40) == 1, name  # the server's own work
        with monkeypatch.context() as caps:
            for cap in ("LOOKS_KEPT", "LOOKS_MEMBER"):
                caps.setattr(watch, cap, 1)
            caps.setattr(media, "FILES_KEPT", 1)
            cost("kid", "b" * 40)
            cost("kid", "c" * 40)
            cost(None, "d" * 40)
            assert cost("sib", "a" * 40) == 0, name  # B's looks never pushed A's out


def test_b_playback_info_never_says_arriving_from_a_s_looks(monkeypatch: pytest.MonkeyPatch) -> None:
    """state._download_looks: playback-info's ``arriving`` compared with any viewer's look 8-60 s before, so B's first
    playback-info of a download said True or False, not None, when A had just been playing it."""
    clock = [1000.0]
    monkeypatch.setattr(media.time, "monotonic", lambda: clock[0])
    state = SimpleNamespace()
    pf = SimpleNamespace(info_hash="a" * 40)

    def arriving(who: str, landed: int) -> bool | None:
        context = contextvars.copy_context()
        context.run(ACCOUNT.set, who)
        pieces = [partial.HAVE] * landed + [0] * (10 - landed)
        return context.run(media._download_motion, state, pf, pieces, None)["arriving"]  # type: ignore[arg-type]

    assert arriving("sib", 2) is None  # A's first look
    clock[0] += 10
    assert arriving("kid", 3) is None  # B's first look, 10 s after A's: nothing of its own to compare with
    assert arriving("sib", 3) is True  # A's own looks, 10 s apart
    clock[0] += 10
    assert arriving("kid", 3) is False  # B's own look, 10 s before


# ------------------------------------------------------------------ 5. "Check again"


def test_b_check_again_is_never_refused_for_a_s_presses(make_client: Any, settings: Any, upstream: Any,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """state._lookup_limiter: "Check again" was capped at 4 a minute per title for everyone, so B's first press on a
    title was refused (the cached answer instead of a new lookup) after A's four. Counted in lookups started with
    refresh. A server-wide cap still bounds the household's presses, whoever pressed and for whatever title."""
    net = make_net(make_client, settings, upstream)
    _series(net, upstream)
    create(net.client, "kid")
    kid = member(net.client, "kid")
    state = net.client.app.state.cs
    refreshed: list[str | None] = []
    find = state.releases.find

    # Observe refresh accounting only. The real finder still validates every lookup option.
    async def counted(title: Title, season: int | None, episode: int | None, *, refresh: bool = False,
                      account: str | None = None, **options: Any) -> dict[str, Any]:
        if refresh:
            refreshed.append(account)
        return await find(title, season, episode, refresh=refresh, account=account, **options)

    monkeypatch.setattr(state.releases, "find", counted)

    def check_again(client: TestClient, episode: int = 5) -> bool:
        before = len(refreshed)
        found = client.get(f"/api/entertainment/releases/series/{SHOW}",
                           params={"season": 1, "episode": episode, "wait": 10, "refresh": "true"})
        assert found.status_code == 200, found.text
        return len(refreshed) > before

    assert all(check_again(net.client) for _ in range(routes.REFRESH_PER_TITLE))  # A's four
    assert not check_again(net.client)  # A's fifth: A's own cap
    assert check_again(kid)  # B's first, right after
    # The household's presses its own caps let through (A's fifth never reached it), whoever and whatever title.
    monkeypatch.setattr(routes, "REFRESH_PER_SERVER", routes.REFRESH_PER_TITLE + 1)
    assert not check_again(kid, 1)
    assert not check_again(net.client, 2)


def test_a_member_s_lookup_answer_carries_no_timing(make_client: Any, settings: Any, upstream: Any) -> None:
    """PT-91 (pentest cycle 27): a lookup's ``started_at`` and ``searched_at`` timed its namesake check, a catalog
    search Cinemeta's CDN answers from its cache when anyone asked that name in the last day (31-88 ms against
    257-1,184 ms cold). No client reads them; the administrator's answer keeps them."""
    net = make_net(make_client, settings, upstream)
    _series(net, upstream)
    create(net.client, "kid")
    kid = member(net.client, "kid")
    url, params = f"/api/entertainment/releases/series/{SHOW}", {"season": 1, "episode": 2, "wait": 10}
    mine = kid.get(url, params=params).json()
    assert mine["complete"] and not {"started_at", "searched_at"} & set(mine)
    assert {"started_at", "searched_at"} <= set(net.client.get(url, params=params).json())


# ------------------------------------------------------------------ 6. follows and ready-ahead opt-ins


def test_b_never_sees_or_changes_a_s_follows_or_ready_ahead(make_client: Any, settings: Any, upstream: Any) -> None:
    """user_follows and user_ready_ahead: per-account rows. B's lists, the title's follow state and B's own setting
    are the same whether or not A follows that show or turned ready-ahead on, and B's changes leave A's rows."""
    net = make_net(make_client, settings, upstream)
    _series(net, upstream)
    create(net.client, "kid")
    kid = member(net.client, "kid")

    def seen(client: TestClient) -> tuple[Any, ...]:
        return (client.get("/api/follows").json(), client.get(f"/api/follows/{SHOW}").json(),
                client.get("/api/follows/new").json(), client.get("/api/ready-ahead").json(),
                client.get("/api/follows/new?group=show").json())  # day 32: Home's one-card-per-show answer

    before = seen(kid)
    assert net.client.put(f"/api/follows/{SHOW}", json={"quality": "720", "attest_rights": True}).status_code == 200
    assert net.client.put("/api/ready-ahead", json={"enabled": True, "attest_rights": True}).status_code == 200
    assert seen(kid) == before
    assert before[1] == {"following": False} and before[3]["enabled"] is False
    assert kid.put(f"/api/follows/{SHOW}", json={"quality": "2160", "attest_rights": True}).status_code == 200
    assert kid.delete(f"/api/follows/{SHOW}").status_code == 204
    assert kid.put("/api/ready-ahead", json={"enabled": False}).status_code == 200
    mine = net.client.get(f"/api/follows/{SHOW}").json()
    assert mine["following"] is True and mine["follow"]["quality"] == "720"
    assert net.client.get("/api/ready-ahead").json()["enabled"] is True
