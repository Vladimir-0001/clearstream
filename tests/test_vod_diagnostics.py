"""Fault-injection controls for diagnostics, not a spontaneous production-422 reproduction.

No ffmpeg, network, real media, application lifespan or account operations.
"""

import asyncio
import json
import logging
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app import transcode, vod
from app import vod_diagnostics as diag
from app.logging_setup import JsonFormatter, RequestIdFilter, request_id_var
from app.routers.media import hls_file
from tests.test_vod_fragments import init_section, piece

SECRET = "SENTINEL-private-token-account-title-path-url-stderr"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, caplog):
    monkeypatch.setattr(diag, "_limiter", diag._Limiter())
    monkeypatch.setattr(vod, "_cache", OrderedDict())
    monkeypatch.setattr(vod, "_cache_size", 0)
    monkeypatch.setattr(vod, "_runs", OrderedDict())
    monkeypatch.setattr(vod, "_sessions", {})
    monkeypatch.setattr(transcode, "_stopped", OrderedDict())
    monkeypatch.setattr(transcode, "low_ended", lambda sid: False)
    caplog.set_level(logging.WARNING, logger=diag.__name__)


def session_run(tmp_path, monkeypatch):
    session = vod.VodSession(SECRET, tmp_path / SECRET, {"copy_video": False}, 0, tmp_path,
                             tuple(float(i * 6) for i in range(258)), 0.0, (),
                             token=SECRET, owner=SECRET, account=SECRET, media_id=123456789)
    proc = SimpleNamespace(returncode=None, encoder="cpu", stderr_tail=SECRET)
    run = vod._Run(252, tmp_path, proc, init=init_section(), high=255, tidied=251, paused=True)
    session.run = run
    data = piece(12.0, [0.0], 12.0)
    (tmp_path / "seg00254.m4s").write_bytes(data)
    monkeypatch.setattr(vod, "_scan", lambda s, r: None)
    monkeypatch.setattr(vod, "get", lambda sid: session)
    return session, run, data


async def route(session, name="init00254.mp4"):
    request = Request({"type": "http", "method": "GET", "path": "/synthetic", "headers": []})
    return await hls_file(session.id, name, request, None, "synthetic")


def events(caplog):
    return [r for r in caplog.records if r.name == diag.__name__]


@pytest.mark.anyio
@pytest.mark.parametrize(("control", "reason", "detail"), [
    ("short", "fragment_truncated", "Truncated movie fragment"),
    ("short_extended", "fragment_truncated", "Truncated movie fragment"),
    ("invalid", "fragment_invalid", "Invalid movie fragment"),
    ("init", "init_missing", "Missing movie initialization"),
    ("timing", "timing_invalid", "Invalid movie timing metadata"),
    ("limit", "fragment_limit", "This movie's bitrate exceeds the fragment limit"),
    ("empty", "media_empty", "This part of the movie could not be converted"),
    ("encoder", "encoder_failed", "This part of the movie could not be converted"),
    ("low_gpu", "low_unavailable", "The graphics card couldn't go on with the lower quality"),
    ("low_cpu", "low_unavailable", "The NAS couldn't keep up with the lower quality"),
    ("unknown", "unknown", SECRET),
])
async def test_fault_controls_map_real_raise_sites_and_preserve_http(tmp_path, monkeypatch, caplog,
                                                                   control, reason, detail):
    session, run, data = session_run(tmp_path, monkeypatch)
    if control == "short":
        data = b"bad"
    elif control == "short_extended":
        data = b"\x00\x00\x00\x01moof"
    elif control == "invalid":
        data = b"\x00\x00\x00\x04moof"
    elif control == "init":
        run.init = b"\x00\x00\x00\x08free"
    elif control == "timing":
        data = data.replace(b"tfdt", b"free")
    elif control == "limit":
        monkeypatch.setattr(vod, "MAX_FRAGMENT_BYTES", len(data))
    elif control == "empty":
        data = b""
    elif control == "encoder":
        run.high, run.proc.returncode = 251, 1
        monkeypatch.setattr(transcode, "ended_well", lambda *args: False)
    elif control.startswith("low_"):
        session.run = None
        session.info.update(quality="low", cpu_low=control == "low_cpu")
        monkeypatch.setattr(transcode, "low_ended", lambda sid: True)
    elif control == "unknown":
        async def fail(*args):
            raise transcode.TranscodeUnavailable(SECRET)
        monkeypatch.setattr(vod, "_generate", fail)
    (tmp_path / "seg00254.m4s").write_bytes(data)
    for _ in range(2):
        with pytest.raises(HTTPException) as caught:
            await route(session)
        assert caught.value.status_code == 422
        assert caught.value.detail == detail
        assert type(caught.value.__cause__) is transcode.TranscodeUnavailable
        assert caught.value.headers == ({transcode.QUALITY_HEADER: "auto"} if control.startswith("low_") else None)
    event, = events(caplog)
    assert event.reason == reason and event.fragment == 254 and event.request_kind == "init"
    assert event.exc_info is None and event.args == ()
    assert SECRET not in JsonFormatter().format(event)
    assert event.closed is False and not session.pending
    if control not in {"encoder", "low_gpu", "low_cpu", "unknown"}:
        assert event.media_bytes == len(data) and event.init_bytes == len(run.init)
        assert (event.run_start, event.run_high, event.run_tidied) == (252, 255, 251)
    else:
        assert event.media_bytes is None
    if control == "encoder":
        assert event.returncode == 1
    assert (session.id, 254) not in vod._cache


