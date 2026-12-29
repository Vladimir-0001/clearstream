"""End credits: black-background closing credits are found; dark scenes are not mistaken for them."""

import json
import subprocess
from pathlib import Path

import pytest

from app import credits, health, transcode, warmup

CREDITS = bytes([0] * 2070 + [235] * 234)  # 64x36: near-pure black with ~10% bright text
DARK_SCENE = bytes([8] * 1500 + [28] * 600 + [70] * 204)  # mostly black too, but full of dim shadows
SCENE = bytes(range(0, 256, 1)) * 9


def test_a_credits_frame_is_black_with_bright_text_not_a_dark_scene():
    assert credits.is_credits_frame(CREDITS)
    assert not credits.is_credits_frame(DARK_SCENE), "dim pixels mean a dark scene, not credits"
    assert not credits.is_credits_frame(SCENE)
    assert not credits.is_credits_frame(b"")


def test_the_credits_are_the_black_run_that_lasts_to_the_end():
    duration = 600.0
    first = duration - 100 * credits.STEP
    run = [False] * 60 + [True] * 38 + [False] * 2  # 76 s of credits, then 4 s of distributor logo
    assert credits.find_start(run, first, duration) == first + 60 * credits.STEP
    # A title card inside the credits (one sample) does not split them.
    split = [False] * 60 + [True] * 15 + [False] + [True] * 24
    assert credits.find_start(split, first, duration) == first + 60 * credits.STEP
    # The story runs to the end: no credits.
    assert credits.find_start([False] * 100, first, duration) is None
    # A fade to black is too short to be credits.
    assert credits.find_start([False] * 95 + [True] * 5, first, duration) is None
    # Black that ends long before the end (a dark scene, then more story) is not the credits.
    assert credits.find_start([False] * 40 + [True] * 30 + [False] * 30, first, duration) is None


# Day 29: that file's keyframe samples (sandbox-free: read from the production file, 2026-12-02), from TAIL before its
# 3243.563 s end. Its credits start at 3063.6 s; at 3173.6 s comes the Paramount logo (7 samples), then a dubbing
# card, and the crew cards whose lettering reads as dim split the rest into runs. Before, only the last run counted:
# the keyframe pass found none (its last sample stands alone) and the dense pass found 3179.6 s, after the logo, so
# the card came 2 minutes into the credits.
BRANNOCK_S1E1 = ("." * 45 + "###" + "." * 72  # the story, a fade at 2913.6 s
                + "#########################..##...##.##...###..###..###.......##....#####..##.#####.###....#")


def test_the_credits_start_before_a_studio_logo_and_busy_crew_cards():
    duration = 3243.563
    first = duration - credits.TAIL
    flags = [c == "#" for c in BRANNOCK_S1E1]
    assert len(flags) == 210
    assert credits.find_start(flags, first, duration) == pytest.approx(3063.563), "the credits' first card"
    # Guards: more than END_LOGO of something else (22 s) is not inside the credits; the credits are what follows.
    logo = [False] * 60 + [True] * 21 + [False] * 11 + [True] * 8
    assert credits.find_start(logo, duration - 100 * credits.STEP, duration) is None, "16 s after it: a fade"
    long = [False] * 50 + [True] * 15 + [False] * 11 + [True] * 24
    assert credits.find_start(long, duration - 100 * credits.STEP, duration) == pytest.approx(
        duration - 100 * credits.STEP + 76 * credits.STEP)
    # Guard: a fade to black within END_LOGO of the credits is not their start (only a run of MIN_RUN is).
    fade = [False] * 50 + [True] * 3 + [False] * 8 + [True] * 39
    assert credits.find_start(fade, duration - 100 * credits.STEP, duration) == pytest.approx(
        duration - 100 * credits.STEP + 61 * credits.STEP)


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg not installed")
def test_real_file_credits_are_found_within_a_sample(tmp_path: Path):
    clip = tmp_path / "Show.S01E01.mkv"
    picture = "testsrc2=size=320x180:rate=10:duration=60"
    roll = "color=black:size=320x180:rate=10:duration=30,drawbox=x=100:y=80:w=120:h=12:color=white:t=fill"
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", picture, "-f", "lavfi",
            "-i", roll, "-filter_complex", "[0][1]concat=n=2:v=1:a=0", "-c:v", "libx264", "-g", "10",
            "-pix_fmt", "yuv420p", str(clip)]
    subprocess.run(args, check=True, timeout=120)  # noqa: S603
    start = credits.detect(clip, 90.0)
    assert start is not None and abs(start - 60.0) <= credits.STEP


def _episode(authed, name: str = "Show.S01E02.mkv") -> int:
    state = authed.app.state.cs
    (Path(state.settings.downloads_dir) / name).write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 4000)
    state.indexer.scan()
    return next(i["id"] for i in authed.get("/api/media", params={"q": "Show"}).json()["items"])


def _runs_to_end(fake):
    """A fake ``detect`` as ``detect_ending``: a found start runs to the end of the file (day 51)."""
    def ending(*args):
        start = fake(*args)
        return start, start is not None
    return ending


