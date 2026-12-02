"""Day 22 polish (docs/BRAND.md "Day 22: polish"): what the web's screens outside the player say, server side."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.routers.auth import tv_name
from app.routers.torrents import NEVER_FOUND
from tests.helpers import screen
from tests.test_device_signin import bearer_session


@pytest.fixture
def tv(authed: TestClient) -> Iterator[TestClient]:
    other = screen(authed)
    yield other
    other.__exit__(None, None, None)


def test_settings_devices_names_a_tv_as_the_family_knows_it(tv: TestClient, authed: TestClient) -> None:
    """U22-5: "Clearstream TV (webos)" x3 and "(tizen)" x2 were platform code names. Before: the code name."""
    for client in ("Clearstream TV (webos)", "Clearstream TV (tizen)", "Clearstream TV (Android TV)",
                   "Clearstream TV (Roku)", "Clearstream Roku (Living room)"):
        bearer_session(tv, authed, client)
    tvs = sorted(r["client"] for r in authed.get("/api/auth/devices").json() if r["kind"] == "device")
    assert tvs == ["Android TV", "Clearstream Roku (Living room)", "LG TV", "Roku TV", "Samsung TV"]
    with authed.app.state.cs.db.connect() as conn:  # display only: the stored name stays
        assert conn.execute("SELECT COUNT(*) FROM sessions WHERE client = 'Clearstream TV (webos)'").fetchone()[0] == 1


def test_tv_name_keeps_names_it_does_not_know() -> None:
    assert tv_name("Clearstream TV (webOS)") == "LG TV"
    assert tv_name("Clearstream TV (Living room)") == "Clearstream TV (Living room)"
    assert tv_name("Chrome on Windows") == "Chrome on Windows"


def test_a_removed_magnet_says_why_in_plain_words() -> None:
    """U22-6: "never found its details" was technical; the stuck row's own words are "No one is sharing this copy"."""
    assert NEVER_FOUND == "No one was sharing this copy, so it was removed."
