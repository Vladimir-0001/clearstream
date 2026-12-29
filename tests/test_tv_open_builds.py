"""TV open speed (docs/notes/tv/open-one-build.md): one library build for all the pages of one load.

The TV's Home waits for the whole library, asked as ``/api/library?page_size=100&page=N`` page after page
(apps/tv-web/www/js/app.js ``loadLibrary``). Each page built the whole library again: production's access log had
4 pages in a row 79 times, 1.7 s of server time at the median. A later page now reuses its account's build from page 1
under the same key (level, admin, generation, playback changes, stock) for ``LIBRARY_Q_SECONDS``, as a typed read does.
A build is counted by its ``cached_titles`` call, one a build (tests/test_d37_library_typing_build.py).
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app import titlepick
from app.routers import library
from tests.test_accounts import create, member
from tests.test_d37_library_typing_build import builds  # noqa: F401  (the fixture)

FILMS = 250


def _films(client: TestClient, n: int = FILMS) -> None:
    state = client.app.state.cs  # type: ignore[attr-defined]
    now = time.time()
    with state.db.connect() as conn:
        conn.executemany("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                         "VALUES(0, ?, ?, 'video', 'video/x-matroska', 1000, ?, ?)",
                         [(f"Films/Film {i:03} (2010)/Film {i:03} (2010).mkv", f"Film {i:03} (2010)", now - i, now)
                          for i in range(n)])


def tv_open(client: TestClient) -> list[str]:
    """The TV's loadLibrary: page_size 100, page after page until the total is in."""
    names: list[str] = []
    for page in range(1, 50):
        got = client.get("/api/library", params={"page_size": 100, "page": page})
        assert got.status_code == 200, got.text
        data = got.json()
        names += [g["name"] for g in data["items"]]
        if len(names) >= data["total"] or not data["items"]:
            break
    return names


def test_one_tv_open_is_one_build(authed: TestClient, builds: list[int]) -> None:  # noqa: F811
    _films(authed)
    names = tv_open(authed)
    assert len(names) == FILMS and len(set(names)) == FILMS, "every film once, none twice or missing"
    assert len(builds) == 1, f"{len(builds)} builds for one open of 3 pages"
    assert len(tv_open(authed)) == FILMS
    assert len(builds) == 2, "the next open's page 1 builds afresh"


def test_a_later_page_after_a_change_builds_again(authed: TestClient, builds: list[int]) -> None:  # noqa: F811
    _films(authed)
    authed.get("/api/library", params={"page_size": 100, "page": 1})
    state = authed.app.state.cs  # type: ignore[attr-defined]
    with state.db.connect() as conn:  # a film added between page 1 and page 2: the stock changed
        conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES(0, 'Films/New (2011)/New (2011).mkv', 'New (2011)', 'video', 'video/x-matroska', 1, ?, ?)",
                     (time.time(), time.time()))
    authed.get("/api/library", params={"page_size": 100, "page": 2})
    assert len(builds) == 2


def test_a_later_page_builds_again_once_its_build_is_old(authed: TestClient, builds: list[int],  # noqa: F811
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    _films(authed)
    authed.get("/api/library", params={"page_size": 100, "page": 1})
    monkeypatch.setattr(library, "LIBRARY_Q_SECONDS", 0.0)
    authed.get("/api/library", params={"page_size": 100, "page": 2})
    assert len(builds) == 2


def test_another_persons_later_page_is_their_own_build(authed: TestClient, builds: list[int]) -> None:  # noqa: F811
    _films(authed, 150)
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        last = conn.execute("SELECT id FROM media ORDER BY mtime LIMIT 1").fetchone()[0]  # page 2's film
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('admin', ?, 300, 6000, ?)", (last, time.time()))
    create(authed, "kid")
    kid = member(authed, "kid")
    authed.get("/api/library", params={"page_size": 100, "page": 1})
    got = kid.get("/api/library", params={"page_size": 100, "page": 2}).json()
    assert len(builds) == 2, "the kid's page 2 reused the admin's build"
    assert all(f["position"] == 0 for g in got["items"] for f in g["files"]), "the kid got the admin's played mark"


def test_a_later_page_after_a_title_correction_builds_again(authed: TestClient, builds: list[int]) -> None:  # noqa: F811
    """#1268 review: a file corrected to another title (another rating) between a restricted person's page 1 and page 2
    is never answered from page 1's build. The key's playback changes count corrections (``watching_changes``)."""
    _films(authed)
    create(authed, "kid")
    kid = member(authed, "kid")
    kid.get("/api/library", params={"page_size": 100, "page": 1})
    state = authed.app.state.cs  # type: ignore[attr-defined]
    with state.db.connect() as conn:
        last = conn.execute("SELECT id FROM media ORDER BY mtime LIMIT 1").fetchone()[0]  # a page-3 film
        titlepick.choose(conn, [last], titlepick.Pick("movie", "tt0000123", "Another Film", "2010"))
    kid.get("/api/library", params={"page_size": 100, "page": 2})
    assert len(builds) == 2, "page 2 answered from the build before the correction"