def _probe(monkeypatch, duration: str = "1800"):
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _path: {
        "streams": [{"codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p"}],
        "format": {"format_name": "matroska,webm", "duration": duration}})


def test_the_player_asks_once_and_the_answer_is_kept(authed, monkeypatch):
    mid = _episode(authed)
    _probe(monkeypatch)
    credits._memory.clear()
    calls = []
    def fake_detect(_path, duration, _prefix=()):
        calls.append(duration)
        return duration - 75.0
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(fake_detect))
    body = authed.get(f"/api/media/{mid}/credits").json()
    assert body == {"start": 1725.0, "duration": 1800.0}
    credits._memory.clear()  # a restart: the answer comes from SQLite
    assert authed.get(f"/api/media/{mid}/credits").json()["start"] == 1725.0
    assert calls == [1800.0]


def test_a_failed_read_is_not_remembered_as_no_credits(authed, monkeypatch):
    mid = _episode(authed)
    _probe(monkeypatch)
    credits._memory.clear()
    def broken(*_args):
        raise subprocess.CalledProcessError(1, "ffmpeg")
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(broken))
    assert authed.get(f"/api/media/{mid}/credits").json()["start"] is None
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda *_args: 1700.0))
    assert authed.get(f"/api/media/{mid}/credits").json()["start"] == 1700.0


def test_episodes_are_looked_at_ahead_only_while_nobody_watches(authed, monkeypatch):
    state = authed.app.state.cs
    _episode(authed)
    _probe(monkeypatch)
    monkeypatch.setattr(warmup, "PROBE_PAUSE", 0)
    authed.portal.call(warmup.probe_library, state)
    credits._memory.clear()
    calls = []
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda path, _d, _p=(): calls.append(path.name) or None))
    monkeypatch.setattr(health, "busy", lambda _state: "someone is watching")
    assert authed.portal.call(warmup.credits_library, state) == 0 and calls == []
    monkeypatch.setattr(health, "busy", lambda _state: None)
    assert authed.portal.call(warmup.credits_library, state) == 1
    assert calls == ["Show.S01E02.mkv"], "films are not episodes: only the episode is looked at"
    credits._memory.clear()
    assert authed.portal.call(warmup.credits_library, state) == 0, "no credits found is remembered too"


# Day 24 (owner's P0; docs/EPISODES.md "Day 24: credits on 10-bit and dark endings"). Mr Halfway's endings, as measured
# at 64x36 from its 10-bit HEVC files (full range): a few seconds of white lettering on black, then credits over dim
# coloured stills, then ~12 s of company logos. The run-to-the-end rule found none of them.
CARD = bytes([1] * 2300 + [68] * 4)  # "Directed by Nash Edgerton": black 0.99, a few lettering pixels at 68
FADE = bytes([1] * 2304)  # a fade to black: no lettering
STILL = bytes([8] * 230 + [28] * 1150 + [60] * 700 + [140] * 224)  # credits over rain and bokeh: black 0.1, dim 0.5


def _ending(card_at: int, card_len: int, frame: bytes = CARD) -> tuple[list[bool], list[bool]]:
    frames = [SCENE] * card_at + [frame] * card_len + [STILL] * (88 - card_at - card_len) + [SCENE] * 12
    return [credits.is_credits_frame(f) for f in frames], [credits.has_text(f) for f in frames]


def test_an_opening_card_on_black_then_credits_over_a_picture_is_found():
    duration, first = 1497.0, 1397.0  # S1 E2: dense samples, one a second, over the last 100 s
    flags, texts = _ending(36, 6)
    assert credits.find_start(flags, first, duration, 1) is None, "before day 24: no black run lasts to the end"
    assert credits.find_card(flags, texts, first, duration) == first + 36  # 64 s before the end
    # Not a card: a fade to black (no lettering), a card under CARD_RUN, one too long before the end or too near it.
    assert credits.find_card(*_ending(36, 6, FADE), first, duration) is None
    assert credits.find_card(*_ending(36, 4), first, duration) is None
    assert credits.find_card(*_ending(5, 6), first, duration) is None, "95 s before the end: story, not the credits"
    flags, texts = [False] * 85 + [True] * 6 + [False] * 9, [True] * 100
    assert credits.find_card(flags, texts, first, duration) is None, "15 s before the end: an end logo"


def _fake_frames(keyframes: list[bytes], dense: list[bytes], calls: list):
    def frames(path: Path, start: float, step: int, is_dense: bool, prefix: tuple[str, ...]) -> list[bytes]:
        calls.append((start, step, is_dense))
        return dense if is_dense else keyframes
    return frames


