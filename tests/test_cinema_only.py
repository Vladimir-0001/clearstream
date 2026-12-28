"""Still only in cinemas (app/cinema.py, docs/GET-AND-PLAY.md "Still only in cinemas").

A film a few weeks out of the cinema with no digital, disc or TV date anywhere has no real WEB or BluRay copy; such a
copy is pushed down with the words, Get & play takes none by itself and offers one "Get & play anyway" press. Wrong
dates must be cheap: nothing is hidden, a hand pick still starts, and any doubt turns the rule off.

``cinema_ages.json``: the household's 56 picks of the last weeks as ages only (days since the film's earliest cinema
date and since its earliest digital date when it was picked; whether it was watched; whether it was a "maybe" whose
date we may not have had). No titles, ids or household data.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app import cinema, ratings
from app.entertainment import Title
from app.releases import group
from app.routers.entertainment import play_order
from tests.helpers import until

FILM = "tt0000001"
NAME = "A Film"
AGES = json.loads((Path(__file__).with_name("cinema_ages.json")).read_text(encoding="utf-8"))
WORDS = f"{cinema.WORDS}. {cinema.SENTENCE}"


def _today() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


def _on(age: int, gap: int | None) -> tuple[str, str | None]:
    """The dates of a film that opened ``age`` days ago, out digitally ``gap`` days ago (None: no digital date)."""
    today = _today()
    return ((today - dt.timedelta(days=age)).isoformat(),
            (today - dt.timedelta(days=gap)).isoformat() if gap is not None else None)


def _dated(age: int, gap: int | None) -> None:
    known = _on(age, gap)
    cinema.dates_of = lambda film: known if film == FILM else None


def _rel(name: str, source: str | None = "web", tier: str = "1080", **extra: Any) -> dict[str, Any]:
    return {"title": name, "tier": tier, "size_bytes": 2 * 2**30, "seeders": 60, "languages": [], "english": True,
            "quality": {"source": source}, "magnet_url": f"magnet:?xt=urn:btih:{len(name):040d}&dn={name}",
            "availability": {"level": "good"}, **extra}


def _found(choices: list[dict[str, Any]]) -> dict[str, Any]:
    return {"choices": choices, "cinema": cinema.note(choices)}


def _copies(choices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for c in choices for r in (c["release"], *c["alternates"])]


@pytest.fixture(autouse=True)
def fresh_rule() -> Iterator[None]:
    before = cinema.enabled, cinema.dates_of, cinema.exempt_check
    cinema.reset()
    cinema.enabled, cinema.dates_of, cinema.exempt_check = True, None, None
    yield
    cinema.reset()
    cinema.enabled, cinema.dates_of, cinema.exempt_check = before


# ------------------------------------------------------------------ the household's own picks: no wrong hits


def test_none_of_the_households_56_picks_would_have_been_pushed_down() -> None:
    """Every pick had a digital date in some country when it was picked (gap >= 0), so the rule was lifted for all
    of them, the 10 the household watched included."""
    assert len(AGES) == 56 and sum(r["watched"] for r in AGES) == 10 and sum(r["maybe"] for r in AGES) == 9
    for row in AGES:
        _dated(row["theatrical_age_days"], row["digital_gap_days"])
        choices = group([_rel("Film.2026.1080p.WEB-DL"), _rel("Film.2026.1080p.BluRay", "bluray")], film=FILM)
        assert not any(r.get("cinema") or r.get("manual_only") for r in _copies(choices)), row
        assert cinema.note(choices) is None
        assert play_order(_found(choices))  # Get & play takes one as before
    assert cinema.flush() == 0


def test_the_nine_maybes_without_their_date_are_pushed_down_but_play_in_one_press() -> None:
    """A maybe whose digital date we didn't have: the rule holds (all were under 120 days), the copies keep their
    place in the chooser with the words, and "Get & play anyway" takes one."""
    maybes = [r for r in AGES if r["maybe"]]
    assert len(maybes) == 9
    for row in maybes:
        cinema.reset()
        _dated(row["theatrical_age_days"], None)
        choices = group([_rel("Film.2026.1080p.WEB-DL")], film=FILM)
        [copy] = _copies(choices)
        assert copy["cinema"] and copy["anyway"] and copy["manual_only"] == WORDS
        found = _found(choices)
        assert found["cinema"] == {"title": cinema.WORDS, "note": cinema.SENTENCE, "anyway": True}
        assert play_order(found) == []
        assert [r["title"] for r in play_order(found, anyway=True)] == ["Film.2026.1080p.WEB-DL"]


# ------------------------------------------------------------------ the Dec 25 case


def test_the_dec_25_case_a_web_label_ten_days_after_the_cinema_date_is_pushed_down() -> None:
    """Ten days in cinemas, no digital date anywhere, a copy named WEB: pushed down with the words. Get & play and
    Auto-get (``play_order`` without ``anyway``) take nothing; the one press takes it; a cam keeps today's rules."""
    _dated(10, None)
    web, cam = _rel("Film.2026.1080p.WEB-DL.x264"), _rel("Film.2026.CAM", "cam", tier="cam")
    choices = group([web, cam], film=FILM)
    assert web["cinema"] and web["anyway"] and web["manual_only"] == WORDS
    assert "cinema" not in cam and "anyway" not in cam and WORDS not in cam.get("manual_only", "")
    assert not any(c.get("recommended") and c["release"] is web for c in choices)
    found = _found(choices)
    assert web not in play_order(found)
    assert web in play_order(found, anyway=True)
    assert cinema.fires(FILM) == (10, None)


