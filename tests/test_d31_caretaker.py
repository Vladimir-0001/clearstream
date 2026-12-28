"""Day 31, the Library caretaker (docs/LIBRARY-CARETAKER.md). The owner: "we don't want files that are gonna skip and
jump … learn normal use case and adjust to when normal downtime window is expected and auto dedupe prefers full files
at higher quality and preferd cs default language … easly customized in settings but not necessary for simple use"."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import caretaker, health, releases, transcode
from app.db import Database
from tests.test_accounts import create, member

HOUR = 3600


@pytest.fixture(autouse=True)
def balanced() -> Any:
    yield
    releases.prefer("balanced", None)


@pytest.fixture(autouse=True)
def ungated(monkeypatch: pytest.MonkeyPatch) -> None:
    """The passes' own tests act at once; the look-first tests (round 6) gate their Caretaker (``keeper.gated``)."""
    monkeypatch.setattr(caretaker.Caretaker, "gated", False, raising=False)


class Indexer:
    running = False

    def __init__(self, db: Database, root: Path) -> None:
        self.db, self.root = db, root
        self.indexed: list[Path] = []

    def index_file(self, root_index: int, path: Path) -> bool:
        self.indexed.append(path)
        st = path.stat()
        with self.db.connect() as conn:
            conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                         "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(root_index, rel_path) DO UPDATE SET size=excluded.size, "
                         "mtime=excluded.mtime", (root_index, path.relative_to(self.root).as_posix(), path.stem,
                                                   "video", "video/x-matroska", st.st_size, st.st_mtime, time.time()))
        return True


class Qbit:
    """qBittorrent as the caretaker sees it (its paths are under /downloads, the root's). Two ways to move:

    - instant (the default): ``set_location`` moves the file at once;
    - **measured** (``stall = True``; round 5: the desk's ``MeasuredQbit``, matching qBittorrent 5.1.0 as measured on
      the Jetson, docs/LIBRARY-CARETAKER.md "Round 4"): a move is a job that runs until ``finish``. Meanwhile:
      - the download says ``state: "moving"`` with the OLD ``save_path``/``content_path`` (measured);
      - one disk (``same_disk``, the default: production's) shows nothing at the destination until the move lands
        (measured: a rename); across disks (``same_disk = False``) the new file grows beside the whole old one, and the
        old one goes at the end (measured);
      - a delete with files removes the download from the list at once, the move runs on, and its file is then LEFT at
        the destination, not deleted (measured);
      - ASSUMED, not measured: a delete WITHOUT files mid-move behaves the same; a second ``set_location`` while a move
        runs is ignored (one job per hash); a failed move or a qBittorrent restart mid-move (``fail``) leaves the file
        whole at its old place, drops the partial copy and ends ``moving``.
    """

    def __init__(self, root: Path, torrents: list[dict[str, Any]] | None = None) -> None:
        self.root, self.listed = root, torrents or []
        self.deleted: list[tuple[list[str], bool]] = []
        self.moved: list[tuple[str, str]] = []
        self.gate: asyncio.Event | None = None  # round 3: a move waits for it (an interleaving)
        self.asked: asyncio.Event | None = None  # ... and says it was asked
        self.stall = False  # the measured mode (above)
        self.same_disk = True  # production's case (the hold folder is under /downloads); False for another disk
        self.pending: list[tuple[dict[str, Any], str]] = []  # (download, destination), listed or not
        self.down = False  # round 4: qBittorrent can't be asked

    def _local(self, qbit_path: str) -> Path:
        return self.root / qbit_path.removeprefix("/downloads").lstrip("/")

    def _target(self, t: dict[str, Any], location: str) -> Path:
        return self._local(f"{location.rstrip('/')}/{t['name']}")

    async def torrents(self, category: str | None = None) -> list[dict[str, Any]]:
        if self.down:
            raise ConnectionError("qBittorrent can't be reached")
        return [dict(t) for t in self.listed]

    def finish(self) -> None:
        """The moves under way end: the file is at its destination (a partial copy becomes the whole file), the old
        one goes, and a download still listed reports its new place."""
        for t, location in self.pending:
            target = self._target(t, location)
            target.unlink(missing_ok=True)
            self._local(t["content_path"]).rename(target)
            t.update(content_path=f"{location.rstrip('/')}/{t['name']}", save_path=location, state="stalledUP")
        self.pending.clear()

    def fail(self) -> None:
        """ASSUMED: a move that fails, or a qBittorrent restart mid-move: the file stays whole where it was."""
        for t, location in self.pending:
            if not self.same_disk:
                self._target(t, location).unlink(missing_ok=True)
            t["state"] = "stalledUP"
        self.pending.clear()

    async def set_location(self, hashes: list[str], location: str) -> None:
        if self.asked is not None:
            self.asked.set()
        if self.gate is not None:
            await self.gate.wait()
        for t in self.listed:
            if t["hash"] not in hashes:
                continue
            if self.stall:
                if any(job is t for job, _ in self.pending):
                    continue  # ASSUMED: one job per download
                self.moved.append((t["hash"], location))
                t["state"] = "moving"
                self._local(location).mkdir(parents=True, exist_ok=True)
                if not self.same_disk:
                    self._target(t, location).write_bytes(b"part")  # still copying
                self.pending.append((t, location))
                continue
            self.moved.append((t["hash"], location))
            self._local(location).mkdir(parents=True, exist_ok=True)
            self._local(t["content_path"]).rename(self._target(t, location))
            t.update(content_path=f"{location.rstrip('/')}/{t['name']}", save_path=location)

    async def delete(self, hashes: list[str], *, delete_files: bool) -> None:
        self.deleted.append((hashes, delete_files))
        for t in [t for t in self.listed if t["hash"] in hashes]:
            self.listed.remove(t)
            if any(job is t for job, _ in self.pending):
                continue  # measured: the move runs on and its file stays at the destination (finish)
            if delete_files:
                self._local(t["content_path"]).unlink()


def make_state(tmp_path: Path, torrents: list[dict[str, Any]] | None = None) -> Any:
    root = tmp_path / "downloads"
    root.mkdir(parents=True, exist_ok=True)
    db = Database(tmp_path / "data" / "x.sqlite")
    db.initialize()
    settings = SimpleNamespace(media_roots=[root], qbit_save_path="/downloads", household_language="en",
                               admin_username="admin")
    return SimpleNamespace(db=db, settings=settings, indexer=Indexer(db, root), qbit=Qbit(root, torrents), root=root)


def add_file(state: Any, rel: str, size: int, *, status: str = "ok", issues: list[dict[str, Any]] | None = None,
             duration: float = 6000.0, subtitles: list[str] | None = None) -> dict[str, Any]:
    path = state.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    st = path.stat()
    with state.db.connect() as conn:
        media_id = conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                                "VALUES(0,?,?,?,?,?,?,?)", (rel, path.stem, "video", "video/x-matroska", st.st_size,
                                                            st.st_mtime, time.time())).lastrowid
    result = {"status": status, "issues": issues or [], "checked_at": time.time(), "version": health.VERSION,
              "duration": duration, "subtitles": {"languages": subtitles or []}}
    health.store(state.db, int(media_id), rel, st.st_size, st.st_mtime, result)
    return {"id": int(media_id), "path": path, "rel": rel}


def probes(monkeypatch: pytest.MonkeyPatch, facts: dict[str, dict[str, Any]]) -> list[str]:
    """``caretaker.probe_copy`` answers from ``facts`` by file name (tier, audio); returns the names it read."""
    read: list[str] = []

    def probe(path: Path) -> dict[str, Any]:
        read.append(path.name)
        return facts[path.name]

    monkeypatch.setattr(caretaker, "probe_copy", probe)
    monkeypatch.setattr(caretaker, "PAUSE_SECONDS", 0)
    return read


def looked(state: Any) -> None:
    """The first quiet night's look (round 5) already happened."""
    state.db.set_setting(caretaker.PREVIEW_KEY, json.dumps({"started": 0, "swept": True, "until": 0, "copies": [],
                                                           "fixes": []}))


def media_ids(state: Any) -> set[int]:
    with state.db.connect() as conn:
        return {int(r[0]) for r in conn.execute("SELECT id FROM media")}


