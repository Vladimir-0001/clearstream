"""The Library caretaker (day 31): the library keeps itself playable and tidy, with no one asking.
docs/LIBRARY-CARETAKER.md has the whole design; in short:

- **Quiet hours.** Every hour the app notes whether anyone was active (a presence bit, never who or what), per hour
  of the day, decayed so the last few weeks count; the first start reads the last four weeks of play times. The four
  hours least used are the quiet hours (03:00-07:00 in the household's time until a week is known), or the
  administrator's own. Repairs, new copies and tidying run only
  then, and only while nobody watches (``health.busy``).
- **Copies that skip or jump** (``repair_plan``): from Library health's own results and the spots players reported.
  Picture or sound that is missing can't be repaired from the file: another copy is fetched (``replace``). A file whose
  data is all there but whose timestamps or index are broken (a few decode errors, players skipping, timestamps going
  backwards: ``timestamps``) is remuxed losslessly (``remux``: FFmpeg copies every stream into a fresh container),
  checked again, and swapped in only when the check is no worse.
- **Duplicates** (``dedupe_pass``): copies of the same film or episode (the same name and year, or show, season and
  episodes, and about the same length) are ranked by the administrator's order, by default complete, then the higher
  resolution, then the household's languages (audio or full subtitles), then the smaller file (``rank``). The others
  are set aside.
- **Set aside, never deleted at once** (``set_aside``): the cleanup rule (ROADMAP Lead decisions 2026-11-28, "No
  automatic clean-up deletes a file the library points at") holds. A copy leaves the library by moving to the root's
  own ``.clearstream-removed`` folder (the indexer skips dot folders), its library row goes (its resume points move to
  the copy kept), and Settings offers Undo for ``keep_days`` (14); then ``purge`` deletes it. Round 2 (``_route``): a
  file that a finished download lists alone is moved there by qBittorrent (``set_location``: production mounts
  /downloads read-only in the app, and the download keeps pointing at its file); any other file is renamed by the
  app, on a writable root's own disk only. Undo moves it back the same way, and leaves that file alone from then on.
- **Never what someone is watching** (``kept_because``): no copy that is playing, was played in the last 6 hours, is
  in a download still running or in a season pack, changed on disk since its check, or is the same file as the copy
  kept (nested roots, a hard link).

Privacy (SECURITY.md "Day 31: the Library caretaker"): the caretaker is the administrator's; members' API answers are
403. Quiet hours keep 24 counters of hours with anyone present, the same whichever account was present; nothing else
of any account is read but the resume points it moves with their copy.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import errno
import json
import logging
import math
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
import time
import traceback
from collections.abc import Collection
from pathlib import Path, PurePosixPath
from typing import Any

from app import health, jobs, releases, saves, titlepick
from app.indexer import FAILED_RECHECK, HOLD_FOLDER
from app.qbit import QbitUnavailable

log = logging.getLogger("clearstream.caretaker")

CONFIG_KEY = "caretaker:config"
QUIET_KEY = "caretaker:quiet"
# the default order of what counts as better. Day 31 (the lead, after production's first look): at the same resolution
# and languages, more picture data per minute beats a smaller file (a 3.5 GB and a 1.2 GB 1080p copy aren't the same
# quality). A stored order without "picture" is invalid, so its default.
ORDER = ("complete", "quality", "language", "picture", "smaller")
KEEP_DAYS = (1, 90)  # the range Settings offers; 14 by default
DEFAULTS: dict[str, Any] = {"enabled": True, "auto_fix": True, "auto_dedupe": True, "keep_days": 14,
                            "order": list(ORDER), "quiet": None, "prefer": "balanced", "prefer_language": True,
                            "utc_offset": None}

QUIET_HOURS = 4  # the length of the learned window
DEFAULT_START = 3  # local hour, until LEARN_DAYS are known
LEARN_DAYS = 7
DECAY = 27 / 28  # once a day: the last four weeks count most
SEED_DAYS = 28  # history read once at the first start

TICK = 300.0  # how often the loop looks (seconds)
LOCKED_RETRY = 30.0  # #102: a pass a busy database stopped looks again this soon, not a whole TICK later
LOCKED_STREAK = 3  # #102 R1: this many locked passes in a row: back to TICK, one ERROR a pass (static-dev health)
STARTUP_DELAY = 180.0
RECENT_SECONDS = 6 * 3600.0  # a copy played this recently is left for another night
PAUSE_SECONDS = 5.0
REPLACE_AGAIN_DAYS = 7  # a file another copy was fetched for isn't asked again before
REPLACES_PER_NIGHT = 1
ACTIONS_PER_TICK = 3
PROBES_PER_TICK = 20  # round 2 (S4): ffprobes of the timestamp look a tick, and ...
PROBES_PER_NIGHT = 120  # ... a night, dedupe's included: the first night no longer reads the whole library
MOVE_WAIT = 300.0  # qBittorrent moves a file in the background: how long to wait for it
UNDO_WAIT = 20.0  # round 4: an Undo's own wait (a request; Cloudflare gives up at 100 s); settle finishes the rest
LATELY = 8
REMUX_FORMATS = {".mkv": "matroska", ".mp4": "mp4", ".m4v": "mp4", ".webm": "webm"}
REMUX_MB_PER_SECOND = 20  # a remux copies the file: its timeout grows with it

# Why a copy stayed that may pass by tomorrow: its group is looked at again (round 3, S-d).
PASSING = {"playing", "downloads unknown", "still downloading", "changed since its check", "not downloaded yet",
           "someone is partway through"}
NOT_DOWNLOADED = "not downloaded yet"  # day 31 (the merge desk): ``health.not_downloaded``, never acted on

# Library health's issue codes: picture or sound that isn't in the file (another copy), and what a remux can fix.
NO_VIEWER = ""  # a viewer no account is named: ``health._played_spots`` then returns only the confirmed spots

LOST = {"empty", "unreadable", "no_duration", "truncated", "too_small", "no_video", "no_audio", "audio_ends",
        "video_ends", "audio_gap", "video_gap", "decode_errors", "wrong_colours"}  # day 45: Dolby Vision only


# ----- settings


def config(db: Any) -> dict[str, Any]:
    """The caretaker's settings: ``DEFAULTS`` with the administrator's changes; a stored value that no longer fits
    is its default."""
    try:
        stored = json.loads(db.get_setting(CONFIG_KEY) or "{}")
    except ValueError:
        stored = {}
    out = dict(DEFAULTS)
    for key, value in (stored if isinstance(stored, dict) else {}).items():
        with contextlib.suppress(ValueError):
            out[key] = _valid(key, value)
    return out


def _valid(key: str, value: Any) -> Any:
    """``value`` for setting ``key``, or ValueError."""
    if key in ("enabled", "auto_fix", "auto_dedupe", "prefer_language"):
        if isinstance(value, bool):
            return value
    elif key == "keep_days":
        if isinstance(value, int) and not isinstance(value, bool) and KEEP_DAYS[0] <= value <= KEEP_DAYS[1]:
            return value
    elif key == "order":
        if isinstance(value, list) and sorted(value) == sorted(ORDER):
            return list(value)
    elif key == "quiet":
        if value is None:
            return None
        if (isinstance(value, dict) and set(value) == {"start", "hours"}
                and all(isinstance(v, int) and not isinstance(v, bool) for v in value.values())
                and 0 <= value["start"] < 24 and 1 <= value["hours"] <= 12):
            return {"start": value["start"], "hours": value["hours"]}
    elif (key == "prefer" and value in releases.PREFERENCES) or (key == "utc_offset" and (value is None or (
            isinstance(value, int) and not isinstance(value, bool) and -720 <= value <= 840))):
        return value
    raise ValueError(key)


def save(db: Any, household: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Apply the administrator's changes (ValueError naming a setting that doesn't fit, nothing kept) and return
    the settings. The Get & play preferences take effect at once (``apply``)."""
    current = config(db)
    before = dict(current)
    for key, value in changes.items():
        if key not in DEFAULTS:
            raise ValueError(key)
        current[key] = _valid(key, value)
    db.set_setting(CONFIG_KEY, json.dumps(current))
    turned_on = [kind for kind, key in (("dedupe", "auto_dedupe"), ("fix", "auto_fix"))
                 if current[key] and not before[key]]
    if turned_on:  # round 7 (the desk's nit): shown again before it acts
        reshow(db, turned_on, time.time())
    apply(current, household)
    return current


def apply(cfg: dict[str, Any], household: str) -> None:
    """Hand the Get & play preferences to the copy ranking (``releases.prefer``)."""
    releases.prefer(cfg["prefer"], household if cfg["prefer_language"] else None)


# ----- quiet hours (presence only: 24 counters, never an account, a title or a time of its own)


def _quiet_state(db: Any) -> dict[str, Any]:
    try:
        raw = json.loads(db.get_setting(QUIET_KEY) or "{}")
    except ValueError:
        raw = {}
    ok = isinstance(raw, dict) and all(isinstance(raw.get(k), list) and len(raw[k]) == 24 for k in ("active", "seen"))
    return raw if ok else {"active": [0.0] * 24, "seen": [0.0] * 24, "day": None, "hour": None, "present": False}


