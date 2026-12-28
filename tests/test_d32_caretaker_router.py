"""Day 32, the caretaker's first real window (docs/LIBRARY-CARETAKER.md "Day 32: the router has no set_location").

12-05 07:01 UTC: three planned 720p -> 1080p set-asides all ended "caretaker couldn't set a copy aside ...
reason=AttributeError". Production's ``state.qbit`` is an ``EngineRouter`` (app/main.py, the opening engine is on) and the
router had no ``set_location``; every caretaker test ran against a bare fake qBittorrent, so none could see it. These
tests run the pass through the REAL router (``EngineRouter`` over the caretaker tests' fake qBittorrent and a quiet fake
opening engine) on the production shape: finished single-file downloads in /downloads, a read-only app mount."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import caretaker, health, security
from app.engine import EngineRouter
from app.qbit import QbitUnavailable
from app.routers import caretaker as caretaker_routes
from tests.test_d31_caretaker import (
    ARRIVAL,
    CFG,
    HOUR,
    add_file,
    download,
    gated_keeper,
    held_files,
    issue,
    make_state,
    night,
    probes,
)


@pytest.fixture(autouse=True)
def ungated(monkeypatch: pytest.MonkeyPatch) -> None:
    """As test_d31_caretaker: the pass acts at once unless a test gates its keeper (``gated_keeper``)."""
    monkeypatch.setattr(caretaker.Caretaker, "gated", False, raising=False)


class Opening:
    """The opening engine, listing what it holds (nothing by default)."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []

    async def torrents(self, category: str | None = None) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows]

    async def aclose(self) -> None:
        return None


def through_router(state: Any, opening: Opening | None = None) -> EngineRouter:
    """Production's ``state.qbit``: the router over qBittorrent (the caretaker tests' fake) and the opening engine."""
    state.qbit.on_torrents = None  # the QbitClient's list listener (the router reads it when the engine lists a copy)
    state.qbit = EngineRouter(state.qbit, opening or Opening())  # type: ignore[arg-type]
    return state.qbit  # type: ignore[no-any-return]


def finished_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """A 1080p copy and a 720p copy, the 720p one a finished download that lists it alone (what production had)."""
    small_download = download("Arrival.2016.720p.mkv")
    state = make_state(tmp_path, [small_download])
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)  # production: /downloads read-only in the app
    return state, small, small_download


def test_a_set_aside_moves_a_finished_download_through_the_engine_router(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Fails before the fix with ``AttributeError: 'EngineRouter' object has no attribute 'set_location'`` (the
    production failure). After it, qBittorrent moves the file by the router, as it does without one."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    through_router(state)
    with caplog.at_level(logging.INFO, logger="clearstream.caretaker"):
        done = asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG))
    assert done == 1, [(r.getMessage(), getattr(r, "reason", None), getattr(r, "error", None)) for r in caplog.records]
    action = caretaker.lately(state.db)[0][0]["id"]
    assert state.qbit.qbittorrent.moved == [(got["hash"], f"/downloads/.clearstream-removed/{action}")]
    assert not small["path"].exists() and held_files(state) == [small["path"].name]
    asyncio.run(caretaker.undo(state, action))  # Undo is a set_location through the router too
    assert small["path"].is_file() and state.qbit.qbittorrent.moved[-1] == (got["hash"], "/downloads")