def test_the_dense_pass_runs_only_when_the_keyframes_find_nothing(monkeypatch):
    calls: list = []
    # x265 keyframes ~10 s apart: no keyframe falls on S1 E2's 6 s card, every sample shows a stale picture.
    monkeypatch.setattr(credits, "_frames", _fake_frames([SCENE] * 175 + [STILL] * 35, [SCENE] * 36 + [CARD] * 6
                                                         + [STILL] * 46 + [SCENE] * 12, calls))
    assert credits.detect(Path("S01E02.mkv"), 1497.0) == 1433.0
    assert calls == [(1077.0, credits.STEP, False), (1397.0, credits.DENSE_STEP, True)]
    # Black credits found by the keyframes (Larkspur, Hallowmark): the same answer as before, and no second read.
    calls.clear()
    monkeypatch.setattr(credits, "_frames", _fake_frames([SCENE] * 170 + [CREDITS] * 40, [], calls))
    assert credits.detect(Path("S01E01.mkv"), 1497.0) == 1077.0 + 170 * credits.STEP
    assert [c[2] for c in calls] == [False]


def test_the_dense_sampler_decodes_more_than_keyframes():
    keys = credits._args(Path("a.mkv"), 10.0)
    assert keys[keys.index("-skip_frame") + 1] == "nokey" and "fps=fps=1/2" in keys[keys.index("-vf") + 1]
    dense = credits._args(Path("a.mkv"), 10.0, credits.DENSE_STEP, True)
    assert dense[dense.index("-skip_frame") + 1] == "noref" and "fps=fps=1/1" in dense[dense.index("-vf") + 1]


def test_the_cpu_quota_reads_cgroup_cpu_max(tmp_path: Path):
    cpu_max = tmp_path / "cpu.max"
    for text, want in (("300000 100000\n", 3.0), ("max 100000\n", float("inf")), ("garbled\n", float("inf"))):
        cpu_max.write_text(text)
        assert credits._cpu_quota(cpu_max) == want
    assert credits._cpu_quota(tmp_path / "missing") == float("inf")


def test_decode_threads_follow_the_idle_cores(monkeypatch):
    """#122: a 4K ending decodes on the idle cores, from THREADS on a busy host up to MAX_THREADS."""
    monkeypatch.setattr(credits.os, "sched_getaffinity", lambda _pid: set(range(12)))
    monkeypatch.setattr(credits, "_cpu_quota", lambda: float("inf"))
    for load, want in ((0.4, credits.MAX_THREADS), (8.2, 3), (11.9, credits.THREADS), (40.0, credits.THREADS)):
        monkeypatch.setattr(credits.os, "getloadavg", lambda load=load: (load, 0.0, 0.0))
        assert credits._threads() == want
    # A compose ``cpus: 3`` quota: an idle host gives the container 3 threads, not 6.
    monkeypatch.setattr(credits, "_cpu_quota", lambda: 3.0)
    monkeypatch.setattr(credits.os, "getloadavg", lambda: (0.0, 0.0, 0.0))
    assert credits._threads() == 3

    def unknown():
        raise OSError

    monkeypatch.setattr(credits.os, "getloadavg", unknown)
    assert credits._threads() == credits.THREADS
    args = credits._args(Path("a.mkv"), 10.0, credits.DENSE_STEP, True, 5)
    assert args[args.index("-threads") + 1] == "5"
    assert credits._args(Path("a.mkv"), 10.0)[credits._args(Path("a.mkv"), 10.0).index("-threads") + 1] == "2"


def _x265() -> bool:
    if not transcode.available():
        return False
    found = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True,  # noqa: S603, S607
                           check=False, timeout=30)
    return "libx265" in found.stdout


@pytest.mark.skipif(not _x265(), reason="real FFmpeg with libx265 not installed")
def test_a_10bit_hevc_ending_with_an_opening_card_is_found(tmp_path: Path):
    clip = tmp_path / "Show.S01E02.mkv"
    picture = "testsrc2=size=320x180:rate=10:duration=60"
    card = "color=black:size=320x180:rate=10:duration=6,drawbox=x=110:y=86:w=100:h=6:color=white:t=fill"
    stills = "testsrc2=size=320x180:rate=10:duration=40,eq=brightness=-0.3"
    logo = "testsrc2=size=320x180:rate=10:duration=10"
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    for source in (picture, card, stills, logo):
        args += ["-f", "lavfi", "-i", source]
    # 10-bit limited range, keyframes 25 s apart and none at the cuts: the samples of the keyframe pass are stale.
    args += ["-filter_complex", "[0][1][2][3]concat=n=4:v=1:a=0,format=yuv420p10le", "-c:v", "libx265",
             "-x265-params", "keyint=250:min-keyint=250:scenecut=0:log-level=error", str(clip)]
    subprocess.run(args, check=True, timeout=180)  # noqa: S603
    start = credits.detect(clip, 116.0)
    assert start is not None and abs(start - 60.0) <= credits.DENSE_STEP


def _stamp(state, media_id: int):
    from app.routers.media import _resolve
    path, row = _resolve(state, media_id)
    return path, (int(row["size"]), float(row["mtime"]))


def _remember(state, path: Path, stamp, version: int, start: float | None) -> None:
    with state.db.connect() as conn:
        conn.execute("INSERT INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,0)",
                     (credits._key(path, stamp, version), json.dumps({"start": start})))


