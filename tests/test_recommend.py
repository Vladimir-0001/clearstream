"""Home recommendations built from the library, watch history and My List."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from app.entertainment import Title
from app.recommend import Seed, rank
from tests.conftest import Upstream


def film(identity: int, name: str, genres: list[str], *, directors: list[str] | None = None,
         cast: list[str] | None = None, rating: str = "7.0", kind: str = "movie") -> Title:
    return Title(id=f"tt{identity:07d}", kind=kind, title=name, genres=genres, directors=directors or [],
                 cast=cast or [], rating=rating)


def test_ranks_by_shared_genres_and_people_and_skips_what_you_have() -> None:
    groundhog_day = film(1, "Groundhog Day", ["Sci-Fi", "Drama"], directors=["Christopher Nolan"])
    larkspur = film(2, "Larkspur", ["Comedy", "Crime"], kind="series")
    seeds = [Seed(groundhog_day, 3.0, watched_at=100), Seed(larkspur, 2.0)]
    candidates = [
        film(10, "Tenet", ["Action", "Sci-Fi"], directors=["Christopher Nolan"]),
        film(11, "Arrival", ["Sci-Fi", "Drama"], rating="7.9"),
        film(12, "The Fine Gents", ["Comedy", "Crime"]),
        film(13, "Kinfall", ["Horror"], rating="8.5"),  # nothing in common: never recommended
        groundhog_day,  # already in the library
    ]
    picks = rank(seeds, candidates, exclude={groundhog_day.id, larkspur.id})
    assert [p["title"] for p in picks] == ["Tenet", "Arrival", "The Fine Gents"]
    assert picks[0]["reason"] == "From Christopher Nolan"
    assert picks[1]["reason"] == "Sci-Fi · Drama"
    assert rank([], candidates, set()) == []


UPSTREAM_SITA = {
    "meta": {"id": "tt1172203", "imdb_id": "tt1172203", "type": "movie", "name": "Sita Sings the Blues",
             "releaseInfo": "2008", "genre": ["Animation", "Comedy"], "director": ["Nina Paley"]},
}


def catalog(*metas: dict[str, object]) -> dict[str, object]:
    return {"metas": [{"type": "movie", "imdb_id": m["id"], **m} for m in metas]}


def test_recommendations_endpoint_uses_the_library_and_watch_history(authed: TestClient, upstream: Upstream) -> None:
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1172203.json"] = lambda r: httpx.Response(200, json=UPSTREAM_SITA)
    animation = catalog(
        {"id": "tt0245429", "name": "Spirited Away", "genre": ["Animation", "Family"], "imdbRating": "8.6"},
        {"id": "tt1172203", "name": "Sita Sings the Blues", "genre": ["Animation", "Comedy"]},
    )
    comedy = catalog(
        {"id": "tt0118715", "name": "The Big Lebowski", "genre": ["Comedy", "Crime"]},
        {"id": "tt2125666", "name": "Persepolis", "genre": ["Animation", "Drama"], "director": ["Nina Paley"]},
    )
    upstream.routes["cinemeta-catalogs.strem.io/top/catalog/movie/top/genre=Animation.json"] = (
        lambda r: httpx.Response(200, json=animation))
    upstream.routes["cinemeta-catalogs.strem.io/top/catalog/movie/top/genre=Comedy.json"] = (
        lambda r: httpx.Response(200, json=comedy))
    state = authed.app.state.cs  # type: ignore[attr-defined]
    state.indexer.scan()
    assert authed.get("/api/entertainment/title/movie/tt1172203").status_code == 200  # metadata cached
    media_id = next(m["id"] for m in authed.get("/api/media").json()["items"] if "Sita" in m["title"])
    assert authed.put(f"/api/playback/{media_id}", json={"position": 600, "duration": 4900}).status_code in (200, 204)

    data = authed.get("/api/entertainment/recommendations").json()
    titles = [t["title"] for t in data["for_you"]]
    assert "Sita Sings the Blues" not in titles  # already in the library
    assert titles[0] == "Persepolis"  # shares a genre and the director
    assert {"Spirited Away", "The Big Lebowski"} <= set(titles)
    assert data["because"] is None  # discovery rows now use disjoint pools


def install_pool(monkeypatch, authed, count=80):
    from app import recommend
    pool = [film(100 + i, f"Pick {i}", ["Drama" if i % 2 else "Comedy"], kind="movie" if i % 3 else "series")
            .model_copy(update={"backdrop": "https://images.metahub.space/background/medium/tt0000100/img", "year": str(1970 + i % 50)})
            for i in range(count)]
    calls = []

    async def seeds(state, username):
        return []

    async def popular(kind, genre, skip=0):
        calls.append((kind, genre, skip))
        return [t for t in pool if t.kind == kind]

    monkeypatch.setattr(recommend, "library_seeds", seeds)
    monkeypatch.setattr(authed.app.state.cs.entertainment, "popular", popular)
    return pool, calls


def keys(data):
    cards = ([data["hero"]] if data["hero"] else []) + data["for_you"] + data["explore"]
    identities = [(t["kind"], t["id"]) for t in cards]
    assert len(identities) == len(set(identities)), "No duplicates across hero and discovery rows"
    return set(identities)


def test_slates_stay_stable_then_refresh_without_repeats(monkeypatch, authed, fake_qbit):
    _, calls = install_pool(monkeypatch, authed)
    first = authed.get("/api/entertainment/recommendations").json()
    fetches = len(calls)
    assert first == authed.get("/api/entertainment/recommendations").json()
    assert len(calls) == fetches
    second = authed.post("/api/entertainment/recommendations/refresh").json()
    assert len(keys(first)) == 21 and len(keys(second)) == 21
    assert not keys(first) & keys(second)
    assert first["hero"]["id"] != second["hero"]["id"]
    assert len(calls) <= 24  # bounded candidate fetches across two generations
    assert not fake_qbit.added
    assert not any("torrents/add" in path for path in fake_qbit.calls)


def test_discovery_cards_say_what_sets_each_apart() -> None:
    from app.recommend import discovery_reason, profile

    taste = profile([Seed(film(1, "Arrival", ["Sci-Fi", "Drama"]), 3.0)])
    western = film(2, "Unforgiven", ["Drama", "Western"]).model_copy(update={"year": "1992"})
    assert discovery_reason(western, taste) == "Western · 1990s"  # the genre new to this account
    acclaimed = film(3, "Spirited Away", ["Animation"], rating="8.6").model_copy(update={"year": "2001"})
    assert discovery_reason(acclaimed, taste) == "Highly rated · Animation"
    assert discovery_reason(film(4, "Untitled", []), taste) == "Popular now"


def test_something_different_cards_have_their_own_captions(monkeypatch, authed):
    """Every card in the row was captioned with the row's own name (audit 2026-11-17)."""
    install_pool(monkeypatch, authed)
    data = authed.get("/api/entertainment/recommendations").json()
    reasons = [t["reason"] for t in data["explore"]]
    assert reasons and "Something different" not in reasons and all(reasons)
    assert len(set(reasons)) > 1
    assert all(t["reason"] != "Discover something new" for t in data["for_you"])


