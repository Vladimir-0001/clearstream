"""#110, "Go back to where I fell asleep" (docs/EPISODES.md "#110: Go back to where I fell asleep").

A show played on by itself (Up next's autoplay) while nobody pressed anything, and the chain then ended with nobody
either: "Still watching?" came up and went unanswered. The account's Continue card offers "Go back to 9:14 PM · E3",
the place of the last press, about RESUME_BACK earlier. A chain that simply stopped (the TV turned off with its remote,
the app closed) is no sign of sleep: an episode that played on is often watched awake, so it offers nothing.

The players send one optional field with a progress save, ``awake: {ago, chain, asked}``: the seconds from the last
press in the player to the moment of the point, how many episodes started by themselves since, and ``asked`` once
"Still watching?" is on screen. Nothing else is collected: the server keeps a time and a place per account
(``user_awake``), two rows at most:

* row ``offered`` 0 follows the viewing: the place and time of the last press, how many episodes played on since and
  when the last of them was saved. A press anywhere in the player (pause, close, Back, a menu) moves it to that
  moment, so a chain that ended with a press is never offered: they were awake.
* row ``offered`` 1 is the offer, made from row 0 once its chain (one or more autoplays) reached an unanswered
  "Still watching?" (``asked``) and ended quietly: the next save came QUIET or more later, or ``GET /api/playback``
  asks QUIET or more after the last save.

An offer ends when "Go back" is used (``DELETE /api/playback/fell-asleep``), after REAL_WATCH of pressed-in viewing,
when the card of its show is hidden, after KEEP, and with the account. The notes run in one background thread
(``_writer``), so a save never waits for them; a note that fails costs only the offer.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

log = logging.getLogger(__name__)

QUIET = 600.0  # seconds without a save after an autoplayed episode: the chain ended with nobody there
REAL_WATCH = 600.0  # seconds of pressed-in viewing after waking: the offer was passed by
KEEP = 7 * 86400.0  # an offer older than a week is no longer "last night"
RESUME_BACK = 10.0  # "Go back" starts this much before the press, never below 0
SAME_PLACE = 60.0  # a card already within this of the place offers nothing
FRESH = 60.0  # a row's ``last_at`` is written again only once it is this old (the quiet check allows for it)
SAME_PRESS = 5.0  # two saves naming a press this close name the same press (rounding, clock calibration)
MAX_AGO = int(KEEP)
MAX_CHAIN = 1000

_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="asleep")


def note(state: Any, username: str, generation: int | None, media_id: int, position: float, at: float,
         ago: int, chain: int, asked: bool = False) -> None:
    """A save's ``awake`` field (``routers/playback.save``), noted in the background in arrival order."""
    _writer.submit(_safe_note, state, username, generation, media_id, position, at, ago, chain, asked)


def settle(timeout: float = 5.0) -> None:
    """Wait for the notes sent so far (tests)."""
    _writer.submit(lambda: None).result(timeout)


def _safe_note(*args: Any) -> None:
    try:
        _note(*args)
    except Exception:  # noqa: BLE001 - a busy or failing database costs only the offer
        log.info("could not note a save for Go back", exc_info=True)


def _rows(conn: Any, username: str) -> dict[int, Any]:
    return {int(r["offered"]): r for r in conn.execute("SELECT * FROM user_awake WHERE username=?", (username,))}


