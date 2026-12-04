"""Day 28, warm-cleanup (GET-AND-PLAY.md "Day 28: warm clean-up after a failed adoption"): what the qbit-adopt fix
left open in qBittorrent's warms (``app/greedy.py``).

1. A moved warm whose removal WITHOUT its files failed stayed, hidden, in the save path: ``tend`` and start-up only
   look in ``.cs-warm/``, so nothing asked again, and every later add of that copy was refused as a duplicate. Now
   ``tend`` asks again (``_forsake``) and a press of that copy removes it first (``claim``), both without its files.
2. A warm nothing tracks whose data qBittorrent is moving (an adoption's move slower than its wait) went WITH its
   files from ``tend``, a press and start-up: qBittorrent deletes them wherever the move takes them. Now without.
3. qBittorrent 5.1.0's setLocation keeps a same-named file already in the save path and takes it as the torrent's
   own (measured: TORRENT-ENGINES.md "Day 28: qBittorrent's move keeps same-named files"). An adoption now looks
   first (``_taken``, the PT-60 rule) and moves nothing over such a name: the warm goes with its own files, from its
   own folder, and the press adds afresh.

The fake is tests/test_d28_greedy_qbit_adopt.py's ``MoveFailsQbit`` (5.1.0's setLocation, limits, tags and a file
list), which can also fail removals without files (``fail_deletes``) and the file list (``fail == "files"``); its
``wiped`` lists where each removal WITH files took them. The member-A/B test counts qBittorrent's work, never time."""

from __future__ import annotations

from collections import Counter
from typing import Any

import httpx
import pytest

from app import greedy
from app.qbit import has_tag
from tests.test_accounts import create, member
from tests.test_d27_greedy import PLAY, URL, _fresh, _on, _press, _tend, _top, film  # noqa: F401
from tests.test_d28_greedy_qbit_adopt import SAVE, MoveFailsQbit, _deletes, _warm

FROM_RESULT = "/api/torrents/from-result"


