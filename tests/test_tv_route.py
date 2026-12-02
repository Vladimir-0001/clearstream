"""The TV app (apps/tv-web) is served from the server's own origin at /tv/."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main
from app.config import Settings


def test_tv_app_is_served_fresh_with_the_site_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_client: Callable[[Settings], TestClient], settings: Settings
) -> None:
    www = tmp_path / "www"
    (www / "js").mkdir(parents=True)
    (www / "index.html").write_text("<!doctype html><title>Clearstream TV</title>")
    (www / "js" / "app.js").write_text("console.log('tv')")
    monkeypatch.setattr(app.main, "TV_DIR", www)
    client = make_client(settings)

    bare = client.get("/tv", follow_redirects=False)
    assert bare.status_code in (307, 308) and bare.headers["location"].endswith("/tv/")
    page = client.get("/tv/")
    assert page.status_code == 200 and "Clearstream TV" in page.text
    assert page.headers["cache-control"] == "no-cache"  # a TV picks up a new UI on its next launch
    assert "content-security-policy" in page.headers
    script = client.get("/tv/js/app.js")
    assert script.status_code == 200 and script.headers["cache-control"] == "no-cache"
    assert client.get("/tv/../app/main.py").status_code == 404


def test_without_the_tv_folder_nothing_is_mounted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_client: Callable[[Settings], TestClient], settings: Settings
) -> None:
    monkeypatch.setattr(app.main, "TV_DIR", tmp_path / "missing")
    assert make_client(settings).get("/tv/").status_code == 404