def test_a_copy_without_a_web_or_bluray_label_still_leads_and_no_anyway_is_needed() -> None:
    _dated(30, None)
    web, plain = _rel("Film.2026.1080p.WEB-DL"), _rel("Film.2026.1080p.x264", None)
    choices = group([web, plain], film=FILM)
    assert "cinema" not in plain and "manual_only" not in plain
    assert [r["title"] for r in play_order(_found(choices))] == ["Film.2026.1080p.x264"]
    assert next(c for c in choices if c.get("recommended"))["release"] is plain


def test_a_copy_held_back_for_another_reason_is_not_taken_by_the_anyway_press() -> None:
    """Dolby Vision only: held back with its own warning too, so "anyway" (this rule alone) never takes it."""
    _dated(30, None)
    dv = _rel("Film.2026.2160p.WEB-DL.DV", tier="2160")
    dv["quality"]["dv_only"] = True
    choices = group([dv], film=FILM)
    assert dv["cinema"] and "anyway" not in dv and WORDS in dv["manual_only"]
    found = _found(choices)
    assert found["cinema"]["anyway"] is False and play_order(found, anyway=True) == []


# ------------------------------------------------------------------ the window's edges


@pytest.mark.parametrize(("age", "gap", "held"), [
    (119, None, True), (120, None, False), (-3, None, True),  # 120 days after the cinema date; a preview counts
    (30, -15, True), (30, -14, False), (30, 0, False),  # lifted 14 days before the digital date
])
def test_the_window(age: int, gap: int | None, held: bool) -> None:
    assert cinema.still_only(*_on(age, gap), _today()) is held


def test_window_reads_the_earliest_dates_in_any_country() -> None:
    details = {"release_dates": {"results": [
        {"iso_3166_1": "US", "release_dates": [{"type": 3, "release_date": "2026-12-19T00:00:00.000Z"},
                                               {"type": 4, "release_date": "2027-02-10T00:00:00.000Z"}]},
        {"iso_3166_1": "FR", "release_dates": [{"type": 2, "release_date": "2026-12-10T00:00:00.000Z"},
                                               {"type": 1, "release_date": "2026-09-01T00:00:00.000Z"},  # premiere
                                               {"type": 5, "release_date": "2027-01-30T00:00:00.000Z"}]},
        {"iso_3166_1": "XX", "release_dates": [{"type": 6, "release_date": "not a date"}, "junk"]},
        "junk",
    ]}}
    assert cinema.window(details) == ("2026-12-10", "2027-01-30")
    assert cinema.window({}) == (None, None)
    assert cinema.window({"release_dates": {"results": [{"release_dates": [
        {"type": 4, "release_date": "2026-01-01"}]}]}}) == (None, "2026-01-01")


# ------------------------------------------------------------------ any doubt: the rule is off


def _raises(film: str) -> None:
    raise RuntimeError("lookup failed")