@pytest.mark.parametrize("version", [1, 5])
def test_still_valid_starts_stand_and_old_misses_are_rechecked_on_play(authed, monkeypatch, version):
    state = authed.app.state.cs
    mid = _episode(authed)
    _probe(monkeypatch)
    path, stamp = _stamp(state, mid)
    credits._memory.clear()
    calls = []
    monkeypatch.setattr(credits, "detect_ending",
                        _runs_to_end(lambda _p, duration, _x=(): calls.append(duration) or duration - 64.0))
    _remember(state, path, stamp, version, 1725.0)
    # Day 51: an older start does not say whether a scene follows: the first play reads the file again, once.
    assert authed.get(f"/api/media/{mid}/credits").json() == {"start": 1736.0, "duration": 1800.0}
    assert authed.get(f"/api/media/{mid}/credits").json() == {"start": 1736.0, "duration": 1800.0}
    assert calls == [1800.0], "read again once, on play, then kept"
    calls.clear()
    with state.db.connect() as conn:
        conn.execute("DELETE FROM probe_cache WHERE cache_key LIKE '[\"credits\"%'")
    credits._memory.clear()
    _remember(state, path, stamp, version, None)  # S1 E2 under version 1: nothing found
    assert authed.get(f"/api/media/{mid}/credits").json() == {"start": 1736.0, "duration": 1800.0}
    assert calls == [1800.0], "the owner's next ask (mid-episode too) gets the new answer"


# Day 51 (owner's P0; docs/CREDITS.md "Post-credits scenes"). Measured: clean endings leave at most 12 s of
# non-credits after the credits start (end logos); every post-credits scene left 39 s or more.
def test_only_credits_that_run_to_the_end_are_final(monkeypatch):
    def ending(kf, dense=()):
        monkeypatch.setattr(credits, "_frames", _fake_frames(kf, list(dense), []))
        return credits.detect_ending(Path("S01E01.mkv"), 1497.0)
    assert ending([SCENE] * 170 + [CREDITS] * 34 + [SCENE] * 6) == (1417.0, True), "a 12 s end logo"
    # The credits, then a 58 s scene; its last frame is black, which once read as "credits to the end".
    tag = ending([SCENE] * 140 + [CREDITS] * 40 + [SCENE] * 29 + [CREDITS],
                 [SCENE] * 10 + [CREDITS] * 20 + [SCENE] * 69 + [CREDITS])
    assert tag == (1407.0, False)
    assert credits.detect(Path("S01E01.mkv"), 1497.0) == 1407.0, "the start still marks the episode watched"
    # A card then credits over the picture: final only when nothing long follows.
    assert ending([SCENE] * 210, [SCENE] * 20 + [CARD] * 74 + [SCENE] * 6) == (1417.0, True)
    assert ending([SCENE] * 210, [SCENE] * 20 + [CARD] * 20 + [SCENE] * 60) == (1417.0, False)


def test_a_scene_after_the_credits_gets_no_card_there(authed, monkeypatch):
    mid = _episode(authed)
    _probe(monkeypatch)
    credits._memory.clear()
    monkeypatch.setattr(credits, "detect_ending", lambda *_a, **_kw: (1600.0, False))
    assert authed.get(f"/api/media/{mid}/credits").json() == {
        "start": None, "credits": 1600.0, "duration": 1800.0, "guess": 1600.0}
    credits._memory.clear()  # a restart: SQLite keeps "not final"
    assert authed.get(f"/api/media/{mid}/credits").json()["start"] is None


@pytest.mark.parametrize("version", [5, 6])
def test_an_older_start_that_cannot_be_read_again_gets_no_countdown(authed, monkeypatch, version):
    state = authed.app.state.cs
    mid = _episode(authed)
    _probe(monkeypatch)
    path, stamp = _stamp(state, mid)
    credits._memory.clear()
    _remember(state, path, stamp, version, 1725.0)

    def broken(*_args):
        raise subprocess.CalledProcessError(1, "ffmpeg")
    monkeypatch.setattr(credits, "detect_ending", broken)
    assert authed.get(f"/api/media/{mid}/credits").json() == {
        "start": None, "credits": 1725.0, "duration": 1800.0, "guess": 1725.0}
    assert credits.cached(state.db, path, stamp) == (True, 1725.0), "watched at the credits, as before"
    monkeypatch.setattr(credits, "detect_ending", lambda *_a, **_kw: (1725.0, True))
    assert authed.get(f"/api/media/{mid}/credits").json() == {"start": 1725.0, "duration": 1800.0}, \
        "a failed read is not remembered: the next play reads again"


def test_no_credits_comes_with_a_guess_and_a_failed_read_without(authed, monkeypatch):
    mid = _episode(authed)
    _probe(monkeypatch)
    credits._memory.clear()
    def broken(*_args):
        raise subprocess.CalledProcessError(1, "ffmpeg")
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(broken))
    assert authed.get(f"/api/media/{mid}/credits").json() == {"start": None, "duration": 1800.0}
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda *_args: None))
    assert authed.get(f"/api/media/{mid}/credits").json() == {"start": None, "duration": 1800.0, "guess": 1722.0}
    assert credits.guess(120.0) is None, "a short clip keeps the last 20 s"


