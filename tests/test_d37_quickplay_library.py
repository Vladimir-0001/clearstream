"""Day 37 audit (docs/UI.md "Batch C", C1): Quick Play's library search is the real ``/api/library`` ``q`` search.

Quick Play filtered the newest 48 library titles in the browser, so an owned film older than those showed only as a
catalog "Open" result. It now asks ``/api/library?q=<typed>&page_size=48`` (tests/d37_quickplay_library_search.cjs
renders it). This pins, on the real route with a library of 60 films, that the old ask could never hold the oldest
film and the new one finds it.
"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient


def _sixty_films(client: TestClient) -> None:
    state = client.app.state.cs  # type: ignore[attr-defined]
    now = time.time()
    names = ["Harbor Lights", *(f"Film Number {i:02d}" for i in range(1, 60))]  # Harbor Lights: the oldest
    with state.db.connect() as conn:
        conn.executemany(
            "INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
            "VALUES(0, ?, ?, 'video', 'video/x-matroska', 1000, ?, ?)",
            [(f"Films/{name} (2010)/{name} (2010).mkv", f"{name} (2010)", now - 6000 + i * 100, now)
             for i, name in enumerate(names)])


def test_the_newest_48_never_held_an_older_owned_film_and_the_q_search_finds_it(authed: TestClient) -> None:
    _sixty_films(authed)
    newest = authed.get("/api/library", params={"page_size": 48})
    assert newest.status_code == 200, newest.text
    assert newest.json()["total"] == 60
    assert "Harbor Lights" not in {g["name"] for g in newest.json()["items"]}, "the old pool held it after all"
    found = authed.get("/api/library", params={"q": "harbor", "page_size": 48}).json()
    assert [g["name"] for g in found["items"]] == ["Harbor Lights"]
    assert found["items"][0]["files"], "found with its file, so Quick Play plays it at once"
