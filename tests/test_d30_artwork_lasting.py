"""Day 30: an image that fails because of itself (too large, over MAX_PIXELS, not an image) is not fetched again
every sweep round (app/artwork.py LASTING_FAILURE_TTL; docs/ARTWORK.md "Day 30: failures that last"). On 12-03 the
sweep re-downloaded the same 8 MB+ logos each round: FAILURE_TTL equalled ROUND_EVERY."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import artsource, artwork

LOGO = "https://image.tmdb.org/t/p/original/abc123.png"


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer, steps: list[float]) -> list[int]:
    """Asks for LOGO once at each clock step (as each sweep round does); returns the upstream hits per step."""
    clock = [1000.0]
    monkeypatch.setattr(artwork, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    hits: list[int] = []

    async def body() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: (hits.append(1), answer(r))[1])) as http:
            cache = artwork.ArtCache(http, tmp_path / "art")
            seen = []
            for step in steps:
                clock[0] += step
                task = cache._start(LOGO, cache.key(LOGO))
                if task is not None:
                    with pytest.raises(artwork.ArtUnavailable):
                        await task
                seen.append(len(hits))
            hits[:] = seen

    asyncio.run(body())
    return hits


def test_the_failure_ttls_against_the_sweep_round() -> None:
    assert artwork.FAILURE_TTL <= artsource.ROUND_EVERY < artwork.LASTING_FAILURE_TTL


def test_a_too_large_logo_is_not_downloaded_again_each_round(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert artwork.allowed(LOGO)
    big = b"\x89PNG\r\n\x1a\n" + b"\0" * (artwork.MAX_SOURCE_BYTES + 1)
    rounds = [0, artsource.ROUND_EVERY + 30, artsource.ROUND_EVERY + 30, artwork.LASTING_FAILURE_TTL]
    seen = _run(tmp_path, monkeypatch, lambda _r: httpx.Response(200, content=big), rounds)
    assert seen == [1, 1, 1, 2]   # fetched once, then not for a day


def test_an_upstream_error_is_still_retried_after_ten_minutes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Guard: a 503 or a network error says nothing about the image, so the short retry stays.
    rounds = [0, artwork.FAILURE_TTL - 10, 20]
    seen = _run(tmp_path, monkeypatch, lambda _r: httpx.Response(503), rounds)
    assert seen == [1, 1, 2]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_an_image_over_max_pixels_is_a_lasting_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    png = tmp_path / "big.png"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",  # noqa: S603, S607
                    "color=c=red:s=8000x6000", "-frames:v", "1", str(png)], check=True, timeout=60)
    data = png.read_bytes()
    assert len(data) < artwork.MAX_SOURCE_BYTES   # small file, 48 MP: only ffmpeg's -max_pixels refuses it
    seen = _run(tmp_path, monkeypatch, lambda _r: httpx.Response(200, content=data),
                [0, artsource.ROUND_EVERY + 30])
    assert seen == [1, 1]
