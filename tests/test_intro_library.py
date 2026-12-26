"""The slow library pass over existing seasons, and the second look at abstentions once a season's group forms."""
import asyncio
import os

import pytest

from app import intro, subtitle_warm, transcode
from tests.test_intro_server import season

NO_MATCH = [[5, 28, "YWJjZA=="], {}]


@pytest.fixture
def state(authed, monkeypatch):
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 2)
    return authed.app.state.cs


@pytest.fixture
def rests(monkeypatch):
    """The library pass's rest after each read, recorded instead of waited (docs/CI.md "The timing lint")."""
    gaps = []

    async def rest(_self, gap):
        gaps.append(gap)

    monkeypatch.setattr(intro.Service, "_rest", rest)
    return gaps


def library_pass(worker):
    """What ``Service.run`` does with the library while nothing is pending, minus its waits."""
    async def walk():
        if worker.library is None:
            await worker._list()
        for _ in range(20):
            if not worker.library:
                return
            plan = worker.library[0]
            if await worker._season(plan[0], intro.LIBRARY_GAP, plan) and worker.library and worker.library[0] is plan:
                worker.library.pop(0)
    asyncio.run(walk())


def rows(state):
    with state.db.connect() as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT media_id, generation FROM media_intro")}


def watched(state, mid, at, legacy=False):
    with state.db.connect() as conn:
        if legacy:
            conn.execute("INSERT INTO playback VALUES(?,10,100,?)", (mid, at))
        else:
            conn.execute("INSERT INTO user_playback(username,media_id,position,duration,updated_at) "
                         "VALUES('a',?,10,100,?)", (mid, at))


def test_watched_seasons_first_from_the_latest_episode_then_newest_files(state, media_root):
    shows = (("Alpha", 4), ("Bravo", 3), ("Close", 2), ("Delta", 3), ("Echo", 3), ("Fox", 3))
    ids = season(state, media_root, [f"{show}.S01E0{i}" for show, n in shows for i in range(1, n + 1)]
                 + ["Echo.S01E02E03", "Echo.S00E01"])
    with state.db.connect() as conn:
        conn.execute("UPDATE media SET root_index=1 WHERE rel_path LIKE 'Delta.%'")  # not the downloads root
        conn.execute("UPDATE media SET mtime=2e9 WHERE rel_path LIKE 'Echo.%'")
        conn.execute("UPDATE media SET mtime=1e9 WHERE rel_path LIKE 'Fox.%'")
    watched(state, ids["Alpha.S01E01"], 50)
    watched(state, ids["Alpha.S01E03"], 100, legacy=True)
    watched(state, ids["Bravo.S01E02"], 200)
    watched(state, ids["Delta.S01E02"], 300)
    want = ["Bravo.S01E02", "Alpha.S01E03", "Echo.S01E01", "Fox.S01E01"]
    assert [plan[0] for plan in intro._library(state)] == [ids[n] for n in want]
    alpha = intro._library(state)[1]
    assert alpha == [ids[f"Alpha.S01E0{i}"] for i in (3, 4, 2, 1)], "from the latest watched, then after, then before"
    worker = intro.Service(state)
    asyncio.run(worker._list())
    assert worker.library == intro._library(state)
    state.settings.skip_intro_library = False  # the off switch: opened shows only
    asyncio.run(worker._list())
    assert worker.library == []


def test_pass_gives_way_to_playback_resumes_after_restart_and_never_reads_twice(state, media_root, monkeypatch,
                                                                                 rests):
    ids = season(state, media_root, [f"Show.S01E0{i}" for i in range(1, 5)])
    reads = []

    async def child(episode, _peers, _stop):
        reads.append(episode.mid)
        if len(reads) == 2:
            subtitle_warm.foreground(state)  # someone presses Play while the second file is read
        return NO_MATCH, False

    monkeypatch.setattr(intro, "_run", child)
    worker = intro.Service(state)
    asyncio.run(worker._list())
    first = ids["Show.S01E01"]
    plan = worker.library[0]
    assert plan == [ids[f"Show.S01E0{i}"] for i in range(1, 5)]
    assert asyncio.run(worker._season(first, intro.LIBRARY_GAP, plan)) is False
    assert reads == [first, ids["Show.S01E02"]]
    assert rests == [intro.LIBRARY_GAP], "a rest after the one finished read only"
    assert intro._candidate(state, first) is None and intro._candidate(state, ids["Show.S01E02"])
    subtitle_warm.queue(state).quiet_until = 0
    rests.clear()
    restarted = intro.Service(state)  # a server restart: listed again, past the answered file
    library_pass(restarted)
    assert reads[2:] == [ids[f"Show.S01E0{i}"] for i in (2, 3, 4)]
    assert rests == [intro.LIBRARY_GAP] * 3, "the answered file was passed by without a rest"
    assert restarted.library == []
    reads.clear()
    rests.clear()
    library_pass(intro.Service(state))
    assert reads == [] and rests == []


