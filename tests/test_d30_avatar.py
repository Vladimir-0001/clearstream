"""Day 30 P0: choose your picture (docs/UI.md "Day 30 P0: choose your picture").

The owner: "LET ME CHANGE MY ICON IM THE GREEN GUY". Round 6's picture was made from the name (a colour and one of 4
faces), so nobody could change theirs. Each account now keeps its own pick ("face:hue") in table:user_avatar, set
by that account only, and in every identity answer. None means the picture from its name, as before (the web app
draws it; tests/d30_p0_avatar.cjs).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tests.test_accounts import create, member

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def test_a_member_sets_and_reads_their_own_picture_and_it_lasts(make_client: Any, settings: Any) -> None:
    admin = make_client(settings)
    from tests.conftest import login

    login(admin)
    create(admin, "kid")
    kid = member(admin, "kid")
    assert kid.get("/api/auth/session").json()["avatar"] is None, "never picked: the picture from the name"
    answer = kid.put("/api/auth/avatar", json={"avatar": "1:130"})
    assert answer.status_code == 200, answer.text
    assert answer.json()["avatar"] == "1:130"
    assert answer.json()["username"] == "kid"
    # Kept by the NAS: another sign-in (a reload, another screen) reads it.
    again = member(admin, "kid")
    assert again.get("/api/auth/session").json()["avatar"] == "1:130"
    assert kid.put("/api/auth/avatar", json={"avatar": "3:0", "username": "kid"}).json()["avatar"] == "3:0"
    assert kid.put("/api/auth/avatar", json={"avatar": "11:320"}).json()["avatar"] == "11:320"
    for bad in ("12:0", "-1:0", "4:10", "1:360", "1:-5", "green", "1:130;x", "", "01:30", "1:17", "0:129", "0:172", "1:152"):
        assert kid.put("/api/auth/avatar", json={"avatar": bad}).status_code == 422, bad


def test_every_frontend_picker_choice_is_accepted_by_api(make_client: Any, settings: Any) -> None:
    """Sync guard: every (face, hue) pair settings.js can send and every default hue in app.js
    must exist in index.html's sprite and be accepted (200) by PUT /api/auth/avatar."""
    settings_js = (STATIC / "settings.js").read_text()
    index_html = (STATIC / "index.html").read_text()
    app_js = (STATIC / "app.js").read_text()

    hues_match = re.search(r"const HUES = (\[.*?\]);", settings_js)
    faces_match = re.search(r"const FACES = (\[.*?\]);", settings_js)
    assert hues_match and faces_match, "settings.js must define HUES and FACES"
    hues = json.loads(hues_match.group(1))
    faces = json.loads(faces_match.group(1))
    assert len(faces) == 12, f"expected 12 unique icons, got {len(faces)}"
    assert len(hues) == 8, f"expected 8 colour swatches, got {len(hues)}"
    assert len(set(faces)) == len(faces), "icon labels must be unique"
    assert len({h for _, h in hues}) == len(hues), "hue values must be unique"

    for face_idx in range(len(faces)):
        assert f'<symbol id="i-face{face_idx}"' in index_html, f"missing #i-face{face_idx} in index.html"

    default_hues_match = re.search(r"function avatar\([\s\S]*?const hues = (\[.*?\]);", app_js)
    assert default_hues_match, "app.js avatar() must define default hues"
    default_hues = json.loads(default_hues_match.group(1))
    allowed_hues = {h for _, h in hues}
    assert set(default_hues) <= allowed_hues, f"app.js default hues {default_hues} not subset of {allowed_hues}"

    admin = make_client(settings)
    from tests.conftest import login

    login(admin)
    for face_idx in range(len(faces)):
        for _, hue in hues:
            value = f"{face_idx}:{hue}"
            res = admin.put("/api/auth/avatar", json={"avatar": value})
            assert res.status_code == 200, f"{value}: {res.status_code} {res.text}"
            assert res.json()["avatar"] == value


def test_nobody_sets_or_reads_another_accounts_picture(make_client: Any, settings: Any) -> None:
    admin = make_client(settings)
    from tests.conftest import login

    login(admin)
    create(admin, "kid")
    kid = member(admin, "kid")
    assert admin.put("/api/auth/avatar", json={"avatar": "2:215"}).status_code == 200
    # A member can't set someone else's, and an administrator can't either.
    refused = kid.put("/api/auth/avatar", json={"avatar": "0:0", "username": "admin"})
    assert refused.status_code == 403
    assert admin.put("/api/auth/avatar", json={"avatar": "0:0", "username": "kid"}).status_code == 403
    assert admin.get("/api/auth/session").json()["avatar"] == "2:215"
    assert kid.get("/api/auth/session").json()["avatar"] is None
    kid.headers.pop("X-CSRF-Token")
    assert kid.put("/api/auth/avatar", json={"avatar": "1:50"}).status_code in (401, 403)


def test_a_removed_account_takes_its_picture_with_it(make_client: Any, settings: Any) -> None:
    admin = make_client(settings)
    from tests.conftest import login

    login(admin)
    create(admin, "kid")
    kid = member(admin, "kid")
    assert kid.put("/api/auth/avatar", json={"avatar": "1:130"}).status_code == 200
    state = admin.app.state.cs  # type: ignore[attr-defined]
    state.auth.delete_user("kid")
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_avatar WHERE username = 'kid'").fetchone()[0] == 0
