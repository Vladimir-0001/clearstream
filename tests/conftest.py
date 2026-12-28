"""Test fixtures: isolated temp volumes, a fake qBittorrent Web API and mocked upstream sources."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import gpu, security
from app.config import Settings
from app.main import build_state, create_app
from app.security import hash_password
from tests import leakguard

# Sign-in pads a stored hash cheaper than today's scrypt cost up to it (PT-17); the test administrator's hash below is
# 2^12 so the suite stays fast. tests/test_security_d7.py checks the padding at the real cost.
security.PAD_N = 2**12

# Day 22 (docs/SANDBOX.md "Day 22"): one running lifespan per app. A second plain TestClient entered on a running app
# started it again, and its exit shut the app down under the test's own client (qBittorrent's and the catalog's
# clients closed, the database pool closed): day 21's d16 CI flake. tests.helpers.screen(client) is the second screen
# that never does; entering another plain one fails the test here, at the line that does it.
_running: weakref.WeakKeyDictionary[Any, weakref.ref[TestClient]] = weakref.WeakKeyDictionary()
_plain_enter, _plain_exit = TestClient.__enter__, TestClient.__exit__


def _enter_once(self: TestClient) -> TestClient:
    holder = _running.get(self.app)
    if holder is not None and holder() not in (None, self):
        raise AssertionError("a second TestClient entered on a running app: its exit shuts the app down under the "
                             "first one. Use tests.helpers.screen(client) for another screen (docs/SANDBOX.md "
                             "\"Day 22\")")
    entered = _plain_enter(self)
    _running[self.app] = weakref.ref(self)
    return entered


def _exit_once(self: TestClient, *exc: Any) -> Any:
    holder = _running.get(self.app)
    if holder is not None and holder() is self:
        del _running[self.app]
    return _plain_exit(self, *exc)


TestClient.__enter__ = _enter_once  # type: ignore[method-assign]
TestClient.__exit__ = _exit_once  # type: ignore[method-assign]

# Day 37 (docs/CI.md "Day 37: the leaked-transport guard"): a subprocess transport left open on a test's closed loop
# is closed after that test and named (LEAKED-TRANSPORT <nodeid> ...), instead of failing a later test's setup.
leakguard.install()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    yield
    leakguard.report(item.nodeid)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    """CI 6324 (docs/CI.md "the host helper's slow readings outlived their test"): the helper's "slow-readings"
    thread saves into the test's tmp_path, which a passed test's teardown deletes (retention "failed"); a save still
    running then failed in the background. Here, before any fixture teardown, the test waits for those threads, and
    one still running after PATIENT fails the test that started it."""
    try:
        return (yield)
    finally:
        from tests.helpers import PATIENT

        deadline = time.monotonic() + PATIENT
        for thread in [t for t in threading.enumerate() if t.name == "slow-readings"]:
            thread.join(max(0.0, deadline - time.monotonic()))
            assert not thread.is_alive(), f"the helper's slow readings still ran {PATIENT:g} s after the test"

ADMIN_PASSWORD = "correct-horse-battery-staple"
# CI Turbo Slice 1: hash the test admin password once per worker instead of running scrypt(2**12) in every test.
_ADMIN_PASSWORD_HASH = hash_password(ADMIN_PASSWORD, n=2**12)
FAKE_QBIT_USER = "qbit-user"
FAKE_QBIT_PASS = "qbit-test-password"  # test-only fixture value, not a real credential


@pytest.fixture
def fixture_account_cost() -> Iterator[None]:
    """Opt in only where accounts are setup. Keep real salts, verification and login writes.
    Match the upgrade threshold so signing in does not introduce a spurious rehash.
    Cost, upgrade and padding tests must run without this fixture.
    """
    # Keep the test's own monkeypatch teardown in its original order relative to client shutdown.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(security, "hash_password", partial(security.hash_password, n=security.PAD_N))
        patch.setattr(security, "SCRYPT_N", security.PAD_N)
        yield


def bencode(value: Any) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        items = sorted((k.encode() if isinstance(k, str) else k, v) for k, v in value.items())
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise TypeError(type(value))


def make_torrent(name: str = "ubuntu-24.04-desktop-amd64.iso", length: int = 1024) -> bytes:
    return bencode({
        "announce": "https://torrent.ubuntu.com/announce",
        "info": {"name": name, "length": length, "piece length": 16384, "pieces": b"\x00" * 20},
    })


def info_hash_of(torrent: bytes) -> str:
    start = torrent.index(b"4:info") + len(b"4:info")
    return hashlib.sha1(torrent[start:-1]).hexdigest()  # noqa: S324 - BitTorrent v1 requires SHA-1


class FakeQbit:
    """In-memory emulation of the qBittorrent v2 Web API surface Clearstream uses."""

    def __init__(self, *, legacy: bool = False) -> None:
        self.legacy = legacy  # qBittorrent 4.x: pause/resume instead of stop/start
        self.sid = "fake-sid-1"
        self.logins = 0
        self.added: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.torrents: dict[str, dict[str, Any]] = {}
        self.fail_with: Exception | None = None
        self.expire_next = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Day 27: a subclass's own ``handler`` (one answering a call itself, as LandingQbit's setForceStart) is wrapped so
        every request is in ``calls`` once, before the subclass answers it. Work-count tests read ``calls``, and missed
        what a subclass answered without it."""
        super().__init_subclass__(**kwargs)
        own = cls.__dict__.get("handler")
        if own is None:
            return

        def handler(self: FakeQbit, request: httpx.Request) -> httpx.Response:
            if not self.fail_with:
                self._record(request)
            return own(self, request)

        cls.handler = handler  # type: ignore[method-assign]

    def _record(self, request: httpx.Request) -> None:
        if not request.extensions.get("fake_qbit_recorded"):  # once, through a subclass's super().handler too
            request.extensions["fake_qbit_recorded"] = True
            self.calls.append(request.url.path)

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.fail_with:
            raise self.fail_with
        path = request.url.path
        self._record(request)
        if path == "/api/v2/auth/login":
            form = dict(httpx.QueryParams(request.content.decode()))
            if form.get("username") == FAKE_QBIT_USER and form.get("password") == FAKE_QBIT_PASS:
                self.logins += 1
                self.sid = f"fake-sid-{self.logins}"
                return httpx.Response(200, text="Ok.", headers={"set-cookie": f"SID={self.sid}; path=/"})
            return httpx.Response(200, text="Fails.")
        if f"SID={self.sid}" not in request.headers.get("cookie", "") or self.expire_next:
            self.expire_next = False
            return httpx.Response(403, text="Forbidden")
        if path == "/api/v2/app/version":
            return httpx.Response(200, text="v5.1.0")
        if path == "/api/v2/torrents/info":
            # Encoded leniently: a fuzzed name with a lone surrogate ("\ud800") made httpx's json= raise inside the
            # fake, which the fuzzer read as the app's 500 (real qBittorrent sends valid UTF-8). The merge desk.
            body = json.dumps(list(self.torrents.values()), ensure_ascii=False).encode("utf-8", "replace")
            return httpx.Response(200, content=body, headers={"content-type": "application/json"})
        if path == "/api/v2/transfer/info":
            return httpx.Response(200, json={"dl_info_speed": 2048, "up_info_speed": 512, "connection_status": "connected"})
        if path == "/api/v2/torrents/add":
            self.added.append({"content_type": request.headers.get("content-type", ""), "body": request.content})
            return httpx.Response(200, text="Ok.")
        action = path.rsplit("/", 1)[-1]
        if action in {"stop", "start"} and self.legacy:
            return httpx.Response(404)
        if action in {"stop", "start", "pause", "resume", "delete"}:
            form = dict(httpx.QueryParams(request.content.decode()))
            for h in form.get("hashes", "").split("|"):
                if h in self.torrents:
                    if action == "delete":
                        del self.torrents[h]
                    else:
                        self.torrents[h]["state"] = "stoppedDL" if action in {"stop", "pause"} else "downloading"
            return httpx.Response(200)
        return httpx.Response(404)


