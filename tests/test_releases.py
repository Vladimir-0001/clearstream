"""Title-aware release matching, quality grouping and watch readiness. No real indexers are contacted."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.releases import Match, Rejection, Target, _clean_name, compatibility, group, match_release

COE = Target("series", "tt8100006", "Crown of Embers", "2011–2019", "United States", season=1, episode=1)
BREAKING = Target("series", "tt0903747", "Breaking Bad", "2008–2013", "United States", season=1, episode=1)
OFFICE = Target("series", "tt0386676", "The Office", "2005–2013", "United States", ambiguous=True, season=1, episode=1)
INCEPTION = Target("movie", "tt1375666", "Inception", "2010", "United Kingdom, United States")


@pytest.mark.parametrize(
    ("target", "name", "imdb", "kind"),
    [
        (BREAKING, "Breaking Bad S01E01 720p BluRay x264-DEMAND", None, "episode"),
        (BREAKING, "Breaking.Bad.1x01.Pilot.HDTV.XviD-LOL.avi", None, "episode"),
        (BREAKING, "[TGx] Breaking Bad S01E01 1080p", None, "episode"),
        (BREAKING, "Breaking Bad S01E01E02 720p", None, "multi"),
        (BREAKING, "Breaking Bad Season 1 Complete 1080p", None, "season"),
        (BREAKING, "Breaking Bad S01-S05 1080p BluRay", None, "series"),
        (BREAKING, "Breaking Bad Complete Series 1080p", None, "series"),
        (COE, "Crown of Embers (2011) S01E01 (1080p BluRay x264 ENG) (ReelKeeper).mkv", "8100006", "episode"),
        (OFFICE, "The Office US S01E01 720p WEB", None, "episode"),
        (INCEPTION, "Inception 2010 1080p BluRay x264-SPARKS", None, "movie"),
        (INCEPTION, "Inception (2010) (1080p BluRay AAC 2 0 x264 ENG) (ReelKeeper).mp4", "1375666", "movie"),
        (INCEPTION, "Inception 1080p BluRay x264", "tt1375666", "movie"),
    ],
)
def test_verified_matches(target, name, imdb, kind):
    result = match_release(name, target, imdb_id=imdb)
    assert isinstance(result, Match), result
    assert result.kind == kind


@pytest.mark.parametrize(
    ("target", "name", "imdb", "category"),
    [
        # Observed live: Jackett returns these for "Breaking Bad S01E01" / "The Office" / "Stranger Things".
        (BREAKING, "The Bad Guys Breaking In S01E01 1080p WEB h264-DOLORES", None, "wrong_title"),
        (BREAKING, "MythBusters Jr S01E10 Breaking Bad Blow-Up 720p WEBRip x264-CAFFEiNE", None, "wrong_title"),
        (BREAKING, "Breaking Bad S01E02 720p", None, "wrong_episode"),
        (BREAKING, "Breaking Bad S02E01 720p", None, "wrong_episode"),
        (BREAKING, "Breaking Bad Season 2 1080p", None, "wrong_episode"),
        (BREAKING, "Breaking Bad 2018 S01E01", None, "wrong_title"),
        (BREAKING, "Breaking Bad S01E01 Sample", None, "junk"),
        (COE, "Crown of Embers S08E01 REPACK 720p WEB H264-MEMENTO", None, "wrong_episode"),
        (COE, "The Kingdom The Worlds Most Powerful Prince S01E01 Crown of Embers 1080p", None, "wrong_title"),
        (COE, "Crown of Embers S01E01 1080p", "tt1234567", "wrong_title"),
        (OFFICE, "The Office AU S01E01 1080p AMZN WEB-DL DDP5 1 H 264-FLUX", None, "wrong_title"),
        (OFFICE, "The Office Movers S01E01 Familia 1080p", None, "wrong_title"),
        (OFFICE, "Mr Bates vs The Post Office S01E01 1080p", None, "wrong_title"),
        (OFFICE, "The Office S01E01 720p WEB", None, "ambiguous"),
        (INCEPTION, "Inception 1080p BluRay", None, "ambiguous"),
        (INCEPTION, "Inception 1998 1080p", None, "wrong_title"),
        (INCEPTION, "Inception S01E01 1080p", None, "wrong_kind"),
        (INCEPTION, "Inception Behind The Scenes 2010", None, "wrong_title"),
    ],
)
def test_wrong_titles_and_episodes_are_rejected(target, name, imdb, category):
    result = match_release(name, target, imdb_id=imdb)
    assert isinstance(result, Rejection), result
    assert result.category == category


def test_local_files_match_without_release_year():
    local = Target("series", "tt0903747", "Breaking Bad", "2008–2013", "United States")
    found = match_release("Breaking Bad Season 1 S01E03", local, strict=False)
    assert isinstance(found, Match) and found.seasons == [1] and found.episodes == [3]
    assert isinstance(match_release("Inception", INCEPTION, strict=False), Match)


def test_quality_and_compatibility_are_parsed():
    mp4 = match_release("Inception (2010) (1080p BluRay AAC 2 0 x264 ENG) (ReelKeeper).mp4", INCEPTION)
    dts = match_release("Inception.2010.2160p.BluRay.HDR10.AV1.DTS.5.1-R&H.mkv", INCEPTION)
    french = match_release("Inception 2010 FRENCH 1080p WEB", INCEPTION)
    assert isinstance(mp4, Match) and isinstance(dts, Match) and isinstance(french, Match)
    assert mp4.quality.tier == "1080" and compatibility(mp4.quality)["level"] == "browser"
    assert dts.quality.tier == "2160" and compatibility(dts.quality)["level"] == "external"
    assert french.quality.languages == ["French"]
    multi_subs = match_release("Crown of Embers (2011) S01E01 (1080p BluRay ENG MULTI-SUBS)", COE)
    assert isinstance(multi_subs, Match) and not multi_subs.quality.multi_audio


# --------------------------------------------------------------------------- API flow


def _meta(identity, name, kind, year, popularity=5.0, videos=None):
    return {
        "meta": {
            "id": identity,
            "name": name,
            "type": kind,
            "year": year,
            "releaseInfo": year,
            "country": "United States",
            "popularity": popularity,
            "videos": videos or [],
        }
    }


def _feed(items):
    body = "".join(
        f"""<item><title>{title}</title><guid>{i}</guid><size>{size}</size>
        <enclosure url="http://index.example/dl/{i}?apikey=private"/>
        <jackettindexer id="x">EZTV</jackettindexer>
        <torznab:attr name="seeders" value="{seeds}"/>{f'<torznab:attr name="imdbid" value="{imdb}"/>' if imdb else ""}
        </item>"""
        for i, (title, size, seeds, imdb) in enumerate(items)
    )
    return f'<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>{body}</channel></rss>'


@pytest.fixture
def indexed(authed, upstream):
    requests = []
    feeds = {
        ("tvsearch", "1"): [
            ("Crown of Embers S01E01 1080p WEB H264-GRP", 3 * 2**30, 40, None),
            ("Crown.of.Embers.S01E01.1080p.BluRay.x265.DTS-OTHER", 4 * 2**30, 12, None),
            ("Crown of Embers S01E01 720p HDTV x264-GRP", 2**30, 9, None),
            ("Crown of Embers S01E02 1080p WEB H264-GRP", 3 * 2**30, 50, None),
            ("Crown of Embers S08E01 1080p WEB H264-GRP", 3 * 2**30, 99, None),
            ("The Kingdom S01E01 Crown of Embers 1080p", 2**30, 30, None),
            ("Crown of Embers S01 1080p BluRay x264-PACK", 50 * 2**30, 5, "tt8100006"),
            ("Crown of Embers S01E01 1080p", 2**30, 7, "tt9999999"),
        ],
        ("movie", ""): [],
    }

    def torznab(request):
        requests.append(request)
        params = request.url.params
        assert params["apikey"] == "private"
        if params["t"] == "tvsearch" and params.get("q") == "Breaking Bad":
            return httpx.Response(200, text=_feed([("The Bad Guys Breaking In S01E01 1080p WEB", 2**30, 3, None)]))
        return httpx.Response(200, text=_feed(feeds.get((params["t"], params.get("season", "")), [])))

    upstream.routes["index.example/api"] = torznab
    eps = [{"season": 1, "episode": e, "title": f"Episode {e}"} for e in (1, 2)]
    upstream.routes["v3-cinemeta.strem.io/meta/series/tt8100006.json"] = lambda r: httpx.Response(
        200, json=_meta("tt8100006", "Crown of Embers", "series", "2011–2019", videos=eps)
    )
    upstream.routes["v3-cinemeta.strem.io/meta/series/tt0903747.json"] = lambda r: httpx.Response(
        200, json=_meta("tt0903747", "Breaking Bad", "series", "2008–2013", videos=eps)
    )
    body = {"id": "catalog_jackett", "name": "Jackett", "url": "http://index.example/api", "api_key": "private"}
    assert authed.put("/api/catalogs", json=body).status_code == 204
    return requests


def test_episode_releases_are_verified_and_grouped(authed, indexed, fake_qbit):
    response = authed.get("/api/entertainment/releases/series/tt8100006", params={"season": 1, "episode": 1})
    assert response.status_code == 200, response.text
    data = response.json()
    assert "private" not in response.text
    labels = [c["label"] for c in data["choices"]]
    assert labels == ["Full HD 1080p", "HD 720p"]
    full_hd = data["choices"][0]
    assert full_hd["recommended"] is True
    assert full_hd["release"]["title"] == "Crown of Embers S01E01 1080p WEB H264-GRP"
    assert full_hd["release"]["size_bytes"] == 3 * 2**30  # Jackett's <size> element
    assert full_hd["release"]["torrent_url"].startswith("catalog:")
    assert [a["title"] for a in full_hd["alternates"]] == ["Crown.of.Embers.S01E01.1080p.BluRay.x265.DTS-OTHER"]
    assert full_hd["alternates"][0]["compat"]["level"] == "external"
    titles = {c["release"]["title"] for c in data["choices"]} | {
        a["title"] for c in data["choices"] for a in c["alternates"]
    }
    assert not any("S01E02" in t or "S08E01" in t or "Kingdom" in t for t in titles)
    assert [p["release"]["kind"] for p in data["packs"]] == ["season"]
    # The Kingdom, the mismatched IMDb id, and an unrelated Internet Archive result (enabled in tests).
    assert data["excluded"]["wrong_title"] == 3
    assert data["excluded"]["wrong_episode"] == 2
    tv = [r.url.params for r in indexed if r.url.params.get("ep") == "1"]
    assert tv and tv[0]["q"] == "Crown of Embers" and tv[0]["season"] == "1"
    # Cached: a second look doesn't hit the indexer again.
    count = len(indexed)
    authed.get("/api/entertainment/releases/series/tt8100006", params={"season": 1, "episode": 1})
    assert len(indexed) == count
    # The download path is unchanged and still requires explicit attestation.
    token = full_hd["release"]["torrent_url"]
    refused = authed.post("/api/torrents/from-result", json={"provider": "catalog_jackett", "torrent_url": token})
    assert refused.status_code == 422
    assert fake_qbit.added == []


def test_no_confident_match_is_reported_honestly(authed, indexed, fake_qbit):
    data = authed.get("/api/entertainment/releases/series/tt0903747", params={"season": 1, "episode": 1}).json()
    assert data["choices"] == [] and data["packs"] == []
    assert set(data["excluded"]) == {"wrong_title"}
    assert any(e["title"].startswith("The Bad Guys Breaking In") for e in data["examples"]["wrong_title"])
    assert authed.get("/api/entertainment/releases/series/tt0903747").status_code == 200
    assert authed.get("/api/entertainment/releases/series/tt0903747?episode=1").status_code == 422
    assert fake_qbit.added == []


def test_availability_offers_watch_only_for_real_files(authed, indexed, fake_qbit, media_root):
    folder = media_root / "Crown.of.Embers.S01.1080p"
    folder.mkdir()
    (folder / "Crown.of.Embers.S01E02.1080p.mp4").write_bytes(b"\x00" * 2048)
    (media_root / "Mr Bates vs The Post Office S01E01.mp4").write_bytes(b"\x00" * 2048)
    fake_qbit.torrents = {
        "a" * 40: {
            "hash": "a" * 40,
            "name": "Crown of Embers S01E01 1080p WEB H264-GRP",
            "state": "downloading",
            "progress": 0.42,
            "eta": 600,
            "dlspeed": 1024,
            "num_seeds": 9,
            "size": 3 * 2**30,
        },
        "b" * 40: {
            "hash": "b" * 40,
            "name": "Crown.of.Embers.S01.1080p",
            "state": "stalledUP",
            "progress": 1.0,
            "content_path": "/downloads/Crown.of.Embers.S01.1080p",
            "size": 4096,
        },
        "c" * 40: {"hash": "c" * 40, "name": "Breaking Bad S01E01", "state": "downloading", "progress": 0.1},
    }
    authed.app.state.cs.indexer.scan()
    data = authed.get("/api/entertainment/availability/series/tt8100006").json()
    local = [(m["season"], m["episodes"], m["media"]["rel_path"]) for m in data["local"]]
    assert local == [(1, [2], "Crown.of.Embers.S01.1080p/Crown.of.Embers.S01E02.1080p.mp4")]
    phases = {d["hash"][0]: (d["phase"], d["episodes"], d["seasons"]) for d in data["downloads"]}
    assert phases == {"a": ("downloading", [1], [1]), "b": ("ready", [], [1])}
    assert data["downloads"][0]["eta"] == 600
    tracked = authed.get("/api/entertainment/availability/series/tt0903747", params={"hashes": "c" * 40}).json()
    assert [d["hash"] for d in tracked["downloads"]] == ["c" * 40]
    assert authed.get("/api/entertainment/availability/series/tt0903747", params={"hashes": "zz"}).status_code == 422
    assert fake_qbit.added == []


def test_downloads_are_checked_for_play_now_at_once(authed, indexed, fake_qbit, monkeypatch):
    """Each unfinished download asks qBittorrent for its files and pieces; they were asked one at a time."""
    from app import partial

    fake_qbit.torrents = {
        h * 40: {"hash": h * 40, "name": f"Crown of Embers S01E0{n} 1080p WEB H264-GRP", "state": "downloading",
                 "progress": 0.2}
        for n, h in ((1, "a"), (2, "b"), (3, "c"))
    }
    running, peak = 0, 0

    async def option(_state, torrent, _username, *, film=True, focus=False):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.2)
        running -= 1
        return {"media": {"size": 1}, "ready": True, "fraction": 0.5, "for": torrent["hash"]}

    monkeypatch.setattr(partial, "stream_option", option)
    data = authed.get("/api/entertainment/availability/series/tt8100006").json()
    assert peak == 3
    assert {d["hash"]: d["stream"]["for"] for d in data["downloads"]} == {h * 40: h * 40 for h in "abc"}


def test_library_answer_never_waits_on_the_download_client(authed, indexed, fake_qbit, media_root):
    """The title sheet asks the library first; a stuck qBittorrent can't hold that answer up."""
    done, partial = media_root / "Crown.of.Embers.S01.1080p", media_root / "Crown.of.Embers.S01E03.1080p.mp4"
    done.mkdir()
    (done / "Crown.of.Embers.S01E02.1080p.mp4").write_bytes(b"\x00" * 2048)
    partial.write_bytes(b"\x00" * 2048)  # preallocated by a download still in progress
    fake_qbit.torrents = {
        "d" * 40: {"hash": "d" * 40, "name": partial.name, "state": "downloading", "progress": 0.3,
                   "content_path": f"/downloads/{partial.name}"},
    }
    authed.app.state.cs.indexer.scan()
    url = "/api/entertainment/availability/series/tt8100006"
    quick = authed.get(url, params={"library": "true"}).json()
    assert quick["partial"] is True and quick["downloads"] == [] and "episodes" not in quick
    assert [m["episodes"] for m in quick["local"]] == [[2]]  # the unfinished file is left out
    assert "summary" in authed.get(url).json()  # the full answer still carries the episode inventory

    async def stuck(*_args, **_kwargs):
        await asyncio.sleep(30)

    authed.app.state.cs.qbit.torrents = stuck
    started = time.monotonic()
    quick = authed.get(url, params={"library": "true"}).json()
    assert time.monotonic() - started < 5 and quick["partial"] is True
    assert [2] in [m["episodes"] for m in quick["local"]]


