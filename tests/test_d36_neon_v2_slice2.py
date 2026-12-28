"""Riptide Neon v2 Slice 2: Warmup & pack-episode parity tests.

Covers all 3 Slice 2 fixes:
1. Pack warm focus on its episode, 0 neighbor leaks (app/greedy.py). The audit of 2026-12-09 (item 2) put it back to
   index=[]: index=None's tail guess went before the head (tests/test_riptide_neon_audit.py).
2. Capped-warm in-place adopt without _fresh() peer drop + warm speed carry-over + fallback
   (opening_engine/engine.py).
3. Learned info_hash -> piece_length bounded LRU cache (app/releases.py + app/watch.py) and
   giant-piece (>= 16 MiB, head_bytes == 0) early race wake (app/race.py).

Timing-lint clean: no sub-1s sleeps, no sub-1s timeouts, no float wall-clock assertions.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import race, releases, watch
from app.main import build_state, create_app
from opening_engine import lease
from tests import engine_swarm
from tests.engine_double import TOKEN, OpeningDouble
from tests.engine_swarm import KiB, MiB, needs_libtorrent, until
from tests.test_d27_greedy import fake_qbit  # noqa: F401
from tests.test_d28_greedy_engine import _layer
from tests.test_d28_greedy_round4 import PACK, _offer, _pack_release, _torrent
from tests.test_riptide_neon_s2_s4 import GIB, _copy, _recommended

# ------------------------------------------------------------------ 1. Pack warm tail deadlines


def test_pack_warm_focus_passes_index_empty_for_pick_and_adopt(
    settings, upstream, fake_qbit,  # noqa: F811
) -> None:
    """_pick_file() and _adopt_engine() pass index=[] (audit item 2: the head first, no 2-piece tail guess before
    it), while keeping only that episode wanted."""
    opening = OpeningDouble()
    on = settings.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN),
                                     "greedy": True, "local_index_url": "http://local.test/api"})
    state = build_state(on, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                        http_transport=httpx.MockTransport(upstream.handler),
                        engine_transport=httpx.MockTransport(opening.handler))
    with TestClient(create_app(state=state, start_background=False)) as client:
        layer = _layer(client)
        torrent, digest = _torrent("Show.S01.1080p.WEB-DL.x264-GRP", PACK)
        opening.seed(torrent)
        release = _pack_release(digest)
        _offer(client, release)
        client.portal.call(layer.pick_pending)
        focus_body = opening.focused[digest]
        assert focus_body["index"] == [], f"pack warm must pass index=[] (head first), got {focus_body}"
        e04 = watch.episode_file(opening.files[digest], 1, 4)
        assert e04 is not None and focus_body["file"] == e04["index"]

        # Unnamed pack warm adopted directly before pick_pending also passes index=[].
        opening._remove(digest, files=True)
        layer._warms.clear()
        opening.focused.clear()
        _offer(client, release)
        warm = layer._warms["admin"]
        assert warm.file is None
        assert client.portal.call(layer._adopt_engine, warm) is True
        adopt_focus = opening.focused[digest]
        assert adopt_focus["index"] == [], f"adopt focus must pass index=[], got {adopt_focus}"
        assert adopt_focus["file"] == e04["index"]
        wanted = {f["index"] for f in opening.files[digest] if f["priority"]}
        assert wanted == {e04["index"]}, f"only E04 wanted, never neighbor episodes: {wanted}"


@needs_libtorrent
def test_pack_warm_fetches_its_head_with_deadlines_and_zero_neighbor_leaks(tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """Real libtorrent loopback proof: a season-pack pick warm focused with index=[] (greedy._pick_file, audit item 2)
    assigns deadlines to the selected episode's head only (no tail guess ahead of it), downloads it cleanly, and
    leaks 0 pieces into neighbor episodes both during warm dwell and after adopt_warm."""
    piece = 64 * KiB
    ep_size = 1 * MiB  # 16 pieces per episode: ep0=0..15, ep1=16..31, ep2=32..47
    with engine_swarm.swarm(tmp_path, [ep_size, ep_size, ep_size], rate=4 * MiB,
                            name="PackTail.S01", piece=piece) as (run, made, _seeder, _tracker):
        warm_dir = run.downloads / ".cs-warm" / "0"
        warm_dir.mkdir(parents=True, exist_ok=True)
        key = run.engine.add(
            torrent=None, magnet=made.magnet(), save_path=str(warm_dir), category="c", play=False,
            warming=lease.Warm(until=time.monotonic() + 120.0, bytes=256 * KiB, pick=True),
        )
        until(lambda: run.engine.files(key), 30, what="pack metadata")
        entry = run.engine.entries[key]
        # Every piece the engine ever gives a deadline, from the focus on. A snapshot of deadlines.set right after
        # focus() raced the swarm: at 4 MiB/s a 64 KiB head piece lands in ~16 ms, and the next tick drops a piece
        # it has from the set (bugfinder #112), so "piece 16 has no deadline" meant it had already been met.
        # before_head: the same, but only while the head (16..19) is still missing. Once the head is in, the warm
        # leaves its opening and the lookahead may rightly give 30/31 deadlines, so the tail check stops there.
        # had_first: head pieces already in at the first diff call (focus() to its refresh is ~1 ms), covered too.
        expected_pcs = {16, 17, 18, 19}
        given: set[int] = set()
        before_head: set[int] = set()
        had_first: set[int] = set()
        calls = [0]
        diff = entry.deadlines.diff

        def recording(wanted: dict[int, float], have: Any, now: float) -> Any:
            if not calls[0]:
                had_first.update(p for p in expected_pcs if p < len(have) and have[p])
            calls[0] += 1
            head_missing = not all(p < len(have) and have[p] for p in expected_pcs)
            sets, resets = diff(wanted, have, now)
            given.update(p for p, _ in sets)
            if head_missing:
                before_head.update(p for p, _ in sets)
            return sets, resets

        monkeypatch.setattr(entry.deadlines, "diff", recording)
        # Focus episode 1 (pieces 16..31) with index=[] (matching greedy._pick_file).
        run.engine.focus(key, {"file": 1, "index": [], "need": 256 * KiB, "position": 0})
        # focus() refreshes before it returns: head pieces 16..19 have had their deadlines from then on.
        assert expected_pcs <= given | had_first, f"head pieces must receive deadlines during pack warm: {sorted(given)}"
        until(lambda: (p := run.engine.piece_states(key)) and all(p[i] == 2 for i in expected_pcs),
              30, what="ep1 head pieces warmed")
        # Before the head was in, the tail guess (30, 31) got no deadline; through the whole warm, no neighbor any.
        assert not {30, 31} & before_head, f"no tail guess before the head: {sorted(before_head)}"
        assert given <= set(range(16, 32)), f"neighbor episode pieces leaked into deadlines: {sorted(given)}"
        states = run.engine.piece_states(key)
        assert not any(states[i] == 2 for i in range(0, 16)), "episode 0 untouched during warm"
        assert not any(states[i] == 2 for i in range(32, 48)), "episode 2 untouched during warm"

        # Adopt warm: only episode 1 stays wanted and finishes whole with 0 neighbor leaks.
        res = run.engine.adopt_warm(key, str(run.downloads))
        assert res["ok"] is True
        assert list(run.engine.entries[key].handle.get_file_priorities()) == [0, 4, 0]
        until(lambda: all(s == 2 for s in run.engine.piece_states(key)[16:32]), 30, what="ep1 completes whole")
        final_states = run.engine.piece_states(key)
        assert not any(final_states[i] == 2 for i in range(0, 16)), "episode 0 untouched after adopt"
        assert not any(final_states[i] == 2 for i in range(32, 48)), "episode 2 untouched after adopt"


# ------------------------------------------------------------------ 2. Capped-warm in-place adopt + speed carry-over


@needs_libtorrent
def test_capped_warm_with_live_peers_adopts_in_place_without_fresh_swap_and_preserves_speed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real libtorrent loopback proof: when a warm hits its opening cap (is_finished=True) while
    peers remain connected (close_redundant_connections=False), adopt_warm() lifts priorities
    in-place without calling _fresh() or dropping peers, preserves a non-zero warm dlspeed across
    the capped pause, and downloads the remaining pieces cleanly."""
    piece = 32 * KiB
    size = 1536 * KiB  # 48 pieces
    with engine_swarm.swarm(tmp_path, [size], rate=2 * MiB, name="KeepPeers.2026.mp4", piece=piece) as (
            run, made, seeder, _tracker):
        # Simulate real swarm peers/leechers that do not disconnect partial-seed warms.
        seeder.ses.apply_settings({"close_redundant_connections": False})
        warm_dir = run.downloads / ".cs-warm" / "0"
        warm_dir.mkdir(parents=True, exist_ok=True)
        key = run.engine.add(
            torrent=None, magnet=made.magnet(), save_path=str(warm_dir), category="c", play=False,
            warming=lease.Warm(until=time.monotonic() + 120.0, bytes=128 * KiB),
        )
        opening_pcs = (0, 1, 2, 3, 46, 47)
        until(lambda: (p := run.engine.piece_states(key)) and all(p[i] == 2 for i in opening_pcs),
              30, what="warm opening + tail complete")
        until(lambda: run.engine.entries[key].handle.status().is_finished, 10, what="warm hits cap")
        entry = run.engine.entries[key]
        assert entry.warm_rate > 0, "engine preserved non-zero warm rate across capped pause"
        # Wait for libtorrent's live download_rate to decay below warm_rate while capped (simulating dwell after cap).
        until(lambda: entry.handle.status().download_rate < entry.warm_rate, 15,
              what="capped warm download_rate decays below warm_rate")
        assert entry.handle.status().num_peers > 0, "live peer stayed connected while capped"
        old_handle = entry.handle
        saved_warm_rate = entry.warm_rate
        fresh_calls: list[str] = []
        orig_fresh = run.engine._fresh

        def spy_fresh(k: str, *args: Any, **kwargs: Any) -> None:
            fresh_calls.append(k)
            orig_fresh(k, *args, **kwargs)

        monkeypatch.setattr(run.engine, "_fresh", spy_fresh)
        answer = run.engine.adopt_warm(key, str(run.downloads))
        assert answer["ok"] is True
        assert entry.fresh == "", "in-place adopt skips _fresh() when live peers are connected"
        assert entry.handle is old_handle, "handle was not swapped"
        info_now = run.engine.info(key, entry)
        assert info_now["dlspeed"] >= saved_warm_rate, (
            f"capped warm must preserve warm_rate ({saved_warm_rate}) across adopt: {info_now}"
        )
        assert info_now["piece_size"] == piece, f"engine.info() must expose real piece_size: {info_now}"
        until(lambda: (p := run.engine.piece_states(key)) and all(s == 2 for s in p),
              30, what="rest of film downloads on existing live peers")
        assert fresh_calls == [], f"_fresh() must not have been called when live peers resumed cleanly: {fresh_calls}"
        assert entry.handle is old_handle