IA_RESPONSE = {
    "response": {
        "numFound": 2,
        "docs": [
            {
                "identifier": "night_of_the_living_dead",
                "title": "Night of the Living Dead",
                "description": "<p>1968 public domain classic.</p>",
                "mediatype": "movies",
                "year": "1968",
                "creator": "George A. Romero",
                "licenseurl": "http://creativecommons.org/publicdomain/mark/1.0/",
            },
            {"identifier": "../evil", "title": "Bad identifier is dropped", "mediatype": "movies"},
        ],
    }
}

ARCH_MAGNET = "magnet:?xt=urn:btih:" + "ab" * 20 + "&dn=archlinux-2026.09.01-x86_64.iso"
ARCH_RESPONSE = {
    "version": 1,
    "releases": [
        {
            "version": "2026.09.01",
            "release_date": "2026-09-01",
            "available": True,
            "torrent_url": "https://archlinux.org/releng/releases/2026.09.01/torrent/",
            "magnet_uri": ARCH_MAGNET,
        },
        {"version": "2026.08.01", "release_date": "2026-08-01", "available": False,
         "torrent_url": "https://archlinux.org/releng/releases/2026.08.01/torrent/"},
        {"version": "2026.07.01", "release_date": "2026-07-01", "available": True,
         "torrent_url": "https://mirror.evil.example/x.torrent", "magnet_uri": "magnet:?xt=urn:btih:nothex"},
    ],
}

