"""Day 8 review fixes, server team B (docs/STREAMING.md and docs/SECURITY.md "Day 8 review fixes (server B)").

1. ``quality=low`` of a film ``auto`` copies could still run on libx264, slower than real time: ``low_refused`` saw a
   free GPU session but reserved nothing, and the chain ended with the CPU. Now such a plan's chain has no CPU
   (``low_plan``, ``encoders``); a start without a GPU session raises ``NoFreeGpu`` and the route plays the copy; a
   conversion whose GPU encoders all fail ends (no CPU run) and the film keeps the copy for ``LOW_FAILED_SECONDS``.
   Native VOD, whose runs restart on each seek without the check, keeps the copy for such a film (``LOW_NO_VOD``).
2. ``player_reports`` (account and device names) is removed with the account and from sandbox database copies.
3. A same-site prefetch or prerender (``Sec-Purpose``/``Purpose``) is no navigation: refused like other same-site
   cookie requests to /api/.
4. A sign-in ends every session cookie its request carried, not Starlette's last one.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import gpu, security, transcode
from tests.conftest import ADMIN_PASSWORD
from tests.test_accounts import create, member
from tests.test_d8_server import CONVERT, COPY, nvenc  # noqa: F401 - shared fixture
try:
    from tests.test_sandbox_kit import kit, production_like
except ImportError:  # public export: private test tooling, see private_only.txt
    kit = production_like = None
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

_PLAYS = """
import pathlib, sys
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"segment-0")
(d / "seg00001.m4s").write_bytes(b"segment-1")
(d / "index.m3u8").write_text("#EXTM3U\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n#EXTINF:2.0,\\nseg00000.m4s\\n")
import time; time.sleep(30)
"""
_DAMAGED = "import sys; sys.stderr.write('Invalid data found when processing input\\n'); sys.exit(1)"


class _Runs(list):
    """Event HLS encoders as started: (encoder, copies video). ``fail_encodes``: re-encodes exit at once, as on a
    file NVENC can't read; copies play."""
    fail_encodes = False


@pytest.fixture
def runs(monkeypatch) -> _Runs:
    seen = _Runs()

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, *,
                  encoder: str = gpu.CPU, **_k: Any) -> list[str]:
        seen.append((encoder, bool(info["copy_video"])))
        if seen.fail_encodes and not info["copy_video"]:
            return [sys.executable, "-c", _DAMAGED]
        return [sys.executable, "-c", _PLAYS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    return seen


# ----- 1. low of a copied film never runs on the CPU


@pytest.mark.anyio
async def test_low_of_a_copied_film_is_gpu_only_and_its_chain_has_no_cpu(anyio_backend, monkeypatch, nvenc) -> None:  # noqa: F811
    low = transcode.low_plan(COPY)
    assert low[transcode.GPU_ONLY] is True and transcode.quality(low) == "low" and low["copy_video"] is False
    assert transcode.GPU_ONLY not in transcode.low_plan(CONVERT), "a film auto converts may still use the CPU"
    assert transcode.GPU_ONLY not in COPY, "the probe's cached plan is never marked"
    assert await transcode.encoders(low) == [gpu.CUDA, gpu.NVENC]
    assert (await transcode.encoders(transcode.low_plan(CONVERT)))[-1] == gpu.CPU
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False))
    assert await transcode.encoders(low) == [], "no NVENC: nothing to run it on"


@pytest.mark.anyio
async def test_a_gpu_only_start_without_a_free_session_raises_and_runs_nothing(anyio_backend, monkeypatch,
                                                                             nvenc) -> None:  # noqa: F811
    built: list[str] = []
    monkeypatch.setattr(gpu, "_active", gpu.max_sessions())
    conversion = transcode.Conversion([gpu.CUDA, gpu.NVENC], lambda e, s: built.append(e) or [], lambda: False)
    with pytest.raises(transcode.NoFreeGpu):
        await conversion.start()
    assert built == [] and gpu._active == gpu.max_sessions(), "nothing started, no session claimed"
    assert issubclass(transcode.NoFreeGpu, transcode.TranscodeBusy), "the route's retry as auto catches it"
    with pytest.raises(transcode.NoFreeGpu):
        await transcode.Conversion([], lambda e, s: [], lambda: False).start()


