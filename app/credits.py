"""End credits: where an episode's closing credits start, so the player offers the next episode then.

Closing credits are almost always white text on a pure black background. The last few minutes of the
file are sampled every 2 s (keyframes only, scaled to 64x36 grey) and a frame counts as credits when
most of it is near-pure black and almost none of it is merely dark: a dark *scene* is full of dim
pixels (grain, shadows), black credits are not. The credits are the run of such frames that lasts to
the end of the file (a few seconds of distributor logo may follow). Measurements and limits:
docs/CREDITS.md.

When that finds nothing, the last DENSE seconds are decoded frame by frame (sparse x265 keyframes hide short
cards) and an opening card is looked for: lettering on black, then credits over a picture (day 24, Mr Halfway;
docs/EPISODES.md "Day 24: credits on 10-bit and dark endings").

A dense crew roll can link two runs of black cards. If the picture still gives no
answer, an explicit closing chapter near the end can mark credits on another background.
See docs/PILOT-CREDITS.md for the episode checks and remaining misses.

Results are kept in SQLite (``probe_cache``) per file, size and modification time; ``None`` (no black
credits found) is kept too, so the player falls back to its end card (at ``guess``) without asking again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from app import jobs

log = logging.getLogger(__name__)

VERSION = 5  # v4 could find only the last language roll. Revisit on play, never by sweeping the drive.
# Day 24: found starts of these versions still stand (the new rule only answers where the keyframe pass found none).
# Day 29: not version 2's: a start found after a studio logo is looked at again (``find_start``).
# Day 36: not version 3's: multi-card credits before post-credits scenes were found late or missed (``find_card``).
KEEP_FOUND = (1,)
TAIL = 420.0  # seconds of the file's end that are sampled
STEP = 2  # seconds between samples
WIDTH, HEIGHT = 64, 36
BLACK = 16  # luma below this is "black", after converting to full range (where black is 0)
DIM = 40  # luma from BLACK up to here is "dim": shadows and grain of a dark scene
MIN_BLACK = 0.75  # share of black pixels in a credits frame (the rest is mostly bright text)
MAX_DIM = 0.05  # share of dim pixels allowed in a credits frame; dark scenes measured 0.09 to 0.3
END_LOGO = 20.0  # seconds after the credits that may be something else (a network logo; Apple TV+ ~16 s)
GAP = 6.0  # longest stretch inside the credits that may not look like credits (a title card)
MIN_RUN = 20.0  # shorter black runs are a fade, not credits
DENSE = 100.0  # seconds at the end decoded frame by frame when the keyframe pass finds nothing
DENSE_STEP = 1
TEXT = 48  # a pixel this bright in a black frame is lettering: credits cards 68-89 at 64x36, a fade to black 0-2
CARD_RUN = 5.0  # an opening card on black lasts this long at least (Mr Halfway: 6-22 s)...
CARD_LEFT = 90.0  # ...and starts at most this long before the end (Mr Halfway: 56-70 s)
POST_CREDITS_LEFT = 150.0  # a full (>= MIN_RUN) credits block may sit ahead of a post-credits scene up to here
POST_CREDITS_FLOOR = 0.85  # ...never before 85% of runtime (app.js UP_NEXT_FLOOR / playback.py FINISH_FLOOR)
GUESS = 78.0  # no credits found: the card is offered this long before the end, the median of 62 found (IQR 72-90 s)
TIMEOUT = 600.0

_slots = asyncio.Semaphore(1)
_memory: dict[str, float | None] = {}  # by _key


def is_credits_frame(frame: bytes) -> bool:
    n = len(frame)
    if not n:
        return False
    black = sum(1 for v in frame if v < BLACK) / n
    dim = sum(1 for v in frame if BLACK <= v < DIM) / n
    return black >= MIN_BLACK and dim <= MAX_DIM


def has_text(frame: bytes) -> bool:
    return any(v >= TEXT for v in frame)


def _blocks(flags: list[bool], texts: list[bool], first: float, step: float) -> list[tuple[float, float, float, float]]:
    """Contiguous credits blocks ``(start_at, span_s, credits_s, text_s)`` joining runs separated by at most ``GAP``."""
    out: list[tuple[float, float, float, float]] = []
    i, n = 0, len(flags)
    while i < n:
        if not flags[i]:
            i += 1
            continue
        begin = end = i
        gap, j = 0.0, i + 1
        while j < n:
            if flags[j]:
                end, gap = j, 0.0
            else:
                gap += step
                if gap > GAP:
                    break
            j += 1
        credits_s = sum(1 for f in flags[begin:end + 1] if f) * step
        text_s = sum(1 for f, t in zip(flags[begin:end + 1], texts[begin:end + 1], strict=True) if f and t) * step
        out.append((first + begin * step, (end - begin + 1) * step, credits_s, text_s))
        i = end + 1
    return out


def find_card(flags: list[bool], texts: list[bool], first: float, duration: float,
              step: float = DENSE_STEP) -> float | None:
    """Where an opening card or multi-card credits block starts: the last credits block with lettering (adjacent runs
    within GAP joined so a 1-2 s transition between cards keeps the block's start), starting at least END_LOGO before
    the end and within CARD_LEFT (or POST_CREDITS_LEFT / POST_CREDITS_FLOOR for a full >= MIN_RUN block)."""
    max_full = min(POST_CREDITS_LEFT, duration * (1.0 - POST_CREDITS_FLOOR))
    found = None
    for at, span, credits_s, text_s in _blocks(flags, texts, first, step):
        left = duration - at
        if left < END_LOGO or text_s <= 0:
            continue
        if ((credits_s >= CARD_RUN and left <= CARD_LEFT)
                or (span >= MIN_RUN and credits_s >= MIN_RUN / 2 and text_s >= CARD_RUN and left <= max_full)):
            found = at
    return found


def find_post_credits(flags: list[bool], texts: list[bool], first: float, duration: float,
                      step: float = STEP) -> float | None:
    """A full black-with-text credits block (>= MIN_RUN, >= MIN_RUN/2 credits frames, >= CARD_RUN of text frames)
    ahead of a post-credits scene."""
    max_full = min(POST_CREDITS_LEFT, duration * (1.0 - POST_CREDITS_FLOOR))
    found = None
    for at, span, credits_s, text_s in _blocks(flags, texts, first, step):
        if (span >= MIN_RUN and credits_s >= MIN_RUN / 2 and text_s >= CARD_RUN
                and END_LOGO <= duration - at <= max_full):
            found = at
    return found


def find_start(flags: list[bool], first: float, duration: float, step: float = STEP) -> float | None:
    """Seconds into the file where the credits start. ``flags[i]`` is sample *i*, at ``first + i * step``.

    Day 29 (owner P0, docs/GET-AND-PLAY.md "Day 29: the next episode, without stopping"): the credits are runs of
    credits frames (gaps of up to GAP inside each), the last one ending within END_LOGO of the end and each starting
    at most END_LOGO after the one before: a studio logo between the cast and a dubbing card, or a crew card busy
    enough that its lettering reads as dim, splits them. The start is the first run of MIN_RUN or longer. Before, only
    the last run counted: Brannock S1 E1's card came 2 minutes into its credits, after the Paramount logo."""
    times = [first + i * step for i in range(len(flags))]
    i = len(flags) - 1
    while i >= 0 and not flags[i] and duration - times[i] <= END_LOGO:
        i -= 1
    start = None
    while i >= 0 and flags[i]:
        begin, gap = i, 0.0
        for j in range(i, -1, -1):
            if flags[j]:
                begin, gap = j, 0.0
            else:
                gap += step
                if gap > GAP:
                    break
        if times[i] - times[begin] + step >= MIN_RUN:
            start = times[begin]
        i = begin - 1  # the run before, if it ends at most END_LOGO before this one starts
        while i >= 0 and not flags[i] and times[begin] - times[i] <= END_LOGO:
            i -= 1
    return start


def _args(path: Path, start: float, step: int = STEP, dense: bool = False) -> list[str]:
    pick = f"fps=fps=1/{step}:start_time=0:round=up"  # the last decoded frame at or before each sample time
    # Dense: every reference frame (100 s of 1080p HEVC took 7 s under nice), not only keyframes (~10 s apart in x265).
    skip = ["-skip_frame", "noref", "-skip_loop_filter", "all"] if dense else ["-skip_frame", "nokey"]
    return [
        shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-threads", "2",
        *skip, "-ss", f"{start:.3f}", "-protocol_whitelist", "file", "-i", str(path),
        "-map", "0:v:0", "-an", "-sn", "-dn",
        "-vf", f"{pick},scale={WIDTH}:{HEIGHT}:flags=area:out_range=full,format=gray", "-f", "rawvideo", "-",
    ]


def _frames(path: Path, start: float, step: int, dense: bool, prefix: tuple[str, ...]) -> list[bytes]:
    proc = subprocess.run([*prefix, *_args(path, start, step, dense)], capture_output=True,  # noqa: S603
                          timeout=TIMEOUT, check=True)
    size = WIDTH * HEIGHT
    return [proc.stdout[i:i + size] for i in range(0, len(proc.stdout) - size + 1, size)]


def _fine_print(frame: bytes) -> bool:
    """Only bridge already established titles. Dense type is dim at 64x36 but has black margins."""
    if not frame or not TEXT <= max(frame) <= 110:
        return False
    if sum(v < BLACK for v in frame) < len(frame) * MIN_BLACK:
        return False
    edges = sum(v >= BLACK for i, v in enumerate(frame) if i % WIDTH < 6 or i % WIDTH >= WIDTH - 6)
    return edges <= 12 and sum(v >= DIM for v in frame) >= 24


def _before_roll(frames: list[bytes], flags: list[bool], first: float, start: float, duration: float) -> float:
    """The first names, dense crew roll, then a second language's credits. No extra decode."""
    end = round((start - first) / STEP)
    if end * STEP < MIN_RUN * 2:
        return start
    texts = [has_text(f) for f in frames[:end]]
    for at, span, strict, lettering in reversed(_blocks(flags[:end], texts, first, STEP)):
        if at < duration * POST_CREDITS_FLOOR or start - at > 150:
            break
        if strict < MIN_RUN or lettering < MIN_RUN * 0.75:
            continue
        between = frames[round((at + span - first) / STEP):end]
        # Allow a single transition frame at the logo. A scene breaks the link.
        if len(between) * STEP >= MIN_RUN and all(_fine_print(f) for f in between[:-1]):
            return at
        break
    return start


def _chapters(path: Path, prefix: tuple[str, ...]) -> list[dict[str, Any]]:
    """Optional container metadata. No second probe for a successful picture match."""
    probe = shutil.which("ffprobe")
    if not probe or not path.is_file():
        return []
    with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
        result = subprocess.run(  # noqa: S603 - fixed arguments, the same resolved file as _frames
            [*prefix, probe, "-v", "error", "-protocol_whitelist", "file", "-show_entries",
             "chapter=start_time,end_time:chapter_tags=title", "-of", "json", "--", str(path)],
            capture_output=True, check=True, timeout=8)
        return json.loads(result.stdout).get("chapters", [])
    return []


def _closing_chapter(path: Path, duration: float, prefix: tuple[str, ...]) -> float | None:
    """For patterned backgrounds accept a labelled final roll, with room only for a short ident."""
    for chapter in reversed(_chapters(path, prefix)[-2:]):
        title = chapter.get("tags", {}).get("title", "")
        if title.strip().casefold() not in {"credits", "end credits", "closing credits"}:
            continue
        with contextlib.suppress(KeyError, TypeError, ValueError):
            at, end = float(chapter["start_time"]), float(chapter["end_time"])
            if (at >= duration * POST_CREDITS_FLOOR and 15 <= duration - at <= 60
                    and end - at >= 15 and -1 <= duration - end <= 5):
                return at
    return None


def detect(path: Path, duration: float, prefix: tuple[str, ...] = ()) -> float | None:
    """Run the sampler (blocking). Raises on an ffmpeg failure or timeout: that is not a verdict."""
    kf_first = max(0.0, duration - TAIL)
    kf_frames = _frames(path, kf_first, STEP, False, prefix)
    kf_flags = [is_credits_frame(f) for f in kf_frames]
    start = find_start(kf_flags, kf_first, duration)
    if start is not None:
        return _before_roll(kf_frames, kf_flags, kf_first, start, duration)
    first = max(0.0, duration - DENSE)
    frames = _frames(path, first, DENSE_STEP, True, prefix)
    flags = [is_credits_frame(f) for f in frames]
    start = find_start(flags, first, duration, DENSE_STEP)
    if start is not None:
        return start
    card = find_card(flags, [has_text(f) for f in frames], first, duration)
    if card is None or card <= first + GAP:
        post = find_post_credits(kf_flags, [has_text(f) for f in kf_frames], kf_first, duration)
        if post is not None and (card is None or post < card):
            return post
    return card if card is not None else _closing_chapter(path, duration, prefix)


def _key(path: Path, stamp: tuple[int, float], version: int = VERSION) -> str:
    return json.dumps(["credits", version, str(path), int(stamp[0]), float(stamp[1])])


def cached(db: Any, path: Path, stamp: tuple[int, float]) -> tuple[bool, float | None]:
    """(known, start). Unknown files have not been looked at yet, or only by an older rule that found nothing."""
    key = _key(path, stamp)
    if key in _memory:
        return True, _memory[key]
    with contextlib.suppress(Exception), db.connect() as conn:
        row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (key,)).fetchone()
        if row is not None:
            start = json.loads(row["plan"]).get("start")
            _memory[key] = start
            return True, start
        for old in KEEP_FOUND:
            row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (_key(path, stamp, old),)).fetchone()
            start = json.loads(row["plan"]).get("start") if row is not None else None
            if start is not None:
                _memory[key] = start
                return True, start
    return False, None


