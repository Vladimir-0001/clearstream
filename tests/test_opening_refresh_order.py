"""A focus from the API and a tick must update one handle in the same order as the deadline map."""

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

from opening_engine import plan
from tests.engine_swarm import MiB, needs_libtorrent


@needs_libtorrent
def test_hint_cannot_reset_a_fallback_deadline_before_the_tick_sends_it() -> None:
    from opening_engine.engine import Engine, Entry

    # #627: the verified head and EOF leave a fallback for 30 and 31. The API then locates
    # the real index in 31 alone. Force the focus to arrive during the first handle write.
    span = plan.Span(offset=40 * MiB, size=986 * MiB, piece_length=32 * MiB, num_pieces=35)
    handle = Mock()
    handle.status.return_value = SimpleNamespace(
        pieces=[p in (1, 32) for p in range(35)], has_metadata=True, flags=0, download_rate=0,
        is_seeding=False, is_finished=False, total_payload_download=0,
    )
    handle.get_download_queue.return_value = []  # (#84: the engine reads the queue on every refresh)
    handle.torrent_file.return_value.num_pieces.return_value = 35
    files = handle.torrent_file.return_value.files.return_value  # (bugfinder #167: the engine reads every name)
    files.num_files.return_value = 3
    files.file_path.side_effect = lambda i: f"synthetic/part{i}.mkv"
    handle.get_piece_priorities.return_value = [4] * 35
    entry = Entry(handle, "", 0, play=True, windows={1: plan.Focus(file=1)}, priority_intent=[0, 4, 0])
    engine = Engine.__new__(Engine)
    engine._pops, engine._wake, engine._written_lock = 0, threading.Event(), threading.Lock()  # (#84)
    engine._span = Mock(return_value=span)
    engine._wanted_pieces = Mock(return_value=set(range(1, 33)))
    sent: set[int] = set()
    writing = threading.Event()
    resume = threading.Event()

    def send(piece: int, ms: int) -> None:
        if piece == 30:
            writing.set()
            assert resume.wait(10)
        sent.add(piece)

    handle.set_piece_deadline.side_effect = send
    handle.reset_piece_deadline.side_effect = sent.discard

    def hint() -> None:
        assert writing.wait(10)
        # If the tick owns the lock, let it finish, then refocus. Otherwise force the
        # old race: finish the new plan before the tick can write the old deadlines.
        if entry.lock.acquire(blocking=False):
            entry.lock.release()
        else:
            resume.set()
        try:
            with entry.lock:
                entry.windows[1] = plan.Focus(file=1, index=[(span.size - 3 * MiB, span.size)])
            engine._refresh(entry)
        finally:
            resume.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(hint)
        engine._refresh(entry)
        pending.result(timeout=10)
    assert entry.gated_pieces == {1, 31, 32}
    assert set(entry.deadlines.set) == {31}
    assert sent == {31}
