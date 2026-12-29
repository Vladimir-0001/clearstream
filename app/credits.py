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
As a last resort, look for repeated dark lettering on fixed pale artwork (docs/PILOT-CREDITS.md).

Results are kept in SQLite (``probe_cache``) per file, size and modification time; ``None`` (no black
credits found) is kept too, so the player falls back to its end card (at ``guess``) without asking again.

Day 51 (owner P0): a start alone is not enough for the Up next countdown. Some endings put a scene after the
credits (a post-credits tag), and a 15 s countdown that starts at the credits skips it. So every verdict also says
whether the ending is ``final``: the credits run itself reaches the end of the file, with no break longer than
FINAL_BREAK after its start. Only a final ending gets the card at the credits; the start still marks the episode
watched (playback.py ``_finish_point``). Measurements: docs/CREDITS.md "Day 51".
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, NamedTuple

from app import gpu, jobs

log = logging.getLogger(__name__)

VERSION = 7  # v7 adds ``final``. A v6 "none" stays known; older found starts are read again on play (docs/CREDITS.md).
# Day 24: found starts of these versions still stand (the new rule only answers where the keyframe pass found none).
# Day 29: not version 2's: a start found after a studio logo is looked at again (``find_start``).
# Day 36: not version 3's: multi-card credits before post-credits scenes were found late or missed (``find_card``).
KEEP_FOUND = (6, 5, 1)
KEEP_NONE = 6  # a v6 "none" is v7's "none": the start rules did not change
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
FINAL_BREAK = 16.0  # s of non-credits after a final ending's credits start (99 files: logos 0-12 s, scenes 22 s+)
GUESS = 78.0  # no credits found: the card is offered this long before the end, the median of 62 found (IQR 72-90 s)
TIMEOUT = 600.0
YIELD_POLL = 0.25  # s between looks for a viewer on the GPU while a scan decodes there (#122: it stops within ~1 s)
GPU_TIMEOUT = 90.0  # one GPU pass's limit; the slowest whole scan measured took 18.8 s (#122). The CPU gets the rest
GPU_REST = gpu.RECHECK_SECONDS  # after a GPU pass fails or hangs, scans stay on the CPU this long (an iGPU hang recurs)
THREADS = 2  # decode threads on a busy host...
MAX_THREADS = 6  # ...and on an idle one. A 4K HEVC dense pass: 23 s with 2, 17 s with 6 on a loaded 8-core PC (#122)

_slots = asyncio.Semaphore(1)
_gpu_rest_until = 0.0  # time.monotonic() before which scans do not use the GPU (GPU_REST)
_memory: dict[str, tuple[float | None, bool | None]] = {}  # by _key: (start, final); final None = an old row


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


def _threads() -> int:
    """Decode threads: the idle cores, from THREADS to MAX_THREADS. ffmpeg's decoders give the same frames at any
    thread count (bit-exact), so this changes how fast a verdict comes, never which. nice 19 keeps the extra
    threads behind a viewer's stream."""
    try:
        idle = min(len(os.sched_getaffinity(0)), _cpu_quota()) - os.getloadavg()[0]
    except (AttributeError, OSError):
        return THREADS
    return max(THREADS, min(MAX_THREADS, int(idle)))


def _cpu_quota(path: Path = Path("/sys/fs/cgroup/cpu.max")) -> float:
    """The container's CPU quota (compose ``cpus:``, cgroup v2 ``cpu.max``); inf when there is none or it cannot be
    read."""
    try:
        quota, period = path.read_text().split()[:2]
        return int(quota) / int(period) if quota != "max" else float("inf")
    except (OSError, ValueError, ZeroDivisionError):
        return float("inf")


class HwDecode(NamedTuple):
    """#122: the GPU decodes, the CPU still makes the 64x36 grey frames from what it hands back (``_args``)."""
    encoder: str  # gpu.CUDA (NVDEC) or gpu.VAAPI (Intel)
    input: tuple[str, ...]  # gpu.cuda_input() / gpu.vaapi_input(node)
    download: str  # the surfaces' format: p010le for 10-bit pictures, nv12 otherwise


