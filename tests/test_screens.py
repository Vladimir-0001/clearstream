"""Static Play on: ``POST /api/screens`` (app/routers/screens.py, docs/SCREENS-API.md).

A member's open screens long-poll ``listen``; another screen of the same member lists them and sends ``open`` (idle
screens only) or ``pause``/``resume``/``back``/``forward`` (the player the screen reports); the target acks and the
sender gets its answer. Nothing crosses members, nothing outlives its few seconds."""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.routers import screens as screens_mod
from app.routers.screens import relay
from tests.conftest import ADMIN_PASSWORD
from tests.helpers import AppRequests, on_app_loop, screen, until

MEMBER, MEMBER_PASSWORD = "cousin", "a-long-member-password-1"
MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
URL = "/api/screens"


def sid() -> str:
    return secrets.token_hex(16)


@pytest.fixture
def client(make_client: Callable[[Settings], TestClient], settings: Settings) -> TestClient:
    client = make_client(settings)
    client.app.state.cs.auth.create_user(MEMBER, MEMBER_PASSWORD)
    return client


def signed_in(client: TestClient, username: str = "admin", password: str = ADMIN_PASSWORD,
              ua: str | None = None) -> TestClient:
    other = screen(client, headers={"User-Agent": ua} if ua else None)
    resp = other.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    other.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return other


def listen(page: str, *, media: int | None = None, position: float = 0.0, paused: bool = True,
           play: str | None = None, tv: bool = False) -> dict[str, Any]:
    return {"screen": page, "action": "listen", "tv": tv, "media": media, "position": position, "paused": paused,
            "play": play}


def end(client: TestClient, page: str) -> None:
    """The page's open listen ends now, as its hold running out would (a test can't wait the real 12 s)."""
    relay(client.app.state.cs).screens[page].waiter.set_result({})


def waiting(client: TestClient, page: str) -> Callable[[], bool]:
    def check() -> bool:
        found = relay(client.app.state.cs).screens.get(page)
        return found is not None and found.waiter is not None and not found.waiter.done()
    return check


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(screens_mod, "LISTEN_IDLE", 0.3)
    monkeypatch.setattr(screens_mod, "LISTEN_PLAYING", 0.3)
    monkeypatch.setattr(screens_mod, "ACK_TIMEOUT", 1.0)
    monkeypatch.setattr(screens_mod, "LIVE_GRACE", 0.2)


def test_two_screens_of_one_member_hand_playback_over(client: TestClient) -> None:
    laptop, tv = signed_in(client, ua=MAC), signed_in(client)
    lap_id, tv_id, play = sid(), sid(), sid()

    async def scenario(r: AppRequests) -> None:
        waits = r.start("POST", URL, json=listen(tv_id, tv=True), as_=tv)
        await until(waiting(client, tv_id))
        listed = await r.post(URL, json={"screen": lap_id, "action": "list"}, as_=laptop)
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert len(body["self"]) == 32 and body["self"] != lap_id
        assert [(s["name"], s["media"], s["play"]) for s in body["screens"]] == [("TV", None, None)]
        target = body["screens"][0]["id"]
        assert target != tv_id and tv_id not in listed.text and lap_id not in listed.text, "private ids never echo"

        sent = r.start("POST", URL, json={"screen": lap_id, "action": "open", "target": target, "media": 7,
                                          "position": 120.5, "play": None}, as_=laptop)
        got = (await waits).json()
        assert got == {"action": "open", "receipt": got["receipt"], "media": 7, "position": 120.5, "play": None}
        acked = await r.post(URL, json={"screen": tv_id, "action": "ack", "receipt": got["receipt"], "ok": True,
                                        "position": 120.5}, as_=tv)
        assert (acked.status_code, acked.json()) == (200, {})
        done = await sent
        assert (done.status_code, done.json()) == (200, {"ok": True, "position": 120.5})

        # Now playing: the laptop sees the player and pauses it.
        waits = r.start("POST", URL, json=listen(tv_id, tv=True, media=7, position=125.0, paused=False, play=play),
                        as_=tv)
        await until(waiting(client, tv_id))
        listed = (await r.post(URL, json={"screen": lap_id, "action": "list"}, as_=laptop)).json()
        assert [(s["id"], s["media"], s["position"], s["paused"], s["play"]) for s in listed["screens"]] == [
            (target, 7, 125.0, False, play)]
        sent = r.start("POST", URL, json={"screen": lap_id, "action": "pause", "target": target, "media": 7,
                                          "play": play}, as_=laptop)
        got = (await waits).json()
        assert (got["action"], got["media"], got["position"], got["play"]) == ("pause", 7, 125.0, play)
        assert (await r.post(URL, json={"screen": tv_id, "action": "ack", "receipt": got["receipt"], "ok": True,
                                        "position": 126.25}, as_=tv)).status_code == 200
        assert (await sent).json() == {"ok": True, "position": 126.25}
        listed = (await r.post(URL, json={"screen": lap_id, "action": "list"}, as_=laptop)).json()
        assert [(s["position"], s["paused"]) for s in listed["screens"]] == [(126.25, True)]

        # The TV sees the laptop only while the laptop listens.
        assert (await r.post(URL, json={"screen": tv_id, "action": "list"}, as_=tv)).json()["screens"] == []
        lap_waits = r.start("POST", URL, json=listen(lap_id), as_=laptop)
        await until(waiting(client, lap_id))
        seen = (await r.post(URL, json={"screen": tv_id, "action": "list"}, as_=tv)).json()
        assert [(s["id"], s["name"]) for s in seen["screens"]] == [(listed["self"], "Mac")]
        end(client, lap_id)
        assert (await lap_waits).json() == {}

    on_app_loop(client, scenario)