def test_route_a_gpu_session_taken_after_the_check_plays_the_copy(mkv_client, runs, monkeypatch,  # noqa: F811
                                                                  nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    asked = []
    real = gpu.ready

    async def ready(*a: Any, **k: Any) -> gpu.Status:
        asked.append(1)
        if len(asked) == 2:  # the encoder chain's: another start took the last session after low_refused saw it free
            gpu._active = gpu.max_sessions()
        return await real(*a, **k)

    monkeypatch.setattr(gpu, "ready", ready)
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "auto" and body["quality_reason"] == transcode.LOW_BUSY, "before: low on libx264"
    assert runs == [(gpu.CPU, True)], "the copy, and no re-encode on the CPU"
    root = Path(client.app.state.cs.settings.hls_cache_dir)
    assert sorted(p.name for p in root.iterdir()) == [body["session"]], "the refused start left no folder"


def test_route_a_low_the_gpu_cannot_convert_ends_without_the_cpu_and_the_film_keeps_the_copy(
        mkv_client, runs, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    runs.fail_encodes = True
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "low"
    playlist = client.get(body["playlist"])
    assert playlist.status_code == 422, "before: libx264 took over, slower than real time"
    assert runs and all(encoder != gpu.CPU and not copy for encoder, copy in runs), runs
    assert {encoder for encoder, _copy in runs} == {gpu.CUDA, gpu.NVENC}, "both GPU encoders were tried"
    again = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert again["quality"] == "auto" and again["quality_reason"] == transcode.LOW_GPU_FAILED
    assert runs[-1] == (gpu.CPU, True), "the player's retry plays the copy"
    assert client.get(again["playlist"]).status_code == 200


def test_the_failed_mark_lasts_its_time_and_only_for_that_film(monkeypatch, nvenc) -> None:  # noqa: F811
    transcode.low_failed("/films/a.mkv")
    assert transcode.low_refused(COPY, path=Path("/films/a.mkv")) == transcode.LOW_GPU_FAILED
    assert transcode.low_refused(COPY, path=Path("/films/b.mkv")) is None
    assert transcode.low_refused(CONVERT, path=Path("/films/a.mkv")) is None, "auto converts it anyway"
    later = time.monotonic() + transcode.LOW_FAILED_SECONDS + 1
    monkeypatch.setattr(transcode.time, "monotonic", lambda: later)
    assert transcode.low_refused(COPY, path=Path("/films/a.mkv")) is None


@pytest.mark.anyio
async def test_a_chain_with_the_cpu_still_falls_back_to_it(anyio_backend, tmp_path: Path, nvenc) -> None:  # noqa: F811
    ran: list[str] = []
    out: list[int] = []

    def build(encoder: str, stage: str) -> list[str]:
        ran.append(encoder)
        if encoder != gpu.CPU:
            return [sys.executable, "-c", _DAMAGED]
        return [sys.executable, "-c", f"open({str(tmp_path / 'seg00000.m4s')!r}, 'wb').write(b'm')"]

    proc = await transcode.Conversion([gpu.CUDA, gpu.NVENC, gpu.CPU], build, lambda: any(tmp_path.glob("*.m4s")),
                                      gpu_out=lambda: out.append(1)).start()
    assert await asyncio.wait_for(proc.wait(), 30) == 0
    assert ran == [gpu.CUDA, gpu.NVENC, gpu.CPU] and out == [], "auto's chain is unchanged"


def test_native_vod_keeps_the_copy_of_a_copied_film_and_converts_others_low(nvenc) -> None:  # noqa: F811
    assert transcode.low_refused(COPY, event=False) is None, "day 9: offered on a held GPU session (test_d9_quality)"
    assert transcode.low_refused(CONVERT, event=False) is None
    for words in (transcode.LOW_NO_VOD, transcode.LOW_GPU_FAILED):
        assert len(words) <= transcode.TEXT_MAX


# ----- 2. player_reports is personal data


def _report(conn: sqlite3.Connection, username: str, device: str = "Safari on iPhone") -> None:
    conn.execute("INSERT INTO player_reports(username, device, event, count, first_at, last_at) "
                 "VALUES(?, ?, 'left_reload', 1, 1, 1)", (username, device))


def test_deleting_an_account_removes_its_player_reports(authed: TestClient) -> None:
    create(authed)
    state = authed.app.state.cs
    with state.db.connect() as conn:
        _report(conn, "rowan"), _report(conn, "admin")
    state.auth.delete_user("rowan")
    with state.db.connect() as conn:
        left = [r[0] for r in conn.execute("SELECT username FROM player_reports")]
    assert left == ["admin"], "before: the member's device names stayed"


def test_the_sandbox_scrub_removes_or_adopts_player_reports(tmp_path: Path) -> None:
    for adopt in (None, "rowan"):
        db = tmp_path / f"copy-{adopt}.sqlite3"
        production_like(db)
        conn = sqlite3.connect(db)
        for name in ("rowan", "quill", "marlo", "admin"):
            _report(conn, name)
        conn.commit()
        conn.close()
        kit.scrub(db, kit.new_credentials(tmp_path / f"creds-{adopt}"), adopt=adopt)
        conn = sqlite3.connect(db)
        rows = conn.execute("SELECT username, device FROM player_reports").fetchall()
        conn.close()
        assert rows == ([] if adopt is None else [(kit.MEMBER, "Safari on iPhone")]), (adopt, rows)


# ----- 3. a same-site prefetch is no navigation

NAVIGATE = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}


@pytest.mark.parametrize("purpose", [{"Sec-Purpose": "prefetch"}, {"Sec-Purpose": "prefetch;prerender"},
                                     {"Sec-Purpose": "PREFETCH; anonymous-client-ip"}, {"Purpose": "prefetch"},
                                     {"X-Purpose": "prerender"}, {"X-Moz": "prefetch"}])
def test_a_same_site_prefetch_or_prerender_of_an_api_url_is_refused(authed: TestClient, purpose) -> None:
    resp = authed.get("/api/media", headers=NAVIGATE | purpose)
    assert resp.status_code == 403 and resp.json()["detail"] == "This request came from another site"


def test_a_followed_link_and_the_apps_own_prefetch_still_pass(authed: TestClient) -> None:
    # Day 9 follow-up, PT-26 (docs/SECURITY.md "Day 9: PT-24 to PT-27"): a link followed from another page of the site
    # is refused now; this origin's own links (the web app's <a download>) are same-origin and pass.
    assert authed.get("/api/media", headers=NAVIGATE).status_code == 403, "before: 200, as PT-22 let it through"
    link = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    assert authed.get("/api/media", headers=link).status_code == 200, "this origin's own link"
    own = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document",
           "Sec-Purpose": "prefetch"}
    assert authed.get("/api/media", headers=own).status_code == 200, "this site's own page may prefetch"
    assert authed.get("/api/media", headers={"Sec-Purpose": "prefetch"}).status_code == 200, "no Fetch Metadata"


