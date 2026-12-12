"""Shared test helpers (day 3, teams' day-2 wishes; docs/SANDBOX.md "Test helpers"). Not a test file itself.

1. ``reset_playback()``, behind the ``fresh_playback`` fixture in conftest.py: forgets the playback modules' global
   state (native VOD, event-HLS and progressive sessions, their per-account records, probe caches, the module
   semaphores that limit how many run at once). Two day-2 teams each wrote their own partial reset, and a session
   left by one test belongs to its client's event loop, which is closed by the next test.
2. ``on_app_loop(client, scenario)``: concurrent requests to one app on one event loop. A TestClient runs the app on
   its own loop in a portal thread, and every ``TestClient(app)`` (``tests.test_accounts.member``) starts another one.
   Requests from two clients then run on two loops, which the app's loop-bound state (semaphores, the reaper,
   sessions) can't share; teams worked around it with threads and a third client. ``scenario`` runs as a coroutine on
   the loop of ``client`` itself, with an httpx AsyncClient over ASGI into the same app, signed in as any client.
3. Day 16 (docs/SANDBOX.md "Day 16"): ``app_js_constants(*names)``, app.js's numeric constants read from its source,
   the same reading as tests/player_harness.js ``appConstants`` (the switch timings live in app.js and transcode.py).
4. Day 17 tools 2 (docs/SANDBOX.md "Day 17: tools 2"): ``is_host_probe(request)``, the one filter for the App
   Directory watcher's ``GET /`` on a test's own listener (its user agent, or a raw connection's first bytes).
5. Day 22 (docs/SANDBOX.md "Day 22"): ``screen(client)`` / ``Screen``, another client of a running app (a second
   sign-in, a TV) that never starts or shuts down the app's lifespan.
6. Day 22: ``subprocesses_closed()``, awaited at the end of a test's own loop (``asyncio.run``) that ran a child.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, ClassVar, TypeVar

import anyio.from_thread
import httpx
from fastapi.testclient import TestClient

from app import partial, transcode, vod
from app.routers import media

T = TypeVar("T")

# ----- 1. playback state

PLAYBACK_MODULES = (vod, transcode, partial, media)
# Module-level names that hold a task (the reapers) or a count, and their value with nothing running.
# Day 19 tools 2: transcode's CPU record (docs/STREAMING.md "Day 19: server"): the learned cost scale and the last CPU
# low that fell behind, at their import values; its usage samples are a deque, cleared below.
_SCALARS = {vod: {"_reaper": None, "_starting": 0, "_cache_size": 0},
            transcode: {"_hls_reaper": None, **{n: getattr(transcode, n) for n in ("_cpu_scale", "_cpu_slow")
                                                if hasattr(transcode, n)}}}


def _state_names(module: Any) -> dict[str, Any]:
    """The module's private, lower-case globals that hold state: containers and asyncio primitives. Constants are
    upper case, and compiled patterns, tuples, functions and classes are left alone."""
    kinds = (dict, list, set, deque, OrderedDict, asyncio.Semaphore, asyncio.Lock, asyncio.Event)
    return {name: value for name, value in vars(module).items()
            if name.startswith("_") and not name.startswith("__") and name[1:2].islower() and isinstance(value, kinds)}


# Taken at import, before any test ran: what each semaphore allowed (vod's index slots, transcode's conversions),
# and which containers were empty then. Only those are cleared: a lower-case table filled at import is
# configuration, not state.
_LIMITS = {(m.__name__, n): v._value for m in PLAYBACK_MODULES for n, v in _state_names(m).items()
           if isinstance(v, asyncio.Semaphore)}
_STATE = {m: [n for n, v in _state_names(m).items() if not isinstance(v, dict | list | set | deque) or not v]
          for m in PLAYBACK_MODULES}


def reset_playback() -> list[str]:
    """Forget every session and record of the playback modules and give the limits back; returns what was reset
    (``module.name``), so a test can check its own module is covered. It forgets, it doesn't stop: an encoder a
    route test left runs on that client's loop, which TestClient's exit already shut down (its lifespan stops
    sessions), and an unreaped pid may belong to another process by now."""
    done = []
    for module in PLAYBACK_MODULES:
        short = module.__name__.rsplit(".", 1)[-1]
        for name in _STATE[module]:
            value = getattr(module, name, None)
            if isinstance(value, asyncio.Semaphore):
                # A semaphore binds to the loop that first waits on it; a fresh one for the next test's loop.
                setattr(module, name, asyncio.Semaphore(_LIMITS[(module.__name__, name)]))
            elif isinstance(value, asyncio.Lock | asyncio.Event):
                setattr(module, name, type(value)())
            elif isinstance(value, dict | list | set | deque):  # a deque keeps its maxlen (day 19 tools 2)
                value.clear()
            else:
                continue  # gone from the module since import
            done.append(f"{short}.{name}")
        for name, empty in _SCALARS.get(module, {}).items():
            if hasattr(module, name):
                setattr(module, name, empty)
                done.append(f"{short}.{name}")
    return done


# ----- 2. concurrent route requests on one event loop


class AppRequests:
    """Requests into the app on the loop that serves it. Each call takes ``as_``: the TestClient whose sign-in
    (cookies and CSRF header) it carries; by default the client ``on_app_loop`` was given."""

    def __init__(self, http: httpx.AsyncClient, default: TestClient) -> None:
        self.http, self.default = http, default

    @staticmethod
    def signin(client: TestClient) -> dict[str, str]:
        headers = {k: v for k, v in client.headers.items() if k.lower() == "x-csrf-token"}
        jar = "; ".join(f"{c.name}={c.value}" for c in client.cookies.jar)
        return headers | ({"cookie": jar} if jar else {})

    async def request(self, method: str, url: str, *, as_: TestClient | None = None, **kw: Any) -> httpx.Response:
        headers = self.signin(as_ or self.default) | dict(kw.pop("headers", None) or {})
        return await self.http.request(method, url, headers=headers, **kw)

    async def get(self, url: str, **kw: Any) -> httpx.Response:
        return await self.request("GET", url, **kw)

    async def post(self, url: str, **kw: Any) -> httpx.Response:
        return await self.request("POST", url, **kw)

    def start(self, method: str, url: str, **kw: Any) -> asyncio.Task[httpx.Response]:
        """Send a request without waiting for it: await the task later (``until`` something it does is seen)."""
        return asyncio.create_task(self.request(method, url, **kw))

    async def gather(self, *calls: tuple[str, str] | tuple[str, str, dict[str, Any]]) -> list[httpx.Response]:
        """Several requests at once: ``("GET", url)`` or ``("GET", url, {"as_": phone, ...})``, answers in order."""
        return list(await asyncio.gather(*(self.request(c[0], c[1], **(c[2] if len(c) > 2 else {}))  # type: ignore[misc]
                                           for c in calls)))


async def until(predicate: Callable[[], Any], timeout: float = 5.0, step: float = 0.01) -> Any:  # noqa: ASYNC109
    """Yield to the loop until ``predicate()`` is truthy (a request got as far as something the test can see);
    returns its value, or raises TimeoutError."""
    deadline = time.monotonic() + timeout
    while not (value := predicate()):
        if time.monotonic() > deadline:
            raise TimeoutError(f"not seen within {timeout} s: {getattr(predicate, '__name__', predicate)}")
        await asyncio.sleep(step)
    return value


# Day 8 (docs/SANDBOX.md "Day 8: the open flakes"): a test's deadline for something that does happen, on a host whose
# root SSD stalls for up to 29 s. A wait that ends when the thing happens costs nothing on a quick host.
PATIENT = 60.0


def wait_until(predicate: Callable[[], Any], timeout: float = PATIENT, step: float = 0.01) -> Any:
    """``until`` for a test outside an event loop (beside a TestClient): sleeps until ``predicate()`` is truthy and
    returns its value; at the deadline returns the last (falsy) value, so the test's own assert says what was seen."""
    deadline = time.monotonic() + timeout
    while not (value := predicate()) and time.monotonic() < deadline:
        time.sleep(step)
    return value