def test_another_member_and_the_administrator_see_and_reach_nothing_of_each_other(client: TestClient) -> None:
    admin, cousin = signed_in(client, ua=MAC), signed_in(client, MEMBER, MEMBER_PASSWORD, ua=MAC)
    admin_id, cousin_id, cousin_other = sid(), sid(), sid()

    async def scenario(r: AppRequests) -> None:
        cousin_waits = r.start("POST", URL, json=listen(cousin_id), as_=cousin)
        admin_waits = r.start("POST", URL, json=listen(admin_id), as_=admin)
        await until(waiting(client, cousin_id))
        await until(waiting(client, admin_id))
        mine = (await r.post(URL, json={"screen": cousin_other, "action": "list"}, as_=cousin)).json()
        cousin_public = next(s["id"] for s in mine["screens"])
        assert len(mine["screens"]) == 1
        theirs = (await r.post(URL, json={"screen": sid(), "action": "list"}, as_=admin)).json()
        assert len(theirs["screens"]) == 1
        assert cousin_public not in json.dumps(theirs)
        refused = await r.post(URL, json={"screen": sid(), "action": "open", "target": cousin_public, "media": 3,
                                          "position": 0, "play": None}, as_=admin)
        assert (refused.status_code, refused.json()["detail"]) == (404, "screen_gone"), "same answer as no screen"
        # Another member can't use a screen id another sign-in made, nor ack for it.
        taken = await r.post(URL, json=listen(cousin_id), as_=admin)
        assert (taken.status_code, taken.json()["detail"]) == (409, "screen_taken")
        assert (await r.post(URL, json={"screen": cousin_id, "action": "list"}, as_=admin)).status_code == 409
        end(client, cousin_id)
        end(client, admin_id)
        assert (await cousin_waits).json() == {} and (await admin_waits).json() == {}

    on_app_loop(client, scenario)


def test_signed_out_and_without_the_csrf_header_is_refused(client: TestClient) -> None:
    anon = screen(client)
    assert anon.post(URL, json={"screen": sid(), "action": "list"}).status_code == 401
    page = signed_in(client)
    page.headers.pop("X-CSRF-Token")
    assert page.post(URL, json={"screen": sid(), "action": "list"}).status_code == 403
    assert relay(client.app.state.cs).screens == {}