@pytest.mark.parametrize("version", [1, 5])
def test_the_background_pass_leaves_older_answers_to_play(authed, monkeypatch, version):
    state = authed.app.state.cs
    mid = _episode(authed)
    _probe(monkeypatch)
    monkeypatch.setattr(warmup, "PROBE_PAUSE", 0)
    monkeypatch.setattr(health, "busy", lambda _state: None)
    authed.portal.call(warmup.probe_library, state)
    path, stamp = _stamp(state, mid)
    credits._memory.clear()
    _remember(state, path, stamp, version, None)
    calls = []
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda p, _d, _x=(): calls.append(p.name) or None))
    assert authed.portal.call(warmup.credits_library, state) == 0 and calls == [], \
        "a version bump never sweeps the film drive: an older none is looked at again when it is played"
    _episode(authed, "Show.S01E03.mkv")
    authed.portal.call(warmup.probe_library, state)
    assert authed.portal.call(warmup.credits_library, state) == 1 and calls == ["Show.S01E03.mkv"]


def test_multi_card_credits_before_post_credits_scene_start_at_first_card():
    """Credits split by 1-2 s card transitions followed by a post-credits scene start at the first card, not the last."""
    duration, first = 1317.0, 1217.0  # 22-minute episode, dense last 100 s
    # Credits 1230..1260 (14 s + 1 s gap + 4 s + 2 s gap + 5 s + 2 s gap + 2 s), then 56 s post-credits scene.
    frames = (
        [SCENE] * 13
        + [CARD] * 14 + [SCENE] * 1 + [CARD] * 4 + [SCENE] * 2 + [CARD] * 5 + [SCENE] * 2 + [CARD] * 2
        + [SCENE] * 57
    )
    assert len(frames) == 100
    flags = [credits.is_credits_frame(f) for f in frames]
    texts = [credits.has_text(f) for f in frames]
    assert credits.find_card(flags, texts, first, duration) == pytest.approx(1230.0)


def test_credits_before_long_post_credits_scene_are_found_from_keyframe_pass(monkeypatch):
    """A 24 s credits block followed by a 78 s post-credits scene (starting 102 s before end) is found without extra I/O."""
    duration = 1266.8
    kf_first = duration - credits.TAIL  # 846.8, 210 samples at 2 s step
    # Build 210 keyframe samples: black-with-text credits at 1164.8..1188.8 (8 s + 4 s gap + 8 s + 2 s gap + 2 s),
    # then 78 s of post-credits scene.
    kf = [SCENE] * 210
    for idx in (*range(159, 163), *range(165, 169), 170):
        kf[idx] = CARD
    # Dense pass over last 100 s starts at 1166.8 (mid-block, 2 s past true start).
    dense = (
        [CARD] * 5 + [SCENE] * 2 + [CARD] * 1 + [SCENE] * 1 + [CARD] * 7
        + [SCENE] * 1 + [CARD] * 1 + [SCENE] * 2 + [CARD] * 1 + [SCENE] * 79
    )
    calls: list = []
    monkeypatch.setattr(credits, "_frames", _fake_frames(kf, dense, calls))
    start = credits.detect(Path("ShowA.S01E04.mkv"), duration)
    assert start == pytest.approx(kf_first + 159 * credits.STEP)
    assert calls == [(kf_first, credits.STEP, False), (duration - credits.DENSE, credits.DENSE_STEP, True)]

    # Guard: a pure-black fade (no lettering) at 102 s before end is never treated as post-credits.
    kf_fade = [FADE if f is CARD else f for f in kf]
    dense_fade = [FADE if f is CARD else f for f in dense]
    monkeypatch.setattr(credits, "_frames", _fake_frames(kf_fade, dense_fade, []))
    assert credits.detect(Path("ShowA.S01E04.mkv"), duration) is None

    # Guard: a short 8 s card at 120 s before end (< MIN_RUN) is story, not credits.
    kf_short = [SCENE] * 210
    for idx in range(150, 154):
        kf_short[idx] = CARD
    monkeypatch.setattr(credits, "_frames", _fake_frames(kf_short, [SCENE] * 100, []))
    assert credits.detect(Path("ShowA.S01E04.mkv"), duration) is None

    # Guard: a block earlier than POST_CREDITS_LEFT (or before 85% runtime) is not closing credits.
    kf_early = [SCENE] * 210
    for idx in range(100, 114):  # 220 s before end
        kf_early[idx] = CARD
    monkeypatch.setattr(credits, "_frames", _fake_frames(kf_early, [SCENE] * 100, []))
    assert credits.detect(Path("ShowA.S01E04.mkv"), duration) is None