class CleanupQbit(MoveFailsQbit):
    """MoveFailsQbit that also answers 500 to the next ``fail_deletes`` removals without files (qBittorrent busy),
    and 500 to an adoption's file list with ``fail == "files"``."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_deletes = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        action = request.url.path.rsplit("/", 1)[-1]
        if f"SID={self.sid}" in request.headers.get("cookie", ""):
            if action == "files" and self.fail == "files":
                return httpx.Response(500)
            if action == "delete" and request.method == "POST":
                form = dict(httpx.QueryParams(request.content.decode()))
                if form.get("deleteFiles") == "false" and self.fail_deletes > 0:
                    self.fail_deletes -= 1
                    self.forms.append((action, form))
                    return httpx.Response(500)
        return super().handler(request)


@pytest.fixture
def fake_qbit() -> CleanupQbit:
    return CleanupQbit()


def _post_press(client: Any, release: dict[str, Any]) -> httpx.Response:
    """A press, whatever it answers (one whose add qBittorrent refuses is not a 201)."""
    return client.post(FROM_RESULT, json={
        "provider": release["provider"], "torrent_url": release.get("torrent_url"),
        "magnet_url": release.get("magnet_url"), "title": release["title"], "attest_rights": True})


def _stuck(client: Any, fake_qbit: CleanupQbit) -> tuple[dict[str, Any], dict[str, Any]]:
    """The administrator's warm, moved into the save path by its press's adoption, which then fails
    (setDownloadLimit 500), and whose removal without its files fails too: a tagged, hidden torrent at the save
    path that no warm tracks. (The release, the warm's row.)"""
    release, warm = _warm(client, fake_qbit)
    fake_qbit.fail, fake_qbit.fail_deletes = "limit", 1
    _post_press(client, release)  # its fresh add is refused: the stuck warm still holds the hash
    stuck = fake_qbit.torrents[warm["hash"]]
    assert stuck["save_path"] == SAVE and has_tag(stuck, greedy.TAG), "the moved warm, still listed and tagged"
    assert fake_qbit.wiped == [] and _deletes(fake_qbit) == ["false"]
    fake_qbit.fail = None
    fake_qbit.forms.clear()
    return release, warm


# ------------------------------------------------------------------ 1. a moved warm's removal that failed


def test_tend_removes_a_moved_warm_whose_removal_failed_without_its_files_and_its_copy_can_then_be_added(
        film, fake_qbit) -> None:  # noqa: F811
    """Before: no round asked again (``_untracked`` looks in ``.cs-warm/`` only), so the hidden torrent stayed and the
    next press of the copy was refused as a duplicate. Now the next round removes it, without its files, and the
    press is an ordinary add at the save path."""
    client = film.client
    release, warm = _stuck(client, fake_qbit)
    _tend(client)
    assert warm["hash"] not in fake_qbit.torrents, "a round asks qBittorrent again to remove the moved warm"
    assert _deletes(fake_qbit) == ["false"] and fake_qbit.wiped == [], "without its files"
    pressed = _press(client, release)
    mine = fake_qbit.torrents[pressed["info_hash"]]
    assert mine["save_path"] == SAVE and not has_tag(mine, greedy.TAG) and pressed["joined"] is False


def test_a_press_of_that_copy_removes_the_moved_warm_without_its_files_before_its_add(film, fake_qbit) -> None:  # noqa: F811
    """Before: the press removed the dummy instead (the stuck warm is outside ``.cs-warm/``) and its add was refused
    as a duplicate. Now the press's one removal is that warm's, without its files, and its add goes through."""
    client = film.client
    release, warm = _stuck(client, fake_qbit)
    _fresh(client)
    pressed = _press(client, release)
    assert _deletes(fake_qbit) == ["false"] and fake_qbit.wiped == []
    assert fake_qbit.forms[0][1]["hashes"] == warm["hash"], "the stuck warm's removal, not the dummy's"
    mine = fake_qbit.torrents[pressed["info_hash"]]
    assert mine["save_path"] == SAVE and not has_tag(mine, greedy.TAG) and pressed["joined"] is False


def test_guard_a_retried_removal_only_takes_rows_still_tagged_as_warms(film, fake_qbit) -> None:  # noqa: F811
    """Guard: a stuck warm someone untagged meanwhile (now a download of theirs) is never removed by the retry."""
    client = film.client
    _release, warm = _stuck(client, fake_qbit)
    fake_qbit.torrents[warm["hash"]]["tags"] = ""
    _tend(client)
    _tend(client)
    assert warm["hash"] in fake_qbit.torrents and _deletes(fake_qbit) == []


def test_guard_after_a_normal_adoption_rounds_remove_nothing(film, fake_qbit) -> None:  # noqa: F811
    """Guard (passes before too): an adoption that succeeds leaves nothing for a round to remove."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    _press(client, release)
    fake_qbit.forms.clear()
    _tend(client)
    _tend(client)
    assert _deletes(fake_qbit) == [] and fake_qbit.torrents[warm["hash"]]["save_path"] == SAVE


def test_b_s_press_does_the_same_work_whether_or_not_a_s_stuck_warm_is_of_its_copy(
        film, fake_qbit, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Member A/B (card rule 9; caps at one: one slot folder): A's moved warm is stuck (above). B, a member, then
    presses Play on the same film, or on another film. B's press makes the same qBittorrent changes either way (one
    removal, one add, first in the queue) and is added either way. Before: B's press of A's copy was refused as a
    duplicate, telling B that someone had pressed this very copy."""
    monkeypatch.setattr(greedy, "SLOTS", 1)
    client = film.client
    create(client, "kid")
    kid = member(client, "kid")

    def b_press(same: bool) -> tuple[Counter[str], int]:
        fake_qbit.torrents.clear()
        fake_qbit.forms.clear()
        fake_qbit.wiped.clear()
        layer = greedy.of(client.app.state.cs)
        if layer is not None:
            layer._warms.clear()
            layer._claimed.clear()  # day 29 P0: the run before's press holds its account's warms off that copy
        release, _warm_row = _stuck(client, fake_qbit)
        mine = release if same else {**release, "magnet_url": "magnet:?xt=urn:btih:" + "cd" * 20 + "&dn=Another.Film",
                                     "title": "Another film's copy"}
        _fresh(kid)
        answer = _post_press(kid, mine)
        return Counter(a for a, _ in fake_qbit.forms), answer.status_code

    work_same, code_same = b_press(True)
    work_other, code_other = b_press(False)
    assert code_same == code_other == 201, (code_same, code_other)
    assert work_same == work_other, (work_same, work_other)
    assert work_same["delete"] == 1 and work_same["add"] == 1 and fake_qbit.wiped == []


# ------------------------------------------------------------------ 2. an untracked warm whose data is moving


def _moving_row(fake_qbit: CleanupQbit, digest: str = "ef" * 20) -> str:
    """A tagged row nothing tracks, in a warm folder, whose data qBittorrent is moving (``state`` "moving")."""
    save = f"{SAVE}/{greedy.FOLDER}/3"
    fake_qbit.torrents[digest] = {"hash": digest, "name": "Leftover.Copy", "state": "moving", "progress": 0.1,
                                  "force_start": True, "save_path": save, "content_path": f"{save}/Leftover.Copy",
                                  "size": 2**30, "downloaded": 2**20, "tags": greedy.TAG, "category": "",
                                  "dl_limit": 0}
    return digest


@pytest.mark.parametrize("by", ["tend", "press", "start-up"])
def test_an_untracked_warm_whose_data_is_moving_goes_without_its_files(film, fake_qbit, by) -> None:  # noqa: F811
    """Before: removed WITH its files (``wiped`` == its warm folder): qBittorrent deletes them wherever its move takes
    them, the save path included. Now without them, by a round, by a press of its copy and at start-up."""
    client = film.client
    state = client.app.state.cs
    _on(client)
    digest = _moving_row(fake_qbit)
    fake_qbit.forms.clear()
    if by == "tend":
        _tend(client)
    elif by == "press":
        release = {**_top(client), "magnet_url": f"magnet:?xt=urn:btih:{digest}&dn=Leftover.Copy",
                   "title": "Leftover"}
        fake_qbit.forms.clear()
        _post_press(client, release)
    else:
        assert client.portal.call(greedy.sweep_left, state) == 1
    assert fake_qbit.wiped == [], f"files deleted at {fake_qbit.wiped} while they were moving"
    assert _deletes(fake_qbit)[:1] == ["false"], _deletes(fake_qbit)
    if by != "press":  # (the press then adds its own copy of that hash)
        assert digest not in fake_qbit.torrents


@pytest.mark.parametrize("by", ["tend", "start-up"])
def test_guard_an_untracked_warm_at_rest_in_its_folder_still_goes_with_its_files(film, fake_qbit, by) -> None:  # noqa: F811
    """Guard (passes before too): a leftover warm that isn't moving goes with its files, from its own folder only."""
    client = film.client
    _on(client)
    digest = _moving_row(fake_qbit)
    fake_qbit.torrents[digest]["state"] = "stalledDL"
    fake_qbit.forms.clear()
    if by == "tend":
        _tend(client)
    else:
        assert client.portal.call(greedy.sweep_left, client.app.state.cs) == 1
    assert fake_qbit.wiped == [f"{SAVE}/{greedy.FOLDER}/3"] and digest not in fake_qbit.torrents


# ------------------------------------------------------------------ 3. a same-named file in the save path


def test_an_adoption_never_moves_a_warm_over_a_name_taken_in_the_save_path(film, fake_qbit) -> None:  # noqa: F811
    """Before: setLocation was sent, and qBittorrent 5.1.0 keeps the library's same-named file and takes it as the
    torrent's (the probe), so a later removal with files deletes it. Now nothing is moved: the warm goes with its own
    files, from its own folder only, and the press adds afresh at the save path. The library file is untouched."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    kept = client.app.state.cs.settings.downloads_dir / warm["name"]
    kept.write_bytes(b"a library file someone kept")
    pressed = _press(client, release)
    actions = [a for a, _ in fake_qbit.forms]
    assert "setLocation" not in actions, actions
    assert fake_qbit.wiped == [warm["save_path"]] and warm["save_path"] != SAVE, "the warm's own folder only"
    assert actions[-2:] == ["add", "topPrio"] and pressed["joined"] is False
    assert kept.read_bytes() == b"a library file someone kept"


def test_guard_an_adoption_with_other_files_in_the_save_path_is_unchanged(film, fake_qbit) -> None:  # noqa: F811
    """Guard (passes before too): names nobody's file has are moved as before (setLocation first, nothing removed)."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    (client.app.state.cs.settings.downloads_dir / "Some.Other.Film.mkv").write_bytes(b"x")
    pressed = _press(client, release)
    # (from the move on: the warm's own force start, a background call of its add, may land after ``_warm``'s look)
    actions = [a for a, _ in fake_qbit.forms]
    adoption = actions[actions.index("setLocation"):] if "setLocation" in actions else actions
    assert adoption[:5] == ["setLocation", "setDownloadLimit", "setForceStart", "topPrio", "removeTags"], actions
    assert "delete" not in actions and "add" not in actions, actions
    assert pressed["info_hash"] == warm["hash"] and fake_qbit.torrents[warm["hash"]]["save_path"] == SAVE


def test_guard_an_adoption_whose_file_list_fails_moved_nothing_so_takes_only_its_own_files(film, fake_qbit) -> None:  # noqa: F811
    """Guard (the new look's failure): no move was asked, so the warm's data is all in its own folder: it goes with
    its files from there (no leftover), and the press adds afresh."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    fake_qbit.fail = "files"
    pressed = _press(client, release)
    actions = [a for a, _ in fake_qbit.forms]
    assert "setLocation" not in actions and fake_qbit.wiped == [warm["save_path"]], actions
    assert actions[-2:] == ["add", "topPrio"] and pressed["joined"] is False
