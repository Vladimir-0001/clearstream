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


# ----- #245: "near", for the phone's one-tap send to a TV at the same place (docs/SCREENS-API.md "near")

HOME_IP, AWAY_IP = "93.184.216.34", "151.101.1.140"
LAN_TV, LAN_PHONE = "192.168.1.17", "192.168.1.19"


def _request(listener: str | None, door: str | None, client_ip: str) -> Any:
    from starlette.requests import Request

    from app.middleware import DOOR_KEY, LISTENER_KEY

    scope: dict[str, Any] = {"type": "http", "method": "POST", "path": URL, "headers": [], "query_string": b"",
                             "client": (client_ip, 50000)}
    if listener is not None:
        scope[LISTENER_KEY] = listener
    if door is not None:
        scope[DOOR_KEY] = door
    return Request(scope)


def _known_home(home_ip: str | None = HOME_IP, *, age: float = 0.0) -> tuple[Any, Any, float]:
    from types import SimpleNamespace

    hub = screens_mod.ScreenRelay()
    now = 10_000.0
    hub.home_ip, hub.home_at, hub.home_tried = home_ip, now - age, now - age
    return hub, SimpleNamespace(settings=SimpleNamespace(direct_allow=[]), http=None), now


@pytest.mark.parametrize(("listener", "door", "ip", "want"), [
    ("direct", "lan", LAN_TV, "home"),  # the LAN port from the LAN: the TV, a phone on the home Wi-Fi
    ("direct", "lan", "100.64.9.9", None),  # the LAN port from a tailnet address: can't tell
    ("proxy", "cloudflare", HOME_IP, "home"),  # the public address from the home's own: a phone at home
    ("proxy", "cloudflare", AWAY_IP, f"public:{AWAY_IP}"),  # the public address from anywhere else: away
    ("proxy", "cloudflare", "192.168.1.15", None),  # a private address on the public door: can't tell
    ("proxy", "cloudflare", "100.64.9.9", None),
    ("proxy", "tailnet", HOME_IP, None),  # Tailscale Serve / Funnel: can't tell
    ("proxy", "local", "127.0.0.1", None),  # the host's own probes
    (None, None, LAN_TV, None),  # untagged (not app.serve): can't tell
    ("proxy", "cloudflare", "2a00:1450:4001:80b::200e", "public:2a00:1450:4001:80b::/64"),
])
def test_245_place_says_home_only_when_the_server_can_tell(listener: str | None, door: str | None, ip: str,
                                                         want: str | None) -> None:
    hub, state, now = _known_home()
    assert screens_mod._place(_request(listener, door, ip), state, hub, now) == want


def test_245_a_stale_or_unknown_home_address_never_makes_the_public_door_home() -> None:
    for hub, state, now in (_known_home(None), _known_home(age=screens_mod.HOME_KEEP + 1)):
        assert screens_mod._place(_request("proxy", "cloudflare", HOME_IP), state, hub, now) == f"public:{HOME_IP}"
    hub, state, now = _known_home(age=screens_mod.HOME_KEEP - 1)  # old but kept: still home
    assert screens_mod._place(_request("proxy", "cloudflare", HOME_IP), state, hub, now) == "home"


def test_245_the_home_address_is_read_in_the_background_once_per_retry_and_only_a_public_ipv4_counts(
        client: TestClient, upstream: Any) -> None:
    import httpx

    answers = iter([httpx.Response(500), httpx.Response(200, text="fl=1\nip=192.168.1.1\nts=1\n"),
                    httpx.Response(200, text=f"fl=1\nh=1.1.1.1\nip={HOME_IP}\nts=1\n")])
    upstream.routes["1.1.1.1/cdn-cgi/trace"] = lambda request: next(answers)
    reads = lambda: [r for r in upstream.requests if r.url.host == "1.1.1.1"]  # noqa: E731
    http = client.app.state.cs.http

    async def scenario(r: AppRequests) -> None:
        hub = screens_mod.ScreenRelay()
        # _read_home stamps the real clock: start two retries back so the third read lands at real now on any uptime
        now = screens_mod.time.monotonic() - 2 * screens_mod.HOME_EVERY
        for attempt, want in ((1, None), (2, None), (3, HOME_IP)):
            assert hub.home(http, now) is None or want == HOME_IP
            assert hub.home(http, now) in (None, HOME_IP), "a second ask while one runs starts no second read"
            await hub._home_task
            assert len(reads()) == attempt
            assert hub.home(http, now + screens_mod.HOME_EVERY - 1) == want, "nothing new for HOME_EVERY, failed or not"
            assert len(reads()) == attempt
            now += screens_mod.HOME_EVERY
        assert hub.home(http, now - 1) == HOME_IP and len(reads()) == 3, "fresh: no read"

    on_app_loop(client, scenario)


