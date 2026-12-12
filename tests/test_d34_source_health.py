"""Day 34 (docs/SOURCES.md "Day 34: source health from Rackett"): Clearstream polls Rackett's /api/v2.0/health
every 5 min with a 5 s timeout, shows per-source health to the administrator on Connections, and alerts through
healthnotes + the host helper (once on failing, remind every 6 h, one recovered note; quiet for family members)."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import healthnotes, sourcehealth
from app.providers.catalog import CatalogConfig, CatalogProvider
from tests.test_accounts import create, member

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "deployment/host-helper/clearstream_helper.py"
UPDATE = ROOT / "deployment/host-helper/update_actions.py"
AGG_URL = "http://rackett:9117/api/v2.0/indexers/all/results/torznab"
SECRET = "SUPER-SECRET-TORZNAB-KEY-999"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_health_url_matches_only_rackett_aggregates() -> None:
    assert sourcehealth.health_url(AGG_URL) == "http://rackett:9117/api/v2.0/health"
    assert sourcehealth.health_url("https://idx.example/rackett/api/v2.0/indexers/all/results/torznab") == (
        "https://idx.example/rackett/api/v2.0/health"
    )
    assert sourcehealth.health_url("http://jackett:9117/api/v2.0/indexers/1337x/results/torznab") is None
    assert sourcehealth.health_url("ftp://rackett:9117/api/v2.0/indexers/all/results/torznab") is None
    assert sourcehealth.health_url("") is None


def test_rfc3339_nanoseconds_parse_to_utc() -> None:
    # Exact timestamp shape Rackett returns (9 fractional digits + +00:00 offset)
    ts = sourcehealth._when("2026-12-07T07:23:04.182671573+00:00")
    assert ts is not None and abs(ts - 1796628184.182671) < 0.001
    ts_z = sourcehealth._when("2026-12-07T07:23:04.12Z")
    assert ts_z is not None and abs(ts_z - 1796628184.12) < 0.001
    assert sourcehealth._when(None) is None
    assert sourcehealth._when("not-a-date") is None


def test_source_failing_thresholds_and_disabled_sources() -> None:
    now = 10_000.0
    base = {"enabled": True, "consecutive_failures": 3, "last_success": now - 1801}
    assert sourcehealth.source_failing(base, now) is True
    assert sourcehealth.source_failing({**base, "last_success": None}, now) is True
    assert sourcehealth.source_failing({**base, "last_success": now - 600}, now) is False  # succeeded 10 min ago
    assert sourcehealth.source_failing({**base, "consecutive_failures": 2}, now) is False  # under 3
    assert sourcehealth.source_failing({**base, "enabled": False, "last_success": None}, now) is False  # disabled


def test_poll_endpoint_failures_404_and_never_logs_api_key(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="app.sourcehealth")
    now = 1796630000.0
    responses: list[Any] = [
        httpx.Response(200, json={"sources": [
            {"id": "bitmagnet", "name": "Bitmagnet", "enabled": True, "status": "healthy",
             "last_success": "2026-12-07T07:23:04.182671573+00:00", "consecutive_failures": 0,
             "latency_ms": 500, "median_latency_ms": 549, "last_results": 6},
            {"id": "1337x", "name": "1337x", "enabled": True, "status": "failing",
             "last_success": None, "consecutive_failures": 3,
             "last_error": f"GET /search?apikey={SECRET} failed: challenge timed out",
             "latency_ms": 9600, "median_latency_ms": 12100, "last_results": 0},
            {"id": "disabled-src", "name": "Disabled", "enabled": False, "status": "failing",
             "last_success": None, "consecutive_failures": 9},
        ]}),
        httpx.ReadTimeout(f"timeout GET http://rackett:9117/api/v2.0/health?apikey={SECRET}"),
        httpx.ReadTimeout(f"timeout GET http://rackett:9117/api/v2.0/health?apikey={SECRET}"),
        httpx.Response(200, json={"sources": [
            {"id": "bitmagnet", "name": "Bitmagnet", "enabled": True, "status": "healthy",
             "last_success": "2026-12-07T07:50:00+00:00", "consecutive_failures": 0,
             "latency_ms": 200, "median_latency_ms": 300, "last_results": 10},
        ]}),
        httpx.Response(404, text="not found"),
    ]
    idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal idx
        assert request.url.path == "/api/v2.0/health"
        assert request.url.params.get("apikey") == SECRET
        nxt = responses[idx]
        idx += 1
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    async def run() -> list[tuple[bool, dict[str, Any] | None]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_rackett", name="Rackett", url=AGG_URL,
                                                           api_key=SECRET))
            state = SimpleNamespace(
                http=http,
                registry=SimpleNamespace(providers={provider.id: provider}, enabled=[provider.id]),
            )
            svc = sourcehealth.service(state)
            snaps = []
            for step in range(5):
                await svc.poll(now=now + step * 300)
                snaps.append((svc.failing(now=now + step * 300), svc.view(provider.id, now=now + step * 300)))
            return snaps

    snaps = asyncio.run(run())
    # 1. One failing source (1337x) triggers failing() and redacts any leaked apikey in last_error
    assert snaps[0][0] is True
    v0 = snaps[0][1]
    assert v0 is not None and v0["offered"] is True and v0["unreachable"] is False
    by_id = {r["id"]: r for r in v0["sources"]}
    assert by_id["bitmagnet"]["failing"] is False and by_id["bitmagnet"]["last_success"] is not None
    assert by_id["bitmagnet"]["latency_ms"] == 500 and by_id["bitmagnet"]["median_latency_ms"] == 549
    assert by_id["1337x"]["failing"] is True and SECRET not in (by_id["1337x"]["last_error"] or "")
    assert by_id["disabled-src"]["failing"] is False
    # 2. 1st timeout: misses=1 (not unreachable yet, though stale 1337x row still kept)
    assert snaps[1][1] is not None and snaps[1][1]["error"] == "timed out" and snaps[1][1]["unreachable"] is False
    # 3. 2nd consecutive timeout: unreachable=True, failing()=True
    assert snaps[2][0] is True and snaps[2][1] is not None and snaps[2][1]["unreachable"] is True
    # 4. Recovery: misses reset, healthy source -> failing()=False
    assert snaps[3][0] is False and snaps[3][1] is not None and snaps[3][1]["unreachable"] is False
    # 5. 404 (Jackett/Prowlarr): offered=False, never failing
    assert snaps[4][0] is False and snaps[4][1] is not None and snaps[4][1]["offered"] is False
    # Secret key never logged anywhere
    assert all(SECRET not in rec.getMessage() and SECRET not in str(rec.__dict__) for rec in caplog.records)


def test_source_health_is_admin_only_in_catalogs_and_system_status(authed: TestClient) -> None:
    state = authed.app.state.cs
    # Save a Rackett catalog and populate a failing reading
    assert authed.put("/api/catalogs", json={
        "id": "catalog_rackett", "name": "Rackett", "url": AGG_URL, "api_key": SECRET, "magnets": [],
    }).status_code == 204
    svc = sourcehealth.service(state)
    svc.readings["catalog_rackett"] = {
        "checked_at": 1796630000.0, "offered": True, "error": None, "misses": 0,
        "sources": [{"id": "1337x", "name": "1337x", "enabled": True, "status": "failing",
                     "last_success": None, "last_failure": 1796629900.0, "last_error": "timed out",
                     "consecutive_failures": 4, "latency_ms": 9500, "median_latency_ms": 11000, "last_results": 0}],
    }
    assert "source_failing" in healthnotes.kinds(state)
    # Admin sees storage_note and source_health on /api/catalogs
    admin_status = authed.get("/api/system/status").json()
    assert sourcehealth.NOTE in (admin_status["storage_note"] or "")
    cats = authed.get("/api/catalogs").json()
    rk = next(c for c in cats if c["id"] == "catalog_rackett")
    assert rk["source_health"]["sources"][0]["name"] == "1337x"
    assert rk["source_health"]["sources"][0]["failing"] is True
    # Family member never sees source_failing in /api/system/status and gets 403 on /api/catalogs
    create(authed)
    fam = member(authed)
    fam_status = fam.get("/api/system/status").json()
    assert sourcehealth.NOTE not in (fam_status["storage_note"] or "")
    assert fam.get("/api/catalogs").status_code == 403
    # #480 review bug 1 + nit 3: saving/replacing or deleting a catalog cancels old _typed tasks and clears readings
    old_prov = state.registry.providers["catalog_rackett"]
    cancelled = []

    class _FakeLoop:
        def is_closed(self) -> bool:
            return False

        def call_soon_threadsafe(self, fn: Any) -> None:
            fn()

    class _FakeTask:
        def done(self) -> bool:
            return False

        def get_loop(self) -> _FakeLoop:
            return _FakeLoop()

        def cancel(self) -> bool:
            cancelled.append(True)
            return True

    old_prov._typed[("admin", "1337x", (("q", "x"),), 12)] = [0.0, _FakeTask(), True]
    assert authed.delete("/api/catalogs/catalog_rackett").status_code == 204
    assert cancelled == [True] and old_prov._typed == {}
    assert svc.view("catalog_rackett") is None


def test_poll_streams_and_rejects_oversized_response() -> None:
    """#480 review nit 2: oversized /api/v2.0/health body is aborted mid-stream at MAX_BYTES."""
    chunks_yielded = 0

    class HugeStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal chunks_yielded
            for _ in range(20):
                chunks_yielded += 1
                yield b"x" * (64 * 1024)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=HugeStream())

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            provider = CatalogProvider(http, CatalogConfig(id="catalog_rackett", name="Rackett", url=AGG_URL,
                                                           api_key=SECRET))
            state = SimpleNamespace(
                http=http,
                registry=SimpleNamespace(providers={provider.id: provider}, enabled=[provider.id]),
            )
            svc = sourcehealth.service(state)
            await svc.poll(now=1796630000.0)
            return svc.view(provider.id, now=1796630000.0)

    view = asyncio.run(run())
    assert view is not None and view["error"] == "too large"
    assert chunks_yielded <= 6, f"should stop streaming right past MAX_BYTES, yielded {chunks_yielded} chunks"


