"""The leave-alone soak's daily probe (docs/SOAK.md), run inside a soak install's app container:
``docker exec -i clearstream-app python - < scripts/soak/soak_probe.py``. No port leaves the container.

It does what a person would on the day: sign in, search, press Get & play, play a film of their own to its first
frame, and read Settings → Health. It prints ONE JSON line and always exits 0: a failure is data, recorded as
``{"ok": false, "why": ...}`` for that step, never a crash of the soak.

The first run makes the administrator from the bootstrap token and keeps its throwaway password in
/config/soak-admin (0600, inside the soak's own volume: a test install, removed with it).
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

BASE = "http://127.0.0.1:8000"
SECRET = Path("/config/soak-admin")
QUERY = "night of the living dead"
ADD = {"provider": "internet_archive", "title": "Night of the Living Dead", "license_name": "Public Domain Mark",
       "torrent_url": "https://archive.org/download/notld_201610/notld_201610_archive.torrent",
       "attest_rights": True, "play": True}
OWN_FILM = "soak-own-film.mp4"  # put in the downloads folder by soak-setup.sh (a 60 s test pattern)

out: dict[str, Any] = {}


def step(name: str, fn: Any) -> Any:
    started = time.monotonic()
    try:
        result = fn()
        out[name] = {"ok": True, "ms": round((time.monotonic() - started) * 1000), **(result or {})}
    except Exception as exc:  # noqa: BLE001 - every failure is a recorded result
        out[name] = {"ok": False, "ms": round((time.monotonic() - started) * 1000),
                     "why": f"{type(exc).__name__}: {str(exc)[:300]}"}
    return out[name]


def wait_ready(client: httpx.Client) -> None:
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            if client.get("/healthz").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(3)
    raise RuntimeError("the app never answered /healthz in 180 s")


def sign_in(client: httpx.Client) -> dict[str, Any]:
    made = False
    if not SECRET.exists():
        password = secrets.token_urlsafe(24)
        token = Path("/config/bootstrap-token").read_text(encoding="utf-8").strip()
        resp = client.post("/api/auth/setup", json={"bootstrap_token": token, "password": password})
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"setup answered {resp.status_code}")
        SECRET.write_text(password, encoding="utf-8")
        os.chmod(SECRET, 0o600)
        made = True
    password = SECRET.read_text(encoding="utf-8").strip()
    resp = client.post("/api/auth/login", json={"username": "admin", "password": password})
    if resp.status_code != 200:
        raise RuntimeError(f"login answered {resp.status_code}")
    client.headers["X-CSRF-Token"] = resp.json().get("csrf_token", "")
    return {"made_admin": made}


def search(client: httpx.Client) -> dict[str, Any]:
    resp = client.get("/api/search", params={"q": QUERY, "scope": "all"}, timeout=90)
    if resp.status_code != 200:
        raise RuntimeError(f"search answered {resp.status_code}")
    body = resp.json()
    results = body.get("results") if isinstance(body, dict) else None
    return {"results": len(results) if isinstance(results, list) else None,
            "providers_failed": sorted((body.get("errors") or {}).keys()) if isinstance(body.get("errors"), dict)
            else None}


def get_and_play(client: httpx.Client) -> dict[str, Any]:
    resp = client.post("/api/torrents/from-result", json=ADD, timeout=90)
    detail = resp.json().get("detail") if resp.headers.get("content-type", "").startswith("application/json") \
        else None
    words = detail.get("message") if isinstance(detail, dict) else detail
    # Downloads off (no VPN on this install) is the 424 "Downloads need a VPN…": the expected answer, not a failure.
    if resp.status_code == 424:
        return {"status": 424, "downloads": "off", "words": str(words)[:160]}
    if resp.status_code >= 400:
        raise RuntimeError(f"Get & play answered {resp.status_code}: {str(words)[:160]}")
    return {"status": resp.status_code, "downloads": "on"}


def own_film(client: httpx.Client) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    found: list[dict[str, Any]] = []
    scanned = False
    deadline = time.monotonic() + 120
    while not found and time.monotonic() < deadline:  # Library -> Scan library, once, when the film isn't listed yet
        resp = client.get("/api/library", params={"page_size": 100}, timeout=60)
        if resp.status_code != 200:
            raise RuntimeError(f"library answered {resp.status_code}")
        items = resp.json().get("items") or []
        found = [f["media"] for i in items for f in i.get("files") or []
                 if isinstance(f, dict) and OWN_FILM in json.dumps(f.get("media"))]
        if not found:
            if not scanned:
                scan = client.post("/api/media/reindex", timeout=60)
                if scan.status_code not in (200, 202):
                    raise RuntimeError(f"Scan library answered {scan.status_code}")
                scanned = True
            time.sleep(5)
    if not found:
        raise RuntimeError(f"{OWN_FILM} not in the library after a scan ({len(items)} items)")
    out_scan = {"scanned_today": scanned}
    media_id = found[0].get("id")
    started = time.monotonic()
    resp = client.get(f"/api/media/{media_id}/hls", params={"start": 0}, timeout=90)
    if resp.status_code != 200:
        raise RuntimeError(f"hls answered {resp.status_code}")
    playlist_url = resp.json().get("playlist")
    segment = None
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and segment is None:
        text = client.get(playlist_url, timeout=30).text
        names = [line for line in text.splitlines() if line and not line.startswith("#")]
        if names:
            segment = httpx.URL(playlist_url).join(names[0]) if not names[0].startswith("http") else names[0]
        else:
            time.sleep(0.5)
    if segment is None:
        raise RuntimeError("the playlist listed no segment in 60 s")
    init = [line for line in text.splitlines() if line.startswith("#EXT-X-MAP")]
    first = b""
    if init:  # fMP4: the init segment first, then the media segment, as a player reads them
        uri = init[0].split('URI="', 1)[1].split('"', 1)[0]
        first = client.get(str(httpx.URL(playlist_url).join(uri)), timeout=30).content
    first += client.get(str(segment), timeout=60).content
    to_segment = round((time.monotonic() - started) * 1000)
    probe = Path("/tmp/soak-first-segment")  # noqa: S108 - the container's own /tmp
    probe.write_bytes(first)
    frames = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",  # noqa: S603, S607
                             "stream=nb_read_frames", "-of", "csv=p=0", str(probe)],
                            capture_output=True, text=True, timeout=60, check=False).stdout.strip()
    probe.unlink(missing_ok=True)
    if not frames.isdigit() or int(frames) < 1:
        raise RuntimeError(f"the first segment decoded no frame ({frames or 'ffprobe said nothing'})")
    return {"to_first_frame_ms": to_segment, "frames_in_first_segment": int(frames), **out_scan}


def health(client: httpx.Client) -> dict[str, Any]:
    resp = client.get("/api/admin/health", timeout=60)
    if resp.status_code != 200:
        raise RuntimeError(f"health answered {resp.status_code}")
    body = resp.json()
    rows = body.get("parts", body.get("rows", [])) if isinstance(body, dict) else body
    states = {str(r.get("id")): str(r.get("state")) for r in rows if isinstance(r, dict)}
    return {"rows": states, "broken": sorted(k for k, v in states.items() if v == "broken")}


def main() -> int:
    client = httpx.Client(base_url=BASE, timeout=60, headers={"Origin": BASE})
    if step("ready", lambda: wait_ready(client))["ok"] and step("sign_in", lambda: sign_in(client))["ok"]:
        step("search", lambda: search(client))
        step("get_and_play", lambda: get_and_play(client))
        step("own_film", lambda: own_film(client))
        step("health", lambda: health(client))
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
