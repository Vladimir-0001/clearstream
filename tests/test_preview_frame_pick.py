"""Day 38 (docs/ARTWORK.md "Day 38: no black resume pictures"): a file's picture is never a black frame when the
film has a lit one. The owner's Ferris Bueller's Day Off resume card was solid black: its frame at 30 s is black."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import previews


def pick(duration: float, lumas: dict[float, float | None]) -> tuple[float, list[float]]:
    asked: list[float] = []

    def measure(_path: Path, at: float) -> float | None:
        asked.append(round(at, 3))
        return lumas.get(round(at, 3))

    return asyncio.run(previews.pick_point(Path("film.mp4"), duration, measure)), asked


def test_a_lit_first_point_is_kept_and_nothing_else_is_measured() -> None:
    assert pick(6000, {30.0: 90.0}) == (30.0, [30.0])


def test_a_black_first_point_moves_to_the_first_lit_one() -> None:
    # Ferris (production, 2026-12-11): 0.0 at 30 s; the next point, 15 % in, is lit.
    at, asked = pick(6200, {30.0: 0.0, 930.0: 3.0, 1550.0: 70.0, 2480.0: 90.0})
    assert at == 1550.0
    assert asked == [30.0, 930.0, 1550.0]


def test_an_all_dark_film_takes_its_brightest_point() -> None:
    at, _ = pick(1000, {30.0: 2.0, 150.0: 9.0, 250.0: 20.0, 400.0: 5.0, 550.0: None})
    assert at == 250.0


def test_unknown_length_or_no_measure_keeps_the_old_point() -> None:
    assert pick(0, {}) == (0.0, [])
    assert pick(100, {})[0] == 10.0  # ffmpeg could say nothing: the old min(30 s, 10 %)


def test_the_cache_key_changed_so_old_black_pictures_are_not_served() -> None:
    assert previews.CACHE_VERSION != "v1"


@pytest.fixture
def black_opening(authed: TestClient) -> tuple[TestClient, int]:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Real preview regression requires ffmpeg and ffprobe")
    state = authed.app.state.cs
    path = state.settings.downloads_dir / "Black opening.mp4"
    # 4 s of black, then 16 s of a lit test card: min(30 s, 10 %) = 2 s is black, 15 % = 3 s too, 25 % = 5 s is lit.
    subprocess.run(  # noqa: S603 - fixed encoder arguments and a temporary test file
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error",
         "-f", "lavfi", "-i", "color=c=black:size=320x180:rate=10:duration=4",
         "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10:duration=16",
         "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]", "-c:v", "libx264", "-g", "10",
         "-preset", "ultrafast", "-threads", "1", "-y", str(path)],
        check=True, capture_output=True, timeout=30,
    )
    state.indexer.scan()
    item = authed.get("/api/media", params={"q": "Black opening"}).json()["items"][0]
    return authed, item["id"]


def test_a_film_with_a_black_opening_gets_a_lit_picture(black_opening: tuple[TestClient, int], tmp_path: Path) -> None:
    client, mid = black_opening
    thumb = client.get(f"/api/media/{mid}/thumbnail")
    assert thumb.status_code == 200 and thumb.content.startswith(b"\xff\xd8")
    picture = tmp_path / "thumb.jpg"
    picture.write_bytes(thumb.content)
    grey = subprocess.run(  # noqa: S603 - inspect only the generated picture
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-i", str(picture), "-vf", "scale=16:9,format=gray",
         "-f", "rawvideo", "pipe:1"], check=True, capture_output=True, timeout=10,
    ).stdout
    assert sum(grey) / len(grey) >= previews.DARK_FRAME, "before: the frame at min(30 s, 10 %) was black"