def looked_at(db: Any, path: Path, stamp: tuple[int, float]) -> bool:
    """Whether any rule, this one or an older, has answered for the file. The background pass skips those: an
    older "none" is looked at again on play only, so a rule change never sweeps the film drive (day 24)."""
    if cached(db, path, stamp)[0]:
        return True
    with contextlib.suppress(Exception), db.connect() as conn:
        keys = [_key(path, stamp, old) for old in range(1, VERSION)]
        return conn.execute(f"SELECT 1 FROM probe_cache WHERE cache_key IN ({','.join('?' * len(keys))})",  # noqa: S608
                            keys).fetchone() is not None
    return False


def guess(duration: float) -> float | None:
    """Where the player offers the next episode when no credits were found (an offer only: docs/EPISODES.md)."""
    return duration - GUESS if duration > 2 * GUESS else None


def _store(db: Any, path: Path, stamp: tuple[int, float], start: float | None) -> None:
    key = _key(path, stamp)
    _memory[key] = start
    with contextlib.suppress(Exception), db.connect() as conn:  # a cache: never fail playback over it
        conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (key, json.dumps({"start": start}), time.time()))


async def credits_start(db: Any, path: Path, duration: float, stamp: tuple[int, float],
                        prefix: tuple[str, ...] = ()) -> float | None:
    """Where the credits start (cached), or None when the file has no black closing credits or could not
    be read. One file is sampled at a time."""
    if _key(path, stamp) in _memory:
        return _memory[_key(path, stamp)]
    # The SQLite lookup and store run in a worker thread: on the event loop a stalled disk froze every request
    # (round-2 audit #9, credits.py:125-137).
    known, start = await asyncio.to_thread(cached, db, path, stamp)
    if known:
        return start
    async with _slots:
        known, start = await asyncio.to_thread(cached, db, path, stamp)  # another request may have finished it
        if known:
            return start
        try:
            start = await jobs.run(detect, path, duration, prefix)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("credits detection failed", extra={"path": path.name, "error": exc.__class__.__name__})
            return None
    await asyncio.to_thread(_store, db, path, stamp, start)
    log.info("credits detected" if start is not None else "no black credits found",
             extra={"path": path.name, "before_end": round(duration - start, 1) if start is not None else None})
    return start