def _note(state: Any, username: str, generation: int | None, media_id: int, position: float, at: float,
          ago: int, chain: int, asked: bool = False) -> None:
    ago, chain = max(0, min(int(ago), MAX_AGO)), max(0, min(int(chain), MAX_CHAIN))
    asked = bool(asked) and chain >= 1  # the question follows an autoplay
    pressed = at - ago
    with state.db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # A save let in before its account was removed and made again never writes the new account's row (as
        # watch.note_played_again); the administrator has no ``users`` row.
        if generation is not None and username != state.settings.admin_username and conn.execute(
                "SELECT 1 FROM users WHERE username=? AND generation=?", (username, generation)).fetchone() is None:
            conn.execute("COMMIT")
            return
        rows = _rows(conn, username)
        follow, offer = rows.get(0), rows.get(1)
        if follow is not None and at < follow["last_at"] - SAME_PRESS:
            conn.execute("COMMIT")  # an older point sent late (a replayed exit point): the viewing moved on
            return
        if offer is not None and at - offer["pressed_at"] >= KEEP:
            conn.execute("DELETE FROM user_awake WHERE username=? AND offered=1", (username,))
            offer = None
        # The chain followed ended with nobody there ("Still watching?" unanswered): the first press after it comes
        # QUIET or more later.
        if (follow is not None and chain == 0 and _asleep(follow) and at - follow["last_at"] >= QUIET):
            conn.execute("DELETE FROM user_awake WHERE username=? AND offered=1", (username,))
            conn.execute("UPDATE user_awake SET offered=1, woke_at=NULL WHERE username=? AND offered=0", (username,))
            offer, follow = conn.execute("SELECT * FROM user_awake WHERE username=? AND offered=1",
                                         (username,)).fetchone(), None
        if offer is not None and chain == 0:
            # Awake again: REAL_WATCH of viewing without a QUIET gap passes the offer by.
            if offer["woke_at"] is None or at - offer["last_at"] >= QUIET:
                conn.execute("UPDATE user_awake SET woke_at=?, last_at=? WHERE username=? AND offered=1",
                             (at, at, username))
            elif at - offer["woke_at"] >= REAL_WATCH:
                conn.execute("DELETE FROM user_awake WHERE username=? AND offered=1", (username,))
            elif at - offer["last_at"] >= FRESH:
                conn.execute("UPDATE user_awake SET last_at=? WHERE username=? AND offered=1", (at, username))
        if chain == 0:
            # Played since a press in this file: the press was ``ago`` seconds of playing back.
            spot = max(0.0, position - ago)
            if (follow is None or follow["chain"] != 0 or follow["media_id"] != media_id
                    or abs(follow["pressed_at"] - pressed) > SAME_PRESS):
                _follow(conn, username, media_id, spot, pressed, 0, at)
            elif at - follow["last_at"] >= FRESH:
                conn.execute("UPDATE user_awake SET last_at=? WHERE username=? AND offered=0", (at, username))
        elif follow is None or abs(follow["pressed_at"] - pressed) > SAME_PRESS:
            # A chain whose press this server never saw (an older app, a lost save): its place isn't known.
            _follow(conn, username, None, None, pressed, chain, at, media_id, asked)
        elif (follow["chain"] != chain or follow["end_media_id"] != media_id or (asked and not follow["asked"])
              or at - follow["last_at"] >= FRESH):
            # Once asked, the chain stays asked (a save sent late, from before the question, never takes it back).
            conn.execute("UPDATE user_awake SET chain=?, end_media_id=?, last_at=?, asked=MAX(asked, ?) "
                         "WHERE username=? AND offered=0", (chain, media_id, at, int(asked), username))
        conn.execute("COMMIT")


def _asleep(follow: Any) -> bool:
    """Row 0 names a known place and its chain reached an unanswered "Still watching?"."""
    return follow["chain"] >= 1 and bool(follow["asked"]) and follow["media_id"] is not None


def _follow(conn: Any, username: str, media_id: int | None, spot: float | None, pressed: float, chain: int,
            at: float, end: int | None = None, asked: bool = False) -> None:
    conn.execute("INSERT OR REPLACE INTO user_awake(username, offered, media_id, position, pressed_at, chain, last_at, "
                 "end_media_id, asked) VALUES(?, 0, ?, ?, ?, ?, ?, ?, ?)",
                 (username, media_id, spot, pressed, chain, at, media_id if end is None else end, int(asked)))


def offer(state: Any, username: str, now: float | None = None) -> dict[str, Any] | None:
    """The account's offer, ``{media_id, position, pressed_at}``, or None. A followed chain that reached an unanswered
    "Still watching?" counts once QUIET has passed since its last save (the next press makes it the stored offer)."""
    now = time.time() if now is None else now
    with state.db.connect() as conn:
        rows = _rows(conn, username)
    follow, made = rows.get(0), rows.get(1)
    found = follow if (follow is not None and _asleep(follow) and now - follow["last_at"] >= QUIET) else made
    if found is None or found["media_id"] is None or now - found["pressed_at"] >= KEEP:
        return None
    return {"media_id": int(found["media_id"]), "position": float(found["position"] or 0.0),
            "pressed_at": float(found["pressed_at"]), "end_media_id": found["end_media_id"]}


def clear(state: Any, username: str, media_id: int | None = None) -> None:
    """"Go back" used (``media_id`` None): the account's rows go. A card hidden: the rows naming that file go."""
    with state.db.connect() as conn:
        if media_id is None:
            conn.execute("DELETE FROM user_awake WHERE username=?", (username,))
        else:
            conn.execute("DELETE FROM user_awake WHERE username=? AND (media_id=? OR end_media_id=?)",
                         (username, media_id, media_id))