def _args(path: Path, start: float, step: int = STEP, dense: bool = False, threads: int = THREADS,
          hw: HwDecode | None = None) -> list[str]:
    pick = f"fps=fps=1/{step}:start_time=0:round=up"  # the last decoded frame at or before each sample time
    # Dense: every reference frame (100 s of 1080p HEVC took 7 s under nice), not only keyframes (~10 s apart in x265).
    skip = ["-skip_frame", "noref", "-skip_loop_filter", "all"] if dense else ["-skip_frame", "nokey"]
    # #122: with ``hw`` only the picked frames leave the GPU (hwdownload after ``fps``): 98 of a 4K dense pass's ~800.
    download = f"hwdownload,format={hw.download}," if hw else ""
    return [
        shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-threads", str(threads),
        *(hw.input if hw else ()), *skip, "-ss", f"{start:.3f}", "-protocol_whitelist", "file", "-i", str(path),
        "-map", "0:v:0", "-an", "-sn", "-dn",
        "-vf", f"{pick},{download}scale={WIDTH}:{HEIGHT}:flags=area:out_range=full,format=gray", "-f", "rawvideo", "-",
    ]


def _split(out: bytes) -> list[bytes]:
    size = WIDTH * HEIGHT
    return [out[i:i + size] for i in range(0, len(out) - size + 1, size)]


def _read(args: list[str], prefix: tuple[str, ...], timeout: float) -> list[bytes]:
    proc = subprocess.run([*prefix, *args], capture_output=True, timeout=timeout, check=True)  # noqa: S603
    return _split(proc.stdout)


def _gpu_resting() -> bool:
    """A GPU pass failed or hung within GPU_REST: scans stay on the CPU until then."""
    return time.monotonic() < _gpu_rest_until


def _viewer_on_gpu() -> bool:
    """A viewer's stream holds a GPU session (``gpu.claim``/``gpu.hold``; a scan never takes one)."""
    return bool(gpu.status()["active"])