def test_host_helper_alerts_once_reminds_every_6h_and_sends_one_recovered(tmp_path: Path) -> None:
    helper = _load(f"cs_helper_d34_{os.getpid()}", HELPER)
    ua = _load(f"cs_ua_d34_{os.getpid()}", UPDATE)
    ua.join(helper)

    # Validation: recovered_title and recovered_alert go together and only on alert-only rules
    assert helper.rule_errors(ua.NOTE_RULES) == []
    rule = next(r for r in ua.NOTE_RULES if r["name"] == "note-source-failing")
    assert helper.rule_errors([{**rule, "recovered_alert": ""}]) != []
    assert helper.rule_errors([{**rule, "action": "restart-app"}]) != []

    note_state: list[bool | None] = [True]
    helper.SIGNALS["app_note"] = lambda _reading, _cond: note_state[0]

    class FakeRunner:
        def __init__(self) -> None:
            self.notes: list[tuple[str, str]] = []

        def notify(self, title: str, message: str) -> None:
            self.notes.append((title, message))

    t0 = 1_796_630_000.0
    now = [t0]
    runner = FakeRunner()
    host = helper.Host(runner, helper.Store(tmp_path / "state"), clock=lambda: now[0])

    # Check 1 (t0): counting, no alert yet
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "counting"}
    assert runner.notes == []

    # Check 2 (t0+60): enters failing state -> alerts ONCE
    now[0] = t0 + 60.0
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "acted"}
    assert len(runner.notes) == 1 and "keeps failing" in runner.notes[0][0]

    # Inside 6 h cooldown: quiet
    for dt in (3600, 10800, 21000):
        now[0] = t0 + 60.0 + dt
        assert helper.watchdog(host, [rule])["note-source-failing"] in {"counting", "cooldown"}
    assert len(runner.notes) == 1

    # After 6 h (21600 s): reminds immediately on the first check past cooldown
    now[0] = t0 + 60.0 + 21600.0
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "acted"}
    assert len(runner.notes) == 2
    now[0] = t0 + 60.0 + 21660.0
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "counting"}
    assert len(runner.notes) == 2

    # Missing/stale health-notes.json (None) while alerting: does NOT send recovered
    note_state[0] = None
    now[0] += 60.0
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "ok"}
    assert len(runner.notes) == 2

    # Real recovery (False): sends ONE recovered note
    note_state[0] = False
    now[0] += 60.0
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "ok"}
    assert len(runner.notes) == 3 and "working again" in runner.notes[2][0]

    # Subsequent healthy checks: quiet
    now[0] += 60.0
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "ok"}
    assert len(runner.notes) == 3