@pytest.mark.anyio
async def test_no_gpu_start_control_preserves_cause_and_hint(tmp_path, monkeypatch, caplog):
    session, _, _ = session_run(tmp_path, monkeypatch)
    session.run = None
    cause = transcode.NoFreeGpu(SECRET)

    async def encoders(*args):
        return ["cpu"]

    async def fail(*args):
        raise cause

    async def reserve(*args):
        pass

    monkeypatch.setattr(transcode, "encoders", encoders)
    monkeypatch.setattr(transcode.Conversion, "start", fail)
    monkeypatch.setattr(vod, "_reserve_run", reserve)
    low_ended = set()
    monkeypatch.setattr(transcode, "mark_low_ended", low_ended.add)
    monkeypatch.setattr(transcode, "low_ended", lambda sid: sid in low_ended)
    with pytest.raises(HTTPException) as caught:
        await route(session)
    assert caught.value.status_code == 422
    assert caught.value.detail == "The graphics card couldn't go on with the lower quality"
    assert caught.value.headers == {transcode.QUALITY_HEADER: "auto"}
    assert type(caught.value.__cause__) is transcode.TranscodeUnavailable
    assert caught.value.__cause__.__cause__ is cause
    assert events(caplog)[0].reason == "low_unavailable"


@pytest.mark.anyio
async def test_shared_failure_concurrency_and_request_kind(tmp_path, monkeypatch, caplog):
    session, _, _ = session_run(tmp_path, monkeypatch)
    failure = diag.unavailable(SECRET, diag.Reason.TIMING_INVALID)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def fail(*args):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        raise failure

    monkeypatch.setattr(vod, "_generate", fail)
    asks = [asyncio.create_task(vod.file(session, "seg00254.m4s")) for _ in range(8)]
    await entered.wait()
    release.set()
    results = await asyncio.gather(*asks, return_exceptions=True)
    assert all(result is failure for result in results) and calls == 1
    assert len(events(caplog)) == 1 and events(caplog)[0].request_kind == "media"
    # Init and media share the same private fragment/reason key.
    with pytest.raises(transcode.TranscodeUnavailable):
        await vod.file(session, "init00254.mp4")
    assert len(events(caplog)) == 1


@pytest.mark.anyio
async def test_healthy_conversion_cache_and_http_range_emit_nothing(tmp_path, monkeypatch, caplog):
    session, run, data = session_run(tmp_path, monkeypatch)
    expected = vod._movie_timestamps(run.init, data, 1512.0)
    response = await route(session)
    assert response.status_code == 200 and response.body == run.init
    response = await route(session, "seg00254.m4s")
    assert response.status_code == 200 and response.body == expected
    assert vod._first_times(run.init, response.body) == (1524.0, 1524.0)
    request = Request({"type": "http", "method": "GET", "path": "/synthetic",
                       "headers": [(b"range", b"bytes=0-0")]})
    response = await hls_file(session.id, "seg00254.m4s", request, None, "synthetic")
    assert response.status_code == 206 and response.body == expected[:1]
    assert not events(caplog) and not diag._limiter._keys