def _read_gpu(args: list[str], prefix: tuple[str, ...], timeout: float) -> list[bytes] | None:
    """``_read`` on the GPU that steps aside: when a viewer's stream starts on the GPU, this ffmpeg is stopped within
    YIELD_POLL and None comes back (lead, #122: a viewer always wins; a scan and 2 films on the chip were never
    measured). ``communicate`` keeps collecting output across its time-outs, so nothing is lost while it watches."""
    deadline = time.monotonic() + timeout
    with subprocess.Popen([*prefix, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:  # noqa: S603
        while True:
            try:
                out, err = proc.communicate(timeout=YIELD_POLL)
                break
            except subprocess.TimeoutExpired:
                yielded = _viewer_on_gpu()
                if yielded or time.monotonic() >= deadline:
                    proc.kill()
                    proc.communicate()
                    if yielded:
                        return None
                    raise subprocess.TimeoutExpired(args, timeout) from None
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, args, out, err)
    return _split(out)


def _frames(path: Path, start: float, step: int, dense: bool, prefix: tuple[str, ...],
            hw: HwDecode | None = None) -> list[bytes]:
    """One pass's frames. #122: on the GPU when ``hw`` is given, the GPU is not resting and no viewer's stream is on
    it. A viewer who starts meanwhile stops the GPU run (``_read_gpu``); that, any GPU error, no frames from it, or
    GPU_TIMEOUT gone, and the CPU reads the pass again at the caller's low priority (``prefix``), in the time that is
    left of the same TIMEOUT. A GPU failure (not a yield) rests the GPU for scans for GPU_REST, this scan's next
    pass included."""
    global _gpu_rest_until
    began = time.monotonic()
    if hw is not None and not _gpu_resting() and not _viewer_on_gpu():
        error = "no frames"
        try:
            frames = _read_gpu(_args(path, start, step, dense, THREADS, hw), prefix, min(GPU_TIMEOUT, TIMEOUT))
            if frames:
                return frames
            if frames is None:
                error = ""
                log.info("credits scan gave the gpu to a viewer; using the cpu", extra={"encoder": hw.encoder})
        except subprocess.CalledProcessError as exc:
            error = (exc.stderr or b"").decode(errors="replace")[-300:]
        except (OSError, subprocess.SubprocessError) as exc:
            error = exc.__class__.__name__
        if error:
            _gpu_rest_until = time.monotonic() + GPU_REST
            log.info("credits gpu decode failed; using the cpu", extra={"encoder": hw.encoder, "error": error,
                                                                         "rest_seconds": GPU_REST})
    left = TIMEOUT - (time.monotonic() - began)
    if left <= 0:
        raise subprocess.TimeoutExpired("ffmpeg", TIMEOUT)
    return _read(_args(path, start, step, dense, _threads()), prefix, left)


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


def _ink_lines(frame: bytes) -> bool:
    """Sparse dark strokes with light space above or below, not a solid changing panel."""
    ink = [i for i, v in enumerate(frame) if v < 126 and 16 <= i % WIDTH < 48 and 6 <= i // WIDTH < 29]
    return (24 <= len(ink) <= 180
            and sum(frame[i - WIDTH] > 145 or frame[i + WIDTH] > 145 for i in ink) >= len(ink) * 0.25)


def _paper_roll(frames: list[bytes], first: float, duration: float) -> float | None:
    """Dark lettering on fixed artwork. Use only the existing 1 Hz tail after all other checks miss."""
    size = WIDTH * HEIGHT
    if abs(first + len(frames) - duration) >= 1 or any(len(f) != size for f in frames):
        return None
    # Work back from a short dark logo. A return to a normal scene must break the match.
    end = len(frames)
    while end and sum(v < BLACK for v in frames[end - 1]) >= size * 0.85:
        end -= 1
    if not 3 <= len(frames) - end <= 12:
        return None
    begin = end
    while begin and sum(v >= 150 for v in frames[begin - 1]) >= size * 0.60:
        begin -= 1
    at = first + begin
    if not begin or end - begin < MIN_RUN or duration - at > 60 or at < duration * POST_CREDITS_FLOOR:
        return None

    paper = frames[begin]
    if sum(abs(a - b) > 30 for a, b in zip(paper, frames[begin - 1], strict=True)) < size // 3:
        return None  # no clear cut away from the story
    margin = [i for i in range(size) if not 16 <= i % WIDTH < 48 and 4 <= i // WIDTH < 32]
    if sum(paper[i] >= 150 for i in margin) < len(margin) * 0.70 or sum(paper[i] < 126 for i in margin) < 32:
        return None  # require a drawing, not a blank field

    if not _ink_lines(paper):
        return None
    cards = [paper]
    held = 1
    tall = 0
    for frame in frames[begin + 1:end]:
        if sum(abs(frame[i] - paper[i]) > 12 for i in margin) > 4:
            return None
        last = cards[-1]
        changed = [i for i, (a, b) in enumerate(zip(frame, last, strict=True)) if abs(a - b) > 28]
        if len(changed) <= 5:
            held += 1
            continue
        # Distinct pages held for several seconds. Reject motion, flashing and alternating stills.
        if not 2 <= held <= 4 or not 15 <= len(changed) <= 320 or not _ink_lines(frame):
            return None
        if any(sum(abs(a - b) > 28 for a, b in zip(frame, old, strict=True)) < 15 for old in cards[:-1]):
            return None
        if (len({i // WIDTH for i in changed}) >= 9
                and sum(frame[i] < 126 and last[i] >= 150 for i in changed) >= 10
                and sum(last[i] < 126 and frame[i] >= 150 for i in changed) >= 10):
            tall += 1  # replacement lines of ink across the page, not one subtitle
        cards.append(frame)
        held = 1
    return at if 2 <= held <= 4 and len(cards) >= 9 and tall >= 5 else None


def _longest_break(flags: list[bool], first: float, duration: float, step: float, start: float) -> float:
    """The longest stretch from ``start`` on that does not look like credits, the unsampled last seconds included:
    a scene after the credits is a long break, a short end logo or a fade between cards is not."""
    longest = run = 0.0
    for i, flag in enumerate(flags):
        if first + i * step >= start - step / 2:
            run = 0.0 if flag else run + step
            longest = max(longest, run)
    return max(longest, run + max(0.0, duration - (first + len(flags) * step)))


def detect_ending(path: Path, duration: float, prefix: tuple[str, ...] = (),
                  hw: HwDecode | None = None) -> tuple[float | None, bool]:
    """(start, final): where the credits start and whether nothing but credits follows them (day 51). Blocking;
    raises on an ffmpeg failure or timeout: that is not a verdict. ``hw``: decode on the GPU (#122, ``_decoder``)."""
    kf_first = max(0.0, duration - TAIL)
    on_gpu = {"hw": hw} if hw else {}  # test fakes of ``_frames`` take no ``hw``
    kf_frames = _frames(path, kf_first, STEP, False, prefix, **on_gpu)
    kf_flags = [is_credits_frame(f) for f in kf_frames]
    start = find_start(kf_flags, kf_first, duration)
    if start is not None:
        final = _longest_break(kf_flags, kf_first, duration, STEP, start) <= FINAL_BREAK
        return _before_roll(kf_frames, kf_flags, kf_first, start, duration), final
    first = max(0.0, duration - DENSE)
    frames = _frames(path, first, DENSE_STEP, True, prefix, **on_gpu)
    flags = [is_credits_frame(f) for f in frames]
    start = find_start(flags, first, duration, DENSE_STEP)
    if start is not None:
        return start, _longest_break(flags, first, duration, DENSE_STEP, start) <= FINAL_BREAK
    card = find_card(flags, [has_text(f) for f in frames], first, duration)
    if card is None or card <= first + GAP:
        post = find_post_credits(kf_flags, [has_text(f) for f in kf_frames], kf_first, duration)
        if post is not None and (card is None or post < card):
            return post, False  # a scene follows by definition
    if card is not None:
        # An opening card then credits over the picture reads like a scene: not provably final.
        return card, _longest_break(flags, first, duration, DENSE_STEP, card) <= FINAL_BREAK
    chapter = _closing_chapter(path, duration, prefix)
    if chapter is not None:
        return chapter, True  # the labelled roll ends within 5 s of the file's end
    paper = _paper_roll(frames, first, duration)
    return paper, paper is not None  # the pages run up to a dark logo of at most 12 s


def detect(path: Path, duration: float, prefix: tuple[str, ...] = ()) -> float | None:
    """Where the credits start (blocking). Raises on an ffmpeg failure or timeout: that is not a verdict."""
    return detect_ending(path, duration, prefix)[0]


def _key(path: Path, stamp: tuple[int, float], version: int = VERSION) -> str:
    return json.dumps(["credits", version, str(path), int(stamp[0]), float(stamp[1])])


def _lookup(db: Any, path: Path, stamp: tuple[int, float]) -> tuple[bool, float | None, bool | None]:
    """(known, start, final). ``final`` is None for a start an older rule found: read the file again to know it."""
    key = _key(path, stamp)
    if key in _memory:
        return True, *_memory[key]
    with contextlib.suppress(Exception), db.connect() as conn:
        row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (key,)).fetchone()
        if row is not None:
            plan = json.loads(row["plan"])
            start = plan.get("start")
            final = bool(plan.get("final")) if start is not None else False
            _memory[key] = start, final
            return True, start, final
        for old in KEEP_FOUND:
            row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (_key(path, stamp, old),)).fetchone()
            if row is None:
                continue
            start = json.loads(row["plan"]).get("start")
            if start is not None:
                _memory[key] = start, None
                return True, start, None
            if old == KEEP_NONE:
                _memory[key] = None, False
                return True, None, False
    return False, None, None


def cached(db: Any, path: Path, stamp: tuple[int, float]) -> tuple[bool, float | None]:
    """(known, start). Unknown files have not been looked at yet, or only by an older rule that found nothing."""
    known, start, _final = _lookup(db, path, stamp)
    return known, start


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


def _store(db: Any, path: Path, stamp: tuple[int, float], start: float | None, final: bool = True) -> None:
    key = _key(path, stamp)
    _memory[key] = start, final
    with contextlib.suppress(Exception), db.connect() as conn:  # a cache: never fail playback over it
        conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (key, json.dumps({"start": start, "final": final}), time.time()))


def _decoder(video: dict[str, Any] | None) -> HwDecode | None:
    """#122 part 2: the GPU decodes a credits scan when the last detection says it decodes this ``video``, no viewer's
    stream has a GPU session (``status()["active"]``: a scan never queues next to a stream) and no GPU pass failed
    within GPU_REST. It takes no slot (``gpu.claim``): a viewer who starts during a scan finds every session free for
    them, and the scan steps off the chip (``_read_gpu``). None: the CPU decodes, as before. Full-range (yuvj) video
    stays on the CPU: none of the measured files was yuvj, so its range through ``hwdownload`` is unproven.

    Same verdicts either way, checked on 12 files (docs/CREDITS.md "#122 part 2"): the hardware decoders give the
    spec's pictures, and the 64x36 grey frames are still made by the CPU's own scale after ``hwdownload``."""
    found = gpu.current()  # no detection started here: gpu.start() runs at app start (transcode)
    pix_fmt = str((video or {}).get("pix_fmt") or "")
    if not gpu.can_decode(found, video) or gpu.status()["active"] or _gpu_resting() or pix_fmt.startswith("yuvj"):
        return None
    intel = found.vendor == gpu.INTEL
    encoder = gpu.VAAPI if intel else gpu.CUDA
    return HwDecode(encoder, tuple(gpu.vaapi_input(found.node or None) if intel else gpu.cuda_input()),
                    "p010le" if "10" in pix_fmt else "nv12")


async def credits_verdict(db: Any, path: Path, duration: float, stamp: tuple[int, float],
                          prefix: tuple[str, ...] = (),
                          video: dict[str, Any] | None = None) -> tuple[float | None, bool]:
    """(start, final), cached. A start an older rule found is read again here, on play only, one file at a time:
    1-5 s for most files, up to about 2 minutes for a card ending on a busy host. Until then, or when that read
    fails, the answer is (start, False): no countdown over what may be a scene. None when the file has no black
    closing credits or could not be read. ``video`` (the probe's stream: codec, pix_fmt) lets the GPU decode (#122)."""
    key = _key(path, stamp)
    if key in _memory and _memory[key][1] is not None:
        return _memory[key][0], bool(_memory[key][1])
    # The SQLite lookup and store run in a worker thread: on the event loop a stalled disk froze every request
    # (round-2 audit #9, credits.py:125-137).
    known, start, final = await asyncio.to_thread(_lookup, db, path, stamp)
    if known and final is not None:
        return start, final
    async with _slots:
        known, start, final = await asyncio.to_thread(_lookup, db, path, stamp)  # another request may have finished
        if known and final is not None:
            return start, final
        old = start
        hw = _decoder(video)
        began = time.monotonic()
        try:
            # Test fakes take (path, duration, prefix): ``hw`` only goes in when there is one.
            detect = functools.partial(detect_ending, hw=hw) if hw else detect_ending
            start, final = await jobs.run(detect, path, duration, prefix)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("credits detection failed", extra={"path": path.name, "error": exc.__class__.__name__})
            return old, False
        took = round(time.monotonic() - began, 1)
    if start is None and old is not None:
        start, final = old, False  # an older rule's start with no run to the end now: keep it for the watched mark
    await asyncio.to_thread(_store, db, path, stamp, start, final)
    log.info("credits detected" if start is not None else "no black credits found",
             extra={"path": path.name, "before_end": round(duration - start, 1) if start is not None else None,
                    "final": final, "seconds": took, "decoder": hw.encoder if hw else gpu.CPU})
    return start, final


async def credits_start(db: Any, path: Path, duration: float, stamp: tuple[int, float],
                        prefix: tuple[str, ...] = (), video: dict[str, Any] | None = None) -> float | None:
    """Where the credits start (cached), or None when the file has no black closing credits or could not
    be read. One file is sampled at a time."""
    return (await credits_verdict(db, path, duration, stamp, prefix, video))[0]