def on_app_loop(client: TestClient, scenario: Callable[[AppRequests], Awaitable[T]], timeout: float = 60) -> T:
    """Run ``scenario(requests)`` on the event loop of ``client``'s app (the TestClient must be entered, as the
    conftest fixtures' are) and return its result. Responses are read whole, so not for an endless stream."""
    portal = getattr(client, "portal", None)
    if portal is None:
        raise RuntimeError("on_app_loop needs an entered TestClient (the conftest fixtures enter theirs)")

    async def run() -> T:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url=str(client.base_url)) as http:
            return await asyncio.wait_for(scenario(AppRequests(http, client)), timeout)

    return portal.call(run)


# ----- 3. app.js's numbers (day 16)

APP_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "app.js"


def app_js_constants(*names: str, text: str | None = None) -> dict[str, float]:
    """app.js's numeric constants by name (``const A = 1, B = 2.5;``), as tests/player_harness.js ``appConstants``
    reads them: each set once to a plain number, else AssertionError naming it. Ints stay ints."""
    text = APP_JS.read_text(encoding="utf-8") if text is None else text
    out: dict[str, float] = {}
    for name in names:
        found = re.findall(rf"\b{re.escape(name)} = (-?[\d_]*\.?[\d_]+)\s*[,;\n]", text)
        assert len(found) == 1, f"app.js sets {name} once, to a plain number (found {len(found)})"
        number = found[0].replace("_", "")
        out[name] = float(number) if "." in number else int(number)
    return out


