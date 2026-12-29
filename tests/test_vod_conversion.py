"""#334 (docs/IOS-PLAYBACK.md "12-28: one store per conversion"): ``vod.conversion`` names the conversion a native
session answers with, so the iPhone app's fragment store of one conversion never feeds another on the same piece
grid (tests/greedy_conversion.cjs plays that side)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app import gpu, transcode, vod

FILM: dict[str, Any] = {"video": {"codec": "h264", "width": 1920, "height": 1080, "pix_fmt": "yuv420p"},
                        "copy_video": False, "duration": 600.0}


def _tag(monkeypatch: pytest.MonkeyPatch, info: dict[str, Any], encoder: str) -> str:
    async def encoders(_info: dict[str, Any], _path: Any = None) -> list[str]:
        return [encoder]

    monkeypatch.setattr(transcode, "encoders", encoders)
    return asyncio.run(vod.conversion(SimpleNamespace(info=info, path="/films/film.mkv")))  # type: ignore[arg-type]


def test_a_copied_picture_is_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _tag(monkeypatch, {**FILM, "copy_video": True}, gpu.CPU) == "copy"


def test_each_encoder_and_step_names_its_own_conversion(monkeypatch: pytest.MonkeyPatch) -> None:
    cpu, nvenc = _tag(monkeypatch, FILM, gpu.CPU), _tag(monkeypatch, FILM, gpu.NVENC)
    low = _tag(monkeypatch, {**FILM, **transcode.step_plan("low")}, gpu.CPU)
    assert cpu.startswith("cpuauto") and nvenc.startswith("nvencauto") and low.startswith("cpulow")
    assert len({cpu, nvenc, low}) == 3


def test_the_same_conversion_keeps_its_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _tag(monkeypatch, FILM, gpu.CPU) == _tag(monkeypatch, dict(FILM), gpu.CPU)


def test_other_encoder_settings_change_the_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _tag(monkeypatch, FILM, gpu.NVENC)
    monkeypatch.setattr(transcode, "NVENC_QUALITY", transcode.NVENC_QUALITY + 2)  # a deploy with other settings
    assert _tag(monkeypatch, FILM, gpu.NVENC) != before
