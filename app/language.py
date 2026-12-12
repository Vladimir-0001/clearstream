"""Each account's language, and the one rule every player follows for audio and subtitles (day 28).

Owner, 2026-11-29: "it defaults to another language in audio and or subtitles"; "i should be able to set an account
language that everything attempts to default to". docs/PLAY-NOW.md "Day 28: subtitles" and the ROADMAP's lead
decisions of that day. The rule lives here only; the web and TV players read its answers from the server (``language``
in ``/api/auth/session``, ``audio_pick`` in playback-info, ``auto`` on the subtitle list). The Android app does not yet
(its own PR): until then it starts in the file's default soundtrack and keeps its own subtitle memory. A fresh start
only: a hand-off or a resume carries that playback's own audio and subtitles (``user_playback``, round 2).

- **Audio:** the account's language when the file has it (never a commentary), else the file's own default track,
  which is the original language in the releases this library holds.
- **Subtitles:** under audio in the account's language, only a forced track in that language (it translates a film's
  foreign lines). Under audio in another language, a full track in the account's language (the file's default among
  them first, then one that isn't SDH), else a forced one in that language, else an untagged forced one. A forced
  track in another language never comes on by itself (round 2, the lead).
- **Untagged tracks** take a language from their title ("English", "ENG 5.1", "Español"), else count as unknown, and
  an unknown track never matches.
"""

from __future__ import annotations

import re
import sqlite3
import weakref
from typing import Any

from app import subtitles

# Settings' short list (the codes the players' menus know), in the order shown.
CHOICES = ("en", "es", "fr", "de", "it", "pt", "nl", "sv", "da", "no", "fi", "pl", "ru", "tr", "ar", "he", "hi",
           "ja", "ko", "zh")
_COMMENTARY = re.compile(r"comment|kommentar|comentario|commento|komentarz", re.IGNORECASE)
# Day 30 (docs/UI.md "Day 30: Settings, one language"): an account's subtitle look, "<size>-<background>": size s, m
# or l, background none, shadow or box. None (never chosen) is the player's own look, m-shadow.
LOOK = r"^[sml]-(none|shadow|box)$"


# database -> {account: its (language, subtitle look) choices (None: none)}, read once. Keyed weakly by the database
# itself: an ``id(db)`` key aliased a new database that landed on a freed one's address (day 32).
_known: weakref.WeakKeyDictionary[Any, dict[str, tuple[str | None, str | None]]] = weakref.WeakKeyDictionary()


def _choices(db: Any, username: str) -> tuple[str | None, str | None] | None:
    """The account's row, remembered after the first read, so a player's start adds no SQLite read (a stalled root
    disk held sign-ins for seconds, day 6). Blocking on a miss; None when the database can't answer."""
    mine = _known.setdefault(db, {})
    if username not in mine:
        try:
            with db.connect() as conn:
                row = conn.execute("SELECT language, subtitle_look FROM user_language WHERE username = ?",
                                   (username,)).fetchone()
        except sqlite3.Error:
            # Round 2 (the desk's MAJOR 7): a locked or busy database never fails a player's start; the household's
            # language this once, and the account's read again next time (nothing is remembered).
            return None
        if len(mine) > 4096:
            mine.clear()
        # '' (the desk's review of #354): a look chosen before any language; the household's language still applies.
        mine[username] = (str(row["language"]) or None, row["subtitle_look"]) if row else (None, None)
    return mine[username]


def account(db: Any, username: str, household: str = "en") -> str:
    """The account's language: its own choice, else the household's."""
    return (_choices(db, username) or (None, None))[0] or household


def look(db: Any, username: str) -> str | None:
    """The account's subtitle look (``LOOK``), or None for the player's own."""
    return (_choices(db, username) or (None, None))[1]


def choose(db: Any, username: str, language: str | None, subtitle_look: str | None = None) -> None:
    """Keep the account's choices: a code from CHOICES, or None to keep the one it has (a look-only change never pins
    the household's language to an account that follows it); a look matching ``LOOK``, or None to keep the one it
    has. The caller checks."""
    with db.connect() as conn:
        conn.execute("INSERT INTO user_language(username, language, subtitle_look) VALUES(?, COALESCE(?, ''), ?) "
                     "ON CONFLICT(username) DO UPDATE SET language = COALESCE(?, language), "
                     "subtitle_look = COALESCE(excluded.subtitle_look, subtitle_look)",
                     (username, language, subtitle_look, language))
        row = conn.execute("SELECT language, subtitle_look FROM user_language WHERE username = ?",
                           (username,)).fetchone()
    _known.setdefault(db, {})[username] = (str(row["language"]) or None, row["subtitle_look"])


def forget(username: str) -> None:
    """An account removed (``Auth.delete_user`` deletes its row): a re-created name starts from the household's."""
    for mine in list(_known.values()):
        mine.pop(username, None)


def members(db: Any, usernames: list[str], household: str = "en") -> set[str]:
    """Every language the given accounts default to (Library health: which languages a file must have). A set: which
    account wants which is never said."""
    with db.connect() as conn:
        chosen = {str(r["username"]): str(r["language"]) for r in conn.execute(
            "SELECT username, language FROM user_language WHERE language != ''")}
    return {chosen.get(name, household) for name in usernames} or {household}


def of(language: object, title: object = None) -> str:
    """A track's language as a two-letter code where known: its tag, else a language named in its title, else ''."""
    tag = str(language or "").strip().lower()
    if tag and tag not in subtitles.UNKNOWN_TAGS:
        return subtitles._code(tag.split("-")[0].split("_")[0])
    return subtitles.from_title(title)


def pick_audio(audio: list[dict[str, Any]], language: str) -> int:
    """The index of the soundtrack to start in: the account's language (the file's default among them first, never a
    commentary), else the file's default track, else the first. Always an index of ``audio`` (0 for none)."""
    mine = [i for i, a in enumerate(audio) if of(a.get("language"), a.get("title")) == language
            and not _COMMENTARY.search(str(a.get("title") or ""))]
    default = next((i for i, a in enumerate(audio) if a.get("default")), 0)
    pick = next((i for i in mine if audio[i].get("default")), mine[0] if mine else default) if audio else 0
    return min(max(pick, 0), max(len(audio) - 1, 0))


def pick_subtitle(tracks: list[dict[str, Any]], audio_language: str, language: str) -> str | None:
    """The id of the subtitle track that comes on by itself, or None. ``tracks``: the subtitle list's text tracks
    (``language``, ``forced``, ``default``, ``label``); ``audio_language``: the soundtrack playing ('' unknown)."""
    mine = [t for t in tracks if t.get("language") == language and not t.get("unavailable")]
    forced = next((t for t in mine if t.get("forced")), None)
    if audio_language and audio_language != language:
        full = [t for t in mine if not t.get("forced") or t.get("default")]
        # Round 2 (lead): a forced track shows only in the account's language, or untagged under audio in another
        # language (it can only be translating that audio's foreign lines); a forced track in another language never.
        untagged = next((t for t in tracks if t.get("forced") and not t.get("language") and not t.get("unavailable")),
                        None)
        whole = [t for t in full if not t.get("forced")]  # round 3: a forced default never beats a full track
        pick = (next((t for t in whole if t.get("default")), None)
                or next((t for t in whole if "SDH" not in str(t.get("label") or "")), None)
                or (whole[0] if whole else None) or (full[0] if full else None) or forced or untagged)
        return str(pick["id"]) if pick else None
    return str(forced["id"]) if forced else None
