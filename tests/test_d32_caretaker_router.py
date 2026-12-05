"""Day 32, the caretaker's first real window (docs/LIBRARY-CARETAKER.md "Day 32: the router has no set_location").

12-05 07:01 UTC: three planned 720p -> 1080p set-asides all ended "caretaker couldn't set a copy aside ...
reason=AttributeError". Production's ``state.qbit`` is an ``EngineRouter`` (app/main.py, the opening engine is on) and the
router had no ``set_location``; every caretaker test ran against a bare fake qBittorrent, so none could see it. These
tests run the pass through the REAL router (``EngineRouter`` over the caretaker tests' fake qBittorrent and a quiet fake
opening engine) on the production shape: finished single-file downloads in /downloads, a read-only app mount."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

import pytest

from app import caretaker, health
from app.engine import EngineRouter
from app.qbit import QbitUnavailable
from tests.test_d31_caretaker import (
    ARRIVAL,
    CFG,
    HOUR,
    add_file,
    download,
    gated_keeper,
    held_files,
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
