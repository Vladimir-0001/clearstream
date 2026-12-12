"""The opening engine's contract (docs/OPENING-ENGINE.md "Testing the engine"): every call the app's adapter
(``app.engine.DeadlineEngine``, the real client code) makes, with the answers the app relies on, checked against
- **engine**: the real engine (libtorrent 2.0.11) on a loopback swarm (tests/engine_swarm.py), over its Unix socket;
- **double**: tests/engine_double.py ``OpeningDouble``, the in-process double for the app's tests;
- **router-fake**: tests/test_engine_router.py's ``FakeOpening`` (the adapter team's), with its known drifts from the
  real engine as xfails (``DRIFTS``). Not strict while the adapter team fixes them on its own branch (two already,
  day 27), so neither branch breaks the other's merge; once tests/test_engine_router.py uses ``OpeningDouble``, this
  backend and ``DRIFTS`` go.
A double that drifts from the engine fails here, in CI, on the call that drifted."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.engine import DeadlineEngine
from app.qbit import QbitAuthError, QbitError, QbitRequestError
from tests import engine_swarm
from tests.engine_double import OpeningDouble
from tests.engine_swarm import KiB, MiB, until

ROW_KEYS = {"hash", "name", "state", "category", "progress", "dlspeed", "upspeed", "size", "total_size",
            "amount_left", "num_seeds", "num_leechs", "save_path", "content_path", "added_on", "completion_on", "eta",
            "seq_dl", "f_l_piece_prio", "priority", "engine", "deadlines", "overdue"}
STATES = {"metaDL", "downloading", "stalledDL", "stoppedDL", "checkingDL", "uploading", "stalledUP", "stoppedUP",
          "error"}
FILE_KEYS = {"index", "name", "size", "progress", "priority", "piece_range", "is_seed"}
HEALTH_KEYS = {"vpn", "interface", "listen_port", "dht_nodes", "torrents", "tunnel_changes", "libtorrent", "api"}
DEAD = "0123456789abcdef" * 2 + "01234567"  # an info hash nobody seeds: its metadata never comes
SAVE = "/downloads"

# FakeOpening (tests/test_engine_router.py, phase 1 merged) against the real engine, 2026-11-28: a strict xfail each
# on that backend. Desk review: phase 1 fixed the unknown-hash skip (its line went) and health's 503 (the VPN line now
# names what is left); an XPASS now fails, so a fix that lands must take its line out.
DRIFTS = {
    "test_health_answers_v1_and_the_vpns_state": "health lacks listen_port, dht_nodes, tunnel_changes, libtorrent, api",
    "test_a_play_magnet_is_listed_in_qbittorrents_row_shape": "its row lacks size, total_size, eta, completion_on, …",
    "test_before_its_metadata_a_magnet_reads_empty_and_focus_waits": "pieceStates is always [2, 2, 1, 0], properties "
                                                                     "always a piece size, focus always 200",
    "test_focus_takes_the_window_and_a_hash_the_engine_does_not_hold_is_not_found": "focus takes a file the torrent "
                                                                                    "lacks",
    "test_after_its_metadata_files_properties_and_the_piece_map_agree": "files and properties are never filled",
    "test_stop_and_start_show_in_the_row": "stop and start change nothing",
    "test_file_priorities_round_trip_in_qbittorrents_numbers": "filePrio changes nothing",
    "test_with_the_vpn_down_health_says_so_and_play_adds_are_refused": "its add doesn't answer 503 vpn_down while the "
                                                                        "VPN is down",
    "test_a_finished_download_reads_complete_and_seeding": "the row and piece map never finish",
    "test_a_torrent_file_add_has_its_files_at_once": "a .torrent add lists no files",
    # round 2 (2026-11-27 evening)
    "test_health_says_each_file_keeps_its_own_window": "health has no \"focus\"",
    "test_focus_on_two_files_keeps_both_windows": "focus counts no deadlines (always 3)",
    "test_a_delete_without_files_leaves_them_on_disk": "it keeps no files to check",
    # round 3 (2026-11-28, engine phase 1)
    "test_a_delete_with_files_takes_what_the_engine_wrote": "it keeps no files to check",
    # day 28 (the race and the warms through the engine): FakeOpening has no warm class
    "test_health_says_the_engine_takes_warms": "health has no \"warm\"",
    "test_a_warm_is_in_no_list_and_fetches_only_its_opening": "no warm class: the add is listed",
    "test_a_warm_s_lease_ends_it_with_its_files": "no warm class",
    "test_an_adopted_warm_is_an_ordinary_listed_copy_in_the_save_path": "no warm class",
    "test_no_add_takes_a_warm_s_copy_and_any_delete_takes_its_files": "no warm class",
    "test_a_pick_warm_wants_nothing_until_the_app_names_its_file_then_only_that_file": "no warm class",
}


class Backend:
    """One engine to check: its client, the swarm's film, and how to move it on."""

    name = ""
    token = ""

    def client(self, token: str | None = None) -> DeadlineEngine:
        raise NotImplementedError

    def metadata(self, key: str) -> None:
        """Wait until (or make it so that) the film's metadata is in."""

    def finish(self, key: str) -> None:
        """Wait until (or make it so that) the film is complete."""

    def vpn_down(self) -> None:
        raise NotImplementedError

    def path(self, sub: str = "") -> str:
        """A save path under the engine's downloads folder (day 28: a warm's ``.cs-warm/<slot>``)."""
        return f"{SAVE}/{sub}" if sub else SAVE

    def advance_clock(self, seconds: float) -> bool:
        """Advance an in-process double/fake's clock without sleeping. Returns True if clock is virtual."""
        return False

    def close(self) -> None:
        pass


