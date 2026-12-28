"""#248 (docs/UI.md "#248: one build for a typed name"): letters typed while the library is building share its build.

The test iPhone typed 7 letters into the search box; each asked /api/library and each built the whole library, the
later ones while the earlier ones still built (3.5-6.2 s each, overlapping). A typed read (``typing=1``) now waits
for this account's build running now when its key is the same, and the key holds the library's stock, so a film
added within LIBRARY_Q_SECONDS still shows on the next letter. Accounts never share (the privacy checklist,
docs/SECURITY.md): a member's typed read never waits for another account's build. Fails before #248: 4 builds for 4
overlapping letters, and the film added meanwhile missing.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.routers import library
from tests.helpers import PATIENT, wait_until
from tests.test_accounts import create, member


class Builds(list):
    fail = threading.Event  # set: the next build fails
    open = threading.Event  # cleared: a build waits here, so the next letters come while it runs
    stocks = 0  # reads that got as far as the library's stock (each before it looks for a build to share)


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> Iterator[Builds]:
    made = Builds()
    made.fail = fail = threading.Event()
    made.open = gate = threading.Event()
    gate.set()

    def counted(*args: object, **kwargs: object) -> object:  # off the loop (asyncio.to_thread): a build held open
        made.append("build")
        assert gate.wait(PATIENT), "the build was never let go"
        if fail.is_set():
            fail.clear()
            raise RuntimeError("the build failed")
        return real(*args, **kwargs)

    def stock(state: object) -> object:
        made.stocks += 1
        return real_stock(state)

    real, real_stock = library.cached_titles, library.library_stock
    monkeypatch.setattr(library, "cached_titles", counted)
    monkeypatch.setattr(library, "library_stock", stock)
    yield made


def add(client: TestClient, name: str, age: float = 0.0) -> int:
    state = client.app.state.cs  # type: ignore[attr-defined]
    now = time.time()
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES(0, ?, ?, 'video', 'video/x-matroska', 1000, ?, ?)",
                     (f"Films/{name} (2010)/{name} (2010).mkv", f"{name} (2010)", now - age, now))
        return int(conn.execute("SELECT id FROM media WHERE title=?", (f"{name} (2010)",)).fetchone()[0])


def typed(client: TestClient, q: str) -> dict:
    answer = client.get("/api/library", params={"q": q, "typing": 1})
    assert answer.status_code == 200, answer.text
    return answer.json()


def together(builds: Builds, *calls: tuple[TestClient, str]) -> list[dict]:
    """Letters typed one after another, each while the first one's build still runs: the build is held until every
    letter has read the stock. No wall-clock bet (docs/CI.md "The timing lint")."""
    builds.open.clear()
    with ThreadPoolExecutor(len(calls)) as pool:
        futures = []
        for n, (client, q) in enumerate(calls, 1):
            futures.append(pool.submit(typed, client, q))
            assert wait_until(lambda n=n: builds.stocks >= n), f"{q!r} never reached the server"
        builds.open.set()
        return [f.result() for f in futures]


def names(answer: dict) -> list[str]:
    return [g["name"] for g in answer["items"]]


def test_letters_typed_while_it_builds_share_one_build(authed: TestClient, builds: Builds) -> None:
    add(authed, "Harbor Lights")
    add(authed, "Paper Kites", 1)
    answers = together(builds, (authed, "ha"), (authed, "har"), (authed, "harb"), (authed, "harbo"))
    assert len(builds) == 1, f"{len(builds)} builds for 4 overlapping letters"
    assert [names(a) for a in answers] == [["Harbor Lights"]] * 4
    assert names(typed(authed, "kites")) == ["Paper Kites"] and len(builds) == 1, "the next letter built again"


def test_a_film_added_within_the_window_shows_on_the_next_letter(authed: TestClient, builds: Builds) -> None:
    add(authed, "Harbor Lights")
    assert names(typed(authed, "harbor")) == ["Harbor Lights"]
    add(authed, "Harbor Nights", 1)  # the indexer found a new film 2 s later
    assert sorted(names(typed(authed, "harbor"))) == ["Harbor Lights", "Harbor Nights"], "the new film is missing"
    assert len(builds) == 2
    assert len(typed(authed, "harbor n")["items"]) == 1 and len(builds) == 2, "an unchanged library built again"


def test_a_film_removed_within_the_window_is_gone_on_the_next_letter(authed: TestClient, builds: Builds) -> None:
    add(authed, "Harbor Lights")
    gone = add(authed, "Harbor Nights", 1)
    assert len(typed(authed, "harbor")["items"]) == 2
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("DELETE FROM media WHERE id=?", (gone,))
    assert names(typed(authed, "harbor")) == ["Harbor Lights"]


def test_a_failed_build_lets_the_letter_waiting_for_it_build_its_own(authed: TestClient, builds: Builds) -> None:
    add(authed, "Harbor Lights")
    builds.fail.set()
    builds.open.clear()
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(authed.get, "/api/library", params={"q": "ha", "typing": 1})
        assert wait_until(lambda: builds), "the first letter never built"
        second = pool.submit(typed, authed, "har")
        assert wait_until(lambda: builds.stocks >= 2), "the second letter never reached the server"
        builds.open.set()
        with pytest.raises(RuntimeError):
            first.result()
        assert names(second.result()) == ["Harbor Lights"]
    assert len(builds) == 2
    assert not getattr(authed.app.state.cs, library.LIBRARY_BUILDING), "a build left marked as running"  # type: ignore[attr-defined]


def test_b_typed_read_never_waits_for_a_s_build(authed: TestClient, builds: Builds) -> None:
    ids = {"Harbor Lights": add(authed, "Harbor Lights")}
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('admin', ?, 300, 6000, ?)", (ids["Harbor Lights"], time.time()))
    create(authed, "kid")
    kid = member(authed, "kid")
    a, b = together(builds, (authed, "harbor"), (kid, "harbor"))
    assert len(builds) == 2, "B's typed read was answered from A's build"
    assert a["items"][0]["files"][0]["position"] == 300
    assert b["items"][0]["files"][0]["position"] == 0, "B got A's played mark"
