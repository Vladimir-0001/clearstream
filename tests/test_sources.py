"""Declarative JSON source adapters: config validation, allowlisting, mapping, pagination, caching."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import cli
from app.config import Settings
from app.providers import ProviderError, build_registry
from app.providers.declarative import (
    DeclarativeProvider,
    SourceConfigError,
    TTLCache,
    bundled_source_files,
    get_path,
    license_from_url,
    load_sources,
    parse_source,
    sanitize_lucene,
)
from tests.conftest import ARCH_MAGNET, FakeQbit, Upstream, login

TORRENT_HASH = "cd" * 20


def base_config(**overrides: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "id": "example_pd",
        "name": "Example PD Archive",
        "description": "Test public-domain index",
        "homepage": "https://pd.example.org",
        "endpoint": "https://api.pd.example.org/v1/search",
        "allowed_hosts": ["pd.example.org"],
        "rights": {
            "license_name": "Public Domain Mark 1.0",
            "license_url": "https://creativecommons.org/publicdomain/mark/1.0/",
            "statement": "Every item in this index is a verified public-domain work.",
            "evidence_url": "https://pd.example.org/about/rights",
            "reviewed_by": "nas-admin",
            "reviewed_on": "2026-09-30",
        },
        "media_types": ["video", "audio"],
        "allow_magnets": True,
        "static_params": [["format", "json"]],
        "query": {"param": "q"},
        "media_type_filter": {"param": "kind", "values": {"video": "film", "audio": "sound"}},
        "pagination": {"style": "page", "page_param": "p", "size_param": "n", "max_page_size": 10,
                       "total_path": "meta.total"},
        "results_path": "data.items",
        "fields": {
            "id": {"path": "uid", "pattern": "[a-z0-9-]+"},
            "title": "name",
            "description": {"path": "summary", "transform": "strip_html"},
            "media_type": {"path": "kind", "values": {"film": "video", "sound": "audio", "*": "other"}},
            "size_bytes": {"path": "bytes", "transform": "int"},
            "seeders": {"path": "swarm.seeds", "transform": "int"},
            "leechers": {"path": "swarm.peers", "transform": "int"},
            "torrent_url": {"template": "https://dl.pd.example.org/t/{uid}.torrent"},
            "magnet_url": "magnet",
            "poster_url": "images.poster",
            "backdrop_url": "images.0",
            "details_url": {"template": "https://pd.example.org/item/{uid}"},
            "published": {"path": "released", "transform": "date"},
            "license_url": "rights_url",
        },
        "timeout_seconds": 5,
        "cache_ttl_seconds": 60,
    }
    cfg.update(overrides)
    return cfg


PAYLOAD = {
    "meta": {"total": 42},
    "data": {
        "items": [
            {
                "uid": "night-1968",
                "name": "Night of the Living Dead",
                "summary": "<b>1968</b> classic",
                "kind": "film",
                "bytes": "734003200",
                "swarm": {"seeds": 17, "peers": 3},
                "magnet": f"magnet:?xt=urn:btih:{TORRENT_HASH}&dn=night",
                "images": {"poster": "https://img.pd.example.org/p/night.jpg"},
                "released": "1968-10-01T00:00:00Z",
                "rights_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            },
            {"uid": "../escape", "name": "Bad id is dropped", "kind": "film"},
            {"uid": "no-title", "kind": "film"},
            {"uid": "offsite-poster", "name": "Offsite poster stripped", "kind": "sound",
             "images": {"poster": "https://tracker.evil.example/p.jpg"}, "swarm": {"seeds": -5}},
            "not-an-object",
        ]
    },
}


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


class Recorder:
    def __init__(self, responder: Callable[[httpx.Request], httpx.Response]) -> None:
        self.responder = responder
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responder(request)


def make_provider(cfg: dict[str, Any], responder: Callable[[httpx.Request], httpx.Response]) -> tuple[DeclarativeProvider, Recorder]:
    rec = Recorder(responder)
    http = httpx.AsyncClient(transport=httpx.MockTransport(rec))
    return DeclarativeProvider(http, parse_source(cfg)), rec


# ------------------------------------------------------------------ config validation


def test_valid_config_parses() -> None:
    cfg = parse_source(base_config())
    assert cfg.id == "example_pd" and cfg.rights.reviewed_by == "nas-admin"
    assert cfg.fields.title.path == "name"  # string shorthand expanded


@pytest.mark.parametrize("rights", [None, {}])
def test_missing_rights_rejected(rights: Any) -> None:
    cfg = base_config()
    if rights is None:
        del cfg["rights"]
    else:
        cfg["rights"] = rights
    with pytest.raises(SourceConfigError, match="rights/license provenance is required"):
        parse_source(cfg)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("statement", ""),
        ("statement", "too short"),
        ("evidence_url", "http://pd.example.org/rights"),
        ("evidence_url", None),
        ("reviewed_by", ""),
        ("reviewed_on", "not-a-date"),
        ("license_name", ""),
    ],
)
def test_incomplete_rights_rejected(field: str, value: Any) -> None:
    cfg = base_config()
    cfg["rights"] = {**cfg["rights"], field: value}
    if value is None:
        del cfg["rights"][field]
    with pytest.raises(SourceConfigError, match="rights"):
        parse_source(cfg)


@pytest.mark.parametrize(
    "overrides",
    [
        {"endpoint": "http://api.pd.example.org/v1/search"},  # not TLS
        {"endpoint": "https://user:pw@api.pd.example.org/"},  # credentials
        {"endpoint": "https://other.example.net/search"},  # host not allowlisted
        {"allowed_hosts": []},
        {"allowed_hosts": ["192.168.1.10"]},
        {"allowed_hosts": ["*.pd.example.org"]},
        {"allowed_hosts": ["localhost"]},
        {"allowed_hosts": ["nas.local"]},
        {"allowed_hosts": ["pd.example.org:8443"]},
        {"id": "Bad-ID"},
        {"unexpected_key": True},  # typos are errors, not silently ignored
        {"pagination": {"style": "page", "page_param": "p"}},  # missing size_param
        {"pagination": {"style": "offset", "size_param": "n"}},  # missing offset_param
        {"query": {"param": None}},  # local filtering requires style none
        {"timeout_seconds": 0},
        {"timeout_seconds": 600},
    ],
)
def test_invalid_configs_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(SourceConfigError):
        parse_source(base_config(**overrides))


def test_fields_require_title_and_download_link() -> None:
    cfg = base_config()
    del cfg["fields"]["title"]
    with pytest.raises(SourceConfigError, match="title"):
        parse_source(cfg)
    cfg = base_config()
    del cfg["fields"]["torrent_url"]
    del cfg["fields"]["magnet_url"]
    with pytest.raises(SourceConfigError, match="torrent_url"):
        parse_source(cfg)
    cfg = base_config(allow_magnets=False)
    del cfg["fields"]["torrent_url"]
    with pytest.raises(SourceConfigError, match="allow_magnets"):
        parse_source(cfg)
    cfg = base_config()
    cfg["fields"]["id"] = {"path": "uid", "pattern": "([unclosed"}
    with pytest.raises(SourceConfigError, match="pattern"):
        parse_source(cfg)


def test_bundled_defaults_are_valid_and_safe() -> None:
    files = bundled_source_files()
    ids = []
    for path in files:
        for raw in json.loads(path.read_text())["sources"]:
            cfg = parse_source(raw)
            ids.append(cfg.id)
            assert cfg.rights.evidence_url.startswith("https://")
    assert sorted(ids) == ["archlinux_releases", "internet_archive"]


# ------------------------------------------------------------------ allowlisting / loading


def write_sources(path: Path, *sources: dict[str, Any]) -> Path:
    path.write_text(json.dumps({"sources": list(sources)}))
    return path


def test_allowlist_is_strict(tmp_path: Path) -> None:
    f = write_sources(tmp_path / "sources.json", base_config(), base_config(id="other_pd"))
    configs, report = load_sources([f], ["other_pd"], set())
    assert [c.id for c in configs] == ["other_pd"]
    assert report.loaded == ["other_pd"] and report.not_allowlisted == ["example_pd"]


def test_bad_and_duplicate_sources_are_rejected_not_loaded(tmp_path: Path) -> None:
    no_rights = base_config(id="norights")
    del no_rights["rights"]
    f = write_sources(tmp_path / "sources.json", base_config(), base_config(), no_rights,
                      base_config(id="linux_distros"))
    configs, report = load_sources([f], ["example_pd", "norights", "linux_distros"], {"linux_distros"})
    assert [c.id for c in configs] == ["example_pd"]
    reasons = {r["id"]: r["reason"] for r in report.rejected}
    assert "duplicate" in reasons["linux_distros"]
    assert "rights" in reasons["norights"]
    assert len(report.rejected) == 3  # duplicate example_pd, norights, linux_distros clash


def test_unreadable_file_is_reported(tmp_path: Path) -> None:
    bad = tmp_path / "sources.json"
    bad.write_text("{not json")
    configs, report = load_sources([bad, tmp_path / "missing.json"], ["example_pd"], set())
    assert configs == [] and report.rejected[0]["reason"].startswith("unreadable")


def test_registry_loads_admin_sources_only_when_allowlisted(settings: Settings) -> None:
    write_sources(settings.sources_file, base_config())
    http = httpx.AsyncClient()
    reg = build_registry(settings, http)
    assert "example_pd" not in reg.providers
    assert reg.report.not_allowlisted == ["example_pd"]
    reg = build_registry(settings.model_copy(update={"providers_enabled": ["example_pd"]}), http)
    assert list(reg.providers) == ["example_pd"] and reg.enabled == ["example_pd"]
    assert reg.image_hosts == {"pd.example.org"}
    run(http.aclose())


# ------------------------------------------------------------------ mapping helpers


def test_get_path_and_helpers() -> None:
    doc = {"a": {"b": [{"c": 1}, {"c": 2}]}}
    assert get_path(doc, "a.b.1.c") == 2
    assert get_path(doc, "a.b.9.c") is None
    assert get_path(doc, "a.x.c") is None
    assert get_path(doc, "") is doc
    assert sanitize_lucene('foo AND bar:(x) OR "y"*') == "foo bar x y"
    assert license_from_url("http://creativecommons.org/licenses/by-sa/4.0/") == "CC BY-SA 4.0"
    assert license_from_url("https://creativecommons.org/publicdomain/zero/1.0/") == "CC0 1.0 (Public Domain Dedication)"
    assert license_from_url("https://example.org/eula") is None


def test_ttl_cache_expiry_and_lru() -> None:
    cache = TTLCache(ttl=60, max_entries=2)
    cache.set(("a",), 1)
    cache.set(("b",), 2)
    assert cache.get(("a",)) == 1
    cache.set(("c",), 3)  # evicts least-recently-used "b"
    assert cache.get(("b",)) is None and cache.get(("c",)) == 3
    cache.ttl = -1
    assert cache.get(("a",)) is None
    off = TTLCache(ttl=0)
    off.set(("x",), 1)
    assert off.get(("x",)) is None


# ------------------------------------------------------------------ search behaviour


def test_search_maps_and_validates_items() -> None:
    provider, rec = make_provider(base_config(), lambda r: httpx.Response(200, json=PAYLOAD))
    page = run(provider.search("night", media_type=None, page=2, page_size=24))
    assert page.total == 42 and page.page_size == 10  # capped at max_page_size
    params = list(rec.requests[0].url.params.multi_items())
    assert params == [("format", "json"), ("q", "night"), ("p", "2"), ("n", "10")]
    assert [r.title for r in page.results] == ["Night of the Living Dead", "Offsite poster stripped"]
    r = page.results[0]
    assert r.id == "example_pd:night-1968" and r.provider_name == "Example PD Archive"
    assert r.media_type == "video" and r.size_bytes == 734003200
    assert (r.seeders, r.leechers) == (17, 3)
    assert r.description == "1968 classic"
    assert r.torrent_url == "https://dl.pd.example.org/t/night-1968.torrent"
    assert r.magnet_url and TORRENT_HASH in r.magnet_url
    assert r.poster_url == "https://img.pd.example.org/p/night.jpg"
    assert r.backdrop_url is None  # path resolved to nothing
    assert r.published == "1968-10-01" and r.year == 1968
    assert r.license_name == "CC0 1.0 (Public Domain Dedication)"
    assert r.license_caveat.startswith("Every item")
    second = page.results[1]
    assert second.poster_url is None  # off-allowlist host stripped
    assert second.seeders is None  # negative counts rejected
    assert second.media_type == "audio"
    assert second.license_name == "Public Domain Mark 1.0"  # falls back to source provenance


def test_media_type_filter_and_unsupported_types() -> None:
    provider, rec = make_provider(base_config(), lambda r: httpx.Response(200, json=PAYLOAD))
    run(provider.search("", media_type="audio", page=1, page_size=5))
    assert ("kind", "sound") in rec.requests[0].url.params.multi_items()
    assert ("q", "night") not in rec.requests[0].url.params.multi_items()
    empty = run(provider.search("x", media_type="software", page=1, page_size=5))
    assert empty.results == [] and empty.total == 0
    assert len(rec.requests) == 1  # unsupported type never hits the network


def test_offset_pagination_and_unknown_total() -> None:
    cfg = base_config(pagination={"style": "offset", "offset_param": "start", "size_param": "limit"})
    full = {"data": {"items": [
        {"uid": f"i{n}", "name": f"Item {n}", "magnet": f"magnet:?xt=urn:btih:{TORRENT_HASH}"} for n in range(2)
    ]}}
    provider, rec = make_provider(cfg, lambda r: httpx.Response(200, json=full))
    page = run(provider.search("q", media_type=None, page=3, page_size=2))
    assert ("start", "4") in rec.requests[0].url.params.multi_items()
    assert page.total == 7  # 4 before + 2 here + 1 => "there may be more"


def test_query_template_and_lucene_sanitizing() -> None:
    cfg = base_config(query={"param": "q", "template": "({query}) AND type:({media_type})", "empty_value": "*:*",
                             "sanitize": "lucene"},
                      media_type_filter={"values": {"video": "film"}, "any": "film OR sound"})
    provider, rec = make_provider(cfg, lambda r: httpx.Response(200, json=PAYLOAD))
    run(provider.search("evil) OR (x:{media_type}", media_type=None, page=1, page_size=5))
    q = dict(rec.requests[0].url.params.multi_items())["q"]
    assert q == "(evil x media_type) AND type:(film OR sound)"
    run(provider.search("   ", media_type="video", page=1, page_size=5))
    assert dict(rec.requests[1].url.params.multi_items())["q"] == "(*:*) AND type:(film)"


def test_results_are_cached() -> None:
    provider, rec = make_provider(base_config(), lambda r: httpx.Response(200, json=PAYLOAD))
    run(provider.search("night", media_type=None, page=1, page_size=10))
    run(provider.search("night", media_type=None, page=1, page_size=10))
    assert len(rec.requests) == 1
    run(provider.search("night", media_type=None, page=2, page_size=10))
    assert len(rec.requests) == 2
    uncached, rec2 = make_provider(base_config(cache_ttl_seconds=0), lambda r: httpx.Response(200, json=PAYLOAD))
    run(uncached.search("night", media_type=None, page=1, page_size=10))
    run(uncached.search("night", media_type=None, page=1, page_size=10))
    assert len(rec2.requests) == 2


def _raise_timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(
    ("responder", "message"),
    [
        (_raise_timeout, "timed out"),
        (lambda r: httpx.Response(500), "HTTP 500"),
        (lambda r: httpx.Response(302, headers={"location": "https://evil.example/"}), "HTTP 302"),
        (lambda r: httpx.Response(200, content=b"<html>"), "invalid JSON"),
        (lambda r: httpx.Response(200, json={"data": {"items": "nope"}}), "no result list"),
        (lambda r: httpx.Response(200, content=b"[" + b"0," * 1000 + b"0]"), "exceeded"),
    ],
)
def test_upstream_failures_raise_provider_error(responder: Callable[[httpx.Request], httpx.Response], message: str) -> None:
    provider, _ = make_provider(base_config(max_response_bytes=1024), responder)
    with pytest.raises(ProviderError, match=message):
        run(provider.search("x", media_type=None, page=1, page_size=5))


def test_timeout_is_passed_per_source() -> None:
    seen: list[Any] = []

    def responder(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions.get("timeout"))
        return httpx.Response(200, json=PAYLOAD)

    provider, _ = make_provider(base_config(timeout_seconds=3.5), responder)
    run(provider.search("x", media_type=None, page=1, page_size=5))
    assert seen[0]["read"] == 3.5


def test_magnets_ignored_when_source_disallows_them() -> None:
    cfg = base_config(allow_magnets=False)
    provider, _ = make_provider(cfg, lambda r: httpx.Response(200, json=PAYLOAD))
    page = run(provider.search("night", media_type=None, page=1, page_size=10))
    assert all(r.magnet_url is None for r in page.results)
    assert page.results[0].torrent_url  # torrent still available


# ------------------------------------------------------------------ bundled defaults through the API


def test_api_search_internet_archive(authed: TestClient, upstream: Upstream) -> None:
    resp = authed.get("/api/search", params={"q": "night AND (dead)", "provider": "internet_archive",
                                              "media_type": "video"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 2 and len(body["results"]) == 1  # '../evil' identifier dropped
    r = body["results"][0]
    assert r["title"] == "Night of the Living Dead" and r["media_type"] == "video"
    assert r["torrent_url"] == "https://archive.org/download/night_of_the_living_dead/night_of_the_living_dead_archive.torrent"
    assert r["license_name"] == "Public Domain Mark" and r["published"] == "1968-01-01"
    assert r["description"] == "1968 public domain classic."
    q = dict(upstream.requests[-1].url.params.multi_items())["q"]
    assert q == "(night dead) AND mediatype:(movies) AND collection:(feature_films OR publicdomainmovies OR prelinger)"


def test_api_search_arch_releases_filters_locally(authed: TestClient) -> None:
    body = authed.get("/api/search", params={"provider": "archlinux_releases"}).json()
    assert [r["title"] for r in body["results"]] == ["Arch Linux 2026.09.01"]  # unavailable/unsafe dropped
    r = body["results"][0]
    assert r["magnet_url"] == ARCH_MAGNET and r["published"] == "2026-09-01" and r["media_type"] == "software"
    assert authed.get("/api/search", params={"provider": "archlinux_releases", "q": "2025"}).json()["results"] == []
    assert authed.get("/api/search", params={"provider": "archlinux_releases", "media_type": "video"}).json()["total"] == 0


def test_add_from_result_with_source_magnet(authed: TestClient, fake_qbit: FakeQbit) -> None:
    resp = authed.post("/api/torrents/from-result", json={
        "provider": "archlinux_releases", "magnet_url": ARCH_MAGNET, "title": "Arch Linux 2026.09.01",
        "license_name": "GPL", "attest_rights": True})
    assert resp.status_code == 201, resp.text
    assert resp.json()["info_hash"] == "ab" * 20
    assert b"urn%3Abtih%3A" in fake_qbit.added[0]["body"] or b"urn:btih:" in fake_qbit.added[0]["body"]
    sub = authed.get("/api/torrents/submissions").json()[0]
    assert sub["kind"] == "provider-magnet" and sub["provider"] == "archlinux_releases"


def test_add_from_result_magnet_refused_for_torrent_only_source(authed: TestClient, fake_qbit: FakeQbit) -> None:
    resp = authed.post("/api/torrents/from-result", json={
        "provider": "internet_archive", "magnet_url": ARCH_MAGNET, "attest_rights": True})
    assert resp.status_code == 400 and not fake_qbit.added
    resp = authed.post("/api/torrents/from-result", json={"provider": "archlinux_releases", "attest_rights": True})
    assert resp.status_code == 422


def test_source_status_endpoint(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    no_rights = base_config(id="norights")
    del no_rights["rights"]
    write_sources(settings.sources_file, base_config(), no_rights)
    client = make_client(settings)
    login(client)
    body = client.get("/api/sources/status").json()
    assert body["loaded"] == ["linux_distros", "archlinux_releases", "internet_archive"]
    assert body["not_allowlisted"] == ["example_pd"]
    assert body["rejected"][0]["id"] == "norights"
    assert all(p["rights"]["evidence_url"].startswith("https://") for p in body["providers"])


def test_csp_admits_only_enabled_source_image_hosts(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    csp = make_client(settings).get("/").headers["Content-Security-Policy"]
    assert "https://archive.org https://*.archive.org" in csp
    csp = make_client(settings.model_copy(update={"providers_enabled": ["linux_distros"]})).get("/").headers[
        "Content-Security-Policy"]
    assert "archive.org" not in csp


# ------------------------------------------------------------------ settings / CLI


def test_blank_sources_file_env_uses_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("CLEARSTREAM_SOURCES_FILE_PATH", "")
    assert Settings().sources_file == tmp_path / "sources.json"
    monkeypatch.setenv("CLEARSTREAM_SOURCES_FILE_PATH", "/srv/custom.json")
    assert Settings().sources_file == Path("/srv/custom.json")


def test_cli_validate_sources(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("CLEARSTREAM_PROVIDERS_ENABLED", "example_pd")
    good = write_sources(tmp_path / "good.json", base_config())
    assert cli.main(["validate-sources", str(good)]) == 0
    assert json.loads(capsys.readouterr().out)["loaded"] == ["example_pd"]
    bad_cfg = copy.deepcopy(base_config())
    del bad_cfg["rights"]
    bad = write_sources(tmp_path / "bad.json", bad_cfg)
    assert cli.main(["validate-sources", str(bad)]) == 1
    assert "rights" in json.loads(capsys.readouterr().out)["rejected"][0]["reason"]
    assert cli.main(["validate-sources", str(tmp_path / "nope.json")]) == 1
    capsys.readouterr()
    # Default: bundled sources + <config>/sources.json (absent) are valid.
    assert cli.main(["validate-sources"]) == 0
