"""Day 33, sheet polish (user team F5): the words the server sends people say "your library", never "your NAS".

PRODUCT.md bans "your NAS"; the web, the TV and Android already say "library" (days 32-33). The server still sent
"Not on your NAS yet" (Up next), "Your NAS is busy writing to its disk" (sign-in, which every client shows as sent), the
Switch-VPN confirm, the downloads-off refusals, the full-disk pause (test_d27_slow_catalog_sheet) and the
unreadable-file messages. The tests check the words the server sends to clients.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import access, qbit, transcode
from app.routers import auth

SENT_WORDS = {
    "sign-in disk stall": auth.DISK_BUSY,
    "setup saved, disk stall": auth.SETUP_SAVED_DISK_BUSY,
    "Switch VPN confirm": access.SWITCH_RESTARTS,
    "downloads off (server)": qbit.READONLY_REFUSAL,
    "downloads off (account)": qbit.ACCOUNT_REFUSAL,
}


@pytest.mark.parametrize("name", sorted(SENT_WORDS))
def test_sent_words_say_library(name: str) -> None:
    said = SENT_WORDS[name]
    assert "NAS" not in said, f"{name}: {said!r} (before: 'your NAS'; PRODUCT.md bans it)"
    assert "library" in said, said


def test_tv_busy_words_say_library() -> None:
    said = auth._tv_busy().detail
    assert "NAS" not in said and "library" in said, said


@pytest.mark.usefixtures("fresh_playback")
def test_an_encoder_that_stopped_on_the_disk_reports_an_ended_session(authed, tmp_path, monkeypatch) -> None:
    # A missing segment cannot arrive after an I/O exit. Give the player the same restart signal
    # as a stopped playlist, without treating a failed read as evidence of a bad copy.
    process = SimpleNamespace(returncode=1, stderr_tail="[matroska] read error: Input/output error\n")
    session = transcode.HlsSession("s1", 1, tmp_path, process, start=0.0)  # type: ignore[arg-type]
    monkeypatch.setitem(transcode._hls, session.id, session)
    response = authed.get(session.playlist.replace("index.m3u8", "seg00000.m4s"))
    assert response.status_code == 404
    assert response.headers["x-clearstream-ended"] == "encoder"
    assert response.json()["detail"] == "Playback session has ended"
