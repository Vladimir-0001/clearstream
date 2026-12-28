"""Day 31: Clearstream's own fuzzer in CI (docs/FUZZING.md). In the security set, so every pull request runs it.

1. ``test_fuzz_ci``: each harness in ``tests/fuzz/h_*.py``, CI mode: seed 31 and the harness's own fixed number of
   runs (no clock decides anything), from its seed corpus. A finding fails the test with its minimised reproducer
   (written to the test's tmp_path) and the command that replays it.
2. ``test_regression``: every reproducer under ``tests/fuzz/regressions/HARNESS/`` (each a finding fixed once) still
   passes its harness.
3. ``test_every_mutation_route_wants_csrf`` and ``test_every_route_wants_a_session``: the route table read the way
   the HTTP harness reads it, so a new route that forgets its CSRF or session dependency fails here at once, not
   only when the fuzzer happens to send it the right request.

The nightly deep run (scripts/fuzz/deep.sh, the Jetson) runs the same harnesses for hours from a growing corpus.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from tests.fuzz import engine
from tests.fuzz.h_http import NO_SESSION, PUBLIC_GET

REGISTRY = engine.load_all()
REGRESSIONS = [(name, path) for name in sorted(REGISTRY) for path in engine.regressions(name)]


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_fuzz_ci(name: str, tmp_path: Path) -> None:
    h = REGISTRY[name]
    result = engine.fuzz(h, seed=31, mode="ci")
    if result.skipped:
        pytest.skip(result.skipped)
    said = []
    for f in result.findings.values():
        path = engine.save_finding(f, tmp_path)
        text = f.summary if len(f.summary) < 1800 else f"{f.summary[:500]}\n  ...\n{f.summary[-1300:]}"
        said.append(f"{f.signature}\n  {text}\n  reproducer: {path}\n  replay: python -m tests.fuzz.run "
                    f"--replay {path} --harness {name}\n  then copy it to tests/fuzz/regressions/{name}/ with the fix")
    assert not said, f"{name}: {len(said)} finding(s) in {result.runs} runs:\n" + "\n".join(said)
    assert result.runs == h.ci_runs, (result.runs, h.ci_runs)


@pytest.mark.parametrize(("name", "path"), REGRESSIONS, ids=[f"{n}/{p.stem}" for n, p in REGRESSIONS])
def test_regression(name: str, path: Path) -> None:
    h = REGISTRY[name]
    why = h.needs() if h.needs else None
    if why:
        pytest.skip(why)
    if h.setup:
        h.setup()
    try:
        with engine.memory_cap(h.memory_mb):
            exc = engine.run_one(h, path.read_bytes())
    finally:
        if h.teardown:
            h.teardown()
    assert exc is None, f"{path.name} fails again: {type(exc).__name__}: {exc}"


def test_regressions_have_their_notes() -> None:
    """Each reproducer keeps the note saying what it found (``ID.txt``), and no harness's folder is orphaned."""
    for folder in engine.REGRESSIONS.iterdir() if engine.REGRESSIONS.is_dir() else []:
        assert folder.name in REGISTRY, f"tests/fuzz/regressions/{folder.name}: no such harness"
        for repro in folder.glob("*.bin"):
            assert repro.with_suffix(".txt").is_file(), f"{repro}: no note"


def _needs(client: TestClient) -> dict[tuple[str, str], set[str]]:
    from tests.fuzz import h_http

    class Fake:
        app = client.app

    return {(r["method"], r["path"]): r["needs"] for r in h_http._App._routes(Fake())}  # type: ignore[arg-type]


def test_every_mutation_route_wants_csrf(client: TestClient) -> None:
    missing = [f"{m} {p}" for (m, p), needs in _needs(client).items()
               if m != "GET" and "csrf" not in needs and (m, p) not in NO_SESSION]
    assert not missing, f"a route that changes something without require_csrf: {missing}"


def test_every_route_wants_a_session(client: TestClient) -> None:
    routes = {(r.path, m) for r in client.app.routes if isinstance(r, APIRoute) for m in r.methods - {"HEAD"}}
    needs = _needs(client)
    open_ = sorted(f"{m} {p}" for p, m in routes
                   if "session" not in needs[(m, p)] and (m, p) not in NO_SESSION and p not in PUBLIC_GET)
    assert not open_, f"routes that answer without a session (add the dependency, or list them as public): {open_}"


