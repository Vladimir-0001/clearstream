"""A missing torrent ends a gate read at INFO. Timeouts warn and unexpected failures keep their traceback."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpx
import pytest

from app.partial import Gate, PartialFile, Pieces
from app.qbit import QbitClient, QbitRequestError, QbitUnavailable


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


@pytest.mark.parametrize("case", ["uncached", "stale", "refresh"])
def test_removed_torrent_discards_its_piece_map(tmp_path, caplog, case):
    caplog.set_level(logging.INFO, logger="app.partial")
    path = tmp_path / "removed.mkv"
    path.write_bytes(b"x" * 4096)
    pf = PartialFile("a" * 40, 0, path, 4096, 0, 1024)
    calls = []

    def removed(request):
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        calls.append(request.url.path)
        return httpx.Response(404)

    async def scenario():
        qbit = QbitClient("http://qbit", "", "", transport=httpx.MockTransport(removed))
        gate = Gate(Pieces(qbit))
        try:
            if case != "uncached":
                gate.pieces._cache[pf.info_hash] = (float("-inf"), [2] * 4)
            if case == "refresh":
                with pytest.raises(QbitRequestError):
                    await gate.pieces.fresh(pf.info_hash)
            else:
                url = await gate.url(pf)
                async with httpx.AsyncClient() as client:
                    # Headers precede the map request. End the body without serving stale bytes.
                    with pytest.raises(httpx.RemoteProtocolError):
                        await client.get(url, timeout=10)
            assert gate.pieces.last(pf.info_hash) is None
        finally:
            await gate.close()
            await qbit.aclose()

    asyncio.run(scenario())
    [record] = [r for r in caplog.records if r.name == "app.partial"]
    assert record.levelno == logging.INFO and record.exc_info is None
    if case == "refresh":
        assert "piece map missing" in record.getMessage()
    else:
        assert "torrent removed" in record.getMessage()
    assert calls == ["/api/v2/torrents/pieceStates"] * (1 if case == "refresh" else 3)


def test_other_qbit_request_errors_still_have_a_traceback(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="app.partial")
    read_through_gate(tmp_path, QbitRequestError("qBittorrent returned HTTP 500"))
    [record] = gate_records(caplog)
    assert record.levelno == logging.ERROR and record.exc_info is not None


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
