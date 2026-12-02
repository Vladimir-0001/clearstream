"""Day 10 review fixes, security (docs/SECURITY.md "Day 10: PT-28 to PT-32", "Day 10 review fixes").

1. P1: day 9 moved every open browser to ``__Host-cs_session`` under its old token, so that token still counted as a
   lone plain ``cs_session`` over https (it was signed in before the switch): a member could copy his own ``__Host-``
   value and toss it as a plain ``Domain=`` cookie at a signed-out family browser, whose ``/api/auth/session`` then
   moved the session there. A session presented as ``__Host-`` over https is now marked (``sessions.host_seen_at``),
   and a marked or moved session is never again taken from a plain cookie.
2. P2: the move's new token was handed out once; an answer lost on the way (a Home Screen app backgrounded, a flaky
   link) left the browser with only the old plain cookie, refused at its next start. The new token is now derived from
   the old one (HMAC with a server key), so the old one, presented again, gets the same new token back until the new
   one has been seen, and for MOVE_GRACE_SECONDS after the move in any case. Never a second, different token.
3. P3: two tabs restored at once both send the old cookie; the second one gets the same new token, not a sign-in page.
"""

from __future__ import annotations

import hashlib
import threading

from fastapi.testclient import TestClient

from app import security
from tests.test_security_d9 import HOST, PLAIN, _before_the_switch, _new
from tests.test_security_d10 import _ask, _moved, _who


def _fresh(authed: TestClient) -> security.AuthService:
    """The same database under a new AuthService: what a restart of the app keeps (nothing in memory)."""
    cs = authed.app.state.cs
    return security.AuthService(cs.settings, cs.db)


# ----- 1. P1: a session seen as __Host- is never again a plain cookie


def test_p1_a_day9_moved_session_seen_as_host_is_refused_as_a_tossed_plain_cookie(authed, monkeypatch) -> None:
    """The reviewer's probe: after the switch, __Host-=old works; then cs_session=old was moved (admin) elsewhere."""
    old = authed.cookies.get(PLAIN)
    _before_the_switch(authed)
    # Day 9 moved this browser under the same token: it sends __Host-cs_session=<old> now, over https.
    assert _ask(authed.app, "/api/media", f"{HOST}={old}").status_code == 200
    # The member copies that value and tosses it as a plain Domain= cookie at a signed-out family browser.
    tossed = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert tossed.json()["authenticated"] is False, "before: authenticated as admin, moved into the victim's browser"
    assert not _new(tossed), "before: a new __Host- cookie for the victim's browser"
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 401, "before: 200"
    # Nobody is signed out: the browser that holds it as __Host- keeps working, also after a restart.
    assert _who(authed.app, f"{HOST}={old}") == "admin"
    assert _fresh(authed).get_session(old, legacy=True) is None, "the mark is in the database, not in memory"
    assert _fresh(authed).get_session(old) is not None


def test_p1_the_mark_also_holds_in_settling_several_plain_cookies(authed) -> None:
    old = authed.cookies.get(PLAIN)
    _before_the_switch(authed)
    assert _ask(authed.app, "/api/media", f"{HOST}={old}").status_code == 200
    digest = security._token_digest(old)
    assert authed.app.state.cs.auth._live([digest], legacy=True) == {digest: False}, "before: True"


def test_p1_the_moved_token_is_never_a_plain_cookie_even_before_it_is_seen(authed) -> None:
    """The new token is handed out only as __Host-: copied from the jar before any request, it still can't be tossed."""
    _, new, _ = _moved(authed)
    tossed = _ask(authed.app, "/api/auth/session", f"{PLAIN}={new}")
    assert tossed.json()["authenticated"] is False and not _new(tossed), "before: admin, and moved a second time"
    assert _who(authed.app, f"{HOST}={new}") == "admin"


def test_p1_plain_http_and_a_session_never_seen_as_host_are_unchanged(authed) -> None:
    """The LAN listener (plain http) marks nothing, and an unmoved pre-switch plain cookie still moves (day 9)."""
    old = authed.cookies.get(PLAIN)
    _before_the_switch(authed)
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}", base="http://testserver").status_code == 200
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 200, "a lone plain cookie over https"
    moved = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert moved.json()["authenticated"] is True and [n for n, _, _ in _new(moved)] == [HOST]


# ----- 2. P2: an answer lost on the way


def test_p2_a_lost_answer_gets_the_same_new_token_again_until_the_new_one_is_seen(authed, monkeypatch) -> None:
    monkeypatch.setattr(security, "MOVE_GRACE_SECONDS", 0.0)  # long after the move: the grace is over
    old, new, _ = _moved(authed)  # the answer never reached the browser: it still holds only the plain old cookie
    later = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert later.json()["authenticated"] is True, "before: signed out, a password sign-in for the family member"
    assert [(n, v) for n, v, _ in _new(later)] == [(HOST, new)], "the same new token, never a second one"
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 200
    # A restart in between (nothing in memory) changes nothing.
    monkeypatch.setattr(authed.app.state.cs, "auth", _fresh(authed))
    again = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert [(n, v) for n, v, _ in _new(again)] == [(HOST, new)], "before: signed out after a restart"
    # Once the new token is seen (the browser's next request), the old one is a toss: refused.
    assert _who(authed.app, f"{HOST}={new}") == "admin"
    after = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert after.json()["authenticated"] is False and not _new(after)
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 401
    assert _who(authed.app, f"{HOST}={new}") == "admin"


def test_p2_the_grace_after_the_new_token_is_seen_ends(authed, monkeypatch) -> None:
    """L1: a member's own browser moves, uses the new token, and tosses the old one: refused once the grace ends."""
    old, new, _ = _moved(authed)
    assert _who(authed.app, f"{HOST}={new}") == "admin"
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE sessions SET moved_at = moved_at - ?", (security.MOVE_GRACE_SECONDS + 1,))
    tossed = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert tossed.json()["authenticated"] is False and not _new(tossed)
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 401


def test_p2_the_new_token_is_unguessable_without_the_servers_key(authed) -> None:
    old, new, _ = _moved(authed)
    assert len(new) >= 43 and new != old
    assert authed.app.state.cs.db.get_setting(security._HOST_MOVE_KEY_KEY), "a server key, kept in the database"
    assert new not in {hashlib.sha256(old.encode()).hexdigest(), security._token_digest(old)}


# ----- 3. P3: two tabs restored at once


def test_p3_two_tabs_restored_at_once_both_stay_signed_in(authed) -> None:
    old, new, _ = _moved(authed)  # tab A moved it
    assert _who(authed.app, f"{HOST}={new}") == "admin"  # and tab A's next request already carried the new token
    tab_b = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")  # sent beside A's, answered after it
    assert tab_b.json()["authenticated"] is True, "before: signed out, the sign-in page"
    assert [(n, v) for n, v, _ in _new(tab_b)] == [(HOST, new)], "the same cookie: either answer may land last"


def test_p3_concurrent_moves_hand_out_one_token(authed) -> None:
    old = authed.cookies.get(PLAIN)
    _before_the_switch(authed)
    auth = authed.app.state.cs.auth
    got: list[str | None] = []
    start = threading.Barrier(4)

    def move() -> None:
        start.wait()
        got.append(auth.move_to_host(old))

    threads = [threading.Thread(target=move) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(got) == 4 and len(set(got)) == 1 and got[0] not in (None, old), f"before: one token, others None: {got}"
    assert auth.get_session(got[0]) is not None
