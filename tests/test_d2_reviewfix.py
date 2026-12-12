"""Day 2 review fixes on the server (docs/PLAY-NOW.md "Day 2: review fixes", docs/SECURITY.md "Day 2 review fixes").

4  a second start from one screen while its first is still starting no longer stops another screen's film;
7  a member's held availability ask refreshes piece maps only of downloads they may track, and an unknown hash leaves
   no lock behind;
8  the answer's version doesn't follow qBittorrent's order of the same downloads;
9  the 409/503 wording says whose screens and that a closed tab frees its place by itself;
10 the qBittorrent watchdog's first run doesn't count the tunnel already up as a new one.
(3, /front by opaque id: tests/test_security_d2_front.py and tests/test_gp_stuck.py.)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app import gpu, partial, transcode, vod
from app.watch import answer_version
from tests.helpers import on_app_loop, until
from tests.test_accounts import create, member
from tests.test_d2_handoff import _answer, _row
from tests.test_transcode import mkv_client  # noqa: F401 - fixture
from tests.test_watch_member_view import AVAILABILITY, THEIRS, family  # noqa: F401 - fixture

ROOT = Path(__file__).resolve().parents[1]


pytestmark = pytest.mark.usefixtures("fresh_playback")  # no session or record left from another test


# ----- 4 and 9: a screen's second start while its first is still starting


def test_a_screen_still_starting_waits_instead_of_stopping_another_screen() -> None:
    # The review's case: the phone's first start is under way (busy, by the phone), the TV plays. Before, the phone's
    # second start was given the TV's session to stop.
    with pytest.raises(transcode.TranscodeBusy, match="This screen is still starting"):
        transcode.account_room("hls", "ellis", "PHONE", [("tv", "TV", 1.0)], 2, busy=1, starting=["PHONE"])
    # Its own running session is still the one replaced (switching episodes), starting or not.
    assert transcode.account_room("hls", "ellis", "PHONE", [("tv", "TV", 1.0), ("p", "PHONE", 2.0)], 2, busy=1,
                                  starting=["PHONE"]) == "p"
    # Another screen starting holds a place that can't be taken yet: the third screen takes the LRU one, as before.
    assert transcode.account_room("hls", "ellis", "LAPTOP", [("tv", "TV", 1.0)], 2, busy=1, starting=["PHONE"]) == "tv"
    with pytest.raises(transcode.TranscodeBusy, match="^Your account's other screens are starting"):
        transcode.account_room("hls", "ellis", "LAPTOP", [], 2, busy=2, starting=["PHONE", "TV"])


def test_the_limit_text_says_a_closed_tab_frees_its_place_by_itself() -> None:
    text = transcode._limit_text("hls", 2)
    assert text.startswith("Your account is already playing on 2 other screens, as many as one account can at once.")
    assert text.endswith("A screen closed without stopping frees its place within about 1–3 minutes.")  # day 3: shorter
    assert "1–3 minutes" in transcode._limit_text("encode", 1)
    # The claim is true: event HLS goes after 75 s idle, native VOD after 180 s.
    assert 60 <= transcode.HLS_IDLE_SECONDS <= 180 and 60 <= vod.IDLE_SECONDS <= 180


def test_route_tv_plays_and_the_phone_taps_two_downloading_episodes_quickly(mkv_client, monkeypatch) -> None:  # noqa: F811
    authed, first = mkv_client
    downloads = Path(authed.app.state.cs.settings.downloads_dir)  # type: ignore[attr-defined]
    (downloads / "Show.S01E02.1080p.WEB.H264-GRP.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    second = next(m["id"] for m in authed.get("/api/media", params={"q": "Show"}).json()["items"] if m["id"] != first)
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(30)"])
    chain = gpu.chain

    async def slow_chain(info: dict[str, Any]) -> list[str]:  # an encoder that takes a moment to start, as on the NAS
        await asyncio.sleep(1.0)
        return await chain(info)

    monkeypatch.setattr(gpu, "chain", slow_chain)
    create(authed)
    tv, phone = member(authed), member(authed)  # two screens of one account; their requests go through authed's loop

    def ask(media_id: int) -> str:
        return f"/api/media/{media_id}/hls"

    async def taps(r):
        on_tv = await r.get(ask(first), as_=tv)
        assert on_tv.status_code == 200, on_tv.text
        first_tap = r.start("GET", ask(first), as_=phone)
        await until(lambda: transcode._starting_by)  # the first tap's start is under way
        busy = await r.get(ask(second), as_=phone)  # the second tap while the first episode's encoder still starts
        return on_tv.json()["session"], await first_tap, busy, await r.get(ask(second), as_=phone)

    try:
        tv_session, tapped, busy, again = on_app_loop(authed, taps)
        assert tapped.status_code == 200
        assert busy.status_code == 503 and busy.headers["retry-after"] == "5"  # the player retries
        assert busy.json()["detail"].startswith("This screen is still starting")
        # The retry (the first start is done now) replaces the phone's own first episode, never the TV.
        assert again.status_code == 200
        assert tv_session in transcode._hls and tapped.json()["session"] not in transcode._hls
        name = authed.app.state.cs.settings.cookie_name  # type: ignore[attr-defined]
        assert {s.signin for s in transcode._hls.values()} == {hashlib.sha256(c.cookies[name].encode()).hexdigest()
                                                               for c in (tv, phone)}
    finally:
        async def stop(_r) -> None:  # on the loop that started them
            for sid in list(transcode._hls):
                await transcode.stop_hls(sid)

        on_app_loop(authed, stop)


# ----- 7: the held ask's piece maps


def test_a_members_held_ask_refreshes_only_piece_maps_of_their_own_downloads(authed, family, monkeypatch) -> None:  # noqa: F811
    freshened: list[str] = []

    async def fresh(digest: str, max_age: float) -> None:
        freshened.append(digest)

    pieces = partial.gate_for(authed.app.state.cs).pieces  # type: ignore[attr-defined]
    monkeypatch.setattr(pieces, "fresh", fresh)
    version = family.get(AVAILABILITY).json()["version"]
    unknown = "9" * 40
    held = family.get(AVAILABILITY, params={"wait": 0.3, "since": version, "hashes": f"{THEIRS},{unknown}"})
    assert held.status_code == 200 and THEIRS not in held.text
    assert THEIRS not in freshened and unknown not in freshened, freshened  # someone else's, and one nobody added
    # The administrator's page tracks what it passes, as before.
    version = authed.get(AVAILABILITY).json()["version"]
    authed.get(AVAILABILITY, params={"wait": 0.3, "since": version, "hashes": THEIRS})
    assert THEIRS in freshened


def test_fresh_on_a_hash_qbittorrent_doesnt_know_leaves_no_lock() -> None:
    class Qbit:
        async def piece_states(self, digest: str) -> list[int]:
            if digest.startswith("9"):
                raise RuntimeError("Not Found")
            return [2, 2]

    pieces = partial.Pieces(Qbit())

    async def run() -> None:
        for n in range(50):
            with pytest.raises(RuntimeError):
                await pieces.fresh(f"9{n:039d}", 0.25)
        await pieces.fresh("a" * 40, 0.25)

    asyncio.run(run())
    assert set(pieces._locks) == {"a" * 40} and set(pieces._cache) == {"a" * 40}


# ----- 8: the answer's version


def test_the_version_doesnt_follow_qbittorrents_order() -> None:
    a, b = _row(), _row(hash="b" * 40, phase="queued", label="Waiting to start")
    assert answer_version(_answer(a, b)) == answer_version(_answer(b, a))
    assert answer_version(_answer(a, b)) != answer_version(_answer(a))


# ----- 10: the watchdog's first run


def _fake_proc(proc: Path, tun: str, comm: str = "gluetun-entrypo", device: str = "tun0", igmp: bool = True) -> None:
    """Gluetun's /proc as the host sees it (day 37: the watchdog reads tun0's index there, never by exec)."""
    (proc / "4242" / "net").mkdir(parents=True, exist_ok=True)
    (proc / "4242" / "comm").write_text(f"{comm}\n")
    if not igmp:  # readable, but awk fails on it (as when Gluetun exits between the check and the read)
        (proc / "4242" / "net" / "igmp").unlink(missing_ok=True)
        (proc / "4242" / "net" / "igmp").mkdir(exist_ok=True)
        return
    (proc / "4242" / "net" / "igmp").write_text(
        "Idx\tDevice    : Count Querier\tGroup    Users Timer\tReporter\n1\tlo        :     1      V3\n"
        f"{tun}\t{device}      :     1      V3\n\t\t\t\t010000E0     1 0:00000000\t\t0\n")


def _watchdog(tmp_path: Path, state: Path, tun: str, comm: str = "gluetun-entrypo", *, pid: str = "4242",
              device: str = "tun0", checks: str = "99", igmp: bool = True) -> tuple[str, list[str]]:
    """Run qbit-watchdog.sh against a fake ``docker``: qBittorrent has no network (0 DHT nodes), its way out
    through the VPN works, Gluetun's tun0 has index ``tun``. Returns the script's output and the docker commands it ran."""
    bin_dir, log = tmp_path / "bin", tmp_path / "docker.log"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "docker"
    fake.write_text(f"""#!/usr/bin/env bash
