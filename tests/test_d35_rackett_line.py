"""Rackett recommended (docs/SOURCES.md "Rackett, the recommended indexer"), the CI half.

The served Sources script and first-run guide carry the one calm Rackett line and its "Set up Rackett" link to
Rackett's quick start, and the Indexer type still names Jackett and Prowlarr (any Torznab feed works). This reads the
files as the app serves them (minified), so it runs in CI without a browser. The drawn page in Chrome and WebKit is the
desk gate's browser check: tests/d35_rackett_line.cjs and tests/d35_rackett_engines.py.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

QUICK_START = "https://github.com/Vladimir-0001/rackett#quick-start"
LINE = ("No indexer yet? Rackett is Clearstream’s companion search source: one Torznab address for all your "
        "torrent sites. ")


def _served(client: TestClient, path: str) -> str:
    resp = client.get(path)
    assert resp.status_code == 200, path
    return resp.text


def test_d35_sources_page_carries_the_rackett_line_and_link(client: TestClient) -> None:
    js = _served(client, "/static/sources.js")
    assert js.count(LINE) == 1
    assert js.count(QUICK_START) == 1
    assert "Set up Rackett" in js and "catalog-rackett" in js


def test_d35_guide_carries_the_same_line_and_link(client: TestClient) -> None:
    js = _served(client, "/static/firstrun.js")
    assert js.count(LINE) == 1
    assert QUICK_START in js
    assert "Add your own indexer (Rackett, Jackett, Prowlarr)" in js


def test_d35_the_indexer_type_still_takes_any_torznab_feed(client: TestClient) -> None:
    html = _served(client, "/")
    assert "Indexer (Rackett, Jackett or Prowlarr)" in html
    assert "rackett.example.com/api/v2.0/indexers/all/results/torznab/api" in html