@needs_libtorrent
def test_capped_warm_speed_grace_decays_on_stall_and_falls_back_when_no_progress(tmp_path: Path) -> None:
    """Guard: warm speed grace never hides a real stall. If peers drop (num_peers == 0) or the
    grace expires without transfer, info() reports real dlspeed=0; and if an in-place adopt fails
    to transfer within WARM_RESUME_GRACE, _tick() triggers the _fresh() fallback even if libtorrent's
    download_rate EWMA still has a non-zero tail."""
    piece = 32 * KiB
    size = 1536 * KiB
    with engine_swarm.swarm(tmp_path, [size], rate=256 * KiB, name="StallCheck.2026.mp4", piece=piece) as (
            run, made, seeder, _tracker):
        seeder.ses.apply_settings({"close_redundant_connections": False})
        warm_dir = run.downloads / ".cs-warm" / "0"
        warm_dir.mkdir(parents=True, exist_ok=True)
        key = run.engine.add(
            torrent=None, magnet=made.magnet(), save_path=str(warm_dir), category="c", play=False,
            warming=lease.Warm(until=time.monotonic() + 120.0, bytes=128 * KiB),
        )
        until(lambda: run.engine.entries[key].handle.status().is_finished, 30, what="warm capped")
        entry = run.engine.entries[key]
        engine_swarm.quiet_tick(run.engine)
        assert entry.handle.status().num_peers > 0
        run.engine.adopt_warm(key, str(run.downloads))
        assert entry.fresh == "", "in-place adopt did not schedule _fresh()"
        # Pause seeder and wait for peer disconnect so 0 new bytes can arrive during _tick().
        seeder.ses.pause()
        until(lambda: entry.handle.status().num_peers == 0, 10, what="seeder disconnected")
        # Simulate grace expiry -> info() must stop reporting carried warm_speed_grace and clear it.
        entry.warm_speed_until = time.monotonic() - 1.0
        entry.warm_speed_grace = 4 * MiB
        info_expired = run.engine.info(key, entry)
        assert info_expired["dlspeed"] == entry.handle.status().download_rate
        assert entry.warm_speed_grace == 0 and entry.warm_speed_until == 0.0
        # Simulate resume check expiry with no new bytes -> _tick() must arm fallback _fresh().
        entry.warm_speed_grace = 4 * MiB
        entry.warm_speed_until = time.monotonic() + 10.0
        entry.warm_resume_check = time.monotonic() - 1.0
        st_now = entry.handle.status()
        entry.warm_resume_done = st_now.total_wanted_done
        entry.warm_resume_payload = int(st_now.total_payload_download)
        entry.warm_resume_path = str(Path(run.downloads).resolve())
        run.engine._tick()
        st_after = entry.handle.status()
        assert entry.fresh == str(Path(run.downloads).resolve()), (
            f"stalled in-place adopt must fall back to _fresh(): fresh={entry.fresh!r} "
            f"done={st_after.total_wanted_done}/{st_after.total_wanted} "
            f"payload={st_after.total_payload_download}->{entry.warm_resume_payload} peers={st_after.num_peers}"
        )
        assert entry.warm_speed_grace == 0, "fallback clears carried warm speed grace"


