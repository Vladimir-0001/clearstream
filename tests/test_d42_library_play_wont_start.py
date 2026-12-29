"""Day 42, beta playback stall: Play from the Library's show card on a copy that can't start.

The user team (persona d42, beta): Library, Nico and Perla's card, "Play S5 E2". Library health had already checked
that file (``not_downloaded`` and ``truncated`` at 0:01 of 22:23: most of it was never fetched, no download writing
it). The title sheet's Play passes such a copy over (``health.wont_start``, docs/PLAY-NOW.md "Day 31: a copy that
can't play"), but the show card's Play button opens the player on the file itself. The first second probes as a
playable picture, so ``playback-info`` said "remux"; each HLS session made one segment and ended, the player sat on
0:00 for 12 minutes of samples, then said "This copy ends early. It stops at 0:00".

Now ``playback-info`` itself answers a copy Library health's current scan says has nothing to start, and no download
is writing, as ``unreadable`` with ``still_downloading: false``: the web player then fetches a fresh copy
(``freshCopy``), from any Play (show card, Continue watching, Downloads) as from the title sheet.

Review follow-up: only the scan (``health.scan_cant_start``: unreadable, empty, no picture, stopping within 2 s), never
a player's report (``wont_start`` keeps one account's unconfirmed "couldn't start" 90 days) nor a bad spot further in.
Controls: a self-report and the same account's retry, a confirmed report, marginal early damage, a download still
writing or not known, a passive look (no plan stored, nothing written), and a verdict on an older file.
"""

from __future__ import annotations

from typing import Any

import pytest

from app import health, partial, transcode
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

# The beta's verdict on S05E02 (2026-12-16), as health.check stored it
BETA_ISSUES = [health._issue("not_downloaded", "bad", "Not downloaded yet: most of this file was never fetched"),
               health._issue("truncated", "bad", "The file stops at 0:01 of 22:23; the rest is missing", 0.6)]


@pytest.fixture
def finished(mkv_client, monkeypatch):  # noqa: F811
    """The library's ``Show.S01E01``: a picture ffprobe can read (mkv_client's remux), no download writing it."""
    client, mid = mkv_client

    async def none(_state: Any, _path: Any, torrents: Any = None) -> None:
        return None

    monkeypatch.setattr(partial, "find", none)
    yield client, mid
    transcode._probe_cache.clear()


def _checked(client: Any, mid: int, issues: list[dict[str, Any]], *, older: bool = False) -> None:
    db = client.app.state.cs.db
    with db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (mid,)).fetchone()
    health.store(db, mid, row["rel_path"], row["size"], row["mtime"] - (60 if older else 0),
                 health._result(issues, unreadable=False))


def test_a_press_on_a_copy_library_health_knows_cant_start_fetches_a_fresh_one(finished) -> None:
    client, mid = finished
    assert client.get(f"/api/media/{mid}/playback-info?play=1").json()["mode"] == "remux"  # unchecked: plays
    _checked(client, mid, BETA_ISSUES)
    body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
    # before: "remux", and the player sat at 0:00 until "This copy ends early. It stops at 0:00"
    assert body["mode"] == "unreadable" and body["still_downloading"] is False, body
    assert body["reason"] == "This copy can’t be played. It’s listed in Library health, so it can be replaced."
    assert "damaged" not in body["reason"] and "corrupt" not in body["reason"]


@pytest.mark.parametrize("issues, unreadable", [
    ([health._issue("truncated", "bad", "The file stops at 0:02 of 22:23", 2.0)], False),
    ([health._issue("no_video", "bad", "There is no picture in this video file")], False),
    ([health._issue("empty", "bad", "The file is empty (0 bytes)")], True),
    ([health._issue("unreadable", "bad", "The file cannot be opened as video or audio.")], True),
])
def test_every_scan_verdict_with_nothing_to_start_is_answered(finished, issues, unreadable) -> None:
    client, mid = finished
    db = client.app.state.cs.db
    with db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (mid,)).fetchone()
    health.store(db, mid, row["rel_path"], row["size"], row["mtime"], health._result(issues, unreadable=unreadable))
    body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "unreadable" and body["still_downloading"] is False, body


