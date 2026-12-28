"""#163 (docs/SEARCH-AS-THEY-ANSWER.md): the manual copy search sends each source's rows as it answers.

``/api/search/stream`` writes one JSON event per line: the local index's rows reach the page while a slow indexer
behind the aggregate is still answering, a closed page stops every query it started, the same torrent is listed
once, adult rows stay out, the local index's mirror is asked when the local index fails or outlives its budget,
and the gzip layer never holds the lines back. ``/api/search`` stays the one-answer version for older pages.
Every slow source here waits on an Event the test opens, never on a timer."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

import app.providers.catalog as catalog
from app.providers.catalog import LOCAL_INDEX_ID, CatalogConfig, CatalogProvider
from tests.conftest import login
from tests.test_releases import _indexers_xml

LOCAL = "bitmagnet/torznab/api"
AGGREGATE = "index.example/api/v2.0/indexers/{}/results/torznab/api"
LOCAL_ROWS = [("Quiet.Harbor.2010.1080p.BluRay.x264-LOC", 40), ("Quiet.Harbor.2010.720p.BluRay.x264-LOC", 20),
              ("Quiet Harbor 2010 XXX Parody 1080p", 90)]  # adult: never shown without the administrator's switch
PUBLIC = ("Quiet.Harbor.2010.1080p.WEB-DL.H264-PUB", 30)
MIRROR = ("Quiet.Harbor.2010.1080p.BluRay.x264-MIR", 12)


def _digest(title: str) -> str:
    return format(abs(hash(title)) % 16**40, "040x")


def _feed(items: list[tuple[str, int]]) -> str:
    body = ""
    for title, seeders in items:
        digest = _digest(title)
        body += (
            f"<item><title>{title}</title><guid>{digest}</guid><size>{2 * 2**30}</size>"
            f'<enclosure url="magnet:?xt=urn:btih:{digest}" type="application/x-bittorrent"/>'
            f'<torznab:attr name="category" value="2000"/><torznab:attr name="seeders" value="{seeders}"/>'
            f'<torznab:attr name="infohash" value="{digest}"/></item>'
        )
    return f'<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>{body}</channel></rss>'


@dataclass
class Net:
    """The local index and an aggregate (a public indexer plus the local index's mirror); any of them can be held."""

    client: Any
    answers: dict[str, list[tuple[str, int]]] = field(default_factory=lambda: {
        "local": list(LOCAL_ROWS), "pub": [PUBLIC], "bm": [MIRROR]})
    held: set[str] = field(default_factory=set)
    down: set[str] = field(default_factory=set)
    asked: list[str] = field(default_factory=list)
    cut: list[str] = field(default_factory=list)
    gates: dict[str, asyncio.Event] = field(default_factory=dict)

    def gate(self, who: str) -> asyncio.Event:  # created on the app's own loop, the first time either side needs it
        return self.gates.setdefault(who, asyncio.Event())

    def answer(self, who: str) -> Any:
        self.asked.append(who)
        if who in self.down:
            return httpx.Response(500, text="broken")
        if who not in self.held:
            return httpx.Response(200, text=_feed(self.answers[who]))

        async def later() -> httpx.Response:
            try:
                await self.gate(who).wait()
            except asyncio.CancelledError:
                self.cut.append(who)
                raise
            return httpx.Response(200, text=_feed(self.answers[who]))
        return later()


def make_net(make_client, settings, upstream, budget: float = 2.0) -> Net:
    # Only the two sources under test: the local index and one aggregate (no built-in public sources).
    s = settings.model_copy(update={"local_index_url": "http://bitmagnet:3333/torznab/api",
                                    "local_index_budget_seconds": budget, "providers_enabled": []})
    client = make_client(s)
    login(client)
    n = Net(client)

    def aggregate(request: httpx.Request) -> Any:
        who = request.url.path.split("/")[4]
        if request.url.params.get("t") == "indexers":
            return httpx.Response(200, text=_indexers_xml(("pub", "Public", "q", [2000]), ("bm", "Bitmagnet", "q", [])))
        return n.answer(who)

    upstream.routes[LOCAL] = lambda request: n.answer("local")
    for who in ("all", "pub", "bm"):
        upstream.routes[AGGREGATE.format(who)] = aggregate
    body = {"id": "catalog_agg", "name": "Rackett", "url": "http://" + AGGREGATE.format("all"), "api_key": "private"}
    assert client.put("/api/catalogs", json=body).status_code == 204
    return n


@pytest.fixture
def net(make_client, settings, upstream):
    return make_net(make_client, settings, upstream)


@dataclass
class Streamed:
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    chunks: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)

    def types(self) -> list[str]:
        return [e["type"] for e in self.events]

    def rows(self, provider: str | None = None) -> list[str]:
        return [r["title"] for e in self.events if e["type"] == "rows" and provider in (None, e["provider"])
                for r in e["results"]]