def test_a_download_the_opening_engine_still_holds_is_refused_whole_and_retried_at_the_next_window(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A guard for what the router must not do: the engine has no ``set_location`` (its API is frozen at v1), so a
    download only it holds is refused with a reason before anything moves: no half-move, no hold folder, the library
    row and the file stay, and the failed action says so. The plan keeps the shown change (no fresh 12 h wait) and
    the next window, with the download handed over to qBittorrent, sets it aside."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    held = Opening([{**got, "state": "uploading"}])
    router = through_router(state, held)
    router.qbittorrent.listed.clear()  # only the engine lists it
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    with caplog.at_level(logging.DEBUG, logger="clearstream.caretaker"):
        assert night(state, keeper, today, monkeypatch) == 0  # the look
        assert night(state, keeper, today + 1, monkeypatch) == 0  # shown 12 h before: it tries, and is refused
    assert small["path"].is_file() and held_files(state) == [] and router.qbittorrent.moved == []
    assert not (state.root / caretaker.HOLD_FOLDER).exists()
    with state.db.connect() as conn:  # one failed action, never held: nothing half-moved
        assert [tuple(r) for r in conn.execute("SELECT state, hold_rel FROM caretaker_actions")] == [("failed", None)]
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM media WHERE rel_path = ?", (small["rel"],)).fetchone()[0] == 1
    shown = [e["key"] for e in caretaker._preview(state.db)["copies"]]
    assert shown == [f"0/{small['rel']}"]  # still planned: acts at once when it can, not after another 12 h
    # the log says why (the class, a short trace at debug), and no free text from the exception
    [said] = [r for r in caplog.records if r.getMessage() == "caretaker couldn't set a copy aside"]
    assert said.reason == "QbitUnavailable" and not hasattr(said, "error")  # type: ignore[attr-defined]
    [trace] = [r for r in caplog.records if r.getMessage() == "caretaker failure trace"]
    assert "set_location" in trace.trace and "Arrival" not in trace.trace  # type: ignore[attr-defined]
    assert said.media_id == small["id"]  # type: ignore[attr-defined]
    # the retry is the next window: ``_skip`` holds the copy RETRY_FAILED (6 h), shorter than the day between windows
    assert round((keeper._skip[small["id"]] - time.time()) * 1000) <= round(health.RETRY_FAILED * 1000) < 24 * HOUR * 1000
    router._held.clear()  # handed over: qBittorrent lists it
    router.qbittorrent.listed.append(dict(got))
    held.rows.clear()
    keeper2 = gated_keeper(state)  # (a restart, or six hours on)
    assert night(state, keeper2, today + 2, monkeypatch) == 1 and not small["path"].exists()
    assert router.qbittorrent.moved and held_files(state) == [small["path"].name]


def test_a_failure_logs_only_the_class_the_errno_and_the_media_id(caplog: pytest.LogCaptureFixture) -> None:
    """The desk's #431 nit: a scrub that removes the names it knows can leak another file's name (a path with spaces).
    Safe by construction: nothing from an exception's message is logged, at INFO or at debug."""
    row = {"id": 7, "rel_path": "Films/Arrival (2016)/Arrival.2016.720p.mkv", "title": "Arrival"}
    leaky = "Other Film (2001)/Some File Name.mkv: can't be moved to /downloads/Another Show S01E01.mkv"
    with caplog.at_level(logging.DEBUG, logger="clearstream.caretaker"):
        for exc in (ValueError(leaky), FileNotFoundError(2, leaky, "/downloads/Some File Name.mkv"), QbitUnavailable(leaky)):
            try:
                raise exc
            except Exception as caught:  # noqa: BLE001 - the pass's own shape
                caretaker._log_failure("caretaker couldn't set a copy aside", caught, row)
    for record in caplog.records:
        text = " ".join(f"{k}={v}" for k, v in record.__dict__.items() if k not in ("args", "exc_info", "exc_text"))
        assert "Other Film" not in text and "Some File" not in text and "Another Show" not in text, text
        assert "/downloads" not in text and "Arrival" not in text, text
    said = [r for r in caplog.records if r.getMessage() == "caretaker couldn't set a copy aside"]
    assert [(r.reason, getattr(r, "errno", None), r.media_id) for r in said] == [  # type: ignore[attr-defined]
        ("ValueError", None, 7), ("FileNotFoundError", "ENOENT", 7), ("QbitUnavailable", None, 7)]
    assert all("test_d32_caretaker_router.py" in r.trace for r in caplog.records  # type: ignore[attr-defined]
               if r.getMessage() == "caretaker failure trace")


def test_a_refused_undo_and_a_refused_settle_send_back_move_nothing_through_the_router(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's #431 nit: the router refuses a download only the engine holds, for Undo too: nothing moves, the copy
    stays held and Undo can be pressed again once qBittorrent has the download. (settle's send-back of a remux original
    asks the same router call under ``suppress(Exception)``: the refusal there is the same raise.)"""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    opening = Opening()
    router = through_router(state, opening)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    held_at = state.root / caretaker.HOLD_FOLDER / str(action) / small["path"].name
    moves = list(router.qbittorrent.moved)
    listed = list(router.qbittorrent.listed)
    router.qbittorrent.listed.clear()  # only the engine lists it now (the hand-over undone, as a restart can leave it)
    opening.rows = [{**listed[0], "state": "uploading"}]  # the row as qBittorrent reported it after the move
    router._held.add(got["hash"])
    with pytest.raises(caretaker.UndoError) as refused:
        asyncio.run(caretaker.undo(state, action))
    assert "put it back right now" in str(refused.value), str(refused.value)  # try again: not "gone"
    assert router.qbittorrent.moved == moves and held_at.is_file() and not small["path"].exists()
    with state.db.connect() as conn:
        assert conn.execute("SELECT state FROM caretaker_actions WHERE id = ?", (action,)).fetchone()[0] == "held"
    router._held.clear()  # handed over: qBittorrent lists it
    opening.rows.clear()
    router.qbittorrent.listed.extend(listed)
    asyncio.run(caretaker.undo(state, action))  # the move back goes through the router
    assert small["path"].is_file() and router.qbittorrent.moved[-1] == (got["hash"], "/downloads")


# ----- the shown clock (day 32, the lead's follow-up: the three swaps were re-shown at 08:23, ready_at 12 h later)


def shown(state: Any) -> dict[str, float]:
    """Each shown change's key -> when it was first shown."""
    return {e["key"]: e["shown_at"] for e in caretaker._preview(state.db)["copies"]}


def test_a_failed_set_aside_keeps_its_shown_clock_through_the_window_and_a_restart(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The production sequence (07:01 try, a later tick in the same window, then the deploy's restart): the failed copy
    is skipped for 6 h, and a pass that skipped it used to count it "not seen" and PRUNE its shown change; the next pass
    (the restart cleared the skip) showed it afresh with ``ready_at`` 12 h on, past the quiet window. Now it stays
    shown, its clock untouched, and the first tick that can act does."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    held = Opening([{**got, "state": "uploading"}])
    router = through_router(state, held)
    router.qbittorrent.listed.clear()
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0  # the look: shown
    clock = shown(state)
    assert list(clock) == [f"0/{small['rel']}"]
    assert night(state, keeper, today + 1, monkeypatch) == 0  # tried, refused, skipped for 6 h
    assert night(state, keeper, today + 1, monkeypatch, at=3 * HOUR + 300) == 0  # the next tick skips it
    assert shown(state) == clock  # before the fix: pruned here
    router._held.clear()  # handed over
    router.qbittorrent.listed.append(dict(got))
    held.rows.clear()
    restarted = gated_keeper(state)  # the deploy
    assert night(state, restarted, today + 1, monkeypatch, at=4 * HOUR) == 1  # same window, no new 12 h
    assert not small["path"].exists() and held_files(state) == [small["path"].name]


def test_downloads_unknown_for_a_tick_never_resets_the_shown_clock(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """The restart's other way in: while qBittorrent can't be asked (it is starting too) every download copy reads
    "downloads unknown", no group is judged, and the pass used to prune every shown change. A pass that judged nothing
    keeps what it showed."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0
    clock = shown(state)
    assert list(clock) == [f"0/{small['rel']}"]
    state.qbit.down = True
    assert night(state, keeper, today + 1, monkeypatch) == 0 and small["path"].is_file()
    assert shown(state) == clock  # before the fix: pruned here
    state.qbit.down = False
    assert night(state, keeper, today + 1, monkeypatch, at=3 * HOUR + 300) == 1 and not small["path"].exists()


def test_a_copy_that_is_playing_keeps_its_shown_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``playing`` passes like "downloads unknown": the pass keeps the copy for tonight and its shown change stays."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0
    clock = shown(state)
    monkeypatch.setattr(caretaker, "playing", lambda s, media_id: media_id == small["id"])
    assert night(state, keeper, today + 1, monkeypatch) == 0 and shown(state) == clock


def test_a_real_change_still_shows_a_swap_afresh_and_a_swap_no_longer_planned_leaves(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Guards (they pass before the fix too): a changed copy is shown again, with a new clock; a swap the pass judged
    no longer planned (its better copy is gone) leaves the card."""
    from tests.test_d31_caretaker import checked_again

    state, small, got = finished_pair(tmp_path, monkeypatch)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0
    clock = shown(state)
    small["path"].write_bytes(b"y" * 1200)  # the copy itself changed (and was checked again)
    checked_again(state, small["rel"], 1200)
    assert night(state, keeper, today + 1, monkeypatch) == 0
    assert list(shown(state)) == list(clock) and shown(state) != clock  # shown again, a new clock
    (state.root / "Arrival.2016.1080p.mkv").unlink()  # its better copy is gone: nothing to swap
    with state.db.connect() as conn:
        conn.execute("DELETE FROM media WHERE rel_path = ?", ("Arrival.2016.1080p.mkv",))
    assert night(state, keeper, today + 1, monkeypatch, at=3 * HOUR + 300) == 0
    assert shown(state) == {}


def test_a_changed_keeper_shows_the_swap_afresh_with_a_new_clock(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard (passes before the fix too): the plan itself changing, here the copy that is kept, is a real change: the
    swap is shown again and waits its 12 h again."""
    from tests.test_d31_caretaker import checked_again

    state, small, got = finished_pair(tmp_path, monkeypatch)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0
    clock = shown(state)
    (state.root / "Arrival.2016.1080p.mkv").write_bytes(b"z" * 3500)  # the kept copy changed (and was checked again)
    checked_again(state, "Arrival.2016.1080p.mkv", 3500)
    assert night(state, keeper, today + 1, monkeypatch) == 0  # shown again: not acted on at once
    assert list(shown(state)) == list(clock) and shown(state) != clock and small["path"].is_file()


def test_a_kept_copy_still_downloading_keeps_the_swaps_shown_clock(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's reproduction (#432 review): the KEPT copy goes back into a running download (a qBittorrent recheck)
    while the copy to set aside is finished. The group is not judged that pass: the swap's shown change and clock stay
    (before: the group fell to one copy, nothing saw the set-aside copy, and the prune dropped its entry)."""
    big_download, small_download = download("Arrival.2016.1080p.mkv"), download("Arrival.2016.720p.mkv")
    state = make_state(tmp_path, [big_download, small_download])
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0
    clock = shown(state)
    assert list(clock) == [f"0/{small['rel']}"]
    big_download["progress"] = 0.5  # the recheck
    assert night(state, keeper, today + 1, monkeypatch) == 0 and small["path"].is_file()
    assert shown(state) == clock  # before the fix: {}
    big_download["progress"] = 1.0
    assert night(state, keeper, today + 1, monkeypatch, at=3 * HOUR + 300) == 1 and not small["path"].exists()


def test_a_group_of_three_with_one_copy_in_flight_keeps_every_shown_clock(tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """With three copies and the best one in flight, the other two would rank among themselves (the middle copy
    kept): its shown change left the plan. The whole group waits instead, both swaps keep their clocks."""
    big_download = download("Arrival.2016.1080p.mkv")
    state = make_state(tmp_path, [big_download, download("Arrival.2016.720p.mkv"), download("Arrival.2016.480p.mkv")])
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    mid = add_file(state, "Arrival.2016.720p.mkv", 2000)
    low = add_file(state, "Arrival.2016.480p.mkv", 1000)
    probes(monkeypatch, ARRIVAL | {"Arrival.2016.480p.mkv": {"tier": 480, "audio": ["en"]}})
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0
    clock = shown(state)
    assert sorted(clock) == sorted([f"0/{mid['rel']}", f"0/{low['rel']}"])
    big_download["progress"] = 0.5
    assert night(state, keeper, today + 1, monkeypatch) == 0 and mid["path"].is_file() and low["path"].is_file()
    assert shown(state) == clock  # before the fix: only the lowest copy's entry stayed, or none
    big_download["progress"] = 1.0
    assert night(state, keeper, today + 1, monkeypatch, at=3 * HOUR + 300) == 2


def test_a_failed_timestamp_look_in_the_fix_pass_keeps_the_fixs_shown_clock(tmp_path: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """The fix pass's own failed try (its timestamp look can't read the file) is not a judgement: the shown fix stays,
    clock and all (before: the entry was pruned and shown afresh at the next window)."""
    state = make_state(tmp_path)
    row = add_file(state, "Arrival.2016.1080p.mkv", 3000)
    probes(monkeypatch, ARRIVAL)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}, "auto_dedupe": False})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    monkeypatch.setattr(health, "busy", lambda s: None)
    monkeypatch.setattr(caretaker, "timestamps", lambda path, duration: True)  # its timestamps are broken: a remux
    assert asyncio.run(keeper.tick(today * 86400 + 3 * HOUR)) == 0
    clock = {e["key"]: e["shown_at"] for e in caretaker._preview(state.db)["fixes"]}
    assert list(clock) == [f"0/{row['rel']}"]
    with state.db.connect() as conn:  # a re-check of the same file that did not look at timestamps
        conn.execute("UPDATE media_health SET result = json_remove(result, '$.timestamps')")

    def unreadable(path: Path, duration: float) -> bool:
        raise health.CheckFailed("no")

    monkeypatch.setattr(caretaker, "timestamps", unreadable)
    assert asyncio.run(keeper.tick((today + 1) * 86400 + 3 * HOUR)) == 0
    assert {e["key"]: e["shown_at"] for e in caretaker._preview(state.db)["fixes"]} == clock  # before the fix: {}


# ----- day 32, action 8 (the lead): the better copy was set aside because one account reported a damaged spot


def two_1080p(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reporters: str, confirmed: int,
              ) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """A big 1080p copy (more picture) with one reported spot, and a smaller clean 1080p copy of the same film."""
    state = make_state(tmp_path)
    big = add_file(state, "Arrival.2016.1080p.BluRay.mkv", 3000)
    small = add_file(state, "Arrival.2016.1080p.WEB.mkv", 1000)
    st = big["path"].stat()
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media_damage(media_id, rel_path, size, mtime, at_seconds, reported_at, reporters, "
                     "confirmed) VALUES(?,?,?,?,?,?,?,?)", (big["id"], big["rel"], st.st_size, st.st_mtime, 570,
                                                            time.time(), reporters, confirmed))
    probes(monkeypatch, {"Arrival.2016.1080p.BluRay.mkv": {"tier": 1080, "audio": ["en"]},
                         "Arrival.2016.1080p.WEB.mkv": {"tier": 1080, "audio": ["en"]}})
    return state, big, small


def test_one_accounts_unconfirmed_damage_report_does_not_make_the_better_copy_not_whole(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Production 12-05: the caretaker set the 8.9 Mbps copy aside and kept a 3 Mbps one of the same size class as "the
    complete copy", although Library health calls the big one ok. The caretaker read every spot, including one
    account's report nobody confirmed (``_played_spots`` with no viewer is the administrator's view), which the day-4
    review keeps from warning everyone off a healthy file. Only confirmed spots count; the picture rule then keeps the
    big copy."""
    state, big, small = two_1080p(tmp_path, monkeypatch, '["a"]', 0)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert big["path"].is_file() and not small["path"].exists()
    assert caretaker.lately(state.db)[0][0]["detail"] == "kept the copy with more picture"


def test_a_confirmed_spot_still_makes_a_copy_not_whole_and_the_action_records_why(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard (the spot rule is unchanged for a confirmed spot): two accounts reported it, the clean copy is kept. The
    action's stamp keeps the verdict that decided it (the loser's health row and spots go with its library row, so
    action 8's reason could not be read afterwards): codes and numbers only."""
    state, big, small = two_1080p(tmp_path, monkeypatch, '["a", "b"]', 1)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert small["path"].is_file() and not big["path"].exists()
    with state.db.connect() as conn:
        stamp = json.loads(conn.execute("SELECT stamp FROM caretaker_actions").fetchone()[0])
    assert stamp["verdict"] == {
        "set_aside": {"complete": False, "status": "ok", "codes": [], "spots": 1, "timestamps_broken": False,
                       "decode_repeat": None},
        "kept": {"complete": True, "status": "ok", "codes": [], "spots": 0, "timestamps_broken": False,
                 "decode_repeat": None}}


def test_the_administrators_undo_route_puts_a_set_aside_download_back_in_one_step_and_it_stays(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32, action 8's shape end to end: a finished qBittorrent download set aside through the router, then the
    Settings Undo (``POST /api/caretaker/undo/{id}``, the handler itself with the administrator's session) puts the
    file back at its library path, moves the torrent back with it (``set_location`` to the save path), says
    ``restored`` on the card, and the next pass leaves it alone (a copy judged by the same rule is not set aside
    again, B1)."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    through_router(state)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    card = caretaker.lately(state.db)[0][0]
    assert card["undo"] and not small["path"].exists()
    answer = asyncio.run(caretaker_routes.undo(state, SimpleNamespace(username="admin"), card["id"]))
    assert small["path"].is_file() and held_files(state) == []
    assert state.qbit.qbittorrent.moved[-1] == (got["hash"], "/downloads")
    [listed] = asyncio.run(state.qbit.qbittorrent.torrents())  # the torrent itself says it is back, not only the call
    assert (listed["save_path"], listed["content_path"]) == ("/downloads", f"/downloads/{got['name']}")
    back = answer["lately"][0]
    assert back["id"] == card["id"] and back["again"] and not back["undo"]
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert small["path"].is_file()


def decode_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, severity: str) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """The bigger 1080p copy carries one decoding-errors verdict (``severity``); the smaller one is clean."""
    state = make_state(tmp_path)
    big = add_file(state, "Arrival.2016.1080p.BluRay.mkv", 3000, status="warning" if severity == "warning" else "bad",
                   issues=[issue("decode_errors", severity)])
    small = add_file(state, "Arrival.2016.1080p.WEB.mkv", 1000)
    probes(monkeypatch, {"Arrival.2016.1080p.BluRay.mkv": {"tier": 1080, "audio": ["en"]},
                         "Arrival.2016.1080p.WEB.mkv": {"tier": 1080, "audio": ["en"]}})
    return state, big, small


def test_one_warning_of_decoding_errors_does_not_demote_a_clean_full_copy_unless_a_second_look_repeats_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32 (the lead): one warning-level ``decode_errors`` is one probe's word. A second look finding none keeps the
    bigger copy; finding them again (or failing to read it) keeps the old rule, and the action records the repeat."""
    looks: list[str] = []

    def again(path: Path) -> bool:
        looks.append(path.name)
        return False

    monkeypatch.setattr(caretaker, "decodes_again", again, raising=False)
    state, big, small = decode_pair(tmp_path / "a", monkeypatch, "warning")
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert big["path"].is_file() and not small["path"].exists() and looks == [big["path"].name]
    assert caretaker.lately(state.db)[0][0]["detail"] == "kept the copy with more picture"

    monkeypatch.setattr(caretaker, "decodes_again", lambda path: True, raising=False)  # the same errors again: really damaged
    state, big, small = decode_pair(tmp_path / "b", monkeypatch, "warning")
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert small["path"].is_file() and not big["path"].exists()
    with state.db.connect() as conn:
        stamp = json.loads(conn.execute("SELECT stamp FROM caretaker_actions").fetchone()[0])
    assert stamp["verdict"]["set_aside"]["decode_repeat"] is True and stamp["verdict"]["set_aside"]["codes"] == [
        "decode_errors"]


def test_a_second_look_that_cannot_be_made_judges_nothing_and_is_not_repeated_all_night(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of the day-32 delta: a second look that fails (a check that times out, a file that can't be read) never
    sets a copy aside on a guess, and the copy waits ``RETRY_FAILED`` (``_skip``) instead of a full health check on
    every pass all night. The look also counts in the night's probe budget: with none left the group is not judged."""
    looks: list[str] = []

    def unreadable(path: Path) -> bool:
        looks.append(path.name)
        raise IndexError("no streams")

    monkeypatch.setattr(caretaker, "decodes_again", unreadable, raising=False)
    state, big, small = decode_pair(tmp_path / "a", monkeypatch, "warning")
    keeper = caretaker.Caretaker(state)
    assert asyncio.run(keeper.dedupe_pass(CFG)) == 0
    assert asyncio.run(keeper.dedupe_pass(CFG)) == 0  # the next pass: skipped, not looked at again
    assert looks == [big["path"].name] and big["path"].is_file() and small["path"].is_file()

    monkeypatch.setattr(caretaker, "decodes_again", lambda path: looks.append("again") or False, raising=False)
    monkeypatch.setattr(caretaker, "PROBES_PER_NIGHT", 1)  # the first copy's header read spends it all
    looks.clear()
    state, big, small = decode_pair(tmp_path / "b", monkeypatch, "warning")
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert looks == [] and big["path"].is_file() and small["path"].is_file()


def test_a_bad_severity_decoding_verdict_is_never_second_guessed(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard: ten or more errors, or errors at every sample point (severity bad), need no second look."""
    def never(path: Path) -> bool:
        raise AssertionError("a bad verdict is not looked at again")

    monkeypatch.setattr(caretaker, "decodes_again", never, raising=False)
    state, big, small = decode_pair(tmp_path, monkeypatch, "bad")
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert small["path"].is_file() and not big["path"].exists()


def progress(state: Any, media_id: int, user: str, position: float, at: float) -> None:
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) VALUES(?,?,?,?,?)",
                     (user, media_id, position, 6000.0, at))


def accounts(state: Any, *names: str) -> Any:
    """The household's accounts (the administrator is "admin"); returns the account service for ``delete_user``."""
    auth = security.AuthService(state.settings, state.db)
    for name in names:
        auth.create_user(name, "a long enough password")
    return auth


def points(state: Any, rel: str) -> dict[str, tuple[float, float]]:
    with state.db.connect() as conn:
        return {r[0]: (r[1], r[2]) for r in conn.execute(
            "SELECT p.username, p.position, p.updated_at FROM user_playback p JOIN media m ON m.id = p.media_id "
            "WHERE m.rel_path = ?", (rel,))}


def test_undo_gives_the_resume_points_back_to_the_restored_copy(tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32 (the desk, action 8): the set-aside moved each account's resume point to the copy kept, and Undo left
    them there: the restored copy, a new library row, started everyone at 0:00. Undo now gives the points the set-aside
    moved to the restored copy too (an account with a point there already keeps it); the kept copy keeps its own."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    accounts(state, "a", "b", "c")
    through_router(state)
    big_rel = "Arrival.2016.1080p.mkv"
    progress(state, small["id"], "a", 5734.0, 1000.0)
    progress(state, small["id"], "b", 5800.0, 2000.0)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert points(state, big_rel) == {"a": (5734.0, 1000.0), "b": (5800.0, 2000.0)}  # moved to the copy kept
    action = caretaker.lately(state.db)[0][0]["id"]
    with state.db.connect() as conn:
        kept_id = conn.execute("SELECT id FROM media WHERE rel_path = ?", (big_rel,)).fetchone()[0]
    progress(state, kept_id, "c", 10.0, 3000.0)  # someone who only ever watched the kept copy
    asyncio.run(caretaker.undo(state, action))
    assert points(state, small["rel"]) == {"a": (5734.0, 1000.0), "b": (5800.0, 2000.0)}
    assert points(state, big_rel) == {"a": (5734.0, 1000.0), "b": (5800.0, 2000.0), "c": (10.0, 3000.0)}


def fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, report: Any, status: str = "ok",
          issues: list[dict[str, Any]] | None = None) -> tuple[int, list[str]]:
    """One healthy-looking copy in a household of one account; ``report(db, media_id)`` files that account's report; the
    fix pass then runs (its remux and replace are recorded, not done). Returns how many it fixed and what it did."""
    state = make_state(tmp_path)
    copy = add_file(state, "Arrival.2016.1080p.mkv", 3000, status=status, issues=issues)
    calls: list[str] = []

    async def remux(self: Any, row: dict[str, Any], path: Path, torrents: Any, single: bool = False) -> int:
        calls.append("remux")
        return caretaker._record(state.db, "remux", "done", row, stamp={"single": 1} if single else None)

    async def replace(self: Any, row: dict[str, Any], single: bool = False) -> int:
        calls.append("replace")
        return 1

    monkeypatch.setattr(caretaker.Caretaker, "remux", remux)
    monkeypatch.setattr(caretaker.Caretaker, "replace", replace)
    monkeypatch.setattr(caretaker, "timestamps", lambda path, duration: False)
    monkeypatch.setattr(caretaker, "PAUSE_SECONDS", 0)
    accounts(state, "only")
    report(state.db, copy["id"])
    return asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)), calls


def server_press(db: Any, media_id: int) -> bool:
    """The press of playback-info on a finished, unreadable file: the server's own evidence (``server=True``)."""
    return health.report_played(db, media_id, 0, "only", False, start=True, server=True)


def player_unplayable(db: Any, media_id: int) -> bool:
    """A player posting ``reason="unplayable"`` at the start: the account's word, one device's perhaps."""
    return health.report_played(db, media_id, 0, "only", False, start=True)


def test_a_one_account_household_cant_play_report_gets_the_copy_fixed_overnight(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32 (the lead): after the confirmed-only change the fix pass would never act on the day-31 "This copy can't be
    played" press, because one account can't confirm anything. The fix pass counts one account's "can't be played at
    all" report (the press at 0:00, ``start``), the same one that steers that account's Play; dedupe stays confirmed."""
    assert fixes(tmp_path, monkeypatch, server_press) == (1, ["remux"])


def test_a_players_own_unplayable_report_waits_unless_library_health_already_doubts_the_file(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead's N-A: ``start`` is also set by a player posting "unplayable" at the start, which is client word (one
    device that can't decode a codec). Alone, on a file Library health calls ok, it drives nothing; on a file health
    already doubts (decoding errors, a bad issue, broken timestamps), it does, but not on a harmless warning (silent
    credits, no sound track); a second account's report confirms it like any spot."""
    assert fixes(tmp_path / "ok", monkeypatch, player_unplayable) == (0, [])
    harmless = [issue("audio_ends", "warning"), issue("no_audio", "warning")]  # the credits' silence, no sound track
    assert fixes(tmp_path / "harmless", monkeypatch, player_unplayable, "warning", harmless) == (0, [])
    assert fixes(tmp_path / "doubted", monkeypatch, player_unplayable, "warning",
                 [issue("decode_errors", "warning")]) == (1, ["remux"])
    assert not caretaker.doubted({"issues": harmless}) and caretaker.doubted({"issues": [issue("x", "bad")]})
    assert caretaker.doubted({"issues": []}, True) and caretaker.doubted({"issues": [issue("played_damage", "warning")]})
    assert fixes(tmp_path / "second", monkeypatch, lambda db, mid: (
        player_unplayable(db, mid), health.report_played(db, mid, 0, "other", False, start=True))) == (1, ["remux"])


def test_one_accounts_reports_drive_only_a_few_fixes_a_night(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead's N-A cap: server-evidenced single-account reports on five files fix ``SINGLE_FIXES_PER_NIGHT`` of
    them tonight, across passes and restarts (counted in the actions); a confirmed spot is never capped."""
    state = make_state(tmp_path)
    calls: list[str] = []

    async def remux(self: Any, row: dict[str, Any], path: Path, torrents: Any, single: bool = False) -> int:
        calls.append(path.name)
        return caretaker._record(state.db, "remux", "done", row, stamp={"single": 1} if single else None)

    monkeypatch.setattr(caretaker.Caretaker, "remux", remux)
    monkeypatch.setattr(caretaker, "timestamps", lambda path, duration: False)
    monkeypatch.setattr(caretaker, "PAUSE_SECONDS", 0)
    accounts(state, "only")
    for n in range(5):
        server_press(state.db, add_file(state, f"Film.{n}.2016.1080p.mkv", 3000 + n)["id"])
    assert caretaker.SINGLE_FIXES_PER_NIGHT == 3
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG, limit=10)) == 3 and len(calls) == 3
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG, limit=10)) == 0 and len(calls) == 3  # a restart too
    left = sorted({f"Film.{n}.2016.1080p.mkv" for n in range(5)} - set(calls))
    with state.db.connect() as conn:
        conn.execute("UPDATE media_damage SET confirmed = 1 WHERE media_id = (SELECT id FROM media WHERE rel_path = ?)",
                     (left[0],))
    assert len(left) == 2 and asyncio.run(caretaker.Caretaker(state).fix_pass(CFG, limit=10)) == 1
    assert calls[-1] == left[0]


def test_a_single_accounts_mid_film_spot_still_waits_for_confirmation_in_the_fix_pass(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The day-4 rule holds for the fix pass: one account's player reporting a spot mid-film (or the sound dropping at
    the start, or a start report well after the first seconds) is not enough to remux or replace for everyone; the
    administrator's report, or a second account's, is."""
    for name, report, expected in (
            ("mid-film", lambda db, mid: health.report_played(db, mid, 570, "only", False), (0, [])),
            ("late start flag", lambda db, mid: health.report_played(db, mid, 300, "only", False, start=True), (0, [])),
            ("sound only", lambda db, mid: health.report_played(db, mid, 0, "only", False, sound=True, start=True),
             (0, [])),
            ("administrator", lambda db, mid: health.report_played(db, mid, 570, "admin", True), (1, ["remux"]))):
        assert fixes(tmp_path / name.replace(" ", "-"), monkeypatch, report) == expected, name


def test_a_deleted_accounts_reports_stop_driving_the_fix_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead's N-B: ``delete_user`` removes the account from the spots it reported. A spot left with no reporter goes,
    unless the administrator confirmed it (``confirm_played`` adds no name: it stays confirmed with no names); a spot
    two accounts confirmed stays confirmed with the other name; a spot nobody named (the server's own) stays; a row
    whose reporters can't be read never stops the deletion."""
    state = make_state(tmp_path)
    auth = accounts(state, "kid", "mum")
    ids = [add_file(state, f"F.{n}.mkv", 100 + n)["id"] for n in range(5)]
    alone, shared, plain, by_admin, broken = ids
    health.report_played(state.db, alone, 0, "kid", False, start=True, server=True)
    health.report_played(state.db, shared, 570, "kid", False)
    health.report_played(state.db, shared, 570, "mum", False)  # two accounts: confirmed
    health.report_played(state.db, plain, 0, "", False, start=True, server=True)  # nobody named: the server's own
    health.report_played(state.db, by_admin, 570, "kid", False)
    assert health.confirm_played(state.db, by_admin, 570)  # the administrator confirms: no name is added
    health.report_played(state.db, broken, 570, "kid", False)
    with state.db.connect() as conn:
        conn.execute('UPDATE media_damage SET reporters = \'["kid"\' WHERE media_id = ?', (broken,))  # unreadable
    confirmed, single = caretaker._fix_spots(state.db)
    assert (confirmed, single) == ({shared: 1, by_admin: 1}, {alone: True, plain: True})
    auth.delete_user("kid")
    confirmed, single = caretaker._fix_spots(state.db)
    assert (confirmed, single) == ({shared: 1, by_admin: 1}, {plain: True})
    with state.db.connect() as conn:
        left = [tuple(r) for r in conn.execute("SELECT media_id, reporters, confirmed FROM media_damage "
                                               "ORDER BY media_id")]
        assert conn.execute("SELECT COUNT(*) FROM users WHERE username = 'kid'").fetchone()[0] == 0
    assert left == [(shared, '["mum"]', 1), (plain, "[]", 0), (by_admin, "[]", 1), (broken, '["kid"', 0)]


def test_an_action_that_ends_lost_keeps_no_resume_points(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead's N-C: ``lost`` set through ``_claim`` (Undo, the purge) has no Undo left, so no member's points."""
    state = make_state(tmp_path)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO caretaker_actions(kind, state, root_index, rel_path, label, stamp, at) VALUES("
                     "'dedupe', 'held', 0, 'x.mkv', 'x', ?, ?)", (json.dumps({"resume": [["a", 1.0, 2.0, 3.0, 0]]}),
                                                                 time.time()))
    assert caretaker._claim(state.db, 1, "held", "lost") and "resume" not in stamps(state)[0]


def test_an_account_deleted_before_undo_gets_no_resume_point_back_nor_does_a_name_made_again(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32 review (privacy): the set-aside keeps each account's point in the action's stamp for Undo. Deleting the
    account removes those entries too (as its ``user_playback`` rows), and Undo gives back only to accounts that exist
    now: not to the deleted one, and not to the same name made again, which must inherit nothing."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    auth = accounts(state, "kid", "mum")
    through_router(state)
    progress(state, small["id"], "kid", 5734.0, 1000.0)
    progress(state, small["id"], "mum", 5800.0, 2000.0)
    progress(state, small["id"], "admin", 5777.0, 1500.0)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    auth.delete_user("kid")
    with state.db.connect() as conn:
        stamp = json.loads(conn.execute("SELECT stamp FROM caretaker_actions WHERE id = ?", (action,)).fetchone()[0])
    assert sorted(point[0] for point in stamp["resume"]) == ["admin", "mum"]  # nothing of "kid" is kept
    auth.create_user("kid", "another long password")
    asyncio.run(caretaker.undo(state, action))
    assert points(state, small["rel"]) == {"admin": (5777.0, 1500.0), "mum": (5800.0, 2000.0)}


def test_undo_gives_a_point_only_to_accounts_that_exist_even_if_the_stamp_still_names_a_deleted_one(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The give-back itself checks, not only the scrub: a stamp written before this fix (or a deletion that missed it)
    must never recreate a deleted account's rows."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    accounts(state, "mum")
    through_router(state)
    progress(state, small["id"], "ghost", 5750.0, 1000.0)
    progress(state, small["id"], "mum", 5800.0, 2000.0)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    asyncio.run(caretaker.undo(state, action))
    assert points(state, small["rel"]) == {"mum": (5800.0, 2000.0)}


def stamps(state: Any) -> list[dict[str, Any]]:
    """The set-aside's own stamp (the first action)."""
    with state.db.connect() as conn:
        return [json.loads(conn.execute("SELECT stamp FROM caretaker_actions ORDER BY id LIMIT 1").fetchone()[0])]


def test_one_unreadable_stamp_never_stops_an_accounts_deletion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review N4: the scrub of the stamps' resume points skips a row it can't read; the deletion still happens."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    auth = accounts(state, "kid")
    through_router(state)
    progress(state, small["id"], "kid", 5710.0, 1000.0)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    with state.db.connect() as conn:
        conn.execute("INSERT INTO caretaker_actions(kind, state, root_index, rel_path, label, stamp, at) "
                     "VALUES('dedupe', 'held', 0, 'x.mkv', 'x', '{\"resume\": not json', ?)", (time.time(),))
        conn.execute("INSERT INTO caretaker_actions(kind, state, root_index, rel_path, label, stamp, at) "
                     "VALUES('dedupe', 'held', 0, 'y.mkv', 'y', '{\"resume\": 5}', ?)", (time.time(),))
    auth.delete_user("kid")
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users WHERE username = 'kid'").fetchone()[0] == 0
    assert stamps(state)[0]["resume"] == []


def test_the_resume_points_leave_the_stamp_once_given_back_or_when_no_undo_is_left(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review N5: an action that can't be undone any more (restored, purged) keeps no member's resume points."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    accounts(state, "a")
    through_router(state)
    progress(state, small["id"], "a", 5710.0, 1000.0)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    assert stamps(state)[0]["resume"]  # kept while Undo is possible
    asyncio.run(caretaker.undo(state, action))
    assert points(state, small["rel"]) == {"a": (5710.0, 1000.0)} and "resume" not in stamps(state)[0]
    with state.db.connect() as conn:  # a set-aside that is purged: the same
        conn.execute("UPDATE caretaker_actions SET state = 'held', stamp = ? WHERE id = ?",
                     (json.dumps({"resume": [["a", 1.0, 2.0, 3.0, 0]]}), action))
    caretaker._finish(state.db, action, "purged")
    assert "resume" not in stamps(state)[0]


def test_undo_gives_the_newer_of_the_snapshot_and_the_point_on_the_kept_copy(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32 review: an account that went on watching the copy kept after the set-aside gets that newer point on the
    restored copy, not its older snapshot; an older point on the kept copy never replaces the snapshot."""
    state, small, got = finished_pair(tmp_path, monkeypatch)
    accounts(state, "a", "b")
    through_router(state)
    progress(state, small["id"], "a", 5710.0, 1000.0)
    progress(state, small["id"], "b", 5790.0, 2000.0)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    with state.db.connect() as conn:
        conn.execute("UPDATE user_playback SET position = 4000, updated_at = 5000 WHERE username = 'a'")
        conn.execute("UPDATE user_playback SET position = 5, updated_at = 10 WHERE username = 'b'")
    asyncio.run(caretaker.undo(state, action))
    assert points(state, small["rel"]) == {"a": (4000.0, 5000.0), "b": (5790.0, 2000.0)}


def test_the_empty_hold_folder_undo_cannot_remove_is_used_again_not_left_to_pile_up(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Day 32 (the desk, action 8): production mounts /downloads read-only in the app, so after Undo the app's rmdir of
    the hold folder fails (only qBittorrent can write there) and an empty folder stays. It can't be removed, so the
    next set-aside takes it over (``free_slot``) instead of making a folder per action."""
    first = download("Arrival.2016.720p.mkv")
    second = download("Dune.2021.720p.mkv")
    state = make_state(tmp_path, [first, second])
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, {**ARRIVAL, "Dune.2021.1080p.mkv": {"tier": 1080, "audio": ["en"]},
                         "Dune.2021.720p.mkv": {"tier": 720, "audio": ["en"]}})
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)

    def read_only(self: Path) -> None:
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(Path, "rmdir", read_only)
    through_router(state)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    with caplog.at_level(logging.DEBUG, logger="clearstream.caretaker"):
        asyncio.run(caretaker.undo(state, action))
    quiet = [r for r in caplog.records if r.getMessage() == "caretaker left an empty hold folder"]
    assert [(r.levelno, r.errno) for r in quiet] == [(logging.DEBUG, "EROFS")]
    hold = state.root / ".clearstream-removed"
    assert [p.name for p in hold.iterdir()] == [str(action)] and not list((hold / str(action)).iterdir())
    add_file(state, "Dune.2021.1080p.mkv", 3000)
    add_file(state, "Dune.2021.720p.mkv", 1000)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    again = caretaker.lately(state.db)[0][0]["id"]
    assert again != action and [p.name for p in hold.iterdir()] == [str(action)]  # the same folder, no new one
    assert state.qbit.qbittorrent.moved[-1] == (second["hash"], f"/downloads/.clearstream-removed/{action}")
    assert held_files(state) == ["Dune.2021.720p.mkv"]
    asyncio.run(caretaker.undo(state, again))  # and Undo finds the file where the action says
    assert (state.root / "Dune.2021.720p.mkv").is_file()


def test_a_three_copy_group_with_one_copy_left_alone_settles_and_never_touches_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32 (the desk): S1E8 had three copies after Undo (a pack file, the kept copy, the restored copy). A copy put
    back with Undo is left alone whatever the new rules say (B1): the best copy is kept, the other loser is set
    aside, the restored copy stays, and the group settles."""
    state = make_state(tmp_path)
    best = add_file(state, "Arrival.2016.1080p.BluRay.mkv", 3000)
    alone = add_file(state, "Arrival.2016.1080p.WEB.mkv", 2000)
    other = add_file(state, "Arrival.2016.1080p.HDTV.mkv", 1000)
    caretaker._record(state.db, "dedupe", "restored", {"root_index": 0, "rel_path": alone["rel"], "size": 2000,
                                                       "kind": "video"}, detail="x", stamp={"via": "rename"})
    probes(monkeypatch, {f"Arrival.2016.1080p.{n}.mkv": {"tier": 1080, "audio": ["en"]}
                         for n in ("BluRay", "WEB", "HDTV")})
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert best["path"].is_file() and alone["path"].is_file() and not other["path"].exists()
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert alone["path"].is_file()
