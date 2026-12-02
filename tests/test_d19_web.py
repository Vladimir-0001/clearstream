"""Day 19, web team (docs/FRONTEND-PERFORMANCE.md "Day 19: web"): `/api/system/status` names the release, the version
of app.js this server serves, so a page left open for days can tell it runs old code (T19-1). The page's side
(watchRelease) runs in tests/d19_web.cjs."""
from __future__ import annotations

import re

from fastapi.testclient import TestClient


def test_status_names_the_release_the_page_reads_from_its_own_script_tag(authed: TestClient) -> None:
    body = authed.get("/api/system/status").json()
    # The page knows its own release only from the shell it was served: <script src="/static/app.js?v=…">.
    named = re.search(r'<script type="module" src="/static/app\.js\?v=([\w.-]+)"', authed.get("/").text)
    assert named, "the shell names a versioned app.js"
    assert body["release"] == named[1]
    # The same version the worker and the immutable app.js URL use.
    assert authed.get(f"/static/app.js?v={body['release']}").headers["cache-control"].endswith("immutable")
    # Additive: every field installed apps read is still there.
    assert {"version", "qbittorrent", "storage", "index", "sources", "legal_notice"} <= body.keys()


def test_status_still_needs_a_sign_in(client: TestClient) -> None:
    assert client.get("/api/system/status").status_code == 401
