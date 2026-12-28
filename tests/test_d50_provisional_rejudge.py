"""Day 50 (docs/GET-AND-PLAY.md "Day 50: a provisional answer becomes final").

A lookup that started on the title index's title (the catalog slow, day 27) stayed provisional until every source had
answered, though the catalog's title came in seconds earlier: Get & play waited on the slowest public source. When the
catalog's title lands while the lookup is still out, ``Search.rejudge`` judges everything again with it (the
namesakes with the real popularity, the full name, year and country, the settled local answer, the copies it
dropped). Only then is ``provisional`` cleared, so the next ask can play. Anything it can't redo, an error, or a title
that doesn't match what the queries asked: it stays provisional, as before.

(a) the catalog lands while a public source is still out: the next ask is ready (the base: not before that source).
(b) a copy that matched the stand-in title (a lenient namesake verdict) is not offered once the catalog's title lands.
(c) a settled local answer's wrong copy (another country's film) is dropped; a local answer that was all wrong can't
    be asked again by name, so the lookup stays provisional.
(d) the catalog lands after every source answered: as before (the provisional answer is dropped, the next ask looks
    again).
(e) an error in the re-judge, or a catalog title that isn't the one the queries asked for: stays provisional.
(f) a copy dropped on the stand-in comes back once it matches, with a download token of the member's own.
(g) each guard that keeps it provisional: public sources skipped on the stand-in's answer, a previous provisional
    answer standing in, a by-name retry skipped on the stand-in's doubt, the lookup ending meanwhile."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import httpx

from app.routers import entertainment as routes
from tests.helpers import wait_until
from tests.test_d27_slow_catalog_sheet import ID, KNOWN_S, META, _search
from tests.test_local_index import LOCAL, THIN, URL, _feed, net  # noqa: F401 - the local-index fixture
from tests.test_releases import _meta

KEY = ("admin", "movie", ID, None, None)
LAND_S = 2.5  # the catalog's title for the film comes this late (the title index's stands in after KNOWN_S)
GOOD = ("Inception.2010.720p.BluRay.x264-GOOD", 25, "2000")  # IMDb id from the index: right whatever the title says
UK = ("Inception.2010.UK.1080p.WEB-DL.x264-OTHER", 90, "2000")  # no id: a UK film of that name, not this US one
NEAR = ("Inception.2012.1080p.WEB-DL.x264-NEAR", 90, "2000")  # no id, two years off: only with no notable namesake


LINK = "http://bitmagnet:3333/torznab/api?t=get&id="  # the local index's own (same-origin) download link


def _plain(items: list[tuple[str, int, str]], *, linked: bool = False) -> str:
    """A torznab feed whose items carry no IMDb id (judged by their names alone); ``linked``: a .torrent link."""
    body = ""
    for title, seeders, category in items:
        digest = format(abs(hash(title)) % 16**40, "040x")
        url = (LINK + digest).replace("&", "&amp;") if linked else f"magnet:?xt=urn:btih:{digest}"
        body += (
            f"<item><title>{title}</title><guid>{digest}</guid><size>{2 * 2**30}</size>"
            f'<enclosure url="{url}" type="application/x-bittorrent"/>'
            f'<torznab:attr name="category" value="{category}"/><torznab:attr name="seeders" value="{seeders}"/>'
            f'<torznab:attr name="infohash" value="{digest}"/></item>'
        )
    return f'<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>{body}</channel></rss>'


def _local(
    n: Any, upstream: Any, good: list[tuple[str, int, str]], wrong: list[tuple[str, int, str]], *, linked: bool = False
) -> None:
    """The local index: ``good`` with the film's IMDb id, ``wrong`` without one (``linked``: with a .torrent link)."""

    def local(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        n.calls.append(("local", params))
        if params.get("offset", "0") != "0":
            return httpx.Response(200, text=_plain([]))
        feed = _feed(good).replace("</channel></rss>", "") + _plain(wrong, linked=linked).split("<channel>", 1)[1]
        return httpx.Response(200, text=feed)

    upstream.routes[LOCAL] = local


def _slow_title(upstream: Any, landed: list[float], *, year: str = "2010") -> None:
    async def later() -> httpx.Response:
        await asyncio.sleep(LAND_S)
        landed.append(time.monotonic())
        return httpx.Response(200, json=_meta(ID, "Inception", "movie", year))

    upstream.routes[META] = lambda r: later()


def _setup(n: Any, upstream: Any, monkeypatch: Any, landed: list[float], **title: Any) -> Any:
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S)
    _search(n.client, upstream)  # the member's own search: the title index's title stands in
    _slow_title(upstream, landed, **title)
    return n.client.app.state.cs.releases