def test_dismiss_undo_small_pool_and_account_isolation(monkeypatch, authed, fake_qbit):
    pool, _ = install_pool(monkeypatch, authed, 1)
    title = pool[0]
    endpoint = f"/api/entertainment/recommendations/dismiss/{title.kind}/{title.id}"
    assert authed.get("/api/entertainment/recommendations").json()["hero"]["id"] == title.id
    assert authed.put(endpoint).status_code == 204
    assert not keys(authed.get("/api/entertainment/recommendations").json())
    with authed.app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT dismissed FROM recommendation_feedback WHERE username='admin'").fetchone()[0] == 1
        assert not conn.execute("SELECT * FROM recommendation_feedback WHERE username='other'").fetchall()
    assert authed.delete(endpoint).status_code == 204
    assert authed.get("/api/entertainment/recommendations").json()["hero"]["id"] == title.id
    assert not fake_qbit.added


def test_feedback_and_refresh_require_csrf(monkeypatch, authed):
    pool, _ = install_pool(monkeypatch, authed, 1)
    authed.headers.pop("X-CSRF-Token")
    assert authed.post("/api/entertainment/recommendations/refresh").status_code == 403
    endpoint = f"/api/entertainment/recommendations/dismiss/{pool[0].kind}/{pool[0].id}"
    assert authed.put(endpoint).status_code == 403
    assert authed.delete(endpoint).status_code == 403


