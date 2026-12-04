"""Day 30, Riptide round 5 (docs/GET-AND-PLAY.md "Day 30: Riptide round 5"). Round 4's re-measure on production
(getplay-ce72ca9, 34 presses) had one dead press, 8384 S1E3 at 13:57: two copies never got their file details, and
the third, a season pack, selected 0 files (``selected episode files: files 0``), so Play's three tries were spent
while a 49-seeder copy waited. The pack, read back from the local index, holds the episode as "E03. <name>.mkv" in a
"<show> [S01] WEB-DL 1080p" folder: the file matcher missed it. Also: a 13.4 s ``/from-result`` with no step to blame.

The page's side (Play's tries) is tests/d30_riptide_r5.cjs."""

from __future__ import annotations

import logging
from typing import Any

from app import watch
from app.watch import episode_file
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_watch_pack_episode import (  # noqa: F401 - fixtures
    AVAILABILITY,
    RELEASES,
    _files,
    _pack_choice,
    _torrent,
    fake_qbit,
    show,
)

FOLDER = "Some Show [S01] WEB-DL 1080p"  # the 13:57 pack's layout (names made up)


def _pack(names: list[str], folder: str = FOLDER) -> list[dict[str, Any]]:
    return [{"index": i, "name": f"{folder}/{n}", "size": 2 << 30, "priority": 1, "progress": 0.0}
            for i, n in enumerate(names)]


# ------------------------------------------------------------------ 1. the file matcher


def test_an_episode_marked_pack_in_a_season_folder_selects_its_episode() -> None:
    """The 13:57 pack: "E03. <episode name>.mkv" under "<show> [S01] WEB-DL 1080p". Before, no file named a season
    and no bare number was read, so every episode was None and the pack selected 0 files. Fails before."""
    files = _pack([f"E{n:02d}. The Episode Called {n}.mkv" for n in range(1, 10)])
    assert episode_file(files, 1, 3)["index"] == 2
    assert episode_file(files, 1, 9)["index"] == 8
    # The other forms the local index's season packs use (a 4,000-pack sample, docs/GET-AND-PLAY.md)
    for form in ("Some.Show.E{n:02d}.1080p.WEB-DL.H264.mkv", "[GRP] Some Show EP{n:02d} [1080p].mkv",
                 "Episode {n}.mp4", "Some Show 3 ep{n:02d} (848x480 x264).mp4"):
        found = episode_file(_pack([form.format(n=n) for n in (1, 2, 3, 4)]), 1, 3)
        assert found is not None and found["index"] == 2, form


def test_guard_episode_marked_numbers_are_still_trusted_only_pack_wide() -> None:
    """Guard (passes before too): an E-number counts only as a bare number does, when the pack's numbers run 1..N
    without gaps or repeats, and never over names that give a season."""
    assert episode_file(_pack(["E01. A.mkv", "E02. B.mkv", "E05. C.mkv"]), 1, 5) is None  # a gap
    assert episode_file(_pack(["E01. A.mkv", "E02. B.mkv", "E02. C.mkv", "E03. D.mkv"]), 1, 3) is None  # a repeat
    named = _pack(["Show.S02E01.mkv", "Show.S02E02.mkv", "E03. Extra.mkv"])
    assert episode_file(named, 2, 3) is None and episode_file(named, 1, 3) is None  # seasons named: names only
    assert episode_file(_pack(["The.Movie.2019.1080p.mkv", "Extras.mkv", "E3.Trailer.mkv"]), 1, 3) is None


# ------------------------------------------------------------------ 2. the row says why the copy is dead


def test_a_pack_without_the_episode_says_no_episode_and_its_stages_line_counts_0_files(show, fake_qbit,  # noqa: F811
                                                                                       caplog) -> None:
    """Play doesn't count such a copy as one of its tries (app.js reads ``wait.dead``), and the press's stages line
    says how many files its pack selected. Fails before (``dead`` was None; no ``files``)."""
    caplog.set_level(logging.INFO)
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True, "play": True})
    _torrent(fake_qbit, digest, state="downloading")
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E02.mkv"])
    row = client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    assert (row["phase"], row["wait"]["dead"], row["wait"]["metadata"]) == ("error", "no_episode", True)
    # A dead copy's stages line is logged at that answer (outcome "dead"), with its count
    [line] = [r for r in caplog.records if r.getMessage() == "get and play stages" and r.hash == digest]
    assert (line.outcome, line.files) == ("dead", 0)


def test_a_pack_with_the_episode_is_no_dead_copy_and_counts_1_file(show, fake_qbit) -> None:  # noqa: F811
    """The count for a pack that has the episode (fails before: no ``files``); its row is no dead copy (as before)."""
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True, "play": True})
    _torrent(fake_qbit, digest, state="downloading")
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E03.mkv"])
    row = client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    assert row["phase"] != "error" and row["wait"]["dead"] is None
    assert client.app.state.cs._play_stages[digest]["files"] == 1


# ------------------------------------------------------------------ 3. /from-result's steps


def _steps(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "play add steps"]


def test_from_result_logs_each_step_with_a_hash_prefix_and_no_name(show, fake_qbit, caplog) -> None:  # noqa: F811
    """Round 4's 13.4 s add (and day 29's 14.4 s and 6.0 s) couldn't be put on a step. Fails before (no line)."""
    caplog.set_level(logging.INFO)
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    assert client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True, "play": True}).status_code == 201
    [line] = _steps(caplog)
    assert (line.hash, line.outcome) == (digest[:8], "added")
    assert {"link", "warm", "listed", "names", "space", "add", "note", "top", "audit"} <= set(line.steps)
    assert all(isinstance(s, float) and s >= 0 for s in line.steps.values())
    assert 0 <= sum(line.steps.values()) <= line.total_s + 0.01
    assert release["title"] not in str(vars(line)) and "Thrones" not in str(vars(line))  # no names, ever
    assert client.app.state.cs._play_stages[digest]["add_steps"] == line.steps  # on the press's stages line too

    # The same copy again, now listed: a join, said so
    _torrent(fake_qbit, digest, state="downloading")
    caplog.clear()
    client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True})
    assert [r.outcome for r in _steps(caplog)] == ["joined"]


def test_a_race_win_whose_stages_entry_is_broken_never_fails_the_ask() -> None:
    """The desk's round-4 review: ``note_race_won`` runs in the race's ``observe``, inside a Play ask, without a try.
    An entry it can't read (no ``added``) raised into the ask. Fails before (KeyError)."""
    class State:
        _play_stages: Any = None

    state = State()
    watch._play_stages(state)["ab" * 20] = {"forced": False}  # no "added"
    watch.note_race_won(state, "ab" * 20, "cd" * 20)  # no raise


def test_a_refused_add_logs_its_steps_with_the_status(show, caplog) -> None:  # noqa: F811
    """A refusal is timed too (a slow fetch that then fails is the same 13 s): its status, no hash."""
    caplog.set_level(logging.INFO)
    response = show.client.post("/api/torrents/from-result", json={
        "provider": "local-index", "magnet_url": "not a magnet", "attest_rights": True})
    assert response.status_code >= 400
    [line] = _steps(caplog)
    assert (line.outcome, line.hash) == (str(response.status_code), "")