def stream(client: Any, query: str, on_event=None, gzip: bool = True, path: str = "/api/search/stream") -> Streamed:
    """One GET straight into the app, every line handed to ``on_event`` the moment it is sent (TestClient would
    buffer the whole body). ``on_event`` returning "close" makes the page go away (an http.disconnect)."""
    out = Streamed()

    async def run() -> Streamed:
        cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items()).encode()
        headers = [(b"host", b"testserver"), (b"cookie", cookie), (b"user-agent", b"testclient")]
        if gzip:
            headers.append((b"accept-encoding", b"gzip"))
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
                 "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
                 "root_path": "", "headers": headers, "client": ("testclient", 50000), "server": ("testserver", 80)}
        gone = asyncio.Event()
        first = True
        buffer = b""

        async def receive() -> dict[str, Any]:
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": b"", "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            nonlocal buffer
            if message["type"] == "http.response.start":
                out.status = message["status"]
                out.headers = {k.decode().lower(): v.decode() for k, v in message["headers"]}
            elif message["type"] == "http.response.body" and message.get("body"):
                out.chunks += 1
                buffer += message["body"]
                while b"\n" in buffer and "content-encoding" not in out.headers:
                    line, buffer = buffer.split(b"\n", 1)
                    event = json.loads(line)
                    out.events.append(event)
                    if on_event is not None and on_event(event) == "close":
                        gone.set()

        await asyncio.wait_for(client.app(scope, receive, send), 10.0)
        return out

    return client.portal.call(run)


def test_rows_reach_the_page_while_a_slow_source_is_still_answering(net):
    net.held.add("pub")
    seen_before_release: list[bool] = []

    def on_event(event: dict[str, Any]) -> None:
        if event["type"] == "rows" and not seen_before_release:
            seen_before_release.append(not net.gate("pub").is_set())
            net.gate("pub").set()  # the slow source answers only after the first rows left

    got = stream(net.client, "q=harbor", on_event)
    assert got.status == 200 and got.headers["content-type"].startswith("application/x-ndjson")
    assert got.headers.get("cache-control") == "no-store"
    assert seen_before_release == [True]
    assert got.types() == ["start", "rows", "answered", "rows", "answered", "done"]
    assert [s["id"] for s in got.events[0]["sources"]] == [LOCAL_INDEX_ID, "catalog_agg"]
    assert got.events[1]["provider"] == LOCAL_INDEX_ID
    assert set(got.rows(LOCAL_INDEX_ID)) == {LOCAL_ROWS[0][0], LOCAL_ROWS[1][0]}  # the adult row stays out
    assert got.rows("catalog_agg") == [PUBLIC[0]]
    assert "bm" not in net.asked  # the local index answered: its mirror is never asked twice
    assert got.events[-1]["total"] >= 3


def test_the_same_torrent_from_two_sources_is_listed_once(net):
    net.answers["pub"] = [PUBLIC, LOCAL_ROWS[0]]
    got = stream(net.client, "q=harbor")
    assert sorted(got.rows()) == sorted([LOCAL_ROWS[0][0], LOCAL_ROWS[1][0], PUBLIC[0]])


def test_adult_rows_show_for_an_administrator_who_turned_them_on(net):
    assert net.client.put("/api/admin/family", json={"show_adult": True}).status_code == 200
    got = stream(net.client, "q=harbor")
    assert LOCAL_ROWS[2][0] in got.rows(LOCAL_INDEX_ID)


def test_closing_the_page_stops_the_queries_it_started(net):
    net.held.add("pub")
    got = stream(net.client, "q=harbor", lambda e: "close" if e["type"] == "rows" else None)
    assert "done" not in got.types()
    assert got.rows() == [LOCAL_ROWS[0][0], LOCAL_ROWS[1][0]] or set(got.rows()) == {LOCAL_ROWS[0][0], LOCAL_ROWS[1][0]}

    async def settled() -> list[str]:
        for _ in range(200):  # a few loop turns for the cancellation to reach the fake source
            if net.cut:
                break
            await asyncio.sleep(0)
        return list(net.cut)

    assert net.client.portal.call(settled) == ["pub"]


def test_a_failed_local_index_lets_its_mirror_answer(net):
    net.down.add("local")
    got = stream(net.client, "q=harbor")
    assert "failed" in got.types()
    failed = next(e for e in got.events if e["type"] == "failed")
    assert failed["provider"] == LOCAL_INDEX_ID and failed["message"]
    assert set(got.rows()) == {PUBLIC[0], MIRROR[0]}
    assert net.asked.count("bm") == 1
    assert got.types()[-1] == "done"