@needs_libtorrent
def test_info_warm_speed_grace_requires_live_peers_and_decays_to_zero() -> None:
    """Deterministic unit proof on Engine.info(): warm_speed_grace lifts dlspeed=0 only while
    num_peers > 0 and warm_speed_until has not expired; with 0 peers or expired grace, info()
    honestly reports dlspeed=0 and state='stalledDL'."""
    import libtorrent as lt

    from opening_engine.engine import Engine, Entry

    class FakeErrc:
        def value(self) -> int:
            return 0

    class FakeHandle:
        def __init__(self, *, download_rate: int, num_peers: int) -> None:
            self._download_rate = download_rate
            self._num_peers = num_peers

        def status(self) -> Any:
            return SimpleNamespace(
                has_metadata=False,
                flags=0,
                total_wanted=100 * MiB,
                total_wanted_done=10 * MiB,
                download_rate=self._download_rate,
                upload_rate=0,
                total=100 * MiB,
                num_seeds=self._num_peers,
                num_peers=self._num_peers,
                save_path="/downloads",
                name="Sample.2026.mkv",
                errc=FakeErrc(),
                state=lt.torrent_status.states.downloading,
            )

        def get_peer_info(self) -> list[Any]:
            return []

    fake_engine = SimpleNamespace(kill=SimpleNamespace(up=True))
    handle = FakeHandle(download_rate=0, num_peers=3)
    entry = Entry(handle=handle, category="c", added_on=1, play=True,
                  warm_speed_grace=5 * MiB, warm_speed_until=time.monotonic() + 10.0)
    # 1. Live peers + unexpired grace: reports carried warm speed (not false 0).
    live = Engine.info(fake_engine, "aa" * 20, entry)  # type: ignore[arg-type]
    assert live["dlspeed"] == 5 * MiB and live["state"] == "downloading"
    # 2. Peers dropped (num_peers == 0): honestly reports dlspeed=0, stalledDL.
    handle._num_peers = 0
    no_peers = Engine.info(fake_engine, "aa" * 20, entry)  # type: ignore[arg-type]
    assert no_peers["dlspeed"] == 0 and no_peers["state"] == "stalledDL"
    # 3. Live peers but grace expired: clears grace and reports real dlspeed=0, stalledDL.
    handle._num_peers = 3
    entry.warm_speed_until = time.monotonic() - 1.0
    expired = Engine.info(fake_engine, "aa" * 20, entry)  # type: ignore[arg-type]
    assert expired["dlspeed"] == 0 and expired["state"] == "stalledDL"
    assert entry.warm_speed_grace == 0 and entry.warm_speed_until == 0.0