# ----- 4. the HTTP findings, by hand: a fuzz program's bytes mean another request once a route is added, so these are
# written out (docs/FUZZING.md "Adding a finding")


def test_d31_a_number_past_64_bits_in_a_path_is_a_quiet_422(authed: TestClient, caplog) -> None:
    """Fuzzer, day 31 (P2): /api/media/99999999999999999999/... overflowed SQLite's INTEGER, a 500 and a traceback on
    every route that takes a media id (and a device's or a download's), for any signed-in account."""
    import logging

    caplog.set_level(logging.INFO)
    quiet = TestClient(authed.app, raise_server_exceptions=False)
    quiet.cookies, quiet.headers = authed.cookies, authed.headers
    big = "99999999999999999999"
    for method, url in (("GET", f"/api/media/{big}"), ("GET", f"/api/media/{big}/hls"),
                        ("GET", f"/api/media/{big}/credits"), ("POST", f"/api/media/{big}/health/check"),
                        ("POST", f"/api/media/{big}/health/played/confirm"), ("GET", f"/api/playback/{big}"),
                        ("DELETE", f"/api/auth/devices/{big}"), ("POST", f"/api/torrents/{big}/resume")):
        resp = quiet.request(method, url)
        assert resp.status_code in (404, 422), f"{method} {url}: {resp.status_code}"
    assert not [r for r in caplog.records if r.exc_info or r.levelno >= logging.ERROR], "no traceback"


def test_an_overflow_that_is_not_sqlite_s_stays_a_500(authed: TestClient) -> None:
    """The merge desk's review: the app-wide OverflowError handler turned every overflow into a quiet 422, so a server
    bug (int(inf) from a probe, a date past its range) no longer alerted. Only SQLite's INTEGER overflow is the
    request's mistake."""
    def boom() -> None:
        raise OverflowError("cannot convert float infinity to integer")

    authed.app.add_api_route("/api/__desk_overflow", boom)
    quiet = TestClient(authed.app, raise_server_exceptions=False)
    quiet.cookies, quiet.headers = authed.cookies, authed.headers
    assert quiet.get("/api/__desk_overflow").status_code == 500


def test_d31_a_range_of_5000_digits_is_no_500(authed: TestClient, media_root: Path) -> None:
    """Fuzzer, day 31 (P2): Python's int() refuses more than 4,300 digits, so one Range header was a 500."""
    authed.app.state.cs.indexer.scan()
    media = authed.get("/api/media").json()
    first = (media.get("items", media) if isinstance(media, dict) else media)[0]["id"]
    quiet = TestClient(authed.app, raise_server_exceptions=False)
    quiet.cookies, quiet.headers = authed.cookies, authed.headers
    for spec in ("bytes=" + "1" * 5000 + "-", "bytes=-" + "9" * 5000, "bytes=٣-"):
        resp = quiet.get(f"/api/media/{first}/stream", headers={"Range": spec.encode()})
        assert resp.status_code in (200, 206, 416), (spec[:20], resp.status_code)
    assert quiet.get(f"/api/media/{first}/stream", headers={"Range": "bytes=0-9"}).status_code == 206  # guard


def test_d31_the_gate_reads_a_bad_range_as_none(tmp_path: Path) -> None:
    """Fuzzer, day 31 (P2): the partial-file gate's own Range reading raised on "bytes=x-" (a traceback per request)
    and answered "bytes=5-2" with a negative Content-Length."""
    import asyncio

    import httpx

    from app.partial import HAVE, Gate, PartialFile, Pieces

    data = bytes(range(256)) * 4
    path = tmp_path / "film.mkv"
    path.write_bytes(data)

    class Full:
        async def piece_states(self, _hash: str) -> list[int]:
            return [HAVE]

    async def scenario() -> None:
        gate = Gate(Pieces(Full()))
        url = await gate.url(PartialFile("a" * 40, 0, path, len(data), 0, 1024))
        async with httpx.AsyncClient() as client:
            for spec, want in (("bytes=x-", 200), ("bytes=5-2", 416), ("bytes=" + "1" * 30 + "-", 200),
                               ("bytes=0-9", 206)):
                resp = await client.get(url, headers={"Range": spec}, timeout=30)
                assert resp.status_code == want, (spec, resp.status_code)
                if want == 200:
                    assert resp.content == data
        await gate.close()

    asyncio.run(scenario())


