"""UI round 12 (docs/UI.md "Round 12"), the server's part of UX pass 2 area 18.

- The plain "English" track read "RAY: …" (pass 2 notes, "Subs render"): a track that isn't for the hard of hearing
  is served without speakers' names; one that is ("SDH", its flag, a sidecar named ".sdh") keeps them.
- Library's "Added by" filter listed two `probe-getplay-…` accounts (the team's measuring accounts).

Fixtures only, never a real title.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import subtitle_ads, subtitles, transcode
from tests.conftest import FakeQbit
from tests.test_accounts import create, member
from tests.test_d28_subtitles import _clip

FFMPEG = pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")


def _vtt(*cues: tuple[float, float, str]) -> bytes:
    def stamp(t: float) -> str:
        return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{t % 60:06.3f}"

    return ("WEBVTT\n\n" + "".join(f"{stamp(a)} --> {stamp(b)}\n{text}\n\n" for a, b, text in cues)).encode()


def _texts(body: bytes) -> list[str]:
    return [block.split("\n", 1)[1].strip() for block in body.decode().split("\n\n")[1:] if "-->" in block]


# ----- speakers' names


def test_a_plain_track_loses_its_speakers_names_and_keeps_its_words() -> None:
    body = _vtt((600, 602, "RAY: Where were you?"), (603, 605, "- DR. PARK: Here.\n- MAN 2: Not here."),
                (606, 608, "We meet at 10:30 tonight."), (609, 611, "I: the first letter."),
                (612, 614, "Ray: mixed case is a sentence."), (615, 617, "THE END"),
                (618, 620, "WARNING: HIGH VOLTAGE"), (621, 623, "CHAPTER ONE: THE BEGINNING"), (624, 626, "DAY 1: ARRIVAL"))
    assert _texts(subtitle_ads.clean(body, unnamed=True)) == [
        "Where were you?", "- Here.\n- Not here.", "We meet at 10:30 tonight.", "I: the first letter.",
        "Ray: mixed case is a sentence.", "THE END",
        "WARNING: HIGH VOLTAGE", "CHAPTER ONE: THE BEGINNING", "DAY 1: ARRIVAL"]  # the review: a sign or a title stays


def test_guard_without_unnamed_nothing_changes_and_the_timing_lines_stay() -> None:
    body = _vtt((600, 602, "RAY: Where were you?"))
    assert subtitle_ads.clean(body) == body
    assert b"00:10:00.000 --> 00:10:02.000\nWhere were you?" in subtitle_ads.clean(body, unnamed=True)


SRT = "1\n00:00:01,000 --> 00:00:03,000\nRAY: Hello there.\n"


@FFMPEG
def test_a_plain_sidecar_is_served_without_names_and_an_sdh_one_keeps_them(tmp_path: Path) -> None:
    """Before: "RAY: Hello there." from both."""
    plain = _clip(tmp_path / "Film (2020)" / "Film.2020.mkv")
    (plain.parent / "Film.2020.en.srt").write_text(SRT)
    sdh = _clip(tmp_path / "Other (2021)" / "Other.2021.mkv")
    (sdh.parent / "Other.2021.en.sdh.srt").write_text(SRT)
    assert _texts(asyncio.run(subtitles.vtt(plain, "s0", tmp_path / "cache"))) == ["Hello there."]
    assert _texts(asyncio.run(subtitles.vtt(sdh, "s0", tmp_path / "cache"))) == ["RAY: Hello there."]


def test_an_embedded_track_is_for_the_hard_of_hearing_by_its_flag_or_title() -> None:
    """The menu's "(SDH)" rule, from the streams the playback probe kept (no ffprobe)."""
    streams = [{"codec_type": "audio"}, {"codec_type": "subtitle", "tags": {"title": "English"}},
               {"codec_type": "subtitle", "tags": {"title": "English SDH"}},
               {"codec_type": "subtitle", "disposition": {"hearing_impaired": 1}}]

    def ask(track: str) -> bool:
        return asyncio.run(subtitles._hearing(Path("/nowhere.mkv"), track, lambda: ((0, 0.0), streams), None)())

    assert [ask(t) for t in ("e0", "e1", "e2", "e3")] == [False, True, True, False]
    assert ask("fen") is False  # a found track


def test_cc_hi_and_hearing_titles_are_for_the_hard_of_hearing_and_unknown_streams_keep_names() -> None:
    """The review (2026-12-04): "English (CC)", "English [HI]" and "English (Hearing Impaired)" were plain, so their
    names went; streams not known stripped them too. Before round 12 nothing was stripped."""
    titles = ["English (CC)", "English [HI]", "English (Hearing Impaired)", "English", "Chinese", "Hindi"]
    streams = [{"codec_type": "subtitle", "tags": {"title": t}} for t in titles]

    def ask(track: str, kept: Any) -> bool:
        return asyncio.run(subtitles._hearing(Path("/nowhere.mkv"), track, kept, None)())

    assert [ask(f"e{i}", lambda: ((0, 0.0), streams)) for i in range(6)] == [True, True, True, False, False, False]
    assert ask("e0", lambda: ((0, 0.0), None)) is True
    assert ask("e0", None) is True


def test_guard_a_name_is_only_looked_up_when_one_is_there() -> None:
    asked: list[bool] = []

    async def hearing() -> bool:
        asked.append(True)
        return False

    body = _vtt((600, 602, "Where were you?"))
    assert asyncio.run(subtitles._clean(body, hearing)) == body
    assert asked == []


# ----- the "Added by" filter


def _finished(fake: FakeQbit) -> None:
    fake.torrents["f" * 40] = {"hash": "f" * 40, "name": "Sita.Sings.the.Blues.2008.1080p.WEB-DL.x264-GRP",
                               "state": "stalledUP", "progress": 1.0, "size": 10240, "added_on": int(time.time()) - 60,
                               "completion_on": 1, "content_path": "/downloads/Films/Sita Sings the Blues"}


@pytest.mark.parametrize("name", ["probe-getplay-1a2b", "postdeploy-probe-9f"])
def test_the_library_filter_never_offers_a_measuring_account(authed: TestClient, fake_qbit: FakeQbit,
                                                            name: str) -> None:
    """Before: ["probe-getplay-1a2b"]. The film's own card keeps the fact for the administrator."""
    create(authed, name)
    probe: Any = member(authed, name)
    magnet = {"magnet": f"magnet:?xt=urn:btih:{'f' * 40}&dn=Sita", "attest_rights": True}
    assert probe.post("/api/torrents/magnet", json=magnet).status_code == 201
    _finished(fake_qbit)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    seen = authed.get("/api/library").json()
    assert seen["stats"]["contributors"] == []
    assert next(i for i in seen["items"] if "Sita" in i["name"])["added_by"] == [name]


def test_guard_a_family_name_that_mentions_probe_is_still_offered(authed: TestClient, fake_qbit: FakeQbit) -> None:
    create(authed, "deprobe")
    magnet = {"magnet": f"magnet:?xt=urn:btih:{'f' * 40}&dn=Sita", "attest_rights": True}
    assert member(authed, "deprobe").post("/api/torrents/magnet", json=magnet).status_code == 201
    _finished(fake_qbit)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    assert authed.get("/api/library").json()["stats"]["contributors"] == ["deprobe"]
