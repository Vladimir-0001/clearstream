"""Settings → Connectors: the administrator's keys for outside services, in one place (day 29).

The owner (2026-12-02): "these need to be setup as connectors controllable in settings". Each connector is an outside
service the server calls with a key: TMDB, Fanart.tv and MediUX for artwork (app/artsource.py), OpenSubtitles for
subtitles (app/subfinder.py). Each has an on/off switch, write-only secret fields and a Test.

The keys live in one JSON file, mode 0600 in a 0700 folder under the data volume (``DATA_DIR/secrets/connectors.json``),
written atomically. They never go to a client (``view`` says only whether a field is set, and a key's last four
characters), never into a log line (only error kinds and class names are logged), and never into the database.

At every start the store is seeded from the settings the server already reads (``CLEARSTREAM_*_FILE`` secrets and
variables, docs/SECURITY.md "Secrets from files"): a field that came from its file follows a changed file, and a field
the administrator set or cleared in Settings keeps that (``seed``). See docs/CATALOG.md "Day 29: artwork connectors"
and docs/SECURITY.md "Day 29: connectors".
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("clearstream.connectors")

FILE_NAME = "connectors.json"
FILE_VERSION = 1
TEST_TIMEOUT = 10.0
TEST_EVERY = 5.0  # a second Test within this many seconds answers the last result (no new call upstream)
MAX_VALUE = 512


@dataclass(frozen=True, slots=True)
class Spec:
    label: str
    fields: tuple[str, ...]
    use: str  # what it is for, in the administrator's words
    default_on: bool = True  # False: off until the administrator says yes (one with no key to set has no other gate)


SPECS: dict[str, Spec] = {
    "tmdb": Spec("TMDB", ("api_key",), "Posters, backdrops, title logos and episode pictures"),
    "fanarttv": Spec("Fanart.tv", ("api_key",), "Title logos and backdrops"),
    "mediux": Spec("MediUX", ("api_key",), "Community poster sets"),
    "opensubtitles": Spec("OpenSubtitles", ("api_key", "username", "password"), "Finding missing subtitles"),
    # Day 35 (docs/IDLE.md "The chart"): no key and no account, so it is off until the administrator turns it on.
    "charts": Spec("Apple TV movie chart", (),
                   "The idle screen's “#1 in the US” (Apple's public Top Movies list for your country; no key needed)",
                   default_on=False),
}
LABELS = {"api_key": "API key", "username": "Username", "password": "Password"}
SHOW_LAST4 = frozenset({"api_key"})  # a key's last four characters help tell keys apart; a password's never show
# The settings each field is seeded from on first start (config.py; *_FILE already read into them).
SEED_FROM = {
    ("tmdb", "api_key"): "tmdb_api_key",
    ("fanarttv", "api_key"): "fanarttv_api_key",
    ("mediux", "api_key"): "mediux_api_key",
    ("opensubtitles", "api_key"): "opensubtitles_api_key",
    ("opensubtitles", "username"): "opensubtitles_username",
    ("opensubtitles", "password"): "opensubtitles_password",
}
# Test results the page turns into words: ok, or one of these kinds. Never the upstream's own text.
ERRORS = frozenset({"not_set", "rejected", "rate_limited", "timeout", "unreachable", "upstream_error"})
SOURCES = frozenset({"file", "admin"})  # where a field's value came from (``seed`` follows a "file" one)


def _blank(name: str) -> dict[str, Any]:
    return {"enabled": SPECS[name].default_on if name in SPECS else True, "fields": {}, "cleared": [], "sources": {}}


def _plain(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value).strip()


class Store:
    """The connectors' settings and secrets (one per app). Reads and writes are blocking: call them in a worker thread
    from a route. ``version`` grows with every change, so a client built from old keys (artsource) knows to rebuild."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = {}
        self.version = 0
        self.tested: dict[str, dict[str, Any]] = {}  # name -> the last Test's result (memory only)
        self.country = "us"  # the chart connector's country code, from the settings (set by ``of``)

    def __repr__(self) -> str:  # never the values
        return f"Store({self.path.name}, version={self.version})"

    # --- the file -----------------------------------------------------------------------------------------------
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError) as exc:  # unreadable: start empty (the seed refills it); the path, never content
            log.warning("connector store unreadable; starting empty", extra={"path": str(self.path),
                                                                           "error": exc.__class__.__name__})
            raw = {}
        found = raw.get("connectors") if isinstance(raw, dict) else None
        data: dict[str, dict[str, Any]] = {}
        for name in SPECS:
            entry = found.get(name) if isinstance(found, dict) else None
            entry = entry if isinstance(entry, dict) else {}
            fields = entry.get("fields") if isinstance(entry.get("fields"), dict) else {}
            sources = entry.get("sources") if isinstance(entry.get("sources"), dict) else {}
            on = entry.get("enabled") is not False if SPECS[name].default_on else entry.get("enabled") is True
            data[name] = {
                "enabled": on,
                "fields": {f: str(v)[:MAX_VALUE] for f, v in fields.items() if f in SPECS[name].fields and v},
                "cleared": sorted({str(f) for f in entry.get("cleared") or [] if f in SPECS[name].fields}),
                # Round 3: where each field's value came from, "file" (seeded) or "admin" (set in Settings).
                "sources": {f: str(s) for f, s in sources.items() if f in SPECS[name].fields and s in SOURCES},
            }
        with self._lock:
            self._data = data
            self.version += 1

    def _write(self) -> None:
        """Atomically, mode 0600 in a 0700 folder; the old file stays whole if this fails."""
        folder = self.path.parent
        folder.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(folder, 0o700)
        part = folder / f".{self.path.name}.{os.getpid()}.part"
        with contextlib.suppress(FileNotFoundError):
            part.unlink()
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump({"version": FILE_VERSION, "connectors": self._data}, out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(part, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                part.unlink()
            raise

    def seed(self, settings: Any) -> list[str]:
        """Fill each field from the server's settings (a mounted ``*_FILE`` or a variable), at every start:
        - a field never set nor cleared takes the file's value;
        - a field that came from its file follows it: a changed file re-seeds it, with a warning (round 3, the desk:
          a fix to a mounted file was ignored after the first start);
        - a field the administrator set or cleared in Settings keeps that, with a warning when the file differs.
        Never logs a value. Returns the connectors whose fields changed."""
        seeded: list[str] = []
        with self._lock:
            for (name, field), setting in SEED_FROM.items():
                entry = self._data.setdefault(name, _blank(name))
                sources = entry.setdefault("sources", {})
                value = _plain(getattr(settings, setting, None))[:MAX_VALUE]
                stored = entry["fields"].get(field)
                if not value or value == stored:
                    continue
                if field in entry["cleared"] or (stored and sources.get(field) == "admin"):
                    log.warning("a connector's mounted secret differs from Settings; Settings' choice is kept",
                                extra={"connector": name, "field": field})
                    continue
                if stored:
                    log.warning("a connector's mounted secret changed; re-seeded from it",
                                extra={"connector": name, "field": field})
                entry["fields"][field] = value
                sources[field] = "file"
                if name not in seeded:
                    seeded.append(name)
            if seeded:
                self._write()
                self.version += 1
                for name in seeded:
                    self.tested.pop(name, None)
        if seeded:
            log.info("connectors seeded from the server's settings", extra={"connectors": seeded})
        return seeded

    # --- reading --------------------------------------------------------------------------------------------------
    def value(self, name: str, field: str) -> str:
        with self._lock:
            return str(self._data.get(name, {}).get("fields", {}).get(field, ""))

    def enabled(self, name: str) -> bool:
        with self._lock:
            return bool(self._data.get(name, {}).get("enabled", SPECS[name].default_on))

    def ready(self, name: str) -> bool:
        """On, with every field set: the server may call it."""
        with self._lock:
            entry = self._data.get(name)
            return bool(entry and entry["enabled"] and all(entry["fields"].get(f) for f in SPECS[name].fields))

    def view(self) -> list[dict[str, Any]]:
        """What the administrator's page shows: never a value, only whether it is set (and a key's last four)."""
        out = []
        with self._lock:
            for name, spec in SPECS.items():
                entry = self._data.get(name) or _blank(name)
                fields = []
                for field in spec.fields:
                    value = str(entry["fields"].get(field, ""))
                    fields.append({"name": field, "label": LABELS[field], "set": bool(value),
                                   "last4": value[-4:] if field in SHOW_LAST4 and len(value) >= 12 else ""})
                ready = entry["enabled"] and all(f["set"] for f in fields)
                out.append({"name": name, "label": spec.label, "use": spec.use, "enabled": entry["enabled"],
                            "ready": ready, "fields": fields, "test": self.tested.get(name)})
        return out

    # --- changing -------------------------------------------------------------------------------------------------
    def update(self, name: str, enabled: bool | None = None, fields: dict[str, str | None] | None = None) -> None:
        """Turn a connector on or off, and set (a string) or clear (None or "") its fields. Unknown: ValueError."""
        if name not in SPECS:
            raise KeyError(name)
        fields = fields or {}
        unknown = set(fields) - set(SPECS[name].fields)
        if unknown:
            raise ValueError("unknown field")
        with self._lock:
            entry = self._data.setdefault(name, _blank(name))
            sources = entry.setdefault("sources", {})
            if enabled is not None:
                entry["enabled"] = bool(enabled)
            for field, value in fields.items():
                value = (value or "").strip()[:MAX_VALUE]
                cleared = set(entry["cleared"])
                if value:
                    entry["fields"][field] = value
                    sources[field] = "admin"  # Settings wins over its mounted file from now on
                    cleared.discard(field)
                else:
                    entry["fields"].pop(field, None)
                    sources.pop(field, None)
                    cleared.add(field)  # never seeded again
                entry["cleared"] = sorted(cleared)
            self._write()
            self.version += 1
            if fields:
                self.tested.pop(name, None)  # a new key: the old result no longer says anything


def of(state: Any) -> Store:
    """The app's store, loaded and seeded on first use (blocking: the first call comes from a worker thread or
    startup)."""
    found = getattr(state, "_connectors", None)
    if found is None:
        found = Store(state.settings.data_dir / "secrets" / FILE_NAME)
        found.load()
        found.seed(state.settings)
        found.country = str(state.settings.chart_country).lower()  # the chart connector's country (app/charts.py)
        state._connectors = found
    return found


def peek(state: Any) -> Store | None:
    """The store if it was made already (never blocks)."""
    return getattr(state, "_connectors", None)


# --- Test: one server-side call per connector ---------------------------------------------------------------------
def _request(http: httpx.AsyncClient, name: str, store: Store) -> httpx.Request | None:
    key = store.value(name, "api_key")
    if not key:
        return None
    timeout = httpx.Timeout(TEST_TIMEOUT)
    if name == "tmdb":
        return http.build_request("GET", "https://api.themoviedb.org/3/configuration", params={"api_key": key},
                                  timeout=timeout)
    if name == "fanarttv":  # a film every key may read (The Matrix)
        return http.build_request("GET", "https://webservice.fanart.tv/v3/movies/603", params={"api_key": key},
                                  timeout=timeout)
    if name == "mediux":  # MediUX's own client checks a key so (github.com/mediux-team/aura, validate_token.go)
        return http.build_request("GET", "https://images.mediux.io/users/me", timeout=timeout,
                                  headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    if name == "opensubtitles":
        user, password = store.value(name, "username"), store.value(name, "password")
        if not user or not password:
            return None
        from app.subfinder import OpenSubtitles

        return http.build_request("POST", f"{OpenSubtitles.BASE}/login", timeout=timeout,
                                  json={"username": user, "password": password},
                                  headers={"Api-Key": key, "Accept": "application/json",
                                           "User-Agent": "Clearstream v1"})
    return None


def refused(store: Store, name: str) -> None:
    """Day 31 (docs/OPERATIONS.md "What Clearstream looks after by itself"): the service refused the stored key while
    Clearstream used it (not a Test press). Kept as the connector's last result, so its card says "The service refused
    this key" and ``keys_note`` tells the owner; a later answer that works clears it (``accepted``)."""
    tested = getattr(store, "tested", None)
    if isinstance(tested, dict):
        tested[name] = {"ok": False, "error": "rejected", "at": time.time()}


def accepted(store: Store, name: str) -> None:
    tested = getattr(store, "tested", None)
    if isinstance(tested, dict) and (tested.get(name) or {}).get("error") == "rejected":
        tested[name] = {"ok": True, "error": None, "at": time.time()}


def keys_note(state: Any) -> str | None:
    """A key that stopped working, in plain words, for Settings and the Health page; None when every key works.
    Sources: a connector's last result (a Test or a refusal in use), and the subtitle sweep's pause after a 401/403
    (``subfinder.pause``)."""
    names = []
    store = peek(state)
    if store is not None:
        names = [SPECS[n].label for n in SPECS if (store.tested.get(n) or {}).get("error") == "rejected"]
    if "OpenSubtitles" not in names:
        from app.subfinder import PAUSE_KEY, paused_for

        try:
            raw = state.db.get_setting(PAUSE_KEY)
            if raw and json.loads(raw).get("status") in (401, 403) and paused_for(state.db) > 0:
                names.append("OpenSubtitles")
        except (ValueError, AttributeError, OSError, sqlite3.Error):
            pass  # an unreadable pause says nothing
    if not names:
        return None
    which = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    one = len(names) == 1
    return (f"Your {which} {'key' if one else 'keys'} stopped working. Update {'it' if one else 'them'} in Settings → "
            "Connectors.")


def kind(status: int) -> str | None:
    """An upstream status as an error kind (None: it worked)."""
    if 200 <= status < 300:
        return None
    if status in (401, 403):
        return "rejected"
    if status == 429:
        return "rate_limited"
    return "upstream_error"


async def test(state: Any, name: str, store: Store) -> dict[str, Any]:
    """One call to the service with the stored key: {"ok", "error", "at"}. A Test within TEST_EVERY seconds of the last
    answers that result again. The key never leaves the server except in this call to its own service."""
    last = store.tested.get(name)
    now = time.time()
    if last and now - last["at"] < TEST_EVERY:
        return last
    error: str | None
    request = None if name == "charts" else _request(state.http, name, store)
    if name == "charts":  # no key: one entry of the chart, read as the idle screen reads it (no cookie, capped)
        from app import charts

        try:
            error = kind((await charts.read(state.http, charts.feed_url(charts.country(store), 1)))[0])
        except (asyncio.TimeoutError, httpx.TimeoutException):
            error = "timeout"
        except (OSError, httpx.HTTPError):
            error = "unreachable"
    elif request is None:
        error = "not_set"
    else:
        try:
            answer = await state.http.send(request, follow_redirects=False)
            await answer.aclose()
            error = kind(answer.status_code)
        except httpx.TimeoutException:
            error = "timeout"
        except httpx.HTTPError:
            error = "unreachable"
    result = {"ok": error is None, "error": error, "at": now}
    store.tested[name] = result
    log.info("connector tested", extra={"connector": name, "result": error or "ok"})
    return result
