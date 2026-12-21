"""Day 39: the administrator's problem report (docs/OPERATIONS.md "Report a problem").

GET /api/system/report is what Settings -> About -> Report a problem copies into a public issue, so it must say only
facts about the install and kinds of errors: never a name, title, path, address or log message.
"""

from __future__ import annotations

import json
import logging

from fastapi.testclient import TestClient

from app.logging_setup import ErrorTally, error_tally
from tests.conftest import login

MEMBER, MEMBER_PASSWORD = "kid-report", "a-long-member-password-39"


def test_admin_report_has_install_facts_and_issue_link(authed: TestClient) -> None:
    resp = authed.get("/api/system/report")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    for key in ("version", "release", "python", "os", "arch", "container", "uptime_hours", "downloads",
                "sources_checked", "sources_failing", "media_folders", "log_file", "recent_errors"):
        assert key in body, key
    assert body["issues_url"].startswith("https://")


def test_members_and_strangers_get_no_report(client: TestClient) -> None:
    assert client.get("/api/system/report").status_code == 401
    client.app.state.cs.auth.create_user(MEMBER, MEMBER_PASSWORD)
    resp = client.post("/api/auth/login", json={"username": MEMBER, "password": MEMBER_PASSWORD})
    assert resp.status_code == 200, resp.text
    assert client.get("/api/system/report").status_code == 403


def test_errors_are_counted_by_kind_without_their_words(authed: TestClient) -> None:
    secret = "The Matrix /mnt/media/family-alice 192.168.1.19"
    log = logging.getLogger("app.report_probe")
    try:
        raise TimeoutError(secret)
    except TimeoutError:
        log.exception("couldn't open %s", secret)
    log.warning("slow for %s", secret)
    log.info("ignored %s", secret)
    body = authed.get("/api/system/report").json()
    text = json.dumps(body)
    for word in ("Matrix", "/mnt", "alice", "192.168.1.19", "couldn't", "slow for", "admin"):
        assert word not in text, word
    kinds = [e for e in body["recent_errors"] if e["logger"] == "app.report_probe"]
    assert {(e["level"], e["error"], e["count"]) for e in kinds} == {("ERROR", "TimeoutError", 1), ("WARNING", None, 1)}
    assert all(e["where"].startswith("test_d39_report_problem:") for e in kinds)


def test_the_tally_stays_bounded_and_keeps_the_latest() -> None:
    tally = ErrorTally(limit=3)
    for i in range(10):
        tally.handle(logging.LogRecord(f"app.m{i}", logging.ERROR, __file__, i, "x", None, None))
    assert [e["logger"] for e in tally.recent()] == ["app.m9", "app.m8", "app.m7"]
    assert error_tally in logging.getLogger().handlers


def test_a_blank_issues_url_hides_the_button(make_client, settings) -> None:  # type: ignore[no-untyped-def]
    c = make_client(settings.model_copy(update={"issues_url": ""}))
    login(c)
    assert c.get("/api/system/report").json()["issues_url"] is None