# ----- 4. a sign-in ends every session cookie it was sent


@pytest.mark.parametrize("order", ["own-first", "tossed-first"])
def test_a_sign_in_with_two_cookies_ends_both_old_sessions(authed: TestClient, order: str) -> None:
    create(authed)
    other = member(authed)
    own, tossed = authed.cookies.get("cs_session"), other.cookies.get("cs_session")
    raw = TestClient(authed.app)
    pair = (own, tossed) if order == "own-first" else (tossed, own)
    signed = raw.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD},
                      headers={"Cookie": "; ".join(f"cs_session={t}" for t in pair)})
    assert signed.status_code == 200
    for old in (own, tossed):
        session = raw.get("/api/auth/session", headers={"Cookie": f"cs_session={old}"}).json()
        assert session["authenticated"] is False, f"before: the {order} first cookie's session stood ({order})"
    token = next(v for v in signed.headers.get_list("set-cookie") if v.startswith("cs_session=") and
                 not v.startswith("cs_session=;")).split(";", 1)[0].split("=", 1)[1]
    assert raw.get("/api/auth/session", headers={"Cookie": f"cs_session={token}"}).json()["username"] == "admin"


def test_a_sign_in_ends_at_most_max_replaced_old_sessions(authed: TestClient) -> None:
    auth = authed.app.state.cs.auth
    most = security.MAX_REPLACED
    olds = [auth.create_session("admin")[0] for _ in range(most + 2)]
    auth.create_session("admin", replaces=olds)
    alive = [t for t in olds if auth.get_session(t) is not None]
    assert alive == olds[most:]
