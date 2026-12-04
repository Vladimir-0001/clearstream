"""Day 30 P0: choose your picture (docs/UI.md "Day 30 P0: choose your picture").

The owner: "LET ME CHANGE MY ICON IM THE GREEN GUY". Round 6's picture was made from the name (a colour and one of 4
faces), so nobody could change theirs. Each account now keeps its own pick ("face:hue") in table:user_avatar, set
by that account only, and in every identity answer. None means the picture from its name, as before (the web app
draws it; tests/d30_p0_avatar.cjs).
"""

from __future__ import annotations

from typing import Any

from tests.test_accounts import create, member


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
    for bad in ("4:10", "1:360", "1:-5", "green", "1:130;x", "", "01:30", "1:17", "0:129"):
        assert kid.put("/api/auth/avatar", json={"avatar": bad}).status_code == 422, bad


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