DEBIAN_HTML = """<html><body>
<a href="debian-12.7.0-amd64-netinst.iso.torrent">debian-12.7.0-amd64-netinst.iso.torrent</a>
<a href="https://evil.example.com/debian-12.7.0-amd64-netinst.iso.torrent">offsite</a>
<a href="SHA256SUMS">SHA256SUMS</a>
</body></html>"""


class Upstream:
    """Mock router for external HTTPS sources."""

    def __init__(self) -> None:
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = f"{request.url.host}{request.url.path}"
        if key in self.routes:
            return self.routes[key](request)
        return httpx.Response(404)


@pytest.fixture(autouse=True)
def reset_root_log_level() -> Iterator[None]:
    """CI Turbo Slice 1: restore the root logger level around every test so a harness that raises it to ERROR
    (``tests/fuzz/h_http.py``) never drops WARNING records on later tests in the same xdist worker (such as
    ``tests/test_vod_fragments.py``'s ``asyncio`` lost-status filter)."""
    root = logging.getLogger()
    saved = root.level
    if saved > logging.WARNING:
        root.setLevel(logging.WARNING)
    yield
    if root.level > logging.WARNING:
        root.setLevel(logging.WARNING)


@pytest.fixture(autouse=True)
def subsync_open() -> Iterator[None]:
    """Bug #3: an app that stopped (``subsync.close``) never leaves the next test's soundtrack reads Deferred."""
    from app import subsync

    subsync.closing.clear()
    yield
    subsync.closing.clear()


@pytest.fixture(autouse=True)
def close_screens() -> Iterator[None]:
    """Exit every ``tests.helpers.Screen`` a test left entered (``member()`` returns one): its portal thread kept the
    pytest process alive after the summary, locally and in CI's 3.12 (day-22 release run)."""
    yield
    from tests.helpers import Screen

    for left in list(Screen.open_screens):
        left.__exit__(None, None, None)


@pytest.fixture(autouse=True)
def cpu_encoding() -> Iterator[None]:
    """Encode with libx264 whatever GPU the test machine has; tests/test_gpu.py covers the GPU paths.

    Deliberately not built on ``monkeypatch``: requesting it here would undo tests' own patches only after
    their app clients shut down."""
    saved = os.environ.get("CLEARSTREAM_GPU")
    os.environ["CLEARSTREAM_GPU"] = "off"
    gpu._status, gpu._detection, gpu._active, gpu._failures, gpu._recheck_at = None, None, 0, 0, 0.0
    yield
    if saved is None:
        os.environ.pop("CLEARSTREAM_GPU", None)
    else:
        os.environ["CLEARSTREAM_GPU"] = saved
    gpu._status, gpu._detection, gpu._active, gpu._failures, gpu._recheck_at = None, None, 0, 0, 0.0


@pytest.fixture(autouse=True)
def opening_speeds() -> Iterator[None]:
    """Day 27: ``partial.steady_speed``'s readings (5 s per file) and Slice 1 fast/container caches never carry
    from one test into the next, whose files share hashes such as "c" * 40. As cpu_encoding: without monkeypatch."""
    from app import partial

    partial._speeds.clear()
    with partial._state_lock:
        partial._fast_keys.clear()
        partial._container_rates.clear()
        partial._heads.clear()
        partial._granted.clear()
    yield
    partial._speeds.clear()
    with partial._state_lock:
        partial._fast_keys.clear()
        partial._container_rates.clear()
        partial._heads.clear()
        partial._granted.clear()


@pytest.fixture(autouse=True)
def language_choices() -> Iterator[None]:
    """Day 32: ``language._known`` (each account's remembered language) never carries from one test into the next.
    It is keyed by the database object now (it was ``id(db)``, which a new database could alias). As
    cpu_encoding: without monkeypatch."""
    from app import language

    language._known.clear()
    yield
    language._known.clear()