def test_d31_the_deep_run_is_capped_and_never_root() -> None:
    """scripts/fuzz/deep.sh (the Jetson's nightly run): the card's caps, CI's pinned image, no network, read-only,
    the ssh user's uid, the whole run's budget (run.py --budget) and a backstop deadline 15 min past it; and it refuses
    a memory cap above 4g."""
    import os
    import subprocess

    script = Path(__file__).resolve().parents[1] / "scripts" / "fuzz" / "deep.sh"
    env = {**os.environ, "FZ_DRY_RUN": "1"}
    out = subprocess.run(["bash", str(script), "--hours", "1", "--memory", "4g", "release-names"], env=env,  # noqa: S603, S607
                         capture_output=True, text=True, check=True, timeout=60).stdout
    for needed in ("--network none", "--read-only", "--memory 4g --memory-swap 4g", "--cpu-shares 256",
                   '--user "$(id -u):$(id -g)"', "--cap-drop ALL", "image='sha256:", "flock -n 9", "timeout",
                   "--mode deep --budget 3600 --out /state release-names",
                   "--kill-after 30 4500 sh"):  # day 32: run.py keeps to the budget; the timeout is a backstop
        assert needed in out, needed
    refused = subprocess.run(["bash", str(script), "--memory", "8g"], env=env, capture_output=True, text=True,  # noqa: S603, S607
                             timeout=60)
    assert refused.returncode == 2 and "4g" in refused.stderr


def test_a_deadline_the_harness_swallowed_is_still_a_hang():
    """2026-12-25: the engine's watchdog raises Hang in the main thread; a TestClient with
    ``raise_server_exceptions=False`` caught it and made up an empty 500, which the HTTP harness reported as a 5xx with
    no traceback (POST /api/media/{id}/health/check, once in 250 runs at load 13-18). The run is a Hang, said so."""
    import asyncio

    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    async def slow(request):
        await asyncio.sleep(30)  # never reached: the deadline stops the request first
        return PlainTextResponse("late")

    made_up = []

    def func(data: bytes) -> None:
        client = TestClient(Starlette(routes=[Route("/", slow)]), raise_server_exceptions=False)
        resp = client.get("/")  # not entered: the request's own portal, cancelled when the Hang leaves it
        made_up.append((resp.status_code, resp.text))
        raise AssertionError(f"5xx: {resp.status_code} {resp.text!r}")  # what a harness's check raises

    h = engine.Harness(name="swallow", func=func, targets=(), deadline=1.0)
    exc = engine.run_one(h, b"")
    assert made_up == [(500, "")]  # the made-up answer the fuzzer reported
    assert isinstance(exc, engine.Hang) and "AssertionError" in str(exc), exc


def test_a_hang_that_lands_in_a_weakref_callback_still_stops_the_run():
    """CI 6324: the watchdog's Hang landed while the main thread ran a weakref callback; Python swallowed it as
    unraisable and the one-shot timer let the run sleep on for 30 s. Here the deadline lands in such a callback on
    purpose: the run still stops at about the deadline, and the swallowed Hang is no unraisable warning (pytest's
    filterwarnings makes one an error)."""
    import time
    import weakref

    class Thing:
        pass

    reached = []

    def func(data: bytes) -> None:
        thing = Thing()
        ref = weakref.ref(thing, lambda _: time.sleep(30))  # the deadline lands in here
        del thing  # runs the callback now, in this (main) thread
        assert ref() is None
        reached.append("after the callback")
        time.sleep(30)  # never finished: the watchdog fires again here
        reached.append("slept on")

    h = engine.Harness(name="weakref", func=func, targets=(), deadline=1.0)
    exc = engine.run_one(h, b"")
    assert isinstance(exc, engine.Hang), exc  # before the fix: None, after the full 30 s sleep
    assert reached == ["after the callback"], "the swallowed Hang let the run go on"
