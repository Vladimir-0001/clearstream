"""Day 34: the card glow's colours (app/arttint.py; docs/UI.md "Day 34: the card glow")."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import time

import pytest

from app import arttint, artwork, entertainment

POSTER = "https://images.metahub.space/poster/medium/tt0000001/img"
HEX = re.compile(r"^[0-9a-f]{6}(-[0-9a-f]{6}){3}$")


def _hsl(hexv: str) -> tuple[int, int, int]:
    return int(hexv[0:2], 16), int(hexv[2:4], 16), int(hexv[4:6], 16)


def test_glow_is_never_white_neon_or_black_and_keeps_greys_grey():
    for rgb in [(255, 255, 255), (0, 0, 0), (255, 0, 0), (0, 255, 0), (30, 30, 30), (240, 235, 220)]:
        r, g, b = _hsl(arttint.glow(rgb))
        assert max(r, g, b) <= 0.95 * 255, rgb  # never a white lamp
        assert max(r, g, b) >= 0.15 * 255 * 0.9 or max(rgb) == 0, rgb
    # A grey poster has no hue to bleed: its glow is a grey, not an accidental colour.
    r, g, b = _hsl(arttint.glow((120, 121, 119)))
    assert max(r, g, b) - min(r, g, b) <= 6


def test_a_dark_poster_glows_dimmer_than_a_bright_one_of_the_same_hue():
    dark = _hsl(arttint.glow((40, 20, 10)))
    bright = _hsl(arttint.glow((250, 150, 40)))
    assert sum(dark) < sum(bright)


def test_tint_from_pixels_takes_the_four_corners_apart():
    quarter = {(0, 0): [200, 40, 40], (1, 0): [40, 200, 40], (0, 1): [40, 40, 200], (1, 1): [200, 200, 40]}
    pixels = bytearray()
    for y in range(arttint.ROWS):
        for x in range(arttint.COLS):
            pixels += bytes(quarter[(x >= arttint.COLS // 2, y >= arttint.ROWS // 2)])
    tl, tr, bl, br = arttint.tint_from_pixels(bytes(pixels)).split("-")
    assert _hsl(tl)[0] > _hsl(tl)[2] and _hsl(tl)[0] > _hsl(tl)[1]  # red top left
    assert _hsl(tr)[1] > _hsl(tr)[0]  # green top right
    assert _hsl(bl)[2] > _hsl(bl)[0]  # blue bottom left
    assert _hsl(br)[0] > _hsl(br)[2] and _hsl(br)[1] > _hsl(br)[2]  # yellow bottom right
    assert arttint.tint_from_pixels(b"short") is None


def test_a_dark_coloured_poster_blooms_but_a_dark_grey_or_pale_one_does_not_go_muddy():
    navy, black, grey, white = (_hsl(arttint.glow(c)) for c in [(14, 24, 60), (6, 6, 8), (40, 40, 40), (250, 250, 248)])
    assert max(navy) - min(navy) >= 30 and navy[2] > navy[0]  # navy is clearly blue, and bright enough to see
    assert max(navy) >= 70, navy
    assert max(black) - min(black) <= 8 and max(black) <= 60  # black and dark grey stay dim and neutral
    assert max(grey) - min(grey) <= 4 and max(grey) <= 80
    assert min(white) >= 110 and max(white) - min(white) <= 6  # white blooms as a pale light, not a grey stain


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no ffmpeg")
def test_a_real_image_gives_two_hex_colours(tmp_path):
    png = tmp_path / "p.png"
    subprocess.run(  # noqa: S603
        [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=c=0xcc3322:s=64x96", "-frames:v", "1",
         str(png)], check=True)
    tint = arttint.tint_from_image(png.read_bytes())
    assert tint and HEX.match(tint)


def test_title_carries_the_tint_only_through_the_hook(monkeypatch):
    base = {"id": "tt0000001", "kind": "movie", "title": "A", "poster": POSTER}
    monkeypatch.setattr(entertainment, "tint_of", None)
    assert entertainment.Title(**base).model_dump()["tint"] == ""
    monkeypatch.setattr(entertainment, "tint_of", lambda url: "aabbcc-112233-445566-778899")
    assert entertainment.Title(**base).model_dump()["tint"] == "aabbcc-112233-445566-778899"
    no_poster = {**base, "poster": None}
    assert entertainment.Title(**no_poster).model_dump()["tint"] == ""  # nothing to read


def test_lookup_queues_an_unknown_allowed_poster_once_and_answers_empty():
    tints = arttint.Tints()
    assert tints.lookup(POSTER) == ""
    assert tints.lookup(POSTER + "?v=2") == ""  # the same poster, not a second queue entry
    assert list(tints._want) == [artwork.canonical(POSTER)]
    assert tints.lookup("https://evil.example/x.jpg") == ""
    assert len(tints._want) == 1  # a host the catalog doesn't use is never fetched
    assert tints.lookup(None) == ""


def test_the_table_survives_a_restart_and_drops_what_is_not_a_tint(tmp_path):
    path = tmp_path / "tints.json"
    tints = arttint.Tints(path)
    tints._by[artwork.canonical(POSTER)] = "aabbcc-112233-445566-778899"
    tints.save()
    again = arttint.Tints(path)
    again.load()
    assert again.lookup(POSTER) == arttint.calm("aabbcc-112233-445566-778899")  # the card gets it as calm() shows it
    path.write_text(json.dumps({"v": 1, "tints": {POSTER: "<script>", "u": 5}}))
    junk = arttint.Tints(path)
    junk.load()
    assert junk._by == {}
    # 27 characters, but not four hex colours: the client puts a tint into a style, so it is dropped, not trusted
    path.write_text(json.dumps({"v": 1, "tints": {POSTER: "a;b:c-" * 4 + "abc", "x": "gghhii-112233-445566-778899",
                                                  "y": "AABBCC-112233-445566-778899", "ok": "aabbcc-112233-445566-778899"}}))
    mixed = arttint.Tints(path)
    mixed.load()
    assert list(mixed._by) == ["ok"]


def test_title_never_sends_a_tint_that_is_not_four_hex_colours(monkeypatch):
    base = {"id": "tt0000001", "kind": "movie", "title": "A", "poster": POSTER}
    for bad in ("a;b:c-" * 4 + "abc", "gghhii-112233-445566-778899", "aabbcc-112233-445566", "aabbcc-112233-445566-778899\n"):
        monkeypatch.setattr(entertainment, "tint_of", lambda url, bad=bad: bad)
        assert entertainment.Title(**base).model_dump()["tint"] == "", bad


def test_the_worker_makes_a_queued_poster_and_a_failure_is_retried_later(monkeypatch, tmp_path):
    png = tmp_path / "p.png"
    if not shutil.which("ffmpeg"):
        pytest.skip("no ffmpeg")
    subprocess.run(  # noqa: S603
        [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=c=0x2233cc:s=64x96", "-frames:v", "1",
         str(png)], check=True)
    good = "https://images.metahub.space/poster/medium/tt0000002/img"
    bad = "https://images.metahub.space/poster/medium/tt0000003/img"

    class Cache:
        _slots = asyncio.Semaphore(1)

        async def _download(self, key):
            if key == bad:
                raise artwork.ArtUnavailable("upstream 502")
            return png.read_bytes()

    monkeypatch.setattr(arttint, "GAP", 0.0)

    async def go():
        tints = arttint.Tints(tmp_path / "tints.json")
        made, done = [], asyncio.Event()
        real = tints.make

        async def make(cache, key):
            await real(cache, key)
            made.append(key)
            if len(made) == 2:
                done.set()

        tints.make = make
        worker = asyncio.create_task(tints.run(Cache()))
        await asyncio.sleep(0)
        assert tints.lookup(good) == "" and tints.lookup(bad) == ""
        await asyncio.wait_for(done.wait(), 10)
        worker.cancel()
        return tints

    tints = asyncio.run(go())
    assert HEX.match(tints.lookup(good))
    assert tints.lookup(bad) == ""  # nothing known...
    assert not tints._want  # ...and not queued again until its retry time


def test_a_poster_ffmpeg_could_not_read_is_asked_again_not_stored_as_no_colour(monkeypatch):
    """A busy NAS (ffmpeg's timeout) is not a grey poster: nothing is stored, the poster is retried after RETRY."""
    key = "https://images.metahub.space/poster/medium/tt0000004/img"

    class Cache:
        _slots = asyncio.Semaphore(1)

        async def _download(self, key):
            return b"\x89PNG\r\n\x1a\n"

    monkeypatch.setattr(arttint.artwork, "input_format", lambda data: "png_pipe")
    monkeypatch.setattr(arttint, "tint_from_image", lambda data, fmt=None: None)
    tints = arttint.Tints()
    asyncio.run(tints.make(Cache(), key))
    assert key not in tints._by
    assert round((tints._retry[key] - time.monotonic()) * 1000) > arttint.RETRY * 2000  # ffmpeg missing or failing: tomorrow, not every hour
    assert tints.lookup(key) == "" and not tints._want  # not queued again before its retry time


def test_a_poster_that_fails_again_is_the_newest_in_the_retry_table_not_the_next_dropped(monkeypatch):
    monkeypatch.setattr(arttint, "MAX_RETRY", 3)
    tints = arttint.Tints()
    key = [f"https://images.metahub.space/poster/medium/tt{i:07d}/img" for i in range(4)]
    for k in key[:3]:
        tints._later(k, 60)
    tints._later(key[0], 60)  # the first fails again: it is now the newest
    tints._later(key[3], 60)  # the table is full: the oldest goes, which is key[1]
    assert list(tints._retry) == [key[2], key[0], key[3]], list(tints._retry)  # before: key[0] went, though just failed


def test_the_retry_table_is_bounded_on_every_path(monkeypatch):
    monkeypatch.setattr(arttint, "MAX_RETRY", 5)
    tints = arttint.Tints()
    for i in range(12):
        tints._later(f"https://images.metahub.space/poster/medium/tt{i:07d}/img", 60)
    assert len(tints._retry) == 5 and "tt0000011" in list(tints._retry)[-1]

    class Cache:
        _slots = asyncio.Semaphore(1)

        async def _download(self, key):
            raise ValueError("not an ArtUnavailable")

    for i in range(12, 20):
        asyncio.run(tints.make(Cache(), f"https://images.metahub.space/poster/medium/tt{i:07d}/img"))
    assert len(tints._retry) == 5


def test_the_worker_survives_a_step_that_raises_and_a_queue_that_grows_under_it(monkeypatch):
    a = "https://images.metahub.space/poster/medium/tt0000005/img"
    b = "https://images.metahub.space/poster/medium/tt0000006/img"
    monkeypatch.setattr(arttint, "GAP", 0.0)

    async def go():
        tints = arttint.Tints()
        seen: list[str] = []
        done = asyncio.Event()

        async def make(cache, key):
            seen.append(key)
            if key == a:
                tints._want[b] = None  # a request thread asking while the worker walks the queue
                raise RuntimeError("boom")
            done.set()

        tints.make = make
        tints._want[a] = None
        worker = asyncio.create_task(tints.run(None))
        await asyncio.wait_for(done.wait(), 10)
        alive = not worker.done()
        worker.cancel()
        return seen, alive

    seen, alive = asyncio.run(go())
    assert seen == [a, b] and alive


# ---- day 34 P0: every card gives glow feedback (docs/UI.md "Day 34 P0: the glow that always answers") ----


def test_calm_lifts_a_dark_grey_corner_to_a_faint_warm_white_and_leaves_colour_and_light_alone():
    casino = "2c2727-392d2a-322d29-342d29"  # a real one: 16-19% lightness, nearly grey
    for corner in arttint.calm(casino).split("-"):
        r, g, b = _hsl(corner)
        assert 95 <= max(r, g, b) <= 150, corner  # visible on the dark page, a faint white and not a lamp
        assert max(r, g, b) - min(r, g, b) <= 24, corner  # warm, never a colour
    black = arttint.calm("1f1f1f-1f1f1f-202020-222222")
    assert all(max(_hsl(c)) >= 110 for c in black.split("-"))
    keep = "2c3b52-2c3e56-2a4f70-2c596c"  # dark navy: its hue is its glow, calm leaves it
    assert arttint.calm(keep) == keep
    pale = "e0802a-d3a080-8c8c8c-c0c0c0"
    assert arttint.calm(pale) == pale


def test_lookup_calms_what_it_answers_and_the_card_gets_it():
    tints = arttint.Tints()
    tints._by[artwork.canonical(POSTER)] = "202020-202020-202020-202020"
    assert tints.lookup(POSTER) == arttint.calm("202020-202020-202020-202020") != "202020-202020-202020-202020"
    tints._by[artwork.canonical(POSTER)] = ""
    assert tints.lookup(POSTER) == ""  # no usable colour stays no tint


def test_the_posters_being_shown_go_first_in_their_own_order_and_a_full_queue_drops_the_oldest(monkeypatch):
    tints = arttint.Tints()
    mk = lambda n: f"https://image.tmdb.org/t/p/w500/p{n}.jpg"  # noqa: E731
    now = [100.0]
    monkeypatch.setattr(arttint.time, "monotonic", lambda: now[0])
    for n in (1, 2, 3):  # an older page
        tints.lookup(mk(n))
    now[0] += 5  # the person opens another page: its posters, in its order, go in front
    for n in (7, 8, 9):
        tints.lookup(mk(n))
    assert list(tints._want) == [artwork.canonical(mk(n)) for n in (7, 8, 9, 1, 2, 3)]
    monkeypatch.setattr(arttint, "MAX_QUEUED", 4)
    now[0] += 5
    tints.lookup(mk(20))
    assert list(tints._want) == [artwork.canonical(mk(n)) for n in (20, 7, 8, 9)]  # the oldest (1, 2, 3) went