# ----- 4. the host's App Directory probes (day 17 tools 2)

# The watcher (app-directory/app/src/net.js httpProbe) sends every new listener in an agent session one `GET /` with
# its own user agent, about a second after it appears (91 bytes as sent; docs/SANDBOX.md "Day 16").
HOST_PROBE_AGENT = "appdir-probe"
HOST_PROBE_REQUEST = b"GET / HTTP/1.1\r\nuser-agent: appdir-probe\r\nHost: 127.0.0.1:PORT\r\nConnection: close\r\n\r\n"


def is_host_probe(request: Any) -> bool:
    """Whether a request on a test's own listener is the App Directory watcher's probe, so a test that counts
    requests, connections or bytes leaves it out. ``request`` is an http.server handler's ``headers`` (or any mapping
    of headers), or a raw connection's first bytes: then ``GET / HTTP/1.x`` or the watcher's user agent marks it,
    so a raw listener's own clients must not open with ``GET /``."""
    if isinstance(request, bytes | bytearray | memoryview):
        first = bytes(request)
        return first.startswith(b"GET / HTTP/1.") or f"user-agent: {HOST_PROBE_AGENT}".encode() in first.lower()
    agent = request.get("User-Agent")
    if agent is None:  # a plain dict: header names as sent
        agent = next((v for k, v in request.items() if str(k).lower() == "user-agent"), None)
    return str(agent or "").strip().lower() == HOST_PROBE_AGENT


# ----- 5. another screen on a running app (day 22)


