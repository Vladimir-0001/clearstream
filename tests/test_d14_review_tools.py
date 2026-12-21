"""Day-14 review fix, tools team (docs/SECURITY.md "Day 14: PT-43 to PT-46"): a stopped flood's last count reaches the log.

PT-46 writes one "rate limited" (or "hls start refused") line per key per window and counts the rest as
``suppressed`` on that key's next line. The independent review found that the count of a flood's final window was
written only if the same key was refused again, so when a flood stopped, its last window's refusals never reached the
log. Now a closed window's count is written as a "refusals counted" line: when any key writes a line, when the oldest
key is forgotten, and by a timer on the event loop. The gate tests for the same review are in tests/test_sandbox_d14.py.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from app import middleware

ACCESS_LOG = "clearstream.access"


class _Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def counted(self) -> list[tuple[str, int]]:
        return [(r.key, r.suppressed) for r in self.records if r.getMessage() == "refusals counted"]


@pytest.fixture
def lines() -> _Lines:
    """The access log's records, caught on its own logger (the app's logging setup may own the root's handlers)."""
    handler = _Lines()
    logger = logging.getLogger(ACCESS_LOG)
    old = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    yield handler
    logger.removeHandler(handler)
    logger.setLevel(old)


def _state(window: float = 60.0) -> SimpleNamespace:
    return SimpleNamespace(limiter=SimpleNamespace(window=window))


def test_a_stopped_flood_s_last_count_is_written_when_its_window_closes(lines: _Lines) -> None:
    """One client floods, then stops: no further refusal of its key ever comes. On 6c42658 its 4 unwritten refusals
    were lost; now the timer armed at its first unwritten refusal writes them once the window closes."""
    state = _state(window=0.05)

    async def flood() -> list[int | None]:
        got = [middleware._refusal_line(state, "read:100.64.1.2") for _ in range(5)]
        await asyncio.sleep(0.4)
        return got

    assert asyncio.run(flood()) == [0, None, None, None, None]
    assert lines.counted() == [("read:100.64.1.2", 4)]
    assert state._refusal_lines == {}, "the key is forgotten: its next refusal writes a line again"
    assert state._refusal_timer is None
    assert middleware._refusal_line(state, "read:100.64.1.2") == 0, "its count was written already"


def test_any_key_s_line_writes_the_counts_of_other_keys_closed_windows(lines: _Lines) -> None:
    """Off the event loop (no timer), the next line any key writes looks for closed windows. A session key shows 8
    hex characters of its digest, never more."""
    state = _state()
    session = "read:session:" + "ab12" * 8
    assert [middleware._refusal_line(state, session) for _ in range(3)] == [0, None, None]
    assert middleware._refusal_line(state, "hls:1a2b3c4d:start_limit") == 0
    assert middleware._refusal_line(state, "hls:1a2b3c4d:start_limit") is None
    assert lines.counted() == [], "windows still open: nothing yet"
    for entry in state._refusal_lines.values():
        entry[0] = 0.0  # both windows closed
    state._refusal_flushed_at = 0.0
    assert middleware._refusal_line(state, "login:100.64.9.9") == 0
    assert sorted(lines.counted()) == [("hls:1a2b3c4d:start_limit", 1), ("read:session:ab12ab12", 2)]
    assert all("ab12ab12ab12" not in str(r.__dict__) for r in lines.records), "no full digest"
    assert set(state._refusal_lines) == {"login:100.64.9.9"}
    # The same key's own next line still carries its count (PT-46, unchanged), and isn't written twice.
    assert middleware._refusal_line(state, "login:100.64.9.9") is None
    state._refusal_lines["login:100.64.9.9"][0] = 0.0
    assert middleware._refusal_line(state, "login:100.64.9.9") == 1
    assert len(lines.counted()) == 2


def test_a_forgotten_key_s_count_is_written_and_looks_are_at_most_one_a_second(lines: _Lines, monkeypatch) -> None:
    monkeypatch.setattr(middleware, "REFUSAL_LOG_KEYS", 2)
    state = _state()
    assert [middleware._refusal_line(state, "read:192.168.1.1") for _ in range(4)] == [0, None, None, None]
    middleware._refusal_line(state, "read:192.168.1.10")
    middleware._refusal_line(state, "read:192.168.1.11")  # past the bound: 192.168.1.1 is forgotten, its 3 written
    assert lines.counted() == [("read:192.168.1.1", 3)]
    # A closed window right after a look waits for the next look (REFUSAL_FLUSH_EVERY), not every line's.
    monkeypatch.setattr(middleware, "REFUSAL_LOG_KEYS", 4096)
    middleware._refusal_line(state, "read:192.168.1.10")
    state._refusal_lines["read:192.168.1.10"][0] = 0.0
    middleware._refusal_line(state, "read:192.168.1.12")
    assert lines.counted() == [("read:192.168.1.1", 3)]
    assert middleware._flush_refusals(state) == 1
    assert lines.counted() == [("read:192.168.1.1", 3), ("read:192.168.1.10", 1)]