def test_status_reports_failing_sources(authed):
    from types import SimpleNamespace

    finder = authed.app.state.cs.releases
    assert authed.get("/api/system/status").json()["sources"] == {"checked": 0, "failing": []}
    now = time.time()
    lookup = lambda at, *queries: SimpleNamespace(started=at, finished=at, queries=[dict(q) for q in queries])  # noqa: E731
    finder._cache.update({
        "old": lookup(0, {"provider": "Internet Archive", "error": "down"}),  # long ago: not counted
        "a": lookup(now - 60, {"provider": "Internet Archive", "error": None}, {"provider": "Official Linux distributions", "error": None}),
        "b": lookup(now - 5, {"provider": "Official Linux distributions", "error": "timed out"}),  # its latest lookup failed
        "c": lookup(now, {"provider": "Bitmagnet", "error": "timed out"}),  # not a source: an indexer behind one
    })
    names = {p.name for p in authed.app.state.cs.registry.providers.values()}
    assert {"Internet Archive", "Official Linux distributions"} <= names, names
    assert authed.get("/api/system/status").json()["sources"] == {"checked": 2, "failing": ["Official Linux distributions"]}
    finder._cache["d"] = lookup(now, {"provider": "Official Linux distributions", "error": None})  # and it recovered
    assert authed.get("/api/system/status").json()["sources"] == {"checked": 2, "failing": []}


