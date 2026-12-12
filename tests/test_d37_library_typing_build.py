"""#507 review m4 (docs/UI.md "Batch C", C1): Quick Play's typed search reuses this account's own library build.

Quick Play asks ``/api/library?q=…&typing=1`` on every typed pause, and each read was the whole library build (a
qBittorrent read, the grouping, the naming). Production answered ``/api/library`` at p50 290 ms, p90 580 ms. A typed
read now reuses the account's own build for ``LIBRARY_Q_SECONDS``. Every other read, ``q`` or not, still builds
afresh. A build is counted by its ``cached_titles`` call, one a build. The member-A/B tests are the privacy checklist's
(docs/SECURITY.md "Privacy checklist"): B's first typed read costs a build whether or not A typed, B never gets A's
played marks, and A's next typed read is unchanged by B's.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.routers import library
from tests.test_accounts import create, member


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    made: list[int] = []
    real = library.cached_titles

    def counted(*args: object, **kwargs: object) -> object:  # the real call, counted
        made.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(library, "cached_titles", counted)
    yield made


def _films(client: TestClient) -> dict[str, int]:
    state = client.app.state.cs  # type: ignore[attr-defined]
    now = time.time()
    with state.db.connect() as conn:
        for i, name in enumerate(("Harbor Lights", "Paper Kites")):
            conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                         "VALUES(0, ?, ?, 'video', 'video/x-matroska', 1000, ?, ?)",
                         (f"Films/{name} (2010)/{name} (2010).mkv", f"{name} (2010)", now - i, now))
        return {r[0]: r[1] for r in conn.execute("SELECT title, id FROM media")}


def typed(client: TestClient, q: str, made: list[int]) -> tuple[int, dict]:
    before = len(made)
    answer = client.get("/api/library", params={"q": q, "page_size": 48, "typing": 1})
    assert answer.status_code == 200, answer.text
    return len(made) - before, answer.json()


def test_a_typed_search_reuses_the_build_and_every_other_read_builds(authed: TestClient, builds: list[int]) -> None:
    _films(authed)
    assert typed(authed, "harbor", builds)[0] == 1, "the first typed read builds"
    work, found = typed(authed, "kites", builds)
    assert work == 0, "the next typed read rebuilt the library"
    assert [g["name"] for g in found["items"]] == ["Paper Kites"]
    before = len(builds)
    authed.get("/api/library", params={"q": "kites", "page_size": 48})  # the Library page's own search: fresh
    authed.get("/api/library")
    assert len(builds) - before == 2


def test_a_typed_search_builds_again_once_its_build_is_old(authed: TestClient, builds: list[int],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    _films(authed)
    typed(authed, "harbor", builds)
    monkeypatch.setattr(library, "LIBRARY_Q_SECONDS", 0.0)
    assert typed(authed, "harbor", builds)[0] == 1


def test_b_first_typed_search_costs_a_build_whether_or_not_a_typed(authed: TestClient, builds: list[int]) -> None:
    ids = _films(authed)
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('admin', ?, 300, 6000, ?)", (ids["Harbor Lights (2010)"], time.time()))
    create(authed, "kid")
    create(authed, "rowan")
    kid, rowan = member(authed, "kid"), member(authed, "rowan")
    alone = typed(rowan, "harbor", builds)[0]  # nobody else typed
    assert typed(authed, "harbor", builds)[0] == 1
    after_a, seen = typed(kid, "harbor", builds)  # A typed just now
    assert after_a == alone == 1, "B's first typed read reused another account's build"
    assert seen["items"][0]["files"][0]["position"] == 0, "B got A's played mark"
    assert typed(authed, "harbor", builds)[0] == 0, "B's read changed A's next one"
    assert typed(authed, "harbor", builds)[1]["items"][0]["files"][0]["position"] == 300


def test_a_level_change_builds_again(authed: TestClient, builds: list[int]) -> None:
    _films(authed)
    create(authed, "kid")
    kid = member(authed, "kid")
    assert typed(kid, "harbor", builds)[0] == 1
    authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"})
    work, seen = typed(kid, "harbor", builds)
    assert work == 1, "a level set since the build was answered from it"
    assert seen["items"] == [], "an unrated film shown past the new level"
