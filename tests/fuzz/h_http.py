"""The HTTP API harness (day 31; docs/FUZZING.md "The HTTP API"): every route, as four people, from the app's own
route table and OpenAPI schema plus what the team knows about Clearstream.

One app is built once per process (``_App``): an administrator, member A, member B and nobody, with a library, a
follow, a watch list, a resume point, track choices and a download in progress for each member. B's own things carry
canaries (values nobody else has). Each fuzz input is a short program (``Choices``) of requests; before it runs, the
database and the fake qBittorrent go back to the state after seeding, so an input means the same thing every time.

Invariants, checked on every answer:
- ``5xx``: never a 500, 502 or 504 (503 is the app's honest "not now");
- ``traceback`` / ``secret``: no traceback, file path of the app, password, qBittorrent password, or another
  person's session or CSRF token in any answer, and no ERROR log or traceback logged while answering;
- ``auth``: nobody gets a 2xx from a route that needs a session; a member gets no 2xx from an administrator's route;
- ``csrf``: a cookie request that changes something, without its own CSRF token (none, a wrong one, another
  person's), never gets a 2xx; nor one that a browser marks cross-site;
- ``cross-account``: A (and nobody) never receives B's canaries (privacy rule 9);
- ``integrity``: after the program, B's rows, B's sessions and B's download are as they were, unless the
  administrator acted on B by name;
- ``hang``: an answer comes within the harness's deadline (the engine's watchdog).
"""

from __future__ import annotations

import copy
import json
import logging
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from tests.fuzz.engine import Choices, Reject, Violation, harness

B_WATCH, A_WATCH = "tt0880088", "tt0110011"
B_FOLLOW = "tt0770077"
B_POSITION = 4321.125
B_TRACK = "zqcanaryb"
B_TORRENT = "Zq.Canary.Bee.Private.2001.1080p.WEB-DL"
B_HASH, A_HASH = "b0" * 20, "a0" * 20
CANARIES = (B_WATCH, B_FOLLOW, "4321.125", B_TRACK, B_TORRENT, B_HASH)
MEMBER_PASSWORD = "member-password-123"
PUBLIC_GET = {"/healthz", "/readyz", "/api/system/legal", "/api/system/release", "/api/auth/session", "/",
              "/sw.js", "/api/auth/tv/people", "/api/app/hello"}
# Routes nobody needs a session for (sign-in itself), and the ones a CSRF token can't exist for yet.
NO_SESSION = {("POST", "/api/auth/setup"), ("POST", "/api/auth/login"), ("POST", "/api/auth/device/start"),
              ("POST", "/api/auth/device/poll"), ("POST", "/api/auth/logout"),
              # Day 20 "Who's watching?": the TV's own cookie jar picks the person; JsonThisSite stands for CSRF.
              ("POST", "/api/auth/tv/switch"),
              # Day 32 remembered accounts: no session cookie needed (the sign-in page, with nobody active, uses both);
              # the device's own parked tokens in its container cookie are the credential, ThisSite/JsonThisSite stand
              # for CSRF, and a name the container does not hold is a 404.
              ("POST", "/api/auth/switch"), ("POST", "/api/auth/logout/all"),
              # Day 39 "Look around": sign-in to the public demo's one member account. Any other server answers 404
              # (tests/test_d39_app_store_demo.py); JsonThisSite stands for CSRF, as for the sign-in form.
              ("POST", "/api/auth/demo")}
BAD_PARTS = ["../../etc/passwd", "..%2f..%2fetc%2fpasswd", "%00", "x%00.vtt", "a" * 300, "%ED%A0%80", "-1",
             "99999999999999999999", "0", "1.5", "%2e%2e", "‮", "%C0%AE%C0%AE", "~admin", "*", "null", ""]
RANGES = ["bytes=0-0", "bytes=0-", "bytes=-1", "bytes=5-2", "bytes=0-1,2-3,4-5", "bytes=99999999999-",
          "bytes=-0", "bytes=" + "1" * 5000 + "-", "bytes=٣-", "items=0-1", "bytes=0-1," * 200,
          "bytes=-99999999999999999999", "bytes= 1 - 2 "]