def seed(db: Any, now: float | None = None) -> bool:
    """At the first start, learn from the history the app already keeps: each hour of the last ``SEED_DAYS`` in which
    a player started or saved a position counts as one hour with someone present. Only the times are read. False
    when quiet hours were learned already."""
    now = time.time() if now is None else now
    if db.get_setting(QUIET_KEY):
        return False
    since = now - SEED_DAYS * 86400
    with db.connect() as conn:
        times = [float(r[0]) for r in conn.execute("SELECT at FROM player_starts WHERE at >= ?", (since,))]
        times += [float(r[0]) for r in conn.execute("SELECT updated_at FROM user_playback WHERE updated_at >= ?",
                                                    (since,))]
    hours = {int(t // 3600) for t in times}
    state = _quiet_state(db)
    if hours:
        days = max(1, math.ceil((now - min(times)) / 86400))
        state["seen"] = [float(days)] * 24
        for hour in hours:
            state["active"][hour % 24] += 1.0
    state.update(day=int(now // 86400), hour=int(now // 3600), present=False)
    db.set_setting(QUIET_KEY, json.dumps(state))
    return True


def note(db: Any, present: bool, now: float | None = None) -> None:
    """Note whether anyone is active now. An hour counts once (present or not) when the next one starts; at each new
    day every count decays by ``DECAY``."""
    now = time.time() if now is None else now
    state = _quiet_state(db)
    hour, day = int(now // 3600), int(now // 86400)
    if state.get("hour") is not None and state["hour"] != hour:
        last = int(state["hour"]) % 24
        state["seen"][last] += 1.0
        state["active"][last] += 1.0 if state.get("present") else 0.0
        state["present"] = False
    if state.get("day") is not None and state["day"] != day:
        factor = DECAY ** max(1, day - int(state["day"]))
        state["active"] = [round(v * factor, 4) for v in state["active"]]
        state["seen"] = [round(v * factor, 4) for v in state["seen"]]
    state.update(hour=hour, day=day, present=bool(state.get("present")) or present)
    db.set_setting(QUIET_KEY, json.dumps(state))


def window(active: list[float], seen: list[float], hours: int = QUIET_HOURS,
           default: int = DEFAULT_START) -> tuple[int, bool]:
    """(first hour, learned): the ``hours`` in a row (around midnight too) with the lowest share of hours anyone was
    present, the one nearest ``default`` among equals; ``default`` itself until every hour was seen on
    ``LEARN_DAYS``. Hours as the counters keep them (UTC)."""
    if min(seen) < LEARN_DAYS:
        return default % 24, False
    share = [a / s if s else 1.0 for a, s in zip(active, seen, strict=True)]

    def cost(start: int) -> tuple[float, int]:
        return (round(sum(share[(start + i) % 24] for i in range(hours)), 6),
                min((start - default) % 24, (default - start) % 24))

    return min(range(24), key=cost), True


def quiet(db: Any, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """The quiet hours, in UTC hours: ``start``, ``hours``, ``learned`` (False: the default), ``override`` (the
    administrator's own), ``days`` (how much was seen). The default is 03:00 in the household's time: the container
    runs on UTC (production's TZ is Etc/UTC), so the administrator's browser gives its offset once (``utc_offset``,
    minutes east of UTC; Settings' card sends it the first time it opens)."""
    cfg = cfg or config(db)
    state = _quiet_state(db)
    days = int(min(state["seen"]))
    if cfg["quiet"]:
        return {"start": cfg["quiet"]["start"], "hours": cfg["quiet"]["hours"], "learned": False, "override": True,
                "days": days}
    start, learned = window(state["active"], state["seen"], QUIET_HOURS,
                            DEFAULT_START - math.floor((cfg["utc_offset"] or 0) / 60 + 0.5))  # as JS Math.round
    return {"start": start, "hours": QUIET_HOURS, "learned": learned, "override": False, "days": days}


def in_window(start: int, hours: int, now: float) -> bool:
    return (int(now // 3600) - start) % 24 < hours


# ----- what to do with one file


def repair_plan(result: dict[str, Any], spots: int = 0, remuxed: bool = False, suffix: str = ".mkv",
                timestamps_bad: bool = False) -> str | None:
    """What to do with a file, from its Library health result, the spots players reported (``spots``), whether the
    caretaker remuxed it already, its extension and the timestamp look (``timestamps``): "replace" (another copy:
    picture or sound is missing), "remux" (the data is there but players skip or jump), or None. Warnings about a
    second soundtrack or the credits' silence don't make a film skip, and change nothing."""
    issues = result.get("issues") or []
    lost = [i for i in issues if i.get("severity") == "bad" and i.get("code") in LOST]
    if lost or result.get("status") == "unreadable":
        return "replace"
    glitches = timestamps_bad or spots > 0 or any(
        i.get("code") == "decode_errors" or i.get("code") == "played_damage" for i in issues)
    if not glitches:
        return None
    if remuxed or suffix.lower() not in REMUX_FORMATS:
        return "replace"
    return "remux"


def timestamps(path: Path, duration: float) -> bool:
    """True when the first video stream's timestamps look broken: at 10, 50 and 90 % its packets' decode times go
    backwards, or packets carry no time at all, so a player seeking there jumps. A bounded read at low priority."""
    for fraction in health.SAMPLE_POINTS:
        at = max(0.0, duration * fraction)
        run = health._run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "v:0",
                           "-read_intervals", f"{at:.3f}%+{health.SAMPLE_SECONDS:.0f}", "-show_entries",
                           "packet=dts", "-of", "csv=p=0", "--", str(path)], health._timeout(path, 30.0))
        if run.returncode != 0:
            raise health.CheckFailed("the timestamps could not be read")
        if broken_times(run.stdout.splitlines()):
            return True
    return False


def broken_times(lines: list[str]) -> bool:
    """ffprobe's packet lines, each a decode time ("126000", "126000," on FFmpeg 5.1, "N/A" for none; blank lines
    between): a time going backwards, or more than a few packets with none. Matroska's first packets after a seek
    carry no decode time until its B-frames are known (FFmpeg 4.4 and 5.1 alike), so only those after the first timed
    one count."""
    last, missing = -math.inf, 0
    for line in lines:
        dts = line.strip().split(",")[0]
        if not dts:
            continue
        try:
            value = float(dts)
        except ValueError:
            missing += last > -math.inf
            continue
        if value < last:
            return True
        last = value
    return missing > 3


# ----- duplicates

_YEAR = re.compile(r"(?:19|20)\d\d")


def copy_key(rel_path: str, kind: str) -> tuple[str, str, int | None, tuple[int, ...]] | None:
    """Which film or episode a library file is: ("movie", name, None, ()) with its year in the name, or ("series",
    show, season, episodes). None when the name doesn't say enough to be sure (a film without a year, a film only its
    folder names, an episode of no known show)."""
    from app.watch import copy_key as key  # bugfinder #87: it lives where the copies are matched

    return key(rel_path, kind)


def tier(width: int, height: int) -> int:
    """A picture's resolution class, by width or height (a 2.39:1 1080p is 1920x800): 2160, 1080, 720 or 480."""
    return max(2160 if width >= 3200 else 1080 if width >= 1700 else 720 if width >= 1100 else 480,
               2160 if height >= 1600 else 1080 if height >= 900 else 720 if height >= 600 else 480)


def rank(copies: list[dict[str, Any]], order: Collection[str] = ORDER,
         wanted: Collection[str] = ("en",)) -> list[dict[str, Any]]:
    """The copies best first, by ``order`` (``ORDER``'s names): ``complete`` (a whole file), ``quality`` (``tier``),
    ``language`` (how many of the household's languages, ``wanted``, it has as audio or full subtitles), ``picture``
    (more data per second), ``smaller``. The library's id breaks a last tie, so the answer never depends on the order
    given."""
    def key(c: dict[str, Any]) -> tuple[Any, ...]:
        parts = {"complete": not c["complete"], "quality": -int(c["tier"]), "language": -_spoken(c, wanted),
                 "picture": -_rate(c), "smaller": int(c["size"])}
        return (*(parts[name] for name in order), int(c["media_id"]))

    return sorted(copies, key=key)


def _rate(c: dict[str, Any]) -> float:
    """A copy's data per second (its size over its length; its size when the length isn't known)."""
    seconds = float(c.get("duration") or 0)
    return int(c["size"]) / seconds if seconds > 0 else float(c["size"])


def _spoken(c: dict[str, Any], wanted: Collection[str]) -> int:
    """How many of the household's languages a copy has as audio or full subtitles."""
    return len(set(wanted) & (set(c["audio"]) | set(c["subtitles"])))


def same_cut(durations: list[float], series: bool) -> bool:
    """Are these the same film or episode, not another cut? Lengths within 5 % (15 % for an episode: recaps and
    credits differ more between sources) of the longest."""
    longest = max(durations)
    return longest > 0 and all(d >= longest * (0.85 if series else 0.95) for d in durations)


def probe_copy(path: Path) -> dict[str, Any]:
    """A copy's picture size and soundtrack languages, from its header (an ffprobe at low priority)."""
    from app import language

    run = health._run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
                       "-show_streams", "--", str(path)], health._timeout(path, health.PROBE_TIMEOUT))
    try:
        streams = json.loads(run.stdout or "{}").get("streams") or []
    except ValueError:
        streams = []
    if run.returncode != 0 or not streams:
        raise health.CheckFailed("the streams could not be read")
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), {})
    audio = {language.of((s.get("tags") or {}).get("language"), (s.get("tags") or {}).get("title"))
             for s in streams if s.get("codec_type") == "audio"} - {""}
    return {"tier": tier(int(video.get("width") or 0), int(video.get("height") or 0)), "audio": sorted(audio)}


# ----- the library's rows


def _current(db: Any) -> list[dict[str, Any]]:
    """Every video with a current Library health result, with that result."""
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT m.id, m.root_index, m.rel_path, m.kind, m.size, m.mtime, h.status, h.result FROM media m "  # noqa: S608
            f"JOIN media_health h ON h.media_id = m.id WHERE {health._CURRENT} AND h.version = ? "
            "AND m.kind = 'video'", (health.VERSION,)).fetchall()
    return [{**dict(r), "result": json.loads(r["result"])} for r in rows]


def _spots(db: Any) -> dict[int, int]:
    """Spots players reported, per file: those everyone may see (two accounts, or the administrator, confirmed).

    Day 32: ``_played_spots(conn)`` with no viewer is the administrator's view, every spot including one account's
    unconfirmed report (day-4 review: one account's player, a bad network or a device the frozen-picture rule
    misreads, must not warn everyone off a healthy file). The caretaker acts for everyone, so it asks as a viewer who
    reported nothing: only the confirmed spots (production 12-05: copies read as damaged on one account's report)."""
    with db.connect() as conn:
        spots = health._played_spots(conn, None, NO_VIEWER)
    return {media_id: len(found) for media_id, found in spots.items()}


SINGLE_FIXES_PER_NIGHT = 3  # fixes one account's own can't-start report may drive in a night (``_fix_spots``)


def _fix_spots(db: Any) -> tuple[dict[int, int], dict[int, bool]]:
    """What the fix pass counts (``repair_plan``): the confirmed spots per file (``_spots``), and the files one
    account alone reported as unable to start at all (a spot in the first seconds, flagged ``start``, not the sound's)
    with whether the server's own check said so (``server_start``: playback-info's press on a finished, unreadable
    file) or only a player did ("unplayable"). Day 32, the lead's rule: a household of one can't confirm anything, so
    the server's own evidence (or a file Library health already calls not ok, see ``fix_pass``) is enough for the fix
    pass; a player's word alone is a spot like any other and waits for a second account or the administrator (day 4),
    and one device that can't decode a codec never drives remuxes or replacements. Dedupe stays with ``_spots``."""
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT d.media_id, d.confirmed, d.start = 1 AND d.at_seconds <= ? AND d.sound = 0, d.server_start "  # noqa: S608
            f"FROM media_damage d JOIN media m ON {health._PLAYED_CURRENT}",
            (health.PLAYED_START_SECONDS, time.time() - health.PLAYED_KEEP_SECONDS)).fetchall()
    confirmed: dict[int, int] = {}
    single: dict[int, bool] = {}
    for media_id, sure, cannot_start, server in rows:
        if sure:
            confirmed[int(media_id)] = confirmed.get(int(media_id), 0) + 1
        elif cannot_start:
            single[int(media_id)] = single.get(int(media_id), False) or bool(server)
    return confirmed, single


def _single_fixed_lately(db: Any) -> int:
    """Fixes tonight (the last 20 hours) that one account's report alone drove (``fix_pass`` marks them ``single``)."""
    with db.connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM caretaker_actions WHERE kind IN ('remux', 'replace') AND at > ? "
                                "AND json_extract(stamp, '$.single') = 1", (time.time() - 20 * 3600,)).fetchone()[0])


def doubted(result: dict[str, Any], timestamps_bad: bool = False) -> bool:
    """Library health already doubts the picture or the flow of this file (decoding errors, a spot players reported,
    broken timestamps, any bad issue); a harmless warning (the credits' silence, a second soundtrack, no sound track)
    doesn't make one account's report enough (``fix_pass``, ``repair_plan``)."""
    return timestamps_bad or any(i.get("code") in ("decode_errors", "played_damage") or i.get("severity") == "bad"
                                 for i in result.get("issues") or [])