@pytest.mark.parametrize("dates_of", [None, lambda f: None, lambda f: (None, None), lambda f: (None, "2026-01-01"),
                                      lambda f: ("not a date", None), _raises])
def test_no_dates_or_a_failed_lookup_turns_the_rule_off(dates_of: Any) -> None:
    cinema.dates_of = dates_of
    choices = group([_rel("Film.2026.1080p.WEB-DL")], film=FILM)
    assert not any(r.get("cinema") or r.get("manual_only") for r in _copies(choices))
    assert play_order(_found(choices))


def test_the_switch_off_and_shows_are_never_touched() -> None:
    _dated(10, None)
    cinema.enabled = False
    assert cinema.mark([_rel("Film.2026.1080p.WEB-DL")], FILM) == 0
    cinema.enabled = True
    assert cinema.mark([_rel("Show.S01E01.1080p.WEB-DL")], None) == 0  # watch.py passes no film for an episode


def test_the_lookup_is_never_waited_on() -> None:
    """Dates come from memory (``ratings.dates``); the rule adds no request and no wait to a search or a Play."""
    calls: list[str] = []
    cinema.dates_of = lambda film: calls.append(film)  # type: ignore[func-returns-value]
    started = time.monotonic()
    group([_rel("Film.2026.1080p.WEB-DL")], film=FILM)
    assert calls == [FILM] and time.monotonic() - started < 1
    assert cinema.wanted() == [FILM]  # the background sweep asks for its dates first


# ------------------------------------------------------------------ lifted once the household has and watched it


def test_a_healthy_copy_watched_past_half_lifts_the_rule_for_that_film() -> None:
    _dated(10, None)
    asked: list[tuple[str, Any]] = []

    def check(film: str, title: Any) -> bool:
        asked.append((film, title))
        return True

    cinema.exempt_check = check
    title = object()

    async def run() -> tuple[Any, Any]:
        first = cinema.fires(FILM, title)  # the check runs in a worker thread; the rule holds meanwhile
        await until(lambda: FILM in cinema._exempt)
        return first, cinema.fires(FILM, title)

    assert asyncio.run(run()) == ((10, None), None)
    assert asked == [(FILM, title)]


def test_a_failed_library_check_keeps_the_rule() -> None:
    _dated(10, None)

    def check(film: str, title: Any) -> bool:
        raise OSError("database busy")

    cinema.exempt_check = check

    async def run() -> Any:
        cinema.fires(FILM, object())
        await until(lambda: FILM in cinema._exempt)
        return cinema.fires(FILM, object())

    assert asyncio.run(run()) == (10, None)


def test_watched_here_needs_a_healthy_copy_and_half_watched(tmp_path: Path) -> None:
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    title = Title(id=FILM, kind="movie", title=NAME, year="2026")
    state = types.SimpleNamespace(db=db)
    assert cinema.watched_here(state, title) is False  # not in the library
    now = time.time()
    with db.connect() as conn:
        media = conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                             "VALUES (0, 'Films/A.Film.2026.1080p.mkv', 'A Film', 'video', 'video/x-matroska', 1, "
                             "?, ?)", (now, now)).lastrowid
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES ('someone', ?, 2000, 6000, ?)", (media, now))
    assert cinema.watched_here(state, title) is False  # a third watched, and not checked
    with db.connect() as conn:
        conn.execute("INSERT INTO media_health(media_id, rel_path, size, mtime, version, status, result, checked_at) "
                     "VALUES (?, 'Films/A.Film.2026.1080p.mkv', 1, ?, 1, 'ok', '{}', ?)", (media, now, now))
    assert cinema.watched_here(state, title) is False  # healthy, but only a third watched
    with db.connect() as conn:
        conn.execute("UPDATE user_playback SET position=3000 WHERE media_id=?", (media,))
    assert cinema.watched_here(state, title) is True
    with db.connect() as conn:
        conn.execute("UPDATE media_health SET status='bad' WHERE media_id=?", (media,))
    assert cinema.watched_here(state, title) is False


# ------------------------------------------------------------------ counted, never named