def test_an_opened_show_goes_first_and_the_pass_waits_for_it(state, media_root, monkeypatch):
    ids = season(state, media_root, [f"{show}.S01E0{i}" for show in ("Old", "New") for i in range(1, 4)])
    worker = intro.Service(state)
    reads = []

    async def child(episode, _peers, _stop):
        reads.append(episode.mid)
        worker.offer(ids["New.S01E02"])
        return NO_MATCH, False

    monkeypatch.setattr(intro, "_run", child)
    assert asyncio.run(worker._season(ids["Old.S01E01"], 30)) is False, "no 30 s rest with an opened show"
    assert reads == [ids["Old.S01E01"]]

    calls = []
    real_sleep = asyncio.sleep

    async def season_(mid, gap=0.0, _season=None):
        calls.append((mid, gap))
        return True

    async def fast(_delay, result=None):
        await real_sleep(0)
        return result

    monkeypatch.setattr(worker, "_season", season_)
    monkeypatch.setattr(asyncio, "sleep", fast)
    monkeypatch.setattr(intro, "_library", lambda _state: [[1, 3], [2]])
    worker.pending = {ids["New.S01E02"]: None}

    async def run_until_idle():  # wait for the effect, not a wall-clock bet (docs/CI.md "The timing lint")
        task = asyncio.ensure_future(worker.run())
        for _ in range(100_000):
            if len(calls) == 3 and not worker.pending and not worker.library:
                break
            await real_sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run_until_idle())
    assert calls == [(ids["New.S01E02"], 0.0), (1, intro.LIBRARY_GAP), (2, intro.LIBRARY_GAP)]
    assert worker.pending == {} and worker.library == []


def test_an_aged_out_unmatched_file_gets_its_mark_when_the_group_forms_once(state, media_root, monkeypatch):
    ids = season(state, media_root, [f"Show.S01E0{i}" for i in range(1, 7)])
    one, two, three, four, five, six = (ids[f"Show.S01E0{i}"] for i in range(1, 7))
    episode = {mid: intro._candidate(state, mid)[1] for mid in ids.values()}
    monkeypatch.setattr(intro, "MAX_PEERS", 1)
    assert intro._store(state, episode[one], {}, *NO_MATCH) == []
    assert intro._store(state, episode[two], {}, *NO_MATCH) == [], "no group yet"
    assert intro._store(state, episode[three], {}, None, {}) == [], "the worker abstained: no opening audio"
    with state.db.connect() as conn:  # the real aging path dropped the oldest unmatched evidence
        evidence = dict(conn.execute("SELECT media_id, fingerprint FROM media_intro").fetchall())
    assert evidence[one] is None and evidence[two] and evidence[three] == b""
    reads = []

    async def child(item, peers, _stop):
        reads.append(item.mid)
        return [[5, 28, "YWJjZA=="], {"new": [6, 27], **{str(p.mid): [6, 27] for p in peers}}], False

    monkeypatch.setattr(intro, "_run", child)
    monkeypatch.setattr(intro, "_plan", lambda _state, mid: [mid])
    assert intro.marker(state, one) is None
    assert asyncio.run(intro.Service(state)._season(four)) is True
    assert reads == [four, one], "the group formed: the aged-out file had a second look, the abstention did not"
    for mid in (one, two, four):
        assert intro.marker(state, mid) == {"start": 6, "end": 27}
    assert intro.marker(state, three) is None

    assert intro._store(state, episode[five], {}, *NO_MATCH) == []
    before = rows(state)
    assert intro._store(state, episode[six], {}, [5, 28, "YWJjZA=="], {"new": [6, 27]}) == [], "once per season"
    with state.db.connect() as conn:
        assert conn.execute("SELECT fingerprint FROM media_intro WHERE media_id=?", (five,)).fetchone()[0] is None
    after = rows(state)
    assert after[five] == before[five] == episode[five].generation, "aged out after the group formed: kept"
    assert after[three] == before[three] == episode[three].generation


