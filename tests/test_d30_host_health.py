"""Day 30: Settings → Health and its "Fix it" (app/hosthealth.py, app/routers/hosthealth.py; docs/OPERATIONS.md "Health
page: the host helper", docs/SECURITY.md "Day 30: the host helper").

The host helper is a fake ``ask_helper`` with the real one's signature; tests/test_d30_host_helper.py covers the
helper's own rules. Fail before: neither route existed (404).
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import hosthealth
from tests.test_accounts import create, member

HEALTHY = {
    "at": 1_800_000_000.0,
    "containers": {name: {"status": "running", "health": "healthy", "since": 1_799_990_000.0}
                   for name in ("clearstream-app", "clearstream-engine", "clearstream-qbittorrent",
                                "clearstream-gluetun", "bitmagnet", "bitmagnet-postgres", "clearstream-beta")},
    "tunnel": {"active": "active", "since": 1_799_980_000.0, "connections": 4, "zero_since": None},
    "tailscale": {"state": "Running", "online": True},
    "disk": {"free": 60 * 1024**3, "total": 200 * 1024**3, "build_cache": 2 * 1024**3},
    "events": [],
}


@pytest.fixture(autouse=True)
def roomy_volumes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 37 (the lead): the app's own volumes, faked roomy, so these tests never read the host's real disk (the
    desktop at 90 % full turned three of them red). The storage row's own cases are in test_d37_storage_row_*.py."""
    from app.routers import hosthealth as router
    from app.storage import VolumeUsage

    def volumes(state: Any) -> list[VolumeUsage]:
        return [VolumeUsage(name=n, path=f"/{n}", total_bytes=1000 * 1024**3, used_bytes=100 * 1024**3,
                            free_bytes=900 * 1024**3) for n in ("downloads", "data", "config")]

    monkeypatch.setattr(router, "volume_usage", volumes)