def _ask(n: Any) -> dict[str, Any]:
    return n.client.get(URL, params={"wait": 0.5, "play": "true", "order": "true"}).json()


def _ready(data: dict[str, Any]) -> bool:
    """What Get & play goes on (app.js ``ready``; the TV's ``play_now``): a final answer with a copy to take."""
    return not data["provisional"] and bool(data["play_order"])


def _offered(data: dict[str, Any]) -> set[str]:
    return {r["title"] for c in [*data["choices"], *data["packs"]] for r in [c["release"], *c["alternates"]]}


def _landed(n: Any, landed: list[float]) -> None:
    """The catalog's title answered and the app took it (its title read done)."""
    assert wait_until(lambda: landed, 15)
    assert wait_until(lambda: ("admin", "movie", ID) not in n.client.app.state.cs._title_reads, 15)


def _asks_until_ready(n: Any, patience: float) -> tuple[int, dict[str, Any]]:
    asks, data, end = 0, {}, time.monotonic() + patience
    while time.monotonic() < end:
        asks += 1
        data = _ask(n)
        if _ready(data):
            break
    return asks, data


def test_a_the_catalog_landing_while_a_source_is_out_makes_the_next_ask_ready(net, upstream, monkeypatch):  # noqa: F811
    net.local, net.public_delay = list(THIN), 12.0  # one local copy (public sources asked) and a slow public source
    landed: list[float] = []
    _setup(net, upstream, monkeypatch, landed)
    first = _ask(net)
    assert first["provisional"] is True and first["local"] == "answered" and not first["complete"], first
    assert not _ready(first) and first["play_now"] is False
    _landed(net, landed)
    asks, after = _asks_until_ready(net, 5.0)
    # Before: provisional until the public source answered (12 s): every ask in those 5 s was "not yet".
    assert _ready(after) and asks == 1, f"ready after {asks} asks (provisional={after.get('provisional')})"
    assert not after["complete"], "the public source is still out: ready from the re-judged local answer"
    assert after["play_now"] is True and after["play_order"][0]["title"] == THIN[0][0]
    assert len(net.asked("local")) == 1, "the re-judge asks no source again"


def test_b_a_copy_that_matched_only_the_stand_in_title_is_not_offered_after_landing(net, upstream, monkeypatch):  # noqa: F811
    net.public_delay = 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    _local(net, upstream, [GOOD], [NEAR])
    judged: list[str] = []

    async def namesakes(title: Any, account: str | None = None) -> tuple[bool, bool] | None:
        # The stand-in (no country, no popularity): the catalog search couldn't tell, lenient this once. The catalog's
        # title (its real popularity): a notable namesake shares the name.
        judged.append(title.country)
        return None if not title.country else (True, True)

    monkeypatch.setattr(finder, "_judge_namesakes", namesakes)
    first = _ask(net)
    assert first["provisional"] is True and first["ambiguous_title"] is False, first
    assert NEAR[0] in _offered(first), "on the stand-in, the near-year copy looked right"
    _landed(net, landed)
    asks, after = _asks_until_ready(net, 5.0)
    assert _ready(after) and asks == 1, after
    assert after["ambiguous_title"] is True and "United States" in judged
    assert NEAR[0] not in _offered(after) and NEAR[0] not in {c["title"] for c in after["play_order"]}
    assert after["play_order"][0]["title"] == GOOD[0]


