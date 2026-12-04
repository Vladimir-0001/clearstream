"""Day 27 P0: Back on a copy another member joined (docs/SECURITY.md "Day 27: Back on a shared copy").

The privacy team reproduced it (presence27/probe/keep.txt): member A's Get & play added a copy, member B's Play on the
same title joined it (``joined: true``), A pressed Back, the page sent ``/keep``, the server answered 204 and paused the
copy, and B's Play waited for ever. ``cancellable`` counts adds, not joins, so A could pause or remove a copy B was
waiting on: one member's Back broke another's Get & play, and told B someone else had opened the title (rule 9).
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from app import race, watch
from app.routers import torrents
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_d27_getplay_speed import EPISODE_PIECES, PIECE, _mp4, _small, fake_qbit  # noqa: F401 - fixtures
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_watch_pack_episode import AVAILABILITY, PACK, RELEASES, _fresh, _pack_choice, show  # noqa: F401

MUTATIONS = {"stop", "pause", "delete"}


def _press(client, fake_qbit, media_root, *, listed: bool = True) -> tuple[str, Any]:
    """``client``'s Get & play of episode 3 out of a 3-episode MP4 pack (as tests/test_d27_getplay_speed.py)."""
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    answer = client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True})
    assert answer.status_code == 201, answer.text
    if listed and digest not in fake_qbit.torrents:
        size = EPISODE_PIECES * PIECE
        names = ["Crown.of.Embers.S02E01.mp4", "Crown.of.Embers.S02E02.mp4", "Crown.of.Embers.S02E03.mp4"]
        fake_qbit.files[digest] = [{"index": i, "name": f"{PACK}/{n}", "size": size, "progress": 0.0, "priority": 1}
                                   for i, n in enumerate(names)]
        fake_qbit.torrents[digest] = {
            "hash": digest, "name": PACK, "state": "downloading", "progress": 0.0, "added_on": int(time.time()),
            "save_path": "/downloads", "content_path": f"/downloads/{PACK}", "size": 3 * size, "dlspeed": 4_000_000,
            "f_l_piece_prio": True, "num_seeds": 5, "num_leechs": 0,
        }
        _mp4(media_root / PACK / names[2], size)
    return digest, answer.json()


def _members(show) -> tuple[Any, Any]:  # noqa: F811
    create(show.client, "member-a")
    create(show.client, "member-b")
    return member(show.client, "member-a"), member(show.client, "member-b")


def _ask(client, digest: str) -> dict[str, Any]:
    """One of Play's wait asks (plan=true: it force-starts the copy it waits on)."""
    from app import partial

    _fresh(client)
    partial.gate_for(client.app.state.cs).pieces._cache.clear()
    return client.get(AVAILABILITY, params={"hashes": digest, "plan": "true"}).json()["downloads"][0]


def _ready(client, digest: str) -> dict[str, Any] | None:
    return wait_until(lambda: (row := _ask(client, digest)) and (row.get("stream") or {}).get("ready") and row,
                      step=0.03) or None


def _since(fake_qbit) -> tuple[int, int]:
    return len(fake_qbit.calls), len(fake_qbit.forced)


def _work(fake_qbit, since: tuple[int, int]) -> list[str]:
    """qBittorrent's changes to a copy since ``since``: stop and delete calls, then force start on and off (LandingQbit
    answers setForceStart itself, in ``forced``)."""
    return [*(c.rsplit("/", 1)[-1] for c in fake_qbit.calls[since[0]:] if c.rsplit("/", 1)[-1] in MUTATIONS),
            *(f"force {'on' if value == 'true' else 'off'}" for _, value in fake_qbit.forced[since[1]:])]


def _settle(client) -> None:
    client.portal.call(watch.drain_background)  # the force-start calls run in the background


