"""Day 17 pentest cycle 17 fixes (docs/SECURITY.md "Day 17: pentest cycle 17").

1. PT-55: the rate limiter's "rate limited" line kept the request's path and method uncut, one line per sign-in per
   window: 16 sign-ins x 15,000-character paths wrote 260 KB a minute (pt17/t2_ratelimited.py). Now path and method
   are cut as the access line's, and one address writes at most ``REFUSAL_ADDRESS_LINES`` such lines a window (the
   rest share one ``over`` line per bucket, and every refusal is still counted).
2. PT-54: ``address_key`` grouped IPv6 by /64, and every tailnet node sits in one /64: one device past the shared
   read ceiling got every other device's reads refused (pt17/t2_share.out, share6). Tailnet ULA addresses are exact.
3. PT-56: the overflow line's ``top`` was tallied first-come over 16 kinds, so 16 cheap kinds hid 200 PT-13 id probes
   in ``others`` (pt17/t2_cap.out). The tally is Space-Saving now: any kind above 1/16 of the overflow is named.
"""

from __future__ import annotations

import logging
import random
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import middleware
from app.config import Settings
from app.logging_setup import JsonFormatter
from app.ratelimit import address_key
from tests.conftest import login
from tests.test_d16_security import (  # noqa: F401 - fixtures
    _capture,
    _close_windows,
    _fresh,
    _gate,
    _records,
    signed_in,
)

ATTACKER = "100.64.0.1"
LONG = "/api/" + "p" * 15000  # t2_ratelimited.py's path


def at(app: object, address: str) -> TestClient:
    return TestClient(app, client=(address, 40000))  # type: ignore[arg-type]


def _limited(caplog: Any) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "rate limited"]


def _counted(caplog: Any) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "refusals counted"]


@pytest.fixture
def tight(make_client, settings: Settings) -> Any:
    """A small mutation budget, so a flood is a few hundred requests (production: 120 a minute)."""
    return make_client(settings.model_copy(update={"rate_limit_mutation_per_minute": 3,
                                                   "rate_limit_read_per_minute": 1000}))


@pytest.fixture
def reads(make_client, settings: Settings) -> Any:
    """A small read budget (production: 600 a minute, the address ceiling 5 x that)."""
    return make_client(settings.model_copy(update={"rate_limit_read_per_minute": 3}))


def _sign_ins(app: object, address: str, n: int) -> list[TestClient]:
    clients = []
    for _ in range(n):
        c = at(app, address)
        login(c)
        assert c.get("/api/auth/session").status_code == 200  # seen valid lately: its own buckets (as the pentest's)
        clients.append(c)
    return clients


# ----- 1. PT-55: the "rate limited" line


def test_a_long_path_flood_from_many_sign_ins_writes_short_lines_and_a_bounded_number(tight, caplog) -> None:
    """t2_ratelimited.py 16 15000: before, 18 lines of 15,005-character paths a window (260 KB a minute), one per
    sign-in. Now every line is short and the address writes at most REFUSAL_ADDRESS_LINES + one ``over`` line."""
    _capture(caplog)
    clients = _sign_ins(tight.app, ATTACKER, 16)
    caplog.clear()
    refused = 0
    for c in clients:
        for _ in range(6):
            r = c.post(LONG, content=b"")
            refused += r.status_code == 429
    signed_out = at(tight.app, ATTACKER)
    for _ in range(6):
        refused += signed_out.post(LONG, content=b"").status_code == 429
    assert refused > 60, refused
    lines = _limited(caplog)
    sizes = [len(JsonFormatter().format(r)) for r in lines]
    assert max(sizes) < 500, f"before: 15,005-character paths ({max(sizes)} bytes)"
    assert all(len(r.path) <= middleware.ACCESS_FIELD_MAX and len(r.method) <= 32 for r in lines)
    assert len(lines) <= middleware.REFUSAL_ADDRESS_LINES + 1, f"before: one per sign-in ({len(lines)})"
    over = [r for r in lines if getattr(r, "over", False)]
    assert len(over) == 1 and over[0].bucket == "mutation" and over[0].client == ATTACKER
    # Every refusal is still counted: the lines themselves, their ``suppressed``, and the closed windows' counts.
    middleware._flush_refusals(tight.app.state.cs, float("inf"))
    counted = _counted(caplog)
    assert len(lines) + sum(r.suppressed for r in lines) + sum(r.suppressed for r in counted) == refused
    assert f"mutation:over:{ATTACKER}" in {r.key for r in counted}
    total = sum(sizes) + sum(len(JsonFormatter().format(r)) for r in counted)
    assert total < 16 * 1024, f"one window's lines: {total} bytes (before: 260 KB)"


def test_one_sign_in_past_its_budget_still_gets_its_own_line(tight, caplog) -> None:
    """The family case: one sign-in over its budget writes its own line as before (no ``over``), its method and a
    normal path whole."""
    _capture(caplog)
    (c,) = _sign_ins(tight.app, ATTACKER, 1)
    caplog.clear()
    codes = [c.post("/api/zz-x", content=b"").status_code for _ in range(5)]
    assert codes.count(429) >= 2
    (line,) = _limited(caplog)
    assert (line.bucket, line.method, line.path, line.suppressed) == ("mutation", "POST", "/api/zz-x", 0)
    assert not getattr(line, "over", False)


