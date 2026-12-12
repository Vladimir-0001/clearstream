"""Day 32: the first nightly fuzz's findings (docs/FUZZING.md "First night", docs/SECURITY.md "Day 32").

External input never makes a 5xx or a broken search: a bad item is skipped with a quiet log, and a person sees a 4xx
in plain words. Each test here failed on 70f52906 (the base) for the reason its docstring gives.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import subfinder
from app.providers import base
from app.providers.catalog import CatalogConfig, CatalogProvider
from app.torrentfile import InvalidTorrentError, validate_magnet
from tests.test_sources import TORRENT_HASH, base_config, make_provider

HEX = "ab" * 20
B32 = "VMVQTO2FQSJR6SKWJ6U6XUSYK2P3OK2E"  # 32 base32 characters: a 160-bit hash


@pytest.mark.parametrize("digest", [HEX, B32])
def test_a_magnet_hash_with_a_trailing_newline_is_refused_as_invalid(digest: str) -> None:
    """Fail-before: "$" matched before the final "\\n", so the 41 (or 33) characters reached base64.b32decode and
    binascii.Error ("Incorrect padding") escaped validate_magnet, which promises only InvalidTorrentError."""
    for tail in ("%0A", "%0a"):
        with pytest.raises(InvalidTorrentError):
            validate_magnet(f"magnet:?xt=urn:btih:{digest}{tail}&dn=x")
    assert validate_magnet(f"magnet:?xt=urn:btih:{digest}&dn=x").info_hash  # the plain hash still works


def test_the_magnet_route_answers_422_in_plain_words(authed: TestClient) -> None:
    """Fail-before: a 500 ("Internal Server Error"): the route catches only InvalidTorrentError."""
    resp = authed.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{HEX}%0A", "attest_rights": True})
    assert resp.status_code == 422
    assert resp.json()["detail"] == "That magnet link is missing its download code."  # day 32: plain words


URL = "http://index.example/api/torznab"
GOOD = (f'<item><title>Good.Copy.1080p</title><guid>g</guid><torznab:attr name="seeders" value="5"/>'
        f'<torznab:attr name="infohash" value="{HEX}"/></item>')


def _feed(*items: str) -> str:
    return ('<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
            f'{"".join(items)}</channel></rss>')


def _search(body: str) -> list[Any]:
    async def go() -> list[Any]:
        http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=body)))
        async with http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_t", name="T", url=URL))
            results, _total = await provider._torznab_query({"t": "search", "q": "x"}, 50, 5, None)
            return results
    return asyncio.run(go())


@pytest.mark.parametrize("bad", [
    '<item><title>Bad.Link</title><guid>b</guid><enclosure url="https://inex[]pl"/></item>',  # the night's input
    '<item><title>Bad.Link</title><guid>b</guid><link>http://[::1</link></item>',
    f'<item><title>Bad.Hash</title><guid>h</guid><link>magnet:?xt=urn:btih:{HEX}%0A</link></item>',
])
def test_one_bad_indexer_item_never_breaks_the_search(bad: str, caplog: pytest.LogCaptureFixture) -> None:
    """Fail-before: ValueError ("Invalid IPv6 URL") or binascii.Error out of one item ended the whole indexer's
    answer: search.py logged "provider crashed" (an ERROR with a traceback) and showed none of its results."""
    caplog.set_level(logging.INFO)
    results = _search(_feed(bad, GOOD))
    titles = [r.title for r, _link in results]
    assert "Good.Copy.1080p" in titles
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_feed_with_every_item_unreadable_warns_once(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #433: a feed whose every item is skipped is a broken indexer, worth one WARNING; a partly bad
    feed logs one INFO count per search, never a line per item. The night's inputs no longer raise at all, so an
    item that does (the next unknown) is simulated."""
    real = CatalogProvider._torznab_item

    def item(self: CatalogProvider, element: Any) -> Any:
        if element.findtext("title") == "Bad":
            raise ValueError("unreadable")
        return real(self, element)

    monkeypatch.setattr(CatalogProvider, "_torznab_item", item)
    caplog.set_level(logging.INFO)
    bad = '<item><title>Bad</title><guid>h</guid></item>'
    assert _search(_feed(bad, bad, bad)) == []
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warned] == ["indexer items all unreadable"]
    assert warned[0].skipped == 3
    caplog.clear()
    _search(_feed(bad, bad, GOOD))
    lines = [r for r in caplog.records if r.name == "app.providers.catalog"]
    assert [(r.levelno, r.skipped) for r in lines] == [(logging.INFO, 2)]


def test_a_declarative_source_drops_an_unreadable_link_not_the_search() -> None:
    """Fail-before: ``_safe_url`` and ``_license_url`` called urlsplit unguarded, so one item's "https://[x" raised
    ValueError out of map_item and the source's whole search crashed."""
    payload = {"meta": {"total": 2}, "data": {"items": [
        {"uid": "bad-1", "name": "Bad poster", "kind": "film", "images": {"poster": "https://[x"},
         "rights_url": "https://[y"},
        {"uid": "ok-1", "name": "Good one", "kind": "film", "magnet": f"magnet:?xt=urn:btih:{TORRENT_HASH}&dn=ok"},
    ]}}
    provider, _rec = make_provider(base_config(), lambda r: httpx.Response(200, json=payload))
    page = asyncio.run(provider.search("q", media_type=None, page=1, page_size=10))
    by = {r.title: r for r in page.results}
    assert set(by) == {"Bad poster", "Good one"}
    assert by["Bad poster"].poster_url is None