def test_failure_keeps_saved_picks_but_never_resurrects_dismissed(monkeypatch, authed):
    from app.providers import ProviderError
    install_pool(monkeypatch, authed)
    first = authed.get("/api/entertainment/recommendations").json()
    hero = first["hero"]
    assert authed.put(f'/api/entertainment/recommendations/dismiss/{hero["kind"]}/{hero["id"]}').status_code == 204

    async def failed(*args):
        raise ProviderError("fixture offline")

    monkeypatch.setattr(authed.app.state.cs.entertainment, "popular", failed)
    fallback = authed.get("/api/entertainment/recommendations").json()
    assert fallback["stale"] is True
    assert (hero["kind"], hero["id"]) not in keys(fallback)
    assert keys(fallback)


def test_slate_survives_application_restart(monkeypatch, authed, make_client, settings):
    from tests.conftest import login
    install_pool(monkeypatch, authed)
    first = authed.get("/api/entertainment/recommendations").json()
    restarted = make_client(settings)
    login(restarted)
    assert restarted.get("/api/entertainment/recommendations").json() == first


def test_real_accounts_do_not_share_feedback_and_delete_cleans_it(monkeypatch, authed):
    from tests.test_accounts import create, member
    pool, _ = install_pool(monkeypatch, authed, 1)
    create(authed)
    other = member(authed)
    try:
        title = pool[0]
        endpoint = f"/api/entertainment/recommendations/dismiss/{title.kind}/{title.id}"
        assert other.get("/api/entertainment/recommendations").json()["hero"]["id"] == title.id
        assert other.put(endpoint).status_code == 204
        assert not keys(other.get("/api/entertainment/recommendations").json())
        assert keys(authed.get("/api/entertainment/recommendations").json())
        assert authed.delete("/api/admin/accounts/rowan").status_code == 204
        with authed.app.state.cs.db.connect() as conn:
            for query in ("SELECT * FROM recommendation_feedback WHERE username=?",
                          "SELECT * FROM recommendation_slates WHERE username=?"):
                assert not conn.execute(query, ("rowan",)).fetchall()
    finally:
        other.__exit__(None, None, None)


def test_expired_slate_rotates_and_empty_provider_is_honest(monkeypatch, authed):
    _, calls = install_pool(monkeypatch, authed)
    first = authed.get("/api/entertainment/recommendations").json()
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE recommendation_slates SET created_at=0")
    second = authed.get("/api/entertainment/recommendations").json()
    assert not keys(first) & keys(second)
    assert len(calls) > 4

    async def empty(*args):
        return []

    monkeypatch.setattr(authed.app.state.cs.entertainment, "popular", empty)
    result = authed.post("/api/entertainment/recommendations/refresh").json()
    assert not keys(result)
    assert result["stale"] is False


