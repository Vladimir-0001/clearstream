"""Day 33, sheet polish (user team F5): the words the server sends people say "your library", never "your NAS".

PRODUCT.md bans "your NAS"; the web, the TV and Android already say "library" (days 32-33). The server still sent
"Not on your NAS yet" (Up next), "Your NAS is busy writing to its disk" (sign-in, which every client shows as sent), the
Switch-VPN confirm, the downloads-off refusals, the full-disk pause (test_d27_slow_catalog_sheet) and the unreadable-file words. Each is asserted
where the server builds it, so a client that shows the server's words shows these.
"""

from __future__ import annotations

import asyncio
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


def test_an_encoder_that_stopped_on_the_disk_says_library(tmp_path, monkeypatch) -> None:
    # The Play P0's 503 (the encoder died reading the file, not on bad data) used to say "Your NAS couldn't read this
    # file just now", the words media.py's unreadable-file answers already changed. It is the player's retry, so a
    # client that shows the server's words shows these.
    process = SimpleNamespace(returncode=1, stderr_tail="[matroska] read error: Input/output error\n")
    session = transcode.HlsSession("s1", 1, tmp_path, process, start=0.0)  # type: ignore[arg-type]
    monkeypatch.setitem(transcode._hls, "s1", session)
    with pytest.raises(transcode.TranscodePending) as refused:
        asyncio.run(transcode.hls_file("s1", "seg00000.m4s"))
    said = str(refused.value)
    assert "NAS" not in said and said.startswith("Your library couldn’t read this file"), said
