"""Day 33: title logos arrive with the sheet (docs/ARTWORK.md "Day 33: title logos").

The owner: "custom font titles load noticeably slower when inspecting a title card". The logo (the title drawn as its
artwork) is a PNG the NAS makes into a WebP, but only the sweep's top 300 titles and the backdrops the browse, Home and
detail hooks name were made ahead; a logo not made yet answered 307 to TMDB's ORIGINAL PNG (median 133 KB, up to 1.7 MB)
and the sheet's heading stayed an empty box until it landed. Two server halves are tested here: the hooks name the logo
too, and a cold TMDB logo falls back to the 500 px rendition instead of the original. The client half is
tests/d33_title_logos.cjs.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import artwork, recommend
from app.entertainment import Title
from tests.conftest import Upstream

IMG = "https://image.tmdb.org/t/p/"
LOGO = f"{IMG}original/logo.png"
BACKDROP = f"{IMG}w1280/bd.jpg"
FANART = "https://assets.fanart.tv/fanart/matrix-logo.png"


def test_a_cold_tmdb_logo_falls_back_to_the_500_px_rendition() -> None:
    """Fail-before: ``artwork.fallback`` did not exist, and a miss redirected to the original PNG."""
    assert artwork.fallback(LOGO) == f"{IMG}w500/logo.png"
    assert artwork.fallback(f"{IMG}original/a/b.png") == f"{IMG}w500/a/b.png"
    # Only a TMDB logo is rewritten: everything else keeps its own URL (the page's own site is the fallback).
    assert artwork.fallback(BACKDROP) == BACKDROP
    assert artwork.fallback(f"{IMG}w500/en.jpg") == f"{IMG}w500/en.jpg"
    assert artwork.fallback(f"{IMG}w300/still.jpg") == f"{IMG}w300/still.jpg"
    assert artwork.fallback(FANART) == FANART
    assert artwork.fallback("https://images.metahub.space/poster/small/tt1/img") \
        == "https://images.metahub.space/poster/small/tt1/img"
    # A path that merely contains "original" elsewhere is not a rendition name.
    other = f"{IMG}original/original/x.png"
    assert artwork.fallback(other) == f"{IMG}w500/original/x.png"


def test_the_route_redirects_a_cold_logo_to_the_small_rendition_and_a_cold_backdrop_to_itself(
        authed: TestClient, upstream: Upstream, monkeypatch: pytest.MonkeyPatch) -> None:
    """The browser gets a 33 KB picture, not a 133 KB (up to 1.7 MB) one, while the WebP is made behind it. Day 38:
    streamed through the NAS, never a redirect to TMDB."""
    async def never_made(self: artwork.ArtCache, *_args: Any, **_kwargs: Any) -> None:
        raise artwork.ArtUnavailable("not made in this test")

    monkeypatch.setattr(artwork.ArtCache, "_render", never_made)
    upstream.routes["image.tmdb.org/t/p/original/logo.png"] = lambda r: httpx.Response(200, content=b"\x89PNG\r\n\x1a\n")
    upstream.routes["image.tmdb.org/t/p/w500/logo.png"] = lambda r: httpx.Response(200, content=b"\x89PNG\r\n\x1a\nsmall")
    upstream.routes["image.tmdb.org/t/p/w1280/bd.jpg"] = lambda r: httpx.Response(200, content=b"\xff\xd8\xff")
    logo = authed.get("/api/entertainment/art", params={"u": LOGO, "w": 800}, follow_redirects=False)
    assert logo.status_code == 200 and "location" not in logo.headers and logo.content.endswith(b"small")
    assert logo.headers["cache-control"] == "no-store" and logo.headers["content-type"] == "image/png"
    back = authed.get("/api/entertainment/art", params={"u": BACKDROP, "w": 1280}, follow_redirects=False)
    assert back.status_code == 200 and "location" not in back.headers and back.content == b"\xff\xd8\xff"


def hook(monkeypatch: pytest.MonkeyPatch) -> list[list[str | None]]:
    """Every list of pictures a router hands the pre-encode hook."""
    seen: list[list[str | None]] = []

    def prewarm(_state: Any, urls: Any, account: str | None = None) -> int:
        seen.append(list(urls))
        return 0

    monkeypatch.setattr(artwork, "prewarm", prewarm)
    return seen


def card(n: int) -> dict[str, Any]:
    return {"id": f"tt{1000000 + n}", "kind": "movie", "title": f"Film {n}", "backdrop": f"{IMG}w1280/bd{n}.jpg",
            "logo": f"{IMG}original/logo{n}.png", "poster": None}


def test_browse_names_the_logos_of_the_cards_it_shows(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: only ``backdrop`` was named, so a tap on a card found its logo not made."""
    seen = hook(monkeypatch)

    async def browse(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"items": [card(n) for n in range(1, 4)], "total": 3, "skip": 0, "hero": None}

    monkeypatch.setattr(authed.app.state.cs.entertainment, "browse", browse)
    assert authed.get("/api/entertainment/catalog", params={"kind": "movie"}).status_code == 200
    names = [u for urls in seen for u in urls]
    for n in range(1, 4):
        assert f"{IMG}original/logo{n}.png" in names and f"{IMG}w1280/bd{n}.jpg" in names