def test_header_and_connections_read_one_health_model(authed):
    """Live audit 2026-11-17: the header said "Bitmagnet not answering" while Connections said "Working · 11 min ago".
    Bitmagnet was one indexer behind the connected aggregate; title lookups query each indexer, and only the
    header saw those outcomes. Now both read the source's health(): one failing indexer is named in Connections and
    is no outage; every indexer failing is."""
    from app.providers.catalog import CatalogProvider, SubIndexer

    assert authed.put("/api/catalogs", json={"id": "catalog_index", "name": "Rackett",
                                             "url": "http://index.example/api/v2.0/indexers/all/results/torznab"}).status_code == 204
    provider = authed.app.state.cs.registry.providers["catalog_index"]
    assert isinstance(provider, CatalogProvider)
    provider._indexers = (time.time() + 900, [SubIndexer("bitmagnet", "Bitmagnet"), SubIndexer("yts", "YTS")])

    def views():
        connections = next(c for c in authed.get("/api/catalogs").json() if c["id"] == "catalog_index")["health"]
        return connections, authed.get("/api/system/status").json()["sources"]

    now = time.time()
    provider.record("", "ok", None, now - 660)  # a manual search 11 minutes ago worked
    provider.record("yts", "ok", None, now - 30)
    for ago in (25, 22, 20):  # an outage takes three bad outcomes in a row (round-2 audit: one slow search flapped)
        provider.record("bitmagnet", "failed", "HTTP 500", now - ago)
    connections, header = views()
    assert (connections["ok"], connections["status"], connections["failing"]) == (True, "ok", ["Bitmagnet"])
    assert header == {"checked": 1, "failing": []}  # one indexer down is not "Rackett isn't answering"

    provider.record("yts", "failed", "HTTP 502", now - 15)  # one failure: "failing", still no outage
    connections, header = views()
    assert (connections["ok"], header["failing"]) == (True, [])
    for ago in (12, 10):
        provider.record("yts", "failed", "HTTP 502", now - ago)  # now every indexer is down
    connections, header = views()
    assert (connections["ok"], connections["status"], connections["error"]) == (False, "down", "HTTP 502")
    assert header == {"checked": 1, "failing": ["Rackett"]}  # both say the same source is down

    provider.record("", "ok", None, now)  # the source answered again
    provider.record("yts", "ok", None, now)
    connections, header = views()
    assert connections["ok"] is True and header == {"checked": 1, "failing": []}