@pytest.mark.parametrize("body", [
    {"action": "list"},
    {"screen": "A" * 32, "action": "list"},
    {"screen": "a" * 31, "action": "list"},
    {"screen": "g" * 32, "action": "list"},
    {"screen": "a" * 32},
    {"screen": "a" * 32, "action": "shout"},
    {"screen": "a" * 32, "action": "listen", "position": 0, "paused": True},
    {"screen": "a" * 32, "action": "listen", "tv": "yes", "position": 0, "paused": True},
    {"screen": "a" * 32, "action": "listen", "tv": False, "position": -1, "paused": True},
    {"screen": "a" * 32, "action": "listen", "tv": False, "position": "3", "paused": True},
    {"screen": "a" * 32, "action": "listen", "tv": False, "position": 1e9, "paused": True},
    {"screen": "a" * 32, "action": "listen", "tv": False, "position": 0, "paused": True, "play": "b" * 32},
    {"screen": "a" * 32, "action": "open", "target": "b" * 32, "media": 0, "position": 0},
    {"screen": "a" * 32, "action": "open", "target": "b" * 32, "media": True, "position": 0},
    {"screen": "a" * 32, "action": "open", "target": "b" * 32, "media": "5", "position": 0},
    {"screen": "a" * 32, "action": "open", "target": "b" * 32, "media": 5, "position": 0, "play": "c" * 32},
    {"screen": "a" * 32, "action": "open", "target": "B" * 32, "media": 5, "position": 0},
    {"screen": "a" * 32, "action": "pause", "target": "b" * 32, "media": 5},
    {"screen": "a" * 32, "action": "ack", "ok": True, "position": 0},
    {"screen": "a" * 32, "action": "ack", "receipt": "c" * 32, "ok": 1, "position": 0},
])
def test_bad_input_is_422(client: TestClient, body: dict[str, Any]) -> None:
    page = signed_in(client)
    resp = page.post(URL, json=body)
    assert resp.status_code == 422, resp.text


def test_a_non_finite_position_is_422(client: TestClient) -> None:
    page = signed_in(client)
    raw = '{"screen": "' + sid() + '", "action": "listen", "tv": false, "position": NaN, "paused": true}'
    resp = page.post(URL, content=raw, headers={"Content-Type": "application/json"})
    assert resp.status_code == 422, resp.text


def test_self_busy_stale_and_absent_targets_are_refused(client: TestClient) -> None:
    laptop, tv = signed_in(client), signed_in(client)
    lap_id, tv_id, play = sid(), sid(), sid()

    async def scenario(r: AppRequests) -> None:
        tv_waits = r.start("POST", URL, json=listen(tv_id, media=7, position=50, paused=False, play=play), as_=tv)
        lap_waits = r.start("POST", URL, json=listen(lap_id), as_=laptop)
        await until(waiting(client, tv_id))
        await until(waiting(client, lap_id))
        me = (await r.post(URL, json={"screen": lap_id, "action": "list"}, as_=laptop)).json()
        target = me["screens"][0]["id"]

        async def send(body: dict[str, Any]) -> tuple[int, str]:
            resp = await r.post(URL, json={"screen": lap_id, **body}, as_=laptop)
            return resp.status_code, resp.json().get("detail", "")

        assert await send({"action": "pause", "target": me["self"], "media": 1, "play": sid()}) == (409, "self")
        assert await send({"action": "open", "target": me["self"], "media": 1, "position": 0}) == (409, "self")
        assert await send({"action": "open", "target": target, "media": 8, "position": 0}) == (409, "busy")
        assert await send({"action": "pause", "target": target, "media": 7, "play": sid()}) == (409, "stale")
        assert await send({"action": "resume", "target": target, "media": 6, "play": play}) == (409, "stale")
        assert await send({"action": "back", "target": sid(), "media": 7, "play": play}) == (404, "screen_gone")
        assert relay(client.app.state.cs).receipts == {}, "a refused command never waits"
        end(client, tv_id)
        end(client, lap_id)
        assert (await tv_waits).json() == {} and (await lap_waits).json() == {}

    on_app_loop(client, scenario)