class Real(Backend):
    name, token = "engine", engine_swarm.TOKEN

    def __init__(self, tmp: Path) -> None:
        self.stack = contextlib.ExitStack()
        self.run, self.film, _seeder, _tracker = self.stack.enter_context(
            # 512 KiB/s: the 1.5 MiB pack takes 3 s, so a check that pauses it after the metadata sees pieces missing
            engine_swarm.swarm(tmp, [MiB, MiB // 2], rate=512 * KiB, name="Contract.Pack", piece=32 * KiB))

    def client(self, token: str | None = None) -> DeadlineEngine:
        return DeadlineEngine(token or self.token, socket=self.run.socket, timeout=10.0)

    def metadata(self, key: str) -> None:
        until(lambda: self.run.engine.files(key), 30, what="the metadata")

    def finish(self, key: str) -> None:
        try:
            until(lambda: all(s == 2 for s in self.run.engine.piece_states(key) or [0]), 60, what="the download")
        except AssertionError as exc:  # (CI 4125: say what the copy looked like, not only that it didn't finish)
            raise AssertionError(f"{exc}; {engine_swarm.copy_facts(self.run.engine, key)}") from None
        until(lambda: (r := self.run.engine.infos({key}, None)[0])["state"] in ("uploading", "stalledUP")
              and r["completion_on"], 10, what="seeding, with its completion time")

    def vpn_down(self) -> None:
        self.run.link_down()
        until(lambda: not self.run.engine.kill.up, 10, what="the kill switch down")

    def on_disk(self, key: str, sub: str = "") -> bool | None:
        folder = self.run.downloads / sub / "Contract.Pack"
        try:
            return folder.is_dir() and any(p.stat().st_size for p in folder.iterdir())
        except FileNotFoundError:  # (desk review: libtorrent removing them as we look)
            return False

    def path(self, sub: str = "") -> str:
        return str(self.run.downloads / sub)

    def close(self) -> None:
        self.stack.close()


class Double(Backend):
    name, token = "double", "engine-test-token"

    def __init__(self, tmp: Path, fake: Any = None) -> None:
        self.fake = fake or OpeningDouble()
        self._now = 1_000.0
        if hasattr(self.fake, "clock"):
            self.fake.clock = lambda: self._now
        self.film = _film(tmp)
        if hasattr(self.fake, "seed"):
            self.fake.seed(self.film.torrent)

    def advance_clock(self, seconds: float) -> bool:
        self._now += seconds
        return True

    def client(self, token: str | None = None) -> DeadlineEngine:
        return DeadlineEngine(token or self.token, transport=httpx.MockTransport(self.fake.handler))

    def finish(self, key: str) -> None:
        if hasattr(self.fake, "advance"):
            self.fake.advance(key, 1.0)
        else:
            self.fake.row(key, state="stalledUP", progress=1.0)

    def vpn_down(self) -> None:
        self.fake.vpn = "down"

    def on_disk(self, key: str, sub: str = "") -> bool | None:
        kept = getattr(self.fake, "on_disk", None)
        return None if kept is None else key in kept  # None: this double can't say


class RouterFake(Double):
    name = "router-fake"

    def __init__(self, tmp: Path) -> None:
        from tests.test_engine_router import FakeOpening

        super().__init__(tmp, FakeOpening())


def _film(tmp: Path) -> engine_swarm.Made:
    """The same two-file torrent as the real backend's, made without libtorrent (a double needs none)."""
    import hashlib

    from opening_engine.handover import info_hash

    root = tmp / "made"
    sizes = [MiB, MiB // 2]
    data = b"".join(hashlib.sha256(b"%d" % i).digest() * (s // 32) for i, s in enumerate(sizes))
    piece = 32 * KiB
    pieces = b"".join(hashlib.sha1(data[i:i + piece], usedforsecurity=False).digest()
                      for i in range(0, len(data), piece))
    files = b"".join(b"d6:lengthi%de4:pathl%d:%see" % (s, len(f"part{i:02d}.mkv"), f"part{i:02d}.mkv".encode())
                     for i, s in enumerate(sizes))
    info = (b"d5:filesl" + files + b"e4:name13:Contract.Pack12:piece lengthi%de6:pieces%d:" % (piece, len(pieces))
            + pieces + b"e")
    torrent = b"d4:info" + info + b"e"
    return engine_swarm.Made(torrent, info_hash(info), "Contract.Pack", [root], piece, len(pieces) // 20)


@pytest.fixture(params=["engine", "double", "router-fake"])
def backend(request, tmp_path):
    if request.param == "engine":
        if not engine_swarm.HAVE_LIBTORRENT:
            pytest.skip("libtorrent isn't installed (CI installs it: scripts/ci/engine-libtorrent.sh)")
        b: Backend = Real(tmp_path)
    elif request.param == "double":
        b = Double(tmp_path)
    else:
        b = RouterFake(tmp_path)
        drift = DRIFTS.get(request.node.originalname)
        if drift:
            request.node.add_marker(pytest.mark.xfail(strict=True, reason=f"FakeOpening drifts: {drift}"))
    yield b
    b.close()


def run(backend: Backend, check: Callable[[DeadlineEngine], Awaitable[Any]], token: str | None = None) -> Any:
    async def main() -> Any:
        client = backend.client(token)
        try:
            return await check(client)
        finally:
            await client.aclose()

    return asyncio.run(main())


async def _row(client: DeadlineEngine, key: str) -> dict[str, Any] | None:
    client._read_cache.clear()  # past the shared reads' second
    return next((r for r in await client.torrents() if r["hash"] == key), None)


async def _add(client: DeadlineEngine, backend: Backend, magnet: str | None = None) -> str:
    await client.add_magnet(magnet or backend.film.magnet(), save_path=SAVE if backend.name != "engine" else "",
                            category="clearstream", top=True)
    return (magnet or backend.film.magnet()).split("btih:", 1)[1][:40].lower()


# --- the checks ---


def test_health_answers_v1_and_the_vpns_state(backend):
    health = run(backend, lambda c: c.health())
    assert set(health) >= HEALTH_KEYS and health["api"] == 1 and health["vpn"] == "up"


def test_a_wrong_token_is_refused(backend):
    with pytest.raises(QbitAuthError):
        run(backend, lambda c: c.torrents(), token="not-the-token-" + "y" * 20)


def test_a_play_magnet_is_listed_in_qbittorrents_row_shape(backend):
    async def check(c: DeadlineEngine) -> dict[str, Any] | None:
        key = await _add(c, backend)
        return await _row(c, key)

    row = run(backend, check)
    assert row is not None and set(row) >= ROW_KEYS
    assert row["engine"] == "opening" and row["state"] in STATES and row["category"] == "clearstream"


def test_before_its_metadata_a_magnet_reads_empty_and_focus_waits(backend):
    async def check(c: DeadlineEngine) -> tuple[Any, ...]:
        key = await _add(c, backend, f"magnet:?xt=urn:btih:{DEAD}&dn=nobody")
        row = await _row(c, key)
        files, props, pieces = await c.files(key), await c.properties(key), await c.piece_states(key)
        with pytest.raises(QbitRequestError, match="409"):
            await c.focus(key, file=0, index=[], need=8 * MiB, position=0)
        return row, files, props, pieces

    row, files, props, pieces = run(backend, check)
    assert row["state"] == "metaDL" and files == [] and pieces == [] and not props.get("piece_size")


def test_after_its_metadata_files_properties_and_the_piece_map_agree(backend):
    film = backend.film

    async def check(c: DeadlineEngine) -> tuple[Any, ...]:
        key = await _add(c, backend)
        backend.metadata(key)
        return await c.files(key), await c.properties(key), await c.piece_states(key)

    files, props, pieces = run(backend, check)
    assert [f["name"] for f in files] == ["Contract.Pack/part00.mkv", "Contract.Pack/part01.mkv"]
    assert all(set(f) >= FILE_KEYS and f["priority"] in (0, 1, 6, 7) for f in files)
    assert [f["piece_range"] for f in files] == [[0, 31], [32, 47]]
    assert props["piece_size"] == film.piece_length and props["pieces_num"] == film.num_pieces
    assert len(pieces) == film.num_pieces and set(pieces) <= {0, 1, 2}


def test_focus_takes_the_window_and_a_hash_the_engine_does_not_hold_is_not_found(backend):
    async def check(c: DeadlineEngine) -> None:
        key = await _add(c, backend)
        backend.metadata(key)
        await c.focus(key, file=1, index=[(0, 64 * KiB)], need=256 * KiB, position=0, bitrate=512 * KiB)
        with pytest.raises(QbitRequestError, match="not found"):
            await c.focus("ab" * 20, file=0, index=[], need=MiB, position=0)
        with pytest.raises(QbitRequestError, match="400"):
            await c.focus(key, file=7, index=[], need=MiB, position=0)  # no such file

    run(backend, check)


def test_stop_start_and_delete_skip_a_hash_the_engine_does_not_hold(backend):
    async def check(c: DeadlineEngine) -> None:
        gone = "cd" * 20
        await c.pause([gone])
        await c.resume([gone])
        await c.delete([gone], delete_files=False)
        await c.top_priority([gone])
        await c.toggle_first_last_piece_prio([gone])

    run(backend, check)


def test_stop_and_start_show_in_the_row(backend):
    async def check(c: DeadlineEngine) -> tuple[str, str]:
        key = await _add(c, backend)
        backend.metadata(key)
        await c.pause([key])
        stopped = (await _row(c, key))["state"]
        await c.resume([key])
        return stopped, (await _row(c, key))["state"]

    stopped, started = run(backend, check)
    assert stopped.startswith("stopped") and not started.startswith("stopped")


def test_file_priorities_round_trip_in_qbittorrents_numbers(backend):
    async def check(c: DeadlineEngine) -> list[int]:
        key = await _add(c, backend)
        backend.metadata(key)
        await c.set_file_priority(key, [0], 0)  # a pack cut down to its second file
        await c.set_file_priority(key, [1], 7)
        c._read_cache.clear()
        return [f["priority"] for f in await c.files(key)]

    assert run(backend, check) == [0, 7]


def test_a_deleted_torrent_leaves_the_list(backend):
    async def check(c: DeadlineEngine) -> Any:
        key = await _add(c, backend)
        await c.delete([key], delete_files=True)
        return await _row(c, key)

    assert run(backend, check) is None


def test_with_the_vpn_down_health_says_so_and_play_adds_are_refused(backend):
    backend.vpn_down()

    async def check(c: DeadlineEngine) -> dict[str, Any]:
        health = await c.health()  # answered, not an error: the router's health line reads "down" from it
        with pytest.raises(QbitRequestError, match="503"):
            await _add(c, backend)
        return health

    assert run(backend, check)["vpn"] == "down"


def test_a_finished_download_reads_complete_and_seeding(backend):
    async def check(c: DeadlineEngine) -> tuple[dict[str, Any], list[int]]:
        key = await _add(c, backend)
        backend.metadata(key)
        backend.finish(key)
        return await _row(c, key), await c.piece_states(key)

    row, pieces = run(backend, check)
    assert row["progress"] == 1.0 and row["state"] in ("uploading", "stalledUP") and row["amount_left"] == 0
    assert row["completion_on"] > 0 and set(pieces) == {2}


def test_a_torrent_file_add_has_its_files_at_once(backend):
    async def check(c: DeadlineEngine) -> list[dict[str, Any]]:
        await c.add_torrent_file("pack.torrent", backend.film.torrent, save_path=SAVE if backend.name != "engine"
                                 else "", category="clearstream", top=True)
        return await c.files(backend.film.key)

    assert [f["index"] for f in run(backend, check)] == [0, 1]


def test_health_says_each_file_keeps_its_own_window(backend):
    """Round 2: ``"focus": "file"``, additive in v1. The adapter sends every file's window only when it reads it."""
    assert run(backend, lambda c: c.health()).get("focus") == "file"


def test_focus_on_two_files_keeps_both_windows(backend):
    """Round 2 (two members on two episodes of one pack): a focus on file 1 no longer clears file 0's deadlines. The
    row's ``deadlines`` is the engine's merged plan of both files' windows over the piece map at that moment."""
    from opening_engine import plan

    film = backend.film

    async def check(c: DeadlineEngine) -> tuple[int, int, int]:
        key = await _add(c, backend)
        backend.metadata(key)
        await c.pause([key])  # the piece map holds still while the two focus calls land
        for file, size in ((0, MiB), (1, MiB // 2)):
            await c.focus(key, file=file, index=[(0, 1)], need=size, position=0, bitrate=256 * KiB)
        have = [s == 2 for s in await c.piece_states(key)]
        spans = {0: plan.Span(0, MiB, film.piece_length, film.num_pieces),
                 1: plan.Span(MiB, MiB // 2, film.piece_length, film.num_pieces)}
        windows = {f: plan.Focus(file=f, index=[(0, 1)], need=spans[f].size, bitrate=256 * KiB) for f in (0, 1)}
        both = len(plan.merged(windows, spans, have, 0.0))
        alone = len(plan.merged({1: windows[1]}, spans, have, 0.0))
        return (await _row(c, key))["deadlines"], both, alone

    deadlines, both, alone = run(backend, check)
    assert both > alone, "the pack downloaded before the check could pause it"
    assert deadlines == both


def test_a_delete_without_files_leaves_them_on_disk(backend):
    """Round 2 (the adapter's fall-back drops the engine's copy of a hash qBittorrent took, deleteFiles=false)."""
    async def check(c: DeadlineEngine) -> tuple[bool | None, Any]:
        key = await _add(c, backend)
        backend.metadata(key)
        backend.finish(key)
        await c.delete([key], delete_files=False)
        return backend.on_disk(key), await _row(c, key)

    kept, row = run(backend, check)
    assert row is None and kept is True


def test_a_delete_with_files_takes_what_the_engine_wrote(backend):
    """Round 3 (the adapter's ``_discard``: a press both engines refused): a delete with files leaves nothing of what
    the engine wrote for it, and the torrent leaves the list."""
    async def check(c: DeadlineEngine) -> tuple[bool | None, Any]:
        key = await _add(c, backend)
        backend.metadata(key)
        backend.finish(key)
        await c.delete([key], delete_files=True)
        if backend.on_disk(key) is not None:  # libtorrent removes the files a moment after the delete answers
            until(lambda: backend.on_disk(key) is False, 30, what="the files gone")
        return backend.on_disk(key), await _row(c, key)

    kept, row = run(backend, check)
    assert row is None and kept is False


# --- day 28: warms (opening_engine/lease.py; the greedy layer's openings before the press) ---

WARM_BYTES = 64 * KiB  # the film's first two 32 KiB pieces; with the tail guess, 4 of its 48 pieces
POLL = 0.1  # s between the looks of a deadline poll (``_until_async``)


async def _until_async(check: Callable[[], Awaitable[Any]], seconds: float = 30.0) -> Any:
    """``until`` for a check that awaits the engine: polls with a deadline, returns the last value."""
    deadline = time.monotonic() + seconds
    value = await check()
    while not value and time.monotonic() < deadline:
        await asyncio.sleep(POLL)
        value = await check()
    return value


async def _warm(c: DeadlineEngine, backend: Backend, lease: float = 60) -> str:
    await c.add_warm(backend.film.magnet(), save_path=backend.path(".cs-warm/0"), category="clearstream", lease=lease,
                     warm_bytes=WARM_BYTES, trackers=False)  # (as ``_add``: the swarm's own tracker, not the public ones)
    return backend.film.key


async def _gone(c: DeadlineEngine, key: str) -> bool:
    c._read_cache.clear()
    try:
        await c.properties(key)
    except QbitRequestError:
        return True
    return False


def test_health_says_the_engine_takes_warms(backend):
    assert run(backend, lambda c: c.health()).get("warm") == 1


def test_a_warm_is_in_no_list_and_fetches_only_its_opening(backend):
    """A warm answers for itself (its own hash's reads, a renewal) and is in no list: not in ``torrents/info`` with or
    without its hash, not in health's count. It fetches its largest file's first warm_bytes and that file's tail
    guess, and nothing else (every other piece stays missing)."""
    async def check(c: DeadlineEngine) -> tuple[Any, ...]:
        key = await _warm(c, backend)
        c._read_cache.clear()
        listed = [r["hash"] for r in await c.torrents()]
        asked = await c._read_json("/api/v2/torrents/info", {"hashes": key})
        held = await c.renew_warms([key, "ab" * 20], 60)
        pieces: list[int] = []
        if backend.name == "engine":
            backend.metadata(key)
            want = {0, 1, 30, 31}  # file 0 (1 MiB, 32 pieces): its first 64 KiB and its last 2 pieces
            pieces = await _until_async(lambda: _pieces(c, key, want))
            await asyncio.sleep(2.0)  # at 512 KiB/s the whole 1.5 MiB would be in by now: is anything else?
            pieces = await c.piece_states(key)
        return listed, asked, held, (await c.health())["torrents"], pieces

    listed, asked, held, counted, pieces = run(backend, check)
    assert listed == [] and asked == [] and counted == 0, "in no list"
    assert held == {backend.film.key}, "but it answers for itself"
    if pieces:
        assert {i for i, s in enumerate(pieces) if s == 2} == {0, 1, 30, 31}, pieces


async def _pieces(c: DeadlineEngine, key: str, want: set[int]) -> list[int] | None:
    pieces = await c.piece_states(key)
    return pieces if pieces and all(pieces[i] == 2 for i in want) else None


def test_a_warm_s_lease_ends_it_with_its_files(backend):
    async def check(c: DeadlineEngine) -> tuple[bool, bool | None]:
        key = await _warm(c, backend, lease=5)
        if backend.name == "engine":
            backend.metadata(key)  # (its files are on disk once a piece is in: the check below has files to see)
            await _until_async(lambda: _pieces(c, key, {0}), 4.0)
        if backend.advance_clock(6.0):
            # In-process doubles/fakes have no background timer: once the virtual clock passes the lease, one read
            # proves expiry (or immediate xfail for FakeOpening, instead of polling 20 s against a static mock).
            gone = await _gone(c, key)
        else:
            gone = await _until_async(lambda: _gone(c, key), 20.0)
        if gone and backend.on_disk(key, ".cs-warm/0") is not None:  # libtorrent removes the files a moment after
            until(lambda: backend.on_disk(key, ".cs-warm/0") is False, 30, what="the warm's files gone")
        return gone, backend.on_disk(key, ".cs-warm/0")

    gone, kept = run(backend, check)
    assert gone and kept is not True, "removed with its files once its lease ran out"


def test_an_adopted_warm_is_an_ordinary_listed_copy_in_the_save_path(backend):
    async def check(c: DeadlineEngine) -> tuple[Any, ...]:
        key = await _warm(c, backend)
        if backend.name == "engine":
            backend.metadata(key)
        await c.adopt_warm(key, backend.path())

        async def moved() -> dict[str, Any] | None:
            row = await _row(c, key)
            return row if row and row["save_path"].rstrip("/") == backend.path().rstrip("/") else None

        row = await _until_async(moved)
        return row, await c.renew_warms([key], 60), (await c.health())["torrents"]

    row, held, counted = run(backend, check)
    assert row is not None and row["category"] == "clearstream", "listed, in the save path"
    assert held == set() and counted == 1, "a warm no more"
    if backend.name == "engine":
        backend.finish(backend.film.key)  # every piece wanted again: it completes


def test_a_pick_warm_wants_nothing_until_the_app_names_its_file_then_only_that_file(backend):
    """Round 5 (the desk's MINOR: no contract check of ``warm_file``): health names ``"warm_file": "pick"``; a pick
    warm (a season pack's episode) asks for no piece before the app's focus names its file, then for that file's
    opening and tail only; adopted, only that file is wanted. The double is held to the same, piece for piece."""
    async def check(c: DeadlineEngine) -> tuple[Any, ...]:
        health = await c.health()
        await c.add_warm(backend.film.magnet(), save_path=backend.path(".cs-warm/0"), category="clearstream",
                         lease=60, warm_bytes=WARM_BYTES, trackers=False, pick=True)
        key = backend.film.key
        before: set[int] = set()
        after: set[int] = set()
        if backend.name == "engine":
            backend.metadata(key)
            await asyncio.sleep(1.0)  # at 512 KiB/s, a warm that asked would have pieces by now
            before = {i for i, s in enumerate(await c.piece_states(key)) if s == 2}
        elif hasattr(backend.fake, "wanted"):
            before = backend.fake.wanted(key)
        await c.focus(key, file=1, index=[], need=WARM_BYTES, position=0)
        if backend.name == "engine":
            pieces = await _until_async(lambda: _pieces(c, key, {32, 33, 46, 47}))
            after = {i for i, s in enumerate(pieces or []) if s == 2}
        elif hasattr(backend.fake, "wanted"):
            after = backend.fake.wanted(key)
        await c.adopt_warm(key, backend.path())
        c._read_cache.clear()
        wanted = {f["index"] for f in await c.files(key) if f["priority"]}
        return health.get("warm_file"), before, after, wanted

    named, before, after, wanted = run(backend, check)
    assert named == "pick"
    assert before == set(), "nothing asked for before its file is named"
    assert after == {32, 33, 46, 47}, f"file 1's opening and tail only (pieces 32-47): {sorted(after)}"
    assert wanted == {1}, "adopted: only that file wanted"


def test_no_add_takes_a_warm_s_copy_and_any_delete_takes_its_files(backend):
    """An add of a warm's copy is refused (a 400: the router sends that add to qBittorrent), so no press ever gets
    another member's warmed data; a delete without files still takes a warm's (they are nobody's)."""
    async def check(c: DeadlineEngine) -> tuple[bool, bool | None, Any]:
        key = await _warm(c, backend)
        if backend.name == "engine":
            backend.metadata(key)
            await _until_async(lambda: _pieces(c, key, {0}))
        try:
            await _add(c, backend)
            refused = False
        except QbitRequestError:
            refused = True
        await c.delete([key], delete_files=False)
        if backend.on_disk(key, ".cs-warm/0") is not None:
            until(lambda: backend.on_disk(key, ".cs-warm/0") is False, 30, what="the warm's files gone")
        return refused, backend.on_disk(key, ".cs-warm/0"), await _row(c, key)

    refused, kept, row = run(backend, check)
    assert refused and kept is not True and row is None


def test_an_engine_without_per_file_focus_omits_the_field_and_keeps_one_window(tmp_path):
    """For the adapter's fallback (an engine from before round 2): the v1 double, ``focus_mode=None``, answers health
    without ``"focus"``, and a focus naming another file replaces the window, as that engine did."""
    double = Double(tmp_path, OpeningDouble(focus_mode=None))

    async def check(c: DeadlineEngine) -> tuple[dict[str, Any], int, int]:
        key = await _add(c, double)
        await c.focus(key, file=0, index=[(0, 1)], need=MiB, position=0)
        one = (await _row(c, key))["deadlines"]
        await c.focus(key, file=1, index=[(0, 1)], need=MiB // 2, position=0)
        return await c.health(), one, (await _row(c, key))["deadlines"]

    health, first, second = run(double, check)
    assert "focus" not in health and health["api"] == 1
    assert (first, second) == (32, 16)  # file 1's window replaced file 0's (16 pieces of 32 KiB)


def test_every_adapter_call_is_in_this_contract():
    """A call the adapter gains must be added above (and to the double), or this fails."""
    import inspect

    from app.engine import TorrentEngine

    checked = {"torrents", "files", "properties", "piece_states", "add_magnet", "add_torrent_file", "pause", "resume",
               "delete", "top_priority", "set_file_priority", "toggle_first_last_piece_prio", "focus"}
    # The router asks qBittorrent alone for these: transfer_info (EngineRouter.transfer_info), and the adapter team's
    # force start and its tag (day 27: no-ops in DeadlineEngine, the engine has no queue).
    not_on_the_engine = {"transfer_info", "force_start", "add_tags", "remove_tags"}
    names = {n for n, _ in inspect.getmembers(TorrentEngine, inspect.isfunction) if not n.startswith("_")}
    assert checked <= names and names - checked <= not_on_the_engine, sorted(names - checked - not_on_the_engine)
    assert {"health", "add_warm", "renew_warms", "adopt_warm"} <= {n for n in vars(DeadlineEngine) if not n.startswith("_")}


def test_qbit_errors_are_the_adapters_own(backend):
    """Whatever an engine answers, the adapter raises only its QbitError family (the router relies on it)."""
    async def check(c: DeadlineEngine) -> None:
        with pytest.raises(QbitError):
            await c.files("ab" * 20)

    run(backend, check)