@pytest.mark.anyio
async def test_copy_empty_control_retries_once_and_success_is_not_a_rejection(tmp_path, monkeypatch, caplog):
    session, run, _ = session_run(tmp_path, monkeypatch)
    run.copy = True  # no GOP pieces: the existing one-time retry path
    starts = []

    async def start(s, index, asked=None):
        starts.append((index, asked))
        s.run = vod._Run(index, tmp_path, run.proc, init=run.init, high=255, tidied=index - 1,
                         keep=set(range(index, asked)) if asked is not None else set())
        return s.run

    monkeypatch.setattr(vod, "_start_run", start)
    response = await route(session)
    assert response.status_code == 200 and response.body == run.init
    assert starts == [(254, None)] and session.retried == {254}
    assert not events(caplog)


@pytest.mark.anyio
@pytest.mark.parametrize("closed", [False, True])
async def test_cancelled_generation_preserves_cancellation_or_closed_session_404(tmp_path, monkeypatch, caplog, closed):
    session, _, _ = session_run(tmp_path, monkeypatch)

    async def cancel(*args):
        session.closed = closed
        raise asyncio.CancelledError()

    monkeypatch.setattr(vod, "_generate", cancel)
    if closed:
        with pytest.raises(HTTPException) as caught:
            await route(session)
        assert caught.value.status_code == 404
    else:
        with pytest.raises(asyncio.CancelledError):
            await route(session)
    assert not events(caplog)


@pytest.mark.anyio
async def test_unknown_never_stringifies_and_logging_failure_preserves_exception(tmp_path, monkeypatch, caplog):
    session, _, _ = session_run(tmp_path, monkeypatch)

    class Unprintable(transcode.TranscodeUnavailable):
        def __str__(self):
            raise AssertionError("diagnostics must not stringify exceptions")

    failure = Unprintable(SECRET)
    failure._vod_failure = SECRET  # unrecognized metadata is also fixed unknown

    async def fail(*args):
        raise failure

    monkeypatch.setattr(vod, "_generate", fail)
    with pytest.raises(Unprintable) as caught:
        await vod.file(session, "init00254.mp4")
    assert caught.value is failure and events(caplog)[0].reason == "unknown"

    def broken(*args):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(diag, "rejected", broken)
    with pytest.raises(Unprintable) as caught:
        await vod.file(session, "init00254.mp4")
    assert caught.value is failure


def test_allowlisted_schema_and_context_redaction(tmp_path, monkeypatch, caplog):
    session, run, _ = session_run(tmp_path, monkeypatch)
    session.info.update(quality=SECRET, title=SECRET, url=SECRET)
    run.proc.encoder = SECRET
    run.proc.returncode = SECRET
    run.high = SECRET
    failure = diag.unavailable(SECRET, diag.Reason.TIMING_INVALID)
    failure.__cause__ = ValueError(SECRET)
    token = request_id_var.set(SECRET)
    request_filter = RequestIdFilter()
    caplog.handler.addFilter(request_filter)
    try:
        diag.rejected(session, 254, "init", failure)
        assert request_id_var.get() == SECRET
    finally:
        request_id_var.reset(token)
        caplog.handler.removeFilter(request_filter)
    record, = events(caplog)
    payload = json.loads(JsonFormatter().format(record))
    assert SECRET not in json.dumps(payload)
    assert payload["request_id"] == "-" and payload["quality"] == "auto"
    assert payload["encoder"] == "unknown" and payload["returncode"] is None and payload["run_high"] is None
    assert set(payload) == {"ts", "level", "logger", "msg", "request_id", "reason", "fragment", "request_kind",
                            "init_bytes", "media_bytes", "quality", "encoder", "run_start", "run_high", "run_tidied",
                            "copy", "returncode", "paused", "closed", "pending_count"}


def test_limiter_thread_concurrency_ttl_eviction_and_global_rate(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(diag.time, "monotonic", lambda: now[0])
    limiter = diag._Limiter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: limiter.allow(SECRET, 254, diag.Reason.UNKNOWN), range(100)))
    assert sum(results) == 1
    now[0] = 159.999
    assert not limiter.allow(SECRET, 254, diag.Reason.UNKNOWN)
    now[0] = 160.0
    assert limiter.allow(SECRET, 254, diag.Reason.UNKNOWN)
    allowed = sum(limiter.allow(SECRET, i, diag.Reason.MEDIA_EMPTY) for i in range(1000))
    assert allowed == diag.MAX_EVENTS - 1
    assert len(limiter._keys) == diag.MAX_KEYS and len(limiter._events) == diag.MAX_EVENTS
    assert (SECRET, 0, diag.Reason.MEDIA_EMPTY) not in limiter._keys
    assert not limiter.allow(SECRET, 254, diag.Reason.UNKNOWN), "global rate still holds after key eviction"
    now[0] = 220.0
    assert limiter.allow(SECRET, 254, diag.Reason.UNKNOWN)
    assert len(limiter._keys) == len(limiter._events) == 1


