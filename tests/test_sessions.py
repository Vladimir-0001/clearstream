"""HLS session slots: a stream someone is watching is never stopped to make room for another viewer."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from app import transcode


@pytest.fixture
def slots(monkeypatch, tmp_path):
    sessions: dict[str, transcode.HlsSession] = {}
    stopped: list[str] = []

    async def stop(session_id):
        stopped.append(session_id)
        sessions.pop(session_id, None)

    monkeypatch.setattr(transcode, "_hls", sessions)
    monkeypatch.setattr(transcode, "stop_hls", stop)

    def add(name, *, encoding=False, idle=0.0):
        s = transcode.HlsSession(name, 1, tmp_path, SimpleNamespace(returncode=None), encoding=encoding)  # type: ignore[arg-type]
        s.last_access = time.monotonic() - idle
        sessions[name] = s
        return s

    return SimpleNamespace(sessions=sessions, stopped=stopped, add=add)


def room(encode):
    asyncio.run(transcode._make_room(encode=encode))


def test_five_viewers_copying_video_all_keep_their_streams(slots):
    # Seen live: a fifth viewer's start stopped another viewer's film mid-play.
    for i in range(5):
        slots.add(f"copy{i}")
    room(encode=False)
    assert slots.stopped == []


def test_encodes_are_capped_without_stopping_anyone_watching(slots):
    slots.add("enc1", encoding=True)
    slots.add("enc2", encoding=True)
    with pytest.raises(transcode.TranscodeBusy):
        room(encode=True)
    assert slots.stopped == []
    room(encode=False)  # copying is still fine
    slots.sessions["enc1"].last_access -= transcode.HLS_ACTIVE_SECONDS + 1  # that viewer left
    room(encode=True)
    assert slots.stopped == ["enc1"]


def test_full_house_stops_only_idle_sessions(slots, monkeypatch):
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 3)
    slots.add("a")
    slots.add("b", idle=transcode.HLS_ACTIVE_SECONDS + 5)
    slots.add("c")
    room(encode=False)
    assert slots.stopped == ["b"]
    slots.add("d")
    with pytest.raises(transcode.TranscodeBusy):
        room(encode=False)


def test_playlist_of_a_stopped_session_is_not_found(tmp_path):
    session = transcode.HlsSession("gone", 1, tmp_path / "gone", SimpleNamespace(returncode=None))  # type: ignore[arg-type]
    with pytest.raises(transcode.HlsSessionNotFound):
        asyncio.run(transcode.read_playlist(session))
