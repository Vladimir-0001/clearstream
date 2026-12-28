"""Engine round 11, day 29 P0 (docs/OPENING-ENGINE.md "Round 11: two adds of one copy at once"; the re-measure's
BUG-warm-vs-press.md): a greedy warm and a Play add of the same copy reached the engine 4 ms apart. ``add`` looked for
a held torrent before the session's add and outside its lock, so both passed, and libtorrent handed the second add the
first one's handle. Whichever took the lock first won: the second answered "Ok." with no entry of its own (a Play add
then waited 20 s unlisted, the app's PENDING_WAIT, behind a warm: the measured dead press), or, the desk's review of
#336, the second built its entry on the first one's handle and flags (a Play entry on a warm's upload-mode handle
downloads nothing). The look and the session's add now happen together under the lock, so the second add is refused
in every interleaving, and the app sends it to qBittorrent at once. Real libtorrent 2.0 on tests/engine_swarm.py's
loopback swarm."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from opening_engine import lease
from tests import engine_swarm
from tests.engine_swarm import KiB, MiB, needs_libtorrent

STEP = 2.0  # seconds the first add waits inside the session for the second one, which the lock may keep waiting


def _add(run: Any, film: Any, warm: bool) -> str:
    folder = run.downloads / ".cs-warm" / "0" if warm else run.downloads
    return run.engine.add(torrent=None, magnet=film.magnet(), save_path=str(folder), category="c", play=True,
                          warming=lease.Warm(until=1e12, bytes=64 * KiB) if warm else None)


@needs_libtorrent
@pytest.mark.parametrize("locks_first", ["first", "second"])
@pytest.mark.parametrize("first", ["warm", "play"])
def test_the_second_of_two_adds_of_one_copy_at_once_is_refused_in_every_interleaving(
        tmp_path: Path, first: str, locks_first: str) -> None:
    """The first add is in the session (libtorrent made its handle, with its flags) but has no entry yet. Then:

    - ``locks_first="first"``: the second add reaches the session, and gets the first one's handle once the first's
      entry has landed. Before: answered "Ok." with no entry (``DID NOT RAISE``).
    - ``locks_first="second"`` (the desk's review): the second add runs to its end before the first takes the lock.
      Before: the second's entry was built on the first one's handle (``DID NOT RAISE``; for a Play second, an entry
      on the warm's upload-mode handle).

    Now the second add waits on the lock the first holds through its session add (each wait below then runs out after
    STEP), and is refused; the first add's entry and handle are its own."""
    import libtorrent as lt

    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=512 * KiB, name="Twice.Pack", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        real = run.engine.ses
        in_session, second_called, first_done, second_done = (threading.Event() for _ in range(4))
        calls: list[str] = []

        class Session:
            """The engine's session, its two adds interleaved as above; everything else is the real session's."""

            def __getattr__(self, name: str) -> Any:
                return getattr(real, name)

            def add_torrent(self, atp: Any) -> Any:
                calls.append(threading.current_thread().name)
                if len(calls) == 1:
                    handle = real.add_torrent(atp)
                    in_session.set()
                    (second_called if locks_first == "first" else second_done).wait(STEP)
                    return handle
                second_called.set()
                if locks_first == "first":
                    first_done.wait(10)
                return real.add_torrent(atp)

        results: dict[str, Any] = {}

        def adding(name: str, warm: bool, done: threading.Event) -> None:
            try:
                results[name] = _add(run, film, warm)
            except Exception as exc:  # noqa: BLE001 - the test reads which add was refused, and why
                results[name] = exc
            finally:
                done.set()

        run.engine.ses = Session()
        one = threading.Thread(target=adding, args=("first", first == "warm", first_done), name="first")
        two = threading.Thread(target=adding, args=("second", first != "warm", second_done), name="second")
        try:
            one.start()
            assert in_session.wait(10)
            two.start()
            one.join(30)
            two.join(30)
        finally:
            run.engine.ses = real
        refusal = "a warm holds this torrent" if first == "warm" else "this torrent is held"
        assert isinstance(results.get("second"), ValueError) and refusal in str(results["second"]), \
            f"the second add was not refused: {results.get('second')!r}"
        key = results["first"]
        assert isinstance(key, str), f"the first add failed: {key!r}"
        entry = run.engine.entries[key]
        assert (entry.warm is not None) == (first == "warm"), "the first add's entry is its own"
        if first == "play":  # a Play entry never sits on a warm's upload-mode handle
            # Bugfinder #167: a Play magnet's own add asks for nothing until its guard has seen the file list
            # (``guard_lift``), so it may sit in upload mode here; that upload mode is its own, and the guard lifts it
            # (libtorrent applies ``unset_flags`` on its own thread, just after ``guard_lift`` drops). A Play entry on
            # a warm's upload-mode handle would stay in upload mode.
            engine_swarm.until(lambda: not entry.guard_lift
                               and not entry.handle.flags() & lt.torrent_flags.upload_mode,
                               what="the guard saw the Play copy's file list and lifted its upload mode")
        assert calls[0] == "first"
