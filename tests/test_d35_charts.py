"""Day 35 (docs/IDLE.md "The chart"): the idle screen's real regional chart, an opt-in connection.

The feed is a fake on the test's mock transport: no test makes a real network call. What is pinned is what the owner
will see (the label says exactly what the source is, with the chart's true rank), what must not happen (a request while
the connection is off, a guessed match, an adult title, a hammered feed) and that a failing chart is only the old
"#N popular film" again.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import charts
from tests.conftest import Upstream
from tests.test_d34_idle import Wired, ask, card, page

FEED = "itunes.apple.com/us/rss/topmovies/limit=8/json"


def entry(name: str, released: str = "2026-07-17T00:00:00-07:00") -> dict[str, Any]:
    return {"im:name": {"label": name}, "im:releaseDate": {"label": released, "attributes": {"label": "July 17, 2026"}},
            "id": {"label": "https://itunes.apple.com/us/movie/x/id1", "attributes": {"im:id": "1"}}}


def feed(*names: str) -> dict[str, Any]:
    return {"feed": {"entry": [entry(n) for n in names], "updated": {"label": "2026-12-06T13:14:57-07:00"}}}


class Chart:
    """A fake feed (and what the catalog's search finds for each name)."""

    def __init__(self, upstream: Upstream, wired: Wired, monkeypatch: pytest.MonkeyPatch) -> None:
        self.upstream, self.wired = upstream, wired
        self.body: Any = feed()
        self.status = 200
        self.found: dict[str, list[dict[str, Any]]] = {}
        self.searched: list[str] = []
        upstream.routes[FEED] = self.answer
        upstream.routes["itunes.apple.com/us/rss/topmovies/limit=1/json"] = self.answer  # the connection's Test
        browse = wired.browse

        async def both(kind: str, query: str, genre: str, skip: int, *more: Any, **kw: Any) -> dict[str, Any]:
            if query:  # a catalog search, as the chart's matcher makes
                self.searched.append(query)
                return page(*self.found.get(query, []))
            return await browse(kind, genre, query, skip, **kw)

        monkeypatch.setattr(wired.state.entertainment, "browse", both)

    def answer(self, request: httpx.Request) -> httpx.Response:
        if isinstance(self.body, Exception):
            raise self.body
        return httpx.Response(self.status, content=self.body if isinstance(self.body, bytes) else json.dumps(self.body),
                              headers={"set-cookie": "itsession=abc; Domain=itunes.apple.com; Path=/"})

    @property
    def asked(self) -> int:
        return sum(1 for r in self.upstream.requests if r.url.host == "itunes.apple.com")


@pytest.fixture
def chart(authed: TestClient, upstream: Upstream, monkeypatch: pytest.MonkeyPatch) -> Chart:
    wired = Wired(monkeypatch, authed)
    wired.pages["movie"] = page(card("tt1000001", "Popular One"), card("tt1000002", "Popular Two"))
    made = Chart(upstream, wired, monkeypatch)
    made.body = feed("Alpha (2026)", "Beta", "Gamma", "Delta")
    made.found = {"Alpha": [card("tt2000001", "Alpha", year="2026")], "Beta": [card("tt2000002", "Beta", year="2026")],
                  "Gamma": [card("tt2000003", "Gamma", year="2026")], "Delta": [card("tt2000004", "Delta", year="2026")]}
    return made


def turn_on(client: TestClient) -> None:
    assert client.put("/api/admin/connectors/charts", json={"enabled": True}).status_code == 200


def movies(slides: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(s["id"], s["label"]) for s in slides if s["why"] == "popular" and s["kind"] == "movie"]


# ---------------------------------------------------------------------------------------------- off by default
def test_it_is_off_until_the_administrator_turns_it_on(authed: TestClient, chart: Chart) -> None:
    listed = {c["name"]: c for c in authed.get("/api/admin/connectors").json()["connectors"]}["charts"]
    assert (listed["enabled"], listed["ready"], listed["fields"]) == (False, False, [])
    assert movies(ask(authed)) == [("tt1000001", "#1 popular film"), ("tt1000002", "#2 popular film")]
    assert chart.asked == 0, "an off connection never calls out"
    assert chart.searched == []


def test_turning_it_on_names_the_chart_with_its_true_ranks(authed: TestClient, chart: Chart) -> None:
    turn_on(authed)
    out = ask(authed)
    assert movies(out) == [("tt2000001", "#1 movie on Apple TV in the US"), ("tt2000002", "#2 movie on Apple TV in the US"),
                           ("tt2000003", "#3 movie on Apple TV in the US"), ("tt2000004", "#4 movie on Apple TV in the US")]
    assert chart.asked == 1
    request = next(r for r in chart.upstream.requests if r.url.host == "itunes.apple.com")
    assert (request.method, str(request.url)) == ("GET", "https://" + FEED)
    assert not {"authorization", "cookie"} & set(request.headers), "no member or admin identity travels with it"
    turn_on_off = authed.put("/api/admin/connectors/charts", json={"enabled": False}).json()["connectors"]
    assert [c["enabled"] for c in turn_on_off if c["name"] == "charts"] == [False]
    assert movies(ask(authed))[0][1] == "#1 popular film", "switching it off is the old label again"


def test_the_chart_is_read_once_for_every_screen_and_kept(authed: TestClient, chart: Chart) -> None:
    turn_on(authed)
    first = ask(authed)
    searches = len(chart.searched)
    assert ask(authed) == first
    assert chart.asked == 1 and len(chart.searched) == searches, "the second screen cost nothing upstream"


def test_an_entry_that_matches_nothing_is_left_out_and_the_rest_keep_their_rank(authed: TestClient, chart: Chart) -> None:
    chart.found["Alpha"] = []  # the #1 is not in the catalog
    chart.found["Beta"] = [card("tt3000001", "Beta Returns", year="2026"), card("tt3000002", "Beta", year="1999")]
    chart.found["Gamma"] = [card("tt3000003", "GAMMA!", year="2025"), card("tt2000003", "Gamma", year="2025")]
    turn_on(authed)
    out = movies(ask(authed))
    assert out == [("tt3000003", "#3 movie on Apple TV in the US"), ("tt2000004", "#4 movie on Apple TV in the US")], \
        "Beta's only exact name is the wrong year; Alpha has nothing: neither is guessed, and no title takes #1 or #2 " \
        "(case and punctuation do not matter: GAMMA! is Gamma)"


def test_no_adult_title_and_none_without_wide_art_even_from_the_chart(authed: TestClient, chart: Chart) -> None:
    chart.found["Alpha"] = [card("tt2000001", "Alpha", year="2026", adult=True)]
    chart.found["Beta"] = [card("tt2000002", "Beta", year="2026", backdrop=None)]
    turn_on(authed)
    assert [i for i, _ in movies(ask(authed))] == ["tt2000003", "tt2000004"]


# ---------------------------------------------------------------------------------------------- when it fails
@pytest.mark.parametrize("how", ["error", "refused", "garbage", "huge", "empty"])
def test_a_failing_chart_is_the_old_label_and_is_not_hammered(authed: TestClient, chart: Chart, how: str) -> None:
    if how == "error":
        chart.status = 500
    elif how == "refused":
        chart.body = httpx.ConnectError("down")
    elif how == "garbage":
        chart.body = b"<html>not json"
    elif how == "huge":
        chart.body = b"{" + b" " * (charts.MAX_BYTES + 10) + b"}"
    else:
        chart.body = {"feed": {}}
    turn_on(authed)
    assert movies(ask(authed)) == [("tt1000001", "#1 popular film"), ("tt1000002", "#2 popular film")]
    assert movies(ask(authed))[0][1] == "#1 popular film"
    assert chart.asked == 1, "a failure is remembered for a while, not asked again at every screen"


def test_a_redirect_is_never_followed(authed: TestClient, chart: Chart) -> None:
    chart.upstream.routes[FEED] = lambda r: httpx.Response(302, headers={"location": "https://169.254.169.254/x"})
    turn_on(authed)
    assert movies(ask(authed))[0][1] == "#1 popular film"
    hosts = {r.url.host for r in chart.upstream.requests}
    assert "itunes.apple.com" in hosts and "169.254.169.254" not in hosts


# ---------------------------------------------------------------------------------------------- the connection's Test
def test_test_asks_the_feed_and_says_ok_or_the_error_kind(authed: TestClient, chart: Chart) -> None:
    assert authed.post("/api/admin/connectors/charts/test").json()["ok"] is True, "no key to set: nothing to add first"
    chart.upstream.routes["itunes.apple.com/us/rss/topmovies/limit=1/json"] = lambda r: httpx.Response(503)
    authed.put("/api/admin/connectors/charts", json={"enabled": True})
    authed.app.state.cs._connectors.tested.clear()
    assert authed.post("/api/admin/connectors/charts/test").json()["error"] == "upstream_error"


def test_no_cookie_travels_and_none_is_kept_even_when_the_feed_sets_one(authed: TestClient, chart: Chart) -> None:
    jar = authed.app.state.cs.http.cookies
    jar.set("seen", "1", domain="itunes.apple.com", path="/")  # a cookie already in the shared jar
    assert authed.post("/api/admin/connectors/charts/test").json()["ok"] is True
    turn_on(authed)
    assert movies(ask(authed))[0][1] == "#1 movie on Apple TV in the US"
    sent = [r for r in chart.upstream.requests if r.url.host == "itunes.apple.com"]
    assert len(sent) == 2 and not [r for r in sent if "cookie" in r.headers], "neither the Test nor the screen sends a Cookie"
    assert not [c for c in jar.jar if "apple" in c.domain], "what the feed set is dropped"


def test_the_connection_test_has_the_same_size_cap(authed: TestClient, chart: Chart) -> None:
    chart.upstream.routes["itunes.apple.com/us/rss/topmovies/limit=1/json"] = lambda r: httpx.Response(
        200, content=b"{" + b" " * (charts.MAX_BYTES + 10) + b"}")
    result = authed.post("/api/admin/connectors/charts/test").json()
    assert (result["ok"], result["error"]) == (False, "unreachable")


def test_the_read_has_a_wall_clock_limit_not_only_a_per_step_one(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stuck:  # a client whose answer never ends (a feed that trickles bytes within every per-step timeout)
        cookies = httpx.Cookies()

        def build_request(self, method: str, url: str, **kw: Any) -> httpx.Request:
            return httpx.Request(method, url)

        async def send(self, request: httpx.Request, **kw: Any) -> httpx.Response:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    monkeypatch.setattr(charts, "TIMEOUT", 1.0)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(charts.read(Stuck(), charts.feed_url("us")))


def test_it_has_no_field_to_set_and_the_choice_survives_a_restart(authed: TestClient) -> None:
    assert authed.put("/api/admin/connectors/charts", json={"fields": {"api_key": "x"}}).status_code == 422
    turn_on(authed)
    from app import connectors

    again = connectors.Store(authed.app.state.cs._connectors.path)
    again.load()
    assert again.enabled("charts") is True and again.ready("charts") is True
    assert connectors.Store(authed.app.state.cs._connectors.path.with_name("nothing.json")).enabled("charts") is False


# ---------------------------------------------------------------------------------------------- the pieces
def test_parse_match_label_and_country() -> None:
    assert charts.parse(feed("The Wayfarer (2026)", "Alien (Director's Cut)", "Up")) == [
        ("The Wayfarer", 2026), ("Alien", 2026), ("Up", 2026)]
    assert charts.parse({"feed": {"entry": entry("Solo")}}) == [("Solo", 2026)], "a one-entry feed is an object"
    assert charts.parse({"feed": {"entry": [3, {"im:name": 5}, entry("Fine")]}}) == [("", None), ("", None), ("Fine", 2026)]
    assert charts.parse("no") == [] and charts.parse({"feed": 7}) == []
    assert charts.matches({"title": "Skyline: First Day", "year": "2026"}, "Spider Man Brand New Day", 2026)
    assert charts.matches({"title": "Up", "year": "2026"}, "Up", 2025) and not charts.matches({"title": "Up", "year": "2009"}, "Up", 2026)
    assert charts.matches({"title": "Up", "year": ""}, "Up", 2026), "an unknown year is not a mismatch"
    assert charts.label(1, "us") == "#1 movie on Apple TV in the US"
    assert charts.label(2, "gb") == "#2 movie on Apple TV in the UK" and charts.label(3, "se") == "#3 movie on Apple TV in Sweden"
    assert charts.label(4, "zz") == "#4 movie on Apple TV in ZZ"

    class Source:
        country = "GB"

    assert charts.country(Source()) == "gb"
    Source.country = "../x"
    assert charts.country(Source()) == "us"
    assert charts.feed_url("../x") == "https://itunes.apple.com/us/rss/topmovies/limit=8/json"