def test_the_address_s_lines_open_again_in_a_new_window(tight, caplog, monkeypatch) -> None:
    _capture(caplog)
    monkeypatch.setattr(middleware, "REFUSAL_ADDRESS_LINES", 1)
    a, b = _sign_ins(tight.app, ATTACKER, 2)
    caplog.clear()
    for c in (a, b):
        for _ in range(5):
            c.post("/api/zz-y", content=b"")
    assert [bool(getattr(r, "over", False)) for r in _limited(caplog)] == [False, True]
    state = tight.app.state.cs
    middleware._flush_refusals(state, float("inf"))
    state._refusal_places = {}  # the address's window passed
    state.limiter.reset()
    caplog.clear()
    for _ in range(5):
        b.post("/api/zz-y", content=b"")
    assert [bool(getattr(r, "over", False)) for r in _limited(caplog)] == [False], "b's own line again"


def test_a_key_open_this_window_keeps_counting_as_its_own(tight, caplog, monkeypatch) -> None:
    """Past the address's lines, a key that already wrote its line this window keeps its count (it is not moved to
    the ``over`` key), so a sign-in's count stays whole."""
    _capture(caplog)
    monkeypatch.setattr(middleware, "REFUSAL_ADDRESS_LINES", 1)
    a, b = _sign_ins(tight.app, ATTACKER, 2)
    caplog.clear()
    for _ in range(5):
        a.post("/api/zz-z", content=b"")
    for _ in range(5):
        b.post("/api/zz-z", content=b"")
    for _ in range(4):
        a.post("/api/zz-z", content=b"")
    middleware._flush_refusals(tight.app.state.cs, float("inf"))
    keys = {r.key: r.suppressed for r in _counted(caplog)}
    session = [k for k in keys if k.startswith("mutation:session:")]
    assert len(session) == 1 and keys[session[0]] == 1 + 4, keys
    assert keys[f"mutation:over:{ATTACKER}"] == 2 - 1, keys


# ----- 2. PT-54: tailnet IPv6 addresses are exact


@pytest.mark.parametrize(("host", "key"), [
    ("fd7a:115c:a1e0:ab12:4843:cd96:6200:1", "fd7a:115c:a1e0:ab12:4843:cd96:6200:1"),
    ("fd7a:115c:a1e0:ab12:4843:cd96:6200:2", "fd7a:115c:a1e0:ab12:4843:cd96:6200:2"),
    ("FD7A:115C:A1E0::5", "fd7a:115c:a1e0::5"),
    ("fd7a:115c:a1e1::1", "fd7a:115c:a1e1::/64"),  # just outside Tailscale's /48: a /64 as any other
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),  # internet addresses still group by /64
    ("100.64.0.1", "100.64.0.1"),
])
def test_tailnet_ipv6_is_exact_and_internet_ipv6_stays_per_64(host: str, key: str) -> None:
    assert address_key(host) == key


def test_one_tailnet_device_past_the_read_ceiling_leaves_another_device_s_reads(reads) -> None:
    """t2_share.out share6: device A spent its address's signed-in read ceiling (5 sign-ins' worth); device F (another
    tailnet node, the same /64) then got 20 x 429. Now F reads as it does over IPv4 (share4)."""
    a, f = "fd7a:115c:a1e0:ab12:4843:cd96:6200:1", "fd7a:115c:a1e0:ab12:4843:cd96:6200:2"
    members = [at(reads.app, a) for _ in range(6)]
    for c in members:
        login(c)
    codes = [c.get("/api/auth/session").status_code for _ in range(3) for c in members]
    assert codes.count(429) >= 3, f"A is past its address's ceiling of 5 x 3 ({codes})"
    family = at(reads.app, f)
    login(family)
    assert [family.get("/api/auth/session").status_code for _ in range(3)] == [200] * 3, "before: 429"
    assert at(reads.app, f).get("/api/auth/session").status_code == 200  # signed out too


def test_two_addresses_of_one_internet_64_still_share_a_budget(reads) -> None:
    first, second = at(reads.app, "2001:db8:1:2::1"), at(reads.app, "2001:db8:1:2::2")
    codes = [first.get("/api/auth/session").status_code for _ in range(3)]
    assert codes == [200] * 3
    assert second.get("/api/auth/session").status_code == 429, "a /64 is one subscriber line: no fresh budget"


# ----- 3. PT-56: the overflow tally