class Screen(TestClient):
    """Another client of a test's running app (a second sign-in, a TV) that never runs the app's lifespan.

    Entering a second ``TestClient`` on the same app started the app again, and its exit shut the app down under the
    test's own client: qBittorrent's and the catalog's HTTP clients closed, the database pool closed. qBittorrent's
    1 s read cache hid it until a slow host (CI) asked again more than a second later: "Cannot send a request, as
    the client has been closed" (day 21's d16 flake, docs/SANDBOX.md "Day 22"). Made by ``screen(client)``, a Screen
    runs its requests on that entered client's event loop, the app's one loop as in production (day 37; before, a
    portal thread of its own: "attached to a different loop" when it awaited a qBittorrent read the app's loop had
    started, CI 4827, 5343, 5279; tests/test_d37_screens.py). Made of a bare app, or of a client not entered, it
    runs its own loop from ``__enter__`` to ``__exit__``. conftest.py fails a test that enters a second plain
    TestClient on a running app."""

    _screen_stack: contextlib.ExitStack | None = None
    open_screens: ClassVar[list[Screen]] = []  # conftest exits what a test left entered (its portal thread kept pytest alive at exit)

    def __enter__(self) -> Screen:
        if self.portal is None:
            self._screen_stack = contextlib.ExitStack()
            self.portal = self._screen_stack.enter_context(
                anyio.from_thread.start_blocking_portal(**self.async_backend))
            Screen.open_screens.append(self)
        return self

    def __exit__(self, *exc: object) -> None:
        stack, self._screen_stack, self.portal = self._screen_stack, None, None
        if self in Screen.open_screens:
            Screen.open_screens.remove(self)
        if stack is not None:
            stack.close()
        self.close()


def screen(client: TestClient, **kwargs: Any) -> Screen:
    """A ``Screen`` of ``client``'s app, entered: ``TestClient(client.app, **kwargs)`` as the old helpers made it, on
    ``client``'s own event loop (its portal) while ``client`` is entered."""
    other = Screen(client.app, **kwargs)
    other.portal = client.portal  # None (a client not entered): the Screen starts a loop of its own
    return other.__enter__()


def admin_search(client: TestClient, params: dict[str, str]) -> list[dict[str, Any]]:
    """Day 32 (docs/FAMILY-SAFE.md): ``/api/search`` is the administrator's alone. A test that needs a source's result
    for a member's add asks as the administrator, on another screen of the member's own app (a result's download
    token is the app's, so the member's add works with it as before)."""
    from tests.conftest import ADMIN_PASSWORD

    admin = screen(client)
    signed = admin.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert signed.status_code == 200, signed.text
    answer = admin.get("/api/search", params=params)
    assert answer.status_code == 200, answer.text
    return list(answer.json()["results"])


# ----- 6. a test's own loop ends after its child processes (day 22)


async def subprocesses_closed(timeout: float = 2.0) -> None:  # noqa: ASYNC109
    """Wait (up to ``timeout``) until this loop's subprocess transports have closed. On Python 3.10 (the checkout's
    .venv) ``Process.wait()`` returns at the child's exit, before the loop has read its pipes' ends; 3.12 (CI,
    production) waits for them. A test whose ``asyncio.run`` ends right after a read (an ffmpeg window read that
    stopped reading stderr early) then left an open transport that garbage collection freed after the loop had
    closed: pytest's unraisable "Event loop is closed" in whichever later test it fell in (docs/SANDBOX.md "Day 22")."""
    import gc
    from asyncio.base_subprocess import BaseSubprocessTransport

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline and any(isinstance(o, BaseSubprocessTransport) and o._loop is loop  # noqa: ASYNC110
                                         for o in gc.get_objects()):
        await asyncio.sleep(0.01)


def run_settled(coro: Awaitable[T]) -> T:
    """``asyncio.run(coro)``, and before its loop ends: the subtitle reads it left running (a ``vtt`` ask's whole-file
    read, a window read) cancelled, as ``asyncio.run`` itself would, then every child's transport closed
    (``subprocesses_closed``). Day 22: test_d21_subtitles's finished-film test left its whole read's ffmpeg so."""
    async def settled() -> T:
        try:
            return await coro
        finally:
            from app import subtitles

            here = asyncio.get_running_loop()
            left = [t for t in (*subtitles._window_tasks, *subtitles._inflight.values())
                    if not t.done() and t.get_loop() is here]
            for task in left:
                task.cancel()
            await asyncio.gather(*left, return_exceptions=True)
            await subprocesses_closed()

    return asyncio.run(settled())