@pytest.mark.parametrize("back", ["keep", "cancel"])
def test_a_members_back_leaves_the_copy_another_member_joined_and_b_s_play_goes_on(
        show, fake_qbit, media_root, back) -> None:  # noqa: F811
    """The privacy team's repro: A presses Get & play, B joins A's copy, A's Back sends /keep (data on the NAS) or
    /cancel (none yet). A's answer is 204 as ever; the copy goes on downloading, nothing pauses or removes it, and B's
    Play reaches its picture."""
    fake_qbit.per_read = 0  # nothing arrives until B is waiting
    a, b = _members(show)
    digest, added = _press(a, fake_qbit, media_root)
    assert added["joined"] is False
    _ask(a, digest)  # A's wait force-starts it
    _, joined = _press(b, fake_qbit, media_root)
    assert joined["joined"] is True, "B's Play joins A's copy"
    _ask(b, digest)
    _settle(a)
    since = _since(fake_qbit)
    answer = a.post(f"/api/torrents/{digest}/{back}")
    assert (answer.status_code, answer.content) == (204, b""), "A's answer is the one A always gets"
    _settle(a)
    fake_qbit.per_read = 2
    assert _ready(b, digest) is not None, "B's Play goes on to its picture"
    _settle(a)
    assert digest in fake_qbit.torrents and not fake_qbit.torrents[digest]["state"].startswith(("stopped", "paused"))
    assert "stop" not in _work(fake_qbit, since) and "delete" not in _work(fake_qbit, since), \
        "nothing paused or removed the copy B waits on"


def test_back_on_a_copy_kept_alone_never_pauses_it_once_b_resumes_it(show, fake_qbit, media_root) -> None:  # noqa: F811
    """The force-on half (watch.force_now, day 27 review m-A): A's Back on a copy nobody else had yet keeps it, paused,
    and marks its wait released. B then presses Play on the same title: B joins, resumes it (as Play resumes a paused
    copy), and B's wait force-starts it. That force-on read the old release and paused the copy again, so B waited for
    ever. A resume is a new wait: its force-on stays on."""
    fake_qbit.per_read = 0
    a, b = _members(show)
    digest, _ = _press(a, fake_qbit, media_root)
    _ask(a, digest)
    _settle(a)
    assert a.post(f"/api/torrents/{digest}/keep").status_code == 204
    # Day 29 (owner P0): kept alone, it goes on downloading (it was paused)
    assert not fake_qbit.torrents[digest]["state"].startswith(("stopped", "paused")), "kept alone: still downloading"
    _, joined = _press(b, fake_qbit, media_root)
    assert joined["joined"] is True
    assert b.post(f"/api/torrents/{digest}/resume").status_code == 204
    since = _since(fake_qbit)
    _ask(b, digest)
    _settle(b)
    # Review (merge desk): exact, so a force on followed by a force off or a stop fails too (B's /resume forced it)
    assert _work(fake_qbit, since) == [], "already forced for B's wait, and never paused or released"
    assert fake_qbit.torrents[digest].get("force_start") is True  # (the fake's /start reads "downloading")
    fake_qbit.per_read = 2
    assert _ready(b, digest) is not None


def test_the_keep_sweep_leaves_a_copy_another_member_joined_before_the_keep(show, fake_qbit, media_root) -> None:  # noqa: F811
    """``_kept`` only skips joins made after the keep. B joined before A's Back: if the copy is paused later (the
    administrator in Downloads), the sweep's 30-minute removal must still leave B's copy."""
    a, b = _members(show)
    digest, _ = _press(a, fake_qbit, media_root)
    _press(b, fake_qbit, media_root)
    assert a.post(f"/api/torrents/{digest}/keep").status_code == 204
    state = show.client.app.state.cs
    at = time.time() - torrents.KEEP_SECONDS - 60
    with state.db.connect() as conn:
        conn.execute("UPDATE audit SET created_at=? WHERE action=?", (at, torrents.KEPT))
        conn.execute("UPDATE submissions SET created_at=? WHERE info_hash=?", (at - 60, digest))
    fake_qbit.torrents[digest].update(state="stoppedDL", last_activity=int(at))
    _fresh(show.client)
    assert show.client.portal.call(watch.sweep_kept, state) == []
    assert digest in fake_qbit.torrents


