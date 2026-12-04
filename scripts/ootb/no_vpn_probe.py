"""Day 32, round 2 of the stranger walkthrough (docs/SOURCES.md "Day 32, round 2: the real no-VPN install"): what a
fresh install with no VPN answers, asked from inside the app container
(``docker compose -p clearstream-ootb exec -T app python -``, so no port leaves the container). Run by
scripts/ootb/no-vpn-compose.sh; prints one JSON line and exits 1 on any failed check.

Checks, in order: the bootstrap token makes the administrator; Get & play's add (``/api/torrents/from-result``) is the
424 "Downloads need a VPN…", never a 503; Health's downloads row says why and offers no restart; the guide's cards are
"Downloads folder" and "Download client (VPN)", its last page "Downloads are off until a VPN is set up"; the header
status carries the same words. Then production's case: ``vpn_seen=1`` written as production has it, and the same add
is the 503 that offers Try again.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8000"
PASSWORD = "ootb-c-no-vpn-test-password"  # noqa: S105 - a throwaway install's, removed with its volumes
VPN_OFF = "Downloads are off until a VPN is set up"
ADD = {"provider": "internet_archive", "title": "Night of the Living Dead", "license_name": "Public Domain Mark",
       "torrent_url": "https://archive.org/download/notld_201610/notld_201610_archive.torrent",
       "attest_rights": True, "play": True}

checks: dict[str, object] = {}


def check(name: str, ok: bool, seen: object) -> None:
    checks[name] = {"ok": bool(ok), "seen": seen}


def wait_ready(client: httpx.Client) -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            if client.get("/healthz").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(2)
    raise SystemExit("the app never answered /healthz")


def main() -> int:
    client = httpx.Client(base_url=BASE, timeout=60, headers={"Origin": BASE})
    wait_ready(client)
    token = Path("/config/bootstrap-token").read_text(encoding="utf-8").strip()
    resp = client.post("/api/auth/setup", json={"bootstrap_token": token, "password": PASSWORD})
    check("setup", resp.status_code in (200, 201), resp.status_code)
    resp = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
    check("login", resp.status_code == 200, resp.status_code)
    client.headers["X-CSRF-Token"] = resp.json().get("csrf_token", "")

    add = client.post("/api/torrents/from-result", json=ADD)
    detail = add.json().get("detail")
    check("get_and_play_424", add.status_code == 424 and str(detail).startswith("Downloads need a VPN"),
          [add.status_code, detail])

    health = client.get("/api/admin/health").json()
    row = next((p for p in health.get("parts", []) if p["id"] == "downloads"), {})
    check("health_says_why", row.get("state") == "look" and str(row.get("words", "")).startswith(VPN_OFF)
          and row.get("fix") is None, [row.get("state"), row.get("words"), health.get("detail")])

    guide = client.get("/api/firstrun").json()
    names = [guide["libraries"][0]["name"], guide["downloads"].get("name")]
    check("guide_card_names", names == ["Downloads folder", "Download client (VPN)"], names)
    last = guide["steps"][-1]
    check("guide_last_page", last["text"].startswith(VPN_OFF) and guide["downloads"]["words"].startswith(VPN_OFF),
          [last["title"], last["text"], guide["downloads"]["words"]])

    status = client.get("/api/system/status").json()
    check("header_words", status.get("downloads_stopped") == VPN_OFF, status.get("downloads_stopped"))

    # Production's case: a VPN was seen once (production's database has vpn_seen=1). The kept verdict lasts
    # grab.REFUSAL_SECONDS (15 s), so the next add is asked after it.
    with sqlite3.connect("/data/clearstream.sqlite3") as db:
        db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('vpn_seen', '1')")
    time.sleep(16)
    add = client.post("/api/torrents/from-result", json=ADD)
    check("production_case_503", add.status_code == 503, [add.status_code, add.json().get("detail")])

    ok = all(c["ok"] for c in checks.values())  # type: ignore[index]
    print(json.dumps({"ok": ok, "checks": checks}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
