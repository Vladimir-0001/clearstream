"""Search aggregation, official distro index provider, health/readiness, status, logging and rate limits."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.logging_setup import JsonFormatter, RequestIdFilter, request_id_var
from app.providers.linux_distros import DEFAULT_SOURCES, extract_torrent_links, load_sources, title_from_url
from app.ratelimit import RateLimiter
from tests.conftest import DEBIAN_HTML, Upstream, login


def test_search_all_sources(authed: TestClient) -> None:
    body = authed.get("/api/search", params={"q": ""}).json()
    providers = {r["provider"] for r in body["results"]}
    assert providers == {"internet_archive", "linux_distros", "archlinux_releases"}
    assert body["errors"] == []
    for r in body["results"]:
        assert r["license_name"] and r["license_caveat"]


def test_search_reports_failing_source_without_failing_request(authed: TestClient, upstream: Upstream) -> None:
    upstream.routes["archive.org/advancedsearch.php"] = lambda r: httpx.Response(503)
    body = authed.get("/api/search", params={"q": "debian"}).json()
    assert [e["provider"] for e in body["errors"]] == ["internet_archive"]
    assert any(r["title"] == "debian-12.7.0-amd64-netinst" for r in body["results"])


def test_search_validation(authed: TestClient) -> None:
    assert authed.get("/api/search", params={"provider": "nope"}).status_code == 404
    assert authed.get("/api/search", params={"media_type": "warez"}).status_code == 422
    assert authed.get("/api/search", params={"q": "x" * 201}).status_code == 422
    assert authed.get("/api/search", params={"page_size": 0}).status_code == 422


def test_no_enabled_sources(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"providers_enabled": []}))
    login(client)
    assert client.get("/api/search").status_code == 409


def test_linux_distro_links_are_same_host_tls_only() -> None:
    debian = next(s for s in DEFAULT_SOURCES if s.id == "debian")
    links = extract_torrent_links(DEBIAN_HTML, debian)
    assert links == ["https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/debian-12.7.0-amd64-netinst.iso.torrent"]
    arch = next(s for s in DEFAULT_SOURCES if s.id == "archlinux")
    assert title_from_url("https://archlinux.org/releng/releases/2026.09.01/torrent/", arch) == "Arch Linux 2026.09.01"


def test_linux_sources_file_rejects_http(tmp_path: Path) -> None:
    (tmp_path / "linux_sources.json").write_text(json.dumps([{**DEFAULT_SOURCES[0].__dict__, "index_url": "http://x.org/"}]))
    assert load_sources(tmp_path) == DEFAULT_SOURCES


def test_health_and_readiness(client: TestClient) -> None:
    assert client.get("/healthz").status_code == 200
    ready = client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["status"] == "ready"


def test_readiness_fails_when_database_unavailable(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    state = client.app.state.cs  # type: ignore[attr-defined]
    monkeypatch.setattr(state.db, "ping", lambda: False)
    resp = client.get("/readyz")
    assert resp.status_code == 503 and resp.json()["database"] == "error"
    assert client.get("/healthz").status_code == 200  # liveness unaffected


def test_system_status(authed: TestClient) -> None:
    body = authed.get("/api/system/status").json()
    assert body["qbittorrent"] == "ok" and body["qbittorrent_version"] == "v5.1.0"
    assert {v["name"] for v in body["storage"]} >= {"downloads", "data", "config"}
    assert "copyright" in body["legal_notice"]
    # Each folder names its disk, so folders sharing one (all of tmp here) are shown once.
    assert len({v["device"] for v in body["storage"] if v["name"] in {"downloads", "data", "config"}}) == 1


def test_security_headers_on_api(authed: TestClient) -> None:
    resp = authed.get("/api/providers")
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "same-origin"  # day 9: this origin's own pages send it a Referer
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]


def test_read_rate_limit(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"rate_limit_read_per_minute": 2}))
    codes = [client.get("/api/auth/session").status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert client.get("/healthz").status_code == 200  # probes are never limited


def test_rate_limiter_window() -> None:
    limiter = RateLimiter(window_seconds=60)
    assert limiter.hit("k", 1) == (True, 0)
    allowed, retry = limiter.hit("k", 1)
    assert not allowed and 1 <= retry <= 61
    limiter.reset()
    assert limiter.hit("k", 1)[0]


def test_json_log_formatter_includes_request_id_and_extras() -> None:
    record = logging.makeLogRecord({"name": "t", "levelname": "INFO", "msg": "hello %s", "args": ("x",),
                                    "provider": "internet_archive"})
    token = request_id_var.set("req-12345678")
    try:
        RequestIdFilter().filter(record)
    finally:
        request_id_var.reset(token)
    payload = json.loads(JsonFormatter().format(record))
    assert payload["msg"] == "hello x" and payload["request_id"] == "req-12345678"
    assert payload["provider"] == "internet_archive"
