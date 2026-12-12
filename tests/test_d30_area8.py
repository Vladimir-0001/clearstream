"""Round 10 area 8, "Who's watching?" (docs/UI.md "Round 10, area 8"; the lead's card rule 9 for shared state).

Day 32 note: remembered accounts (docs/SECURITY.md "Day 32: remembered accounts") replaced the browser-storage list
below with the server's tiles from the browser's own cookie; the guarantee this file tests, that a member's answers
don't depend on another member, still holds and is tested again in tests/test_d32_remembered_accounts.py.

"Who's watching?" lists only the accounts that signed in on this device (the browser's own storage) and "Someone
else…"; the household's list stays the administrator's (docs/SECURITY.md "Day 28: Switch account"). It adds no server
state and no endpoint, so a member's server answers are identical whether or not another member signed in, picked a
picture or acted meanwhile. The privacy guard's cap is shrunk to 1 (as the downloads team's tests do).
"""

from __future__ import annotations

from typing import Any

from app.routers import torrents
from tests.test_accounts import create, member


def test_a_members_server_answers_are_the_same_whatever_another_member_does(make_client: Any, settings: Any,
                                                                            monkeypatch: Any) -> None:
    monkeypatch.setattr(torrents, "GUARD_CAP", 1)
    admin = make_client(settings)
    from tests.conftest import login

    login(admin)
    create(admin, "sbx-anna")
    create(admin, "sbx-ben")
    anna = member(admin, "sbx-anna")

    def seen(client: Any) -> list[bytes]:
        # Everything the account menu's server side is: the identity answer, without its per-session token.
        answer = client.get("/api/auth/session").json()
        answer.pop("csrf_token", None)
        return [repr(sorted(answer.items())).encode()]

    before = seen(anna)
    ben = member(admin, "sbx-ben")  # B signs in (on "the same device" is the browser's storage only: no server trace)
    assert ben.put("/api/auth/avatar", json={"avatar": "3:215"}).status_code == 200
    assert ben.put("/api/auth/language", json={"language": "fr"}).status_code == 200
    after = seen(anna)
    assert after == before, "member A's identity answer changed when member B signed in and acted"
    assert b"sbx-ben" not in after[0], "no other account's name reaches A"