class FakeHelper:
    """The host helper, scripted. ``snapshot`` None: not installed (every call raises HelperUnavailable)."""

    def __init__(self, snapshot: dict[str, Any] | None = None) -> None:
        self.snapshot = snapshot
        self.calls: list[str] = []
        self.answer: dict[str, Any] = {"ok": True, "accepted": True}

    async def __call__(self, settings: Any, action: str, timeout: float,
                       params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.calls.append(action)
        if self.snapshot is None:
            raise hosthealth.HelperUnavailable("not installed")
        if action in ("status", "recheck"):
            return {"ok": True, "snapshot": self.snapshot}
        return self.answer


def fake(monkeypatch: pytest.MonkeyPatch, snapshot: dict[str, Any] | None = None) -> FakeHelper:
    found = FakeHelper(snapshot)
    monkeypatch.setattr(hosthealth, "ask_helper", found)
    return found


def with_(**changes: Any) -> dict[str, Any]:
    snap = {k: (dict(v) if isinstance(v, dict) else v) for k, v in HEALTHY.items()}
    snap["containers"] = {k: dict(v) for k, v in HEALTHY["containers"].items()}
    for key, value in changes.items():
        if key in snap["containers"]:
            snap["containers"][key].update(value)
        else:
            snap[key] = {**snap[key], **value} if isinstance(snap.get(key), dict) else value
    return snap


def part(page: dict[str, Any], pid: str) -> dict[str, Any]:
    return next(p for p in page["parts"] if p["id"] == pid)


def watching(client: TestClient, username: str, media_id: int = 1) -> None:
    db = client.app.state.cs.db
    with db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO media(id, root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES(?, 0, ?, 'A Secret Film', 'movie', 'video/mp4', 1, 1, 1)", (media_id, f"f{media_id}.mp4"))
        conn.execute("INSERT OR REPLACE INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES(?,?,?,?,?)", (username, media_id, 600, 6000, time.time()))


# ----- the page's states


def test_everything_working_reads_so_with_a_row_per_part(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, HEALTHY)
    page = authed.get("/api/admin/health").json()
    assert page["overall"] == "ok" and page["headline"] == "Everything’s working" and page["detail"] == ""
    assert [p["id"] for p in page["parts"]] == ["app", "downloads", "outside", "tailnet", "storage", "finding", "beta"]
    assert {p["state"] for p in page["parts"]} == {"ok"}
    assert part(page, "outside") | {} == {**part(page, "outside"), "name": "Outside access", "words": "Connected",
                                          "fix": "restart-outside-access", "since": 1_799_980_000.0}
    assert part(page, "tailnet")["fix"] is None  # no fix for it here: tailscaled is root's
    assert part(page, "downloads")["fix"] is None  # B1: a healthy downloads row offers no restart at all
    assert page["helper"] is True and page["watching"] == 0


def test_a_tunnel_with_no_connection_is_broken_with_its_fix(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, with_(tunnel={"connections": 0, "zero_since": 1_799_999_000.0}))
    page = authed.get("/api/admin/health").json()
    assert page["overall"] == "broken" and page["headline"] == "Something’s broken"
    assert page["detail"].startswith("Outside access: Not connected")
    assert part(page, "outside") | {"words": ""} == {**part(page, "outside"), "state": "broken", "words": "",
                                                    "since": 1_799_999_000.0, "fix": "restart-outside-access"}


def test_a_down_vpn_is_broken_and_offers_the_vpn_restart(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, with_(**{"clearstream-gluetun": {"health": "unhealthy"}}))
    downloads = part(authed.get("/api/admin/health").json(), "downloads")
    assert (downloads["state"], downloads["fix"]) == ("broken", "restart-vpn")


def test_a_containers_docker_didnt_answer_for_read_couldnt_check_with_no_fix(authed: TestClient,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-review blocker A. Fails before: an unread container read as "The VPN is down", with Fix it."""
    unread = {"status": "unknown", "health": None, "since": None}
    fake(monkeypatch, with_(**{name: dict(unread) for name in HEALTHY["containers"]}))
    page = authed.get("/api/admin/health").json()
    for pid in ("downloads", "finding", "beta"):
        row = part(page, pid)
        assert (row["state"], row["fix"]) == ("unknown", None) and row["words"].startswith("Couldn’t check"), pid
    helper = fake(monkeypatch, HEALTHY)
    helper.answer = {"ok": False, "error": "cant_tell", "words": "couldn't check it just now; try again in a minute"}
    resp = authed.post("/api/admin/health/fix", json={"action": "restart-vpn", "confirm": True})
    assert resp.status_code == 409 and resp.json()["detail"].startswith("Couldn’t check it just now")


def test_a_down_index_or_beta_only_needs_a_look(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, with_(bitmagnet={"status": "exited", "health": None}))
    page = authed.get("/api/admin/health").json()
    assert page["overall"] == "look" and page["headline"] == "Something needs a look"
    assert part(page, "finding")["state"] == "look"
    fake(monkeypatch, with_(**{"clearstream-beta": {"status": "exited"}}))
    page = authed.get("/api/admin/health").json()
    assert part(page, "beta")["state"] == "look" and page["overall"] == "ok"  # the family's version isn't affected


def test_a_full_system_disk_is_broken_and_offers_clearing_build_files(authed: TestClient,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, with_(disk={"free": 4 * 1024**3}))
    storage = part(authed.get("/api/admin/health").json(), "storage")
    assert (storage["state"], storage["fix"]) == ("broken", "prune-build-cache")
    assert "4.0 GB free" in storage["words"]


def test_without_the_helper_the_page_is_read_only_and_says_so(authed: TestClient,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, None)
    page = authed.get("/api/admin/health").json()
    assert page["helper"] is False
    assert part(page, "outside")["state"] == part(page, "tailnet")["state"] == "unknown"
    assert part(page, "outside")["words"] == hosthealth.NO_HELPER
    assert all(p["fix"] is None for p in page["parts"])
    assert page["overall"] == "ok"  # unknown parts don't make the answer worse, nor say they're fine
    assert part(page, "downloads")["state"] == "ok"  # what the app measures itself still shows


def test_downloads_that_dont_answer_are_broken(authed: TestClient, fake_qbit: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, HEALTHY)

    async def down(*_: Any, **__: Any) -> Any:
        from app.qbit import QbitError
        raise QbitError("qBittorrent is not responding")

    monkeypatch.setattr(authed.app.state.cs.qbit, "transfer_info", down)
    downloads = part(authed.get("/api/admin/health").json(), "downloads")
    assert (downloads["state"], downloads["fix"]) == ("broken", "restart-downloads")


# ----- the fixes: admin, CSRF, the allowlist, the rate limit, the presence warning, the activity log


def test_members_and_signed_out_requests_get_neither_route(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = fake(monkeypatch, HEALTHY)
    create(authed, "member-b")
    b = member(authed, "member-b")
    assert b.get("/api/admin/health").status_code == 403
    assert b.post("/api/admin/health/fix", json={"action": "restart-app"}).status_code == 403
    assert helper.calls == []


def test_a_fix_needs_the_csrf_token(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = fake(monkeypatch, HEALTHY)
    token = authed.headers.pop("X-CSRF-Token")
    assert authed.post("/api/admin/health/fix", json={"action": "restart-app"}).status_code == 403
    authed.headers["X-CSRF-Token"] = "wrong"
    assert authed.post("/api/admin/health/fix", json={"action": "restart-app"}).status_code == 403
    authed.headers["X-CSRF-Token"] = token
    assert helper.calls == []


def test_an_unknown_fix_is_refused_before_the_helper(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = fake(monkeypatch, HEALTHY)
    for action in ["status", "recheck", "restart-bitmagnet", "docker restart clearstream-app", "../x"]:
        resp = authed.post("/api/admin/health/fix", json={"action": action})
        assert resp.status_code == 400 and resp.json()["detail"] == "That isn’t one of the fixes."
    assert authed.post("/api/admin/health/fix", json={"action": "x" * 65}).status_code == 422
    assert helper.calls == []


def test_a_fix_is_asked_of_the_helper_and_logged(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = fake(monkeypatch, HEALTHY)
    resp = authed.post("/api/admin/health/fix", json={"action": "restart-outside-access"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "words": "Restarting outside access. Check again in a minute."}
    assert helper.calls == ["restart-outside-access"]
    [entry] = [e for e in authed.get("/api/admin/activity").json() if e["action"] == "restarted"]
    assert (entry["username"], entry["title"]) == ("admin", "outside access")


def test_fixes_are_rate_limited(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import hosthealth as routes

    helper = fake(monkeypatch, HEALTHY)
    codes = [authed.post("/api/admin/health/fix", json={"action": "prune-build-cache"}).status_code
             for _ in range(routes.FIXES_PER_WINDOW + 1)]
    assert codes == [200] * routes.FIXES_PER_WINDOW + [429]
    assert len(helper.calls) == routes.FIXES_PER_WINDOW


def test_the_helpers_own_refusals_say_why(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = fake(monkeypatch, HEALTHY)
    helper.answer = {"ok": False, "error": "limited", "words": "done 40 s ago; try again in 81 s"}
    resp = authed.post("/api/admin/health/fix", json={"action": "restart-engine"})
    assert (resp.status_code, resp.json()["detail"]) == (409, "Not now: done 40 s ago; try again in 81 s.")
    fake(monkeypatch, None)
    resp = authed.post("/api/admin/health/fix", json={"action": "restart-engine"})
    assert resp.status_code == 409 and "host helper" in resp.json()["detail"]
    assert not [e for e in authed.get("/api/admin/activity").json() if e["action"] == "restarted"]


def test_a_restart_while_someone_watches_warns_with_a_count_only(authed: TestClient,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    helper = fake(monkeypatch, HEALTHY)
    create(authed, "member-a")
    watching(authed, "member-a")
    resp = authed.post("/api/admin/health/fix", json={"action": "restart-app"})
    assert resp.status_code == 409
    assert resp.json() == {"detail": "1 person is watching; restarting stops their film for about a minute.",
                           "watching": 1, "confirm": True}
    assert helper.calls == []
    # Restart anyway
    assert authed.post("/api/admin/health/fix", json={"action": "restart-app", "confirm": True}).status_code == 200
    assert helper.calls == ["restart-app"]
    [entry] = [e for e in authed.get("/api/admin/activity").json() if e["action"] == "restarted"]
    assert entry["detail"] == "while 1 watching (Restart anyway)"
    # Clearing build files stops nobody's film: no warning.
    assert authed.post("/api/admin/health/fix", json={"action": "prune-build-cache"}).status_code == 200


def test_two_people_watching_is_said_as_two(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, HEALTHY)
    for name in ("member-a", "member-b"):
        create(authed, name)
        watching(authed, name, media_id=1)
    resp = authed.post("/api/admin/health/fix", json={"action": "restart-vpn"})
    assert resp.json()["detail"] == ("2 people are watching. Restarting the VPN pauses downloads and fast starts "
                                     "for a minute or two.")


def test_b1_vpn_stack_restarts_always_ask_first_saying_what_stops(authed: TestClient,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """Lead decision on desk review B1: even with nobody watching, Cancel or Restart anyway."""
    helper = fake(monkeypatch, HEALTHY)
    for action, words in hosthealth.ALWAYS_ASK.items():
        resp = authed.post("/api/admin/health/fix", json={"action": action})
        assert resp.status_code == 409 and resp.json() == {"detail": words, "watching": 0, "confirm": True}
    assert helper.calls == []
    assert authed.post("/api/admin/health/fix", json={"action": "restart-downloads", "confirm": True}).status_code == 200
    assert helper.calls == ["restart-downloads"]


def test_b1_the_helpers_not_broken_refusal_restarts_nothing_and_says_so(authed: TestClient,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    helper = fake(monkeypatch, HEALTHY)
    helper.answer = {"ok": False, "error": "not broken", "words": "it looks fine now, so there's nothing to fix"}
    resp = authed.post("/api/admin/health/fix", json={"action": "restart-vpn", "confirm": True})
    assert resp.status_code == 409 and resp.json()["detail"].startswith("It looks fine now")
    assert not [e for e in authed.get("/api/admin/activity").json() if e["action"] == "restarted"]


def test_b1_an_engine_waiting_for_a_healthy_vpn_offers_its_own_restart(authed: TestClient,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    rows = hosthealth.parts(HEALTHY, {"connection_status": "connected"}, {"vpn": "down"}, [], 0)
    assert part({"parts": rows}, "engine")["fix"] == "restart-engine"  # the helper would refuse the VPN's
    sick = with_(**{"clearstream-gluetun": {"health": "unhealthy"}})
    rows = hosthealth.parts(sick, {"connection_status": "connected"}, {"vpn": "down"}, [], 0)
    assert part({"parts": rows}, "engine")["fix"] == "restart-vpn"


def test_member_a_b_the_page_carries_presence_never_who_or_what(authed: TestClient,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """Rules card 9: with member A watching, the administrator's page and warning say how many, never who or what; and
    member B (any member) reaches neither route, so nothing of A's reaches B."""
    fake(monkeypatch, HEALTHY)
    create(authed, "member-a")
    create(authed, "member-b")
    b = member(authed, "member-b")
    quiet = authed.get("/api/admin/health")
    watching(authed, "member-a")
    busy = authed.get("/api/admin/health")
    warned = authed.post("/api/admin/health/fix", json={"action": "restart-downloads"})
    for resp in (busy, warned):
        assert "member-a" not in resp.text and "A Secret Film" not in resp.text and "f1.mp4" not in resp.text
    assert quiet.json()["watching"] == 0 and busy.json()["watching"] == 1
    assert {k for k in busy.json() if busy.json()[k] != quiet.json()[k]} <= {"watching", "checked_at"}
    assert [b.get("/api/admin/health").status_code, b.post("/api/admin/health/fix", json={"action": "restart-app"}).status_code] == [403, 403]


def test_check_again_asks_the_helper_afresh_and_is_capped(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import hosthealth as routes

    helper = fake(monkeypatch, HEALTHY)
    codes = [authed.get("/api/admin/health?fresh=true").status_code for _ in range(routes.RECHECKS_PER_WINDOW + 1)]
    assert codes == [200] * routes.RECHECKS_PER_WINDOW + [429]
    assert helper.calls == ["recheck"] * routes.RECHECKS_PER_WINDOW


# ----- what fixed itself


def test_a_watchdog_fix_shows_on_the_page_and_reaches_the_activity_log_once(authed: TestClient,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    snap = with_(events=[{"id": "1800000000-restart-outside-access", "at": 1_800_000_000.0, "by": "watchdog",
                          "action": "restart-outside-access", "ok": True, "why": "it had no connection for 4 min"},
                         {"id": "1799999000-status", "at": 1_799_999_000.0, "by": "admin", "action": "status",
                          "ok": True, "why": ""}])
    fake(monkeypatch, snap)
    page = authed.get("/api/admin/health").json()
    assert page["events"] == [{"at": 1_800_000_000.0, "automatic": True, "ok": True, "part": "outside",
                               "words": "restarted outside access", "why": "it had no connection for 4 min"}]
    authed.get("/api/admin/health")  # a second look copies nothing again
    logged = [e for e in authed.get("/api/admin/activity").json() if e["username"] == "watchdog"]
    assert [(e["action"], e["title"]) for e in logged] == [("restarted", "outside access")]
    assert logged[0]["detail"] == "1800000000-restart-outside-access: it had no connection for 4 min"


@pytest.mark.anyio
async def test_ask_helper_carries_params_for_job_status_through_the_real_helper(anyio_backend: Any, settings: Any,
                                                                               tmp_path: Any) -> None:
    """The app can ask ``job-status`` itself (the Connectors cards' fallback): params go only when given, and the real
    helper, over its real socket, answers a recorded job (the merge desk's re-review of #377)."""
    import asyncio
    import threading
    import time

    from pydantic import SecretStr

    from tests.test_d30_host_helper import FakeRunner, helper

    host = helper.Host(FakeRunner(), helper.Store(tmp_path / "state"))
    host.store.write("jobs.json", {"0123456789ab": {"action": "test-vpn", "state": "done", "ok": True,
                                                    "words": "Sweden, port 51820"}})
    sock = tmp_path / "run" / "helper.sock"
    threading.Thread(target=helper.serve, args=(helper.Helper(host, "t" * 43), sock), daemon=True).start()
    keyed = settings.model_copy(update={"host_helper_token": SecretStr("t" * 43), "host_helper_socket": str(sock)})
    deadline = time.monotonic() + 10
    while True:  # bind makes the file a moment before listen: ask until it answers
        try:
            answer = await hosthealth.ask_helper(keyed, "job-status", 5.0, params={"job": "0123456789ab"})
            break
        except hosthealth.HelperUnavailable:
            assert time.monotonic() < deadline, "the helper never answered"
            await asyncio.sleep(1)
    assert answer == {"ok": True, "job": {"action": "test-vpn", "state": "done", "ok": True,
                                          "words": "Sweden, port 51820"}}
    assert (await hosthealth.ask_helper(keyed, "job-status", 5.0, params={"job": "f" * 12}))["error"] == "unknown job"
    assert (await hosthealth.ask_helper(keyed, "job-status", 5.0))["error"] == "bad params"  # no params: none sent
    assert (await hosthealth.ask_helper(keyed, "status", 5.0))["ok"] is True  # every other call as before


@pytest.mark.anyio
async def test_nit_an_answer_past_the_limit_is_unavailable_not_a_crash(anyio_backend: Any, settings: Any,
                                                                       tmp_path: Any) -> None:
    import asyncio

    from pydantic import SecretStr

    async def huge(reader: Any, writer: Any) -> None:
        await reader.readline()
        writer.write(b"x" * (hosthealth.ANSWER_MAX + 10) + b"\n")
        await writer.drain()
        writer.close()

    path = tmp_path / "h.sock"
    server = await asyncio.start_unix_server(huge, path=str(path))
    keyed = settings.model_copy(update={"host_helper_token": SecretStr("t" * 43), "host_helper_socket": str(path)})
    try:
        with pytest.raises(hosthealth.HelperUnavailable):
            await hosthealth.ask_helper(keyed, "status", 5.0)
    finally:
        server.close()


@pytest.mark.anyio
async def test_ask_helper_sends_params_only_when_given(anyio_backend: Any, settings: Any, tmp_path: Any) -> None:
    """The Connectors cards poll job-status by its id (#378 round 3): before, ask_helper could send no params."""
    import asyncio
    import json

    from pydantic import SecretStr

    seen: list[dict[str, Any]] = []

    async def echo(reader: Any, writer: Any) -> None:
        seen.append(json.loads(await reader.readline()))
        writer.write(b'{"ok": true}\n')
        await writer.drain()
        writer.close()

    path = tmp_path / "h.sock"
    server = await asyncio.start_unix_server(echo, path=str(path))
    keyed = settings.model_copy(update={"host_helper_token": SecretStr("t" * 43), "host_helper_socket": str(path)})
    try:
        assert await hosthealth.ask_helper(keyed, "job-status", 5.0, {"job": "0123456789ab"}) == {"ok": True}
        assert await hosthealth.ask_helper(keyed, "status", 5.0) == {"ok": True}
    finally:
        server.close()
    assert [{k: v for k, v in r.items() if k != "token"} for r in seen] == [
        {"action": "job-status", "params": {"job": "0123456789ab"}}, {"action": "status"}]


@pytest.mark.anyio
async def test_ask_helper_without_a_token_or_socket_is_unavailable(anyio_backend: Any, settings: Any,
                                                                   tmp_path: Any) -> None:
    from pydantic import SecretStr

    with pytest.raises(hosthealth.HelperUnavailable):
        await hosthealth.ask_helper(settings, "status", 1.0)
    keyed = settings.model_copy(update={"host_helper_token": SecretStr("t" * 43),
                                        "host_helper_socket": str(tmp_path / "none.sock")})
    with pytest.raises(hosthealth.HelperUnavailable):
        await hosthealth.ask_helper(keyed, "status", 1.0)


def test_an_unreadable_helper_token_file_turns_fix_it_off_not_the_app(settings: Any, tmp_path: Any) -> None:
    from app.config import Settings

    found = Settings(**{**settings.model_dump(), "host_helper_token_file": tmp_path / "missing"})
    assert found.host_helper_token is None