def test_declined_ack_answers_409_and_only_the_target_may_ack(client: TestClient) -> None:
    laptop, tv = signed_in(client), signed_in(client)
    lap_id, tv_id, play = sid(), sid(), sid()

    async def scenario(r: AppRequests) -> None:
        waits = r.start("POST", URL, json=listen(tv_id, media=7, position=50, paused=False, play=play), as_=tv)
        await until(waiting(client, tv_id))
        target = (await r.post(URL, json={"screen": lap_id, "action": "list"}, as_=laptop)).json()["screens"][0]["id"]
        sent = r.start("POST", URL, json={"screen": lap_id, "action": "forward", "target": target, "media": 7,
                                          "play": play}, as_=laptop)
        got = (await waits).json()
        assert got["action"] == "forward"
        # Neither the sender nor a stranger screen of the same member can answer for the TV.
        for page in (lap_id, sid()):
            wrong = await r.post(URL, json={"screen": page, "action": "ack", "receipt": got["receipt"], "ok": True,
                                            "position": 1}, as_=laptop)
            assert (wrong.status_code, wrong.json()["detail"]) == (409, "stale")
        busy = await r.post(URL, json={"screen": lap_id, "action": "back", "target": target, "media": 7,
                                       "play": play}, as_=laptop)
        assert (busy.status_code, busy.json()["detail"]) == (409, "busy"), "one command in flight per screen"
        no = await r.post(URL, json={"screen": tv_id, "action": "ack", "receipt": got["receipt"], "ok": False,
                                     "position": 50}, as_=tv)
        assert no.status_code == 200
        refused = await sent
        assert (refused.status_code, refused.json()["detail"]) == (409, "declined")
        again = await r.post(URL, json={"screen": tv_id, "action": "ack", "receipt": got["receipt"], "ok": True,
                                        "position": 50}, as_=tv)
        assert (again.status_code, again.json()["detail"]) == (409, "stale"), "a receipt answers once"

    on_app_loop(client, scenario)


