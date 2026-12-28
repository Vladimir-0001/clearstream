"""Local index first (docs/LOCAL-INDEX.md): Bitmagnet's own Torznab answers release lookups, plans and typed searches
before the public sources, which only top it up; its mirror inside the aggregate is never asked twice; an outage
or a slow answer falls back to the public sources; adult results and torrent internals stay out of member copy."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from tests.conftest import login
from tests.test_releases import _indexers_xml, _meta

LOCAL = "bitmagnet/torznab/api"
AGGREGATE = "index.example/api/v2.0/indexers/{}/results/torznab/api"
RICH = [
    ("Inception.2010.1080p.BluRay.x264-GRP", 40, "2000"),
    ("Inception.2010.720p.BluRay.x264-GRP", 20, "2000"),
    ("Inception.2010.2160p.UHD.BluRay.x265-GRP", 15, "2000"),
    ("Inception 2010 XXX Parody 1080p", 90, "6000"),  # adult: never offered, whatever it matches
]
THIN = [RICH[0]]
PUBLIC = ("Inception.2010.1080p.WEB-DL.DDP5.1.H264-PUB", 30, "2000")
MIRROR = ("Inception.2010.1080p.BluRay.x264-MIRROR", 12, "2000")


def _feed(items: list[tuple[str, int, str]], imdb: str = "1375666") -> str:
    body = ""
    for title, seeders, category in items:
        digest = (format(abs(hash(title)) % 16**40, "040x"))[:40]
        body += (
            f"<item><title>{title}</title><guid>{digest}</guid><size>{2 * 2**30}</size>"
            f'<enclosure url="magnet:?xt=urn:btih:{digest}" type="application/x-bittorrent;x-scheme-handler/magnet"/>'
            f'<torznab:attr name="category" value="{category}"/><torznab:attr name="seeders" value="{seeders}"/>'
            f'<torznab:attr name="infohash" value="{digest}"/><torznab:attr name="imdb" value="{imdb}"/></item>'
        )
    return f'<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>{body}</channel></rss>'


@dataclass
class Net:
    client: Any
    local: list[tuple[str, int, str]] = field(default_factory=lambda: list(RICH))
    local_mode: str = "ok"  # "ok" | "down" | "slow"
    local_delay: float = 1.5
    public_delay: float = 0.0
    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def asked(self, who: str) -> list[dict[str, str]]:
        return [p for w, p in self.calls if w == who and p.get("t") != "indexers"]


def make_net(make_client, settings, upstream) -> Net:
    """A signed-in client with the local index and an aggregate (a public indexer plus its Bitmagnet mirror)."""
    s = settings.model_copy(
        update={"local_index_url": "http://bitmagnet:3333/torznab/api", "local_index_budget_seconds": 0.5}
    )
    client = make_client(s)
    login(client)
    n = Net(client)

    def local(request: httpx.Request) -> Any:
        params = dict(request.url.params)
        n.calls.append(("local", params))
        if n.local_mode == "down":
            raise httpx.ConnectError("refused", request=request)
        items = [i for i in n.local if params.get("season") is None or f"S{int(params['season']):02d}" in i[0]]
        if params.get("offset", "0") != "0":
            items = []

        async def later() -> httpx.Response:
            await asyncio.sleep(n.local_delay)
            return httpx.Response(200, text=_feed(items, imdb))

        imdb = params.get("imdbid", "tt1375666")[2:]
        return later() if n.local_mode == "slow" else httpx.Response(200, text=_feed(items, imdb))

    def aggregate(request: httpx.Request) -> Any:
        params = dict(request.url.params)
        who = request.url.path.split("/")[4]
        n.calls.append((who, params))
        if params["t"] == "indexers":
            return httpx.Response(
                200, text=_indexers_xml(("pub", "Public", "q,imdbid", [2000, 5000]), ("bm", "Bitmagnet", "q", []))
            )
        items = [PUBLIC] if who == "pub" else [MIRROR]

        async def later() -> httpx.Response:
            await asyncio.sleep(n.public_delay)
            return httpx.Response(200, text=_feed(items))

        return later() if n.public_delay and who == "pub" else httpx.Response(200, text=_feed(items))

    upstream.routes[LOCAL] = local
    for who in ("all", "pub", "bm"):
        upstream.routes[AGGREGATE.format(who)] = aggregate
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1375666.json"] = lambda r: httpx.Response(
        200, json=_meta("tt1375666", "Inception", "movie", "2010")
    )
    body = {"id": "catalog_agg", "name": "Rackett", "url": "http://" + AGGREGATE.format("all"), "api_key": "private"}
    assert client.put("/api/catalogs", json=body).status_code == 204
    return n


@pytest.fixture
def net(make_client, settings, upstream):
    return make_net(make_client, settings, upstream)


URL = "/api/entertainment/releases/movie/tt1375666"


def _titles(data: dict[str, Any]) -> set[str]:
    return {r["title"] for c in [*data["choices"], *data["packs"]] for r in [c["release"], *c["alternates"]]}


def test_a_good_local_answer_comes_first_and_public_sources_wait_for_more_versions(net):
    data = net.client.get(URL, params={"wait": 5}).json()
    assert data["complete"] is True and data["local"] == "answered" and data["more"] == "available"
    assert _titles(data) == {t for t, _, cat in RICH if cat != "6000"}  # the adult listing is gone
    assert data["confident"] is True  # IMDb id confirmed, 40 sharing: Get & play may go on one confirm
    assert net.asked("pub") == [] and net.asked("bm") == []  # the public sources never held up the answer
    assert net.asked("local")[0] == {"t": "movie", "imdbid": "tt1375666", "cat": "2000", "limit": "100",
                                     "apikey": ""}
    # "More versions": the public sources now, still never the local index's own mirror.
    more = net.client.get(URL, params={"wait": 5, "more": "true"}).json()
    assert more["complete"] is True and more["more"] is None
    assert PUBLIC[0] in _titles(more) and MIRROR[0] not in _titles(more)
    assert len(net.asked("pub")) >= 1 and net.asked("bm") == []
    assert len(net.asked("local")) == 1  # the top-up kept the local answer instead of asking again


def test_a_thin_local_answer_is_topped_up_in_the_background_without_asking_the_index_twice(net):
    net.local, net.public_delay = list(THIN), 1.5
    first = net.client.get(URL, params={"wait": 1}).json()
    assert _titles(first) == {THIN[0][0]}  # usable at once
    assert first["complete"] is False and first["more"] == "searching"
    final = net.client.get(URL, params={"wait": 5}).json()
    assert final["complete"] is True and _titles(final) == {THIN[0][0], PUBLIC[0]}
    assert net.asked("bm") == []  # Rackett's Bitmagnet is the same index: skipped while the local one answers


def test_local_index_down_falls_back_to_the_public_sources_and_its_mirror(net):
    net.local_mode = "down"
    data = net.client.get(URL).json()
    assert data["complete"] is True and data["local"] == "failed"
    assert _titles(data) == {PUBLIC[0], MIRROR[0]}  # today's path, the mirror included
    assert data["errors"] == []  # the fallback stood in: no "some sources didn't answer" for members
    assert any(q["provider"] == "Local index" and q["error"] for q in data["queries"])  # the admin still sees it
    for _ in range(2):
        net.client.get(URL, params={"refresh": "true"})
    local = net.client.get("/api/catalogs").json()[0]
    assert local["local"] is True and local["health"]["status"] == "down"
    # Down: not waited on at all; the public sources start at once.
    net.public_delay = 0.0
    started = time.monotonic()
    again = net.client.get(URL, params={"refresh": "true", "wait": 5}).json()
    assert again["complete"] and time.monotonic() - started < 2
    assert "Local index" not in net.client.get("/api/system/status").json().get("sources_failing", [])


def test_a_slow_local_index_does_not_hold_up_the_first_answer(net):
    net.local_mode, net.local_delay = "slow", 3.0
    started = time.monotonic()
    first = net.client.get(URL, params={"wait": 1.2}).json()
    assert time.monotonic() - started < 2.5  # not the 3 s local answer (margin for a loaded test machine)
    assert PUBLIC[0] in _titles(first) and first["more"] == "searching"  # fell back after the 0.5 s budget
    final = net.client.get(URL, params={"wait": 5}).json()
    assert final["complete"] is True and {t for t, _, c in RICH if c != "6000"} <= _titles(final)  # still landed
    assert net.asked("bm") == []  # slow is not failed: its mirror is not asked
    assert net.client.get("/api/catalogs").json()[0]["health"]["status"] == "slow"


def test_prefetch_asks_only_the_local_index_and_the_real_lookup_tops_it_up(net):
    net.local = list(THIN)
    data = net.client.get(URL, params={"wait": 5, "prefetch": "true"}).json()
    assert data["complete"] is True and data["more"] == "available" and net.asked("pub") == []
    real = net.client.get(URL, params={"wait": 5}).json()
    assert real["complete"] is True and PUBLIC[0] in _titles(real)
    assert len(net.asked("local")) == 1 and net.asked("bm") == []


def test_prefetch_of_a_good_local_answer_is_the_answer(net):
    net.client.get(URL, params={"wait": 5, "prefetch": "true"})
    real = net.client.get(URL, params={"wait": 5}).json()
    assert real["complete"] and real["more"] == "available" and net.asked("pub") == []


def test_member_labels_never_carry_release_names_groups_or_indexers(net):
    data = net.client.get(URL, params={"wait": 5}).json()
    releases = [r for c in data["choices"] for r in [c["release"], *c["alternates"]]]
    assert releases
    for r in releases:
        label = r["member_label"]
        assert all(word not in label for word in ("GRP", "x264", "x265", "Inception", "Local index", "Bitmagnet"))
    assert {r["member_label"] for r in releases} == {"Full HD 1080p · Blu-ray", "HD 720p · Blu-ray",
                                                     "4K Ultra HD · Blu-ray"}
    keys = [r["key"] for r in releases]
    assert len(keys) == len(set(keys))  # one entry per info hash


def test_typed_search_answers_from_the_local_index_first(net):
    data = net.client.get("/api/search", params={"q": "Inception"}).json()
    assert data["scope"] == "local" and data["more"] is True
    assert {r["title"] for r in data["results"]} == {t for t, _, c in RICH if c != "6000"}
    assert {r["provider"] for r in data["results"]} == {"catalog_local_index"}
    assert "cat" not in net.asked("local")[0]  # no category list (Bitmagnet drops all on 7000); adult dropped above
    assert net.asked("pub") == [] and net.asked("bm") == []
    public = net.client.get("/api/search", params={"q": "Inception", "scope": "public"}).json()
    torrents = {r["title"] for r in public["results"] if r["provider"].startswith("catalog_")}
    assert torrents == {PUBLIC[0]} and net.asked("bm") == []
    net.local_mode = "down"  # a new query (the last answer to "Inception" is kept for 5 minutes, down or not)
    fallback = net.client.get("/api/search", params={"q": "Inception 2010"}).json()
    assert {r["title"] for r in fallback["results"] if r["provider"].startswith("catalog_")} == {PUBLIC[0], MIRROR[0]}
    assert any(e["provider"] == "catalog_local_index" for e in fallback["errors"])


def test_connections_lists_the_local_index_and_it_cannot_be_replaced_or_removed(net):
    listed = net.client.get("/api/catalogs").json()
    # Day 32: the bundled public-domain source is listed after them (docs/SOURCES.md)
    assert [c["id"] for c in listed] == ["catalog_local_index", "catalog_agg", "internet_archive"]
    assert listed[0]["local"] is True and listed[0]["health"]["status"] == "unknown"
    body = {"id": "catalog_local_index", "name": "x", "url": "http://other.example/api"}
    assert net.client.put("/api/catalogs", json=body).status_code == 409
    assert net.client.delete("/api/catalogs/catalog_local_index").status_code == 409
    net.client.get(URL, params={"wait": 5})
    assert net.client.get("/api/catalogs").json()[0]["health"]["status"] == "ok"


def test_completion_plan_comes_from_the_local_index_without_waiting_on_public_sources(net, fake_qbit, upstream):
    eps = [{"season": s, "episode": e, "title": f"E{e}", "released": "2011-01-01T00:00:00.000Z"}
           for s in (1, 2) for e in (1, 2)]
    upstream.routes["v3-cinemeta.strem.io/meta/series/tt8100006.json"] = lambda r: httpx.Response(
        200, json=_meta("tt8100006", "Crown of Embers", "series", "2011–2019", videos=eps)
    )
    net.local = [("Crown.of.Embers.S01.1080p.BluRay.x264-GRP", 30, "5000"),
                 ("Crown.of.Embers.S02.1080p.BluRay.x264-GRP", 25, "5000")]
    net.public_delay = 8.0  # a public source that would hold the plan for 8 s
    started = time.monotonic()
    plan = net.client.get("/api/library/series/tt8100006/plan").json()
    assert time.monotonic() - started < 5
    assert plan["covered"] == plan["missing"] == 4
    assert sorted(step["release"]["seasons"][0] for step in plan["downloads"]) == [1, 2]


def test_releases_in_the_titles_own_language_are_enough_without_the_public_sources(net, upstream):
    """Live run, "Dark": German-audio packs counted as not understood, so every plan lookup waited 15 s on the
    public sources. The title's original language counts, as it does for the Recommended pick (group())."""
    meta = _meta("tt5753856", "Dark", "movie", "2017")
    meta["meta"]["country"] = "Germany"
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt5753856.json"] = lambda r: httpx.Response(200, json=meta)
    net.local = [(f"Dark.2017.GERMAN.{q}.BluRay.x264-GRP", 20, "2000") for q in ("1080p", "720p", "2160p")]
    data = net.client.get("/api/entertainment/releases/movie/tt5753856", params={"wait": 5}).json()
    assert data["complete"] is True and data["more"] == "available" and len(_titles(data)) == 3
    assert net.asked("pub") == []