def test_downloading_episode_skips_credits_and_uses_live_stat_once_complete(authed, monkeypatch):
    """GET /credits must not scan a still-downloading file or poison probe_cache with size=0."""
    from app.routers import media as media_router

    state = authed.app.state.cs
    mid = _episode(authed, "ShowA.S01E04.mkv")
    _probe(monkeypatch, duration="1266.8")
    credits._memory.clear()
    # Simulate an episode indexed while still sparse (size=0 in SQLite) before completion.
    with state.db.connect() as conn:
        conn.execute("UPDATE media SET size = 0 WHERE id = ?", (mid,))

    calls = []
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda _p, d, _x=(): calls.append(d) or 1164.8))

    async def is_downloading(*_a, **_kw):
        return True

    monkeypatch.setattr(media_router, "_still_downloading", is_downloading)
    resp = authed.get(f"/api/media/{mid}/credits").json()
    assert resp == {"start": None}, "still downloading: no verdict, no guess, no cache poison"
    assert calls == []
    with state.db.connect() as conn:
        cached_rows = conn.execute("SELECT cache_key FROM probe_cache WHERE cache_key LIKE '[\"credits\"%'").fetchall()
    assert cached_rows == [], "downloading file must not write to probe_cache"

    # Once the download finishes (even before the indexer updates media.size from 0), live disk stat is used.
    async def finished(*_a, **_kw):
        return False

    monkeypatch.setattr(media_router, "_still_downloading", finished)
    resp2 = authed.get(f"/api/media/{mid}/credits").json()
    assert resp2 == {"start": 1164.8, "duration": 1266.8}
    assert calls == [1266.8]
    with state.db.connect() as conn:
        keys = [json.loads(r[0]) for r in conn.execute(
            "SELECT cache_key FROM probe_cache WHERE cache_key LIKE '[\"credits\"%'").fetchall()]
    assert len(keys) == 1 and keys[0][3] > 0, "cached under real disk size, never 0"


@pytest.mark.parametrize("version", [3, 4])
def test_old_answers_are_rechecked_on_play_not_background_sweep(authed, monkeypatch, version):
    """A new detector revisits old late markers on play while keeping warmup off the disk."""
    state = authed.app.state.cs
    mid = _episode(authed, "ShowA.S01E03.mkv")
    _probe(monkeypatch, duration="1317.0")
    monkeypatch.setattr(warmup, "PROBE_PAUSE", 0)
    monkeypatch.setattr(health, "busy", lambda _state: None)
    authed.portal.call(warmup.probe_library, state)
    path, stamp = _stamp(state, mid)
    credits._memory.clear()
    _remember(state, path, stamp, version, 1251.0)
    calls = []
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda _p, d, _x=(): calls.append(d) or 1230.0))
    assert authed.portal.call(warmup.credits_library, state) == 0 and calls == []
    assert authed.get(f"/api/media/{mid}/credits").json() == {"start": 1230.0, "duration": 1317.0}
    assert calls == [1317.0]


def test_find_card_rejects_isolated_dark_frames_joined_across_gap():
    """Two isolated 1 s frames separated by 4-6 s must not join into a >=5 s credits card."""
    duration, first = 1317.0, 1217.0
    for gap in (3, 4, 5, 6):
        frames = [SCENE] * 20 + [CARD] + [SCENE] * gap + [CARD] + [SCENE] * (78 - gap)
        assert len(frames) == 100
        flags = [credits.is_credits_frame(f) for f in frames]
        texts = [credits.has_text(f) for f in frames]
        assert credits.find_card(flags, texts, first, duration) is None, f"gap={gap} has only 2 s of credits frames"

    # Sparse dark frames spanning >= MIN_RUN but with < MIN_RUN/2 actual credits frames are rejected by find_post_credits.
    kf_first = duration - credits.TAIL
    sparse_flags = [False] * 210
    sparse_texts = [False] * 210
    for idx in (155, 158, 161, 164):  # span = 20 s, credits_s = 8 s < 10 s
        sparse_flags[idx] = sparse_texts[idx] = True
    assert credits.find_post_credits(sparse_flags, sparse_texts, kf_first, duration) is None


def test_detect_keeps_earlier_dense_card_over_later_keyframe_post_credits(monkeypatch):
    """When dense find_card touches the left edge, a later sparse keyframe block must not overwrite it."""
    duration = 1266.8
    # Dense pass (first = 1166.8) finds true credits starting at 1168.8 (within first + GAP).
    dense = [SCENE] * 2 + [CARD] * 22 + [SCENE] * 76
    # Sparse keyframes miss the first 4 s and only show a block starting later at 1172.8 (idx 163).
    kf = [SCENE] * 210
    for idx in range(163, 174):  # 1172.8..1194.8
        kf[idx] = CARD
    monkeypatch.setattr(credits, "_frames", _fake_frames(kf, dense, []))
    assert credits.detect(Path("ShowA.S01E05.mkv"), duration) == pytest.approx(1168.8)


