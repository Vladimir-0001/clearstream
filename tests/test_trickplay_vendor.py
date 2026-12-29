"""Scrub thumbnails decode with NVDEC on NVIDIA only (docs/TRICKPLAY.md "CUDA on NVIDIA only").

Since batch 6 ``gpu.can_decode`` is true on Intel too, but ``chunk_args`` always builds ``gpu.cuda_input()``: every
Intel film's first chunk tried ``-hwaccel cuda``, failed ("Cannot load libcuda.so.1"), and the CPU redid it. Intel
hosts now decode thumbnails on the CPU from the start; NVIDIA keeps NVDEC. Thumbnails never take a GPU slot.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import gpu, health, trickplay
from tests.test_trickplay import library  # noqa: F401 - fixture; skips without ffmpeg (needs_ffmpeg: ci/skips.py)


@pytest.mark.parametrize("vendor", [gpu.INTEL, gpu.NVIDIA])
def test_thumbnails_ask_for_cuda_only_on_nvidia(authed: TestClient, library: dict[str, Any],  # noqa: F811
                                                monkeypatch: pytest.MonkeyPatch, vendor: str) -> None:
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test", vendor=vendor,
                                                   node="/dev/dri/renderD128" if vendor == gpu.INTEL else None))
    monkeypatch.setattr(gpu, "_active", 0)
    claims: list[str] = []
    real_claim = gpu.claim
    monkeypatch.setattr(gpu, "claim", lambda *a, **k: claims.append("claim") or real_claim(*a, **k))
    seen: list[bool] = []
    real_args = trickplay.chunk_args

    def chunk_args(*args: Any, cuda: bool, **kwargs: Any) -> list[str]:
        seen.append(cuda)
        return real_args(*args, cuda=False, **kwargs)  # this PC's NVIDIA card must not decide the test

    monkeypatch.setattr(trickplay, "chunk_args", chunk_args)
    monkeypatch.setattr(health, "busy", lambda _state: None)
    final = asyncio.run(trickplay.service(library["state"]).render(library["film"], opened=True))
    assert isinstance(final, Path) and final.exists()
    assert seen and all(cuda == (vendor == gpu.NVIDIA) for cuda in seen), seen
    assert claims == [] and gpu._active == 0