def test_home_names_the_logos_of_the_hero_and_the_shelf(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = hook(monkeypatch)

    async def recommendations(_state: Any, _username: str, *, refresh: bool = False) -> dict[str, Any]:
        return {"hero": card(1), "for_you": [card(n) for n in range(2, 12)], "explore": [], "personalized": True,
                "stale": False}

    monkeypatch.setattr(recommend, "recommendations", recommendations)
    assert authed.get("/api/entertainment/recommendations").status_code == 200
    names = [u for urls in seen for u in urls]
    assert f"{IMG}original/logo1.png" in names  # the hero's
    assert f"{IMG}original/logo9.png" in names  # the eighth of the shelf (the hook's own limit)
    assert f"{IMG}original/logo11.png" not in names


def test_the_title_sheet_names_its_own_logo(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = hook(monkeypatch)
    title = Title(id="tt1000007", kind="movie", title="Film 7", backdrop=f"{IMG}w1280/bd7.jpg", logo=f"{IMG}original/logo7.png")

    async def detail(*_args: Any, **_kwargs: Any) -> Title:
        return title

    monkeypatch.setattr(authed.app.state.cs.entertainment, "detail", detail)
    assert authed.get("/api/entertainment/title/movie/tt1000007").status_code == 200
    names = [u for urls in seen for u in urls]
    assert f"{IMG}original/logo7.png" in names and f"{IMG}w1280/bd7.jpg" in names


def test_a_logo_the_sweep_made_is_not_fetched_again_for_each_member(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review (a): ``prewarm`` looked only in the member's own folder, so a logo the household sweep had made was downloaded
    and encoded once more for every member that opened a title. Fail-before: two fetches and two encodes, not none."""
    fetched: list[str] = []
    encoded: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        fetched.append(str(request.url))
        return httpx.Response(200, content=b"\x89PNG\r\n\x1a\n")

    async def render(self: artwork.ArtCache, data: bytes, fmt: str, key: str,
                     widths: tuple[int, ...] = artwork.WIDTHS, folder: Any = None) -> None:
        encoded.append(key)
        (folder or self.directory).mkdir(parents=True, exist_ok=True)
        for width in widths:
            ((folder or self.directory) / f"{key}-{width}.webp").write_bytes(b"RIFF\0\0\0\0WEBP")

    monkeypatch.setattr(artwork.ArtCache, "_render", render)
    cache = artwork.ArtCache(httpx.AsyncClient(transport=httpx.MockTransport(handler)), tmp_path / "art")

    async def scenario() -> tuple[list[str], list[str]]:
        assert cache.prewarm_household([LOGO])
        await cache._household_task
        fetched.clear(), encoded.clear()  # what the sweep made is the starting point
        for member in ("a", "b"):
            cache.prewarm([LOGO], account=member)
        await asyncio.gather(*cache._making.values())
        return list(fetched), list(encoded)

    assert asyncio.run(scenario()) == ([], [])
    # The member's own folder holds nothing: the household file is what its views are served from.
    assert not list((tmp_path / "art").glob("*.webp"))