def test_the_pass_stops_short_of_the_cap_and_never_pushes_out_a_watched_season(state, media_root, monkeypatch,
                                                                                rests):
    ids = season(state, media_root, [f"{show}.S01E0{i}" for show in ("Ann", "Bob", "Cid") for i in range(1, 4)])
    watched(state, ids["Cid.S01E01"], 100)
    monkeypatch.setattr(intro, "MAX_ROWS", intro.SEASON_CAP + 6)  # the pass stops at 6 rows
    reads = []

    async def child(item, _peers, _stop):
        reads.append(item.mid)
        return NO_MATCH, False

    monkeypatch.setattr(intro, "_run", child)
    worker = intro.Service(state)
    library_pass(worker)
    assert len(reads) == 6 and set(reads) >= {ids[f"Cid.S01E0{i}"] for i in range(1, 4)}, "the watched season first"
    assert worker.library == []
    kept = rows(state)
    assert len(kept) == 6
    reads.clear()
    library_pass(intro.Service(state))  # a restart: listed again, and the full cache stops it before any read
    assert reads == [] and rows(state) == kept
    left = next(mid for name, mid in ids.items() if mid not in kept)
    assert asyncio.run(intro.Service(state)._season(left)) is True, "an opened show still gets its look"
    assert len(reads) == 3 and len(rows(state)) == 9 and kept.items() <= rows(state).items()


def test_a_failed_file_is_remembered_across_restarts_until_a_week_passes_or_it_changes(state, media_root,
                                                                                      monkeypatch, rests):
    ids = season(state, media_root, [f"Show.S01E0{i}" for i in range(1, 4)])
    bad = ids["Show.S01E02"]
    reads = []

    async def child(item, _peers, _stop):
        reads.append(item.mid)
        return (None, True) if item.mid == bad else (NO_MATCH, False)  # the worker timed out or crashed on this one

    monkeypatch.setattr(intro, "_run", child)
    worker = intro.Service(state)
    library_pass(worker)
    assert sorted(reads) == sorted(ids.values())
    assert bad not in rows(state) and bad in worker.failed, "a first fault: six hours in memory only"
    reads.clear()
    worker.failed.clear()  # six hours later, a later quiet moment
    worker.library = None
    library_pass(worker)
    assert reads == [bad] and rows(state)[bad].startswith(intro.FAILED), "the second fault waits a week"
    assert intro.marker(state, bad) is None
    reads.clear()
    library_pass(intro.Service(state))
    assert reads == [], "a restart does not read it again"
    os.chmod(media_root / "Show.S01E01.mkv", 0o640)  # a permissions sweep is not a new file
    assert intro._candidate(state, ids["Show.S01E01"]) is None
    with state.db.connect() as conn:
        conn.execute("UPDATE media_intro SET created_at=created_at-? WHERE media_id=?", (intro.RETRY_STORED + 1, bad))
    library_pass(intro.Service(state))
    assert reads == [bad], "a week later it gets one more try"
    with state.db.connect() as conn:  # a failure stored for an earlier version of the file
        conn.execute("INSERT OR REPLACE INTO media_intro (media_id,generation,season,fingerprint,created_at) "
                     "VALUES(?,?,?,?,?)", (bad, intro.FAILED + "0" * 64, "s", b"", 2e9))
    assert intro._candidate(state, bad), "a changed file is a new file"