def test_admin_completed_download_clears_partial_known_immediately_and_updates_mtime(authed, monkeypatch):
    """Admin user with populated _partial_known clears immediately once qBit reports complete, with live mtime."""
    import os
    import time

    from app import partial

    state = authed.app.state.cs
    mid = _episode(authed, "ShowA.S01E06.mkv")
    _probe(monkeypatch, duration="1317.0")
    credits._memory.clear()
    path, (orig_size, orig_mtime) = _stamp(state, mid)

    # Populate state._partial_known as if this file was just being streamed while downloading.
    pf = partial.PartialFile(info_hash="a" * 40, index=0, path=path, size=orig_size, offset=0, piece_size=1024)
    partial._knowns(state)[path] = partial._Known(time.monotonic(), pf, False)
    assert partial.recall(state, path) is not None

    # Simulate sparse preallocated file whose mtime advanced on completion (same size, newer mtime).
    new_mtime = orig_mtime + 10.0
    os.utime(path, (new_mtime, new_mtime))
    # Clear any cached _finished_media entry so admin hits the live _still_downloading path.
    (getattr(state, "_finished_media", None) or {}).pop(mid, None)

    calls = []
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda _p, d, _x=(): calls.append(d) or 1230.0))
    resp = authed.get(f"/api/media/{mid}/credits").json()
    assert resp == {"start": 1230.0, "duration": 1317.0}
    assert calls == [1317.0]
    assert partial.recall(state, path) is None, "partial.find cleared stale _partial_known immediately (no 300 s wait)"
    with state.db.connect() as conn:
        keys = [json.loads(r[0]) for r in conn.execute(
            "SELECT cache_key FROM probe_cache WHERE cache_key LIKE '[\"credits\"%'").fetchall()]
    assert len(keys) == 1 and keys[0][4] == pytest.approx(new_mtime), "cached under updated live mtime"


def test_qbit_timeout_fails_closed_without_poisoning_credits_cache(authed, monkeypatch):
    """When qBittorrent times out/errors on an unconfirmed download, /credits fails closed and writes no cache."""
    from app.routers import media as media_router

    state = authed.app.state.cs
    mid = _episode(authed, "ShowA.S01E07.mkv")
    _probe(monkeypatch, duration="1317.0")
    credits._memory.clear()
    (getattr(state, "_finished_media", None) or {}).pop(mid, None)

    calls = []
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda _p, d, _x=(): calls.append(d) or None))

    async def qbit_down(*_a, **_kw):
        return None

    monkeypatch.setattr(media_router, "_still_downloading", qbit_down)
    resp = authed.get(f"/api/media/{mid}/credits").json()
    assert resp == {"start": None}
    assert calls == [], "must not scan sparse/unconfirmed file during qBit timeout"
    with state.db.connect() as conn:
        cached_rows = conn.execute("SELECT cache_key FROM probe_cache WHERE cache_key LIKE '[\"credits\"%'").fetchall()
    assert cached_rows == [], "must not poison probe_cache during qBit timeout"


def test_sparse_titles_before_a_dense_crew_roll_and_localisation(monkeypatch):
    # Measured pilot. Opening credits at -244 s, 86 s of small moving type, localisations at -130 s.
    # At 64x36 areas of fine print measure as dim. They must never start a card by themselves.
    sparse = bytes([0] * 2264 + [52] * 40)
    roll = bytes(([0] * 8 + [0] * 36 + [26] * 9 + [64] * 3 + [0] * 8) * 36)
    assert not credits.is_credits_frame(roll)
    frames = [SCENE] * 88 + [sparse] * 14 + [roll] * 43 + [CREDITS] * 65
    monkeypatch.setattr(credits, "_frames", lambda *_: frames)
    assert credits.detect(Path("Pilot.mkv"), 3600) == 3600 - 244

    for other in (SCENE, DARK_SCENE, bytes(2304), bytes([0] * 1900 + [35] * 404), roll[-8:] + roll[:-8]):
        # A scene or fade anywhere in the middle breaks the link. A pure black fade can already
        # match the strict classifier, so check it as an interruption inside the dense section.
        frames[115:124] = [other] * 9
        assert credits.detect(Path("Pilot.mkv"), 3600) == 3600 - 130
    frames[102:145] = [roll] * 43
    frames[88:102] = [bytes(2304)] * 14
    assert credits.detect(Path("Pilot.mkv"), 3600) == 3600 - 130, "no lettering in the earlier run"


def test_only_a_named_terminal_credits_chapter_can_rescue_a_patterned_background(monkeypatch):
    chapter = {"start_time": "707.0", "end_time": "727.1", "tags": {"title": "Credits"}}
    logo = {"start_time": "727.1", "end_time": "730.3", "tags": {"title": "Chapter 2"}}
    monkeypatch.setattr(credits, "_frames", lambda *_: [SCENE] * 100)
    monkeypatch.setattr(credits, "_chapters", lambda *_: [chapter, logo])
    path = Path("Pattern.mkv")
    assert credits.detect(path, 730.3) == 707
    for bad in ({"tags": {"title": "Opening Credits"}}, {"tags": {"title": "Chapter 10"}},
                {"end_time": "710"}, {"start_time": "500"}, {"start_time": "NaN"}, {"start_time": "oops"}):
        monkeypatch.setattr(credits, "_chapters", lambda *_, bad=bad: [chapter | bad, logo])
        assert credits.detect(path, 730.3) is None


