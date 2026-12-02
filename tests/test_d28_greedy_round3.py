"""Day 28, round 3 (GET-AND-PLAY.md "Round 3"): a title already in the library never gets a warm. The web sheet makes
its Play lookup (``releases?play=true``) before the library's quick answer is in, and the server offered a warm on
every Play lookup, so opening a film the household owns fetched 64 MiB of another copy of it, and its warm was a
presence signal for nothing. ``browse`` (another account's warm goes) is unchanged: any Play lookup still does it,
whatever it is for, so whether a warm survived never says what someone opened (SECURITY.md "presence channels")."""

from __future__ import annotations

from typing import Any

from app import greedy
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_d27_greedy import PLAY, URL, _on, fake_qbit, film  # noqa: F401


def _own_the_film(client: Any, media_root: Any) -> None:
    """Inception in the library, as the scan indexes it (the film's own folder and name)."""
    film_file = media_root / "Inception (2010)" / "Inception.2010.1080p.BluRay.x264-GRP.mkv"
    film_file.parent.mkdir(parents=True)
    film_file.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    client.app.state.cs.indexer.scan()
    assert client.get("/api/entertainment/availability/movie/tt1375666?library=true").json()["local"], \
        "the test's own check: the library has the film"


def test_a_film_already_in_the_library_gets_no_warm_from_its_sheet(film, fake_qbit, media_root) -> None:  # noqa: F811
    """Before: the sheet's Play lookup of a film the household owns started a warm (a qBittorrent add, 64 MiB of a
    copy nobody needs). Now nothing is added."""
    client = film.client
    layer = _on(client)
    _own_the_film(client, media_root)
    client.get(URL, params=PLAY)
    wait_until(lambda: not layer._tasks and not layer._starting, 5)
    assert fake_qbit.actions()["add"] == 0 and not layer._warms, "no warm for a film already here"


def test_guard_the_same_film_not_in_the_library_is_warmed(film, fake_qbit) -> None:  # noqa: F811
    """Guard (passes before too): without the film in the library, its sheet's lookup still warms its first copy."""
    client = film.client
    layer = _on(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: fake_qbit.warms(), 5) and "admin" in layer._warms


def test_guard_a_library_film_s_lookup_still_removes_another_account_s_warm(film, fake_qbit,  # noqa: F811
                                                                           media_root) -> None:
    """Guard (passes before too): B's warm goes at A's Play lookup even when A's title is one the library has, so B
    can't tell from its warm whether A opened a film the household owns."""
    client = film.client
    layer = _on(client)
    create(client, "kid")
    kid = member(client, "kid")
    kid.get(URL, params=PLAY)
    assert wait_until(lambda: "kid" in layer._warms, 5)
    _own_the_film(client, media_root)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "kid" not in layer._warms and not layer._removing, 10), "B's warm went all the same"
    assert greedy.of(client.app.state.cs) is layer