def test_a_drive_that_errors_keeps_the_season_and_one_bad_file_backs_off_alone(state, media_root, monkeypatch,
                                                                               rests):
    season(state, media_root, [f"{show}.S01E0{i}" for show in ("Ann", "Bob") for i in range(1, 4)])
    reads = []
    real = intro._candidate
    broken = {"all": OSError}

    def candidate(state_, mid):
        error = broken.get("all") or broken.get(mid)
        if error:
            raise error("stale handle")
        return real(state_, mid)

    async def child(item, _peers, _stop):
        reads.append(item.mid)
        return NO_MATCH, False

    monkeypatch.setattr(intro, "_candidate", candidate)
    monkeypatch.setattr(intro, "_run", child)
    worker = intro.Service(state)
    asyncio.run(worker._list())
    first, second = worker.library
    assert asyncio.run(worker._season(first[0], intro.LIBRARY_GAP, first)) is False, "kept, not done"
    assert worker.library == [second, first], "and moved to the back of the pass"
    assert reads == [] and rests == [] and worker.failed == {}

    broken.clear()
    broken[second[1]] = OSError  # the drive is back; one file still errors
    broken[first[2]] = ValueError  # an unsafe path
    assert asyncio.run(worker._season(second[0], intro.LIBRARY_GAP, second)) is True
    assert reads == [second[0], second[2]] and set(worker.failed) == {second[1]}
    assert asyncio.run(worker._season(first[0], intro.LIBRARY_GAP, first)) is True
    assert reads[2:] == first[:2] and set(worker.failed) == {second[1], first[2]}
    assert rests == [intro.LIBRARY_GAP] * 4, "a rest after each read, none after an error"


def test_an_error_inside_one_files_analysis_does_not_end_its_season(state, media_root, monkeypatch, rests):
    ids = season(state, media_root, [f"Show.S01E0{i}" for i in range(1, 4)])
    bad = ids["Show.S01E02"]
    real = intro._peers

    def peers(state_, item):
        if item.mid == bad:
            raise ValueError("unsafe path")
        return real(state_, item)

    monkeypatch.setattr(intro, "_peers", peers)
    monkeypatch.setattr(intro, "_run", lambda *_: asyncio.sleep(0, (NO_MATCH, False)))
    worker = intro.Service(state)
    library_pass(worker)
    assert set(worker.failed) == {bad} and len(rows(state)) == 2 and worker.library == []


def test_a_failure_burst_stores_nothing_and_never_stops_the_pass(state, media_root, monkeypatch, rests):
    """ffmpeg gone after an image change, or an OOM-killed worker: every file fails. From ``FAULT_BURST`` files in
    a row on nothing is stored, so the healed server reads them all again at a later quiet moment."""
    ids = season(state, media_root, [f"Show.S01E0{i}" for i in range(1, 7)])
    reads = []

    async def child(item, _peers, _stop):
        reads.append(item.mid)
        return None, True

    monkeypatch.setattr(intro, "_run", child)
    worker = intro.Service(state)
    for _ in range(3):  # three quiet moments, six hours apart
        worker.failed.clear()
        worker.library = None
        library_pass(worker)
    assert not rows(state) and len(reads) == 18
    monkeypatch.setattr(intro, "_run", lambda *_: asyncio.sleep(0, (NO_MATCH, False)))
    worker.failed.clear()
    worker.library = None
    library_pass(worker)
    assert set(rows(state)) == set(ids.values()), "the pass ran on and answered every file once the server healed"


def test_failed_rows_past_their_week_never_hold_the_pass(state, media_root, monkeypatch, rests):
    ids = season(state, media_root, [f"Show.S01E0{i}" for i in range(1, 5)])
    monkeypatch.setattr(intro, "MAX_ROWS", intro.SEASON_CAP + 3)  # headroom for three rows
    with state.db.connect() as conn:  # three old failures would leave no headroom
        for mid in list(ids.values())[:3]:
            conn.execute("INSERT INTO media_intro (media_id,generation,season,fingerprint,created_at) "
                         "VALUES(?,?,?,?,?)", (mid, intro.FAILED + "0" * 64, "s", b"", 1.0))
    monkeypatch.setattr(intro, "_run", lambda *_: asyncio.sleep(0, (NO_MATCH, False)))
    library_pass(intro.Service(state))
    kept = rows(state)
    assert len(kept) == 3 and not any(g.startswith(intro.FAILED) for g in kept.values())