def test_a_slow_local_index_never_holds_up_typed_search(net):
    """Review of #69: past its budget the local index joined the public gather and typed search waited for it."""
    net.local_mode, net.local_delay = "slow", 3.0
    started = time.monotonic()
    data = net.client.get("/api/search", params={"q": "Inception"}).json()
    assert time.monotonic() - started < 2.0  # the 0.5 s budget plus the public answer, not the 3 s local one
    assert PUBLIC[0] in {r["title"] for r in data["results"]}


def test_an_episode_finds_its_own_file_which_bitmagnet_hides_from_a_season_only_query(net, upstream):
    """#159: Bitmagnet v0.10's ``season`` filter alone answers only whole-season packs; a single-episode file comes
    only with ``season`` + ``ep``. 11 of 33 Rackett picks were such files our index held. Both are asked, at once."""
    eps = [{"season": 2, "episode": e, "title": f"E{e}", "released": "2012-04-01T00:00:00.000Z"} for e in (1, 2, 3)]
    upstream.routes["v3-cinemeta.strem.io/meta/series/tt8100006.json"] = lambda r: httpx.Response(
        200, json=_meta("tt8100006", "Crown of Embers", "series", "2011–2019", videos=eps)
    )
    singles = [(f"Crown.of.Embers.S02E02.{q}.BluRay.x264-GRP", 30, "5000") for q in ("1080p", "720p", "2160p")]
    pack = ("Crown.of.Embers.S02.1080p.BluRay.x264-GRP", 25, "5000")
    asked: list[dict[str, str]] = []

    def bitmagnet(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        asked.append(params)
        items = singles if params.get("ep") == "2" else [pack] if params.get("season") == "2" else []
        return httpx.Response(200, text=_feed(items if params.get("offset", "0") == "0" else [], "8100006"))

    upstream.routes[LOCAL] = bitmagnet
    data = net.client.get("/api/entertainment/releases/series/tt8100006",
                          params={"season": 2, "episode": 2, "wait": 5}).json()
    assert data["complete"] is True and data["local"] == "answered" and data["more"] == "available"
    assert {s[0] for s in singles} <= _titles(data)  # the episode's own files, from our index
    assert net.asked("pub") == []  # three good files: no public top-up, no Rackett
    queries = [{k: v for k, v in q.items() if k in ("season", "ep")} for q in asked]
    assert {"season": "2", "ep": "2"} in queries and {"season": "2"} in queries