def test_c_a_settled_local_answers_wrong_copy_is_dropped(net, upstream, monkeypatch):  # noqa: F811
    net.public_delay = 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    _local(net, upstream, [GOOD], [UK])
    first = _ask(net)
    assert first["provisional"] is True and first["settled"] is True, first
    assert first["play_order"][0]["title"] == UK[0], "on the stand-in (no country), the UK film came first"
    _landed(net, landed)
    asks, after = _asks_until_ready(net, 5.0)
    assert _ready(after) and asks == 1, after
    assert UK[0] not in _offered(after) and after["play_order"][0]["title"] == GOOD[0]
    assert after["settled"] is True and finder._inflight[KEY].settled.is_set()  # one right local copy is left


def test_c_a_local_answer_that_was_all_wrong_stays_provisional(net, upstream, monkeypatch):  # noqa: F811
    net.public_delay = 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    _local(net, upstream, [], [UK])
    first = _ask(net)
    assert first["provisional"] is True and first["play_order"][0]["title"] == UK[0], first
    search = finder._inflight[KEY]
    _landed(net, landed)
    assert wait_until(lambda: not finder.__dict__.get("_checks"), 5)  # the re-judge ran
    # The stand-in's match skipped the local query by name; it can't be asked again: provisional, as before.
    again = _ask(net)
    assert search.rejudging and again["provisional"] is True and not _ready(again), again
    assert len([p for p in net.asked("local") if p.get("q")]) == 0


def test_d_landing_after_every_source_answered_is_as_before(net, upstream, monkeypatch):  # noqa: F811
    net.local = list(THIN)
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    first = net.client.get(URL, params={"wait": 2, "play": "true", "order": "true"}).json()
    assert first["provisional"] is True and first["complete"] is True, first
    old = finder._cache[KEY]
    _landed(net, landed)
    # The finished provisional answer is dropped (day 27 review M3); no re-judge of a lookup that isn't out.
    assert wait_until(lambda: finder._cache.get(KEY) is not old, 5) and not old.rejudging
    again = net.client.get(URL, params={"wait": 2, "play": "true", "order": "true"}).json()
    assert again["provisional"] is False and again["complete"] is True and _ready(again), again
    assert (finder._inflight.get(KEY) or finder._cache[KEY]) is not old, "the next ask looked again"


def test_e_an_error_in_the_re_judge_leaves_it_provisional(net, upstream, monkeypatch, caplog):  # noqa: F811
    net.local, net.public_delay = list(THIN), 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    real = finder._judge_namesakes

    async def namesakes(title: Any, account: str | None = None) -> tuple[bool, bool] | None:
        if title.country:
            raise RuntimeError("catalog broke")
        return await real(title, account)

    monkeypatch.setattr(finder, "_judge_namesakes", namesakes)
    assert _ask(net)["provisional"] is True
    search = finder._inflight[KEY]
    _landed(net, landed)
    assert wait_until(lambda: search.rejudging and not finder.__dict__.get("_checks"), 5)
    again = _ask(net)
    assert again["provisional"] is True and not _ready(again), again
    assert "re-judge with the catalog's title failed" in caplog.text


def test_e_a_catalog_title_unlike_the_asked_one_leaves_it_provisional(net, upstream, monkeypatch):  # noqa: F811
    net.local, net.public_delay = list(THIN), 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed, year="2011")  # its queries asked for 2010
    assert _ask(net)["provisional"] is True
    search = finder._inflight[KEY]
    _landed(net, landed)
    assert wait_until(lambda: search.rejudging and not finder.__dict__.get("_checks"), 5)
    again = _ask(net)
    assert again["provisional"] is True and not _ready(again), again


def _ambiguous_until_landing(finder: Any, monkeypatch: Any, then: Any = None) -> None:
    """The stand-in (no country): a notable namesake shares the name. The catalog's title: none does."""

    async def namesakes(title: Any, account: str | None = None) -> tuple[bool, bool] | None:
        if not title.country:
            return True, True
        if then is not None:
            then()
        return False, True

    monkeypatch.setattr(finder, "_judge_namesakes", namesakes)