def test_one_line_per_film_with_ages_and_copies_written_outside_the_request(caplog: pytest.LogCaptureFixture) -> None:
    _dated(10, None)
    caplog.set_level(logging.INFO, logger="clearstream.cinema")
    copies = [_rel("A.Film.2026.1080p.WEB-DL"), _rel("A.Film.2026.720p.WEBRip", "webrip", tier="720")]
    assert cinema.mark(copies, FILM, Title(id=FILM, kind="movie", title=NAME)) == 2
    assert cinema.mark(copies, FILM) == 2  # the same film again the same day: still one line
    assert not caplog.records  # never inside the search's request
    assert cinema.flush() == 1 and cinema.flush() == 0
    [line] = caplog.records
    assert line.getMessage() == "cinema rule fired"
    assert (line.film, line.cinema_age_days, line.digital_gap_days, line.copies) == (FILM, 10, None, 2)  # type: ignore[attr-defined]
    assert not any(NAME in str(v) or "A.Film" in str(v) for v in vars(line).values())


def test_the_line_names_no_film_in_the_persisted_file(tmp_path: Path) -> None:
    """docs/SECURITY.md "Day 32: the persisted log": stdout keeps the film's id, the file on the data volume never
    does (the shape of test_d32's artwork line)."""
    from app import logging_setup

    _dated(10, None)
    f = tmp_path / "app.log"
    # Write out what earlier tests in this worker still have queued first: configure_logging repoints the file
    # writer, so a queued line (another test's "cinema rule fired") would land in our file (nightly 6587, gw2).
    assert logging_setup.flush_logging()
    logging_setup.configure_logging("INFO", True, log_file=f)
    try:
        assert cinema.mark([_rel("A.Film.2026.1080p.WEB-DL")], FILM) == 1 and cinema.flush() == 1
        assert logging_setup.flush_logging()
        text = f.read_text()
        [line] = [json.loads(x) for x in text.splitlines() if '"cinema rule fired"' in x]
        assert FILM not in text and "film" not in line
        assert (line["cinema_age_days"], line["copies"]) == (10, 1)
    finally:
        logging_setup.configure_logging("INFO", True)  # no file: closes ours


# ------------------------------------------------------------------ the dates: read with the age ratings, kept


def _details(*rows: tuple[int, str]) -> dict[str, Any]:
    return {"id": 7, "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [
        {"type": t, "release_date": f"{d}T00:00:00.000Z", "certification": "PG-13"} for t, d in rows]}]}}


def test_ratings_keep_a_films_dates_across_lookups_and_the_file(tmp_path: Path) -> None:
    found = ratings.Ratings(tmp_path / "ratings.json")
    assert found.dates(FILM) is None  # never read: the rule is off
    found.take("movie", FILM, _details((3, "2026-12-15")))
    assert found.dates(FILM) == ("2026-12-15", None)
    found.take("movie", FILM, _details((3, "2026-12-15"), (4, "2027-03-01")))
    assert found.dates(FILM) == ("2026-12-15", "2027-03-01")
    found.take("movie", FILM, {"id": 7})  # an artwork lookup without the dates keeps them
    found.note(FILM, "failed")
    assert found.dates(FILM) == ("2026-12-15", "2027-03-01")
    found.save()
    again = ratings.Ratings(tmp_path / "ratings.json")
    again.load()
    assert again.dates(FILM) == ("2026-12-15", "2027-03-01")
    found.take("series", "tt0000002", _details((3, "2026-12-15")))
    assert found.dates("tt0000002") is None


def test_a_young_film_is_asked_again_daily_and_a_searched_one_without_dates_at_once() -> None:
    found = ratings.Ratings(None)
    young, *_ = _on(30, None)
    found.take("movie", FILM, _details((3, young)))
    now = time.time()
    assert not found.due(FILM, now) and found.due(FILM, now + cinema.REFRESH + 1)
    old, *_ = _on(400, None)
    found.take("movie", "tt0000003", _details((3, old)))
    assert not found.due("tt0000003", now + cinema.REFRESH + 1)  # past its window: the usual 60 days
    found.entries["tt0000004"] = {"c": "PG", "d": [], "s": "ok", "at": now}  # from before the rule
    assert not found.due("tt0000004", now)
    found.wanted = {"tt0000004"}
    assert found.due("tt0000004", now)