def test_slow_answers_are_slow_not_down():
    """A timeout, or an answer that still came back late, is "slow"; only a streak or a majority is an outage."""
    from app.providers.catalog import CatalogConfig, CatalogProvider

    provider = CatalogProvider(httpx.AsyncClient(), CatalogConfig(id="catalog_x", name="X", url="http://i.example/api"))
    health = provider.health()
    assert (health["status"], health["ok"], health["checked_at"]) == ("unknown", None, None)
    assert health["started_at"] > 0  # "Not checked since restart"
    now = time.time()
    provider.record("", "slow", None, now - 30)  # answered with results, late
    assert (provider.health()["status"], provider.health()["ok"]) == ("slow", True)
    provider.record("", "slow", "Took too long to answer. Check again later.", now - 20)  # timed out
    assert (provider.health()["status"], provider.health()["ok"]) == ("slow", True)
    provider.record("", "ok", None, now - 15)
    assert provider.health()["status"] == "ok"
    for ago in (10, 5, 1):
        provider.record("", "failed", "HTTP 500", now - ago)
    assert (provider.health()["status"], provider.health()["ok"]) == ("down", False)
    # More than half bad in the window is an outage even without a streak.
    flaky = CatalogProvider(httpx.AsyncClient(), CatalogConfig(id="catalog_y", name="Y", url="http://i.example/api"))
    for ago, kind in ((50, "failed"), (40, "ok"), (30, "failed"), (20, "failed"), (10, "ok")):
        flaky.record("", kind, None if kind == "ok" else "HTTP 500", now - ago)
    assert flaky.health()["status"] == "down"