def _pentest_sequence() -> list[tuple[str, str, int]]:
    """t2_multi.py cap: 21 kinds x 3 over the keys (7 methods x 3 routes), then what it wants hidden: 200 PT-13 id
    probes, 20 CSRF-less resume writes, 10 wrong-password sign-ins."""
    kinds = [(m, r, 405) for m in ("GET", "HEAD", "OPTIONS", "DELETE", "PUT", "POST", "PATCH")
             for r in ("/api/library", "/api/media/{media_id}", "/api/playback")]
    seq = [k for k in kinds for _ in range(3)]
    seq += [("GET", "/api/media/{media_id}/display", 404)] * 200
    seq += [("PUT", "/api/playback/{media_id}", 403)] * 20
    seq += [("POST", "/api/auth/login", 401)] * 10
    return seq


def _over_record(caplog: Any, seq: list[tuple[str, str, int]]) -> logging.LogRecord:
    tally: dict = {}
    for mark in seq:
        middleware._tally(tally, mark)
    middleware._over_line([0.0, 0, 0, len(seq), 1.0, ATTACKER, tally, len(seq), 0])
    (over,) = [r for r in caplog.records if r.getMessage() == "requests repeated"]
    return over


def test_the_pentest_s_probes_are_named_after_sixteen_cheap_kinds(caplog) -> None:
    """Before: top was five of the first 16 kinds (3 each) and the 200 probes were in ``others: 277``."""
    _capture(caplog)
    over = _over_record(caplog, _pentest_sequence())
    first = over.top[0]
    assert (first["method"], first["route"], first["status"]) == ("GET", "/api/media/{media_id}/display", 404)
    assert first["repeats"] - first.get("error", 0) <= 200 <= first["repeats"], first
    named = {(t["method"], t["route"]) for t in over.top}
    assert ("PUT", "/api/playback/{media_id}") in named, "20 of 293: above 1/16"
    assert over.others == over.repeats - sum(t["repeats"] for t in over.top) >= 0
    line = JsonFormatter().format(over)
    assert '"route": "/api/media/{media_id}/display"' in line and '"error": ' in line


def test_any_kind_above_a_sixteenth_is_always_named_with_honest_bounds(caplog) -> None:
    """Space-Saving's promise on random streams: the counts add up to all folded requests, every kind above
    1/ACCESS_OVER_TALLY of them is in the tally (and in ``top``), and each count is within its ``error``."""
    rng = random.Random(17)  # noqa: S311 - replayed test streams, not a secret
    for _round in range(40):
        heavy = [("GET", f"/h{i}", 200) for i in range(rng.randint(1, 6))]
        light = [("GET", f"/l{i}", 404) for i in range(rng.randint(20, 80))]
        seq = [rng.choice(heavy) for _ in range(rng.randint(50, 300))] + [rng.choice(light) for _ in range(400)]
        rng.shuffle(seq)
        tally: dict = {}
        for mark in seq:
            middleware._tally(tally, mark)
        assert len(tally) <= middleware.ACCESS_OVER_TALLY
        assert sum(n for n, _e in tally.values()) == len(seq)
        true = {m: seq.count(m) for m in set(seq)}
        for mark, (n, e) in tally.items():
            assert n - e <= true[mark] <= n
        for mark, count in true.items():
            if count > len(seq) / middleware.ACCESS_OVER_TALLY:
                assert mark in tally, (mark, count, len(seq))
    caplog.clear()
    _capture(caplog)
    eight = [("GET", f"/k{i}", 200) for i in range(8)] * 40  # eight kinds, each 1/8: all named, not only the top 5
    over = _over_record(caplog, eight)
    assert len(over.top) == 8 and over.others == 0


def test_the_overflow_line_through_the_app_names_the_probes(signed_in, caplog, monkeypatch) -> None:  # noqa: F811
    """The same shape through the middleware: past the address's one key, 16 cheap kinds (HEAD and OPTIONS on eight
    read routes, 3 each), then 60 PT-13 id probes. Before: ``top`` was five of the 16 kinds; the probes, ``others``."""
    _capture(caplog)
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_KEYS", 1)
    _fresh(signed_in)
    signed_in.get("/api/auth/session")  # the address's one key
    routes = ["/api/library", "/api/playback", "/api/media", "/api/auth/session", "/api/playback/next-up",
              "/api/media/1", "/api/settings", "/api/playback/1"]
    for route in routes:
        for method in ("HEAD", "OPTIONS"):
            for _ in range(3):
                signed_in.request(method, route)
    probes = {signed_in.get(f"/api/media/{900000 + n}/display").status_code for n in range(60)}
    assert len(probes) == 1
    _close_windows(signed_in)
    (over,) = [r for r in _records(caplog, "requests repeated") if r.route == middleware._OVER]
    assert len({(t["method"], t["route"]) for t in over.top} | {("x", "y")}) > 1
    first = over.top[0]
    assert (first["method"], first["route"]) == ("GET", "/api/media/{media_id}/display"), over.top
    assert over.repeats == 48 + 60 and over.others == over.repeats - sum(t["repeats"] for t in over.top)
    assert over.refused + over.signed_in + over.signed_out == over.repeats, "day 17's split unchanged"
    seen = _gate().scan([JsonFormatter().format(r) for r in _records(caplog)])
    assert seen["kinds"].get("over the address cap", 0) <= over.signed_in, seen  # the gate reads the line as before