def test_a_local_index_past_its_budget_lets_its_mirror_answer_and_still_joins(make_client, settings, upstream):
    net = make_net(make_client, settings, upstream, budget=1.0)
    net.held.add("local")

    def on_event(event: dict[str, Any]) -> None:
        if event["type"] == "rows" and event["results"][0]["title"] == MIRROR[0]:
            net.gate("local").set()  # the local index lands after its mirror answered

    # The local index is released only by the mirror's rows, so its rows joining proves the budget asked the mirror.
    got = stream(net.client, "q=harbor", on_event)
    order = [e["results"][0]["title"] for e in got.events if e["type"] == "rows"]
    assert order[0] == PUBLIC[0] and MIRROR[0] in order
    assert set(got.rows(LOCAL_INDEX_ID)) == {LOCAL_ROWS[0][0], LOCAL_ROWS[1][0]}
    assert net.asked.count("bm") == 1
    assert got.types()[-1] == "done"


def test_the_lines_are_never_gzipped_or_held_back(net):
    got = stream(net.client, "q=harbor", gzip=True)
    assert "content-encoding" not in got.headers
    assert got.chunks >= len(got.events) - 1  # one write per line, not one buffered body


def test_the_one_answer_search_is_unchanged(net):
    data = net.client.get("/api/search", params={"q": "harbor"}).json()
    assert data["scope"] == "local" and data["more"] is True
    assert {r["title"] for r in data["results"]} == {LOCAL_ROWS[0][0], LOCAL_ROWS[1][0]}


def test_a_member_cannot_stream_the_raw_search(net, make_client, settings):
    out = net.client.get("/api/search/stream", params={"q": "harbor"}, headers={"cookie": ""})
    assert out.status_code in (401, 403)


# The aggregate itself: each indexer's page the moment it answers, and closing the reader stops the rest.

URL = "http://index.example/api/v2.0/indexers/all/results/torznab"


class Indexers:
    def __init__(self) -> None:
        self.gate: asyncio.Event | None = None
        self.cut: list[str] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.params.get("t") == "indexers":
            return httpx.Response(200, text=_indexers_xml(("fast", "Fast", "q", [2000]), ("slow", "Slow", "q", [2000])))
        who = request.url.path.split("/indexers/")[1].split("/")[0]
        if who == "slow":
            self.gate = self.gate or asyncio.Event()
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.cut.append(who)
                raise
            return httpx.Response(200, text=_feed([("Quiet.Harbor.2010.1080p-SLOW", 90)]))
        return httpx.Response(200, text=_feed([("Quiet.Harbor.2010.1080p-FAST", 10)]))


def test_each_indexer_hands_over_its_rows_as_it_answers(monkeypatch):
    monkeypatch.setattr(catalog, "SEARCH_SECONDS", 5.0)
    fake = Indexers()

    async def run() -> list[list[str]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            pages = []
            async for page in provider.search_stream("harbor", media_type=None, page=1, page_size=24):
                pages.append([r.title for r in page.results])
                if fake.gate is not None:
                    fake.gate.set()  # the slow indexer answers only after the fast one's page was handed over
            await provider.close()
            return pages

    assert asyncio.run(run()) == [["Quiet.Harbor.2010.1080p-FAST"], ["Quiet.Harbor.2010.1080p-SLOW"]]
    assert fake.cut == []


def test_closing_the_reader_stops_the_slow_indexer(monkeypatch):
    monkeypatch.setattr(catalog, "SEARCH_SECONDS", 5.0)
    fake = Indexers()

    async def run() -> tuple[list[str], int]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            pages = provider.search_stream("harbor", media_type=None, page=1, page_size=24)
            first = await pages.__anext__()
            await pages.aclose()
            for _ in range(200):
                if fake.cut:
                    break
                await asyncio.sleep(0)
            kept = len(provider._typed)
            await provider.close()
            return [r.title for r in first.results], kept

    titles, kept = asyncio.run(run())
    assert titles == ["Quiet.Harbor.2010.1080p-FAST"]
    assert fake.cut == ["slow"]
    assert kept == 1  # only the fast indexer's finished answer is kept for the same search again


def test_an_indexer_past_the_cap_ends_with_a_note(monkeypatch):
    monkeypatch.setattr(catalog, "SEARCH_SECONDS", 1.0)
    fake = Indexers()

    async def run() -> list[Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))
            pages = [page async for page in provider.search_stream("harbor", media_type=None, page=1, page_size=24)]
            await provider.close()
            return pages

    pages = asyncio.run(run())
    assert [r.title for r in pages[0].results] == ["Quiet.Harbor.2010.1080p-FAST"]
    assert pages[-1].results == [] and pages[-1].notes == [
        "1 of 2 indexers didn’t answer in time; results from the others are shown."]
    assert fake.cut == ["slow"]
