"""Day 28, qbit-adopt (GET-AND-PLAY.md "Day 28: a failed qBittorrent adoption keeps its files"): the press adopting
its member's warm in qBittorrent (``Greedy._adopt``) removed the warm WITH its files on any error, also once the move
into the save path was asked: a setLocation whose answer was lost, or a later step failing after the move. By then the
data is the save path's: the press's own copy, or a same-named file already there that qBittorrent's move took as the
torrent's. Now only a "no" before the move (a 4xx) lets the warm go with its files; anything else, without them, and
the press adds afresh.

The fake qBittorrent is tests/test_d27_greedy.py's ``GreedyQbit`` (5.1.0's setLocation, limits and tags), failing one
step of the adoption, and recording where every delete WITH files took them (``wiped``)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app import greedy
from app.qbit import has_tag
from tests.helpers import wait_until
from tests.test_d27_greedy import PLAY, URL, GreedyQbit, _on, _press, _top, film  # noqa: F401

SAVE = "/downloads"


class MoveFailsQbit(GreedyQbit):
    """GreedyQbit whose adoption fails at one step (``fail``), as qBittorrent can:

    - ``"lost"``: setLocation moves the data, then its answer is lost (a read timeout: qBittorrent did it);
    - ``"refused"``: setLocation answers 409 and moves nothing;
    - ``"limit"``: setLocation moves, then setDownloadLimit answers 500."""

    def __init__(self) -> None:
        super().__init__()
        self.fail: str | None = None
        self.wiped: list[str] = []  # the save path of each torrent a delete removed WITH its files

    def handler(self, request: httpx.Request) -> httpx.Response:
        action = request.url.path.rsplit("/", 1)[-1]
        signed_in = f"SID={self.sid}" in request.headers.get("cookie", "")
        if request.method == "POST" and signed_in and request.url.path.startswith("/api/v2/torrents/"):
            form = dict(httpx.QueryParams(request.content.decode()))
            if action == "delete" and form.get("deleteFiles") == "true":
                self.wiped += [self.torrents[h]["save_path"] for h in form.get("hashes", "").split("|")
                               if h in self.torrents]
            if action == "setLocation" and self.fail == "refused":
                self.forms.append((action, form))
                return httpx.Response(409, text="Cannot create save path")
            if action == "setDownloadLimit" and self.fail == "limit":
                self.forms.append((action, form))
                return httpx.Response(500)
            if action == "setLocation" and self.fail == "lost":
                super().handler(request)  # moved
                raise httpx.ReadTimeout("the answer was lost", request=request)
        return super().handler(request)


@pytest.fixture
def fake_qbit() -> MoveFailsQbit:
    return MoveFailsQbit()


def _warm(client: Any, fake_qbit: MoveFailsQbit) -> tuple[dict[str, Any], dict[str, Any]]:
    """The administrator's sheet warms the film's first copy in qBittorrent: (the release, its warm's row)."""
    layer = _on(client)
    release = _top(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: fake_qbit.warms() and "admin" in layer._warms, 5), "the warm"
    (warm,) = fake_qbit.warms()
    assert warm["save_path"].startswith(f"{SAVE}/{greedy.FOLDER}/")
    fake_qbit.forms.clear()
    return release, warm


def _deletes(fake_qbit: MoveFailsQbit) -> list[str]:
    return [form.get("deleteFiles", "") for action, form in fake_qbit.forms if action == "delete"]


@pytest.mark.parametrize("fail", ["lost", "limit"])
def test_an_adoption_failing_after_its_move_was_asked_never_deletes_files(film, fake_qbit, fail) -> None:  # noqa: F811
    """Before: the warm went WITH its files from the save path (``wiped`` == ["/downloads"]), where the press's copy,
    or a same-named file someone else's download left there, now is. Now it goes without its files, and the press is
    an ordinary add of its copy at the save path, shown, nothing of the warm left."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    fake_qbit.fail = fail
    pressed = _press(client, release)
    assert fake_qbit.wiped == [], f"files deleted at {fake_qbit.wiped} after the move was asked"
    assert _deletes(fake_qbit) == ["false"], "the warm goes once, without its files"
    assert pressed["info_hash"] == warm["hash"] and pressed["joined"] is False
    mine = fake_qbit.torrents[warm["hash"]]
    assert mine["save_path"] == SAVE and not has_tag(mine, greedy.TAG), "the press's own add, at the save path"
    assert [a for a, _ in fake_qbit.forms][-2:] == ["add", "topPrio"], "an ordinary fresh add after the failure"
    assert not greedy.of(client.app.state.cs)._warms, "never kept as a warm (tend would expire it with its files)"


def test_guard_a_move_qbittorrent_refuses_still_takes_the_warm_s_own_files(film, fake_qbit) -> None:  # noqa: F811
    """Guard (passes before too): a setLocation qBittorrent answers no (409) moved nothing, so the warm goes with its
    files from its own warm folder only (no leftover in the dot-folder), and the press adds afresh."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    fake_qbit.fail = "refused"
    pressed = _press(client, release)
    assert fake_qbit.wiped == [warm["save_path"]] and warm["save_path"] != SAVE
    assert _deletes(fake_qbit) == ["true"]
    assert pressed["joined"] is False and fake_qbit.torrents[warm["hash"]]["save_path"] == SAVE


def test_guard_the_normal_adoption_is_unchanged(film, fake_qbit) -> None:  # noqa: F811
    """Guard (passes before too): without a failure the press adds nothing, removes nothing, and makes the adoption's
    calls in order: into the save path, unlimited, unforced (the Play wait forces it), first in the queue, untagged."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    pressed = _press(client, release)
    actions = [a for a, _ in fake_qbit.forms]
    # The desk (the warm-cleanup team's find): the warm's own force start can land before the press, so the
    # adoption's calls are read from its setLocation on.
    assert "setLocation" in actions, actions
    at = actions.index("setLocation")
    assert actions[at:at + 5] == ["setLocation", "setDownloadLimit", "setForceStart", "topPrio", "removeTags"], actions
    assert "add" not in actions and "delete" not in actions, actions
    assert fake_qbit.wiped == [] and pressed["info_hash"] == warm["hash"] and pressed["joined"] is False
    adopted = fake_qbit.torrents[warm["hash"]]
    assert adopted["save_path"] == SAVE and adopted["dl_limit"] == 0 and not has_tag(adopted, greedy.TAG)
    assert not greedy.of(client.app.state.cs)._warms