def test_dismiss_preserves_every_other_slot_and_undo_restores(monkeypatch, authed):
    install_pool(monkeypatch, authed)
    first = authed.get("/api/entertainment/recommendations").json()
    for section in ("hero", "for_you", "explore"):
        title = first[section] if section == "hero" else first[section][3]
        endpoint = f"/api/entertainment/recommendations/dismiss/{title['kind']}/{title['id']}"
        assert authed.put(endpoint).status_code == 204
        changed = authed.get("/api/entertainment/recommendations").json()
        assert len(keys(first) & keys(changed)) == 20
        for other in ("hero", "for_you", "explore"):
            if other != section:
                assert changed[other] == first[other]
        if section != "hero":
            assert changed[section][:3] == first[section][:3]
            assert changed[section][4:] == first[section][4:]
        assert authed.delete(endpoint).status_code == 204
        assert authed.get("/api/entertainment/recommendations").json() == first


def test_cold_start_rotation_covers_every_genre(monkeypatch, authed):
    from app.entertainment import GENRES
    _, calls = install_pool(monkeypatch, authed, 1)
    for _ in GENRES:
        assert authed.post("/api/entertainment/recommendations/refresh").status_code == 200
    for kind in ("movie", "series"):
        assert {genre for k, genre, _ in calls if k == kind} == set(GENRES)


def test_inflight_deleted_and_recreated_account_cannot_write(monkeypatch, authed):
    import asyncio

    from app import recommend
    from tests.test_accounts import create
    create(authed)
    state = authed.app.state.cs
    pool, _ = install_pool(monkeypatch, authed)

    async def probe():
        entered, release = asyncio.Event(), asyncio.Event()
        async def popular(kind, genre, skip=0):
            entered.set()
            await release.wait()
            return [t for t in pool if t.kind == kind]
        monkeypatch.setattr(state.entertainment, "popular", popular)
        request = asyncio.create_task(recommend.recommendations(state, "rowan"))
        await entered.wait()
        state.auth.delete_user("rowan")
        state.auth.create_user("rowan", "a-new-password-123")
        release.set()
        from fastapi import HTTPException
        try:
            await request
        except HTTPException as exc:
            assert exc.status_code == 401
        else:
            raise AssertionError("deleted identity wrote recommendations")
    asyncio.run(probe())
    with state.db.connect() as conn:
        assert not conn.execute("SELECT * FROM recommendation_slates WHERE username='rowan'").fetchall()
        assert not conn.execute("SELECT * FROM recommendation_feedback WHERE username='rowan'").fetchall()


def test_concurrent_save_invalidates_completed_inflight_slate(monkeypatch, authed):
    import asyncio

    from app import recommend
    from app.routers.entertainment import save_title
    from app.security import Session
    state = authed.app.state.cs
    pool, _ = install_pool(monkeypatch, authed)
    target = pool[0]

    async def probe():
        entered, release = asyncio.Event(), asyncio.Event()
        async def popular(kind, genre, skip=0):
            entered.set()
            await release.wait()
            return [t for t in pool if t.kind == kind]
        async def detail(kind, identity, account=None):  # EntertainmentCatalog.detail's signature
            return target
        monkeypatch.setattr(state.entertainment, "popular", popular)
        monkeypatch.setattr(state.entertainment, "detail", detail)
        request = asyncio.create_task(recommend.recommendations(state, "admin"))
        await entered.wait()
        save = asyncio.create_task(save_title(target.kind, target.id, state, Session("admin", "test", 0)))
        await asyncio.sleep(0)
        assert not save.done()
        release.set()
        await request
        await save
        with state.db.connect() as conn:
            assert conn.execute("SELECT created_at FROM recommendation_slates WHERE username='admin'").fetchone()[0] == 0
        async def seeds(*args):
            return [Seed(target, 1)]
        monkeypatch.setattr(recommend, "library_seeds", seeds)
        result = await recommend.recommendations(state, "admin")
        assert (target.kind, target.id) not in keys(result)
    asyncio.run(probe())