def test_ffprobe_reads_the_closing_label_on_a_colour_end_card(tmp_path):
    import shutil

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("requires ffmpeg and ffprobe")
    meta = tmp_path / "chapters.txt"
    meta.write_text(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=157000\nEND=180000\ntitle=End Credits\n")
    clip = tmp_path / "colour.mkv"
    subprocess.run(  # noqa: S603 - synthetic test clip
        [ffmpeg, "-v", "error", "-nostdin", "-f", "lavfi", "-i", "color=white:s=64x36:r=1:d=180",
         "-i", str(meta), "-map", "0:v", "-map_chapters", "1", "-c:v", "ffv1", str(clip)],
        check=True, timeout=20,
    )
    assert credits.detect(clip, 180.0) == pytest.approx(157)


def _paper(n, *, illustrated=True, subtitle=False):
    # A still border with a drawing and narrow rows of dark ink in the centre.
    frame = bytearray([190] * 2304)
    if illustrated:
        for y in range(20, 29):
            frame[y * 64 + 4:y * 64 + 11] = bytes([90] * 7)
    rows = (24, 26, 28) if subtitle else range(9, 26, 2)
    for j, y in enumerate(rows):
        x = 20 + (n * (j + 3) + j * j) % 13
        frame[y * 64 + x:y * 64 + x + 8] = bytes([55] * 8)
    return bytes(frame)


def _paper_roll(**kwargs):
    return [_paper(i, **kwargs) for i in range(12) for _ in range(2 + i % 2)]


def _detect_roll(monkeypatch, roll, *, tail=8, duration=1200.0, before=SCENE):
    dense = [before] * (100 - len(roll) - tail) + roll + [bytes(2304)] * tail
    calls = []
    monkeypatch.setattr(credits, "_frames", _fake_frames([SCENE] * 210, dense, calls))
    marker = credits.detect(Path("Pilot.mkv"), duration)
    assert len(calls) == 2
    return marker


def test_dark_ink_on_illustrated_paper_uses_existing_dense_samples(monkeypatch):
    assert _detect_roll(monkeypatch, _paper_roll()) == 1162.0


def test_a_closing_chapter_has_priority_over_paper(monkeypatch):
    monkeypatch.setattr(credits, "_closing_chapter", lambda *_: 1167.0)
    assert _detect_roll(monkeypatch, _paper_roll()) == 1167.0


@pytest.mark.parametrize("case", [
    "still", "two_cards", "subtitles", "plain", "brief", "moving", "cutaway", "no_logo",
    "long_tail", "no_cut", "too_early", "every_second", "story_after", "blank", "solid", "dim_scene",
])
def test_paper_rejects_scenes_and_uncertain_endings(monkeypatch, case):
    roll = _paper_roll(illustrated=case != "plain", subtitle=case == "subtitles")
    options = {}
    if case == "still":
        roll = [roll[0]] * 30
    if case == "two_cards":
        roll = [_paper(i % 2) for i in range(12) for _ in range(2)]
    if case == "blank":
        roll[:2] = [bytes([190]) * 2304] * 2
    if case == "solid":
        for i in range(2):
            frame = bytearray(roll[i])
            for y in range(8, 27):
                frame[y * 64 + 16:y * 64 + 48] = bytes([55] * 32)
            roll[i] = bytes(frame)
    if case == "brief":
        roll = roll[-17:]
    if case == "moving":
        for i in range(1, len(roll), 2):
            frame = bytearray(roll[i])
            frame[800:816] = bytes(16)
            roll[i] = bytes(frame)
    if case == "cutaway":
        roll[5] = SCENE
    if case == "no_logo":
        options["tail"] = 0
    if case == "long_tail":
        options["tail"] = 15
    if case == "no_cut":
        options["before"] = _paper(1)
    if case == "too_early":
        options["duration"] = 200.0
    if case == "every_second":
        roll = [_paper(i) for i in range(30)]
    if case == "dim_scene":
        roll += [DARK_SCENE] * 3
    if case == "story_after":
        roll += [SCENE] * 2
    assert _detect_roll(monkeypatch, roll, **options) is None


def test_incomplete_paper_samples_do_not_prove_an_ending():
    tail = [SCENE] * 62 + _paper_roll() + [bytes(2304)] * 8
    assert credits._paper_roll(tail[:-2], 1100.0, 1200.0) is None
    tail[65] = b""
    assert credits._paper_roll(tail, 1100.0, 1200.0) is None


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg not installed")
def test_ffmpeg_finds_first_illustrated_card(tmp_path):
    clip = tmp_path / "Paper.S01E01.mkv"
    frames = [SCENE] * 262 + _paper_roll() + [bytes(2304)] * 8
    args = [
        "ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", "gray", "-video_size", "64x36",
        "-framerate", "1", "-i", "-", "-c:v", "ffv1", "-threads", "1", str(clip),
    ]
    subprocess.run(args, input=b"".join(frames), check=True, timeout=15)  # noqa: S603
    assert credits.detect(clip, 300.0) == pytest.approx(262.0, abs=1)