def _indexers_xml(*indexers):
    body = ""
    for identity, name, movie, cats in indexers:
        categories = "".join(f'<category id="{c}"/>' for c in cats)
        body += (
            f'<indexer id="{identity}" configured="true"><title>{name}</title><caps><searching>'
            f'<movie-search available="yes" supportedParams="{movie}"/>'
            '<tv-search available="yes" supportedParams="q,season,ep"/><search available="yes" supportedParams="q"/>'
            f"</searching><categories>{categories}</categories></caps></indexer>"
        )
    return f"<indexers>{body}</indexers>"


@pytest.fixture
def aggregate(authed, upstream):
    """A Jackett/Rackett-style aggregate with a fast indexer, a slow one, and an anime-only one."""
    import threading

    calls, gate = [], threading.Event()
    slow_release = ("Crown of Embers S01E01 2160p WEB H265-SLOW", 8 * 2**30, 70, None)
    fast_release = ("Crown of Embers S01E01 1080p WEB H264-FAST", 3 * 2**30, 40, None)

    def torznab(request):
        params = request.url.params
        path = request.url.path
        calls.append((path.split("/")[4], dict(params)))
        if params["t"] == "indexers":
            return httpx.Response(
                200,
                text=_indexers_xml(
                    ("fast", "Fast", "q", [2000, 5000]),
                    ("slow", "Slow", "q,imdbid", [2000, 5000]),
                    ("anime", "Anime", "q", [5070]),
                ),
            )
        if "/indexers/slow/" in path:
            # Coroutine handlers are awaited by the mock transport, so this stalls only the slow indexer.
            async def stall():
                for _ in range(100):
                    if gate.is_set():
                        break
                    await asyncio.sleep(0.05)
                return httpx.Response(200, text=_feed([slow_release]))

            return stall()
        if "/indexers/fast/" in path and params["t"] == "tvsearch" and params.get("ep") == "1":
            return httpx.Response(200, text=_feed([fast_release]))
        return httpx.Response(200, text=_feed([]))

    upstream.routes["index.example/api/v2.0/indexers/all/results/torznab/api"] = torznab
    for name in ("fast", "slow", "anime"):
        upstream.routes[f"index.example/api/v2.0/indexers/{name}/results/torznab/api"] = torznab
    eps = [{"season": 1, "episode": 1, "title": "Winter Is Coming"}]
    upstream.routes["v3-cinemeta.strem.io/meta/series/tt8100006.json"] = lambda r: httpx.Response(
        200, json=_meta("tt8100006", "Crown of Embers", "series", "2011–2019", videos=eps)
    )
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1375666.json"] = lambda r: httpx.Response(
        200, json=_meta("tt1375666", "Inception", "movie", "2010")
    )
    body = {
        "id": "catalog_agg",
        "name": "Rackett",
        "url": "http://index.example/api/v2.0/indexers/all/results/torznab/api",
        "api_key": "private",
    }
    assert authed.put("/api/catalogs", json=body).status_code == 204
    return calls, gate