def test_stale_notes_file_with_low_data_disk_never_sends_false_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """#480 review bug 3 + nit 4: a stale/absent health-notes.json while data disk is low must return None
    for source_failing (never False -> bogus 'working again'), and a real recovery logs 'fine again'."""
    import json

    helper = _load(f"cs_helper_d34_b3_{os.getpid()}", HELPER)
    ua = _load(f"cs_ua_d34_b3_{os.getpid()}", UPDATE)
    ua.join(helper)

    db = tmp_path / "clearstream.sqlite3"
    t0 = 1_796_630_000.0
    now = [t0]
    monkeypatch.setenv("CLEARSTREAM_HELPER_APP_DB", str(db))

    class LowDisk:
        f_bavail, f_frsize = 10, 4096  # way under DATA_FLOOR

    monkeypatch.setattr(ua.os, "statvfs", lambda _p: LowDisk())
    # Wire app_note to use our fake clock
    helper.SIGNALS["app_note"] = lambda reading, cond: ua.app_note(reading, cond, app_db=str(db), now=now[0])

    # Fresh file with source_failing up
    (tmp_path / ua.NOTES_FILE).write_text(json.dumps({"at": t0, "notes": [{"kind": "source_failing", "words": "x"}]}))
    rule = next(r for r in ua.NOTE_RULES if r["name"] == "note-source-failing")

    class FakeRunner:
        def __init__(self) -> None:
            self.notes: list[tuple[str, str]] = []

        def notify(self, title: str, message: str) -> None:
            self.notes.append((title, message))

    runner = FakeRunner()
    host = helper.Host(runner, helper.Store(tmp_path / "state"), clock=lambda: now[0])
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "counting"}
    now[0] = t0 + 60.0
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "acted"}
    assert len(runner.notes) == 1

    # Advance past NOTES_FRESH so health-notes.json is STALE while data disk is LOW
    now[0] = t0 + ua.NOTES_FRESH + 100.0
    assert ua.notes(str(db), now=now[0]) == {"data_disk_low"}
    assert ua.app_note(None, {"kind": "data_disk_low"}, app_db=str(db), now=now[0]) is True
    assert ua.app_note(None, {"kind": "source_failing"}, app_db=str(db), now=now[0]) is None
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "ok"}
    assert len(runner.notes) == 1, "stale health-notes.json with low data disk must NOT emit a false recovery"

    # Now write a fresh empty health-notes.json: real recovery emits ONE alert and logs 'fine again'
    capsys.readouterr()
    (tmp_path / ua.NOTES_FILE).write_text(json.dumps({"at": now[0], "notes": []}))
    assert helper.watchdog(host, [rule]) == {"note-source-failing": "ok"}
    assert len(runner.notes) == 2 and "working again" in runner.notes[1][0]
    assert "note-source-failing: fine again" in capsys.readouterr().out
