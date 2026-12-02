"""Day 8, words team (docs/PERFORMANCE.md "Day 8: words"): U8-8, a qBittorrent that doesn't answer the gate's
pieceStates ask is logged as a warning without a traceback; any other failure keeps ERROR with its traceback."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpx
import pytest

from app.partial import Gate, PartialFile, Pieces
from app.qbit import QbitUnavailable


class FailingPieces:
    """A qBittorrent whose piece map ask fails with ``error``."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def piece_states(self, _hash: str) -> list[int]:
        raise self.error


def read_through_gate(tmp_path: Path, error: Exception) -> None:
    path = tmp_path / "film.mkv"
    path.write_bytes(b"\1" * 4096)

    async def scenario() -> None:
        gate = Gate(Pieces(FailingPieces(error)))
        url = await gate.url(PartialFile("a" * 40, 0, path, 4096, 0, 1024))
        async with httpx.AsyncClient() as client:
            # The gate answers the headers, then the body ends when the piece map can't be had.
            with pytest.raises(httpx.HTTPError):
                await client.get(url, timeout=10)
        await gate.close()

    asyncio.run(scenario())


def gate_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "app.partial" and "partial-file gate request failed" in r.getMessage()]


def test_a_qbittorrent_timeout_is_a_warning_without_a_traceback(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.partial")
    read_through_gate(tmp_path, QbitUnavailable("qBittorrent request timed out: /api/v2/torrents/pieceStates"))
    [record] = gate_records(caplog)
    assert record.levelno == logging.WARNING
    assert record.exc_info is None  # no traceback for an expected timeout
    assert record.error == "qBittorrent request timed out: /api/v2/torrents/pieceStates"  # type: ignore[attr-defined]


def test_an_unexpected_failure_stays_an_error_with_its_traceback(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.partial")
    read_through_gate(tmp_path, RuntimeError("a bug"))
    [record] = gate_records(caplog)
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None and record.exc_info[0] is RuntimeError