# ------------------------------------------------------------------ 3. Learned piece_length cache + giant-piece wake


def test_learned_piece_size_cache_reranks_giant_pack_and_bounds_lru(monkeypatch: pytest.MonkeyPatch) -> None:
    """Learned info_hash -> piece_length cache overrides the size-based estimate so a known 32 MiB
    pack (like a 7.6 GiB pack estimated at 4 MiB) ranks below a 2 MiB pack; bounded LRU never
    grows past PIECE_CACHE_MAX and ignores malformed inputs."""
    releases._piece_sizes.clear()
    h_giant = "a" * 40
    h_compact = "b" * 40
    giant_pack = {
        **_copy("Show.S04.1080p.WEB-DL.x264-GIANT", "1080", 0.76, 30, pack_gb=7.6),
        "magnet_url": f"magnet:?xt=urn:btih:{h_giant}&dn=Show.S04.GIANT",
    }
    compact_pack = {
        **_copy("Show.S04.1080p.WEB-DL.x264-COMPACT", "1080", 0.90, 30, pack_gb=7.6),
        "magnet_url": f"magnet:?xt=urn:btih:{h_compact}&dn=Show.S04.COMPACT",
    }
    # Before learning: both estimate to 4 MiB, so the slightly smaller giant_pack wins.
    assert releases.estimated_piece_bytes(giant_pack) == 4 * MiB
    assert releases.estimated_piece_bytes(compact_pack) == 4 * MiB
    assert _recommended(releases.group([giant_pack, compact_pack], runtime="50 min"))["title"] == giant_pack["title"]

    # After observing real piece sizes from metadata: compact 2 MiB pack beats known 32 MiB pack!
    releases.note_piece_size(h_giant.upper(), 32 * MiB)
    releases.note_piece_size(h_compact, 2 * MiB)
    assert releases.estimated_piece_bytes(giant_pack) == 32 * MiB
    assert releases.estimated_piece_bytes(compact_pack) == 2 * MiB
    assert _recommended(releases.group([giant_pack, compact_pack], runtime="50 min"))["title"] == compact_pack["title"]

    # Invalid hashes / piece sizes are safely ignored.
    releases.note_piece_size("not-a-hash", 32 * MiB)
    releases.note_piece_size("c" * 40, 0)
    releases.note_piece_size("c" * 40, -1024)
    releases.note_piece_size("c" * 40, True)  # type: ignore[arg-type]
    assert releases.learned_piece_bytes("not-a-hash") is None
    assert releases.learned_piece_bytes("c" * 40) is None

    # Strict bounded LRU eviction.
    monkeypatch.setattr(releases, "PIECE_CACHE_MAX", 4)
    releases._piece_sizes.clear()
    for i in range(6):
        releases.note_piece_size(f"{i:040x}", (i + 1) * MiB)
    assert len(releases._piece_sizes) == 4
    assert releases.learned_piece_bytes(f"{0:040x}") is None
    assert releases.learned_piece_bytes(f"{1:040x}") is None
    assert releases.learned_piece_bytes(f"{5:040x}") == 6 * MiB
    releases._piece_sizes.clear()


