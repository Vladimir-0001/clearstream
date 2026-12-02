"""Day 25 P0 (docs/CATALOG.md "Day 25: newer films answered 502"): Cinemeta answers newer titles with a 307 to
cinemeta-live.strem.io. A title fetch follows that one redirect, to Cinemeta's own hosts and the same path only, and a
title Cinemeta doesn't have is a plain 404, not a server error."""

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.db import Database
from app.entertainment import EntertainmentCatalog, TitleNotFound
from app.providers.base import ProviderError
from tests.helpers import until
from tests.test_entertainment import metadata

NEW = "tt8100004"  # the film a relative opened on 2026-11-26
PATH = f"/meta/movie/{NEW}.json"
V3 = f"v3-cinemeta.strem.io{PATH}"
LIVE = f"cinemeta-live.strem.io{PATH}"


def _to(location: str) -> Any:
    return lambda request: httpx.Response(307, headers={"location": location})


def _run(tmp_path: Any, routes: dict[str, Any], check: Any) -> list[str]:
    """``check(catalog, db)`` against a catalog whose upstream answers ``routes`` (host + path) and 404s the rest;
    returns every URL the catalog asked for."""
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        answer = routes.get(f"{request.url.host}{request.url.path}")
        return answer(request) if answer else httpx.Response(404)

    async def main() -> None:
        db = Database(tmp_path / "cache.sqlite")
        db.initialize()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            catalog = EntertainmentCatalog(http, db)
            try:
                await check(catalog, db)
            finally:
                await catalog.aclose()

    asyncio.run(main())
    return asked


def test_a_307_to_cinemeta_live_returns_the_meta_cached_under_the_original_key(tmp_path):
    async def check(catalog, db):
        assert (await catalog.detail("movie", NEW)).title == "Example Movie"

        def row():
            with db.connect() as conn:
                return conn.execute("SELECT payload FROM entertainment_cache WHERE key=?", (PATH,)).fetchone()
        assert json.loads((await until(row))["payload"])["meta"]["id"] == NEW

    asked = _run(tmp_path, {V3: _to(f"https://{LIVE}"),
                            LIVE: lambda r: httpx.Response(200, json=metadata(NEW))}, check)
    assert asked == [f"https://{V3}", f"https://{LIVE}"]


@pytest.mark.parametrize("location", [
    f"https://evil.example{PATH}",  # another host
    f"http://{LIVE}",  # not https
    f"https://user:pw@{LIVE}",  # credentials
    f"https://cinemeta-live.strem.io:8443{PATH}",  # a port
    "https://cinemeta-live.strem.io/meta/movie/tt0111161.json",  # another path
    f"https://{LIVE}?x=1",  # a query
    "//evil.example" + PATH,  # scheme-relative to another host
])
def test_a_redirect_anywhere_else_is_refused_and_never_followed(tmp_path, location):
    async def check(catalog, db):
        with pytest.raises(ProviderError) as raised:
            await catalog.detail("movie", NEW)
        assert not isinstance(raised.value, TitleNotFound)  # refused is "unavailable", never a false "no such title"

    asked = _run(tmp_path, {V3: _to(location), LIVE: lambda r: httpx.Response(200, json=metadata(NEW))}, check)
    assert asked == [f"https://{V3}"]


def test_a_second_redirect_is_refused(tmp_path):
    async def check(catalog, db):
        with pytest.raises(ProviderError) as raised:
            await catalog.detail("movie", NEW)
        assert not isinstance(raised.value, TitleNotFound)

    asked = _run(tmp_path, {V3: _to(f"https://{LIVE}"), LIVE: _to(f"https://{V3}")}, check)
    assert asked == [f"https://{V3}", f"https://{LIVE}"]


def test_cinemetas_no_such_title_bounce_is_not_found(tmp_path):
    """Measured 2026-11-27: v3 307s a missing id to cinemeta-live, which 307s to v3's /movie/<id>.json (a 404)."""
    async def check(catalog, db):
        with pytest.raises(TitleNotFound):
            await catalog.detail("movie", NEW)

    asked = _run(tmp_path, {V3: _to(f"https://{LIVE}"), LIVE: _to(f"https://v3-cinemeta.strem.io/movie/{NEW}.json")},
                 check)
    assert asked == [f"https://{V3}", f"https://{LIVE}"]  # the bounce is read, not followed


def test_the_title_and_availability_routes_work_for_a_redirected_title(authed, upstream, fake_qbit):
    upstream.routes[V3] = _to(f"https://{LIVE}")
    upstream.routes[LIVE] = lambda r: httpx.Response(200, json=metadata(NEW))
    title = authed.get(f"/api/entertainment/title/movie/{NEW}")
    assert title.status_code == 200 and title.json()["id"] == NEW
    for query in ("?library=true", ""):
        answer = authed.get(f"/api/entertainment/availability/movie/{NEW}{query}")
        assert answer.status_code == 200, answer.text
        assert answer.json()["local"] == []


def test_a_title_cinemeta_lacks_is_a_plain_404(authed, upstream):
    upstream.routes[V3] = _to(f"https://{LIVE}")
    upstream.routes[LIVE] = _to(f"https://v3-cinemeta.strem.io/movie/{NEW}.json")
    for route in (f"/api/entertainment/title/movie/{NEW}", f"/api/entertainment/availability/movie/{NEW}"):
        answer = authed.get(route)
        assert answer.status_code == 404
        assert answer.json()["detail"] == "Clearstream’s catalog has no details for this title yet."
