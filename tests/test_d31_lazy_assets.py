"""Day 31, the review of #395 (N2; docs/FRONTEND-PERFORMANCE.md "Day 31: pay back and settle"): app.js's pages in their
own files (sources.js, link.js, accounts.js, connectors.js) were served as written: unversioned, revalidated on every
open, uncompressed and with their comments (link.js was 4,618 bytes on the wire against a 1,404 budget), and a Home
Screen app on a stored build imported the newest build's file. They are served like app.js now."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.assets import Assets
from app.main import STATIC_DIR

# #394: the first-run guide too; day 37: Settings' page (system.js), which now imports Connectors, and Get missing
# episodes' dialog (completion.js)
LAZY = ("sources.js", "link.js", "accounts.js", "connectors.js", "firstrun.js", "system.js", "completion.js",
        "episodes.js", "player-stats.js")
IMPORTER = {"connectors.js": "system.js"}


@pytest.mark.parametrize("name", LAZY)
def test_a_lazy_page_is_versioned_compressed_and_stripped(client: TestClient, name: str) -> None:
    assets = Assets(STATIC_DIR)
    importer = IMPORTER.get(name, "app.js")
    assert assets.url(name) in assets.bodies[importer].decode(), f"{importer} imports this build's file"
    response = client.get(assets.url(name), headers={"Accept-Encoding": "gzip"})
    assert response.headers.get("content-encoding") == "gzip"
    assert "immutable" in response.headers["cache-control"]
    assert len(response.content) < len((STATIC_DIR / name).read_bytes()), "comments and indentation gone"
    assert assets.url(name) in client.get("/sw.js").text, "the worker keeps this build's file for a stored build"


def test_connect_your_phone_is_versioned_compressed_and_stripped_like_the_other_pages(client: TestClient) -> None:
    """phone.js (docs/IPHONE-APP.md): settings.js imports it on Connect your phone's press, never a start."""
    assets = Assets(STATIC_DIR)
    assert assets.url("phone.js") in assets.bodies["settings.js"].decode(), "settings.js imports this build's file"
    assert assets.url("phone.js") not in assets.bodies["app.js"].decode()
    response = client.get(assets.url("phone.js"), headers={"Accept-Encoding": "gzip"})
    assert response.headers.get("content-encoding") == "gzip"
    assert "immutable" in response.headers["cache-control"]
    assert len(response.content) < len((STATIC_DIR / "phone.js").read_bytes()), "comments and indentation gone"