def test_fast_sources_show_before_slow_ones_finish(authed, aggregate):
    calls, gate = aggregate
    url = "/api/entertainment/releases/series/tt8100006"
    first = authed.get(url, params={"season": 1, "episode": 1, "wait": 1}).json()
    assert first["complete"] is False and first["pending"] == ["Slow"]
    assert [c["release"]["title"] for c in first["choices"]] == ["Crown of Embers S01E01 1080p WEB H264-FAST"]
    assert any(q["provider"] == "Fast" and q["results"] == 1 for q in first["queries"])
    # The anime-only indexer is never asked about a live-action show; each indexer gets its own request.
    assert not any(ix == "anime" for ix, _ in calls)
    assert not any(ix == "all" and p["t"] != "indexers" for ix, p in calls)
    gate.set()
    final = authed.get(url, params={"season": 1, "episode": 1, "wait": 5}).json()
    assert final["complete"] is True and final["pending"] == []
    assert {c["label"] for c in final["choices"]} == {"4K Ultra HD", "Full HD 1080p"}
    # Episode query first, then the season pack query, per indexer.
    fast = [p for ix, p in calls if ix == "fast"]
    assert fast[0].get("ep") == "1" and fast[1].get("ep") is None and fast[1]["season"] == "1"
    assert all(p["cat"] == "5000" for ix, p in calls if ix != "all")