@pytest.mark.anyio
async def test_member_b_log_eviction_and_rate_limit_never_change_either_members_playback_work(
        tmp_path, monkeypatch, caplog):
    """Policy evidence: log stores hold sensitive private keys, but no response/work cache.

    Compare B cold with A/B/A at both caps=1. Count actual scans, media reads and
    timestamp validation, including after B evicts A's diagnostic key. Log output
    intentionally differs; member-visible output and media work must not.
    """
    sessions = {}
    for member in ("A", "B"):
        directory = tmp_path / member
        directory.mkdir()
        session, _, _ = session_run(directory, monkeypatch)
        session.id = f"private-session-{member}"
        session.account = f"private-account-{member}"
        (directory / "seg00254.m4s").write_bytes(b"bad")
        sessions[session.id] = session
    a, b = sessions.values()
    monkeypatch.setattr(vod, "get", sessions.get)
    monkeypatch.setattr(diag, "MAX_KEYS", 1)
    monkeypatch.setattr(diag, "MAX_EVENTS", 1)
    work = []
    original_read = Path.read_bytes
    original_timestamps = vod._movie_timestamps

    def scan(session, run):
        work.append(("scan", session.id))

    def read(path):
        work.append(("read", path))
        return original_read(path)

    def timestamps(init, media, offset):
        work.append(("timestamps", (init, media, offset)))
        return original_timestamps(init, media, offset)

    monkeypatch.setattr(vod, "_scan", scan)
    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(vod, "_movie_timestamps", timestamps)

    async def ask(session):
        before = len(work)
        request = Request({"type": "http", "method": "GET", "path": "/synthetic", "headers": []})
        with pytest.raises(HTTPException) as caught:
            await hls_file(session.id, "init00254.mp4", request, None, session.account)
        exc = caught.value
        assert type(exc.__cause__) is transcode.TranscodeUnavailable
        assert not session.pending and (session.id, 254) not in vod._cache
        return (exc.status_code, exc.detail, exc.headers), work[before:]

    cold_b = await ask(b)
    assert cold_b[0] == (422, "Truncated movie fragment", None)
    assert [kind for kind, _ in cold_b[1]] == ["scan", "scan", "read", "timestamps"]
    monkeypatch.setattr(diag, "_limiter", diag._Limiter())
    caplog.clear()
    first_a = await ask(a)
    a_state = (a.run, a.run.start, a.run.high, a.run.tidied, a.run.init, a.closed, set(a.retried))
    key_a = (a.id, 254, diag.Reason.FRAGMENT_TRUNCATED)
    assert list(diag._limiter._keys) == [key_a]
    assert await ask(b) == cold_b, "B still reads and validates its own bytes after A; no hit/join or changed error"
    assert (a.run, a.run.start, a.run.high, a.run.tidied, a.run.init, a.closed, set(a.retried)) == a_state
    assert key_a not in diag._limiter._keys, "B really evicted A's private log key at cap 1"
    assert len(diag._limiter._events) == 1
    assert await ask(a) == first_a, "eviction and the exhausted log budget leave A's next playback work unchanged"
    event, = events(caplog)  # only A's first diagnostic: the cap is shared, not claimed per member
    payload = JsonFormatter().format(event)
    assert all(session.id not in payload and session.account not in payload for session in (a, b))
    assert SECRET not in payload


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [transcode.TranscodePending("pending"), vod.StartLimited(7),
                                     transcode.HlsSessionNotFound("gone"), asyncio.TimeoutError()])
async def test_non_422_controls_keep_http_status_headers_and_no_event(tmp_path, monkeypatch, caplog, failure):
    session, _, _ = session_run(tmp_path, monkeypatch)

    async def fail(*args):
        raise failure

    monkeypatch.setattr(vod, "_generate", fail)
    with pytest.raises(HTTPException) as caught:
        await route(session)
    if isinstance(failure, transcode.HlsSessionNotFound):
        assert caught.value.status_code == 404 and caught.value.detail == "Playback session has ended"
    else:
        assert caught.value.status_code == 503
        assert caught.value.headers == {"Retry-After": "7" if isinstance(failure, vod.StartLimited) else "1"}
    assert not events(caplog)