@pytest.mark.parametrize("issues", [
    [health._issue("truncated", "bad", "The file stops at 12:04 of 45:00", 724)],  # plays for minutes first
    [health._issue("truncated", "bad", "The file stops at 0:03 of 22:23", 2.6)],  # marginal: just past the start
    [health._issue("decode_errors", "bad", "Picture errors at 0:25", 25)],  # wont_start's 30 s: a generic glitch
    [health._issue("decode_errors", "bad", "Picture errors at 0:00", 0.4)],  # an early glitch, not nothing to play
    [health._issue("not_downloaded", "bad", "Not downloaded yet: part of this file was never fetched")],
    [health._issue("decode_errors", "warning", "2 decoding errors", 3)],
    [],
])
def test_a_copy_that_can_start_still_plays(finished, issues) -> None:
    client, mid = finished
    _checked(client, mid, issues)
    assert client.get(f"/api/media/{mid}/playback-info?play=1").json()["mode"] == "remux"


@pytest.mark.parametrize("confirmed", [False, True])
def test_a_players_report_alone_never_refuses_play(finished, confirmed) -> None:
    """Review: one account's unconfirmed "couldn't start" (``wont_start`` shows it to that account for 90 days: a bad
    network, a device that misreads) is no proof the file has nothing to play, and neither is a confirmed one; the
    title sheet still steers by them (``local_matches``), the Play itself probes. The same account's retry plays."""
    client, mid = finished
    db = client.app.state.cs.db
    health.report_played(db, mid, 0, "admin", False, start=True)
    if confirmed:
        health.report_played(db, mid, 0, "other", False, start=True)
    with db.connect() as conn:
        assert mid in health.wont_start(conn, [mid], "admin")  # the title sheet's steer is unchanged
    for _ in range(2):  # the press, then the same account's retry
        body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
        assert body["mode"] == "remux", body


def test_a_passive_look_is_answered_without_a_plan_or_a_write(finished, monkeypatch) -> None:
    """Android's prefetch, the title page's warm-up and Get & play's plans ask with no press (``play`` false), and
    web and Android keep the answer: it must not be a playable plan for this copy, nor store one, nor write."""
    client, mid = finished
    _checked(client, mid, BETA_ISSUES)
    db = client.app.state.cs.db

    def counts() -> tuple[int, int]:
        with db.connect() as conn:
            return (conn.execute("SELECT COUNT(*) FROM probe_cache").fetchone()[0],
                    conn.execute("SELECT COUNT(*) FROM media_damage").fetchone()[0])

    before = counts()
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: pytest.fail("a known can't-start copy was probed"))
    transcode._probe_cache.clear()
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["mode"] == "unreadable" and body["still_downloading"] is False and body["audio"] == [], body
    assert counts() == before


def test_a_download_not_known_keeps_its_play(finished, monkeypatch) -> None:
    """qBittorrent didn't answer the look (``download_unknown``): the file may still be arriving, so no refusal."""
    client, mid = finished
    _checked(client, mid, BETA_ISSUES)
    monkeypatch.setattr(partial, "unanswered", lambda *_a: True)
    body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "remux" and body.get("download_unknown") is True, body


def test_a_verdict_on_an_older_file_steers_nothing(finished) -> None:
    client, mid = finished
    _checked(client, mid, BETA_ISSUES, older=True)
    assert client.get(f"/api/media/{mid}/playback-info?play=1").json()["mode"] == "remux"


def test_a_copy_a_download_is_still_writing_keeps_its_play(mkv_client, monkeypatch) -> None:  # noqa: F811
    """Guard (the lead's brief: a slow or downloading file is never called damaged): Library health's sparse-file
    verdict on a file qBittorrent is still writing steers nothing; its start is here, so it plays."""
    client, mid = mkv_client

    async def find(_state: Any, path: Any, torrents: Any = None) -> partial.PartialFile:
        return partial.PartialFile("a" * 40, 0, path, path.stat().st_size, 0, 1 << 20)

    async def pieces(info_hash: str, first_piece: int = 0, max_age: float = partial.PIECES_TTL) -> list[int]:
        return [partial.HAVE]

    monkeypatch.setattr(partial, "find", find)
    monkeypatch.setattr(partial.gate_for(client.app.state.cs).pieces, "get", pieces)
    monkeypatch.setattr(partial, "readiness", lambda *_a, **_k: {"ready": True, "head_fraction": 0.1})
    _checked(client, mid, BETA_ISSUES)
    body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "remux", body
    transcode._probe_cache.clear()