def test_member_a_b_back_does_the_same_for_a_and_nothing_to_b_with_caps_at_1(
        show, fake_qbit, media_root, monkeypatch) -> None:  # noqa: F811
    """Rule 9, member A/B, counting work, with the caps shrunk to 1 (one Play wait remembered, one racing copy). A's
    /keep on a copy B joined answers A exactly as A's /keep on a copy nobody joined (status, body, A's own audit row),
    and does no work on B's copy: no qBittorrent stop, delete or force-start call, and B's wait entry unchanged."""
    monkeypatch.setattr(watch, "PLAY_STAGES_KEPT", 1)
    monkeypatch.setattr(race, "RACE_COPIES", 1)
    fake_qbit.per_read = 0
    a, b = _members(show)
    state = show.client.app.state.cs

    def keep(digest: str) -> tuple[int, bytes, list[str], list[tuple[str, str]]]:
        since = _since(fake_qbit)
        answer = a.post(f"/api/torrents/{digest}/keep")
        _settle(a)
        with state.db.connect() as conn:
            rows = [(r[0], r[1]) for r in conn.execute(
                "SELECT username, action FROM audit WHERE lower(detail)=? AND action=?", (digest, torrents.KEPT))]
        return answer.status_code, answer.content, _work(fake_qbit, since), rows

    digest, _ = _press(a, fake_qbit, media_root)
    _ask(a, digest)
    _press(b, fake_qbit, media_root)
    _ask(b, digest)
    _settle(a)
    entry = dict(watch._play_stages(state)[digest])
    shared = keep(digest)
    assert watch._play_stages(state)[digest] == entry, "B's wait is as it was"
    assert shared[2] == [], "no work on B's copy"
    # The same keep with nobody else on the copy: the same answer. Day 29: no pause either, so the same work (none).
    with state.db.connect() as conn:
        conn.execute("DELETE FROM submissions WHERE username='member-b'")
    torrents.invalidate_downloads_view()
    _fresh(a)
    alone = keep(digest)
    assert alone[2] == []
    assert (shared[0], shared[1], shared[3]) == (alone[0], alone[1], alone[3][:1]) == (
        204, b"", [("member-a", torrents.KEPT)])


def test_a_back_counts_only_a_watch_position_saved_since_its_own_add(show) -> None:  # noqa: F811
    """Desk review: ``keep`` (a pause, no file deleted) read any other account's position under the copy's folder,
    from any time, so a Back on a pack re-added told A that someone had watched it weeks ago. Only a position saved
    since A's latest add counts for a Back; a cancel or the sweep (which delete files) still count every one."""
    state = show.client.app.state.cs
    digest = "ab" * 20
    folder = "Old.Pack.S01.1080p.WEB"
    torrent = {"hash": digest, "name": folder, "content_path": f"{state.settings.qbit_save_path}/{folder}"}
    now = time.time()
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media (root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES (0, ?, 'E01', 'video', 'video/mp4', 1, ?, ?)", (f"{folder}/E01.mp4", now, now))
        media_id = conn.execute("SELECT id FROM media WHERE rel_path = ?", (f"{folder}/E01.mp4",)).fetchone()[0]
        conn.execute("INSERT INTO user_playback (username, media_id, position, duration, updated_at) "
                     "VALUES ('member-b', ?, 60, 3000, ?)", (media_id, now - 30 * 86400))
        conn.execute("INSERT INTO submissions (created_at, kind, source, info_hash, name, username) "
                     "VALUES (?, 'magnet', 'magnet:', ?, ?, 'member-a')", (now - 60, digest, folder))
    assert torrents._others_took_part(state, "member-a", torrent, history=False) is False
    assert torrents._others_took_part(state, "member-a", torrent) is True  # cancel and the sweep: every position
    with state.db.connect() as conn:
        conn.execute("UPDATE user_playback SET updated_at = ? WHERE username = 'member-b'", (now,))
    assert torrents._others_took_part(state, "member-a", torrent, history=False) is True  # B plays it now
