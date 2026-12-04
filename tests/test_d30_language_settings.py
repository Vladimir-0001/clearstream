"""Day 30: Settings' "Language & subtitles" card (docs/UI.md "Day 30: Settings, one language").

Owner, day 28: "i should be able to set an account language that everything attempts to default to"; "it defaults to
another language in audio and or subtitles"; "more robust subtitles that don't look as gross". The audit of
2026-12-03 found no subtitle look controls anywhere. Fixtures only, never a real title.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from app import language
from app.db import Database
from app.routers import media
from tests.conftest import login
from tests.test_accounts import create, member


def test_the_subtitle_look_is_the_account_s_and_round_trips(make_client: Any, settings: Any) -> None:
    """Fails before: the look is kept by the NAS for the account, comes back on every identity answer, and a
    language-only change keeps it."""
    admin = make_client(settings)
    login(admin)
    assert admin.get("/api/auth/session").json()["subtitle_look"] is None, "never chosen: the player's own look"
    answer = admin.put("/api/auth/language", json={"language": "en", "subtitle_look": "l-box"}).json()
    assert answer["subtitle_look"] == "l-box"
    assert admin.get("/api/auth/session").json()["subtitle_look"] == "l-box"
    assert admin.put("/api/auth/language", json={"language": "fr"}).json()["subtitle_look"] == "l-box"
    session = admin.get("/api/auth/session").json()
    assert (session["language"], session["subtitle_look"]) == ("fr", "l-box")
    language.forget(settings.admin_username)  # as after a restart: read from the database again
    assert admin.get("/api/auth/session").json()["subtitle_look"] == "l-box"


def test_a_look_outside_the_choices_is_refused(make_client: Any, settings: Any) -> None:
    admin = make_client(settings)
    login(admin)
    for bad in ("xl-box", "m-glow", "m-box;", "", "M-BOX"):
        assert admin.put("/api/auth/language", json={"language": "en", "subtitle_look": bad}).status_code == 422, bad
    assert admin.get("/api/auth/session").json()["subtitle_look"] is None


def test_b_never_sees_or_changes_a_s_subtitle_look(make_client: Any, settings: Any) -> None:
    """table:user_language (now with the look) stays per account."""
    admin = make_client(settings)
    login(admin)
    create(admin, "kid")
    kid = member(admin, "kid")
    assert admin.put("/api/auth/language", json={"language": "en", "subtitle_look": "s-none"}).status_code == 200
    assert kid.get("/api/auth/session").json()["subtitle_look"] is None
    assert kid.put("/api/auth/language", json={"language": "es", "subtitle_look": "l-box"}).status_code == 200
    assert admin.get("/api/auth/session").json()["subtitle_look"] == "s-none"
    assert kid.get("/api/auth/session").json()["subtitle_look"] == "l-box"


def test_a_database_from_before_day_30_gains_the_column_and_keeps_its_languages(tmp_path: Path) -> None:
    """Fails before: an existing user_language table (day 28's two columns) is upgraded in place."""
    path = tmp_path / "old.db"
    import sqlite3

    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE user_language (username TEXT PRIMARY KEY, language TEXT NOT NULL)")
        conn.execute("INSERT INTO user_language VALUES ('viewer', 'es')")
    db = Database(path)
    db.initialize("admin")
    language.forget("viewer")
    assert language.account(db, "viewer") == "es"
    assert language.look(db, "viewer") is None
    language.choose(db, "viewer", "es", "m-box")
    language.forget("viewer")
    assert (language.account(db, "viewer"), language.look(db, "viewer")) == ("es", "m-box")


# ----- the account language drives the next Play (guards: day 28's rule, unchanged; BRIEFS.md area 4 acceptance)

ENG_FRE = [{"index": 1, "language": "eng", "title": "", "default": True},
           {"index": 2, "language": "fre", "title": "", "default": False}]
SUBS = [{"id": "e1", "language": "en", "forced": False, "default": False, "label": "English"},
        {"id": "e2", "language": "fr", "forced": False, "default": False, "label": "French"}]


def test_guard_changing_the_language_changes_the_tracks_picked_at_the_next_play(make_client: Any,
                                                                                settings: Any) -> None:
    admin = make_client(settings)
    login(admin)
    state, who = admin.app.state.cs, settings.admin_username

    def picks() -> tuple[int, dict[str, str]]:
        info = asyncio.run(media._language_choice(state, who, ENG_FRE))
        marks = {t["id"]: t["auto"] for t in media._auto(SUBS, info["language"]) if "auto" in t}
        return info["audio_pick"], marks

    assert picks()[0] == 0, "English account: the English soundtrack"
    assert admin.put("/api/auth/language", json={"language": "fr", "subtitle_look": "m-box"}).status_code == 200
    audio, marks = picks()
    assert audio == 1, "French account: the French soundtrack, the next Play"
    assert marks.get("e2") == "other", "French subtitles come on under audio in another language"
    assert "e1" not in marks


def test_guard_a_file_with_one_soundtrack_still_plays_it(make_client: Any, settings: Any) -> None:
    admin = make_client(settings)
    login(admin)
    admin.put("/api/auth/language", json={"language": "fr"})
    info = asyncio.run(media._language_choice(admin.app.state.cs, settings.admin_username,
                                              [{"index": 1, "language": "eng", "default": True}]))
    assert info["audio_pick"] == 0
    assert asyncio.run(media._language_choice(admin.app.state.cs, settings.admin_username, []))["audio_pick"] == 0


def test_a_look_alone_never_pins_the_household_s_language(make_client: Any, settings: Any) -> None:
    """The desk's review of #354. Fails before: a look-only change had to send a language, so an account that follows
    the household's language was pinned to it (and a household language outside the list refused every look)."""
    admin = make_client(settings)
    login(admin)
    state, who = admin.app.state.cs, settings.admin_username
    assert admin.put("/api/auth/language", json={}).status_code == 422, "nothing to keep"
    answer = admin.put("/api/auth/language", json={"subtitle_look": "l-box"})
    assert answer.status_code == 200
    assert (answer.json()["language"], answer.json()["subtitle_look"]) == (settings.household_language, "l-box")
    language.forget(who)  # as after a restart: read from the database again
    assert language.account(state.db, who, "de") == "de", "still follows the household's language"
    assert language.members(state.db, [who], "de") == {"de"}
    assert admin.get("/api/auth/session").json()["subtitle_look"] == "l-box"
    assert admin.put("/api/auth/language", json={"language": "fr"}).json()["subtitle_look"] == "l-box"
    assert admin.put("/api/auth/language", json={"subtitle_look": "s-none"}).json()["language"] == "fr", "kept"
    language.forget(who)
    assert (language.account(state.db, who, "de"), language.look(state.db, who)) == ("fr", "s-none")