@pytest.mark.parametrize(("url", "ok"), [
    ("https://www.opensubtitles.com/download/ab/subfile/x.srt", True),
    ("https://dl.example.org:443/a", True),
    ("http://www.opensubtitles.com/x", False),
    ("https://169.254.169.254/latest/meta-data/", False),
    ("https://127.0.0.1/", False),
    ("https://192.168.1.114:8002/", False),
    ("https://192.168.1.1/", False),
    ("https://100.64.0.1/", False),
    ("https://[::1]/", False),
    ("https://[fd00::1]/", False),
    ("https://[::ffff:169.254.169.254]/", False),
    ("https://localhost/", False),
    ("https://qbittorrent/", False),
    ("https://nas.local/", False),
    ("https://2852039166/", False),  # 169.254.169.254 as one number
    ("https://0xa9.0xfe.0xa9.0xfe/", False),
    ("https://u:p@example.org/", False),
    ("https://[x/", False),
    ("file:///etc/passwd", False),
    # review of #433: httpx turns these dots into "." and would connect to the internal address
    ("https://169.254.169\u3002254/latest/meta-data/", False),  # IDEOGRAPHIC FULL STOP
    ("https://169.254.169\uff0e254/", False),  # FULLWIDTH FULL STOP
    ("https://169.254.169\uff61254/", False),  # HALFWIDTH IDEOGRAPHIC FULL STOP
    ("https://127.0.0\u30021/", False),
    ("https://10.0.0\uff61114/", False),
    ("https://192.168.1\u30021/", False),
    ("https://169.254.169.254\u3002/", False),  # a trailing wide dot
    ("https://169.254.169.254./", False),
    ("https://224.0.0.1/", False),  # multicast
    ("https://[ff02::1]/", False),
    ("https://[64:ff9b::a9fe:a9fe]/", False),  # NAT64 around 169.254.169.254
    ("https://[64:ff9b:1::a9fe:a9fe]/", False),
    ("https://[2002:a9fe:a9fe::1]/", False),  # 6to4 around 169.254.169.254
    ("https://[2606:4700:4700::1111]/", True),
    ("https://example.org./a", True),
])
def test_public_https_refuses_internal_addresses(url: str, ok: bool) -> None:
    assert base.public_https(url) is ok


def test_a_subtitle_download_link_to_an_internal_address_is_never_fetched() -> None:
    """Fail-before: the only check was startswith("https://"), so an answer naming https://169.254.169.254/ (or any
    LAN host) was fetched and its body offered as subtitles. Now: refused, logged, nothing requested."""
    asked: list[str] = []

    def fake(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"token": "tok", "base_url": "api.opensubtitles.com"})
        if request.url.path.endswith("/download"):
            return httpx.Response(200, json={"link": "https://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, text="SECRET")

    provider = subfinder.OpenSubtitles("the-key", "user", "pw")

    async def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(fake), follow_redirects=False)

    provider._client = client  # type: ignore[method-assign]
    found = subfinder.Found(language="en", ref="7", exact=False)
    assert asyncio.run(provider.download(found)) == b""
    assert not [u for u in asked if "169.254" in u]


def test_the_nightly_budget_is_shared_by_every_harness_and_kept(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: run.py had no --budget; deep.sh gave each harness 2 h / 12 = 600 s, there were 16, and its own
    deadline (2 h x 1.25 + 600 s) killed the 16th: exit 124 and a failed unit on the first night. Now each harness
    gets what is left, one that overruns shortens the rest, and summary.json is written after each harness."""
    from tests.fuzz import engine, run

    clock = [0.0]
    monkeypatch.setattr(run.time, "monotonic", lambda: clock[0])
    fake = {f"h{i:02d}": engine.Harness(name=f"h{i:02d}", func=lambda data: None, targets=()) for i in range(16)}
    monkeypatch.setattr(engine, "load_all", lambda: fake)
    monkeypatch.setattr(engine, "REGRESSIONS", tmp_path / "none")
    given: list[float] = []

    def fuzz(h: Any, *, seconds: float, **_: Any) -> engine.Result:
        given.append(seconds)
        spent = seconds * (2.0 if h.name == "h00" else 1.0) + 20.0  # h00 overruns twice over; setup and teardown
        clock[0] += spent
        assert (tmp_path / "summary.json").exists() or h.name == "h00", "written after every harness"
        return engine.Result(h.name, runs=1, seconds=spent)

    monkeypatch.setattr(engine, "fuzz", fuzz)
    assert run.main(["--mode", "deep", "--budget", "7200", "--out", str(tmp_path)]) == 0
    assert len(given) == 16 and min(given) >= run.MIN_SECONDS
    assert clock[0] <= 7200, f"the run took {clock[0]:.0f} s of a 7200 s budget"