def test_movie_queries_use_imdb_only_where_supported(authed, aggregate):
    calls, gate = aggregate
    gate.set()
    data = authed.get("/api/entertainment/releases/movie/tt1375666").json()
    assert data["complete"] is True
    by_indexer: dict[str, dict[str, str]] = {}
    for ix, p in calls:
        if ix != "all":
            by_indexer.setdefault(ix, p)  # first query per indexer
    assert by_indexer["slow"]["imdbid"] == "tt1375666" and "q" not in by_indexer["slow"]
    assert by_indexer["fast"]["q"] == "Inception 2010" and "imdbid" not in by_indexer["fast"]
    assert "anime" not in by_indexer and all(p["cat"] == "2000" for p in by_indexer.values())
    # "Inception 2010" found nothing there, and no notable film shares the name: one retry without the year.
    assert [p["q"] for ix, p in calls if ix == "fast"] == ["Inception 2010", "Inception"]


def test_last_known_results_stand_in_while_a_source_is_slow(authed, aggregate):
    calls, gate = aggregate
    gate.set()
    url = "/api/entertainment/releases/series/tt8100006"
    complete = authed.get(url, params={"season": 1, "episode": 1}).json()
    assert complete["complete"] and len(complete["choices"]) == 2
    gate.clear()
    again = authed.get(url, params={"season": 1, "episode": 1, "refresh": "true", "wait": 1}).json()
    assert again["complete"] is False and again["pending"] == ["Slow"]
    assert again["stale_sources"] == ["Slow"]
    assert {c["release"]["title"] for c in again["choices"]} == {c["release"]["title"] for c in complete["choices"]}
    gate.set()
    assert authed.get(url, params={"season": 1, "episode": 1, "wait": 5}).json()["complete"] is True


def _rel(name: str, tier: str, gb: float, seeders: int | None, languages: tuple[str, ...] = ()) -> dict:
    return {"title": name, "tier": tier, "size_bytes": int(gb * 2**30), "seeders": seeders,
            "languages": list(languages), "english": not languages}


def _recommended(choices: list[dict]) -> str:
    return next(c["release"]["title"] for c in choices if c.get("recommended"))


def test_recommends_the_smallest_well_shared_1080p_in_the_films_own_language() -> None:
    # The live Zor-kan-zor! (1986) results: the old score picked the 11 GB, 3-seeder release
    # because the well-shared one is tagged Russian (the film's language).
    releases = [
        _rel("Zor kan zor 1080p BluRay DTS", "1080", 11, 3),
        _rel("Zor kan zor 1080p H264 Ac3 Rus Ita", "1080", 2.5, 11, ("Russian", "Italian")),
        _rel("Zor kan zor 1080p x265 10bit", "1080", 10, 30),
        _rel("Zor kan zor 720p BluRay DTS", "720", 6.2, 3),
    ]
    choices = group(releases, country="Soviet Union")
    assert _recommended(choices) == "Zor kan zor 1080p H264 Ac3 Rus Ita"
    # Without the film's language that release is not understood; the smallest well-shared English one wins.
    assert _recommended(group(releases, country="United States")) == "Zor kan zor 1080p x265 10bit"