def test_an_unacked_command_times_out_504_and_nothing_lingers(client: TestClient, quick: None,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(screens_mod, "LISTEN_IDLE", 1.0)
    laptop, tv = signed_in(client), signed_in(client)
    lap_id, tv_id = sid(), sid()
    hub = relay(client.app.state.cs)

    async def scenario(r: AppRequests) -> None:
        waits = r.start("POST", URL, json=listen(tv_id), as_=tv)
        await until(waiting(client, tv_id))
        target = (await r.post(URL, json={"screen": lap_id, "action": "list"}, as_=laptop)).json()["screens"][0]["id"]
        sent = r.start("POST", URL, json={"screen": lap_id, "action": "open", "target": target, "media": 4,
                                          "position": 0, "play": None}, as_=laptop)
        got = (await waits).json()
        timed_out = await sent
        assert (timed_out.status_code, timed_out.json()["detail"]) == (504, "no_answer")
        late = await r.post(URL, json={"screen": tv_id, "action": "ack", "receipt": got["receipt"], "ok": True,
                                       "position": 0}, as_=tv)
        assert (late.status_code, late.json()["detail"]) == (409, "stale")
        assert (await r.post(URL, json=listen(tv_id), as_=tv)).json() == {}, "never redelivered"
        await asyncio.sleep(screens_mod.LIVE_GRACE + 0.1)
        listed = (await r.post(URL, json={"screen": lap_id, "action": "list"}, as_=laptop)).json()
        assert listed["screens"] == []
        assert hub.screens == {} and hub.receipts == {}
        gone = await r.post(URL, json={"screen": lap_id, "action": "open", "target": target, "media": 4,
                                       "position": 0, "play": None}, as_=laptop)
        assert gone.status_code == 404

    on_app_loop(client, scenario)


def test_a_command_between_two_listens_goes_to_the_next_one_within_the_window(client: TestClient) -> None:
    laptop, tv = signed_in(client), signed_in(client)
    lap_id, tv_id = sid(), sid()
    hub = relay(client.app.state.cs)

    async def scenario(r: AppRequests) -> None:
        first = r.start("POST", URL, json=listen(tv_id), as_=tv)
        await until(waiting(client, tv_id))
        target = (await r.post(URL, json={"screen": lap_id, "action": "list"}, as_=laptop)).json()["screens"][0]["id"]
        end(client, tv_id)  # the TV is between two polls now
        assert (await first).json() == {}
        assert hub.screens[tv_id].waiter is None
        sent = r.start("POST", URL, json={"screen": lap_id, "action": "open", "target": target, "media": 9,
                                          "position": 3.5, "play": None}, as_=laptop)
        await until(lambda: hub.screens[tv_id].pending is not None)
        got = (await r.post(URL, json=listen(tv_id), as_=tv)).json()
        assert (got["action"], got["media"], got["position"], got["play"]) == ("open", 9, 3.5, None)
        await r.post(URL, json={"screen": tv_id, "action": "ack", "receipt": got["receipt"], "ok": True,
                                "position": 3.5}, as_=tv)
        assert (await sent).json() == {"ok": True, "position": 3.5}

    on_app_loop(client, scenario)


def test_an_idle_listen_answers_empty_after_its_hold(client: TestClient, quick: None) -> None:
    tv = signed_in(client)
    resp = tv.post(URL, json=listen(sid(), tv=True))
    assert (resp.status_code, resp.json()) == (200, {})


def test_names_are_generic_and_numbered_never_the_raw_sign_in(client: TestClient) -> None:
    one, two, viewer = signed_in(client, ua=MAC), signed_in(client, ua=MAC), signed_in(client)
    ids = [sid(), sid()]

    async def scenario(r: AppRequests) -> None:
        tasks = [r.start("POST", URL, json=listen(ids[0]), as_=one)]
        await until(waiting(client, ids[0]))
        tasks.append(r.start("POST", URL, json=listen(ids[1]), as_=two))
        await until(waiting(client, ids[1]))
        listed = await r.post(URL, json={"screen": sid(), "action": "list"}, as_=viewer)
        assert [s["name"] for s in listed.json()["screens"]] == ["Mac", "Mac 2"]
        for word in ("Chrome", "Macintosh", "Mozilla", "admin"):
            assert word not in listed.text
        for page in ids:
            end(client, page)
        assert [t.json() for t in await asyncio.gather(*tasks)] == [{}, {}]

    on_app_loop(client, scenario)


def test_screens_are_bounded_per_member_and_in_all(client: TestClient, quick: None,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(screens_mod, "LIVE_GRACE", 30.0)
    monkeypatch.setattr(screens_mod, "MAX_PER_MEMBER", 2)
    monkeypatch.setattr(screens_mod, "MAX_SCREENS", 3)
    admin, cousin = signed_in(client), signed_in(client, MEMBER, MEMBER_PASSWORD)
    a = [sid(), sid(), sid()]
    for page in a:
        assert admin.post(URL, json=listen(page)).json() == {}
    hub = relay(client.app.state.cs)
    assert set(hub.screens) == set(a[1:]), "the member's quietest screen made room"
    assert cousin.post(URL, json=listen(sid())).json() == {}
    full = cousin.post(URL, json=listen(sid()))
    assert (full.status_code, full.json()["detail"]) == (503, "too_many_screens")
    assert len(hub.screens) == 3


def test_a_new_account_of_the_same_name_never_sees_the_old_ones_screens(client: TestClient) -> None:
    """Screens belong to the account's generation (Session.generation), not only its name."""
    cousin = signed_in(client, MEMBER, MEMBER_PASSWORD)
    page = sid()

    async def scenario(r: AppRequests) -> None:
        waits = r.start("POST", URL, json=listen(page), as_=cousin)
        await until(waiting(client, page))
        hub = relay(client.app.state.cs)
        old = hub.screens[page]
        assert old.member() == (MEMBER, old.generation)
        old.generation -= 1  # as if made by an earlier account of the same name
        listed = (await r.post(URL, json={"screen": sid(), "action": "list"}, as_=cousin)).json()
        assert listed["screens"] == []
        old.generation += 1
        end(client, page)
        assert (await waits).json() == {}

    on_app_loop(client, scenario)


def test_screens_privacy_scope_is_the_member() -> None:
    """The privacy manifest's test for ``state._screens`` (app/privacy_manifest.py): its entries carry the member's
    account and generation, and every read filters by both (the tests above)."""
    hub = screens_mod.ScreenRelay()
    assert hub.public_id("a" * 32) != hub.public_id("b" * 32)
    assert screens_mod.ScreenRelay().public_id("a" * 32) != hub.public_id("a" * 32), "a key per app"
    assert hub.of_member(("cousin", 1), 0.0) == []