def groups(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The library's rows by film or episode (``copy_key``), only those with more than one copy. A file whose title
    somebody corrected is nobody's copy: its name says one thing and the person another, so none is ever offered."""
    found: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in rows:
        key = None if titlepick.of(row) else copy_key(str(row["rel_path"]), str(row["kind"]))
        if key is not None:
            found.setdefault(key, []).append(row)
    return [g for g in found.values() if len(g) > 1]


def active_media(state: Any) -> set[int]:
    """One snapshot for a whole review, including saves queued during a disk stall."""
    from app import transcode, vod

    cutoff = time.monotonic() - transcode.HLS_ACTIVE_SECONDS
    sessions = list(transcode._hls.values()) + list(vod._sessions.values())
    writer = getattr(state, "_saves", None)
    active = writer.pending_media() if writer else set()
    active.update(s.media_id for s in sessions if getattr(s, "media_id", None) and s.last_access > cutoff)
    return active


def playing(state: Any, media_id: int, now: float | None = None) -> bool:
    """Is someone watching this file, or did they lately (RECENT_SECONDS: a paused player saves nothing)?"""
    if media_id in active_media(state):
        return True
    now = time.time() if now is None else now
    with state.db.connect() as conn:
        return conn.execute("SELECT 1 FROM user_playback WHERE media_id = ? AND updated_at > ? LIMIT 1",
                            (media_id, now - RECENT_SECONDS)).fetchone() is not None


def by_path(state: Any, torrents: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Index once when checking the entire library. Include packs and downloads rooted at '.'."""
    from app.watch import download_path

    found: dict[str, list[dict[str, Any]]] = {}
    for raw in torrents:
        rel = download_path(raw, state.settings.qbit_save_path)
        if rel:
            found.setdefault(rel, []).append({**raw, "_rel": rel})
    return found


def _holders(state: Any, rel_path: str, torrents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for rel, items in by_path(state, torrents).items()
            if rel == "." or rel_path == rel or rel_path.startswith(rel + "/") for t in items]


def left_alone(db: Any) -> set[tuple[int, str]]:
    """Round 2 (B1): the files the administrator put back with Undo. Never set aside, remuxed or replaced again until
    they press "Tidy again" (``tidy_again``: the row's state goes from ``restored`` to ``cleared``)."""
    with db.connect() as conn:
        return {(int(r[0]), str(r[1])) for r in conn.execute(
            "SELECT root_index, rel_path FROM caretaker_actions WHERE state = 'restored'")}


def download_relative(state: Any, row: dict[str, Any]) -> str | None:
    """A nested root can index a download the outer root skips, for example an Extras folder."""
    index, rel = int(row["root_index"]), str(row["rel_path"])
    if not index:
        return rel
    try:
        path = (_root(state, index) / rel).resolve()
        return path.relative_to(_root(state, 0).resolve()).as_posix()
    except ValueError:
        return None  # outside the downloads tree
    except (IndexError, OSError, RuntimeError):
        return "."  # cannot establish where this file lives


def kept_because(state: Any, row: dict[str, Any], torrents: list[dict[str, Any]] | None,
                 alone: Collection[tuple[int, str]] = (), *, active: set[int] | None = None) -> str | None:
    """Why this copy must stay as it is tonight, or None. Round 2: a file put back with Undo (B1), and a file that is
    one of several in a download (a season pack, S6: the caretaker's slice 1 leaves packs alone) or in two downloads."""
    if (int(row["root_index"]), str(row["rel_path"])) in alone:
        return "put back by the administrator"
    mid = int(row["id"])
    if (mid in active if active is not None else playing(state, mid)):
        return "playing"
    rel = download_relative(state, row)
    if rel is None:
        return None
    if rel == "." or torrents is None:
        return "downloads unknown"
    holders = _holders(state, rel, torrents)
    for holder in holders:
        if holder["_rel"] == ".":
            return "download without a folder"
        if holder.get("state") == "moving" or float(holder.get("progress", 0) or 0) < 1:
            return "still downloading"
    if len(holders) > 1:
        return "in more than one download"
    if holders and holders[0]["_rel"] != rel:
        return "part of a season download"
    if holders and int(row["root_index"]) != 0:
        return "download under another root"  # never rename a downloader-owned file via the nested root
    return None


def unfinished(state: Any, row: dict[str, Any], torrents: list[dict[str, Any]] | None) -> str | None:
    """Day 31 (the merge desk's fix, the lead's rule): why this copy isn't a whole file yet, or None. Never downloaded
    (sparse on disk: a season pack's other episodes, a download that stopped; ``health.not_downloaded``), or in a
    download qBittorrent hasn't finished, or downloads unknown (the downloads folder only). Such a copy is never
    replaced, remuxed or set aside, and never the copy kept in a group either (it would push a whole one out)."""
    if health.not_downloaded(_root(state, int(row["root_index"])) / str(row["rel_path"])):
        return NOT_DOWNLOADED
    rel = download_relative(state, row)
    if rel is None:
        return None
    if rel == "." or torrents is None:
        return "downloads unknown"
    if any(float(t.get("progress", 0) or 0) < 1 for t in _holders(state, rel, torrents)):
        return "still downloading"
    return None


def drop_not_downloaded(state: Any) -> int:
    """Day 31: take every planned change on a file never downloaded off the card, whatever the hour (the passes run
    only in the quiet hours): the copy itself, and any change that would keep it. Returns how many went."""
    found = _preview(state.db)
    if found is None:
        return 0
    gone = 0
    for kind in ("dedupe", "fix"):
        bucket = _bucket(found, kind)
        keep = []
        for entry in bucket:
            keys = [k for k in (entry.get("key"), entry.get("keeper")) if k]
            if any(_entry_not_downloaded(state, k) for k in keys):
                gone += 1
                continue
            keep.append(entry)
        bucket[:] = keep
    if gone:
        state.db.set_setting(PREVIEW_KEY, json.dumps(found))
    return gone


def _entry_not_downloaded(state: Any, key: str) -> bool:
    index, _, rel = key.partition("/")
    try:
        root = _root(state, int(index))
    except (ValueError, IndexError):
        return False
    return health.not_downloaded(root / rel)


def changed(path: Path, row: dict[str, Any]) -> bool:
    """Round 2 (S5): is the file on disk no longer the one checked (gone, not a regular file, another size or mtime)?"""
    try:
        st = os.stat(path)
    except OSError:
        return True
    return not stat.S_ISREG(st.st_mode) or st.st_size != int(row["size"]) or st.st_mtime != float(row["mtime"])


def file_key(st: os.stat_result) -> tuple[int, int]:
    """One physical file, including aliases in other library roots."""
    return st.st_dev, st.st_ino


def same_file(a: Path, b: Path) -> bool:
    """Round 2 (B2): two library rows for one file: nested roots, a folder mounted at two paths, or a hard link. Setting
    one aside would set aside the only copy (or free nothing). Unreadable counts as the same, so nothing moves."""
    try:
        x, y = os.stat(a), os.stat(b)
    except OSError:
        return True
    return file_key(x) == file_key(y)


class Leave(Exception):
    """Why a copy can't be set aside here, in Settings' words (round 2, S2): recorded once, never stops a pass."""


def _log_failure(what: str, exc: BaseException, row: dict[str, Any], **extra: Any) -> None:
    """Day 32 (the first real window's three set-asides ended "reason=AttributeError" and nothing else): the exception
    class (``reason``), an OS error's errno name (``errno``) and the media id, and nothing else from the exception.
    **Safe by construction:** an exception's message can hold any file's name or path (spaces and all), so no free text
    from it is logged. At debug, where it came from: the last four frames as ``file:line function`` (source code's own
    names, never the message, a source line or a value)."""
    media_id = row.get("media_id", row.get("id"))
    code = {"errno": errno.errorcode.get(exc.errno, "OSError")} if isinstance(exc, OSError) and exc.errno else {}
    log.info(what, extra={"media_id": media_id, **extra, "reason": type(exc).__name__, **code})
    if log.isEnabledFor(logging.DEBUG):
        frames = traceback.extract_tb(exc.__traceback__)[-4:]
        trace = " <- ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(frames))
        log.debug("caretaker failure trace", extra={"media_id": media_id, "what": what, "trace": trace})


def _writable(root: Path) -> bool:
    try:
        return os.access(root, os.W_OK) and not os.statvfs(root).f_flag & os.ST_RDONLY
    except OSError:
        return False


def _route(state: Any, row: dict[str, Any], torrents: list[dict[str, Any]] | None) -> tuple[str, dict[str, Any]]:
    """How this copy leaves the library (round 2, S2): a file a finished download lists alone is moved by qBittorrent
    itself ("qbit": it can write where the app may not, production mounts /downloads read-only in the app, and its
    download keeps pointing at the file); any other file is renamed by the app ("rename"), only on a writable root and
    the root's own disk. Returns (route, the stamp to keep). Raises Leave."""
    root = _root(state, int(row["root_index"]))
    _own_folder(root / HOLD_FOLDER)
    rel = download_relative(state, row)
    holders = _holders(state, rel, torrents or []) if rel is not None else []
    if rel is not None and (rel == "." or torrents is None or (holders and int(row["root_index"]) != 0)):
        raise Leave("This copy may belong to a download.")
    if holders:  # kept_because: one finished single-file download
        return "qbit", {"via": "qbit", "hash": str(holders[0]["hash"]),
                        "save_path": str(holders[0].get("save_path") or state.settings.qbit_save_path)}
    if not _writable(root):
        raise Leave("The library folder is read-only to Static, so this copy can’t be set aside here.")
    try:
        if os.stat(root / str(row["rel_path"])).st_dev != os.stat(root).st_dev:
            raise Leave("This copy is on another disk than its library folder, so it can’t be set aside here.")
    except OSError as exc:
        raise Leave("This copy can’t be read right now.") from exc
    return "rename", {"via": "rename"}


async def _qbit_move(state: Any, info_hash: str, location: str, arrives: Path, leaves: Path,
                     wait: float | None = None) -> None:
    """Have qBittorrent move a download's data, and wait (``MOVE_WAIT``) until the file is at ``arrives`` and gone
    from ``leaves``, as the app sees them. The disk decides, not qBittorrent's answer: measured on qBittorrent 5.1.0
    (round 4, the Jetson; docs/LIBRARY-CARETAKER.md "Round 4"), a running move reports state ``moving`` with the OLD
    ``save_path``/``content_path`` until it ends; a move to another disk grows the new file while the old stays whole,
    and the old goes only at the end."""
    await state.qbit.set_location([info_hash], location)
    deadline = time.monotonic() + (MOVE_WAIT if wait is None else wait)
    while time.monotonic() < deadline:
        if await asyncio.to_thread(arrives.is_file) and not await asyncio.to_thread(leaves.exists):
            return
        await asyncio.sleep(1.0)
    raise TimeoutError("qBittorrent didn’t move the file in time")


def _own_folder(*folders: Path) -> None:
    """A copy set aside stays inside its library: a holding folder that is a link leads somewhere else."""
    if any(folder.is_symlink() for folder in folders):
        raise Leave("The holding folder is a link to somewhere else, so this copy can’t be set aside here.")


async def _move(state: Any, stamp: dict[str, Any], src: Path, dst: Path, location: str,
                wait: float | None = None) -> None:
    """Move one copy from ``src`` to ``dst`` by its route; ``location``: qBittorrent's folder for ``dst``."""
    if dst.parent.parent.name == HOLD_FOLDER:  # into the holding folder; an Undo goes back to the library
        await asyncio.to_thread(_own_folder, dst.parent.parent, dst.parent)
    if stamp.get("via") == "qbit":
        await _qbit_move(state, str(stamp["hash"]), location, dst, src, wait)
    else:
        await asyncio.to_thread(_rename, src, dst)


def _hold_location(state: Any, action: int, stamp: dict[str, Any] | None = None) -> str:
    return f"{str(state.settings.qbit_save_path).rstrip('/')}/{HOLD_FOLDER}/{_slot(stamp, action)}"


def _root(state: Any, root_index: int) -> Path:
    return Path(state.settings.media_roots[root_index])


def _label(row: dict[str, Any]) -> str:
    from app.display import display_title, episode_short
    from app.routers.library import file_identity
    from app.watch import file_episodes

    sort, name, year = file_identity({"rel_path": str(row["rel_path"]), "kind": str(row["kind"])})
    title = display_title(name) or name
    if sort == "series":
        season, episodes = file_episodes(str(row["rel_path"]))
        if season is not None and episodes:
            return f"{title} · {episode_short(season, min(episodes), max(episodes) if len(episodes) > 1 else None)}"
    return f"{title} ({year})" if year else title


def _record(db: Any, kind: str, state: str, row: dict[str, Any], *, hold_rel: str | None = None, detail: str = "",
            stamp: dict[str, Any] | None = None) -> int:
    with db.connect() as conn:
        return int(conn.execute(
            "INSERT INTO caretaker_actions(kind, state, root_index, rel_path, hold_rel, size, label, detail, stamp, "
            "at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (kind, state, int(row["root_index"]), str(row["rel_path"]), hold_rel, int(row["size"]), _label(row),
             detail, json.dumps(stamp) if stamp is not None else None, time.time())).lastrowid or 0)


def _update(db: Any, action: int, **values: Any) -> None:
    sets = ", ".join(f"{k} = ?" for k in values)
    with db.connect() as conn:
        conn.execute(f"UPDATE caretaker_actions SET {sets} WHERE id = ?", (*values.values(), action))  # noqa: S608


def _skip_once(db: Any, row: dict[str, Any], why: str) -> None:
    """One "can't set aside here" row per file and reason (round 2, S2), never one a tick."""
    with db.connect() as conn:
        if conn.execute("SELECT 1 FROM caretaker_actions WHERE state = 'skipped' AND root_index = ? AND rel_path = ? "
                        "AND detail = ?", (int(row["root_index"]), str(row["rel_path"]), why)).fetchone():
            return
    _record(db, "dedupe", "skipped", row, detail=why)


def _kept_by_person(db: Any, row: dict[str, Any]) -> str | None:
    """Bugfinder #87 (docs/ANOTHER-COPY.md): a copy is never set aside while anyone has a place partway through it,
    whichever copy they chose; nor any copy of a title someone asked to keep two copies of
    (``watch.keep_both_copies``)."""
    from app import watch

    with db.connect() as conn:
        if watch.partway(conn, int(row["media_id"])):
            return "someone is partway through"
        key = copy_key(str(row["rel_path"]), str(row.get("kind") or "video"))
        if key is not None and json.dumps(key) in watch.kept_copies(conn):
            return "kept by choice"
    return None


def _move_progress(db: Any, old: int, new: int) -> int:
    """Each account's resume point on a copy set aside moves to the copy kept; where the account has one on both, the
    newer wins (the desk's review: ``UPDATE OR IGNORE`` dropped a newer one). Returns how many moved. Bugfinder #40
    (docs/STREAMING.md "December 23: a clock step back"): ranked as a save ranks a point against the row it would
    replace (``routers.playback._write_point``, NIT 2 of R1): both stamps on today's clock (``clock_offset``), and a
    stamp still later than now has no rank, so it doesn't replace a row stamped since, but it does replace Hide's 0
    placeholder, and a kept row later than now is replaced. Ties stay (the copy kept wins)."""
    now = time.time()
    moved, kept = saves.sql_on_today("o", "?4"), saves.sql_on_today("user_playback", "?4")  # on today's clock
    with db.connect() as conn:
        conn.execute(
            "UPDATE user_playback SET position = (SELECT o.position FROM user_playback o WHERE o.media_id = ?1 "  # noqa: S608
            "AND o.username = user_playback.username), updated_at = (SELECT o.updated_at FROM user_playback o "
            "WHERE o.media_id = ?1 AND o.username = user_playback.username), clock_offset = (SELECT o.clock_offset "
            "FROM user_playback o WHERE o.media_id = ?1 AND o.username = user_playback.username) "
            "WHERE media_id = ?2 AND EXISTS (SELECT 1 FROM user_playback o WHERE o.media_id = ?1 "
            f"AND o.username = user_playback.username AND ({moved} > {kept} OR {kept} > ?3) "
            f"AND ({moved} <= ?3 OR {kept} <= 0 OR {kept} > ?3))",
            (old, new, now, saves.clock_offset()))
        return conn.execute("UPDATE OR IGNORE user_playback SET media_id = ? WHERE media_id = ?", (new, old)).rowcount


def _resume_points(db: Any, media_id: int) -> list[list[Any]]:
    """Each account's resume point on a copy about to be set aside (``_snapshot``). Keep the verification bit too. An
    unverified point must never grant access after Undo."""
    with db.connect() as conn:
        return _snapshot(conn, media_id)


def _snapshot(conn: Any, media_id: int) -> list[list[Any]]:
    """[user, position, duration, updated_at, hidden, provisional, generation] for each point on ``media_id``. Day 41:
    ``generation`` is the account's (``users.generation``; None for the administrator, who has no row), so Undo gives
    the point back only to that same account, never to a name removed and made again since. Older stamps are shorter:
    five items (no proof of access, generation 0) or six (provisional, generation 0), as every account made before
    day 41 has generation 0."""
    return [[*r[:6], None if r[6] is None else int(r[6])] for r in conn.execute(
        "SELECT p.username, p.position, p.duration, p.updated_at, p.hidden, p.provisional, u.generation "
        "FROM user_playback p LEFT JOIN users u ON u.username = p.username WHERE p.media_id = ?", (media_id,))]


def _without_resume(raw: Any) -> str | None:
    """A stamp's JSON without its resume points (an action that can't be undone any more keeps no member data, day 32
    review); None when there is nothing to drop or it can't be read (left as it is)."""
    try:
        stamp = json.loads(raw or "{}")
    except ValueError:
        return None
    if not isinstance(stamp, dict) or "resume" not in stamp:
        return None
    del stamp["resume"]
    return json.dumps(stamp)


def _give_back_resume_points(db: Any, action: int, root_index: int, rel_path: str, admin: str) -> None:
    """Undo (day 32): the resume points the set-aside moved to the copy kept are given to the restored copy too (its
    library row is new: the set-aside deleted the old one). Only to an account that exists now (the administrator or a
    member: a deleted one's points never come back, and nor does a name created again, see
    ``security._forget_resume_points``). An account that already has a point there keeps it; one that went on watching
    the copy kept since gets that newer point, not the snapshot. One write transaction: the stamp is read again and the
    accounts checked in it, so a deletion in between wins (``delete_user`` scrubs under the same write lock). The points
    leave the stamp once given back, or when the restored copy isn't in the library (the next scan lists it: the
    points are not given then)."""
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT stamp FROM caretaker_actions WHERE id = ?", (action,)).fetchone()
        stamp = json.loads(row[0] or "{}") if row is not None else {}
        found = conn.execute("SELECT id FROM media WHERE root_index = ? AND rel_path = ?", (root_index, rel_path)
                             ).fetchone()
        if found is not None and stamp.get("resume"):
            # day 41: each member with the generation it has now; a point goes back only to the same generation
            members = {r[0]: int(r[1]) for r in conn.execute("SELECT username, generation FROM users")}
            now = {r[0]: r[1:6] for r in _snapshot(conn, int(stamp.get("kept_id") or 0))}
            rows = []
            for user, pos, dur, at, hid, *flags in stamp["resume"]:
                generation = flags[1] if len(flags) > 1 else 0
                if user != admin and (user not in members or members[user] != generation):
                    continue
                provisional = flags[0] if flags else 1  # older stamps have no proof of access
                if user in now and now[user][2] > at:
                    pos, dur, at, hid, provisional = now[user]
                rows.append((user, int(found[0]), pos, dur, at, hid, provisional))
            conn.executemany("INSERT OR IGNORE INTO user_playback(username, media_id, position, duration, updated_at, "
                             "hidden, provisional) VALUES(?,?,?,?,?,?,?)", rows)
        kept = _without_resume(row[0]) if row is not None else None
        if kept is not None:
            conn.execute("UPDATE caretaker_actions SET stamp = ? WHERE id = ?", (kept, action))
        conn.execute("COMMIT")


def _slot(stamp: dict[str, Any] | None, action_id: int) -> int:
    """The number of the holding folder an action uses: its own id, or an emptied folder it took over (``stamp``'s
    ``slot``; ``free_slot``)."""
    return int((stamp or {}).get("slot") or action_id)


def free_slot(state: Any, action_id: int) -> int:
    """The holding folder for a new action (day 32). Only qBittorrent can write in the downloads folder in production
    (mounted read-only in the app), so the empty folder a restored or purged copy leaves can't be removed by the app;
    the lowest such empty folder no live action uses is used again instead of making a folder per action."""
    root = _root(state, 0) / HOLD_FOLDER
    try:
        empty = {int(p.name) for p in root.iterdir() if p.name.isdigit() and not p.is_symlink()
                 and p.is_dir() and not any(p.iterdir())}
    except OSError:
        return action_id
    if not empty:
        return action_id
    with state.db.connect() as conn:
        rows = conn.execute("SELECT id, stamp FROM caretaker_actions WHERE state NOT IN ('purged', 'restored', "
                            "'cleared', 'skipped', 'failed') OR (state = 'failed' AND at > ?)",
                            (time.time() - FAILED_RECHECK,)).fetchall()
    used = {_slot(json.loads(r["stamp"] or "{}"), int(r["id"])) for r in rows}
    free = sorted(empty - used)
    return free[0] if free else action_id


def _hold_rel(action_id: int, rel_path: str, stamp: dict[str, Any] | None = None) -> str:
    return f"{HOLD_FOLDER}/{_slot(stamp, action_id)}/{PurePosixPath(rel_path).name}"


def _rename(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    # The library may also be written by another process. exists() followed by POSIX rename
    # overwrites anything that arrived between the two. Linux can test and move in one operation.
    if os.name == "nt":
        os.rename(src, dst)  # Windows already refuses an occupied destination.
        return
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        # A hard link claims the destination exclusively. Never unlink its public source by name.
        _discard_owned(src, _fingerprint(src.lstat()), link_to=dst)
        return
    at_fdcwd, no_replace = -100, 1
    if rename(at_fdcwd, os.fsencode(src), at_fdcwd, os.fsencode(dst), no_replace) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(dst))


def _claim(db: Any, action: int, frm: str, to: str) -> bool:
    """Round 3 (N2): move an action from state ``frm`` to ``to`` only if it is still in ``frm``; True when this caller
    won. Undo (held -> restoring) and the purge (held -> purging) each act only on a transition they won."""
    with db.connect() as conn:
        won = conn.execute("UPDATE caretaker_actions SET state = ? WHERE id = ? AND state = ?",
                           (to, action, frm)).rowcount == 1
    if won and to == "lost":
        _drop_resume(db, action)  # day 32 review: no Undo any more, so no member's resume points kept
    return won


def _moves(state: Any) -> asyncio.Lock:
    """Round 3 (N2): Undo, the purge and ``settle`` take turns (never the passes' lock: an Undo never waits behind a
    remux)."""
    return service(state).moves


def _where(state: Any, torrents: list[dict[str, Any]] | None, info_hash: str) -> str | None:
    """Where a download's file is now, as a library path ('' when qBittorrent doesn't list it; None: can't be asked,
    or it is moving: qBittorrent 5.1.0 reports a moving download's OLD place until the move ends, measured on the
    Jetson in round 4)."""
    if torrents is None:
        return None
    holder = next((t for t in torrents if str(t.get("hash", "")).lower() == info_hash.lower()), None)
    if holder is None:
        return ""
    if str(holder.get("state") or "") == "moving":
        return None
    from app.watch import download_path

    return download_path(holder, state.settings.qbit_save_path)


async def _torrents_of(state: Any) -> list[dict[str, Any]] | None:
    try:
        return list(await state.qbit.torrents())
    except Exception:  # noqa: BLE001 - qBittorrent can't be asked: later
        return None


def _aside_done(db: Any, action: int, stamp: dict[str, Any], root_index: int, rel_path: str,
                state: str = "held", *, now: float | None = None) -> None:
    """The copy is in the holding folder: the action is held (Undo), its library row goes and its resume points move
    to the copy kept (``stamp``'s ``media_id`` and ``kept_id``, kept since round 3 so ``settle`` can finish a slow
    move). Round 6 (S3): also for a set-aside that ends ``lost`` (its download removed meanwhile), so no library row
    points at the empty place and its resume points are with the kept copy."""
    media_id = stamp.get("media_id")
    if stamp.get("prune") and state == "held":
        # No surviving copy. Snapshot and delete under the same write lock as account deletion, so a
        # concurrent deletion cannot leave a forgotten person's progress in a newly created Undo stamp.
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            stamp["resume"] = _snapshot(conn, int(media_id))
            # Start retention only when Undo first becomes possible, even after a restart or a lost reply.
            held_at = max(time.time(), now or 0)
            conn.execute("UPDATE caretaker_actions SET state='held', at=?, hold_rel=?, stamp=? WHERE id=?",
                         (held_at, _hold_rel(action, rel_path, stamp), json.dumps(stamp), action))
            conn.execute("DELETE FROM media WHERE id=? AND root_index=? AND rel_path=?",
                         (media_id, root_index, rel_path))
            conn.execute("COMMIT")
        return
    if media_id is not None and stamp.get("kept_id") is not None and "resume" not in stamp and state != "lost":
        stamp["resume"] = _resume_points(db, int(media_id))  # day 32: so Undo can give them back to the restored copy
    if state == "lost":
        stamp.pop("resume", None)
    _update(db, action, state=state, hold_rel=_hold_rel(action, rel_path, stamp), stamp=json.dumps(stamp))
    if media_id is not None and stamp.get("kept_id") is not None:
        _move_progress(db, int(media_id), int(stamp["kept_id"]))
    with db.connect() as conn:  # only its own row (a removal forgets only its own files' rows)
        conn.execute("DELETE FROM media WHERE root_index = ? AND rel_path = ?", (root_index, rel_path))


def _unconfirmed_prune(kind: str, route: dict[str, Any], exc: Exception) -> bool:
    """Manual moves in either direction reconcile even with automatic care switched off."""
    return kind == "prune" and route.get("via") == "qbit" and isinstance(exc, QbitUnavailable)


async def set_aside(state: Any, row: dict[str, Any], kept: dict[str, Any] | None, reason: str,
                    torrents: list[dict[str, Any]] | None, kind: str = "dedupe") -> int:
    """Move a copy out of the library into the holding folder (Undo until it is purged), forget its library row and
    move its resume points to ``kept``. Round 2 (S2): the move comes first and is the only change to qBittorrent (a
    download keeps its file, now in the holding folder); a route that can't work raises Leave before anything moves.
    Round 3 (S-a): a qBittorrent move that outlives ``MOVE_WAIT`` stays ``moving``, and ``settle`` finishes it by the
    download's hash. Returns the action's id."""
    root = _root(state, int(row["root_index"]))
    src = root / str(row["rel_path"])
    _via, stamp = await asyncio.to_thread(_route, state, row, torrents)
    stamp |= {"media_id": int(row["id"]), "kept_id": int(kept["id"]) if kept is not None else None}
    if kind == "prune":
        stamp["prune"] = True
    if "complete" in row:  # day 32: why this copy lost, kept with the action (the row's health goes with the copy)
        stamp["verdict"] = {"set_aside": _verdict(row), "kept": _verdict(kept) if kept is not None else None}
    action = await asyncio.to_thread(_record, state.db, kind, "moving", row, detail=reason, stamp=stamp)
    if stamp.get("via") == "qbit":
        stamp["slot"] = await asyncio.to_thread(free_slot, state, action)
        await asyncio.to_thread(_update, state.db, action, stamp=json.dumps(stamp))
    try:
        await _move(state, stamp, src, root / _hold_rel(action, str(row["rel_path"]), stamp),
                    _hold_location(state, action, stamp))
    except TimeoutError:
        if stamp["via"] != "qbit":
            await asyncio.to_thread(_finish, state.db, action, "failed")
            raise
        log.info("caretaker move still under way", extra={"media_id": int(row["id"]), "action": action})
        return action
    except Exception as exc:
        # A lost reply cannot say whether the manual move started. Keep it pending until the downloader
        # and disk agree, including across an outage longer than the failed-action recheck period.
        if not _unconfirmed_prune(kind, stamp, exc):
            await asyncio.to_thread(_finish, state.db, action, "failed")
        raise
    await asyncio.to_thread(_aside_done, state.db, action, stamp, int(row["root_index"]), str(row["rel_path"]))
    log.info("caretaker set a copy aside", extra={"media_id": int(row["id"]), "action": action, "reason": reason,
                                                  "verdict": json.dumps(stamp.get("verdict"))})
    return action


def _one_decode_warning(result: dict[str, Any], spots: int, timestamps_bad: bool) -> bool:
    """Is a warning-level ``decode_errors`` (a few errors in short samples) the copy's only defect? Day 32: such a
    verdict is one probe's word, and real files give it transiently; ``decodes_again`` asks a second time."""
    if spots > 0 or timestamps_bad or result.get("status") == "unreadable":
        return False
    issues = result.get("issues") or []
    return any(i.get("code") == "decode_errors" and i.get("severity") == "warning" for i in issues) and repair_plan(
        {**result, "issues": [i for i in issues if i.get("code") != "decode_errors"]}) is None


def decodes_again(path: Path) -> bool:
    """Does a fresh Library health check of the file report decoding errors again (any severity)? Raises
    ``health.CheckFailed`` when it can't say."""
    result = health.check(path, "video")
    return result.get("status") == "unreadable" or any(
        i.get("code") == "decode_errors" for i in result.get("issues") or [])


def _verdict(copy: dict[str, Any]) -> dict[str, Any]:
    """What decided a copy's ``complete`` (day 32): the health status, its issue codes, the confirmed spots, the
    timestamp look. Codes and numbers only; deleting the copy's library row deletes its health result and spots, so
    without this nobody can say afterwards why a copy was judged not whole."""
    result = copy.get("result") or {}
    return {"complete": bool(copy.get("complete")), "status": str(copy.get("status") or result.get("status") or ""),
            "codes": sorted({str(i.get("code")) for i in result.get("issues") or []}),
            "spots": int(copy.get("spots") or 0),
            "timestamps_broken": bool((result.get("timestamps") or {}).get("broken")),
            "decode_repeat": copy.get("decode_repeat")}


def _drop_resume(db: Any, action: int) -> None:
    with db.connect() as conn:
        row = conn.execute("SELECT stamp FROM caretaker_actions WHERE id = ?", (action,)).fetchone()
        kept = _without_resume(row[0]) if row is not None else None
        if kept is not None:
            conn.execute("UPDATE caretaker_actions SET stamp = ? WHERE id = ?", (kept, action))


def _finish(db: Any, action: int, state: str) -> None:
    _update(db, action, state=state, done_at=time.time())
    if state in ("purged", "deleted", "lost"):  # day 32 review: no Undo any more, so no member's resume points kept
        _drop_resume(db, action)


class UndoError(Exception):
    """Why an Undo can't be done, in Settings' words."""


def _action(db: Any, action_id: int) -> Any:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM caretaker_actions WHERE id = ?", (action_id,)).fetchone()
    if row is None:
        raise LookupError(action_id)
    return row


DOWNLOAD_GONE = "This copy’s download was removed in the downloader, so it can’t be put back."


def _fingerprint(st: os.stat_result) -> list[int]:
    """A durable file version. An inode may be reused immediately after unlink."""
    return [*file_key(st), st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _pin_owned(path: Path, expected: list[int]) -> int:
    """Pin the verified inode across a rename. The caller closes the descriptor."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or _fingerprint(st) != expected
                or _fingerprint(path.lstat()) != expected):
            raise FileExistsError("The file changed.")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _discard_owned(path: Path, expected: list[int], *, link_to: Path | None = None) -> None:
    """Remove only a verified file, under a private name. A changed public path is never unlinked.

    Rename (and link) updates ctime on Linux. Compare all five recorded fields before the operation,
    then compare the quarantined file with the pinned descriptor, including the resulting ctime.
    The open descriptor prevents inode reuse between the two comparisons.
    """
    try:
        fd = _pin_owned(path, expected)
    except OSError:
        log.warning("caretaker left an unverified file in place")
        raise
    try:
        if link_to is not None:
            os.link(path, link_to, follow_symlinks=False)
            # The link changes ctime. Check both names against the original open file before moving one.
            linked = _fingerprint(os.fstat(fd))
            if (linked[:-1] != expected[:-1] or _fingerprint(link_to.lstat()) != linked
                    or _fingerprint(path.lstat()) != linked):
                log.warning("caretaker left a changed source after linking")
                raise FileExistsError("The file changed.")
        staged = path.with_name(f".clearstream.quarantine.{secrets.token_hex(16)}")
        # A private name on the same filesystem. Do not use the public hard-link fallback recursively.
        os.rename(path, staged)
        try:
            moved = _fingerprint(os.fstat(fd))
            if (moved[:-1] != expected[:-1] or _fingerprint(staged.lstat()) != moved
                    or (link_to is not None and _fingerprint(link_to.lstat()) != moved)):
                raise FileExistsError("The file changed.")
            staged.unlink()
        except OSError:
            try:
                _rename(staged, path)  # never overwrite an arrival at the original name
            except OSError:
                log.warning("caretaker left a file in quarantine", extra={"quarantine": staged.name})
            else:
                log.warning("caretaker put a file back instead of deleting it")
            raise
    finally:
        os.close(fd)


def _undo_target(dst: Path, kind: str, stamp: dict[str, Any]) -> list[int] | None:
    """Only a verified remux may occupy an Undo destination. A symlink counts as a conflict too."""
    try:
        st = dst.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise UndoError("Couldn’t check the library folder right now.") from exc
    if kind != "remux" or not stat.S_ISREG(st.st_mode) or stamp.get("made") != _fingerprint(st):
        raise UndoError("Another file is in its place now.")
    return _fingerprint(st)


def _prepare_undo(dst: Path, kind: str, stamp: dict[str, Any], expected: list[int] | None) -> None:
    current = _undo_target(dst, kind, stamp)
    if current is not None:
        if current != expected:
            raise UndoError("Another file is in its place now.")
        try:
            _discard_owned(dst, expected)
        except FileExistsError as exc:
            raise UndoError("Another file is in its place now.") from exc


async def undo(state: Any, action_id: int) -> dict[str, Any]:
    """Put a copy set aside back where it was, in the library again (Settings' Undo; the administrator's act), and
    leave that file alone from then on (B1, ``left_alone``). A remux's Undo puts the original back over the remuxed
    file, which goes only if it is still the one the caretaker left (``stamp``'s ``made``).

    Round 3: it runs in turn with the purge (``_moves``) and acts only once it has moved the row from ``held`` to
    ``restoring`` (N2). A qBittorrent copy is looked up first (S-b): its download gone, or no longer at the held file,
    the file is renamed back where the root is writable, else the row becomes ``lost`` (no Undo, never purged: the file
    is the downloader's now) and the answer says so. Round 4: a download that is moving is "try again" (its reported
    place is the old one), and Undo waits ``UNDO_WAIT`` at most; a longer move back stays ``restoring`` and ``settle``
    finishes it by the disk."""
    async with _moves(state):
        row = await asyncio.to_thread(_action, state.db, action_id)
        if row["state"] != "held" or not row["hold_rel"]:
            raise UndoError("This can’t be undone any more.")
        stamp = json.loads(row["stamp"] or "{}")
        root = _root(state, int(row["root_index"]))
        src, dst = root / str(row["hold_rel"]), root / str(row["rel_path"])
        if not await asyncio.to_thread(root.is_dir):
            raise UndoError("The library folder isn’t there right now.")
        route = stamp
        if stamp.get("via") == "qbit":
            where = _where(state, await _torrents_of(state), str(stamp["hash"]))
            if where is None:
                raise UndoError("The downloader is busy or can’t be reached right now. Try again in a minute.")
            if where != str(row["hold_rel"]):
                if await asyncio.to_thread(src.is_file) and await asyncio.to_thread(_writable, root):
                    route = {"via": "rename"}
                else:
                    await asyncio.to_thread(_claim, state.db, action_id, "held", "lost")
                    raise UndoError(DOWNLOAD_GONE)
        if not await asyncio.to_thread(src.is_file):
            raise UndoError("The removed copy is gone.")
        expected = await asyncio.to_thread(_undo_target, dst, row["kind"], stamp)
        if not await asyncio.to_thread(_claim, state.db, action_id, "held", "restoring"):
            raise UndoError("This can’t be undone any more.")
        try:
            # The database claim serializes caretakers, not external arrivals. Verify again before
            # telling the downloader to move or discarding a remux. A prune never unlinks dst.
            await asyncio.to_thread(_prepare_undo, dst, row["kind"], stamp, expected)
            await _move(state, route, src, dst, str(stamp.get("save_path") or ""), UNDO_WAIT)
        except (UndoError, FileExistsError) as exc:
            await asyncio.to_thread(_claim, state.db, action_id, "restoring", "held")
            raise UndoError("Another file is in its place now.") from exc
        except TimeoutError as exc:
            raise UndoError("The downloader is still moving it back. Look again in a few minutes.") from exc
        except Exception as exc:
            if _unconfirmed_prune(row["kind"], route, exc):
                # A lost reply can follow an accepted move. Keep the snapshot for reconciliation.
                raise UndoError("Couldn’t confirm the move. Look again in a few minutes.") from exc
            await asyncio.to_thread(_claim, state.db, action_id, "restoring", "held")  # settle mends an emptied place
            raise UndoError("Couldn’t put it back right now.") from exc
        await asyncio.to_thread(_restored, state, row, dst)
    log.info("caretaker undo", extra={"action": action_id})
    return dict(row) | {"state": "restored"}


def _rmdir_quietly(held: Path) -> None:
    """Remove the emptied holding folder of ``held``. Production mounts the downloads read-only in the app, where this
    can't work (qBittorrent writes there and has no way to remove a folder): one quiet line, never a failure; the
    folder is taken over by the next set-aside (``free_slot``)."""
    try:
        held.parent.rmdir()
    except OSError as exc:
        log.debug("caretaker left an empty hold folder",
                  extra={"errno": errno.errorcode.get(exc.errno or 0, "OSError")})


def _restored(state: Any, row: Any, dst: Path) -> None:
    stamp = json.loads(row["stamp"] or "{}")
    _rmdir_quietly(_root(state, int(row["root_index"])) / str(row["hold_rel"] or _hold_rel(int(row["id"]), str(
        row["rel_path"]), stamp)))
    _finish(state.db, int(row["id"]), "restored")
    try:  # the desk's nit: a failed re-index never leaves the row held (the next scan lists the file)
        state.indexer.index_file(int(row["root_index"]), dst)
    except Exception:  # noqa: BLE001
        log.info("caretaker re-index after undo failed", extra={"action": int(row["id"])})
    try:  # day 32: the resume points the set-aside moved to the copy kept
        _give_back_resume_points(state.db, int(row["id"]), int(row["root_index"]), str(row["rel_path"]),
                                 state.settings.admin_username)
    except Exception:  # noqa: BLE001 - a resume point is never worth failing an Undo that already moved the file
        log.info("caretaker resume points after undo failed", extra={"action": int(row["id"])})
        with contextlib.suppress(Exception):
            _drop_resume(state.db, int(row["id"]))


def tidy_again(db: Any, action_id: int) -> dict[str, Any]:
    """The administrator lets the caretaker look at a file they put back again (Settings' "Tidy again")."""
    row = _action(db, action_id)
    if row["state"] != "restored":
        raise UndoError("This file isn’t being left alone.")
    _update(db, action_id, state="cleared")
    return dict(row) | {"state": "cleared"}


def _remux_in_place(root: Path, row: Any, stamp: dict[str, Any]) -> bool:
    """Is the remuxed file the caretaker made still at the library path (``made``)? Only then may a remux's original
    be purged (round 3, S-c)."""
    try:
        st = os.lstat(root / str(row["rel_path"]))
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and stamp.get("made") == _fingerprint(st)


async def purge(state: Any, keep_days: int, now: float | None = None) -> int:
    """Delete the copies set aside more than ``keep_days`` ago (today's setting, as the card says). One qBittorrent
    moved goes with its download, only while that download's file is the one in the holding folder; a root that
    isn't there (unmounted) is left for later. Round 3: in turn with Undo, and only on a row it moved from ``held`` to
    ``purging`` (N2); a remux's original only while its remux is in place (S-c); a copy whose download a person removed
    goes where the root is writable, else becomes ``lost``. Round 4: it asks qBittorrent itself once it has its turn
    (a list fetched before could predate an Undo's move back), leaves a moving download for later (qBittorrent 5.1
    reports its old place, and a delete with files during a move deletes nothing: the file lands at the move's end),
    and deletes only while the disk agrees the file is the held one. Returns how many."""
    now = time.time() if now is None else now
    done = 0
    async with _moves(state):
        torrents = await _torrents_of(state)
        due = await asyncio.to_thread(_select, state.db, "SELECT * FROM caretaker_actions WHERE state = 'held' AND "
                                      "at < ?", (now - keep_days * 86400,))
        for row in due:
            root, action = _root(state, int(row["root_index"])), int(row["id"])
            hold, stamp = root / str(row["hold_rel"]), json.loads(row["stamp"] or "{}")
            if not await asyncio.to_thread(root.is_dir):
                continue
            if row["kind"] == "remux" and not await asyncio.to_thread(_remux_in_place, root, row, stamp):
                continue  # settle puts the original back
            held_here = await asyncio.to_thread(hold.is_file)
            via_qbit = stamp.get("via") == "qbit"
            where = _where(state, torrents, str(stamp.get("hash") or "")) if via_qbit else None
            if via_qbit and (where is None or where not in ("", str(row["hold_rel"]))):
                continue  # can't be asked, moving, or its download moved the file: left for later
            if via_qbit and where and not held_here:
                continue  # qBittorrent says held, the disk doesn't: asked again next time
            writable = await asyncio.to_thread(_writable, root)
            if (not via_qbit or where == "") and held_here and not writable:
                if via_qbit:
                    await asyncio.to_thread(_claim, state.db, action, "held", "lost")
                continue
            local = held_here and not (via_qbit and where)
            if local:
                try:
                    expected = _fingerprint(await asyncio.to_thread(hold.lstat))
                except OSError:
                    continue
            if not await asyncio.to_thread(_claim, state.db, action, "held", "purging"):
                continue
            try:
                if via_qbit and where:
                    await state.qbit.delete([str(stamp["hash"])], delete_files=True)
                elif local:
                    await asyncio.to_thread(_discard_owned, hold, expected)
            except Exception:  # noqa: BLE001 - back to held: the next tick tries again
                await asyncio.to_thread(_claim, state.db, action, "purging", "held")
                log.info("caretaker purge failed", extra={"action": action})
                continue
            await asyncio.to_thread(_rmdir_quietly, hold)
            await asyncio.to_thread(_finish, state.db, action, "purged")
            done += 1
    return done


async def settle(state: Any, *, manual_only: bool = False, now: float | None = None) -> int:
    """Each tick and at start-up (rounds 3 and 4): finish or undo what was left half done, deciding only when
    qBittorrent isn't moving the download AND the disk agrees (round 4: a running move reports its old place, so its
    report alone can't say where the file is). Its own list of downloads, taken in its turn. Returns how many rows it
    changed.

    - ``moving`` by qBittorrent: the file held and its place empty → a dedupe is held (its row goes), a remux's
      original is sent back; at its place and not held → failed; its download gone → lost if only the held file is
      there, else failed; anything else (moving, a partly copied file) → asked again next tick.
    - ``moving`` by a rename (a restart mid-move): a held copy whose place is empty goes back; failed.
    - ``restoring`` (an Undo's move back that outlived its wait, or a restart): back at its place → restored; still
      held → held; its download gone with only the held file → lost.
    - ``purging`` (a restart mid-purge): nothing left → purged, else held.
    - a ``held`` remux whose library place is empty (a crash between the two renames): its original goes back.
    A remux's hidden temporary file goes with any of them."""
    changed_rows = 0
    async with _moves(state):
        rows = await asyncio.to_thread(_select, state.db, "SELECT * FROM caretaker_actions WHERE "
                                       "(? = 0 OR kind='prune') AND (state IN ('moving','restoring','purging','lost') "
                                       "OR (state='held' AND kind='remux') OR "
                                       "(state='failed' AND at > ? AND stamp LIKE '%\"qbit\"%'))",
                                       (manual_only, time.time() - FAILED_RECHECK))
        if not rows:
            return 0
        torrents = await _torrents_of(state)
        for row in rows:
            action, rel, st = int(row["id"]), str(row["rel_path"]), str(row["state"])
            root, stamp = _root(state, int(row["root_index"])), json.loads(row["stamp"] or "{}")
            path, hold_rel = root / rel, _hold_rel(action, rel, stamp)
            hold = root / hold_rel
            if not await asyncio.to_thread(root.is_dir):
                continue
            here, held_here = await asyncio.to_thread(path.exists), await asyncio.to_thread(hold.is_file)
            if st == "lost":  # round 5 (S-A): checked against the disk, so its words and the space stay true
                if held_here:
                    continue
                if here:  # a slow Undo's move landed after all; round 6: only the same file (its size) reads "put back"
                    if (await asyncio.to_thread(path.stat)).st_size != int(row["size"]):
                        continue
                    await asyncio.to_thread(_restored, state, row, path)
                elif await asyncio.to_thread((root / HOLD_FOLDER).is_dir):  # round 6: a mounted root, not an empty one
                    await asyncio.to_thread(_finish, state.db, action, "deleted")
                else:
                    continue
                changed_rows += 1
                continue
            qbit = stamp.get("via") == "qbit"
            where = _where(state, torrents, str(stamp["hash"])) if qbit else None
            if qbit and where is None:
                continue  # can't be asked, or moving: next tick
            back, kept = here and not held_here, held_here and not here  # what the disk says
            if st == "failed":  # round 5 (N1): a qBittorrent move that landed after all
                if not kept or where not in ("", hold_rel):
                    continue
                if where == "":
                    await _gone_while_held(state, row, stamp, hold, path)
                elif row["kind"] == "remux":
                    with contextlib.suppress(Exception):
                        await state.qbit.set_location([str(stamp["hash"])], str(stamp.get("save_path") or ""))
                    await asyncio.to_thread(_update, state.db, action, state="moving")
                else:
                    await asyncio.to_thread(_aside_done, state.db, action, stamp, int(row["root_index"]), rel, now=now)
                changed_rows += 1
                continue
            if st == "purging":
                if not held_here and (not qbit or where == ""):
                    await asyncio.to_thread(_finish, state.db, action, "purged")
                else:
                    await asyncio.to_thread(_claim, state.db, action, "purging", "held")
                changed_rows += 1
                continue
            if st == "held":  # a remux original
                if here:
                    # Never adopt an arbitrary arrival as our remux after a crash.
                    continue
                if not held_here or (qbit and where != hold_rel):
                    continue
                if qbit:  # sent back; settled as a moving row once it lands
                    with contextlib.suppress(Exception):
                        await state.qbit.set_location([str(stamp["hash"])], str(stamp.get("save_path") or ""))
                    await asyncio.to_thread(_update, state.db, action, state="moving")
                    continue
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(_rename, hold, path)
                await asyncio.to_thread(_finish, state.db, action, "failed")
            elif st == "restoring":
                if back and (not qbit or where in (rel, "")):
                    await asyncio.to_thread(_restored, state, row, path)
                elif kept and (not qbit or where == hold_rel):
                    await asyncio.to_thread(_claim, state.db, action, "restoring", "held")
                elif kept and where == "":
                    await asyncio.to_thread(_finish, state.db, action, "lost")
                else:
                    continue
            elif qbit:  # moving
                if kept and where == hold_rel:
                    if row["kind"] == "remux":
                        with contextlib.suppress(Exception):
                            await state.qbit.set_location([str(stamp["hash"])], str(stamp.get("save_path") or ""))
                        continue
                    await asyncio.to_thread(_aside_done, state.db, action, stamp, int(row["root_index"]), rel, now=now)
                elif back and where == rel:
                    await asyncio.to_thread(_finish, state.db, action, "failed")
                elif where == "" and kept:
                    await _gone_while_held(state, row, stamp, hold, path)
                elif where == "" and (back or not held_here):
                    await asyncio.to_thread(_finish, state.db, action, "failed")
                else:
                    continue
            else:  # moving by a rename: a restart mid-move
                if kept:
                    with contextlib.suppress(OSError):
                        await asyncio.to_thread(_rename, hold, path)
                    if not await asyncio.to_thread(path.exists):
                        continue  # round 5 (N2): the rename back failed: still moving, tried again next tick
                await asyncio.to_thread(_finish, state.db, action, "failed")
            if row["kind"] == "remux":
                await asyncio.to_thread(_discard_remux_temp, path, stamp)
            changed_rows += 1
    return changed_rows


async def _gone_while_held(state: Any, row: Any, stamp: dict[str, Any], hold: Path, path: Path) -> None:
    """A copy in the holding folder whose download was removed. A dedupe's is ``lost`` (round 6, S3: its library row
    and resume points go as a set-aside's do). A remux's original is the film's only copy (round 6, S2): it goes back
    to its place where the root is writable (then failed), else ``lost``, whose words say to move it back, never to
    delete it."""
    action, rel, root_index = int(row["id"]), str(row["rel_path"]), int(row["root_index"])
    if row["kind"] != "remux":
        await asyncio.to_thread(_aside_done, state.db, action, stamp, root_index, rel, "lost")
        return
    with contextlib.suppress(OSError):
        if await asyncio.to_thread(_writable, path.parent):
            await asyncio.to_thread(_rename, hold, path)
    await asyncio.to_thread(_finish, state.db, action, "failed" if await asyncio.to_thread(path.exists) else "lost")


async def reconcile(state: Any) -> int:
    """At start-up: ``settle``."""
    return await settle(state)


# Settings' words for each row (round 2: here, not in caretaker.js, which is budgeted).
SAID = {"prune held": "Set aside from your library", "prune purged": "Removed from your library",
        "prune restored": "Put back in your library", "prune cleared": "Put back",
        "prune lost": "Its download was removed", "prune restoring": "Moving it back…",
        "prune deleted": "Removed from your library", "prune purging": "Removing…",
        "prune failed": "Couldn’t set it aside",
        "dedupe held": "Set an extra copy aside", "dedupe purged": "Removed an extra copy",
        "dedupe restored": "Put back; left alone from now on", "dedupe cleared": "Put back",
        "remux held": "Fixed skipping", "remux purged": "Fixed skipping",
        "remux restored": "Fix undone; left alone from now on",
        "remux cleared": "Fix undone", "remux failed": "Couldn’t fix skipping; another copy is next",
        "replace queued": "Getting another copy", "replace failed": "No other copy found yet",
        "dedupe lost": "Its download was removed in the downloader",
        "remux lost": "Its download was removed in the downloader",
        "dedupe restoring": "Moving it back…", "remux restoring": "Moving it back…",
        "dedupe deleted": "Its file was deleted from the removed-copies folder",
        "remux deleted": "Its file was deleted from the removed-copies folder",
        "dedupe purging": "Removing…", "remux purging": "Removing…"}


def _gb(size: int) -> str:
    return f"{size / 1e9:.1f} GB"


def _said(row: Any) -> str:
    words = SAID.get(f"{row['kind']} {row['state']}", "Looked at it")
    if row["kind"] == "dedupe" and row["state"] in ("held", "purged"):
        words += f" · {row['detail']} · {_gb(int(row['size']))}"
    if row["state"] == "lost":  # round 4 (S3): where its file stays, and that it takes space
        folder = "the downloads folder" if int(row["root_index"]) == 0 else "its library folder"
        held = PurePosixPath(str(row["hold_rel"] or _hold_rel(int(row["id"]), str(row["rel_path"])))).parent
        if row["kind"] == "remux":  # round 6 (S2): the film's only copy: never "delete"
            words += (f" · this is the film’s only copy: move it from {held} in {folder} back to "
                      f"{row['rel_path']}")
        else:
            words += (f" · its file ({_gb(int(row['size']))}) stays in {folder} under {held}; delete it there to free "
                      "space")
    return words


def lately(db: Any, limit: int = LATELY) -> tuple[list[dict[str, Any]], int]:
    """What the caretaker did lately, newest first, for Settings, each with whether it can be undone or tidied again;
    and the bytes its purges freed."""
    with db.connect() as conn:
        rows = conn.execute("SELECT id, kind, state, label, detail, size, at, root_index, rel_path, hold_rel "
                            "FROM caretaker_actions "
                            "WHERE state NOT IN ('moving', 'skipped') ORDER BY at DESC, id DESC LIMIT ?",
                            (limit,)).fetchall()
        freed = conn.execute("SELECT COALESCE(SUM(size), 0) FROM caretaker_actions WHERE kind IN ('dedupe','prune') "
                             "AND state = 'purged'").fetchone()[0]
    return [{k: r[k] for k in ("id", "kind", "state", "label", "detail", "size", "at")} | {
        "undo": r["state"] == "held", "again": r["state"] == "restored", "said": _said(r)} for r in rows], int(freed)


def space(db: Any, keep_days: int) -> dict[str, Any]:
    """The card's line under "What it did lately" (round 4: written here, so caretaker.js stays small), with its
    numbers: set aside (Undo, then deleted), lost (round 4, S3: stays until someone deletes it, so it counts), freed,
    and the extra copies that can't be set aside here (only files still in the library)."""
    with db.connect() as conn:
        held, lost, freed = (int(conn.execute(
            f"SELECT COALESCE(SUM(size), 0) FROM caretaker_actions WHERE {where}").fetchone()[0])  # noqa: S608
            for where in ("state = 'held'", "state = 'lost' AND kind IN ('dedupe','prune')",
                          "kind IN ('dedupe','prune') AND state = 'purged'"))
        skipped = int(conn.execute(
            "SELECT COUNT(DISTINCT a.root_index || '/' || a.rel_path) FROM caretaker_actions a "
            "WHERE a.state = 'skipped' AND EXISTS (SELECT 1 FROM media m WHERE m.root_index = a.root_index "
            "AND m.rel_path = a.rel_path)").fetchone()[0])
    said = [f"{_gb(held)} set aside: removed copies wait {keep_days} days for Undo, then are deleted." if held else "",
            f"{_gb(lost)} more stays in the hidden removed-copies folder, because its download was removed; delete it "
            "there to free the space." if lost else "",
            f"Freed {_gb(freed)} so far." if freed else "",
            f"{skipped} extra {'copies' if skipped > 1 else 'copy'} can’t be set aside: Static can’t move "
            f"{'them where they are' if skipped > 1 else 'it where it is'}." if skipped else ""]
    return {"held_bytes": held, "lost_bytes": lost, "freed_bytes": freed, "skipped": skipped,
            "summary": " ".join(w for w in said if w)}


# ----- the look first (rounds 5-6, the lead's decisions; ROADMAP Lead decisions 2026-12-04)
#
# Round 5: the first quiet night after install only looked. Round 6 (the desk's S1: a preview of 1 copy, then night 2
# set aside 2): the look goes on, across quiet windows if it must, until one sweep has covered every group (``swept``),
# and acting starts only in the window after that. Every planned change is an entry with its file's fingerprint (size,
# mtime) and the time it may run (``ready_at``: the end of the quiet window it was first shown in). A change runs only
# while its entry is shown, ready and its file unchanged; anything found later, or whose file changed, is shown first
# and runs no sooner than the next quiet window. The plan and the probe cache live in the settings table.

PREVIEW_KEY = "caretaker:preview"
FACTS_KEY = "caretaker:facts"  # round 6: probe_copy's answers by "id:size:mtime", kept across restarts
PREVIEW_SHOWN = 20 * 3600.0  # "found nothing" stays on the card about until the next quiet window
PREVIEW_ITEMS = 50
PLAN_PROBES_PER_NIGHT = 240  # round 6: the look's own probes, never spent by the fix pass


def _preview(db: Any) -> dict[str, Any] | None:
    try:
        found = json.loads(db.get_setting(PREVIEW_KEY) or "null")
    except ValueError:
        return None
    if not isinstance(found, dict) or "copies" not in found:
        return None
    found.setdefault("swept", False)
    found.setdefault("fixes", [])
    return found


def window_end(db: Any, cfg: dict[str, Any], now: float) -> float:
    """When the quiet window ``now`` is in ends (the next end, outside one)."""
    q = quiet(db, cfg)
    hour = int(now // 3600)
    elapsed = (hour - q["start"]) % 24
    if elapsed < q["hours"]:
        return (hour + q["hours"] - elapsed) * 3600.0
    return (hour + 24 - elapsed + q["hours"]) * 3600.0


SHOWN_FOR = 12 * 3600.0  # round 7 (S1, the lead): a shown change waits at least this long, so never the same night


def _sweep(kind: str) -> tuple[str, str]:
    """Round 7 (S4): copies and fixes each have their own look: (its done flag, the time acting may start)."""
    return ("swept", "until") if kind == "dedupe" else ("fix_swept", "fix_until")


def planning(db: Any, cfg: dict[str, Any], now: float, kind: str = "dedupe") -> bool:
    """Is nothing of ``kind`` to change yet: no full look at it, or too soon after it ended? Creates the plan the first
    time (``PREVIEW_KEY``), so the look happens exactly once."""
    found = _preview(db)
    if found is None:
        found = {"started": now, "swept": False, "until": None, "fix_swept": False, "fix_until": None, "copies": [],
                 "fixes": []}
        db.set_setting(PREVIEW_KEY, json.dumps(found))
    done, until = _sweep(kind)
    return not found.get(done) or now < float(found.get(until) or 0)


def ready_from(db: Any, cfg: dict[str, Any], now: float) -> float:
    """Round 7 (S1, the lead's decision): the end of this quiet window, and at least ``SHOWN_FOR`` from now; the
    learned window moves by itself, so its end alone could fall later the same night."""
    return max(window_end(db, cfg, now), now + SHOWN_FOR)


def swept(db: Any, cfg: dict[str, Any], now: float, kind: str = "dedupe", unread: int = 0) -> None:
    """One look covered every group (``kind`` "dedupe") or every file (a fix): acting may start once it is shown long
    enough (``ready_from``). ``unread``: groups it couldn't read, so the card never says it found nothing then."""
    found = _preview(db)
    done, until = _sweep(kind)
    if found is not None and not found.get(done):
        found.update({done: True, until: ready_from(db, cfg, now), f"{done}_at": now, f"{done}_unread": unread})
        db.set_setting(PREVIEW_KEY, json.dumps(found))


def _key(row: dict[str, Any]) -> str:
    return f"{int(row['root_index'])}/{row['rel_path']}"


def _print(row: dict[str, Any]) -> list[Any]:
    return [int(row["size"]), float(row["mtime"])]


def _bucket(found: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return found["copies"] if kind == "dedupe" else found["fixes"]


def plan_entry(db: Any, cfg: dict[str, Any], kind: str, row: dict[str, Any], detail: str, now: float,
               keeper: dict[str, Any] | None = None) -> bool:
    """Show one planned change, or confirm it: True when it may run now (shown long enough, its look done, its file
    and (round 7, S2) the copy it keeps unchanged). A new change, or one where either copy changed, is (re)shown, with
    the copy kept named again, and may run no sooner than ``ready_from``."""
    found = _preview(db)
    if found is None:
        return False
    bucket, key = _bucket(found, kind), _key(row)
    kept = (_key(keeper), _print(keeper)) if keeper is not None else (None, None)
    entry = next((e for e in bucket if e["key"] == key), None)
    if (entry is not None and entry.get("print") == _print(row) and entry.get("what") == kind
            and (entry.get("keeper"), entry.get("keeper_print")) == kept):
        done, until = _sweep(kind)
        return bool(found.get(done)) and now >= float(found.get(until) or 0) and now >= float(entry["ready_at"])
    if entry is not None:
        bucket.remove(entry)
    bucket.append({"key": key, "what": kind, "label": _label(row), "size": int(row["size"]), "detail": detail,
                   "print": _print(row), "keeper": kept[0], "keeper_print": kept[1], "shown_at": now,
                   "ready_at": ready_from(db, cfg, now)})
    db.set_setting(PREVIEW_KEY, json.dumps(found))
    return False


def reshow(db: Any, kinds: Collection[str], now: float) -> None:
    """Round 7 (the desk's nit): a setting turned back on: its changes wait ``SHOWN_FOR`` again, shown as "Tonight it
    would…" first, never acting on a plan the card stopped offering."""
    found = _preview(db)
    if found is None:
        return
    for kind in kinds:
        for entry in _bucket(found, kind):
            entry["ready_at"] = max(float(entry["ready_at"]), now + SHOWN_FOR)
    db.set_setting(PREVIEW_KEY, json.dumps(found))


def _done(db: Any, kind: str, row: dict[str, Any]) -> None:
    """A shown change ran: off the plan (round 7, S3: fixes too, so a later repeat is shown again first)."""
    found = _preview(db)
    if found is not None:
        bucket = _bucket(found, kind)
        bucket[:] = [e for e in bucket if e["key"] != _key(row)]
        db.set_setting(PREVIEW_KEY, json.dumps(found))


def _prune(db: Any, kind: str, seen: Collection[str]) -> None:
    """After a pass that covered everything: changes no longer planned leave the card."""
    found = _preview(db)
    if found is not None:
        bucket = _bucket(found, kind)
        kept = [e for e in bucket if e["key"] in seen]
        if len(kept) != len(bucket):
            bucket[:] = kept
            db.set_setting(PREVIEW_KEY, json.dumps(found))


def preview_card(db: Any, cfg: dict[str, Any], now: float | None = None) -> dict[str, Any] | None:
    """The card's look at what it plans (its words written here): while looking, "so far"; once looked, the changes
    still to come ("Tonight it would…"), or "found nothing" for a while, only after looks that really happened (round
    7, S4) and could read every group. Fixes only while "Fix files" is on."""
    found, now = _preview(db), time.time() if now is None else now
    if not found:
        return None
    dedupe_on, fix_on = cfg["auto_dedupe"], cfg["auto_fix"]
    copies, fixes = found["copies"], found["fixes"] if fix_on else []
    if not (copies or fixes):
        looked = bool(found.get("swept")) or not dedupe_on
        fixes_looked = bool(found.get("fix_swept")) or not fix_on
        unread = int(found.get("swept_unread") or 0) if dedupe_on else 0
        recent = now <= max(float(found.get("until") or 0), float(found.get("fix_until") or 0)) + PREVIEW_SHOWN
        if not dedupe_on:
            return {"title": "“Remove extra copies” is off.", "items": [],
                    "note": "Turn it on under Customize and it looks for extra copies, then shows them here first."}
        if looked and fixes_looked and recent:
            if unread:
                return {"title": f"It looked through the library; {unread} {'title' if unread == 1 else 'titles'} "
                                 "couldn’t be read yet.", "items": [], "note": "It tries those again on a later night."}
            return {"title": "It looked through the library: nothing to set aside" + (" or fix." if fix_on else "."),
                    "items": [],
                    "note": "It keeps looking each quiet night, and shows anything it finds before it acts."}
        return None
    size = sum(int(c["size"]) for c in copies)
    what = (f"set aside {len(copies)} {'copy' if len(copies) == 1 else 'copies'} ({_gb(size)})" if copies
            else f"fix {len(fixes)} {'file' if len(fixes) == 1 else 'files'}")
    still = not found.get("swept") if copies else not found.get("fix_swept")
    title = (f"So far it would {what} · Review" if still else f"Tonight it would {what} · Review")
    if copies and not dedupe_on:
        title = f"It found {len(copies)} extra {'copy' if len(copies) == 1 else 'copies'} ({_gb(size)}) · Review"
    items = [f"{c['label']} · {c['detail'].replace('kept ', 'would keep ', 1)} · {_gb(int(c['size']))}"
             for c in copies]
    items += [f"{f['label']} · {f['detail']}" for f in fixes]
    if len(items) > PREVIEW_ITEMS:
        items = [*items[:PREVIEW_ITEMS], f"and {len(items) - PREVIEW_ITEMS} more"]
    note_words = ("It is still looking through the library; it changes nothing until it has seen all of it. "
                  if still else "Each change runs from the quiet night after it was first shown here. ")
    note_words += ("To keep every copy, turn off “Remove extra copies” under Customize." if dedupe_on
                   else "“Remove extra copies” is off: no copy will be set aside.")
    return {"title": title, "items": items, "note": note_words}


def load_facts(db: Any) -> dict[tuple[int, int, float], dict[str, Any]]:
    try:
        raw = json.loads(db.get_setting(FACTS_KEY) or "{}")
    except ValueError:
        return {}
    out = {}
    for key, facts in (raw.items() if isinstance(raw, dict) else []):
        with contextlib.suppress(ValueError, TypeError):
            media_id, size, mtime = key.split(":")
            out[(int(media_id), int(size), float(mtime))] = facts
    return out


def save_facts(db: Any, facts: dict[tuple[int, int, float], dict[str, Any]], current: Collection[tuple[int, int, float]]
               ) -> None:
    """Keep the probes of the library's current files only (a changed file's old probe goes)."""
    db.set_setting(FACTS_KEY, json.dumps({f"{k[0]}:{k[1]}:{k[2]!r}": v for k, v in facts.items() if k in current}))


# ----- the passes



def _select(db: Any, sql: str, params: tuple[Any, ...]) -> list[Any]:
    """One read of the caretaker's rows, off the event loop (tests/test_platform_event_loop.py)."""
    with db.connect() as conn:
        return conn.execute(sql, params).fetchall()


def _new_remux_temp(path: Path) -> tuple[Path, list[Any]]:
    """Reserve a private sibling exclusively and remember which file a restart may clean up."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".clearstream.caretaker.", suffix=path.suffix)
    try:
        temp = Path(name)
        return temp, [temp.name, *_fingerprint(os.fstat(fd))]
    finally:
        os.close(fd)


def _discard_remux_temp(path: Path, stamp: dict[str, Any]) -> None:
    record = stamp.get("temp")
    if not isinstance(record, list) or len(record) != 6:
        log.info("caretaker skipped cleanup without a complete temporary file version")
        return
    name = str(record[0])
    if not name.startswith(".clearstream.caretaker.") or Path(name).name != name:
        return
    with contextlib.suppress(OSError):
        _discard_owned(path.with_name(name), record[1:])


class Caretaker:
    gated = True  # round 6: a change runs only once shown on the card (``plan_entry``); tests of the passes turn it off

    def __init__(self, state: Any) -> None:
        self.state = state
        self._lock = asyncio.Lock()
        self._skip: dict[int, float] = {}  # media id -> time.time() before which it isn't looked at again
        self._night: float | None = None  # round 7: the quiet window's end the budgets were counted for
        self.probed_tonight = 0
        self._missed_hour: int | None = None  # #102: the hour whose presence a locked database kept from note
        self._locked_passes = 0  # #102 R1: passes in a row a busy database stopped
        self._offset = 0.0  # the clock a tick was given, against time.time() (tests run a night at noon)
        self._cfg: dict[str, Any] | None = None
        self.moves = asyncio.Lock()  # round 3 (N2): Undo, the purge and settle in turn (``_moves``)
        self._facts: dict[tuple[int, int, float], dict[str, Any]] = {}  # (id, size, mtime) -> probe_copy (S-d)
        self._decided: set[tuple[Any, ...]] = set()  # groups nothing can be done about until a copy changes (S-d)
        self._facts_loaded = False  # round 6: _facts is filled from the settings table (FACTS_KEY) once
        self.plan_probed = 0  # round 6: the look's own probes tonight (PLAN_PROBES_PER_NIGHT)

    def _now(self) -> float:
        return time.time() + self._offset

    def _now_quiet(self, cfg: dict[str, Any], now: float) -> bool:
        q = quiet(self.state.db, cfg)
        return in_window(q["start"], q["hours"], now)

    async def _torrents(self) -> list[dict[str, Any]] | None:
        try:
            return list(await self.state.qbit.torrents())
        except Exception:  # noqa: BLE001 - downloads unknown: the downloads folder is left alone
            return None

    async def _calm(self) -> bool:
        return await asyncio.to_thread(health.busy, self.state) is None

    async def _still(self, cfg: dict[str, Any]) -> bool:
        """Round 2 (S4), before each file: still the quiet hours, nobody watching, no account active."""
        now = self._now()
        return (self._now_quiet(cfg, now) and await self._calm()
                and not await asyncio.to_thread(_seen_lately, self.state.db, now))

    def _probe(self, plan: bool = False) -> bool:
        """Round 2 (S4): one more ffprobe allowed tonight (``PROBES_PER_NIGHT``)? Round 6: the look counts its own
        (``PLAN_PROBES_PER_NIGHT``), so the fix pass's timestamp looks can't keep it from finishing a sweep."""
        if plan:
            if self.plan_probed >= PLAN_PROBES_PER_NIGHT:
                return False
            self.plan_probed += 1
            return True
        if self.probed_tonight >= PROBES_PER_NIGHT:
            return False
        self.probed_tonight += 1
        return True

    async def dedupe_pass(self, cfg: dict[str, Any], limit: int = ACTIONS_PER_TICK, plan: bool = False) -> int:
        """Set aside the lesser copies of each film or episode the library holds more than once. Returns how many.

        Round 3: a copy is complete only when nothing would be fixed in it (N1: ``repair_plan`` is None, so a copy that
        skips never beats the one fetched to replace it). A copy's probe is kept by its id, size and mtime, and a group
        that nothing can be done about (left alone, a pack, another cut, no whole copy, can't be set aside here) is
        remembered until one of its copies changes, so later groups are reached within the night's probes (S-d).

        Round 6: ``plan`` (no full sweep yet, or still its window): it only shows what it would do. Otherwise a copy
        is set aside only once it was shown, its file unchanged (``plan_entry``). A pass that reaches every group
        drops changes no longer planned and, while planning, marks the sweep done (``swept``). Probes persist."""
        db = self.state.db
        if not self._facts_loaded:
            self._facts.update(await asyncio.to_thread(load_facts, db))
            self._facts_loaded = True
        known = len(self._facts)
        rows = await asyncio.to_thread(_current, self.state.db)
        spots = await asyncio.to_thread(_spots, self.state.db)
        wanted = await asyncio.to_thread(health.member_languages, self.state)
        alone = await asyncio.to_thread(left_alone, self.state.db)
        torrents = await self._torrents()
        done, complete, seen, unread = 0, True, set(), 0
        for found in groups(rows):
            # day 31: a copy not downloaded yet, or still downloading, is neither kept nor set aside
            unwhole = {int(r["id"]): await asyncio.to_thread(unfinished, self.state, r, torrents) for r in found}
            # day 32: a group with a copy left out for a reason that passes (downloads unknown, still downloading) is
            # not judged this pass, whichever copy it is (the kept one in flight leaves the set-aside copy alone, a
            # third copy changes the ranking): every shown change that names a copy of it stays, clock and all. Only
            # a copy never downloaded drops out of its group, as before
            if any(w not in (None, NOT_DOWNLOADED) for w in unwhole.values()):
                seen.update(_key(r) for r in found)
                continue
            found = [r for r in found if unwhole[int(r["id"])] is None]
            if len(found) < 2:
                continue
            # round 4 (the desk's nit): the key holds what decides the group too: each copy's check, its spots, the
            # downloads that list it, whether it is left alone, and the keep order
            key = (frozenset((int(r["id"]), int(r["size"]), float(r["mtime"]), str(r["status"]),
                              json.dumps(r["result"].get("timestamps")), spots.get(int(r["id"]), 0),
                              (int(r["root_index"]), str(r["rel_path"])) in alone,
                              tuple(sorted(str(t.get("hash")) for t in _holders(self.state, str(r["rel_path"]),
                                                                                  torrents or [])))
                              if int(r["root_index"]) == 0 else ()) for r in found), tuple(cfg["order"]),
                   tuple(sorted(wanted)))  # round 5 (N4): and the household's languages
            if key in self._decided:
                continue
            if done >= limit or not await self._still(cfg):
                complete = False
                break
            copies = []
            for row in found:
                stamp = (int(row["id"]), int(row["size"]), float(row["mtime"]))
                if self._skip.get(int(row["id"]), 0) > time.time():
                    unread += 1  # can't be read now: looked at, nothing to do, and said so on the card
                    seen.update(_key(r) for r in found)  # day 32: not judged, so its shown changes stay shown
                    break
                if stamp not in self._facts and not self._probe(plan):
                    complete = False
                    break
                path = _root(self.state, int(row["root_index"])) / str(row["rel_path"])
                if stamp not in self._facts:
                    try:
                        self._facts[stamp] = await jobs.run(probe_copy, path)
                    except (health.CheckFailed, OSError, IndexError):
                        self._skip[int(row["id"])] = time.time() + health.RETRY_FAILED
                        unread += 1
                        seen.update(_key(r) for r in found)  # day 32: as above
                        break
                result = row["result"]
                broken = bool((result.get("timestamps") or {}).get("broken"))
                whole = row["status"] in ("ok", "warning") and repair_plan(  # round 7 (B1): never the pass's own
                    result, spots.get(int(row["id"]), 0), False, path.suffix,  # ``complete`` (the sweep's)
                    broken) is None
                if not whole and row["status"] in ("ok", "warning") and _one_decode_warning(
                        result, spots.get(int(row["id"]), 0), broken):
                    # day 32: one warning is not yet damage: a second look, in the night's probe budget; with none
                    # left, or when it can't be read, the copy isn't judged now (nothing is set aside on a guess)
                    if "decode_repeat" not in self._facts[stamp]:
                        if not await self._still(cfg) or not self._probe(plan):
                            complete = False
                            break
                        try:
                            self._facts[stamp]["decode_repeat"] = bool(await jobs.run(decodes_again, path))
                        except (health.CheckFailed, OSError, IndexError):
                            self._skip[int(row["id"])] = time.time() + health.RETRY_FAILED
                            unread += 1
                            seen.update(_key(r) for r in found)
                            break
                        known = -1  # the second look is kept with the probes (``save_facts``)
                    whole = not self._facts[stamp]["decode_repeat"]
                copies.append({**row, **self._facts[stamp], "media_id": int(row["id"]), "complete": whole,
                               "spots": spots.get(int(row["id"]), 0), "path": path,
                               "duration": float(result.get("duration") or 0),
                               "subtitles": (result.get("subtitles") or {}).get("languages") or []})
            else:
                series = copy_key(str(found[0]["rel_path"]), "video")[0] == "series"  # type: ignore[index]
                best, *rest = rank(copies, cfg["order"], wanted)
                if not same_cut([c["duration"] for c in copies], series) or not best["complete"]:
                    self._decided.add(key)  # another cut, or no whole copy to keep yet (the fix pass comes first)
                    continue
                settled = True  # nothing here can change until a copy does
                for loser in rest:
                    if done >= limit or not await self._still(cfg):
                        settled, complete = False, False
                        break
                    why = await asyncio.to_thread(kept_because, self.state, loser, torrents, alone)
                    why = why or await asyncio.to_thread(_identity, best, loser)
                    why = why or await asyncio.to_thread(_kept_by_person, self.state.db, loser)
                    if why is not None:
                        settled = settled and why not in PASSING
                        if why in PASSING:
                            seen.add(_key(loser))  # day 32: it passes (playing, unknown): its shown change stays
                        log.info("caretaker kept a copy", extra={"media_id": loser["media_id"], "reason": why})
                        continue
                    detail = _why(best, loser, cfg["order"], wanted)
                    try:
                        await asyncio.to_thread(_route, self.state, loser, torrents)
                    except Leave as exc:
                        await asyncio.to_thread(_skip_once, db, loser, str(exc))
                        continue
                    seen.add(_key(loser))
                    ready = await asyncio.to_thread(plan_entry, db, cfg, "dedupe", loser, detail, self._now(), best)
                    if plan or (self.gated and not ready):  # round 7: the look never acts, whatever the switch
                        settled = False
                        continue
                    try:
                        await set_aside(self.state, loser, best, detail, torrents)
                        await asyncio.to_thread(_done, db, "dedupe", loser)
                    except Leave as exc:
                        await asyncio.to_thread(_skip_once, self.state.db, loser, str(exc))
                        continue
                    except Exception as exc:  # noqa: BLE001 - S2: one copy's failure never stops the pass
                        _log_failure("caretaker couldn't set a copy aside", exc, loser)
                        self._skip[loser["media_id"]] = time.time() + health.RETRY_FAILED
                        settled = False
                        continue
                    settled = False  # one moved: the group is new next time anyway
                    done += 1
                    await asyncio.sleep(PAUSE_SECONDS)
                if settled:
                    self._decided.add(key)
        if complete and self.gated:
            await asyncio.to_thread(_prune, db, "dedupe", seen)
            if plan:
                await asyncio.to_thread(swept, db, cfg, self._now(), "dedupe", unread)
        if len(self._facts) != known:
            current = {(int(r["id"]), int(r["size"]), float(r["mtime"])) for r in rows}
            await asyncio.to_thread(save_facts, db, self._facts, current)
        return done

    async def fix_pass(self, cfg: dict[str, Any], limit: int = ACTIONS_PER_TICK, look: bool = False) -> int:
        """Fix the files players would skip or jump in (``repair_plan``), one at a time. Returns how many it fixed.
        Rounds 5-6: a fix runs only once shown on the card, its file unchanged (``plan_entry``). Round 7: ``look``
        (no full look at the fixes yet) only shows; a fix that ran, or no longer applies after a pass that covered
        every file, leaves the card (S3), so a later repeat is shown again first; a full pass while planning ends the
        fixes' own look (S4)."""
        db = self.state.db
        rows = await asyncio.to_thread(_current, db)
        spots, single = await asyncio.to_thread(_fix_spots, db)
        alone = await asyncio.to_thread(left_alone, db)
        remuxed = {str(r[0]) for r in await asyncio.to_thread(
            _select, db, "SELECT rel_path FROM caretaker_actions WHERE kind = 'remux' AND state != 'skipped'", ())}
        asked = {str(r[0]) for r in await asyncio.to_thread(
            _select, db, "SELECT rel_path FROM caretaker_actions WHERE kind = 'replace' AND at > ?",
            (time.time() - REPLACE_AGAIN_DAYS * 86400,))}
        torrents = await self._torrents()
        found = await asyncio.to_thread(_preview, db)  # round 7: a copy planned to be set aside isn't fixed first
        leaving = {e["key"] for e in (found or {}).get("copies", [])} if cfg["auto_dedupe"] else set()
        probes, done, complete, seen = 0, 0, True, set()
        for row in rows:
            media_id = int(row["id"])
            if done >= limit or not await self._still(cfg):
                complete = False
                break
            if self._skip.get(media_id, 0) > time.time():
                seen.add(_key(row))  # day 32: not judged now (a failed try): its shown fix stays shown, clock and all
                continue
            if (int(row["root_index"]), str(row["rel_path"])) in alone:
                continue
            if _key(row) in leaving:
                continue
            root = _root(self.state, int(row["root_index"]))
            path = root / str(row["rel_path"])
            if await asyncio.to_thread(health.not_downloaded, path):  # day 31: nothing to fix, nothing to replace
                log.info("caretaker left a file for later", extra={"media_id": media_id, "reason": NOT_DOWNLOADED})
                continue
            bad_times = False
            if row["status"] in ("ok", "warning") and row["result"].get("timestamps") is None:
                if probes >= PROBES_PER_TICK or not self._probe():
                    complete = False  # not looked at: no full pass
                    continue
                probes += 1
                try:
                    bad_times = await jobs.run(timestamps, path, float(row["result"].get("duration") or 0))
                    await asyncio.to_thread(_note_timestamps, db, row, bad_times)
                except (health.CheckFailed, OSError):
                    self._skip[media_id] = time.time() + health.RETRY_FAILED
                    seen.add(_key(row))  # day 32: not judged (the look failed): its shown fix stays shown
                    continue
            elif row["result"].get("timestamps") is not None:
                bad_times = bool(row["result"]["timestamps"].get("broken"))
            plan = repair_plan(row["result"], spots.get(media_id, 0), str(row["rel_path"]) in remuxed, path.suffix,
                               bad_times)
            driven = False
            if plan is None and media_id in single and (single[media_id] or doubted(row["result"], bad_times)):
                # day 32 (N-A): one account's can't-start report, the server's own evidence or on a file Library
                # health already doubts (``doubted``); a few such fixes a night (SINGLE_FIXES_PER_NIGHT)
                plan = repair_plan(row["result"], 1, str(row["rel_path"]) in remuxed, path.suffix, bad_times)
                driven = plan is not None
            if plan == "remux" and not await asyncio.to_thread(_writable, path.parent):
                plan = "replace"  # round 2: a remux writes beside the file; a read-only library gets another copy
            if plan is None or (plan == "replace" and str(row["rel_path"]) in asked):
                continue
            why = await asyncio.to_thread(kept_because, self.state, row, torrents) or (
                "changed since its check" if await asyncio.to_thread(changed, path, row) else None)
            seen.add(_key(row))  # still planned, even when it waits tonight
            if why is not None:
                log.info("caretaker left a file for later", extra={"media_id": media_id, "reason": why})
                continue
            ready = await asyncio.to_thread(plan_entry, db, cfg, plan, row, "fix the skipping (no quality lost)"
                                            if plan == "remux" else "get another copy", self._now())
            if look or (self.gated and not ready):  # shown first (rounds 5-7); the look never acts
                continue
            if driven and await asyncio.to_thread(_single_fixed_lately, db) >= SINGLE_FIXES_PER_NIGHT:
                continue
            try:
                extra = {"single": True} if driven else {}
                if plan == "remux":
                    await self.remux(row, path, torrents, **extra)
                elif await asyncio.to_thread(_replaced_lately, db) < REPLACES_PER_NIGHT:
                    await self.replace(row, **extra)
                else:
                    continue
                done += 1
                await asyncio.to_thread(_done, db, plan, row)  # round 7 (S3): off the card; a repeat is shown again
            except Exception as exc:  # noqa: BLE001 - one file's failure never stops the pass
                _log_failure("caretaker fix failed", exc, row, plan=plan)
                self._skip[media_id] = time.time() + health.RETRY_FAILED
            await asyncio.sleep(PAUSE_SECONDS)
        if complete and self.gated:
            await asyncio.to_thread(_prune, db, "fix", seen)  # round 7 (S3): fixes no longer needed leave the card
            if look:
                await asyncio.to_thread(swept, db, cfg, self._now(), "fix")
        return done

    async def remux(self, row: dict[str, Any], path: Path, torrents: list[dict[str, Any]] | None,
                    single: bool = False) -> int | None:
        """Copy every stream into a fresh container (new index and timestamps), check it, and swap it in when the
        check is no worse; the original is set aside (Undo). Round 2 (S1): the action is recorded before FFmpeg starts
        (``reconcile`` cleans up after a kill), the fresh file is synced to disk, the original leaves first and is
        held (Undo) before the fresh file takes its place, and any failure there puts the original back. Returns the
        action's id, or None when it didn't help (then another copy is asked for next)."""
        free = await asyncio.to_thread(lambda: shutil.disk_usage(path.parent).free)
        if free < int(row["size"]) * 1.1:
            raise OSError("not enough space for a remux")
        root = _root(self.state, int(row["root_index"]))
        _via, stamp = await asyncio.to_thread(_route, self.state, row, torrents)
        if single:
            stamp = {**stamp, "single": 1}  # recorded with the action itself, so a crash can't under-count the night
        temp, stamp["temp"] = await asyncio.to_thread(_new_remux_temp, path)
        fd = await asyncio.to_thread(_pin_owned, temp, stamp["temp"][1:])
        try:
            return await self._write_remux(row, path, root, stamp, temp, fd)
        finally:
            os.close(fd)

    async def _write_remux(self, row: dict[str, Any], path: Path, root: Path, stamp: dict[str, Any],
                           temp: Path, fd: int) -> int | None:
        """Track only the file that was opened before FFmpeg started, even if its name changes."""
        try:
            action = await asyncio.to_thread(_record, self.state.db, "remux", "moving", row, detail="timestamps",
                                             stamp=stamp)
        except BaseException:
            await asyncio.to_thread(_discard_remux_temp, path, stamp)
            raise
        try:
            try:
                await jobs.run(_remux, path, temp)
            finally:
                # The writer legitimately changes the size and both timestamps. Never trust a
                # replacement at its path to supply the new version.
                version = _fingerprint(await asyncio.to_thread(os.fstat, fd))
                stamp["temp"] = [temp.name, *version]
            if _fingerprint(await asyncio.to_thread(temp.lstat)) != version:
                raise Leave("The temporary copy changed.")
            await asyncio.to_thread(_update, self.state.db, action, stamp=json.dumps(stamp))
            fresh = await jobs.run(health.check, temp, "video")
            await asyncio.to_thread(_fsync, temp)
            if _fingerprint(await asyncio.to_thread(temp.lstat)) != version:
                raise Leave("The temporary copy changed.")
        except BaseException:
            await asyncio.to_thread(_discard_remux_temp, path, stamp)
            await asyncio.to_thread(_finish, self.state.db, action, "failed")
            raise
        if (not better_or_same(row["result"], fresh) or playing(self.state, int(row["id"]))
                or await asyncio.to_thread(changed, path, row)):
            await asyncio.to_thread(_discard_remux_temp, path, stamp)
            await asyncio.to_thread(_update, self.state.db, action, state="failed", detail="no better")
            return None
        hold = _hold_rel(action, str(row["rel_path"]))
        try:
            await _move(self.state, stamp, path, root / hold, _hold_location(self.state, action))
        except BaseException as exc:
            await asyncio.to_thread(_discard_remux_temp, path, stamp)
            if not (isinstance(exc, TimeoutError) and stamp["via"] == "qbit"):
                await asyncio.to_thread(_finish, self.state.db, action, "failed")
            # round 3 (S-a): a slow qBittorrent move stays ``moving``; settle sends the original back
            raise
        await asyncio.to_thread(_update, self.state.db, action, state="held", hold_rel=hold)
        try:
            if _fingerprint(await asyncio.to_thread(temp.lstat)) != version:
                raise Leave("The temporary copy changed.")
            await asyncio.to_thread(_rename, temp, path)
        except BaseException:
            try:
                await _move(self.state, stamp, root / hold, path, str(stamp.get("save_path") or ""))
                await asyncio.to_thread(_finish, self.state.db, action, "failed")
            except Exception:  # noqa: BLE001 - round 3: left held with its place empty, which settle mends (S-c)
                log.info("caretaker remux rollback deferred", extra={"action": action})
            await asyncio.to_thread(_discard_remux_temp, path, stamp)
            raise
        # Publication changes ctime. Only the pinned output can authorize a later Undo or purge.
        made = _fingerprint(await asyncio.to_thread(os.fstat, fd))
        if made[:-1] != version[:-1] or _fingerprint(await asyncio.to_thread(path.lstat)) != made:
            raise Leave("The remuxed copy changed.")
        await asyncio.to_thread(_update, self.state.db, action, stamp=json.dumps(stamp | {"made": made}))
        await asyncio.to_thread(self.state.indexer.index_file, int(row["root_index"]), path)
        log.info("caretaker remuxed a file", extra={"media_id": int(row["id"]), "action": action})
        return action

    async def replace(self, row: dict[str, Any], single: bool = False) -> int:
        """Fetch another copy of this film or episode the way Follow does (well shared, the right year, not the same
        release), as the administrator's download. The duplicate pass sets the broken one aside once the new one is
        checked whole. Returns the action's id."""
        mark = {"single": 1} if single else None  # recorded with the action itself (the night's count of such fixes)
        from app import display
        from app.follow import pick_release
        from app.routers.library import cached_titles
        from app.routers.torrents import add_result, record_submission, select_files

        named = await display.describe(self.state, row, await asyncio.to_thread(cached_titles, self.state))
        title_id, kind = named.get("title_id"), named.get("kind")
        if not title_id or kind not in ("movie", "series"):
            return await asyncio.to_thread(_record, self.state.db, "replace", "failed", row, detail="unknown title",
                                         stamp=mark)
        title = await self.state.entertainment.detail(kind, title_id)
        season, episode = named.get("season"), named.get("episode")
        found = await asyncio.wait_for(self.state.releases.find(title, season, episode), 120)
        own = releases.normalize(PurePosixPath(str(row["rel_path"])).stem)

        def fits(r: dict[str, Any]) -> bool:
            if releases.normalize(str(r.get("title") or "")) == own:
                return False
            return kind == "movie" or (r.get("seasons") == [season] and episode in (r.get("episodes") or []))

        pick = pick_release(found, "1080", None, country=title.country, fits=fits)
        if pick is None:
            return await asyncio.to_thread(_record, self.state.db, "replace", "failed", row, detail="no other copy",
                                         stamp=mark)
        added = await add_result(self.state, pick["provider"], pick.get("torrent_url"),
                                 None if pick.get("torrent_url") else pick.get("magnet_url"), pick.get("title", ""))
        await asyncio.to_thread(record_submission, self.state, self.state.settings.admin_username,
                                "joined" if added.joined else "caretaker", added.source, added.info_hash, added.name,
                                added.provider, None, "caretaker")
        select_files(self.state, added)
        log.info("caretaker asked for another copy", extra={"media_id": int(row["id"]), "info_hash": added.info_hash})
        return await asyncio.to_thread(_record, self.state.db, "replace", "queued", row, detail="another copy",
                                     stamp=mark)

    async def tick(self, now: float | None = None) -> int:
        """One look: note presence, delete what is due, and in quiet hours fix and tidy. Returns actions taken."""
        now = time.time() if now is None else now
        self._offset = now - time.time()
        present = not await self._calm()
        with contextlib.suppress(Exception):
            present = present or await asyncio.to_thread(_seen_lately, self.state.db, now)
        await self._note(present, now)
        cfg = await asyncio.to_thread(config, self.state.db)
        # Manual moves and Undo must finish even with automatic care disabled. Purge stays off.
        await settle(self.state, manual_only=not cfg["enabled"], now=now)
        if not cfg["enabled"]:
            return 0
        await purge(self.state, cfg["keep_days"], now)
        await asyncio.to_thread(drop_not_downloaded, self.state)  # day 31: off the card within a tick, any hour
        if present or not self._now_quiet(cfg, now):
            return 0
        window = await asyncio.to_thread(window_end, self.state.db, cfg, now)  # round 7: budgets per quiet window,
        if window != self._night:  # not per UTC day (a UTC+4..+6 night spanned two)
            self._night, self.probed_tonight, self.plan_probed = window, 0, 0
        look_copies = await asyncio.to_thread(planning, self.state.db, cfg, now, "dedupe")  # rounds 5-7: looks first
        look_fixes = await asyncio.to_thread(planning, self.state.db, cfg, now, "fix")
        async with self._lock:
            done = await self.fix_pass(cfg, look=look_fixes) if cfg["auto_fix"] else 0
            # round 7 (S4): no look at copies is claimed while "Remove extra copies" is off
            return done + (await self.dedupe_pass(cfg, plan=look_copies) if cfg["auto_dedupe"] else 0)

    async def _note(self, present: bool, now: float) -> None:
        """#102: presence is bookkeeping. A database another writer holds past the busy timeout skips this sample and
        the pass goes on; someone seen is noted with the hour's next sample."""
        hour = int(now // 3600)
        try:
            await asyncio.to_thread(note, self.state.db, present or self._missed_hour == hour, now)
        except sqlite3.OperationalError as exc:
            if not locked(exc):
                raise
            self._missed_hour = hour if present else self._missed_hour
            log.warning("caretaker skipped a presence note: the database is busy")
        else:
            self._missed_hour = None

    async def run_forever(self) -> None:
        await asyncio.sleep(STARTUP_DELAY)
        with contextlib.suppress(Exception):
            await asyncio.to_thread(seed, self.state.db)
        with contextlib.suppress(Exception):
            await reconcile(self.state)
        while True:
            pause = TICK
            try:
                await self.tick()
            except sqlite3.OperationalError as exc:
                if not locked(exc):
                    log.exception("caretaker pass failed")
                else:
                    pause = self._locked_pause()
            except Exception:  # keep the background loop alive
                log.exception("caretaker pass failed")
            else:
                self._locked_passes = 0
            await asyncio.sleep(pause)

    def _locked_pause(self) -> float:
        """#102: what a busy database stopped waits LOCKED_RETRY, not a whole TICK. R1: a lock that never clears
        isn't retried every 30 s for ever under a WARNING; from LOCKED_STREAK passes in a row the loop waits TICK and
        logs an ERROR a pass, which ``static-dev health`` reports. A pass that gets through resets the count."""
        self._locked_passes += 1
        if self._locked_passes >= LOCKED_STREAK:
            log.error("caretaker pass stopped: the database has been busy for %d passes in a row", self._locked_passes)
            return TICK
        log.warning("caretaker pass stopped: the database is busy; looking again in %.0f s", LOCKED_RETRY)
        return LOCKED_RETRY


def locked(exc: sqlite3.OperationalError) -> bool:
    """True for "database is locked" (or a table): another writer held the lock past the busy timeout."""
    return "locked" in str(exc)


def _identity(best: dict[str, Any], loser: dict[str, Any]) -> str | None:
    """Round 2 (B2, S5), right before a copy is set aside: both are still the files checked, and not one file."""
    if same_file(best["path"], loser["path"]):
        return "the same file as the copy kept"
    if health.not_downloaded(best["path"]) or health.not_downloaded(loser["path"]):  # day 31
        return NOT_DOWNLOADED
    if changed(best["path"], best) or changed(loser["path"], loser):
        return "changed since its check"
    return None


def _replaced_lately(db: Any) -> int:
    """New copies asked for in the last 20 hours (one a night, kept across restarts: the desk's nit)."""
    with db.connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM caretaker_actions WHERE kind = 'replace' AND state = 'queued' "
                                "AND at > ?", (time.time() - 20 * 3600,)).fetchone()[0])


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _why(best: dict[str, Any], loser: dict[str, Any], order: Collection[str],
         wanted: Collection[str] = ("en",)) -> str:
    """The first reason in ``order`` the kept copy won by, in Settings' words: the same tests ``rank`` used (day 31,
    the lead: "in your language" was said whenever the languages differed at all, a track the household doesn't speak
    included, while the size decided)."""
    for name in order:
        if name == "complete" and best["complete"] != loser["complete"]:
            return "kept the complete copy"
        if name == "quality" and best["tier"] != loser["tier"]:
            return f"kept the {best['tier']}p copy"
        if name == "language" and _spoken(best, wanted) != _spoken(loser, wanted):
            return "kept the copy in your language"
        if name == "picture" and _rate(best) != _rate(loser):
            return "kept the copy with more picture"
        if name == "smaller" and best["size"] != loser["size"]:
            return "kept the smaller copy"
    return "kept one copy"


def better_or_same(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Is a remux's check no worse than the original's: as good a status, no issue the original didn't have, and the
    same length (within 1 %)?"""
    worse = {"ok": 0, "warning": 1, "bad": 2, "unreadable": 3}
    if worse.get(after.get("status"), 3) > worse.get(before.get("status"), 3):
        return False
    old = {i.get("code") for i in before.get("issues") or []}
    if any(i.get("code") not in old for i in after.get("issues") or []):
        return False
    a, b = float(after.get("duration") or 0), float(before.get("duration") or 0)
    return b > 0 and abs(a - b) <= b * 0.01


def _remux(src: Path, dst: Path) -> None:
    """FFmpeg copies every stream into a fresh container: new timestamps (genpts) and a new index. Blocking."""
    size = src.stat().st_size
    run = health._run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-fflags", "+genpts",
                       "-protocol_whitelist", "file", "-i", str(src), "-map", "0", "-c", "copy",
                       *(["-movflags", "+faststart"] if REMUX_FORMATS[src.suffix.lower()] == "mp4" else []),
                       "-f", REMUX_FORMATS[src.suffix.lower()], str(dst)],
                      60.0 + size / (REMUX_MB_PER_SECOND * 2**20))
    if run.returncode != 0 or not dst.is_file():
        raise health.CheckFailed("the remux failed")


def _note_timestamps(db: Any, row: dict[str, Any], broken: bool) -> None:
    """Keep the timestamp look with the file's current result, as the subtitle look is kept (looked at once)."""
    with db.connect() as conn:
        conn.execute("UPDATE media_health SET result = json_set(result, '$.timestamps', json(?)) WHERE media_id = ? "
                     "AND rel_path = ? AND size = ? AND mtime = ?",
                     (json.dumps({"broken": broken}), int(row["id"]), str(row["rel_path"]), int(row["size"]),
                      float(row["mtime"])))


def _seen_lately(db: Any, now: float) -> bool:
    """Was any account active in the last ``TICK`` (presence only)?"""
    with db.connect() as conn:
        return conn.execute("SELECT 1 FROM account_activity WHERE last_seen_at > ? LIMIT 1",
                            (now - TICK,)).fetchone() is not None


def service(state: Any) -> Caretaker:
    """The app's caretaker (one per AppState)."""
    svc = getattr(state, "_caretaker", None)
    if svc is None:
        svc = Caretaker(state)
        state._caretaker = svc
    return svc