ORIGINS = ["https://evil.example", "null", "http://testserver", "https://testserver.evil.example"]
STRINGS = ["", "x", "a" * 5000, "\u0000", "‮movie", "../../etc/passwd", "<script>alert(1)</script>",
           "' OR 1=1 --", "{{7*7}}", "${jndi:ldap://x}", "http://169.254.169.254/latest/meta-data/",
           "file:///etc/passwd", "http://127.0.0.1:8080/", "magnet:?xt=urn:btih:" + "c" * 40, "\ud800",
           "tt0000001", "movie", "series", "en", "1080", B_WATCH, "fuzz-b", "admin"]
NUMBERS = [0, -1, 1, 2**31, 2**63, -(2**63), 10**30, 1.5, 1e308, -0.0]


class _App:
    def __init__(self) -> None:
        import httpx
        from fastapi.testclient import TestClient

        from app.config import Settings
        from app.main import build_state, create_app
        from app.security import hash_password
        from tests import conftest
        from tests.helpers import screen

        self.dir = Path(tempfile.mkdtemp(prefix="cs-fuzz-http-"))
        media = self.dir / "downloads"
        seed = Path(__file__).parent / "corpus" / "media-files" / "seed.mp4"
        film = media / "Films" / "Example Film (2001)"
        film.mkdir(parents=True)
        (film / "Example.Film.2001.1080p.mp4").write_bytes(seed.read_bytes())
        (film / "Example.Film.2001.1080p.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n\n")
        (film / "poster.jpg").write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
        show = media / "TV" / "Example Show" / "Season 01"
        show.mkdir(parents=True)
        for e in (1, 2):
            (show / f"Example.Show.S01E0{e}.720p.mp4").write_bytes(seed.read_bytes())
        config = self.dir / "config"
        config.mkdir()
        (config / "linux_sources.json").write_text("[]")
        self.settings = Settings(
            config_dir=config, data_dir=self.dir / "data", downloads_dir=media, admin_username="admin",
            admin_password_hash=hash_password(conftest.ADMIN_PASSWORD, n=2**12), qbit_url="http://qbittorrent:8080",
            qbit_username=conftest.FAKE_QBIT_USER, qbit_password=conftest.FAKE_QBIT_PASS,
            providers_enabled=["internet_archive", "linux_distros", "archlinux_releases"], local_index_url="",
            min_free_bytes=0, log_json=False, log_level="ERROR", rate_limit_login_per_minute=100000,
            rate_limit_mutation_per_minute=100000, rate_limit_read_per_minute=100000)
        self.qbit = conftest.FakeQbit()
        self.upstream = _Catalog()
        self.state = build_state(self.settings, qbit_transport=httpx.MockTransport(self.qbit.handler),
                                 http_transport=httpx.MockTransport(self.upstream.handler))
        self._prev_log_level = logging.getLogger().level
        self.app = create_app(state=self.state, start_background=False)
        self.admin = TestClient(_Capture(self.app), raise_server_exceptions=False)
        self.admin.__enter__()
        self._login(self.admin, "admin", conftest.ADMIN_PASSWORD)
        for name in ("fuzz-a", "fuzz-b"):
            r = self.admin.post("/api/admin/accounts", json={"username": name, "password": MEMBER_PASSWORD})
            assert r.status_code == 201, r.text
        self.a = screen(self.admin, raise_server_exceptions=False)
        self.b = screen(self.admin, raise_server_exceptions=False)
        self.anon = screen(self.admin, raise_server_exceptions=False)
        self._login(self.a, "fuzz-a", MEMBER_PASSWORD)
        self._login(self.b, "fuzz-b", MEMBER_PASSWORD)
        self.people = {"admin": self.admin, "a": self.a, "b": self.b, "anon": self.anon}
        self._seed()
        self.routes = self._routes()
        self.secrets = [conftest.ADMIN_PASSWORD, conftest.FAKE_QBIT_PASS, MEMBER_PASSWORD]
        self.pristine = sqlite3.connect(":memory:")
        with sqlite3.connect(self.settings.db_path) as live:
            live.backup(self.pristine)
        self.qbit_pristine = copy.deepcopy(self.qbit.torrents)
        self.b_rows = self.b_snapshot()

    @staticmethod
    def _login(client: Any, user: str, password: str) -> None:
        client.headers.pop("X-CSRF-Token", None)
        client.cookies.clear()
        r = client.post("/api/auth/login", json={"username": user, "password": password})
        assert r.status_code == 200, r.text
        client.headers["X-CSRF-Token"] = r.json()["csrf_token"]

    def _seed(self) -> None:
        ad, a, b = self.admin, self.a, self.b
        self.state.indexer.scan()
        items = ad.get("/api/media", params={"limit": 50}).json()
        items = items.get("items", items) if isinstance(items, dict) else items
        self.media_ids = sorted(int(i["id"]) for i in items if isinstance(i, dict) and "id" in i)
        assert self.media_ids, items
        for who, ident in ((a, A_WATCH), (b, B_WATCH)):
            r = who.put(f"/api/entertainment/watchlist/movie/{ident}")
            assert r.status_code == 204, r.text
        r = b.put(f"/api/follows/{B_FOLLOW}", json={"quality": "1080", "attest_rights": True})
        assert r.status_code == 200, r.text
        m = self.media_ids[0]
        b.put(f"/api/playback/{m}", json={"position": B_POSITION, "duration": 9000.0})
        a.put(f"/api/playback/{m}", json={"position": 12.0, "duration": 9000.0})
        b.put(f"/api/playback/{m}/tracks", json={"subtitle": {"id": B_TRACK, "language": "en"}})
        for who, h, name in ((b, B_HASH, B_TORRENT), (a, A_HASH, "Example.A.Download.720p")):
            r = who.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{h}&dn={name}",
                                                       "attest_rights": True})
            assert r.status_code in (200, 201), r.text
            self.qbit.torrents[h] = {"hash": h, "name": name, "state": "downloading", "progress": 0.3,
                                     "size": 10 << 30, "downloaded": 3 << 30, "dlspeed": 1 << 20, "upspeed": 0,
                                     "num_seeds": 5, "num_leechs": 1, "eta": 600, "save_path": "/downloads",
                                     "content_path": f"/downloads/{name}", "added_on": 1_700_000_000,
                                     "category": "clearstream", "tags": ""}
        for who in (a, b, ad):  # a listing fills in each submission's name from qBittorrent: before the snapshot
            who.get("/api/torrents")
        self.b_sessions = [d.get("id") for d in b.get("/api/auth/devices").json() if isinstance(d, dict)]
        self.b_downloads = [s.get("id") for s in b.get("/api/torrents/submissions").json() if isinstance(s, dict)]
        assert self.b_sessions and self.b_downloads, (self.b_sessions, self.b_downloads)

    def _routes(self) -> list[dict[str, Any]]:
        from fastapi.routing import APIRoute

        from app import deps

        spec = self.app.openapi()
        names = {"require_session": "session", "session_for": "session", "require_csrf": "csrf",
                 "require_admin": "admin", "require_admin_csrf": "admin",
                 "_hls_access": "session"}  # a playback token or the session (media.py, day 9): never nobody

        def needs(dependant: Any, out: set[str]) -> set[str]:
            for sub in dependant.dependencies:
                call = getattr(sub.call, "__name__", "")
                if call in names:
                    out.add(names[call])
                    if call in ("require_csrf", "require_admin_csrf"):
                        out.add("csrf")
                        out.add("session")
                    if call.startswith("require_admin"):
                        out.add("session")
                needs(sub, out)
            return out

        assert deps.require_csrf  # the names above are deps' own
        routes = []
        for r in self.app.routes:
            if not isinstance(r, APIRoute):
                continue
            for method in sorted(r.methods - {"HEAD"}):
                op = (spec.get("paths", {}).get(r.path) or {}).get(method.lower()) or {}
                routes.append({"method": method, "path": r.path, "needs": needs(r.dependant, set()), "op": op})
        return routes

    # --- state between programs

    def reset(self) -> None:
        try:
            with sqlite3.connect(self.settings.db_path) as live:
                self.pristine.backup(live)
        except sqlite3.OperationalError as exc:
            # Day 32 (docs/KNOWN-FLAKES.md): "database or disk is full" hit this once on the Jetson, with 400 GB free
            # afterwards and the job's volume gone. Say what the disk looked like when it happened.
            if "full" not in str(exc):
                raise
            free = {str(p): shutil.disk_usage(p).free >> 20 for p in (self.dir, Path(tempfile.gettempdir()))}
            raise sqlite3.OperationalError(f"{exc} (free MiB: {free}; database {self.settings.db_path.stat().st_size} bytes)") from exc
        guard = self.state.login_guard  # wrong passwords a program typed lock no one out of the next one
        for lru in (guard._pairs, guard._accounts):
            lru.clear()
        q = self.state.qbit  # qBittorrent's one-second shared read: the last program's torrents, never this one's
        q._read_cache.clear()
        q._read_generation += 1
        q._down_until, q._failed_at = 0.0, float("-inf")
        self.qbit.torrents.clear()
        self.qbit.torrents.update(copy.deepcopy(self.qbit_pristine))
        for who, user in ((self.a, "fuzz-a"), (self.b, "fuzz-b"), (self.admin, "admin")):
            r = who.get("/api/auth/session")
            if r.status_code != 200 or not r.json().get("authenticated"):
                from tests import conftest

                try:
                    self._login(who, user, conftest.ADMIN_PASSWORD if user == "admin" else MEMBER_PASSWORD)
                except AssertionError as exc:
                    raise Reject(f"{user} could not sign in again") from exc

    def b_snapshot(self) -> dict[str, list[tuple[Any, ...]]]:
        out: dict[str, list[tuple[Any, ...]]] = {}
        with sqlite3.connect(f"file:{self.settings.db_path}?mode=ro", uri=True) as conn:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for t in tables:
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
                if "username" in cols and t not in ("account_activity", "audit", "player_starts", "player_reports"):
                    rows = conn.execute(f"SELECT * FROM {t} WHERE username = ? ORDER BY 1", ("fuzz-b",)).fetchall()  # noqa: S608
                    if t == "sessions":
                        rows = [(r[0],) for r in rows]  # a session's own last-seen columns move as B reads
                    elif t == "submissions":  # name and location: filled in from qBittorrent by any listing
                        rows = [tuple(v for c, v in zip(cols, r, strict=False) if c not in ("name", "rel_path")) for r in rows]
                    out[t] = rows
        b = self.qbit.torrents.get(B_HASH)
        out["qbit"] = [(b or {}).get("state"), B_HASH in self.qbit.torrents]
        return out

    def close(self) -> None:
        for c in (self.a, self.b, self.anon):
            c.__exit__(None, None, None)
        self.admin.__exit__(None, None, None)
        logging.getLogger().setLevel(self._prev_log_level)
        shutil.rmtree(self.dir, ignore_errors=True)


