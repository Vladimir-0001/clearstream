"""TV channels (bugfinder #257, docs/CHANNELS.md): the server's half of "a channel never touches your place".

A channel play is marked by (account, sign-in, file) when the TV asks ``playback-info?channel=1`` or
``/hls?channel=1``. While the mark lives, that sign-in's resume point and track picks for that file are not written
(``playback.save``/``choose_tracks`` answer 204 and write nothing). A normal Play of the file from the same sign-in
(``playback-info?play=1`` or ``/hls`` without ``channel``) clears the mark first, so it saves as if the channel never
happened. The mark is a backstop: the channel player sends no place itself, so a lost mark (a restart, its expiry)
still writes nothing.

A channel stream still counts as a viewer (its session is a real one: copies, releases and conversions see it), but
it gives way: its own start never stops another screen's stream (``starting``: ``transcode.account_room`` refuses with
the account limit instead), and another screen's start stops a
channel stream before any film (``transcode.choose_victim``).

Batch 8 (docs/CHANNELS.md "The next title, ready"): ``ahead`` is the channel's next title, started a few seconds
before the current one ends so it follows with no wait. It only ever uses room nobody else wants: its start stops
nothing (not even this TV's own stream: ``transcode.account_room`` and the native-VOD room refuse instead; no ghost
is superseded), its first run takes no other run's place on /hls (``vod._reserve_run`` refuses), and it never holds
another screen's download-ahead (``vod.starting``). It stays an ahead session until a player asks it for a fragment
to play (``vod.file``: ``ahead_ended``); until then it is the first stream another screen's start stops.

In memory only, by design: a restart forgets the marks, and the player's own rule still holds."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

MARK_SECONDS = 6 * 3600  # an evening: a mark lives this long after its last channel ask
_MARKS_MAX = 4096
_SESSIONS_MAX = 256

_marks: OrderedDict[tuple[str, str, int], float] = OrderedDict()  # (account, sign-in, file) -> monotonic expiry
_sessions: OrderedDict[str, None] = OrderedDict()  # stream session ids a channel started
_played: OrderedDict[tuple[str, str, int], None] = OrderedDict()  # (account, sign-in, file) a channel stream started
_aheads: OrderedDict[str, None] = OrderedDict()  # ahead sessions no player has asked a fragment of yet
_starting: ContextVar[bool] = ContextVar("channel_starting", default=False)
_ahead: ContextVar[bool] = ContextVar("channel_ahead", default=False)


def _key(username: str, signin: str, media_id: int) -> tuple[str, str, int]:
    return (username, signin or "", int(media_id))


def mark(username: str, signin: str, media_id: int) -> None:
    """This sign-in plays (or is about to play) this file on a channel."""
    key = _key(username, signin, media_id)
    _marks[key] = time.monotonic() + MARK_SECONDS
    _marks.move_to_end(key)
    while len(_marks) > _MARKS_MAX:
        _marks.popitem(last=False)


def clear(username: str, signin: str, media_id: int) -> None:
    """A normal Play of this file from this sign-in: from now on it saves as usual."""
    key = _key(username, signin, media_id)
    _marks.pop(key, None)
    _played.pop(key, None)


def played(username: str, signin: str, media_id: int) -> None:
    """A channel stream of this file started for this sign-in, so its mark is a real one (kept if a re-tune fails)."""
    key = _key(username, signin, media_id)
    _played[key] = None
    _played.move_to_end(key)
    while len(_played) > _MARKS_MAX:
        _played.popitem(last=False)


def refused(username: str, signin: str, media_id: int) -> None:
    """#257 follow-up (desk note 1): a channel's start was refused. Unless a channel stream of this file already
    started for this sign-in, the mark was only a look (``playback-info?channel=1``) or this ask's own: take it back,
    so a file the channel never played keeps no 6-hour mark."""
    if _key(username, signin, media_id) not in _played:
        _marks.pop(_key(username, signin, media_id), None)


def marked(username: str, signin: str, media_id: int) -> bool:
    """Does this sign-in play this file on a channel (so a place sent for it is not written)?"""
    key = _key(username, signin, media_id)
    until = _marks.get(key)
    if until is None:
        return False
    if time.monotonic() >= until:
        del _marks[key]
        return False
    return True


def started(session_id: str) -> None:
    """A channel started this stream session."""
    _sessions[session_id] = None
    _sessions.move_to_end(session_id)
    while len(_sessions) > _SESSIONS_MAX:
        _sessions.popitem(last=False)


def is_channel(session_id: str) -> bool:
    return session_id in _sessions


@contextmanager
def starting_channel() -> Iterator[None]:
    """Around a channel's own start: it may replace this screen's own stream, never another screen's."""
    token = _starting.set(True)
    try:
        yield
    finally:
        _starting.reset(token)


def starting() -> bool:
    return _starting.get()


@contextmanager
def ahead_channel() -> Iterator[None]:
    """Around a channel's start of its next title (``ahead``): it takes no stream's room, its own screen's included."""
    token = _ahead.set(True)
    try:
        yield
    finally:
        _ahead.reset(token)


def ahead() -> bool:
    return _ahead.get()


def ahead_started(session_id: str) -> None:
    """This session is a channel's next title, waiting for the current one to end."""
    _aheads[session_id] = None
    _aheads.move_to_end(session_id)
    while len(_aheads) > _SESSIONS_MAX:
        _aheads.popitem(last=False)


def is_ahead(session_id: str) -> bool:
    return session_id in _aheads


def ahead_ended(session_id: str) -> None:
    """A player asked this session for a fragment to play: from now on it is a channel stream like any other."""
    _aheads.pop(session_id, None)


def forget() -> None:
    """Tests: no marks, no channel sessions."""
    _marks.clear()
    _sessions.clear()
    _played.clear()
    _aheads.clear()