@pytest.fixture(autouse=True)
def display_names() -> Iterator[None]:
    """``display._cache`` (a file's title, kept 10 minutes) never carries from one test into the next: it is keyed by
    media id and path, which every test's new database gives out again, so a test without the catalog left "no
    match" for the next one (test_security_d4_media before test_display). As cpu_encoding: without monkeypatch."""
    from app import display

    display._cache.clear()
    yield
    display._cache.clear()


@pytest.fixture(autouse=True)
def no_production_moved_marker(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Server move (12-25): promote.sh and app-update.sh refuse on the machine production left, keyed on a marker file
    under $HOME. Never the host's real one: on that machine every deploy-form test would be refused. Tests that check
    the refusal set their own. Not via monkeypatch (see boot_heal_verdict)."""
    key, before = "STATIC_PRODUCTION_MOVED", os.environ.get("STATIC_PRODUCTION_MOVED")
    os.environ[key] = str(tmp_path_factory.getbasetemp() / "no-production-moved")
    yield
    if before is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = before


@pytest.fixture(autouse=True)
def boot_heal_verdict(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Day 39: the host helper's watchdog reads the cold-boot self-heal's verdict (/run/clearstream-boot-heal/
    state.json, rule boot-heal-failed). Never the host's real one: on a box where it says "failed", every watchdog test
    would get an extra alert. tests/test_d39_boot_heal.py writes its own. Not via monkeypatch: an autouse fixture that
    takes it first would undo a test's own patches (os.open, in test_d37_qbit_watchdog_helper) only after tmp_path's
    cleanup ran under them."""
    key, before = "CLEARSTREAM_HELPER_BOOT_HEAL", os.environ.get("CLEARSTREAM_HELPER_BOOT_HEAL")
    os.environ[key] = str(tmp_path_factory.getbasetemp() / "no-boot-heal.json")
    yield
    if before is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = before


@pytest.fixture(autouse=True)
def kit_host_slots(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Day 27: the kit's host slots (scripts/sandbox/hostslots.py) in a folder of this test run's own, never the
    host's real sandboxes' and browsers', and a test that runs play.launch_and_watch in this process doesn't set
    the whole run to nice 19 (tests/test_sandbox_d27.py checks nice19 in a process of its own). As cpu_encoding:
    without monkeypatch."""
    import sys

    saved = os.environ.get("SBX_SLOTS")
    os.environ["SBX_SLOTS"] = str(tmp_path_factory.getbasetemp() / "host-slots")
    # Day 31 (#420 review S2): a test's real `sandbox.sh down` never releases the host's App Directory names (an appdir
    # that isn't there releases nothing); a test that wants one passes SBX_APPDIR itself.
    saved_appdir = os.environ.get("SBX_APPDIR")
    os.environ["SBX_APPDIR"] = str(tmp_path_factory.getbasetemp() / "no-appdir")
    mod = sys.modules.get("hostslots")
    nice19 = getattr(mod, "nice19", None)
    if mod is not None:
        mod.nice19 = lambda: os.getpriority(os.PRIO_PROCESS, 0)
    yield
    if mod is not None:
        mod.nice19 = nice19
    if saved is None:
        os.environ.pop("SBX_SLOTS", None)
    else:
        os.environ["SBX_SLOTS"] = saved
    if saved_appdir is None:
        os.environ.pop("SBX_APPDIR", None)
    else:
        os.environ["SBX_APPDIR"] = saved_appdir


@pytest.fixture
def fresh_playback() -> Iterator[list[str]]:
    """The playback modules' sessions, records and limits forgotten before and after the test (tests/helpers.py).
    Ask for it first (or ``pytestmark = pytest.mark.usefixtures("fresh_playback")``), before a client fixture."""
    from tests.helpers import reset_playback

    yield reset_playback()
    reset_playback()


@pytest.fixture
def fake_qbit() -> FakeQbit:
    return FakeQbit()


@pytest.fixture
def upstream() -> Upstream:
    u = Upstream()
    u.routes["archive.org/advancedsearch.php"] = lambda r: httpx.Response(200, json=IA_RESPONSE)
    u.routes["cdimage.debian.org/debian-cd/current/amd64/bt-cd/"] = lambda r: httpx.Response(200, text=DEBIAN_HTML)
    u.routes["archlinux.org/releng/releases/json/"] = lambda r: httpx.Response(200, json=ARCH_RESPONSE)
    torrent = make_torrent("night_of_the_living_dead")
    u.routes["archive.org/download/night_of_the_living_dead/night_of_the_living_dead_archive.torrent"] = (
        lambda r: httpx.Response(302, headers={"location": "https://ia800.us.archive.org/x/notld.torrent"})
    )
    u.routes["ia800.us.archive.org/x/notld.torrent"] = lambda r: httpx.Response(200, content=torrent)
    return u


@pytest.fixture
def media_root(tmp_path: Path) -> Path:
    root = tmp_path / "downloads"
    (root / "Films" / "Sita Sings the Blues").mkdir(parents=True)
    video = root / "Films" / "Sita Sings the Blues" / "Sita.Sings.the.Blues.mp4"
    video.write_bytes(bytes(range(256)) * 40)  # 10240 bytes of deterministic content
    (root / "Films" / "Sita Sings the Blues" / "poster.jpg").write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    (root / "Music").mkdir()
    (root / "Music" / "track.mp3").write_bytes(b"ID3" + b"\x00" * 100)
    (root / "notes.txt").write_text("not media")
    return root


@pytest.fixture
def settings(tmp_path: Path, media_root: Path) -> Settings:
    linux_sources = [
        {
            "id": "debian",
            "name": "Debian",
            "homepage": "https://www.debian.org",
            "index_url": "https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/",
            "link_pattern": r"debian-[\d.]+-amd64-netinst\.iso\.torrent$",
        }
    ]
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "linux_sources.json").write_text(json.dumps(linux_sources))
    return Settings(
        config_dir=config_dir,
        data_dir=tmp_path / "data",
        downloads_dir=media_root,
        admin_username="admin",
        admin_password_hash=_ADMIN_PASSWORD_HASH,
        qbit_url="http://qbittorrent:8080",
        qbit_username=FAKE_QBIT_USER,
        qbit_password=FAKE_QBIT_PASS,
        providers_enabled=["internet_archive", "linux_distros", "archlinux_releases"],
        local_index_url="",  # tests/test_local_index.py turns the local index on where it is tested
        min_free_bytes=0,
        data_min_free_bytes=0,  # day 31: a CI tmpfs has under 1 GB free; tests/test_d31_headless_gaps.py sets its own
        log_json=False,
        log_level="WARNING",
        rate_limit_login_per_minute=1000,
        rate_limit_mutation_per_minute=1000,
        rate_limit_read_per_minute=10000,
    )


@pytest.fixture
def make_client(fake_qbit: FakeQbit, upstream: Upstream) -> Iterator[Callable[[Settings], TestClient]]:
    clients: list[TestClient] = []

    def factory(s: Settings) -> TestClient:
        state = build_state(
            s,
            qbit_transport=httpx.MockTransport(fake_qbit.handler),
            http_transport=httpx.MockTransport(upstream.handler),
        )
        # CI Turbo Slice 1: ephemeral test databases in tmp_path never need power-loss fsyncs.
        # Production ``Database._open`` (and direct ``Database`` tests like test_security_resilience) stay NORMAL.
        orig_open = state.db._open

        def _fast_open() -> Any:
            conn = orig_open()
            conn.execute("PRAGMA synchronous=OFF")
            return conn

        state.db._open = _fast_open  # type: ignore[method-assign]
        client = TestClient(create_app(state=state, start_background=False))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client: Callable[[Settings], TestClient], settings: Settings) -> TestClient:
    return make_client(settings)


def login(client: TestClient, password: str = ADMIN_PASSWORD) -> str:
    resp = client.post("/api/auth/login", json={"username": "admin", "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["csrf_token"]
    client.headers["X-CSRF-Token"] = token
    return str(token)


@pytest.fixture
def authed(client: TestClient) -> TestClient:
    login(client)
    return client


@pytest.fixture(autouse=True)
def learned_piece_sizes() -> Iterator[None]:
    """Slice 2: ``releases._piece_sizes`` never carries observed piece lengths from one test into the next."""
    from app import releases

    releases._piece_sizes.clear()
    yield
    releases._piece_sizes.clear()


# Public source export: tests listed in private_only.txt need the maintainers' private test tooling.
_PRIVATE_ONLY = Path(__file__).with_name("private_only.txt")


def pytest_collection_modifyitems(config, items):
    import pytest as _pytest

    names = {line.strip() for line in _PRIVATE_ONLY.read_text().splitlines() if line.strip() and line[0] != "#"}
    mark = _pytest.mark.skip(reason="needs the maintainers' private test tooling (not in this repository)")
    for item in items:
        if item.nodeid.split("[")[0] in names:
            item.add_marker(mark)