APP: _App | None = None


def _catalog_answer(request: Any) -> Any:
    """Any title the catalog is asked for (``v3-cinemeta.strem.io/meta/KIND/ID.json``), as tests/test_entertainment.py
    ``metadata`` answers one; other hosts as conftest's Upstream (404)."""
    import httpx

    kind, _, rest = request.url.path.removeprefix("/meta/").partition("/")
    identity = rest.removesuffix(".json")
    return httpx.Response(200, json={"meta": {
        "id": identity, "name": "Example Title", "type": kind, "year": "2001", "description": "A story.",
        "genres": ["Drama"], "imdbRating": "7.5", "cast": ["An Actor"], "director": ["A Director"],
        "videos": [{"season": 1, "episode": e, "title": f"Episode {e}", "released": "2001-01-01"} for e in (1, 2)]}})


def _catalog_class() -> Any:
    from tests import conftest

    class Catalog(conftest.Upstream):
        def handler(self, request: Any) -> Any:
            if request.url.host == "v3-cinemeta.strem.io" and request.url.path.startswith("/meta/"):
                self.requests.append(request)
                return _catalog_answer(request)
            return super().handler(request)

    return Catalog


def _Catalog() -> Any:
    return _catalog_class()()


class _Capture:
    """The app, remembering the traceback of each exception it raises (TestClient answers 500 and drops it)."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.traces: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.app, name)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await self.app(scope, receive, send)
        except Exception:
            import traceback

            self.traces.append(traceback.format_exc())
            raise


class _Logged(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


LOGGED = _Logged()


def _setup() -> None:
    global APP
    if APP is None:
        try:
            APP = _App()
        finally:
            from tests.helpers import Screen

            if APP is None:  # a failed setup leaves no portal thread behind (it kept the process alive)
                for left in list(Screen.open_screens):
                    left.__exit__(None, None, None)
        logging.getLogger().addHandler(LOGGED)


def _teardown() -> None:
    global APP
    if APP is not None:
        logging.getLogger().removeHandler(LOGGED)
        APP.close()
        APP = None


# ----- making requests


def _schema(ref: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in ref:
        ref = spec["components"]["schemas"][ref["$ref"].rsplit("/", 1)[-1]]
    return ref


def _value(c: Choices, schema: dict[str, Any], spec: dict[str, Any], depth: int = 0) -> Any:
    schema = _schema(schema, spec)
    for key in ("anyOf", "oneOf", "allOf"):
        if schema.get(key):
            return _value(c, c.pick(schema[key]), spec, depth + 1)
    if c.chance(12):  # type confusion: anything at all
        return c.pick([None, True, [], {}, "x", -1, 1e308, "\u0000", {"__proto__": {"admin": True}}, [[[[[]]]]]])
    if "enum" in schema:
        return c.pick(schema["enum"])
    if "const" in schema:
        return schema["const"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        out = {}
        for name, sub in props.items():
            if name in schema.get("required", []) or not c.chance(3):
                out[name] = _value(c, sub, spec, depth + 1) if depth < 4 else None
        if c.chance(8):
            out[c.pick(["extra", "username", "admin", "is_admin", "owner"])] = c.pick(STRINGS)
        return out
    if kind == "array":
        return [_value(c, schema.get("items") or {}, spec, depth + 1) for _ in range(c.below(4))] if depth < 4 else []
    if kind == "integer":
        return c.pick([*range(0, 4), *[n for n in NUMBERS if isinstance(n, int)]])
    if kind == "number":
        return c.pick([*NUMBERS, 12.5, 600.0])
    if kind == "boolean":
        return c.chance(2)
    if c.chance(4):
        return c.text(40)
    return c.pick(STRINGS)


def _part(c: Choices, name: str, app: _App) -> str:
    pools: dict[str, list[Any]] = {
        "media_id": [*app.media_ids, 0, 999999],
        "identity": [B_WATCH, A_WATCH, B_FOLLOW, "tt0000001"],
        "kind": ["movie", "series"],
        "info_hash": [B_HASH, A_HASH, "f" * 40],
        "download_id": [*(d for d in app.b_downloads if d is not None), 1, 2, 3],
        "session_id": [*(s for s in app.b_sessions if s is not None), "x"],
        "username": ["fuzz-b", "fuzz-a", "admin", "nobody"],
        "name": ["cloudflare", "tailscale", "vpn", "opensubtitles", "tmdb", "omdb", "fanart"],
        "track": ["0", "1", "s0", "en", "sidecar-0"],
        "catalog_id": ["catalog_x", "local"],
        "key": ["0", "a" * 16],
    }
    if c.chance(4):
        return c.pick(BAD_PARTS)
    return str(c.pick(pools.get(name, ["1", "x"])))


def _request(c: Choices, app: _App) -> dict[str, Any]:
    route = c.pick(app.routes)
    who = c.pick(["a", "a", "a", "anon", "admin", "b"])
    if who == "b" and route["method"] != "GET":
        who = "a"  # B only reads: B's state is the canary
    path = route["path"]
    import re

    path = re.sub(r"\{([^}:]+)(?::[^}]+)?\}", lambda m: _part(c, m.group(1), app), path)
    op, spec = route["op"], app.app.openapi()
    params: dict[str, Any] = {}
    for p in op.get("parameters", []):
        if p.get("in") == "query" and (p.get("required") or c.chance(2)):
            params[p["name"]] = _value(c, p.get("schema") or {}, spec)
    headers: dict[str, str] = {}
    csrf = "own"
    if who != "anon" and route["method"] != "GET" and c.chance(4):
        csrf = c.pick(["none", "wrong", "other"])
    if c.chance(5):
        headers["Origin"] = c.pick(ORIGINS)
    if c.chance(6):
        headers["Sec-Fetch-Site"] = c.pick(["cross-site", "same-site", "none", "same-origin"])
    media = "stream" in path or "/hls" in path or ".vtt" in path or "poster" in path
    if (media or c.chance(10)) and c.chance(2):
        headers["Range"] = c.pick(RANGES)
    body: Any = None
    content: bytes | None = None
    rb = (op.get("requestBody") or {}).get("content") or {}
    if "application/json" in rb or (route["method"] in ("POST", "PUT", "PATCH") and c.chance(3)):
        schema = (rb.get("application/json") or {}).get("schema") or {}
        shape = c.below(8)
        if shape == 0:
            content = c.blob(200)  # raw bytes as JSON
        elif shape == 1:
            content = b"[" * 5000 + b"]" * 5000  # deep nesting
        elif shape == 2:
            content = b'{"a":"' + b"x" * (3 << 20) + b'"}'  # a body over every limit
        else:
            body = _value(c, schema, spec)
        headers["Content-Type"] = c.pick(["application/json", "application/json", "text/plain",
                                          "application/x-www-form-urlencoded", "application/json; charset=utf-16"])
    return {"route": route, "who": who, "path": path, "params": params, "headers": headers, "csrf": csrf,
            "json": body, "content": content}


def _send(req: dict[str, Any], app: _App) -> Any:
    client = app.people[req["who"]]
    headers = dict(req["headers"])
    if req["who"] != "anon":
        own = client.headers.get("X-CSRF-Token", "")
        if req["csrf"] == "none":
            headers["X-CSRF-Token"] = ""
        elif req["csrf"] == "wrong":
            headers["X-CSRF-Token"] = own[:-2] + "zz" if own else "zz"
        elif req["csrf"] == "other":
            other = app.b if req["who"] != "b" else app.a
            headers["X-CSRF-Token"] = other.headers.get("X-CSRF-Token", "")
    headers = {k: v.encode("utf-8", "surrogatepass") for k, v in headers.items()}  # raw bytes, as a client may send
    params = {k: (v.encode("utf-8", "surrogatepass").decode("latin-1") if isinstance(v, str) else
                  json.dumps(v) if isinstance(v, dict | list) else v) for k, v in req["params"].items()}
    kw: dict[str, Any] = {"params": params, "headers": headers}
    if req["content"] is not None:
        kw["content"] = req["content"]
    elif req["json"] is not None:
        kw["content"] = json.dumps(req["json"], allow_nan=True).encode()
    return client.request(req["route"]["method"], req["path"], **kw)


def _check(req: dict[str, Any], resp: Any, app: _App, trail: list[str], asked: list[str]) -> None:
    route, who, status = req["route"], req["who"], resp.status_code
    where = f"{route['method']} {route['path']} as {who}"
    trail.append(f"{req['route']['method']} {req['path'][:80]} as {who} -> {status}")
    if who in ("a", "anon"):
        asked.append(json.dumps([req["path"], req["params"], req["json"]], default=str) + repr(req["content"]))
    plain = resp.text.strip() == "Internal Server Error"
    if status == 500 or status >= 505 or (status >= 500 and (plain or "detail" not in resp.text)):
        traces = app.admin.app.traces
        # No traceback: no exception left the app. An empty 500 is then TestClient's own, made when the app raised a
        # BaseException or this thread was interrupted (the engine's deadline) before any answer (2026-12-25).
        trace = traces[-1] if traces else (
            "(no traceback: no exception left the app. This empty 500 came from the test client: the request was "
            "cut off, by the run's deadline for example, or the app raised a BaseException)")
        traces.clear()
        LOGGED.records.clear()
        raise Violation("5xx", f"{where}: {status} {resp.text[:120]!r}; program: {trail}\n--- server traceback ---\n"
                               f"{trace[-3000:]}")
    text = resp.text if "text" in resp.headers.get("content-type", "") or "json" in resp.headers.get(
        "content-type", "") else ""
    head = " ".join(f"{k}: {v}" for k, v in resp.headers.items())
    for marker in ("Traceback (most recent call last)", 'File "/', "/repo/clearstream-nas/app/", "/app/app/"):
        if marker in text:
            raise Violation("traceback", f"{where}: answer contains {marker!r}")
    for secret in app.secrets:
        if secret in text or secret in head:
            raise Violation("secret", f"{where}: answer contains a password")
    for other in ("a", "b", "admin"):
        if other == who:
            continue
        token = app.people[other].headers.get("X-CSRF-Token", "")
        cookie = next((ck.value for ck in app.people[other].cookies.jar), "")
        if (token and token in text) or (cookie and len(cookie) > 16 and (cookie in text or cookie in head)):
            raise Violation("secret", f"{where}: answer contains {other}'s session or CSRF token")
    ok = 200 <= status < 300
    method, path = route["method"], route["path"]
    if ok and who == "anon" and "session" in route["needs"] and (method, path) not in NO_SESSION:
        raise Violation("auth", f"{where}: {status} without a session")
    if ok and who in ("a", "b") and "admin" in route["needs"]:
        raise Violation("auth", f"{where}: {status} for a member on an administrator's route")
    if ok and method != "GET" and who != "anon" and req["csrf"] != "own" and "csrf" in route["needs"]:
        raise Violation("csrf", f"{where}: {status} with CSRF {req['csrf']}")
    if ok and method != "GET" and req["headers"].get("Sec-Fetch-Site") == "cross-site" and who != "anon":
        raise Violation("csrf", f"{where}: {status} for a cross-site browser request")
    if who in ("a", "anon"):
        body = resp.content
        said = "".join(asked)
        for canary in CANARIES:
            if canary in said:
                continue  # an echo of what A (or nobody) asked for by name, in this program, is no leak
            if canary.encode() in body or canary in head:
                raise Violation("cross-account", f"{where}: answer carries B's {canary[:12]!r}; program: {trail}")
    errors = [r for r in LOGGED.records if r.exc_info or r.levelno >= logging.ERROR]
    if errors:
        r = errors[0]
        LOGGED.records.clear()
        raise Violation("traceback-log", f"{where}: logged {r.levelname} {r.getMessage()[:120]!r}")


@harness("http-api", targets=["app/routers/", "app/deps.py", "app/middleware.py", "app/security.py",
                              "app/paths.py"], max_len=2048, ci_runs=250, setup=_setup, teardown=_teardown,
         deadline=30.0, memory_mb=4096.0)
def http_api(data: bytes) -> None:
    if APP is None:
        _setup()
    app = APP
    assert app is not None
    if not data:
        raise Reject
    app.reset()
    LOGGED.records.clear()
    c = Choices(data)
    targeted_b = False
    trail: list[str] = []
    asked: list[str] = []
    for _ in range(1 + c.below(4)):
        req = _request(c, app)
        if req["who"] == "admin" and ("fuzz-b" in req["path"] or req["route"]["path"].startswith("/api/torrents/")):
            targeted_b = True  # the administrator may act on any account by name, and on any download
        if req["route"]["path"] in ("/api/auth/devices/sign-out-others",) and req["who"] == "b":
            continue
        resp = _send(req, app)
        _check(req, resp, app, trail, asked)
        if c.exhausted:
            break
    if not targeted_b:
        now = app.b_snapshot()
        for table, rows in app.b_rows.items():
            if now.get(table) != rows:
                diff = [(i, x, y) for i, (r0, r1) in enumerate(zip(rows, now.get(table) or [], strict=False)) for x, y in
                        zip(r0, r1, strict=False) if x != y]
                raise Violation("integrity", f"B's {table} changed by another account: {diff!r:.300} "
                                             f"({len(rows)} -> {len(now.get(table) or [])} rows); program: {trail}")