def test_recommendation_steps() -> None:
    # Only poorly shared files: still recommend the best of them rather than nothing.
    assert _recommended(group([_rel("a 1080p", "1080", 4, 2), _rel("b 720p", "720", 1, 2)])) == "a 1080p"
    # 5+ seeders beat resolution: a well-shared 720p over a 1080p almost nobody shares.
    assert _recommended(group([_rel("a 1080p", "1080", 4, 2), _rel("b 720p", "720", 1, 9)])) == "b 720p"
    # 4K only when nothing else is left; cams and unshared files never.
    assert _recommended(group([_rel("a 2160p", "2160", 40, 50), _rel("b 1080p", "1080", 8, 6)])) == "b 1080p"
    assert _recommended(group([_rel("a 2160p", "2160", 40, 50), _rel("cam", "cam", 1, 900)])) == "a 2160p"
    assert not any(c.get("recommended") for c in group([_rel("x", "1080", 2, 0), _rel("cam", "cam", 1, 900)]))
    # A foreign dub of an English film is never recommended.
    assert not any(c.get("recommended") for c in group([_rel("dub", "1080", 2, 40, ("French",))], country="USA"))


def test_alternate_title_in_brackets_before_the_year_still_matches() -> None:
    lantern = Target(kind="movie", imdb_id="tt8100014", title="Lantern", year="1977")
    assert isinstance(match_release("Lantern [Torou] 1977 720p BRRip x264 AAC-BeLLBoY", lantern), Match)
    assert isinstance(match_release("Lantern (Torou) (1977) 1080p BluRay", lantern), Match)
    # A language tag in the same place is kept, so the audio language can still be read from it.
    assert _clean_name("Lantern [RUS] 1977 720p")[0] == "Lantern [RUS] 1977 720p"
    assert not isinstance(match_release("Lantern of Wax 1977 720p", lantern), Match)


def test_words_after_the_year_are_tags_not_title() -> None:
    souls = Target(kind="movie", imdb_id="tt0055830", title="Carnival of Souls", year="1962")
    assert isinstance(match_release("Carnival.of.Souls.1962.(Horror).1080p.BRRip.x264-Vintage", souls), Match)
    assert not isinstance(match_release("Carnival of Souls Revisited 1962 1080p", souls), Match)


def test_unique_film_title_tolerates_a_catalog_year_mistake() -> None:
    # Cinemeta lists Skälvan (1922) under its 1929 re-release.
    skalvan = Target(kind="movie", imdb_id="tt8100012", title="Skälvan", year="1929")
    verdict = match_release("Skalvan.1922.1080p.BluRay.x264-GROUP", skalvan)
    assert isinstance(verdict, Match) and verdict.confidence == "title"
    assert "1922 differs" in verdict.reason
    # With a notable namesake the year still decides (remakes, same-name films).
    suspiria = Target(kind="movie", imdb_id="tt0076786", title="Suspiria", year="1977", ambiguous=True)
    assert not isinstance(match_release("Suspiria.2018.1080p.WEB", suspiria), Match)
    # Far-off years stay rejected even for a unique name.
    assert not isinstance(match_release("Skalvan 1950 1080p", skalvan), Match)


def test_a_year_less_namesake_stub_does_not_make_a_title_ambiguous() -> None:
    import asyncio

    from app.entertainment import Title
    from app.watch import ReleaseFinder

    class Catalog:
        async def browse(self, kind, query, genre, skip, sort="default", disambiguate=False, respell=True,
                         account=None):  # EntertainmentCatalog.browse's signature
            return {"items": [{"id": "tt8100012", "title": "Skälvan", "year": "1929"},
                              {"id": "tt8100013", "title": "Skälvan", "year": ""}]}

        async def detail(self, kind, identity, account=None):
            raise AssertionError("a stub without a year needs no lookup")

    finder = ReleaseFinder.__new__(ReleaseFinder)
    finder.catalog = Catalog()
    skalvan = Title(id="tt8100012", kind="movie", title="Skälvan", year="1929", popularity=0.12)
    assert asyncio.run(finder._ambiguous(skalvan)) is False


DOA = Target("movie", "tt0041307", "D.O.A.", "1949", "United States")


def test_remake_tagged_with_the_originals_id_is_flagged_for_play():
    # Seen live: an indexer reported the 1988 remake under the 1949 film's IMDb ID.
    remake = match_release("D O A 1988 720p BRRip x264 vice", DOA, imdb_id="tt0041307")
    assert isinstance(remake, Match) and remake.year_differs
    original = match_release("D.O.A. 1949 1080p BluRay x264", DOA, imdb_id="tt0041307")
    assert isinstance(original, Match) and not original.year_differs
    assert not match_release("Inception 2010 1080p BluRay x264-SPARKS", INCEPTION).year_differs