def test_repeated_dismiss_is_idempotent_and_undo_survives(monkeypatch, authed):
    install_pool(monkeypatch, authed)
    first = authed.get("/api/entertainment/recommendations").json()
    title = first["hero"]
    endpoint = f"/api/entertainment/recommendations/dismiss/{title['kind']}/{title['id']}"
    assert authed.put(endpoint).status_code == 204
    changed = authed.get("/api/entertainment/recommendations").json()
    assert authed.put(endpoint).status_code == 204
    assert authed.get("/api/entertainment/recommendations").json() == changed
    assert authed.delete(endpoint).status_code == 204
    assert authed.get("/api/entertainment/recommendations").json() == first
    assert authed.delete(endpoint).status_code == 204
    assert authed.get("/api/entertainment/recommendations").json() == first


def test_overlapping_holes_keep_original_slots_and_chained_undo(monkeypatch, authed):
    pool, _ = install_pool(monkeypatch, authed)
    first = authed.get("/api/entertainment/recommendations").json()
    endpoints = [f"/api/entertainment/recommendations/dismiss/{t['kind']}/{t['id']}"
                 for t in (first["for_you"][3], first["for_you"][8])]
    for endpoint in endpoints:
        assert authed.put(endpoint).status_code == 204
    changed = authed.get("/api/entertainment/recommendations").json()
    for index in (0, 1, 2, 4, 5, 6, 7, 9):
        assert changed["for_you"][index] == first["for_you"][index]
    for endpoint in reversed(endpoints):
        assert authed.delete(endpoint).status_code == 204
    assert authed.get("/api/entertainment/recommendations").json() == first
    # Undo one hole while the other still awaits repair, including a provider outage.
    from app.providers.base import ProviderError
    async def failed(*args):
        raise ProviderError("offline")
    monkeypatch.setattr(authed.app.state.cs.entertainment, "popular", failed)
    for endpoint in endpoints:
        assert authed.put(endpoint).status_code == 204
    assert authed.get("/api/entertainment/recommendations").json()["stale"]
    assert authed.delete(endpoints[1]).status_code == 204
    async def restored(kind, genre, skip=0):
        return [t for t in pool if t.kind == kind]
    monkeypatch.setattr(authed.app.state.cs.entertainment, "popular", restored)
    repaired = authed.get("/api/entertainment/recommendations").json()
    assert len(keys(repaired)) == 21
    for index in (0, 1, 2, 4, 5, 6, 7, 8, 9):
        assert repaired["for_you"][index] == first["for_you"][index]
    assert authed.delete(endpoints[0]).status_code == 204
    assert authed.get("/api/entertainment/recommendations").json() == first


def test_recreation_between_snapshot_reads_keeps_original_identity(monkeypatch, authed):
    import asyncio
    from contextlib import contextmanager

    from fastapi import HTTPException

    from app import recommend
    from tests.test_accounts import create
    create(authed)
    state = authed.app.state.cs
    install_pool(monkeypatch, authed)
    first = asyncio.run(recommend.recommendations(state, "rowan"))
    hero = first["hero"]
    asyncio.run(recommend.feedback(state, "rowan", hero["kind"], hero["id"], dismissed=True))
    original_connect = state.db.connect
    armed = True

    class Connection:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, args=()):
            nonlocal armed
            if armed and sql.startswith("SELECT * FROM recommendation_feedback"):
                armed = False
                state.auth.delete_user("rowan")
                state.auth.create_user("rowan", "recreated-password-123")
            return self.conn.execute(sql, args)

    @contextmanager
    def connect():
        with original_connect() as conn:
            yield Connection(conn)
    monkeypatch.setattr(state.db, "connect", connect)
    try:
        asyncio.run(recommend.recommendations(state, "rowan"))
    except HTTPException as exc:
        assert exc.status_code == 401
    else:
        raise AssertionError("old snapshot was persisted into recreated account")
    assert not armed
    with original_connect() as conn:
        assert not conn.execute("SELECT * FROM recommendation_slates WHERE username='rowan'").fetchall()
        assert not conn.execute("SELECT * FROM recommendation_feedback WHERE username='rowan'").fetchall()