def test_browsing_warm_does_not_populate_shared_piece_size_cache(
    settings, upstream, fake_qbit,  # noqa: F811
) -> None:
    """Privacy guard (Rule 9): a browsing-only warm must never populate the shared _piece_sizes
    cache before the member actually presses Play and adopts it into a household download."""
    releases._piece_sizes.clear()
    opening = OpeningDouble()
    on = settings.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN),
                                     "greedy": True, "local_index_url": "http://local.test/api"})
    state = build_state(on, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                        http_transport=httpx.MockTransport(upstream.handler),
                        engine_transport=httpx.MockTransport(opening.handler))
    with TestClient(create_app(state=state, start_background=False)) as client:
        layer = _layer(client)
        torrent, digest = _torrent("Private.S01.1080p.WEB-DL.x264-GRP", PACK)
        opening.seed(torrent)
        _offer(client, _pack_release(digest))
        client.portal.call(layer.pick_pending)
        assert releases.learned_piece_bytes(digest) is None, "browsing warm must not leak into shared piece cache"


def test_giant_piece_wakes_race_early_before_lazy_bytes_at(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When metadata reveals a giant piece size with head_bytes == 0 AND a same-or-better quality
    tier partner has strictly smaller pieces, race._slow() wakes partners immediately (instead of
    waiting 8-12 s). Standard 16 MiB 4K movies, lower-tier-only partners (never downgrading healthy
    4K -> 1080p or 1080p -> 720p), normal <= 8 MiB copies, and copies that already have head bytes
    do not trigger early wake."""
    partner_1080_2m = _copy("Show.S04E02.1080p.WEB-DL.x264-FAST", "1080", 1.8, 30)
    partner_720_2m = _copy("Show.S04E02.720p.WEB-DL.x264-FAST", "720", 1.1, 30)
    partner_2160_8m = _copy("Film.2026.2160p.WEB-DL.x265-COMPACT", "2160", 12.0, 30)
    partner_1080_32m = _copy("Show.S04.1080p.WEB-DL.x264-BIG", "1080", 1.0, 30, pack_gb=48.0)

    r = race.Race("alice", "series", "tt5444", "aa" * 20, tier="1080")
    r.chosen = [partner_1080_2m]
    r.pressed_at = 100.0
    now = 101.2  # far before LAZY_BYTES_AT (8.0 s)

    # 32 MiB 1080p pack with 0 head bytes + 2 MiB 1080p partner -> wakes immediately!
    giant_unindexed = race.Copy("aa" * 20, partner=False, piece_size=32 * MiB)
    giant_unindexed.samples.append((now, 2 * MiB))
    assert race._slow(r, giant_unindexed, now) == "giant piece"

    # 16 MiB 1080p pack with indexed stream fraction == 0.0 + 2 MiB 1080p partner -> wakes immediately!
    giant_empty_stream = race.Copy("aa" * 20, partner=False, piece_size=16 * MiB)
    giant_empty_stream.row = {"stream": {"fraction": 0.0, "ready": False}}
    giant_empty_stream.samples.append((now, 16 * MiB))  # e.g. tail piece finished, piece 0 still missing
    assert race._slow(r, giant_empty_stream, now) == "giant piece"

    # 16 MiB 1080p pack with ONLY a 720p partner (lower tier) -> does NOT early-wake / downgrade!
    r_lower_only = race.Race("alice", "series", "tt5444", "aa" * 20, tier="1080")
    r_lower_only.chosen = [partner_720_2m]
    r_lower_only.pressed_at = 100.0
    assert race._slow(r_lower_only, giant_empty_stream, now) is None

    # 32 MiB 1080p pack whose only same-tier partner is ALSO 32 MiB -> does NOT wake!
    r_same_giant = race.Race("alice", "series", "tt5444", "aa" * 20, tier="1080")
    r_same_giant.chosen = [partner_1080_32m]
    r_same_giant.pressed_at = 100.0
    assert race._slow(r_same_giant, giant_unindexed, now) is None

    # Healthy 4K movie (16 MiB pieces) with 1080p or 8 MiB 4K partners -> NEVER early-wakes or downgrades!
    r_4k_1080_partner = race.Race("alice", "movie", "tt2160", "aa" * 20, tier="2160")
    r_4k_1080_partner.chosen = [partner_1080_2m]
    r_4k_1080_partner.pressed_at = 100.0
    movie_4k_16m = race.Copy("aa" * 20, partner=False, piece_size=16 * MiB)
    movie_4k_16m.samples.append((now, 2 * MiB))
    assert race._slow(r_4k_1080_partner, movie_4k_16m, now) is None
    r_4k_smaller_4k = race.Race("alice", "movie", "tt2160", "aa" * 20, tier="2160")
    r_4k_smaller_4k.chosen = [partner_2160_8m]
    r_4k_smaller_4k.pressed_at = 100.0
    assert race._slow(r_4k_smaller_4k, movie_4k_16m, now) is None

    # Healthy 4K remux (32 MiB pieces) with ONLY 1080p partners -> NEVER silently downgrades to 1080p!
    movie_4k_32m = race.Copy("aa" * 20, partner=False, piece_size=32 * MiB)
    movie_4k_32m.samples.append((now, 2 * MiB))
    assert race._slow(r_4k_1080_partner, movie_4k_32m, now) is None
    # Same-tier 4K remux (32 MiB) WITH a smaller 8 MiB 4K partner -> wakes same-tier 4K partner!
    assert race._slow(r_4k_smaller_4k, movie_4k_32m, now) == "giant piece"

    # 32 MiB piece WITH head bytes already landed -> does NOT wake!
    giant_with_head = race.Copy("aa" * 20, partner=False, piece_size=32 * MiB)
    giant_with_head.row = {"stream": {"fraction": 0.04, "ready": False}}
    giant_with_head.samples.append((now, 32 * MiB))
    assert race._slow(r, giant_with_head, now) is None

    # Normal 8 MiB piece at t=1.2 s with 0 bytes -> does NOT early wake!
    normal_8m = race.Copy("aa" * 20, partner=False, piece_size=8 * MiB)
    normal_8m.samples.append((now, 0.0))
    assert race._slow(r, normal_8m, now) is None

    # End-to-end race.observe() wakes immediately when engine row carries piece_size=32 MiB and same-tier partner exists.
    caplog.set_level(logging.INFO, logger="app.race")
    spawned: list[Any] = []

    def record_spawn(coro, **kw):
        coro.close()
        spawned.append(kw)

    monkeypatch.setattr(race, "_spawn", record_spawn)
    h_own = "11" * 20
    state = SimpleNamespace(_races={h_own: race.Race("alice", "series", "tt5444", h_own, tier="1080")})
    live = state._races[h_own]
    live.pressed_at = time.monotonic()
    live.copies[h_own] = race.Copy(h_own, partner=False)
    live.chosen = [partner_1080_2m]
    torrents = [{"hash": h_own, "progress": 0.0, "size": 7 * GIB, "num_seeds": 20, "num_leechs": 5,
                 "piece_size": 32 * MiB}]
    downloads = [{"hash": h_own, "phase": "downloading", "stream": None}]
    race.observe(state, "alice", "series", "tt5444", {h_own}, downloads, torrents, {})
    assert live.woke is not None, "observe() must wake race immediately on 32 MiB piece_size with same-tier partner"
    assert len(spawned) == 1
    woke = [rec for rec in caplog.records if rec.getMessage() == "race woken"]
    assert woke and woke[0].why == "giant piece"


# ------------------------------------------------------------------ Round 2 review regression & loopback tests


@needs_libtorrent
def test_check_warm_resume_handles_concurrent_remove_runtime_error() -> None:
    """M1: concurrent remove() invalidating entry.handle between h.is_valid() and h.status()
    must never raise RuntimeError out of _check_warm_resume() and abort _tick()."""
    from opening_engine.engine import Engine, Entry

    class RacingHandle:
        def is_valid(self) -> bool:
            return True

        def status(self) -> Any:
            raise RuntimeError("invalid torrent handle")

    key = "ab" * 20
    entry = Entry(
        handle=RacingHandle(), category="c", added_on=1, play=True,
        warm_resume_check=time.monotonic() + 10.0, warm_resume_path="/downloads",
        warm_speed_grace=4 * MiB, warm_speed_until=time.monotonic() + 10.0,
    )
    fake = SimpleNamespace(entries={key: entry}, _stopping=False, _clear_warm_carry=Engine._clear_warm_carry)
    Engine._check_warm_resume(fake, key, entry, time.monotonic())  # type: ignore[arg-type]
    assert entry.warm_resume_check == 0.0 and entry.warm_resume_path == ""
    assert entry.warm_speed_grace == 0 and entry.warm_speed_until == 0.0


@needs_libtorrent
def test_check_warm_resume_monotonic_payload_gated_done_pause_and_move_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M2 + minor:
    1. Opening-gate re-engagement shrinking total_wanted_done does NOT falsely trigger _fresh()
       when monotonic total_payload_download grew.
    2. Momentarily gated handle with total_wanted_done >= total_wanted < intended_wanted does NOT
       disarm warm_resume_check early as done=True.
    3. pause(key, stop=True) clears warm_resume_check/warm_speed_grace/warm_speed_until.
    4. storage_moved_failed_alert clears entry.fresh, warm_resume_check, and warm_resume_path."""
    import libtorrent as lt

    from opening_engine.engine import Engine, Entry

    class FakeErrc:
        def value(self) -> int:
            return 0

    class FakeFiles:
        def num_files(self) -> int:
            return 1

        def file_flags(self, _i: int) -> int:
            return 0

        def file_size(self, _i: int) -> int:
            return 100 * MiB

        def file_path(self, _i: int) -> str:  # (bugfinder #167: the engine reads each file's name)
            return "synthetic/film.mkv"

    class FakeTI:
        def files(self) -> FakeFiles:
            return FakeFiles()

    class FakeHandle:
        def __init__(self, *, wanted: int, wanted_done: int, payload: int, num_peers: int = 2) -> None:
            self.wanted = wanted
            self.wanted_done = wanted_done
            self.payload = payload
            self.num_peers = num_peers
            self.paused = False

        def info_hash(self) -> str:
            return key

        def is_valid(self) -> bool:
            return True

        def status(self) -> Any:
            return SimpleNamespace(
                has_metadata=True, flags=0, total_wanted=self.wanted, total_wanted_done=self.wanted_done,
                total_payload_download=self.payload, num_peers=self.num_peers, save_path="/downloads",
                errc=FakeErrc(),
            )

        def torrent_file(self) -> FakeTI:
            return FakeTI()

        def get_file_priorities(self) -> list[int]:
            return [4]

        def pause(self) -> None:
            self.paused = True

        def save_resume_data(self, _flags: int = 0) -> None:
            pass

    key = "cd" * 20
    now = time.monotonic()

    # Case 1: total_wanted_done shrank below snapshot (gate re-engaged), but total_payload_download grew -> disarms cleanly without _fresh().
    h1 = FakeHandle(wanted=8 * MiB, wanted_done=8 * MiB, payload=17 * MiB)
    e1 = Entry(
        handle=h1, category="c", added_on=1, play=True, gated=True, priority_intent=[4],
        warm_resume_check=now - 1.0, warm_resume_done=16 * MiB, warm_resume_payload=16 * MiB,
        warm_resume_path="/downloads",
    )
    fake1 = SimpleNamespace(
        entries={key: e1}, _stopping=False,
        _intended_file_prios=Engine._intended_file_prios,
        _intended_wanted_size=Engine._intended_wanted_size,
        _clear_warm_carry=Engine._clear_warm_carry,
    )
    Engine._check_warm_resume(fake1, key, e1, now)  # type: ignore[arg-type]
    assert e1.warm_resume_check == 0.0 and e1.fresh == "", "monotonic payload growth must prevent false _fresh()"

    # Case 2: gated handle where total_wanted_done == total_wanted (8 MiB) < intended_wanted (100 MiB) and 0 new payload
    # -> must NOT treat as done=True; must fall back to _fresh() when warm_resume_check expires.
    h2 = FakeHandle(wanted=8 * MiB, wanted_done=8 * MiB, payload=16 * MiB)
    e2 = Entry(
        handle=h2, category="c", added_on=1, play=True, gated=True, priority_intent=[4],
        warm_resume_check=now - 1.0, warm_resume_done=16 * MiB, warm_resume_payload=16 * MiB,
        warm_resume_path="/downloads", warm_speed_grace=4 * MiB, warm_speed_until=now + 10.0,
    )
    fake2 = Engine.__new__(Engine)
    fake2.entries = {key: e2}
    fake2.lock = threading.RLock()
    fake2._stopping = False
    fake2._check_warm_resume(key, e2, now)
    assert len(e2.saves) == 1
    assert e2.fresh == "/downloads", "gated handle must not disarm warm_resume_check early as done"
    assert e2.warm_speed_grace == 0 and e2.warm_resume_check == 0.0

    # Case 3: pause(key, stop=True) clears warm carry state cleanly.
    e3 = Entry(
        handle=h1, category="c", added_on=1, play=True,
        warm_resume_check=now + 5.0, warm_resume_path="/downloads",
        warm_speed_grace=4 * MiB, warm_speed_until=now + 5.0,
    )
    fake3 = SimpleNamespace(
        entry=lambda _k: e3, _ungate=lambda *_a, **_kw: None, _clear_warm_carry=Engine._clear_warm_carry,
    )
    Engine.pause(fake3, key, stop=True)  # type: ignore[arg-type]
    assert h1.paused is True
    assert e3.warm_resume_check == 0.0 and e3.warm_resume_path == ""
    assert e3.warm_speed_grace == 0 and e3.warm_speed_until == 0.0

    # Case 4: storage_moved_failed_alert clears entry.fresh, warm_resume_check, and warm_resume_path.
    class FakeMoveFailedAlert:
        def __init__(self) -> None:
            self.handle = h1

        def category(self) -> int:
            return 0

    monkeypatch.setattr(lt, "storage_moved_failed_alert", FakeMoveFailedAlert)
    e4 = Entry(
        handle=h1, category="c", added_on=1, play=True,
        fresh="/downloads", warm_resume_check=now + 5.0, warm_resume_path="/downloads",
    )
    fake4 = Engine.__new__(Engine)
    fake4.entries = {key: e4}
    fake4.lock = threading.RLock()
    fake4._alert(FakeMoveFailedAlert())
    assert e4.fresh == "" and e4.warm_resume_check == 0.0 and e4.warm_resume_path == ""


@needs_libtorrent
def test_capped_warm_end_to_end_fresh_fallback_downloads_whole_when_in_place_stalls(tmp_path: Path) -> None:
    """End-to-end real libtorrent loopback proof: a capped warm adopts in-place (entry.fresh == ''),
    then stalls with 0 new bytes; _check_warm_resume() on _tick() triggers _fresh(), swaps the
    handle, and once the seeder is live again the fresh handle re-dials and completes 100%."""
    piece = 32 * KiB
    size = 1536 * KiB
    with engine_swarm.swarm(tmp_path, [size], rate=256 * KiB, name="FallbackE2E.2026.mp4", piece=piece) as (
            run, made, seeder, _tracker):
        seeder.ses.apply_settings({"close_redundant_connections": False})
        warm_dir = run.downloads / ".cs-warm" / "0"
        warm_dir.mkdir(parents=True, exist_ok=True)
        key = run.engine.add(
            torrent=None, magnet=made.magnet(), save_path=str(warm_dir), category="c", play=False,
            warming=lease.Warm(until=time.monotonic() + 120.0, bytes=128 * KiB),
        )
        until(lambda: run.engine.entries[key].handle.status().is_finished, 30, what="warm capped")
        entry = run.engine.entries[key]
        assert entry.handle.status().num_peers > 0
        old_handle = entry.handle
        run.engine.adopt_warm(key, str(run.downloads))
        assert entry.fresh == "", "started via in-place adopt"
        # Drop the seeder immediately after adopt so the live tick's _check_warm_resume() must recover via _fresh().
        seeder.ses.pause()
        until(lambda: entry.handle.status().num_peers == 0, 10, what="seeder disconnected")
        with entry.lock:
            if not entry.fresh and entry.handle is old_handle:
                st = entry.handle.status()
                entry.warm_resume_done = st.total_wanted_done
                entry.warm_resume_payload = int(st.total_payload_download)
                entry.warm_resume_path = str(Path(run.downloads).resolve())
                entry.warm_resume_check = time.monotonic() + 5.0
        # Live tick thread detects num_peers == 0 and executes _fresh() end-to-end.
        until(lambda: entry.handle is not old_handle, 15, what="live tick swaps to fresh handle")
        assert entry.warm_resume_check == 0.0 and entry.warm_speed_grace == 0
        # Bring seeder back at full speed: the fresh handle re-dials and completes 100%.
        seeder.handles[0].set_upload_limit(2 * MiB)
        seeder.ses.resume()
        until(lambda: (p := run.engine.piece_states(key)) and all(s == 2 for s in p),
              30, what="fresh handle downloads remainder whole")


@needs_libtorrent
def test_pack_warm_non_piece_aligned_episode_boundaries_fetch_tail_with_zero_exclusive_leaks(
    tmp_path: Path,
) -> None:
    """Real libtorrent loopback proof with non-piece-aligned episode sizes (straddled head/tail
    boundary pieces): ep1's head + tail pieces (including boundary pieces) get deadlines and finish
    during warm dwell, while ZERO exclusive pieces of neighbor ep0 or ep2 are downloaded."""
    piece = 64 * KiB
    ep_size = 700 * KiB  # 10.9375 pieces per episode -> ep0=0..10, ep1=10..21, ep2=21..32
    with engine_swarm.swarm(tmp_path, [ep_size, ep_size, ep_size], rate=4 * MiB,
                            name="StraddlePack.S01", piece=piece) as (run, made, _seeder, _tracker):
        warm_dir = run.downloads / ".cs-warm" / "0"
        warm_dir.mkdir(parents=True, exist_ok=True)
        key = run.engine.add(
            torrent=None, magnet=made.magnet(), save_path=str(warm_dir), category="c", play=False,
            warming=lease.Warm(until=time.monotonic() + 120.0, bytes=128 * KiB, pick=True),
        )
        until(lambda: run.engine.files(key), 30, what="pack metadata")
        ep0_range = run.engine.files(key)[0]["piece_range"]
        ep1_range = run.engine.files(key)[1]["piece_range"]
        ep2_range = run.engine.files(key)[2]["piece_range"]
        assert ep0_range[1] == ep1_range[0] and ep1_range[1] == ep2_range[0], "boundaries actually straddle pieces"
        ep1_first, ep1_last = ep1_range
        ep0_exclusive = set(range(ep0_range[0], ep1_first))
        ep2_exclusive = set(range(ep1_last + 1, ep2_range[1] + 1))

        run.engine.focus(key, {"file": 1, "index": None, "need": 128 * KiB, "position": 0})
        entry = run.engine.entries[key]
        # Both ep1's head boundary piece and last 2 tail pieces (including trailing boundary piece) get deadlines.
        assert {ep1_first, ep1_last - 1, ep1_last}.issubset(set(entry.deadlines.set))
        assert not (set(entry.deadlines.set) & (ep0_exclusive | ep2_exclusive))
        until(lambda: (p := run.engine.piece_states(key)) and all(p[i] == 2 for i in (ep1_first, ep1_last - 1, ep1_last)),
              30, what="straddled ep1 head + tail warmed")
        states = run.engine.piece_states(key)
        assert not any(states[i] == 2 for i in ep0_exclusive), "zero exclusive ep0 pieces during warm"
        assert not any(states[i] == 2 for i in ep2_exclusive), "zero exclusive ep2 pieces during warm"

        res = run.engine.adopt_warm(key, str(run.downloads))
        assert res["ok"] is True
        until(lambda: all(s == 2 for s in run.engine.piece_states(key)[ep1_first:ep1_last + 1]),
              30, what="straddled ep1 completes whole")
        final_states = run.engine.piece_states(key)
        assert not any(final_states[i] == 2 for i in ep0_exclusive), "zero exclusive ep0 pieces after adopt"
        assert not any(final_states[i] == 2 for i in ep2_exclusive), "zero exclusive ep2 pieces after adopt"