def _ways_in(client: TestClient, scenario: Callable[[AppRequests], Any]) -> Any:
    """``on_app_loop`` with the way in app.serve would tag: an ``x-test-way: listener,door,client`` header sets
    the listener, the door and the client address of that request."""
    import httpx

    from app.middleware import DOOR_KEY, LISTENER_KEY
    from tests.helpers import AppRequests as Requests

    async def tagged(scope: dict[str, Any], receive: Any, send: Any) -> None:
        way = dict(scope.get("headers") or []).get(b"x-test-way")
        if scope["type"] == "http" and way:
            listener, door, ip = way.decode().split(",")
            scope[LISTENER_KEY], scope[DOOR_KEY], scope["client"] = listener, door, (ip, 50000)
        await client.app(scope, receive, send)

    async def run() -> Any:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=tagged), base_url=str(client.base_url)) as h:
            return await asyncio.wait_for(scenario(Requests(h, client)), 30)

    return client.portal.call(run)


def test_245_a_phone_hears_near_only_for_a_tv_at_its_place(client: TestClient) -> None:
    phone, tv = signed_in(client, ua=MAC), signed_in(client)
    phone_id, tv_id = sid(), sid()
    hub = relay(client.app.state.cs)

    async def scenario(r: AppRequests) -> None:
        hub.home_ip, hub.home_at = HOME_IP, screens_mod.time.monotonic()  # the home's address, read just now
        hub.home_tried = hub.home_at
        waits = r.start("POST", URL, json=listen(tv_id, tv=True), as_=tv,
                        headers={"x-test-way": f"direct,lan,{LAN_TV}"})
        await until(waiting(client, tv_id))

        async def near(way: str | None) -> list[tuple[bool, bool]]:
            listed = await r.post(URL, json={"screen": phone_id, "action": "list"}, as_=phone,
                                  headers={"x-test-way": way} if way else None)
            assert listed.status_code == 200, listed.text
            return [(s["tv"], s["near"]) for s in listed.json()["screens"]]

        assert await near(f"direct,lan,{LAN_PHONE}") == [(True, True)], "on the home Wi-Fi"
        assert await near(f"proxy,cloudflare,{HOME_IP}") == [(True, True)], "at home through the public address"
        assert await near(f"proxy,cloudflare,{AWAY_IP}") == [(True, False)], "away: never"
        assert await near("proxy,tailnet,100.64.9.9") == [(True, False)], "can't tell: no"
        assert await near(None) == [(True, False)], "untagged: no"
        hub.home_at -= screens_mod.HOME_KEEP + 1  # every read since failed: the public door is no longer home
        hub.home_tried = screens_mod.time.monotonic()
        assert await near(f"proxy,cloudflare,{HOME_IP}") == [(True, False)]
        end(client, tv_id)
        await waits

    _ways_in(client, scenario)


def test_245_no_cloudflare_door_means_no_outside_call(client: TestClient, upstream: Any) -> None:
    """SECURITY.md "How requests reach the app": the home's address is asked of Cloudflare only while a signed-in
    request is coming in by the Cloudflare door. The LAN, the tailnet, the host's own probes, untagged requests and
    addresses that can't be the home's never make the call, listing or listening, however stale the answer."""
    import httpx

    upstream.routes["1.1.1.1/cdn-cgi/trace"] = lambda request: httpx.Response(200, text=f"ip={HOME_IP}\n")
    reads = lambda: [r for r in upstream.requests if r.url.host == "1.1.1.1"]  # noqa: E731
    phone, tv = signed_in(client, ua=MAC), signed_in(client)
    phone_id, tv_id = sid(), sid()
    hub = relay(client.app.state.cs)

    async def scenario(r: AppRequests) -> None:
        assert hub.home_tried == float("-inf"), "never read: the first Cloudflare visit would read it"
        waits = r.start("POST", URL, json=listen(tv_id, tv=True), as_=tv, headers={"x-test-way": f"direct,lan,{LAN_TV}"})
        await until(waiting(client, tv_id))
        for way in (f"direct,lan,{LAN_PHONE}", "proxy,tailnet,100.64.9.9", "proxy,local,127.0.0.1",
                    "proxy,cloudflare,192.168.1.15", "proxy,cloudflare,2a00:1450:4001:80b::200e", None):
            listed = await r.post(URL, json={"screen": phone_id, "action": "list"}, as_=phone,
                                  headers={"x-test-way": way} if way else None)
            assert listed.status_code == 200, listed.text
        assert reads() == [] and hub._home_task is None, "no Cloudflare door: no outside call"
        listed = await r.post(URL, json={"screen": phone_id, "action": "list"}, as_=phone,
                              headers={"x-test-way": f"proxy,cloudflare,{HOME_IP}"})
        assert listed.status_code == 200 and hub._home_task is not None
        await hub._home_task
        assert len(reads()) == 1 and hub.home_ip == HOME_IP, "by the Cloudflare door: one read"
        await r.post(URL, json={"screen": phone_id, "action": "list"}, as_=phone,
                     headers={"x-test-way": f"proxy,cloudflare,{HOME_IP}"})
        assert len(reads()) == 1, "and none again for hours"
        end(client, tv_id)
        await waits

    _ways_in(client, scenario)