# The passes ask the quiet hours before each file (round 2, S4): a window around now.
CFG = caretaker.DEFAULTS | {"quiet": {"start": (int(time.time() // HOUR) - 1) % 24, "hours": 3}}


# ----- quiet hours


def test_quiet_hours_learn_the_households_low_use_window(tmp_path: Path) -> None:
    """Nine days where someone is present every hour but 09:00-13:00 UTC: those four hours are learned. Before a
    week is known the default stands (03:00 local)."""
    state = make_state(tmp_path)
    start = 1_800_000_000 // 86400 * 86400
    for hour in range(9 * 24):
        now = start + hour * HOUR + 60
        caretaker.note(state.db, present=not 9 <= hour % 24 < 13, now=now)
        if hour == 5 * 24:
            q = caretaker.quiet(state.db, caretaker.DEFAULTS)
            assert q["learned"] is False and q["start"] == caretaker.DEFAULT_START  # 03:00 UTC: no offset given
            cfg = caretaker.save(state.db, "en", {"utc_offset": -300})  # the administrator's browser, in New York
            assert caretaker.quiet(state.db, cfg)["start"] == 8  # 03:00 there
    caretaker.note(state.db, present=False, now=start + 9 * 24 * HOUR + 120)
    q = caretaker.quiet(state.db, caretaker.DEFAULTS)
    assert q | {"days": 0} == {"start": 9, "hours": 4, "learned": True, "override": False, "days": 0}
    assert caretaker.in_window(9, 4, start + 12 * HOUR) and not caretaker.in_window(9, 4, start + 13 * HOUR)
    # The administrator's own hours win.
    cfg = caretaker.save(state.db, "en", {"quiet": {"start": 22, "hours": 6}})
    assert caretaker.quiet(state.db, cfg) | {"days": 0} == {"start": 22, "hours": 6, "learned": False,
                                                            "override": True, "days": 0}
    assert caretaker.in_window(22, 6, start + 3 * HOUR)


def test_quiet_hours_seed_from_history_counts_hours_not_events(tmp_path: Path) -> None:
    """The first start reads the times players started or saved (never who or what): a binge's hundred saves in one
    hour is one hour present."""
    state = make_state(tmp_path)
    now = 1_800_000_000.0
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media(id, root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES(1, 0, 'f.mkv', 'f', 'video', 'video/x-matroska', 1, 0, 0)")
        for day in range(10):
            base = now - (day + 1) * 86400
            conn.execute("INSERT INTO player_starts(username, device, at) VALUES('a', 'd', ?)", (base,))
            for i in range(100):
                conn.execute("INSERT OR REPLACE INTO user_playback(username, media_id, position, duration, updated_at) "
                             "VALUES('a', 1, ?, 100, ?)", (i, base + i))
    assert caretaker.seed(state.db, now) is True
    stored = json.loads(state.db.get_setting(caretaker.QUIET_KEY))
    assert stored["active"][int(now // HOUR) % 24] >= 1 and max(stored["active"]) <= 10
    assert caretaker.seed(state.db, now) is False  # once


def test_quiet_hours_are_the_same_whoever_was_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Privacy A/B (rule 9; SECURITY.md "Day 31"): member A's evening or member B's, the stored quiet hours are the
    same bytes, name no account, and the caretaker does the same work afterwards (its caps shrunk to 1)."""
    monkeypatch.setattr(caretaker, "ACTIONS_PER_TICK", 1)
    stored, work = [], []
    for who in ("a", "b"):
        state = make_state(tmp_path / who)
        now = time.time() - 2 * 86400
        with state.db.connect() as conn:
            conn.execute("INSERT INTO player_starts(username, device, at) VALUES(?, 'Safari on iPhone', ?)",
                         (who, now - 3 * HOUR))
            conn.execute("INSERT INTO account_activity(username, last_seen_at) VALUES(?, ?)", (who, now - 60))
        caretaker.seed(state.db, now - HOUR)
        caretaker.note(state.db, caretaker._seen_lately(state.db, now), now)
        stored.append(state.db.get_setting(caretaker.QUIET_KEY))
        add_file(state, "Film.2001.1080p.mkv", 2000)
        add_file(state, "Film.2001.720p.mkv", 1000)
        read = probes(monkeypatch, {"Film.2001.1080p.mkv": {"tier": 1080, "audio": ["en"]},
                                    "Film.2001.720p.mkv": {"tier": 720, "audio": ["en"]}})
        done = asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG, limit=1))
        work.append((done, len(read), len(state.qbit.deleted)))
    assert stored[0] == stored[1]
    assert work[0] == work[1] == (1, 2, 0)


def test_members_get_403_and_the_administrator_sees_the_card(authed: TestClient) -> None:
    create(authed, "a")
    a = member(authed, "a")
    assert a.get("/api/caretaker").status_code == 403
    assert a.put("/api/caretaker", json={"enabled": False}).status_code == 403
    assert a.post("/api/caretaker/undo/1").status_code == 403
    card = authed.get("/api/caretaker").json()
    assert card["settings"] == caretaker.DEFAULTS and card["lately"] == [] and card["freed_bytes"] == 0
    assert card["quiet"]["hours"] == 4 and card["quiet"]["learned"] is False
    changed = authed.put("/api/caretaker", json={"keep_days": 30, "prefer": "seeders",
                                                 "order": ["quality", "complete", "language", "picture", "smaller"]}).json()
    assert changed["settings"]["keep_days"] == 30 and releases.preferences["prefer"] == "seeders"
    assert authed.put("/api/caretaker", json={"keep_days": 0}).status_code == 422
    assert authed.put("/api/caretaker", json={"order": ["complete"]}).status_code == 422
    assert authed.put("/api/caretaker", json={"prefer": "fastest"}).status_code == 422
    assert authed.put("/api/caretaker", json={"quiet": {"start": 1, "hours": 3}}).json()["quiet"]["override"]
    assert authed.put("/api/caretaker", json={"quiet": None}).json()["quiet"]["override"] is False
    assert authed.post("/api/caretaker/undo/99").status_code == 404


# ----- what to do with a file that skips or jumps


def issue(code: str, severity: str = "bad") -> dict[str, Any]:
    return {"code": code, "severity": severity, "message": code}


@pytest.mark.parametrize(("result", "spots", "remuxed", "suffix", "times", "plan"), [
    ({"status": "ok", "issues": []}, 0, False, ".mkv", False, None),
    ({"status": "unreadable", "issues": [issue("unreadable")]}, 0, False, ".mkv", False, "replace"),
    ({"status": "bad", "issues": [issue("truncated")]}, 0, False, ".mkv", False, "replace"),
    ({"status": "bad", "issues": [issue("too_small")]}, 0, False, ".mp4", False, "replace"),
    ({"status": "bad", "issues": [issue("audio_gap")]}, 0, False, ".mkv", False, "replace"),
    ({"status": "bad", "issues": [issue("decode_errors")]}, 0, False, ".mkv", False, "replace"),
    # the data is there, the players skip: a remux
    ({"status": "warning", "issues": [issue("decode_errors", "warning")]}, 0, False, ".mkv", False, "remux"),
    ({"status": "ok", "issues": []}, 2, False, ".mp4", False, "remux"),
    ({"status": "ok", "issues": []}, 0, False, ".mkv", True, "remux"),
    # remuxed already, or a container FFmpeg can't remux here: another copy
    ({"status": "ok", "issues": []}, 2, True, ".mkv", False, "replace"),
    ({"status": "warning", "issues": [issue("decode_errors", "warning")]}, 0, False, ".avi", False, "replace"),
    # warnings that don't make a film skip: nothing
    ({"status": "warning", "issues": [issue("audio_ends", "warning")]}, 0, False, ".mkv", False, None),
    ({"status": "warning", "issues": [issue("audio_gap", "warning")]}, 0, False, ".mkv", False, None),
    ({"status": "warning", "issues": [issue("no_audio", "warning")]}, 0, False, ".mkv", False, None),
])
def test_each_repair_decision(result: dict[str, Any], spots: int, remuxed: bool, suffix: str, times: bool,
                              plan: str | None) -> None:
    assert caretaker.repair_plan(result, spots, remuxed, suffix, times) == plan


def test_broken_timestamps_are_backwards_decode_times_not_matroskas_first_packets() -> None:
    # FFmpeg 4.4's lines, then 5.1's (a trailing comma and blank lines)
    assert caretaker.broken_times(["N/A", "N/A", "8023", "8063", "8103"]) is False
    assert caretaker.broken_times(["N/A,", "", "126000,", "", "129600,", ""]) is False
    assert caretaker.broken_times(["10", "20", "5", "30"]) is True
    assert caretaker.broken_times(["10,", "", "20,", "", "5,"]) is True
    assert caretaker.broken_times(["10", *["N/A"] * 4, "50"]) is True
    assert caretaker.broken_times(["10", *["N/A"] * 3, "50"]) is False


# ----- duplicates


def copy(media_id: int, *, complete: bool = True, tier: int = 1080, audio: tuple[str, ...] = ("en",),
         subtitles: tuple[str, ...] = (), size: int = 1000) -> dict[str, Any]:
    return {"media_id": media_id, "complete": complete, "tier": tier, "audio": list(audio),
            "subtitles": list(subtitles), "size": size}


def test_dedupe_keep_order_complete_then_quality_then_language_then_smaller() -> None:
    ids = lambda copies, **kw: [c["media_id"] for c in caretaker.rank(copies, **kw)]  # noqa: E731
    # complete beats a better picture
    assert ids([copy(1, complete=False, tier=2160), copy(2, tier=720)]) == [2, 1]
    # then the higher resolution, though bigger
    assert ids([copy(1, tier=720, size=500), copy(2, tier=1080, size=4000)]) == [2, 1]
    # then the household's language, as audio or full subtitles
    assert ids([copy(1, audio=("fr",), size=500), copy(2, audio=("fr",), subtitles=("en",), size=900)]) == [2, 1]
    assert ids([copy(1, audio=("fr",)), copy(2, audio=("es",))], wanted=("es",)) == [2, 1]
    # day 31 (the lead): then more picture data per minute
    assert ids([copy(1, size=3000), copy(2, size=1200)]) == [1, 2]
    # then the smaller file, when nothing else tells them apart
    assert ids([copy(1, size=1200) | {"duration": 1200.0}, copy(2, size=600) | {"duration": 600.0}]) == [2, 1]
    # the administrator's own order: smaller first
    assert ids([copy(1, tier=720, size=500), copy(2, tier=1080, size=4000)],
               order=("smaller", "complete", "quality", "language")) == [1, 2]
    # never the order given
    assert ids([copy(2), copy(1)]) == ids([copy(1), copy(2)]) == [1, 2]


def test_production_s_brannock_keeps_the_better_1080p_copy_unless_someone_speaks_portuguese() -> None:
    """Day 31, production's first look: Brannock S1 E8 in 1080p twice, a 3.5 GB copy (English, English subtitles) and a
    1.17 GB one (English and Portuguese, Portuguese subtitles). The household (6 accounts) is English-only, so language
    is a tie and the owner's "full files at higher quality" keeps the bigger picture. A Portuguese speaker in the house
    makes the second copy serve everyone. The words say what decided. Fail-before: the 1.17 GB copy was kept "in your
    language" for an English-only house (the smaller file decided; the words compared every language)."""
    kogi = {"media_id": 1, "complete": True, "tier": 1080, "audio": ["en"], "subtitles": ["en", "pt", "es"],
            "size": 3_487_000_000, "duration": 3200.0}
    dual = {"media_id": 2, "complete": True, "tier": 1080, "audio": ["en", "pt"], "subtitles": ["pt"],
            "size": 1_169_000_000, "duration": 3190.0}
    best, loser = caretaker.rank([dual, kogi], wanted={"en"})
    assert best["media_id"] == 1
    assert caretaker._why(best, loser, caretaker.ORDER, {"en"}) == "kept the copy with more picture"
    best, loser = caretaker.rank([kogi, dual], wanted={"en", "pt"})  # Portuguese subtitles count too: still a tie
    assert best["media_id"] == 1
    nopt = kogi | {"subtitles": ["en"]}  # without Portuguese subtitles, the second copy serves the house better
    best, loser = caretaker.rank([nopt, dual], wanted={"en", "pt"})
    assert best["media_id"] == 2 and caretaker._why(best, loser, caretaker.ORDER, {"en", "pt"}) == \
        "kept the copy in your language"


def test_production_s_larkspur_e3_keeps_the_copy_with_more_picture_not_the_one_with_more_subtitles() -> None:
    """Larkspur S1 E3: a 628 MB x265 copy (English audio and subtitles) and the pack's 355 MB one (English audio and 25
    subtitle languages). English-only: the language test is a tie, so more picture wins. Fail-before: the pack's copy
    was kept "in your language" (the smaller file decided)."""
    qman = {"media_id": 1, "complete": True, "tier": 1080, "audio": ["en"], "subtitles": ["en"],
            "size": 628_000_000, "duration": 1800.0}
    pack = {"media_id": 2, "complete": True, "tier": 1080, "audio": ["en"],
            "subtitles": ["en", "pt", "de", "fr", "es"], "size": 355_000_000, "duration": 1795.0}
    best, loser = caretaker.rank([pack, qman], wanted={"en"})
    assert best["media_id"] == 1
    assert caretaker._why(best, loser, caretaker.ORDER, {"en"}) == "kept the copy with more picture"


def test_copies_are_the_same_film_or_episode_by_name_year_and_episodes() -> None:
    key = caretaker.copy_key
    assert key("Films/Arrival.2016.1080p.BluRay.x264.mkv", "video") == key("Arrival (2016) [720p].mp4", "video")
    assert key("Arrival.2016.1080p.mkv", "video") != key("Arrival.1996.1080p.mkv", "video")
    assert key("Arrival.1080p.mkv", "video") is None  # no year: not sure enough
    assert key("Show/Season 1/Show.S01E02.720p.mkv", "video") == key("Show.S01E02.1080p.WEB.mkv", "video")
    assert key("Show.S01E02.mkv", "video") != key("Show.S01E02E03.mkv", "video")
    assert key("Show.S01E02.mkv", "video") != key("Show.S02E02.mkv", "video")
    assert caretaker.same_cut([6000, 5900], series=False) and not caretaker.same_cut([6000, 7200], series=False)
    assert caretaker.same_cut([2600, 2300], series=True)


ARRIVAL = {"Arrival.2016.1080p.mkv": {"tier": 1080, "audio": ["en"]}, "Arrival.2016.720p.mkv": {"tier": 720, "audio": ["en"]},
           "Arrival (2016) 720p.mkv": {"tier": 720, "audio": ["en"]}}


def held_files(state: Any) -> list[str]:
    return sorted(p.name for p in (state.root / caretaker.HOLD_FOLDER).rglob("*.mkv"))


def test_dedupe_sets_the_lesser_copy_aside_and_undo_restores_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                ) -> None:
    """The 720p copy goes to the holding folder with Undo; its row goes and its finished marks move to the copy kept;
    Undo puts the file back in the library. (Bugfinder #87: a copy someone is partway through stays instead,
    test_d87_another_copy.)"""
    state = make_state(tmp_path)
    big = add_file(state, "Films/Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival (2016) 720p.mkv", 1000)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('a', ?, 5800, 6000, ?)", (small["id"], time.time() - 2 * 86400))
        # b has both: the newer resume point wins (the desk's nit), whichever copy it was on
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('b', ?, 50, 6000, ?)", (big["id"], time.time() - 3 * 86400))
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('b', ?, 5900, 6000, ?)", (small["id"], time.time() - 2 * 86400))
    probes(monkeypatch, ARRIVAL)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert big["path"].is_file() and not small["path"].exists()
    assert held_files(state) == ["Arrival (2016) 720p.mkv"]
    assert media_ids(state) == {big["id"]}
    with state.db.connect() as conn:
        rows = sorted(tuple(r) for r in conn.execute("SELECT username, media_id, position FROM user_playback"))
    assert rows == [("a", big["id"], 5800), ("b", big["id"], 5900)]
    done, freed = caretaker.lately(state.db)
    assert freed == 0 and done[0]["undo"] and done[0]["detail"] == "kept the 1080p copy"  # freed: once purged
    assert done[0]["said"] == "Set an extra copy aside · kept the 1080p copy · 0.0 GB"
    assert done[0]["label"] == "Arrival (2016)"
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0  # nothing more
    asyncio.run(caretaker.undo(state, done[0]["id"]))
    assert small["path"].is_file() and state.indexer.indexed == [small["path"]] and held_files(state) == []
    with pytest.raises(caretaker.UndoError):
        asyncio.run(caretaker.undo(state, done[0]["id"]))


def checked_again(state: Any, rel: str, size: int) -> dict[str, Any]:
    """The copy Undo put back, as Library health would check it (Indexer.index_file gave it a fresh row)."""
    with state.db.connect() as conn:
        conn.execute("DELETE FROM media WHERE rel_path = ?", (rel,))
    return add_file(state, rel, size)


def test_undo_sticks_through_later_nights_until_tidy_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B1 (the desk): Undo, then two nights with the copy checked again: nothing moves. "Tidy again" lets the caretaker
    look again; the next night sets it aside, and after keep_days the purge deletes it."""
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    monkeypatch.setattr(caretaker, "timestamps", lambda path, duration: False)
    keeper = caretaker.Caretaker(state)
    assert asyncio.run(keeper.dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    asyncio.run(caretaker.undo(state, action))
    small = checked_again(state, small["rel"], 1000)
    for _night in range(2):
        assert asyncio.run(keeper.fix_pass(CFG)) == 0
        assert asyncio.run(keeper.dedupe_pass(CFG)) == 0
    assert small["path"].is_file() and held_files(state) == []
    card = caretaker.lately(state.db)[0][0]
    assert card["state"] == "restored" and card["again"] and not card["undo"]
    caretaker.tidy_again(state.db, action)
    assert asyncio.run(keeper.dedupe_pass(CFG)) == 1 and not small["path"].exists()
    assert asyncio.run(caretaker.purge(state, 14, time.time() + 13 * 86400)) == 0
    assert asyncio.run(caretaker.purge(state, 14, time.time() + 15 * 86400)) == 1
    assert held_files(state) == [] and caretaker.lately(state.db)[0][0]["state"] == "purged"
    assert caretaker.lately(state.db)[1] == 1000  # freed, now that it is deleted


def test_a_remux_undo_sticks_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B1 for a remux: after its Undo the skipping file is neither remuxed again nor replaced."""
    state = make_state(tmp_path)
    row = add_file(state, "Arrival.2016.1080p.mkv", 3000, status="warning", issues=[issue("decode_errors", "warning")])
    with state.db.connect() as conn:
        conn.execute("INSERT INTO caretaker_actions(kind, state, root_index, rel_path, size, label, at) "
                     "VALUES('remux', 'restored', 0, ?, 3000, 'Arrival (2016)', ?)", (row["rel"], time.time()))
    called: list[str] = []
    monkeypatch.setattr(caretaker.Caretaker, "remux", lambda *a: called.append("remux"))
    monkeypatch.setattr(caretaker.Caretaker, "replace", lambda *a: called.append("replace"))
    monkeypatch.setattr(caretaker, "timestamps", lambda path, duration: False)
    for _night in range(2):
        assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 0
    assert called == []


def test_the_same_file_twice_is_never_set_aside(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B2 (the desk): nested roots (one file, two rows: a bind-mount-style duplicate path) and a hard link: the only
    copy stays, and the card claims nothing."""
    state = make_state(tmp_path)
    one = add_file(state, "Films/Arrival.2016.1080p.mkv", 3000)
    state.settings.media_roots.append(state.root / "Films")  # media_roots=[downloads, downloads/Films]
    st = one["path"].stat()
    with state.db.connect() as conn:
        twin = conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                            "VALUES(1, 'Arrival.2016.1080p.mkv', 'x', 'video', 'video/x-matroska', ?, ?, 0)",
                            (st.st_size, st.st_mtime)).lastrowid
    health.store(state.db, int(twin), "Arrival.2016.1080p.mkv", st.st_size, st.st_mtime,
                 {"status": "ok", "issues": [], "checked_at": time.time(), "version": health.VERSION,
                  "duration": 6000.0})
    probes(monkeypatch, ARRIVAL)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert one["path"].is_file() and held_files(state) == [] and caretaker.lately(state.db)[0] == []
    # a hard link: two names, one file
    link = state.root / "Arrival.2016.720p.mkv"
    os.link(one["path"], link)
    with state.db.connect() as conn:
        conn.execute("DELETE FROM media WHERE root_index = 1")
        linked = conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                              "VALUES(0, ?, 'x', 'video', 'video/x-matroska', ?, ?, 0)",
                              (link.name, st.st_size, st.st_mtime)).lastrowid
    health.store(state.db, int(linked), link.name, st.st_size, st.st_mtime,
                 {"status": "ok", "issues": [], "checked_at": time.time(), "version": health.VERSION,
                  "duration": 6000.0})
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert link.is_file() and one["path"].is_file() and caretaker.lately(state.db)[0] == []


def test_a_file_changed_on_disk_since_its_check_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S5: the database says checked; the file on disk was replaced since (another size): nothing moves."""
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    small["path"].write_bytes(b"y" * 1500)
    probes(monkeypatch, ARRIVAL)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0 and small["path"].is_file()


def download(name: str, progress: float = 1.0, **extra: Any) -> dict[str, Any]:
    return {"hash": hashlib.sha1(name.encode()).hexdigest(), "name": name, "content_path": f"/downloads/{name}",  # noqa: S324
            "save_path": "/downloads", "progress": progress, **extra}


def test_dedupe_keeps_copies_in_unfinished_downloads_and_moves_finished_ones_through_qbittorrent(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy in a download still running stays. One a finished download lists alone is moved by qBittorrent
    (set_location: it can write where the app can't), the download kept, never removed or deleted; Undo moves it
    back; the purge deletes that download with its files only while its file is the held one."""
    running = download("Arrival.2016.720p.mkv", 0.5)
    state = make_state(tmp_path, [running])
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)  # production: /downloads read-only in the app
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0 and small["path"].is_file()
    running["progress"] = 1.0
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    assert state.qbit.moved == [(running["hash"], f"/downloads/.clearstream-removed/{action}")]
    assert state.qbit.deleted == [] and not small["path"].exists() and held_files(state) == [small["path"].name]
    asyncio.run(caretaker.undo(state, action))
    assert small["path"].is_file() and state.qbit.moved[-1] == (running["hash"], "/downloads")
    caretaker.tidy_again(state.db, action)
    checked_again(state, small["rel"], 1000)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    later = time.time() + 15 * 86400
    held_at = running["content_path"]
    running["content_path"] = "/downloads/Other/Arrival.2016.720p.mkv"  # its download moved the file elsewhere
    assert asyncio.run(caretaker.purge(state, 14, later)) == 0 and state.qbit.deleted == []
    running["content_path"], state.qbit.down = held_at, True
    assert asyncio.run(caretaker.purge(state, 14, later)) == 0  # qBittorrent can't be asked: later
    state.qbit.down = False
    assert asyncio.run(caretaker.purge(state, 14, later)) == 1
    assert state.qbit.deleted == [([running["hash"]], True)]


def test_a_season_pack_stays_in_downloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S6: one duplicate episode never removes or moves a whole season pack; slice 1 leaves packs alone."""
    pack = dict(download("Show.S01.720p"), content_path="/downloads/Show.S01.720p")
    state = make_state(tmp_path, [pack])
    add_file(state, "Show.S01E02.1080p.mkv", 3000)
    small = add_file(state, "Show.S01.720p/Show.S01E02.720p.mkv", 1000)
    probes(monkeypatch, {"Show.S01E02.1080p.mkv": {"tier": 1080, "audio": ["en"]},
                         "Show.S01E02.720p.mkv": {"tier": 720, "audio": ["en"]}})
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert small["path"].is_file() and state.qbit.moved == [] and state.qbit.deleted == []


def test_a_copy_that_cant_be_set_aside_is_said_once_and_the_pass_goes_on(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """S2: a read-only root with a file no download lists: one "can't set aside here" row however many nights, no
    change in qBittorrent, and the next group is still tidied; a rename that fails (EXDEV) never stops the pass."""
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    stuck = add_file(state, "Arrival.2016.720p.mkv", 1000)
    add_file(state, "Kilnfire.1995.1080p.mkv", 3000)
    heat = add_file(state, "Kilnfire.1995.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL | {"Kilnfire.1995.1080p.mkv": {"tier": 1080, "audio": ["en"]},
                                   "Kilnfire.1995.720p.mkv": {"tier": 720, "audio": ["en"]}})
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    for _night in range(3):
        assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    with state.db.connect() as conn:
        assert [tuple(r) for r in conn.execute("SELECT state, rel_path FROM caretaker_actions")] == [
            ("skipped", stuck["rel"]), ("skipped", heat["rel"])]
    assert caretaker.lately(state.db)[0] == [] and state.qbit.moved == state.qbit.deleted == []
    monkeypatch.setattr(caretaker, "_writable", lambda root: True)
    real = caretaker._rename

    def cross_device(src: Path, dst: Path) -> None:
        if "Arrival" in src.name:
            raise OSError(18, "Invalid cross-device link")
        real(src, dst)

    monkeypatch.setattr(caretaker, "_rename", cross_device)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1  # Arrival failed, Kilnfire still tidied
    assert stuck["path"].is_file() and not heat["path"].exists()


def test_dedupe_never_touches_a_playing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy someone watches now (an HLS session) or watched in the last 6 hours stays where it is."""
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('a', ?, 10, 6000, ?)", (small["id"], time.time() - 3 * HOUR))
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert small["path"].is_file()
    with state.db.connect() as conn:
        conn.execute("UPDATE user_playback SET updated_at = ?", (time.time() - 7 * HOUR,))
    monkeypatch.setitem(transcode._hls, "s1", SimpleNamespace(media_id=small["id"], last_access=time.monotonic()))
    assert caretaker.playing(state, small["id"])
    assert caretaker.kept_because(state, {"id": small["id"], "root_index": 0, "rel_path": small["rel"]}, []) == "playing"
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert small["path"].is_file()


def test_dedupe_waits_for_a_whole_copy_and_for_every_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard: no complete copy, a copy not checked yet, or another cut (20 min longer): nothing moves."""
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000, status="bad", issues=[issue("truncated")])
    add_file(state, "Arrival.2016.720p.mkv", 1000, status="bad", issues=[issue("audio_gap")])
    add_file(state, "Kilnfire.1995.1080p.mkv", 3000, duration=10200)
    add_file(state, "Kilnfire.1995.Extended.720p.mkv", 1000, duration=11400)
    probes(monkeypatch, {name: {"tier": 1080, "audio": ["en"]} for name in (
        "Arrival.2016.1080p.mkv", "Arrival.2016.720p.mkv", "Kilnfire.1995.1080p.mkv", "Kilnfire.1995.Extended.720p.mkv")})
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    with state.db.connect() as conn:
        conn.execute("DELETE FROM media_health")
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert len(media_ids(state)) == 4


def test_a_broken_copy_loses_to_a_whole_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fix's other half: once another copy is whole, the broken 4K one is the one set aside."""
    state = make_state(tmp_path)
    broken = add_file(state, "Arrival.2016.2160p.mkv", 9000, status="bad", issues=[issue("truncated")])
    whole = add_file(state, "Arrival.2016.1080p.mkv", 3000)
    probes(monkeypatch, {"Arrival.2016.2160p.mkv": {"tier": 2160, "audio": ["en"]},
                         "Arrival.2016.1080p.mkv": {"tier": 1080, "audio": ["en"]}})
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert media_ids(state) == {whole["id"]} and not broken["path"].exists()
    assert caretaker.lately(state.db)[0][0]["detail"] == "kept the complete copy"


def test_the_tick_works_only_in_quiet_hours_and_while_nobody_watches(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}, "auto_fix": False})
    looked(state)  # past the first night's look (round 5)
    day = int(time.time() // 86400 * 86400)
    keeper = caretaker.Caretaker(state)
    assert asyncio.run(keeper.tick(day + 12 * HOUR)) == 0 and small["path"].is_file()  # noon: not quiet
    caretaker.save(state.db, "en", {"enabled": False})
    assert asyncio.run(keeper.tick(day + 3 * HOUR)) == 0 and small["path"].is_file()  # switched off
    caretaker.save(state.db, "en", {"enabled": True})
    monkeypatch.setattr(health, "busy", lambda s: "someone is watching")
    assert asyncio.run(keeper.tick(day + 3 * HOUR)) == 0 and small["path"].is_file()
    monkeypatch.setattr(health, "busy", lambda s: None)
    assert asyncio.run(keeper.tick(day + 3 * HOUR)) == 1 and not small["path"].exists()


def test_the_passes_stop_when_the_quiet_hours_end_or_someone_comes(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """S4 (the desk): the window and presence are asked before each file, and the first night's ffprobes are capped."""
    state = make_state(tmp_path)
    for name in ("Arrival.2016", "Kilnfire.1995", "Alien.1979"):
        add_file(state, f"{name}.1080p.mkv", 3000)
        add_file(state, f"{name}.720p.mkv", 1000)
    probes(monkeypatch, {f"{n}.{q}.mkv": {"tier": int(q[:-1]), "audio": ["en"]}
                         for n in ("Arrival.2016", "Kilnfire.1995", "Alien.1979") for q in ("1080p", "720p")})
    keeper = caretaker.Caretaker(state)
    calls = iter([True, True, False])

    async def still(cfg: dict[str, Any]) -> bool:
        return next(calls, False)

    monkeypatch.setattr(keeper, "_still", still)
    assert asyncio.run(keeper.dedupe_pass(CFG, limit=9)) == 1  # the window closed after the first copy
    with state.db.connect() as conn:  # someone signs in: presence stops the next pass at once
        conn.execute("INSERT INTO account_activity(username, last_seen_at) VALUES('a', ?)", (time.time(),))
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG, limit=9)) == 0
    # the timestamp look: at most PROBES_PER_TICK a pass and PROBES_PER_NIGHT a night
    with state.db.connect() as conn:
        conn.execute("DELETE FROM account_activity")
    monkeypatch.setattr(caretaker, "PROBES_PER_TICK", 2)
    monkeypatch.setattr(caretaker, "PROBES_PER_NIGHT", 3)
    looked: list[str] = []
    monkeypatch.setattr(caretaker, "timestamps", lambda path, duration: looked.append(path.name) or False)
    night = caretaker.Caretaker(state)
    asyncio.run(night.fix_pass(CFG))
    asyncio.run(night.fix_pass(CFG))
    asyncio.run(night.fix_pass(CFG))
    assert len(looked) == 3


# ----- the fix pass


def test_fix_pass_remuxes_a_skipping_file_and_never_one_playing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = make_state(tmp_path)
    skipping = add_file(state, "Arrival.2016.1080p.mkv", 3000, status="warning",
                        issues=[issue("decode_errors", "warning")])
    calls: list[str] = []

    async def remux(self: Any, row: dict[str, Any], path: Path, torrents: Any) -> int:
        calls.append(path.name)
        return 1

    async def replace(self: Any, row: dict[str, Any]) -> int:
        calls.append("replace")
        return 1

    monkeypatch.setattr(caretaker.Caretaker, "remux", remux)
    monkeypatch.setattr(caretaker.Caretaker, "replace", replace)
    monkeypatch.setattr(caretaker, "timestamps", lambda path, duration: False)
    monkeypatch.setattr(caretaker, "PAUSE_SECONDS", 0)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('a', ?, 10, 6000, ?)", (skipping["id"], time.time() - 120))
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 0 and calls == []
    with state.db.connect() as conn:
        conn.execute("DELETE FROM user_playback")
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 1
    assert calls == ["Arrival.2016.1080p.mkv"]
    # a read-only library can't take a remux: another copy instead (round 2)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    calls.clear()
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 1 and calls == ["replace"]


def test_fix_pass_asks_for_another_copy_once_a_week_and_once_a_night(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """One new copy in any 20 hours (counted in the database, so a restart doesn't reset it), and the same file not
    again within the week."""
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000, status="bad", issues=[issue("truncated")])
    add_file(state, "Kilnfire.1995.1080p.mkv", 3000, status="unreadable", issues=[issue("unreadable")])
    asked: list[str] = []

    async def replace(self: Any, row: dict[str, Any]) -> int:
        asked.append(str(row["rel_path"]))
        return caretaker._record(state.db, "replace", "queued", row, detail="another copy")

    monkeypatch.setattr(caretaker.Caretaker, "replace", replace)
    monkeypatch.setattr(caretaker, "PAUSE_SECONDS", 0)
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 1 and len(asked) == 1  # one a night
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 0 and len(asked) == 1  # a restart: still one
    with state.db.connect() as conn:
        conn.execute("UPDATE caretaker_actions SET at = at - 21 * 3600")
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 1 and len(asked) == 2  # the next night
    with state.db.connect() as conn:
        conn.execute("UPDATE caretaker_actions SET at = at - 21 * 3600")
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 0 and len(asked) == 2  # each asked this week


def test_a_remux_swap_that_fails_puts_the_original_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1 (the desk): the fresh file can't take the original's place (ENOSPC on the second rename): the original goes
    back, the hidden temporary file goes, and the action is failed, never a film missing from the library."""
    state = make_state(tmp_path)
    row = add_file(state, "Arrival.2016.1080p.mkv", 3000, status="warning", issues=[issue("decode_errors", "warning")])
    original = row["path"].read_bytes()
    monkeypatch.setattr(caretaker, "_remux", lambda src, dst: dst.write_bytes(b"fresh" * 600))
    monkeypatch.setattr(health, "check", lambda path, kind=None, media_root=None: {
        "status": "ok", "issues": [], "duration": 6000.0})
    real = caretaker._rename

    def full(src: Path, dst: Path) -> None:
        if src.name.startswith("."):
            raise OSError(28, "No space left on device")
        real(src, dst)

    monkeypatch.setattr(caretaker, "_rename", full)
    with state.db.connect() as conn:
        current = dict(conn.execute("SELECT * FROM media WHERE id = ?", (row["id"],)).fetchone())
    current["result"] = {"status": "warning", "issues": [issue("decode_errors", "warning")], "duration": 6000.0}
    with pytest.raises(OSError):
        asyncio.run(caretaker.Caretaker(state).remux(current, row["path"], []))
    assert row["path"].read_bytes() == original and held_files(state) == []
    assert not list(state.root.glob(".*.caretaker.*"))
    with state.db.connect() as conn:
        assert [r[0] for r in conn.execute("SELECT state FROM caretaker_actions")] == ["failed"]


@pytest.mark.parametrize("ownership", ["ours", "unknown", "replaced", "interrupted"])
def test_reconcile_after_a_kill_puts_a_moved_copy_back(tmp_path: Path, ownership: str) -> None:
    """S1 at start-up: put the original back and remove only a temporary file this remux created."""
    state = make_state(tmp_path)
    row = add_file(state, "Arrival.2016.1080p.mkv", 3000)
    stamp: dict[str, Any] = {"via": "rename"}
    if ownership == "unknown":
        temp = row["path"].with_name(".Arrival.2016.1080p.caretaker.mkv")
    else:
        temp, stamp["temp"] = caretaker._new_remux_temp(row["path"])
    temp.write_bytes(b"half")
    if ownership in ("ours", "replaced"):
        stamp["temp"] = [temp.name, *caretaker._fingerprint(temp.stat())]
    if ownership == "replaced":
        temp.rename(temp.with_suffix(".elsewhere"))
        temp.write_bytes(b"independent")
    action = caretaker._record(state.db, "remux", "moving", {**row, "root_index": 0, "rel_path": row["rel"],
                                                             "kind": "video", "size": 3000}, stamp=stamp)
    hold = state.root / caretaker._hold_rel(action, row["rel"])
    hold.parent.mkdir(parents=True)
    row["path"].rename(hold)
    assert asyncio.run(caretaker.reconcile(state)) == 1
    assert row["path"].is_file() and not hold.exists()
    if ownership == "ours":
        assert not temp.exists()
    else:
        assert temp.read_bytes() == (b"independent" if ownership == "replaced" else b"half")


ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg")


def _film(path: Path, seconds: int = 12, fmt: list[str] | None = None) -> None:
    subprocess.run(  # noqa: S603 - fixed encoder arguments and a temporary test file
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:d={seconds}",  # noqa: S607
         "-f", "lavfi", "-i", f"sine=frequency=440:d={seconds}", "-c:v", "libx264", "-preset",
         "ultrafast", "-bf", "2", "-g", "25", "-c:a", "aac", *(fmt or []), str(path)], check=True)


@ffmpeg
def test_remux_swaps_a_checked_copy_in_and_undo_puts_the_original_back(tmp_path: Path) -> None:
    """A real FFmpeg remux: the fresh file takes the path, the original waits in the holding folder, the library row
    is refreshed; Undo puts the original back over the remux."""
    state = make_state(tmp_path)
    path = state.root / "Arrival.2016.1080p.mkv"
    _film(path)
    original = path.read_bytes()
    st = path.stat()
    with state.db.connect() as conn:
        media_id = conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                                "VALUES(0, ?, 'x', 'video', 'video/x-matroska', ?, ?, 0)",
                                (path.name, st.st_size, st.st_mtime)).lastrowid
    result = health.check(path, "video")
    row = {"id": media_id, "root_index": 0, "rel_path": path.name, "kind": "video", "size": st.st_size,
           "mtime": st.st_mtime, "result": result}
    action = asyncio.run(caretaker.Caretaker(state).remux(row, path, []))
    assert action and path.is_file() and path.read_bytes() != original
    held = state.root / caretaker.HOLD_FOLDER / str(action) / path.name
    assert held.read_bytes() == original and state.indexer.indexed == [path]
    assert health.check(path, "video")["status"] == "ok"
    assert not list(state.root.glob(".*.caretaker.*"))
    asyncio.run(caretaker.undo(state, action))
    assert path.read_bytes() == original and not held.exists()


@ffmpeg
def test_timestamps_going_backwards_are_found_and_a_clean_film_is_not(tmp_path: Path) -> None:
    clean = tmp_path / "clean.mkv"
    _film(clean, 30)
    assert caretaker.timestamps(clean, 30.0) is False
    a, b = tmp_path / "a.ts", tmp_path / "b.ts"
    _film(a, 20, ["-f", "mpegts"])
    _film(b, 20, ["-f", "mpegts"])
    joined = tmp_path / "joined.ts"
    joined.write_bytes(a.read_bytes() + b.read_bytes())  # the second half starts again at 0
    lines = subprocess.run(  # noqa: S603 - fixed probe arguments and a temporary test file
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=dts",  # noqa: S607
         "-of", "csv=p=0", str(joined)], capture_output=True, text=True, check=True).stdout
    assert caretaker.broken_times(lines.splitlines()) is True


# ----- Get & play preferences


def _sets() -> Any:
    """60 varied sets of copies (tiers, sizes, seeders, languages, converted, another year), the same every run."""
    rng = random.Random(31)  # noqa: S311 - a fixture, not a secret
    tiers = ["2160", "1080", "720", "sd", "unknown", "cam"]
    for n in range(60):
        out = []
        for i in range(rng.randint(1, 9)):
            seeds = rng.choice([None, 0, 1, 3, 5, 9, 10, 15, 20, 26, 80, 300])
            langs = rng.choice([[], [], [], ["German"], ["Spanish"], ["French"]])
            r = {"title": f"r{n}-{i}", "tier": rng.choice(tiers),
                 "size_bytes": rng.choice([None, int(rng.uniform(0.2, 20) * 2**30)]), "seeders": seeds,
                 "languages": langs, "english": not langs or rng.random() < 0.3, "kind": "movie",
                 "quality": {"resolution": rng.choice([None, 480, 720, 1080, 2160])}}
            if rng.random() < 0.15:
                r["compat"] = {"level": "external"}
            if rng.random() < 0.1:
                r["confidence"] = {"year_differs": True}
            out.append(r)
        yield out, rng.choice(["", "France", "Germany", "Spain"]), rng.choice(["", "95 min", "150 min", "45 min"])


def _outcome(**kw: Any) -> str:
    res = []
    for rels, country, runtime in _sets():
        choices = releases.group([dict(r) for r in rels], country=country, runtime=runtime, **kw)
        res.append([[c["tier"], c["release"]["title"], bool(c.get("recommended")), c.get("why"),
                     [[a["title"], a.get("play_rank")] for a in c["alternates"]], c["release"].get("play_rank")]
                    for c in choices])
    return hashlib.sha256(json.dumps(res, sort_keys=True).encode()).hexdigest()


# group()'s answers for _sets() on 5f9a9bd (production before day 31), recommendation, tiers, alternates and Get &
# play's order alike.
TODAY = "b946db98b8db1762be37c27a7d631cd1e8eea6b000b15bd8096655c7b5bef093"


def test_balanced_is_todays_ranking() -> None:
    """Guard: the default, and Balanced with English chosen as the household's language, rank exactly as before."""
    assert _outcome() == TODAY
    releases.prefer("balanced", "en")
    assert _outcome() == TODAY
    assert _outcome(prefer="balanced", language=None) == TODAY
    assert _outcome(prefer="seeders") != TODAY


def _rel(name: str, tier: str, gb: float, seeders: int, **extra: Any) -> dict[str, Any]:
    return {"title": name, "tier": tier, "size_bytes": int(gb * 2**30), "seeders": seeders, "languages": [],
            "english": True, "kind": "movie", **extra}


def _recommended(choices: list[dict[str, Any]]) -> str:
    return next(c["release"]["title"] for c in choices if c.get("recommended"))


def test_each_preference_moves_the_pick_its_way() -> None:
    copies = [_rel("1080 small", "1080", 1.8, 30), _rel("1080 big", "1080", 6.0, 25), _rel("1080 shared", "1080", 2.5, 90),
              _rel("720", "720", 0.9, 40), _rel("2160", "2160", 14.0, 30)]
    pick = lambda **kw: _recommended(releases.group([dict(c) for c in copies], runtime="110 min", **kw))  # noqa: E731
    assert pick() == "1080 small"
    assert pick(prefer="smaller") == "720"
    assert pick(prefer="seeders") == "1080 shared"
    assert pick(prefer="quality") == "2160"
    spanish = [*copies, _rel("1080 es", "1080", 2.2, 12, languages=["Spanish"], english=False)]
    assert _recommended(releases.group(spanish, runtime="110 min", language="Spanish")) == "1080 es"
    # Settings' choice reaches every caller of group()
    releases.prefer("seeders", None)
    assert pick() == "1080 shared"
    releases.prefer("balanced", "es")
    assert _recommended(releases.group(spanish, runtime="110 min")) == "1080 es"


def test_the_households_language_never_outranks_a_live_copy() -> None:
    """S3 (the desk's probe): with French chosen, a 0-seeder French 1080p led its tier and the pick fell to a 720p.
    Now the language only orders copies as watchable, alive and well shared: the English 1080p with 120 seeders is
    picked, and of two live 1080p copies the French one is."""
    dead = _rel("1080 fr dead", "1080", 2.0, 0, languages=["French"], english=False)
    live = _rel("1080 en live", "1080", 2.2, 120)
    low = _rel("720 en", "720", 0.9, 40)
    releases.prefer("balanced", "fr")
    choices = releases.group([dict(dead), dict(live), dict(low)], runtime="110 min")
    assert _recommended(choices) == "1080 en live"
    order = sorted((r for c in choices for r in (c["release"], *c["alternates"])), key=lambda r: r["play_rank"])
    assert order[-1]["title"] == "1080 fr dead"
    french = _rel("1080 fr live", "1080", 2.4, 30, languages=["French"], english=False)
    assert _recommended(releases.group([dict(live), dict(french), dict(low)], runtime="110 min")) == "1080 fr live"


# ----- round 3 (the desk's re-review of round 2)


def test_a_skipping_copy_never_beats_the_copy_fetched_to_replace_it(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """N1, the desk's probe P4: the skipping copy (broken timestamps, smaller) and the fresh one fetched to replace it
    tie on tier and language; the fresh one must be kept. Also for warning-level decode errors and a spot players
    reported."""
    for broken in ({"timestamps": True}, {"issues": [issue("decode_errors", "warning")], "status": "warning"},
                   {"spot": True}):
        state = make_state(tmp_path / str(len(list(tmp_path.iterdir()))))
        skipping = add_file(state, "Arrival.2016.1080p.BluRay.mkv", 1000, status=broken.get("status", "ok"),
                            issues=broken.get("issues"))
        fresh = add_file(state, "Arrival.2016.1080p.WEB.mkv", 3000)
        if broken.get("timestamps"):
            caretaker._note_timestamps(state.db, {"id": skipping["id"], "rel_path": skipping["rel"], "size": 1000,
                                                  "mtime": skipping["path"].stat().st_mtime}, True)
        if broken.get("spot"):
            st = skipping["path"].stat()
            with state.db.connect() as conn:
                conn.execute("INSERT INTO media_damage(media_id, rel_path, size, mtime, at_seconds, reported_at, "
                             "reporters, confirmed) VALUES(?,?,?,?,?,?,?,1)", (skipping["id"], skipping["rel"],
                                                                               st.st_size, st.st_mtime, 600,
                                                                               time.time(), "[]"))
        probes(monkeypatch, {"Arrival.2016.1080p.BluRay.mkv": {"tier": 1080, "audio": ["en"]},
                             "Arrival.2016.1080p.WEB.mkv": {"tier": 1080, "audio": ["en"]}})
        monkeypatch.setattr(caretaker, "decodes_again", lambda path: True)  # day 32: the second look finds them again
        assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1, broken
        assert fresh["path"].is_file() and not skipping["path"].exists(), broken
        assert caretaker.lately(state.db)[0][0]["detail"] == "kept the complete copy"


def held_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, Any], int]:
    """A copy qBittorrent moved to the holding folder (read-only root, as production)."""
    torrent = download("Arrival.2016.720p.mkv")
    state = make_state(tmp_path, [torrent])
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    return state, small, caretaker.lately(state.db)[0][0]["id"]


def test_undo_racing_the_purge_never_loses_the_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """N2, the desk's probe P5: the purge comes while Undo waits on qBittorrent's move back. It waits its turn, then
    finds the row restored: the copy is back in the library and its download was never deleted."""
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 2.0)
    state, small, action = held_copy(tmp_path, monkeypatch)

    async def race() -> None:
        state.qbit.gate, state.qbit.asked = asyncio.Event(), asyncio.Event()
        restoring = asyncio.create_task(caretaker.undo(state, action))
        await state.qbit.asked.wait()  # Undo is now waiting on qBittorrent
        purging = asyncio.create_task(caretaker.purge(state, 0, time.time() + 86400))
        await asyncio.wait({purging}, timeout=2)  # round 2: the purge ran to the end here; now it waits its turn
        state.qbit.gate.set()
        await restoring
        assert await purging == 0

    asyncio.run(race())
    assert small["path"].is_file() and state.qbit.deleted == []
    assert caretaker.lately(state.db)[0][0]["state"] == "restored"


def test_undo_and_the_purge_act_only_on_a_transition_they_won(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """N2 for either route (a guard: round 2's purge and Undo also looked at held rows only): a row another caller has
    claimed (restoring, purging) is never purged or undone."""
    state, small, action = held_copy(tmp_path, monkeypatch)
    caretaker._update(state.db, action, state="restoring")
    assert asyncio.run(caretaker.purge(state, 0, time.time() + 86400)) == 0
    assert state.qbit.deleted == [] and held_files(state) == [small["path"].name]
    caretaker._update(state.db, action, state="purging")
    with pytest.raises(caretaker.UndoError):
        asyncio.run(caretaker.undo(state, action))
    assert held_files(state) == [small["path"].name]


def test_a_slow_qbittorrent_move_stays_moving_and_settle_finishes_it(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """S-a, the desk's P2/P6: a move that outlives its wait is never marked failed in the holding folder. It stays
    ``moving`` (its library row too) while qBittorrent can't be asked; once the file is held, settle makes it held
    (Undo) and its row goes; a move that went back is failed."""
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 1.0)
    torrent = download("Arrival.2016.720p.mkv")
    state = make_state(tmp_path, [torrent])
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    state.qbit.stall = True
    asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG))
    with state.db.connect() as conn:
        action, moving = conn.execute("SELECT id, state FROM caretaker_actions").fetchone()
    assert moving == "moving" and small["id"] in media_ids(state)
    state.qbit.down = True
    assert asyncio.run(caretaker.settle(state)) == 0  # qBittorrent can't be asked: still moving
    state.qbit.down = False
    assert asyncio.run(caretaker.settle(state)) == 0  # round 4 (S1): still moving, the old place reported: no verdict
    assert caretaker._action(state.db, action)["state"] == "moving"
    state.qbit.finish()  # it lands in the holding folder
    assert asyncio.run(caretaker.settle(state)) == 1
    card = caretaker.lately(state.db)[0][0]
    assert card["state"] == "held" and card["undo"] and small["id"] not in media_ids(state)
    # another slow move that went back instead
    other = caretaker._record(state.db, "dedupe", "moving", {"root_index": 0, "rel_path": "Kilnfire.1995.720p.mkv",
                                                             "size": 1, "kind": "video"},
                              stamp={"via": "qbit", "hash": "b" * 40, "save_path": "/downloads"})
    state.qbit.listed.append(download("Kilnfire.1995.720p.mkv") | {"hash": "b" * 40})
    (state.root / "Kilnfire.1995.720p.mkv").write_bytes(b"x")  # back at its place, and nothing held
    assert asyncio.run(caretaker.settle(state)) == 1
    assert caretaker._action(state.db, other)["state"] == "failed"


def test_undo_after_its_download_was_removed_answers_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S-b: someone removed the download in qBittorrent. Undo says so at once (no wait on a torrent that isn't there)
    and the row becomes lost; the purge then leaves it. On a writable root the file is renamed back instead."""
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 600.0)
    state, small, action = held_copy(tmp_path, monkeypatch)
    state.qbit.listed.clear()
    started = time.monotonic()
    with pytest.raises(caretaker.UndoError, match="removed in the downloader"):
        asyncio.run(caretaker.undo(state, action))
    assert time.monotonic() - started < 30 and caretaker._action(state.db, action)["state"] == "lost"
    assert asyncio.run(caretaker.purge(state, 0, time.time() + 86400)) == 0
    assert held_files(state) == [small["path"].name]
    assert caretaker.lately(state.db)[0][0]["said"].startswith("Its download was removed in the downloader · its file")
    # writable: back by a rename
    caretaker._update(state.db, action, state="held")
    monkeypatch.setattr(caretaker, "_writable", lambda root: True)
    asyncio.run(caretaker.undo(state, action))
    assert small["path"].is_file() and held_files(state) == []


def test_a_crash_between_the_remux_renames_puts_the_original_back(tmp_path: Path) -> None:
    """S-c, the desk's P1 (writable roots): the original held, the library place empty (the fresh file never swapped
    in). The purge never deletes that original; settle puts it back."""
    state = make_state(tmp_path)
    row = add_file(state, "Arrival.2016.1080p.mkv", 3000)
    original = row["path"].read_bytes()
    action = caretaker._record(state.db, "remux", "held", {**row, "root_index": 0, "rel_path": row["rel"],
                                                           "kind": "video", "size": 3000}, stamp={"via": "rename"})
    hold = state.root / caretaker._hold_rel(action, row["rel"])
    hold.parent.mkdir(parents=True)
    row["path"].rename(hold)
    caretaker._update(state.db, action, hold_rel=caretaker._hold_rel(action, row["rel"]), at=time.time() - 30 * 86400)
    assert asyncio.run(caretaker.purge(state, 14)) == 0 and hold.is_file()
    assert asyncio.run(caretaker.settle(state)) == 1
    assert row["path"].read_bytes() == original and caretaker._action(state.db, action)["state"] == "failed"


def test_groups_that_cant_be_tidied_arent_probed_again_until_they_change(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """S-d: a season pack's group (left alone in slice 1) is probed once, not every pass, so the night's probes reach
    later groups; a copy that changes makes the group new again."""
    pack = dict(download("Show.S01.720p"), content_path="/downloads/Show.S01.720p")
    state = make_state(tmp_path, [pack])
    add_file(state, "Show.S01E02.1080p.mkv", 3000)
    add_file(state, "Show.S01.720p/Show.S01E02.720p.mkv", 1000)
    read = probes(monkeypatch, {"Show.S01E02.1080p.mkv": {"tier": 1080, "audio": ["en"]},
                                "Show.S01E02.720p.mkv": {"tier": 720, "audio": ["en"]}})
    keeper = caretaker.Caretaker(state)
    for _night in range(3):
        assert asyncio.run(keeper.dedupe_pass(CFG)) == 0
    assert len(read) == 2 and keeper.probed_tonight == 2
    checked_again(state, "Show.S01E02.1080p.mkv", 3500)  # a new copy at that path
    asyncio.run(keeper.dedupe_pass(CFG))
    assert len(read) == 3  # only the changed copy is read again


def test_the_indexer_never_lists_a_held_copy(tmp_path: Path, settings: Any) -> None:
    """The desk's nit: playing a held download's file from Downloads indexes it on demand (``index_file``); a file in the
    caretaker's holding folder is never listed. Round 4: only that folder, so a download whose folder starts with a dot
    still plays while it downloads."""
    from app.indexer import MediaIndexer

    db = Database(tmp_path / "data" / "i.sqlite")
    db.initialize()
    root = settings.media_roots[0]
    held = root / caretaker.HOLD_FOLDER / "3" / "Arrival.2016.720p.mkv"
    held.parent.mkdir(parents=True)
    held.write_bytes(b"x" * 100)
    dotted = root / ".Show.S01.720p" / "Show.S01E01.mkv"
    dotted.parent.mkdir()
    dotted.write_bytes(b"x" * 100)
    indexer = MediaIndexer(db, [root])
    assert indexer.index_file(0, held) is False
    assert indexer.index_file(0, dotted) is True
    assert indexer.index_file(0, root / "Films" / "Sita Sings the Blues" / "Sita.Sings.the.Blues.mp4") is True


# ----- round 4 (the desk's re-review of round 3; qBittorrent 5.1.0 measured on the Jetson)


def test_a_slow_undo_never_lets_the_purge_delete_the_copy_coming_back(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """The blocker: Undo's move back outlives its wait, and qBittorrent reports the held place (state ``moving``) until
    it ends. The row stays ``restoring`` through settle and the purge (past keep_days); once the move lands, settle
    makes it restored. The copy is in the library and its download was never deleted."""
    monkeypatch.setattr(caretaker, "UNDO_WAIT", 1.0)
    state, small, action = held_copy(tmp_path, monkeypatch)
    state.qbit.stall = True
    with pytest.raises(caretaker.UndoError, match="still moving it back"):
        asyncio.run(caretaker.undo(state, action))
    later = time.time() + 30 * 86400
    for _tick in range(2):
        asyncio.run(caretaker.settle(state))
        assert caretaker._action(state.db, action)["state"] == "restoring"
        assert asyncio.run(caretaker.purge(state, 14, later)) == 0
    state.qbit.finish()
    assert asyncio.run(caretaker.settle(state)) == 1
    assert small["path"].is_file() and state.qbit.deleted == [] and held_files(state) == []
    assert caretaker._action(state.db, action)["state"] == "restored"


def test_the_purge_never_deletes_a_moving_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The blocker's other half: a held row whose download is moving (a person moved it, or a move back still under
    way): the purge waits. A delete with files mid-move deletes nothing on qBittorrent 5.1.0: the file lands where the
    move goes (measured on the Jetson)."""
    state, small, action = held_copy(tmp_path, monkeypatch)
    state.qbit.stall = True
    asyncio.run(state.qbit.set_location([state.qbit.listed[0]["hash"]], "/downloads"))
    assert asyncio.run(caretaker.purge(state, 0, time.time() + 86400)) == 0 and state.qbit.deleted == []
    assert caretaker._action(state.db, action)["state"] == "held"


def test_a_slow_remux_move_on_a_writable_root_never_empties_the_library_place(tmp_path: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """S2 (P2b): the original's move to the holding folder outlives its wait. The row stays ``moving`` while qBittorrent
    moves; when the original lands held, settle sends it back, and only once it is back at its place is the remux
    failed. The library place is never left empty with the row closed."""
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 1.0)
    torrent = download("Arrival.2016.1080p.mkv")
    state = make_state(tmp_path, [torrent])
    row = add_file(state, "Arrival.2016.1080p.mkv", 3000, status="warning", issues=[issue("decode_errors", "warning")])
    monkeypatch.setattr(caretaker, "_remux", lambda src, dst: dst.write_bytes(b"fresh" * 600))
    monkeypatch.setattr(health, "check", lambda path, kind=None, media_root=None: {
        "status": "ok", "issues": [], "duration": 6000.0})
    with state.db.connect() as conn:
        current = dict(conn.execute("SELECT * FROM media WHERE id = ?", (row["id"],)).fetchone())
    current["result"] = {"status": "warning", "issues": [issue("decode_errors", "warning")], "duration": 6000.0}
    state.qbit.stall = True
    with pytest.raises(TimeoutError):
        asyncio.run(caretaker.Caretaker(state).remux(current, row["path"], list(state.qbit.listed)))
    with state.db.connect() as conn:
        action, moving = conn.execute("SELECT id, state FROM caretaker_actions").fetchone()
    assert moving == "moving" and row["path"].is_file()
    assert asyncio.run(caretaker.settle(state)) == 0 and caretaker._action(state.db, action)["state"] == "moving"
    state.qbit.finish()  # the original lands in the holding folder; the library place is empty now
    state.qbit.stall = False
    asyncio.run(caretaker.settle(state))  # sends it back
    assert row["path"].is_file()
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "failed" and row["path"].is_file()
    assert not list(state.root.glob(".*.caretaker.*"))


def test_a_lost_copy_says_where_its_file_is_and_counts_in_the_space(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """S3 (P3): a lost row's file stays in the holding folder; the card says where and that it takes space."""
    state, small, action = held_copy(tmp_path, monkeypatch)
    state.qbit.listed.clear()  # someone removed the download in qBittorrent
    with pytest.raises(caretaker.UndoError):
        asyncio.run(caretaker.undo(state, action))
    said = caretaker.lately(state.db)[0][0]["said"]
    assert f"stays in the downloads folder under {caretaker.HOLD_FOLDER}/{action}" in said
    room = caretaker.space(state.db, 14)
    assert room["lost_bytes"] == 1000 and room["held_bytes"] == 0
    assert "more stays in the hidden removed-copies folder" in room["summary"]


def test_settle_mends_a_purge_or_an_undo_cut_short_by_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's nits: a row left ``purging`` (file still held) goes back to held; ``restoring`` by a rename decides by
    the disk; a ``purging`` row whose file is gone is purged."""
    state, small, action = held_copy(tmp_path, monkeypatch)
    caretaker._update(state.db, action, state="purging")
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "held"
    other = caretaker._record(state.db, "dedupe", "restoring", {"root_index": 0, "rel_path": "Kilnfire.1995.720p.mkv",
                                                                "size": 1, "kind": "video"}, stamp={"via": "rename"})
    caretaker._update(state.db, other, hold_rel=caretaker._hold_rel(other, "Kilnfire.1995.720p.mkv"))
    (state.root / "Kilnfire.1995.720p.mkv").write_bytes(b"x")  # it made it back before the restart
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, other)["state"] == "restored"
    caretaker._update(state.db, other, state="purging")
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, other)["state"] == "purged"  # nothing held: done



# ----- round 5 (the desk's re-review of round 4, and the lead's first-night look)


def test_the_measured_fake_keeps_a_deleted_downloads_file_where_its_move_lands(tmp_path: Path) -> None:
    """The fixture itself, as measured on qBittorrent 5.1.0: while moving, the old place is reported; a delete with
    files mid-move unlists the download at once, and its file then lands at the destination and stays."""
    torrent = download("Arrival.2016.720p.mkv")
    state = make_state(tmp_path, [torrent])
    add_file(state, "Arrival.2016.720p.mkv", 1000)
    state.qbit.stall = True
    asyncio.run(state.qbit.set_location([torrent["hash"]], "/downloads/.clearstream-removed/1"))
    listed = asyncio.run(state.qbit.torrents())
    assert listed[0]["state"] == "moving" and listed[0]["content_path"] == "/downloads/Arrival.2016.720p.mkv"
    asyncio.run(state.qbit.delete([torrent["hash"]], delete_files=True))
    assert asyncio.run(state.qbit.torrents()) == []
    state.qbit.finish()
    assert (state.root / ".clearstream-removed/1/Arrival.2016.720p.mkv").is_file()
    assert not (state.root / "Arrival.2016.720p.mkv").exists()


def test_a_lost_copy_is_checked_against_the_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S-A: the owner deletes a lost copy's file in the downloader's folder: the row closes (deleted) and leaves the
    space figure. A lost copy whose slow Undo landed it back in the library after all is restored."""
    state, small, action = held_copy(tmp_path, monkeypatch)
    state.qbit.listed.clear()
    with pytest.raises(caretaker.UndoError):
        asyncio.run(caretaker.undo(state, action))
    assert caretaker.space(state.db, 14)["lost_bytes"] == 1000
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "lost"  # its file is still there
    (state.root / caretaker._hold_rel(action, small["rel"])).unlink()
    assert asyncio.run(caretaker.settle(state)) == 1
    assert caretaker._action(state.db, action)["state"] == "deleted"
    room = caretaker.space(state.db, 14)
    assert room["lost_bytes"] == 0 and "removed-copies" not in room["summary"]
    assert caretaker.lately(state.db)[0][0]["said"] == "Its file was deleted from the removed-copies folder"
    # lost, then the file turned up back at its place
    caretaker._update(state.db, action, state="lost")
    small["path"].write_bytes(b"x" * 1000)
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "restored"


def test_the_card_offers_no_undo_while_moving_it_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S-B: after "still moving it back", the row reads "Moving it back…" with no Undo until settle resolves it."""
    monkeypatch.setattr(caretaker, "UNDO_WAIT", 1.0)
    state, small, action = held_copy(tmp_path, monkeypatch)
    state.qbit.stall = True
    with pytest.raises(caretaker.UndoError, match="still moving it back"):
        asyncio.run(caretaker.undo(state, action))
    row = caretaker.lately(state.db)[0][0]
    assert row["said"] == "Moving it back…" and not row["undo"] and not row["again"]
    state.qbit.finish()
    asyncio.run(caretaker.settle(state))
    assert caretaker.lately(state.db)[0][0]["again"]


def test_a_failed_move_that_lands_later_is_held_or_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """N1: a set-aside marked failed whose file later shows up in the holding folder: held (Undo) while its download
    still points there; lost when the download was removed meanwhile."""
    state, small, action = held_copy(tmp_path, monkeypatch)
    caretaker._update(state.db, action, state="failed")
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "held"
    caretaker._update(state.db, action, state="failed")
    state.qbit.listed.clear()
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "lost"


def test_a_rename_back_that_fails_stays_moving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """N2: after a restart mid-move by a rename, a rename back that fails leaves the row moving (tried again), never
    failed with the library place empty."""
    state = make_state(tmp_path)
    row = add_file(state, "Arrival.2016.720p.mkv", 1000)
    action = caretaker._record(state.db, "dedupe", "moving", {**row, "root_index": 0, "rel_path": row["rel"],
                                                              "kind": "video", "size": 1000}, stamp={"via": "rename"})
    hold = state.root / caretaker._hold_rel(action, row["rel"])
    hold.parent.mkdir(parents=True)
    row["path"].rename(hold)

    def stuck(src: Path, dst: Path) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(caretaker, "_rename", stuck)
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "moving"
    monkeypatch.undo()
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "failed" and row["path"].is_file()


def night(state: Any, keeper: Any, day: int, monkeypatch: pytest.MonkeyPatch, at: float = 3 * HOUR) -> int:
    """One quiet window's tick at 03:00 UTC of ``day`` (quiet hours 02:00-06:00), nobody watching."""
    monkeypatch.setattr(health, "busy", lambda s: None)
    monkeypatch.setattr(caretaker, "timestamps", lambda path, duration: False)
    return asyncio.run(keeper.tick(day * 86400 + at))


def test_the_first_quiet_night_only_looks_and_the_second_acts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead's decision: the first quiet window after install sets nothing aside and records what it would do
    ("Tonight it would set aside 1 copy (0.0 GB) · Review", the list); the second window acts. Recorded once."""
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    cfg = caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = caretaker.Caretaker(state), int(time.time() // 86400)
    keeper.gated = True
    assert night(state, keeper, today, monkeypatch) == 0 and small["path"].is_file()
    card = caretaker.preview_card(state.db, cfg, today * 86400 + 4 * HOUR)
    assert card["title"] == "Tonight it would set aside 1 copy (0.0 GB) · Review"
    assert card["items"] == ["Arrival (2016) · would keep the 1080p copy · 0.0 GB"]
    assert "quiet night after it was first shown" in card["note"]
    assert caretaker.lately(state.db)[0] == []
    assert night(state, keeper, today, monkeypatch) == 0  # still the first window: still looking
    assert night(state, keeper, today + 1, monkeypatch) == 1 and not small["path"].exists()
    assert json.loads(state.db.get_setting(caretaker.PREVIEW_KEY))["started"] == today * 86400 + 3 * HOUR  # once


def test_turning_remove_extra_copies_off_after_the_look_stops_it(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    keeper, today = caretaker.Caretaker(state), int(time.time() // 86400)
    keeper.gated = True
    night(state, keeper, today, monkeypatch)
    cfg = caretaker.save(state.db, "en", {"auto_dedupe": False})
    assert "is off" in caretaker.preview_card(state.db, cfg, today * 86400 + 4 * HOUR)["note"]
    assert night(state, keeper, today + 1, monkeypatch) == 0 and small["path"].is_file()



# ----- round 6 (the desk's re-review of round 5; the lead: a full look first, act only on what was shown)


def gated_keeper(state: Any) -> Any:
    keeper = caretaker.Caretaker(state)
    keeper.gated = True
    return keeper


def arrival_and(state: Any, monkeypatch: pytest.MonkeyPatch, *names: str) -> dict[str, dict[str, Any]]:
    """Duplicate pairs: "<name>.1080p.mkv" kept, "<name>.720p.mkv" set aside; quiet hours 02:00-06:00 UTC."""
    files = {}
    for name in names:
        add_file(state, f"{name}.1080p.mkv", 3000)
        files[name] = add_file(state, f"{name}.720p.mkv", 1000)
    probes(monkeypatch, {f"{n}.{q}.mkv": {"tier": int(q[:-1]), "audio": ["en"]}
                         for n in ("Arrival.2016", "Kilnfire.1995", "Alien.1979") for q in ("1080p", "720p")})
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    return files


def test_turning_remove_extra_copies_back_on_waits_twelve_hours_again(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's round-7 re-review S1: save() re-shows with the real clock, so the seven-night test's turn-on (days
    ahead of it) changed nothing there. Here the turn-on is at 02:00 of night 2 on the test's clock: night 2 acts on
    nothing, night 3 acts."""
    state = make_state(tmp_path)
    files = arrival_and(state, monkeypatch, "Arrival.2016")
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0  # the look
    caretaker.save(state.db, "en", {"auto_dedupe": False})
    caretaker.save(state.db, "en", {"auto_dedupe": True})
    caretaker.reshow(state.db, ["dedupe"], (today + 1) * 86400 + 2 * HOUR)  # turned back on at 02:00 of night 2
    assert night(state, keeper, today + 1, monkeypatch) == 0 and files["Arrival.2016"]["path"].is_file()
    assert night(state, keeper, today + 2, monkeypatch) == 1 and not files["Arrival.2016"]["path"].exists()


def test_night_two_acts_on_exactly_what_was_shown_and_a_new_copy_is_shown_first(tmp_path: Path,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """S1, the lead's test: the preview shows 1 copy; night 2 sets aside exactly that 1; a copy found after the
    preview (a new duplicate) is shown first and set aside only the night after."""
    state = make_state(tmp_path)
    files = arrival_and(state, monkeypatch, "Arrival.2016")
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0
    cfg = caretaker.config(state.db)
    assert caretaker.preview_card(state.db, cfg, today * 86400 + 4 * HOUR)["title"].startswith(
        "Tonight it would set aside 1 copy")
    files |= arrival_and(state, monkeypatch, "Kilnfire.1995")  # a new duplicate turns up after the preview
    assert night(state, keeper, today + 1, monkeypatch) == 1
    assert not files["Arrival.2016"]["path"].exists() and files["Kilnfire.1995"]["path"].is_file()
    card = caretaker.preview_card(state.db, cfg, (today + 1) * 86400 + 4 * HOUR)
    assert card["items"] == ["Kilnfire (1995) · would keep the 1080p copy · 0.0 GB"]
    assert night(state, keeper, today + 2, monkeypatch) == 1 and not files["Kilnfire.1995"]["path"].exists()


def test_the_look_goes_on_until_it_has_seen_every_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1 (probes "a budget of 2", "a budget spent before any group", "a first tick at 05:59"): a sweep cut short by the
    look's probe budget, or by the window ending, isn't a sweep. The card says "so far", nothing acts, and the look
    goes on the next quiet night; acting starts the night after the sweep finished. The fix pass can't spend the
    look's probes."""
    state = make_state(tmp_path)
    files = arrival_and(state, monkeypatch, "Arrival.2016", "Kilnfire.1995")
    monkeypatch.setattr(caretaker, "PLAN_PROBES_PER_NIGHT", 2)
    monkeypatch.setattr(caretaker, "PROBES_PER_NIGHT", 0)  # the fix pass's own budget, spent
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    assert night(state, keeper, today, monkeypatch) == 0  # 2 probes: one group seen
    cfg = caretaker.config(state.db)
    card = caretaker.preview_card(state.db, cfg, today * 86400 + 4 * HOUR)
    assert card["title"].startswith("So far it would set aside 1 copy") and "still looking" in card["note"]
    assert night(state, keeper, today + 1, monkeypatch) == 0  # the rest seen: swept, nothing acts yet
    assert all(f["path"].is_file() for f in files.values())
    assert caretaker.preview_card(state.db, cfg, (today + 1) * 86400 + 4 * HOUR)["title"].startswith(
        "Tonight it would set aside 2 copies")
    monkeypatch.setattr(caretaker, "PLAN_PROBES_PER_NIGHT", 240)
    assert night(state, keeper, today + 2, monkeypatch) == 2
    # the window closing mid-look
    state2 = make_state(tmp_path / "late")
    arrival_and(state2, monkeypatch, "Arrival.2016", "Kilnfire.1995")
    late = gated_keeper(state2)
    calls = iter([True, False])

    async def closing(cfg: dict[str, Any]) -> bool:
        return next(calls, False)

    monkeypatch.setattr(late, "_still", closing)
    night(state2, late, today, monkeypatch)
    assert caretaker._preview(state2.db)["swept"] is False


def test_a_shown_copy_whose_file_changed_is_shown_again_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: the copy shown changed on disk after the preview (another size): night 2 shows it again instead of acting;
    night 3 acts."""
    state = make_state(tmp_path)
    files = arrival_and(state, monkeypatch, "Arrival.2016")
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    night(state, keeper, today, monkeypatch)
    small = checked_again(state, files["Arrival.2016"]["rel"], 1200)
    assert night(state, keeper, today + 1, monkeypatch) == 0 and small["path"].is_file()
    assert night(state, keeper, today + 2, monkeypatch) == 1 and not small["path"].exists()


def test_the_plan_and_the_probes_survive_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S1: night 2 after a restart acts on night 1's preview without probing the copies again."""
    state = make_state(tmp_path)
    files = arrival_and(state, monkeypatch, "Arrival.2016")
    read = probes(monkeypatch, {f"Arrival.2016.{q}.mkv": {"tier": int(q[:-1]), "audio": ["en"]}
                                for q in ("1080p", "720p")})
    today = int(time.time() // 86400)
    night(state, gated_keeper(state), today, monkeypatch)
    assert len(read) == 2
    assert night(state, gated_keeper(state), today + 1, monkeypatch) == 1  # a new Caretaker: a restart
    assert len(read) == 2 and not files["Arrival.2016"]["path"].exists()


def test_a_look_that_found_nothing_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    probes(monkeypatch, {})
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    today = int(time.time() // 86400)
    night(state, gated_keeper(state), today, monkeypatch)
    card = caretaker.preview_card(state.db, caretaker.config(state.db), today * 86400 + 5 * HOUR)
    assert card["title"] == "It looked through the library: nothing to set aside or fix." and card["items"] == []


def test_a_remux_original_whose_download_went_is_never_called_deletable(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """S2: a failed remux whose original lands in the holding folder after its download was removed, the library place
    empty: that file is the film's only copy. A writable root renames it back; otherwise the row says to move it back,
    never to delete it, and it isn't counted as space to free."""
    state = make_state(tmp_path)
    row = add_file(state, "Arrival.2016.1080p.mkv", 3000)
    action = caretaker._record(state.db, "remux", "failed", {**row, "root_index": 0, "rel_path": row["rel"],
                                                             "kind": "video", "size": 3000},
                               stamp={"via": "qbit", "hash": "c" * 40, "save_path": "/downloads"})
    hold = state.root / caretaker._hold_rel(action, row["rel"])
    hold.parent.mkdir(parents=True)
    row["path"].rename(hold)
    asyncio.run(caretaker.settle(state))
    assert row["path"].is_file() and caretaker._action(state.db, action)["state"] == "failed"
    caretaker._update(state.db, action, state="failed")
    row["path"].rename(hold)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    asyncio.run(caretaker.settle(state))
    said = caretaker.lately(state.db)[0][0]["said"]
    assert caretaker._action(state.db, action)["state"] == "lost"
    assert "only copy: move it from" in said and "delete" not in said
    assert caretaker.space(state.db, 14)["lost_bytes"] == 0


def test_a_set_aside_that_ends_lost_frees_its_library_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S3: a slow set-aside whose download is removed before it lands ends lost; its library row goes and its resume
    points move to the kept copy, as a set-aside's do."""
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 1.0)
    torrent = download("Arrival.2016.720p.mkv")
    state = make_state(tmp_path, [torrent])
    big = add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('a', ?, 5734, 6000, ?)", (small["id"], time.time() - 2 * 86400))  # finished (#87 partway rule)
    probes(monkeypatch, ARRIVAL)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    state.qbit.stall = True
    asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG))
    asyncio.run(state.qbit.delete([torrent["hash"]], delete_files=True))  # a person removes it mid-move
    state.qbit.finish()  # measured: the file lands in the holding folder anyway
    asyncio.run(caretaker.settle(state))
    assert caretaker.lately(state.db)[0][0]["state"] == "lost" and media_ids(state) == {big["id"]}
    with state.db.connect() as conn:
        assert [tuple(r) for r in conn.execute("SELECT media_id, position FROM user_playback")] == [(big["id"], 5734)]


def test_lost_rows_close_only_on_a_mounted_root_and_restore_only_the_same_file(tmp_path: Path,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's nits: an empty (unmounted) bind mount never closes a lost row as deleted; a different file now at
    the copy's place doesn't read "Put back"."""
    state, small, action = held_copy(tmp_path, monkeypatch)
    caretaker._update(state.db, action, state="lost")
    hold = state.root / caretaker._hold_rel(action, small["rel"])
    hold.rename(tmp_path / "away.mkv")
    (state.root / caretaker.HOLD_FOLDER).rename(tmp_path / "away-folder")  # the root looks empty
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "lost"
    (tmp_path / "away-folder").rename(state.root / caretaker.HOLD_FOLDER)
    small["path"].write_bytes(b"other" * 10)  # another file at its place
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "lost"



# ----- round 7 (the desk's re-review of round 6: B1 the look never finished; S1-S4; the lead's 7-night test)

ALL = {f"{n}.{q}.mkv": {"tier": int(q[:-1]), "audio": ["en"]}
       for n in ("Arrival.2016", "Kilnfire.1995", "Alien.1979") for q in ("2160p", "1080p", "720p")}


def test_a_fixable_lesser_copy_looked_at_last_still_ends_the_look(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B1, the desk's probe P1: a good 1080p and a 720p with a decode-error warning (looked at last). The look ends
    on night 1 and night 2 sets the 720p aside; it isn't remuxed first, as it is planned to go."""
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000, status="warning", issues=[issue("decode_errors", "warning")])
    probes(monkeypatch, ALL)
    monkeypatch.setattr(caretaker, "decodes_again", lambda path: True)  # day 32: the second look finds them again
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}})
    remuxed: list[str] = []

    async def remux(self: Any, row: dict[str, Any], path: Path, torrents: Any) -> int:
        remuxed.append(path.name)
        return 1

    monkeypatch.setattr(caretaker.Caretaker, "remux", remux)
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    night(state, keeper, today, monkeypatch)
    assert caretaker._preview(state.db)["swept"] is True
    assert night(state, keeper, today + 1, monkeypatch) == 1 and not small["path"].exists() and remuxed == []


def test_a_presence_flicker_never_marks_the_look_done(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """B1, the desk's probe P2: someone comes and goes mid-look; the look isn't done until a pass covers every group."""
    state = make_state(tmp_path)
    arrival_and(state, monkeypatch, "Arrival.2016", "Kilnfire.1995")
    keeper = gated_keeper(state)
    flicker = iter([True, False, True, True, True])

    async def still(cfg: dict[str, Any]) -> bool:
        return next(flicker, True)

    monkeypatch.setattr(keeper, "_still", still)
    cfg = caretaker.config(state.db)
    caretaker.planning(state.db, cfg, time.time())  # the plan exists, as the tick makes it
    asyncio.run(keeper.dedupe_pass(cfg, plan=True))
    assert caretaker._preview(state.db)["swept"] is False


def test_a_change_shown_tonight_never_runs_tonight_even_if_the_window_moves(tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """S1, the lead's decision: shown at 03:00 in a 02:00-06:00 window, the window moves to 03:00-07:00; a tick at 06:30
    the same night changes nothing (12 h at least); the next night acts."""
    state = make_state(tmp_path)
    files = arrival_and(state, monkeypatch, "Arrival.2016")
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    night(state, keeper, today, monkeypatch)
    caretaker.save(state.db, "en", {"quiet": {"start": 3, "hours": 4}})
    assert night(state, keeper, today, monkeypatch, at=6.5 * HOUR) == 0 and files["Arrival.2016"]["path"].is_file()
    assert night(state, keeper, today + 1, monkeypatch, at=4 * HOUR) == 1


def test_a_keeper_that_changed_after_the_preview_is_shown_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S2: shown "would keep the 1080p"; the 1080p goes and a 2160p arrives. Night 2 sets nothing aside and shows
    "would keep the 2160p"; night 3 acts."""
    state = make_state(tmp_path)
    files = arrival_and(state, monkeypatch, "Arrival.2016")
    probes(monkeypatch, ALL)
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    night(state, keeper, today, monkeypatch)
    with state.db.connect() as conn:
        conn.execute("DELETE FROM media WHERE rel_path = 'Arrival.2016.1080p.mkv'")
    (state.root / "Arrival.2016.1080p.mkv").unlink()
    add_file(state, "Arrival.2016.2160p.mkv", 9000)
    assert night(state, keeper, today + 1, monkeypatch) == 0 and files["Arrival.2016"]["path"].is_file()
    card = caretaker.preview_card(state.db, caretaker.config(state.db), (today + 1) * 86400 + 4 * HOUR)
    assert card["items"] == ["Arrival (2016) · would keep the 2160p copy · 0.0 GB"]
    assert night(state, keeper, today + 2, monkeypatch) == 1


def test_a_fix_leaves_the_card_once_done_and_a_repeat_is_shown_again(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """S3: after a gated fix runs, the card no longer offers it; a second "get another copy" after REPLACE_AGAIN_DAYS
    is shown first, never run at once."""
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000, status="bad", issues=[issue("truncated")])
    probes(monkeypatch, ALL)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}, "auto_dedupe": False})
    asked: list[str] = []

    async def replace(self: Any, row: dict[str, Any]) -> int:
        asked.append(str(row["rel_path"]))
        return caretaker._record(state.db, "replace", "queued", row, detail="another copy")

    monkeypatch.setattr(caretaker.Caretaker, "replace", replace)
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    night(state, keeper, today, monkeypatch)
    cfg = caretaker.config(state.db)
    assert caretaker.preview_card(state.db, cfg, today * 86400 + 4 * HOUR)["title"] == "Tonight it would fix 1 file · Review"
    night(state, keeper, today + 1, monkeypatch)
    assert asked == ["Arrival.2016.1080p.mkv"]
    assert caretaker.preview_card(state.db, cfg, (today + 1) * 86400 + 4 * HOUR)["title"] == "“Remove extra copies” is off."
    with state.db.connect() as conn:
        conn.execute("UPDATE caretaker_actions SET at = at - 8 * 86400")  # REPLACE_AGAIN_DAYS later
    night(state, keeper, today + 9, monkeypatch)
    assert asked == ["Arrival.2016.1080p.mkv"]  # shown first
    night(state, keeper, today + 10, monkeypatch)
    assert len(asked) == 2


def test_no_look_is_claimed_while_remove_extra_copies_is_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S4: with "Remove extra copies" off nothing looked at the copies; the card says it is off, never "looked
    through the library: nothing"."""
    state = make_state(tmp_path)
    arrival_and(state, monkeypatch, "Arrival.2016")
    caretaker.save(state.db, "en", {"auto_dedupe": False, "auto_fix": False})
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    night(state, keeper, today, monkeypatch)
    card = caretaker.preview_card(state.db, caretaker.config(state.db), today * 86400 + 4 * HOUR)
    assert card["title"] == "“Remove extra copies” is off." and "looked" not in card["title"]
    assert not caretaker._preview(state.db)["swept"]


def test_seven_nights_every_action_was_shown_first_with_both_copies_unchanged(tmp_path: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead's class test: seven nights, the quiet window drifting each night; a new duplicate on night 3; a keeper
    upgraded on night 4; "Remove extra copies" off on night 5 and back on for night 6. Every night, every copy set aside
    was shown on an earlier night with the same fingerprint for it and for the copy kept, and the card lists exactly
    the copies still planned."""
    state = make_state(tmp_path)
    arrival_and(state, monkeypatch, "Arrival.2016")
    probes(monkeypatch, ALL)
    keeper, today = gated_keeper(state), int(time.time() // 86400)
    starts = [2, 3, 3, 4, 2, 1, 3]
    shown: list[dict[str, tuple[Any, ...]]] = []  # end of each night: key -> (print, keeper, keeper print)

    def prints() -> dict[str, list[Any]]:
        with state.db.connect() as conn:
            return {f"0/{r[0]}": [int(r[1]), float(r[2])] for r in conn.execute("SELECT rel_path, size, mtime FROM media")}

    for n, start in enumerate(starts):
        if n == 2:
            arrival_and(state, monkeypatch, "Kilnfire.1995")
            probes(monkeypatch, ALL)
        if n == 3:  # Kilnfire's kept copy is upgraded: the 1080p goes, a 2160p comes
            with state.db.connect() as conn:
                conn.execute("DELETE FROM media WHERE rel_path = 'Kilnfire.1995.1080p.mkv'")
            (state.root / "Kilnfire.1995.1080p.mkv").unlink()
            add_file(state, "Kilnfire.1995.2160p.mkv", 9000)
        if n == 4:
            caretaker.save(state.db, "en", {"auto_dedupe": False})
        if n == 5:
            caretaker.save(state.db, "en", {"auto_dedupe": True})
        caretaker.save(state.db, "en", {"quiet": {"start": start, "hours": 4}})
        before, held_before = prints(), {r["id"] for r in caretaker.lately(state.db, 99)[0] if r["kind"] == "dedupe"}
        day = today + n
        for at in (start + 1, start + 3.5):
            night(state, keeper, day, monkeypatch, at=at * HOUR)
        acted = [r for r in caretaker.lately(state.db, 99)[0] if r["kind"] == "dedupe" and r["id"] not in held_before]
        now_prints = prints()
        for action in acted:
            key = f"0/{caretaker._action(state.db, action['id'])['rel_path']}"
            earlier = [s[key] for s in shown if key in s]
            assert earlier, f"night {n + 1}: {key} set aside without being shown"
            loser_print, keeper_key, keeper_print = earlier[-1]
            assert loser_print == before[key], f"night {n + 1}: {key} changed since shown"
            assert now_prints.get(keeper_key) == keeper_print, f"night {n + 1}: its kept copy changed since shown"
        if n == 4:
            assert acted == []  # off
        found = caretaker._preview(state.db)
        shown.append({e["key"]: (e["print"], e["keeper"], e["keeper_print"]) for e in found["copies"]})
        card = caretaker.preview_card(state.db, caretaker.config(state.db), day * 86400 + (start + 3.6) * HOUR)
        planned = [e["label"] for e in found["copies"]]
        if planned:
            assert [i.split(" · ")[0] for i in card["items"]] == planned
        else:
            assert card is None or card["items"] == []
    assert not (state.root / "Arrival.2016.720p.mkv").exists() and not (state.root / "Kilnfire.1995.720p.mkv").exists()