def _rejudged(n: Any, finder: Any, search: Any, landed: list[float]) -> None:
    _landed(n, landed)
    assert wait_until(lambda: search.rejudging and not finder.__dict__.get("_checks"), 5)  # the re-judge ran


def test_f_a_copy_dropped_on_the_stand_in_comes_back_with_a_working_token(net, upstream, monkeypatch):  # noqa: F811
    net.public_delay = 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    _local(net, upstream, [GOOD], [NEAR], linked=True)
    _ambiguous_until_landing(finder, monkeypatch)
    first = _ask(net)
    assert first["provisional"] is True and first["ambiguous_title"] is True, first
    assert NEAR[0] not in _offered(first), "on the stand-in (a namesake), two years off is another film"
    search = finder._inflight[KEY]
    _landed(net, landed)
    asks, after = _asks_until_ready(net, 5.0)
    assert _ready(after) and asks == 1 and after["ambiguous_title"] is False, after
    assert NEAR[0] in _offered(after), "no namesake after all: the near-year copy is this film"
    token = next(r["release"]["torrent_url"] for r in after["choices"] if r["release"]["title"] == NEAR[0])
    entry = next(e for e in search.entries.values() if e.result.title == NEAR[0])
    assert token and token.startswith("catalog:"), token
    whose = entry.provider._whose(token)
    assert whose is not None and whose[1].startswith(LINK), "the token resolves to the copy's own link"
    assert whose[0] == "admin", "the member's own token (PT-88b), not the server's"
    assert len(net.asked("local")) == 1


def test_g_a_lookup_that_skipped_the_public_sources_stays_provisional_if_too_few_are_left(net, upstream, monkeypatch):  # noqa: F811
    net.public_delay = 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    _local(net, upstream, [GOOD], [UK])
    assert _ask(net)["provisional"] is True
    search = finder._inflight[KEY]
    # The moment between the stand-in's rich local answer skipping the public sources and the lookup ending (a
    # route can't hold it open: a skipped lookup ends at once): one right copy is too few to have skipped them.
    search.public = "skipped"
    entries = dict(search.entries)
    _rejudged(net, finder, search, landed)
    assert search.provisional is True and search.entries == entries, "kept as the stand-in judged it"


def test_g_a_previous_provisional_answer_standing_in_keeps_it_provisional(net, upstream, monkeypatch):  # noqa: F811
    net.local, net.public_delay = list(THIN), 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    assert _ask(net)["provisional"] is True
    search = finder._inflight[KEY]
    search.previous = SimpleNamespace(provisional=True, entries={})  # its rows stand in for the slow sources
    _rejudged(net, finder, search, landed)
    assert search.provisional is True


def test_g_a_by_name_retry_skipped_on_the_stand_ins_doubt_keeps_it_provisional(net, upstream, monkeypatch):  # noqa: F811
    net.public_delay = 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    _local(net, upstream, [GOOD], [NEAR], linked=True)
    _ambiguous_until_landing(finder, monkeypatch)
    assert _ask(net)["ambiguous_title"] is True
    search = finder._inflight[KEY]
    # A public source that found nothing for the stand-in's ambiguous query: its by-name retry was skipped.
    search.queries.append({"provider": "Public", "query": "Inception 2010", "results": 0, "error": None})
    _rejudged(net, finder, search, landed)
    assert search.provisional is True and search.ambiguous is True


def test_g_a_lookup_that_ended_during_the_re_judge_is_left_alone(net, upstream, monkeypatch):  # noqa: F811
    net.public_delay = 12.0
    landed: list[float] = []
    finder = _setup(net, upstream, monkeypatch, landed)
    _local(net, upstream, [GOOD], [NEAR], linked=True)
    box: list[Any] = []
    _ambiguous_until_landing(finder, monkeypatch, then=lambda: box[0].done.set())  # it ends while the verdict is out
    assert _ask(net)["provisional"] is True
    search = finder._inflight[KEY]
    box.append(search)
    entries = dict(search.entries)
    _rejudged(net, finder, search, landed)
    assert search.provisional is True and search.entries == entries and search.ambiguous is True