def test_partial_outage_preserves_slate_and_retries_after_recovery(monkeypatch, authed):
    from app.providers import ProviderError
    pool, _ = install_pool(monkeypatch, authed)
    state = authed.app.state.cs
    first = authed.get("/api/entertainment/recommendations").json()
    async def partial(kind, genre, skip=0):
        if kind == "series":
            raise ProviderError("series source offline")
        return pool[:1]
    monkeypatch.setattr(state.entertainment, "popular", partial)
    failed = authed.post("/api/entertainment/recommendations/refresh").json()
    assert failed == {**first, "stale": True}
    # No fresh six-hour cache may lock in the degraded result.
    assert authed.get("/api/entertainment/recommendations").json()["stale"] is True
    async def restored(kind, genre, skip=0):
        return [t for t in pool if t.kind == kind]
    monkeypatch.setattr(state.entertainment, "popular", restored)
    recovered = authed.get("/api/entertainment/recommendations").json()
    assert recovered["stale"] is False
    assert len(keys(recovered)) == 21
    hero = recovered["hero"]
    monkeypatch.setattr(state.entertainment, "popular", partial)
    endpoint = f"/api/entertainment/recommendations/dismiss/{hero['kind']}/{hero['id']}"
    assert authed.put(endpoint).status_code == 204
    degraded = authed.get("/api/entertainment/recommendations").json()
    assert degraded["hero"] is None and degraded["stale"]
    assert degraded["for_you"] == recovered["for_you"]
    assert degraded["explore"] == recovered["explore"]
    monkeypatch.setattr(state.entertainment, "popular", restored)
    repaired = authed.get("/api/entertainment/recommendations").json()
    assert repaired["hero"] and repaired["hero"]["id"] != hero["id"]
    assert repaired["for_you"] == recovered["for_you"]
    assert repaired["explore"] == recovered["explore"]
    assert not repaired["stale"]


def test_unfilled_slot_retries_when_small_pool_grows(monkeypatch, authed):
    pool, _ = install_pool(monkeypatch, authed, 1)
    title = pool[0]
    authed.get("/api/entertainment/recommendations")
    assert authed.put(f"/api/entertainment/recommendations/dismiss/{title.kind}/{title.id}").status_code == 204
    assert authed.get("/api/entertainment/recommendations").json()["hero"] is None
    install_pool(monkeypatch, authed, 2)
    result = authed.get("/api/entertainment/recommendations").json()
    assert result["hero"] and result["hero"]["id"] != title.id



def test_my_list_excluded_during_partial_outage_with_real_seeds(monkeypatch, authed):
    from app import recommend
    from app.providers import ProviderError
    real_seeds = recommend.library_seeds
    pool, _ = install_pool(monkeypatch, authed)
    # Use actual SQLite My List reads rather than a synthetic seed list.
    monkeypatch.setattr(recommend, "library_seeds", real_seeds)
    first = authed.get("/api/entertainment/recommendations").json()
    hero = first["hero"]
    async def detail(kind, identity, account=None):  # EntertainmentCatalog.detail's signature
        return Title.model_validate(hero)
    monkeypatch.setattr(authed.app.state.cs.entertainment, "detail", detail)
    assert authed.put(f"/api/entertainment/watchlist/{hero['kind']}/{hero['id']}").status_code == 204
    async def partial(kind, genre, skip=0):
        if kind == "series":
            raise ProviderError("series offline")
        return pool
    monkeypatch.setattr(authed.app.state.cs.entertainment, "popular", partial)
    result = authed.get("/api/entertainment/recommendations").json()
    assert result["stale"] is True
    assert (hero["kind"], hero["id"]) not in keys(result)
    assert result["for_you"] == first["for_you"]
    assert result["explore"] == first["explore"]