echo "$*" >> {log}
case "$1 $2" in
  "inspect -f") case "$3" in *Pid*) echo {pid} ;; *) echo true ;; esac ;;
  "exec -i") echo '{json.dumps({"conn": "firewalled", "dht": 0, "wanting": 0})}' ;;
  "exec clearstream-qbittorrent") echo 200 ;;  # day 31: the egress check (curl's status code) through the VPN
esac
""")
    fake.chmod(0o755)
    _fake_proc(tmp_path / "proc", tun, comm, device, igmp)
    # CHECKS_NEEDED out of reach: only the new-tunnel rule can restart here.
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE_DIR": str(state), "NODE": "/bin/true",
           "CHECKS_NEEDED": checks, "PROC_ROOT": str(tmp_path / "proc")}
    script = ROOT / "deployment/qbit-watchdog/qbit-watchdog.sh"
    out = subprocess.run([shutil.which("bash") or "/bin/bash", str(script)], env=env,  # noqa: S603
                         capture_output=True, text=True, timeout=30, check=True).stdout
    return out, [line for line in log.read_text().splitlines() if line.startswith("restart")] if log.exists() else []


def test_the_watchdogs_first_run_takes_the_tunnel_already_up_as_handled(tmp_path) -> None:
    state = tmp_path / "state"
    _watchdog(tmp_path, state, "7")  # installed (or updated from a state without tun-handled) on tunnel 7
    assert (state / "qbit-watchdog" / "tun-handled").read_text().strip() == "7"
    since = state / "qbit-watchdog" / "tun-since"
    since.write_text(str(int(time.time()) - 120))  # a minute later: tunnel 7 is past TUNNEL_SETTLE
    out, restarts = _watchdog(tmp_path, state, "7")
    assert restarts == [], out  # before: "new" tunnel 7, restarted on this one bad check
    assert "(2/99)" in out
    # A tunnel Gluetun really recreates afterwards still gets the fast path.
    _watchdog(tmp_path, state, "8")
    since.write_text(str(int(time.time()) - 120))
    out, restarts = _watchdog(tmp_path, state, "8")
    assert restarts == ["restart clearstream-qbittorrent"], out
    assert (state / "qbit-watchdog" / "tun-handled").read_text().strip() == "8"
    assert "exec clearstream-gluetun" not in (tmp_path / "docker.log").read_text()  # day 37: /proc, never an exec


def test_the_watchdog_reads_no_tunnel_from_a_pid_that_isnt_gluetuns(tmp_path) -> None:
    """Day 37: under Docker-in-Docker the PID is the inner daemon's; another process's /proc reads as no tunnel."""
    state = tmp_path / "state"
    _watchdog(tmp_path, state, "7")
    _watchdog(tmp_path, state, "8", comm="dockerd")
    assert (state / "qbit-watchdog" / "tun").read_text().strip() == "none"
    (state / "qbit-watchdog" / "tun-since").write_text(str(int(time.time()) - 120))
    out, restarts = _watchdog(tmp_path, state, "8", comm="dockerd")
    assert restarts == [], out  # #542 review 3: no tunnel read, so no fast restart


@pytest.mark.parametrize("case", ["tun0 not listed", "pid 0", "awk fails mid-read"])
def test_the_watchdog_reads_no_tunnel_when_proc_cant_show_one(tmp_path, case: str) -> None:
    """#542 review 1, 3: Gluetun stopped (PID 0), tun0 not up yet, or its /proc gone mid-read: no tunnel, and the
    unit still exits 0 (``_watchdog`` runs it with check=True)."""
    state = tmp_path / "state"
    _watchdog(tmp_path, state, "7")
    kw: dict[str, Any] = {"tun0 not listed": {"device": "wg0"}, "pid 0": {"pid": "0"}, "awk fails mid-read": {"igmp": False}}
    out, restarts = _watchdog(tmp_path, state, "8", **kw[case])
    assert restarts == [], out
    assert (state / "qbit-watchdog" / "tun").read_text().strip() == "none"
    assert (state / "qbit-watchdog" / "tun-handled").read_text().strip() == "7"


def test_an_ordinary_restart_with_no_tunnel_read_keeps_the_handled_tunnel(tmp_path) -> None:
    """#542 review 2: before, a restart on CHECKS_NEEDED with no tunnel read wrote `none` into tun-handled, so the
    next real reading (the same tunnel) counted as new and restarted qBittorrent again on one bad check."""
    state = tmp_path / "state"
    _watchdog(tmp_path, state, "7")
    out, restarts = _watchdog(tmp_path, state, "7", pid="0", checks="1")
    assert restarts == ["restart clearstream-qbittorrent"], out
    assert (state / "qbit-watchdog" / "tun-handled").read_text().strip() == "7"
