"""Day 32, round 2 of the stranger walkthrough (docs/SOURCES.md "Day 32, round 2"): a real fresh install with no VPN
got "Your sources couldn't hand over any of the 3 copies… Try again" and "The server had a problem", because
``grab.vpn_missing`` judged "down": the crash-looping gluetun's name resolved at the moments it looked. Also here: the
guide's two "Downloads" cards, the bare "null"s, the empty Library's dead end, the once-a-minute traceback and
"Recommended" being a colourised 4K 60 fps copy of a 1968 black-and-white film."""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import grab, watch
from app.providers.base import SearchResult
from app.qbit import QbitUnavailable
from app.releases import ALTERED, Match, Target, altered, build_release, group, match_release
from app.routers.library import empty_words
from tests.conftest import FakeQbit
from tests.test_accounts import create, member

NOTLD = Target("movie", "tt0063350", "Night of the Living Dead", "1968")
ADD = {"provider": "archlinux_releases", "magnet_url": "magnet:?xt=urn:btih:" + "a" * 40, "title": "Arch Linux",
       "license_name": "GPL", "attest_rights": True}


def _state(client: TestClient):
    return client.app.state.cs


def _vpn_folder(client: TestClient) -> Path:
    return _state(client).settings.data_dir / "secrets" / "access" / "vpn"


def _fresh(client: TestClient) -> None:
    """Forget the cached readings, as a new start would."""
    state = _state(client)
    state._grab_downloads = state._grab_refused = None
    state._grab_fails = 0


# --- the verdict ----------------------------------------------------------------------------------------------------
def test_a_fresh_install_without_a_vpn_file_is_vpn_whatever_dns_says(authed: TestClient, monkeypatch) -> None:
    """The rule: never saw a VPN and no gluetun.env in the compose's VPN folder is "vpn". No DNS look at all: on the
    real fresh install the restarting gluetun's name resolved. Fail-before: the old look said "down"."""
    monkeypatch.setattr("socket.getaddrinfo", lambda *_a, **_k: [("gluetun", None)])  # the name resolves
    state = _state(authed)
    assert not grab.ever_seen(state) and not _vpn_folder(authed).exists()
    assert grab.vpn_missing(state) is True
    assert grab.vpn_missing(state, {"state": "unknown"}) is True, "no helper: its card is unknown"


def test_a_gluetun_env_or_a_vpn_once_seen_is_never_vpn(authed: TestClient) -> None:
    state = _state(authed)
    folder = _vpn_folder(authed)
    folder.mkdir(parents=True)
    (folder / "gluetun.env").write_text("")
    assert grab.vpn_missing(state) is True, "an empty gluetun.env: gluetun refuses it too (compose's -s)"
    (folder / "gluetun.env").write_text("CLEARSTREAM_VPN=1\nVPN_SERVICE_PROVIDER=mullvad\n")
    assert grab.vpn_missing(state) is False
    (folder / "gluetun.env").unlink()
    state.db.set_setting(grab.SEEN, "1")  # production: vpn_seen=1, gluetun set up by hand outside the VPN folder
    assert grab.vpn_missing(state) is False
    assert grab.vpn_missing(state, {"state": "unconfigured"}) is True, "the helper's word still counts"


def test_a_gluetun_env_the_app_cannot_look_at_counts_as_there(monkeypatch) -> None:
    """Never "vpn" on "can't tell": a folder the app may not read (vpn-migrate wrote it as root)."""
    def denied(_self: Path, **_k: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "stat", denied)
    files = SimpleNamespace(path=lambda *parts: Path("/nonexistent-cs", *parts))
    assert grab.vpn_file(files) is True


def test_the_real_no_vpn_install_says_vpn_on_get_and_play_and_download(authed: TestClient, fake_qbit: FakeQbit,
                                                                      monkeypatch) -> None:
    """As the real compose ran it: the app starts, its reading at start fails (no download client), the crash-looping
    gluetun's name resolves, then Get & play. The answer is the 424 in words; app.js shows it with Open Settings.
    Fail-before (eb135981, #412 review N4): the start reading marked vpn_seen, so the add was the 503."""
    monkeypatch.setattr("socket.getaddrinfo", lambda *_a, **_k: [("gluetun", None)])
    fake_qbit.fail_with = httpx.ConnectError("gluetun exited 78: no VPN set up")
    _fresh(authed)
    state = _state(authed)
    asyncio.run(grab.read_at_start(state))
    state._grab_refused = None  # the add asks why afresh, as a refusal does once REFUSAL_SECONDS are over
    resp = authed.post("/api/torrents/from-result", json=ADD)
    assert resp.status_code == 424, resp.text
    assert resp.json()["detail"] == grab.VPN_WORDS
    assert "try again" not in resp.json()["detail"].lower() and "server" not in resp.json()["detail"].lower()
    assert not grab.ever_seen(state)


def test_production_vpn_seen_and_gluetun_restarting_still_says_down(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """Production's case (vpn_seen=1, read from its database on day 32): a restart is "down", the old 503, so Get &
    play tries the next copy and offers Try again. Health keeps "aren't answering" with its restart."""
    _state(authed).db.set_setting(grab.SEEN, "1")
    fake_qbit.fail_with = httpx.ConnectError("restarting")
    _fresh(authed)
    assert authed.post("/api/torrents/from-result", json=ADD).status_code == 503
    row = next(p for p in authed.get("/api/admin/health").json()["parts"] if p["id"] == "downloads")
    assert row["state"] == "broken" and row["words"] == "Downloads aren’t answering."
    status = authed.get("/api/system/status").json()
    assert status["downloads_stopped"] is None and status["vpn_off"] is False


# --- the words everywhere ---------------------------------------------------------------------------------------------
def test_health_home_the_guide_and_the_header_say_downloads_are_off_until_a_vpn(authed: TestClient,
                                                                               fake_qbit: FakeQbit) -> None:
    fake_qbit.fail_with = httpx.ConnectError("no VPN")
    _fresh(authed)
    health = authed.get("/api/admin/health").json()
    row = next(p for p in health["parts"] if p["id"] == "downloads")
    assert row["state"] == "look" and row["words"].startswith(grab.VPN_OFF) and "Connectors" in row["words"]
    assert row["fix"] is None, "nothing to restart until a VPN is set up"
    assert health["detail"] == f"Downloads (VPN): {grab.VPN_OFF}. {grab.VPN_HOW}", "Health says why"

    guide = authed.get("/api/firstrun").json()
    assert guide["downloads"]["name"] == "Download client (VPN)"
    assert guide["downloads"]["words"].startswith(grab.VPN_OFF)
    assert guide["libraries"][0]["name"] == "Downloads folder", "never two cards called Downloads"
    assert guide["steps"][-1]["title"] == "Almost ready"
    assert guide["steps"][-1]["text"].startswith(f"{grab.VPN_OFF}, so Get & play can't fetch films yet.")
    assert guide["vpn"] is None, "no second card saying it can't check without the helper"

    _state(authed)._grab_downloads = (time.monotonic(), "vpn")  # Home's reading after OFF_AFTER failures
    hero = grab.hero(_state(authed), admin=True)
    assert hero["title"] == grab.VPN_OFF and "isn’t answering" not in hero["text"]
    assert grab.hero(_state(authed), admin=False)["text"] == grab.VPN_ASK
    status = authed.get("/api/system/status").json()
    assert status["downloads_stopped"] == grab.VPN_OFF and status["vpn_off"] is True


def test_a_failed_first_reading_never_marks_a_vpn_seen(authed: TestClient, fake_qbit: FakeQbit, monkeypatch) -> None:
    """The real no-VPN compose on the Jetson (day 32): the reading at start failed, kept "ok" (no reading yet) and
    marked ``vpn_seen=1``, so every later verdict was "down". Fail-before: ever_seen after the first reading."""
    async def down(_state: object) -> str:
        return "down"  # whatever the why, a failure is never an answer

    monkeypatch.setattr(grab, "_why", down)
    fake_qbit.fail_with = httpx.ConnectError("no route to qbittorrent")
    _fresh(authed)
    state = _state(authed)
    asyncio.run(grab.read_at_start(state))
    assert state._grab_downloads[1] == "ok", "one failure: the last reading (none: ok) stands"
    assert not grab.ever_seen(state)


def test_home_leads_with_downloads_off_from_the_first_reading(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """The reading at start (read_at_start) is one failure; "vpn" needs no second, so the first Home shows the card,
    not a film it can't fetch. Production's "down" still waits for OFF_AFTER failures (#407 B1)."""
    fake_qbit.fail_with = httpx.ConnectError("no VPN")
    _fresh(authed)
    state = _state(authed)
    asyncio.run(grab.read_at_start(state))
    assert state._grab_downloads[1] == "vpn" and grab.hero(state, admin=True)["title"] == grab.VPN_OFF
    state.db.set_setting(grab.SEEN, "1")
    _fresh(authed)
    asyncio.run(grab.read_at_start(state))
    assert state._grab_downloads[1] == "ok", "one failure on an install that had a VPN never flips it"


def test_a_member_hears_who_to_ask(authed: TestClient, fake_qbit: FakeQbit) -> None:
    create(authed)
    other = member(authed)
    fake_qbit.fail_with = httpx.ConnectError("no VPN")
    _fresh(authed)
    resp = other.post("/api/torrents/from-result", json=ADD)
    assert resp.status_code == 424 and resp.json()["detail"] == grab.VPN_MEMBER


def test_the_guide_page_4_points_at_connectors_not_below() -> None:
    from app import access

    card = access.vpn_card(access.Access(Path("/nonexistent-cs")), {}, None, None)
    assert "below" not in card["words"] and "Settings → Connectors" in card["words"]


def test_production_s_vpn_card_without_the_helper_never_says_it_still_needs_one(authed: TestClient) -> None:
    """#412 review N5: production (vpn_seen=1, no helper) read "Downloads still need a VPN" while its VPN worked."""
    from app import access

    state = _state(authed)
    state.db.set_setting(grab.SEEN, "1")
    card = next(c for c in asyncio.run(access.view(state))["cards"] if c["name"] == "vpn")
    assert card["state"] == "unknown" and "still need" not in card["words"], card["words"]
    assert "worked through a VPN here before" in card["words"]


def test_one_name_for_the_sources_page() -> None:
    """Connections (sources) beside Connectors (VPN, access, keys) read as one place; the sources page is Sources."""
    root = Path(__file__).resolve().parents[1]
    html = (root / "app/static/index.html").read_text(encoding="utf-8")
    assert ">Connections<" not in html and ">Sources</h1>" in html
    app_js = (root / "app/static/app.js").read_text(encoding="utf-8")
    assert 'connections: "Sources"' in app_js and '"Open Connections"' not in app_js
    assert "Connections" not in grab.NO_SOURCE_WORDS


def test_the_empty_library_offers_a_file_and_scan_without_a_vpn() -> None:
    words = empty_words(True, "vpn")
    assert words.startswith("Put a film file in the downloads folder (volumes/downloads), then press Scan library.")
    assert "Download a film" not in words
    assert empty_words(True, "ok").startswith("Search for a film and press Get & play, or put a film file")
    assert empty_words(False, "vpn") == grab.VPN_MEMBER


def test_the_empty_library_words_follow_a_vpn_added_without_going_home(authed: TestClient) -> None:
    """#412 review N1: Home's last reading said "vpn"; a VPN was added since and the Library's own read answers, so the
    words offer Get & play at once. Fail-before (c89f0791): they stayed on "Downloads are off" until Home was opened."""
    _state(authed)._grab_downloads = (time.monotonic(), "vpn")
    assert authed.get("/api/library").json()["stats"]["empty"] == empty_words(True, "ok")


def test_the_library_answer_carries_the_empty_words(authed: TestClient, fake_qbit: FakeQbit) -> None:
    fake_qbit.fail_with = httpx.ConnectError("no VPN")
    _state(authed)._grab_downloads = (time.monotonic(), "vpn")
    stats = authed.get("/api/library").json()["stats"]
    assert stats["files"] == 0 and stats["empty"] == empty_words(True, "vpn")


# --- the bare "null" ---------------------------------------------------------------------------------------------------
def test_no_null_reaches_replace_children() -> None:
    """replaceChildren, unlike h(), writes a null as the text "null": guide page 2 (a page's list spread into it),
    Library caretaker (``c.preview && …``) and Library health (``n ? healthMore : null``)."""
    root = Path(__file__).resolve().parents[1] / "app/static"
    assert "...pages[step.id]().filter(Boolean)" in (root / "firstrun.js").read_text(encoding="utf-8")
    for name in ("app.js", "caretaker.js", "firstrun.js", "health.js", "settings.js", "connectors.js"):
        text = (root / name).read_text(encoding="utf-8")
        for call in re.finditer(r"replaceChildren\(", text):
            line = text[call.start():text.find("\n", call.start())]
            if ".filter(Boolean)" in text[call.start():text.find(";\n", call.start())]:
                continue  # the call drops its nulls itself
            assert ": null" not in line, (name, line[:120])
    caretaker = (root / "caretaker.js").read_text(encoding="utf-8")
    assert "c.preview && h(" not in caretaker


# --- the once-a-minute traceback --------------------------------------------------------------------------------------
def test_the_sweeps_say_once_that_the_download_client_is_away(monkeypatch, caplog) -> None:
    """14 ERROR tracebacks in 14 minutes on a no-VPN install; now one WARNING until it answers, then one INFO."""
    answers = [QbitUnavailable("no route"), QbitUnavailable("no route"), QbitUnavailable("no route"), None,
               QbitUnavailable("again")]

    async def sweep(_state: object) -> list[str]:
        exc = answers.pop(0)
        if exc:
            raise exc
        return []

    async def nothing(_state: object) -> None:
        return None

    rounds = 0

    async def sleep(_s: float) -> None:
        nonlocal rounds
        rounds += 1
        if not answers:
            raise asyncio.CancelledError

    monkeypatch.setattr(watch, "sweep_forced", sweep)
    monkeypatch.setattr(watch.race, "sweep_left", nothing)
    monkeypatch.setattr(watch, "sweep_kept", nothing)
    monkeypatch.setattr("app.routers.torrents.sweep_hidden", nothing)
    monkeypatch.setattr(watch.asyncio, "sleep", sleep)
    caplog.set_level(logging.INFO, logger="app.watch")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(watch.keep_sweeper(SimpleNamespace()))
    said = [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "app.watch"]
    assert not [s for s in said if s[0] == "ERROR"], said
    away = [s for s in said if "isn't answering" in s[1]]
    assert [s[0] for s in away] == ["WARNING", "WARNING"], "once per absence: 3 failures, back, then away again"
    assert sum("answers again" in s[1] for s in said) == 1


# --- the first film's ranking -----------------------------------------------------------------------------------------
# archive.org's answer for (night of the living dead) in the curated film collections, 2026-12-04 (the source's own
# query: app/sources/internet_archive.json), trimmed to the items that match the film: identifier, title, year, bytes.
NOTLD_ITEMS = [
    ("night-of-the-living-dead-1968-colorized", "Night Of The Living Dead (1968) Colorized", None, 1159464885),
    ("Night_Of_The_Living_Dead_raw_HD_WS", "Night Of The Living Dead", 1968, 4843135391),
    ("night-of-the-living-dead_1968", "Night of the Living Dead", 1968, 11198108931),
    ("livingDead_4k", "Night of the Living Dead (1968) [colorised, 4k, 60FPS]", None, 6895510943),
    ("notld_201610", "Night of the Living Dead", 1968, 724700396),
    ("NightOfTheLivingDead-MPEG", "Night Of The Living Dead", 1968, 2906505059),
    ("Night.Of.The.Living.Dead_1080p", "Night of the Living Dead", 1968, 62255371453),
    ("NightOfTheLivingDead1968-Restored", "Night of the Living Dead (1968) - restored", None, 2409372044),
    ("Night_of_the_Living_Dead_AVI", "Night of the Living Dead", 1968, 2232365980),
]


def _ia_releases() -> list[dict]:
    from app.watch import _named

    out = []
    for ident, title, year, size in NOTLD_ITEMS:
        result = SearchResult(id=ident, provider="internet_archive", provider_name="Internet Archive", title=title,
                              license_name="Public Domain Mark", license_caveat="", size_bytes=size,
                              published=f"{year}-01-01" if year else None,
                              torrent_url=f"https://archive.org/download/{ident}/{ident}_archive.torrent")
        verdict = match_release(_named(result, object()), NOTLD)
        assert isinstance(verdict, Match), title
        out.append(build_release(result, verdict))
    return out


def test_get_and_play_prefers_the_film_as_made_at_a_sane_size() -> None:
    """Fail-before: Recommended was "[colorised, 4k, 60FPS]" (its "4k" the only known resolution)."""
    releases = _ia_releases()
    choices = group(releases, runtime="96 min")
    lead = next(c for c in choices if c.get("recommended"))["release"]
    assert not ALTERED.search(lead["title"]) and lead["size_bytes"] < 3 * 1024**3, lead["title"]
    order = [r["title"] for r in sorted(releases, key=lambda r: r["play_rank"])]
    tail = order[-3:]
    assert set(tail) == {"Night Of The Living Dead (1968) Colorized", "Night of the Living Dead",
                         "Night of the Living Dead (1968) [colorised, 4k, 60FPS]"}, order
    huge = next(r for r in releases if r["size_bytes"] > 50 * 1024**3)
    assert huge["play_rank"] >= len(releases) - 3, "the 58 GB copy goes last with the altered ones"


def test_altered_names_and_huge_sizes() -> None:
    for name in ("NOTLD (1968) [colorised, 4k, 60FPS]", "Film 1950 Colorized 1080p", "Film.1950.COLOURISED",
                 "Film 1931 AI Upscaled 4K", "Film 1931 upscale", "Film 1940 50fps interpolated", "Film AI-enhanced"):
        assert altered({"title": name}), name
    for name in ("Night of the Living Dead (1968) - restored", "Film 1950 25fps", "The Colorist 2019 1080p",
                 "Film 1080p WEB-DL", "Remastered 1968"):
        assert not altered({"title": name}), name
    big = {"title": "Film 1968", "kind": "movie", "size_bytes": 58 * 1024**3, "provider": "internet_archive"}
    assert altered(big, runtime="96 min") and not altered(big, "quality", "96 min"), "unless best quality is asked"


def test_a_frame_rate_alone_is_no_tag() -> None:
    """#412 review N2: native high-frame-rate films. Fail-before: the old rule's (48|50|60|120)fps."""
    for name in ("Gemini Man 2019 2160p UHD BluRay 60fps HDR", "The Hobbit An Unexpected Journey 2012 HFR 48fps 1080p",
                 "Billy Lynns Long Halftime Walk 2016 120fps 2160p"):
        assert not altered({"title": name}), name


def test_the_size_rule_is_the_public_domain_sources_only_and_needs_a_runtime() -> None:
    """#412 review S1: the 58 GB archive.org copy goes last only with a known runtime; an indexer's is never sized."""
    big = {"title": "Night of the Living Dead 1968", "kind": "movie", "size_bytes": 62255371453,
           "provider": "internet_archive"}
    assert altered(big, runtime="96 min")
    assert not altered(big, runtime=""), "no runtime: never a guess"
    assert not altered({**big, "provider": "catalog_rackett"}, runtime="96 min"), "an indexer's copy keeps its place"


# Real UHD remux sizes from a normal indexer (the #412 review's run on production's index: Back to the Future 62 GB / 103 min,
# Fargo, Inception 93 GB / 148 min, Groundhog Day IMAX), beside the smaller copies of each film.
UHD_REMUXES = [("Back to the Future 1985 2160p UHD BluRay REMUX HDR HEVC", 62, "103 min"),
               ("Inception 2010 2160p UHD BluRay REMUX HDR HEVC Atmos", 93, "148 min"),
               ("Groundhog Day 1993 IMAX 2160p UHD BluRay REMUX HDR HEVC", 95, "169 min"),
               ("Fargo 1996 2160p UHD BluRay REMUX HDR HEVC", 60, "98 min"),
               ("The Princess Bride 1987 2160p UHD BluRay REMUX HDR HEVC", 78, "142 min")]


def test_real_uhd_remuxes_from_an_indexer_keep_their_place() -> None:
    """#412 review S1 (the lead): Get & play's order on a normal indexer is today's, with or without a runtime, for
    every preference. Fail-before (c89f0791): the 80 Mbit/s cut moved them (Inception 6 → 56)."""
    from app import releases

    for title, gb, runtime in UHD_REMUXES:
        film = title.split(" 2160p")[0]
        rels = [{"title": title, "tier": "2160", "size_bytes": gb * 10**9, "seeders": 12, "languages": [],
                 "english": True, "kind": "movie", "provider": "catalog_rackett",
                 "quality": {"resolution": 2160}, "compat": {"level": "likely"}}]
        for i, (tier, size, seeds) in enumerate([("2160", 18, 40), ("1080", 12, 60), ("1080", 2.5, 90), ("720", 1.2, 30),
                                                 ("2160", 70, 5), ("1080", 35, 8)]):
            rels.append({"title": f"{film} {tier}p copy {i}", "tier": tier, "size_bytes": int(size * 10**9),
                         "seeders": seeds, "languages": [], "english": True, "kind": "movie",
                         "provider": "catalog_rackett", "quality": {"resolution": int(tier)},
                         "compat": {"level": "likely"}})
        for prefer in ("balanced", "smaller", "seeders"):
            for rt in (runtime, ""):
                def order(rels=rels, prefer=prefer, rt=rt) -> list:
                    copies = [dict(r) for r in rels]
                    choices = group(copies, runtime=rt, prefer=prefer)
                    return [(c["tier"], c["release"]["title"], bool(c.get("recommended"))) for c in choices] + sorted(
                        (r["play_rank"], r["title"]) for r in copies)

                now = order()
                real = releases.altered
                releases.altered = lambda r, *_a, real=real, **_k: bool(releases.ALTERED.search(str(r.get("title"))))
                try:
                    before = order()
                finally:
                    releases.altered = real
                assert now == before, (title, prefer, rt)


# --- the real-compose script never runs on a host with Clearstream (#412 review B1) ----------------------------------
SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ootb/no-vpn-compose.sh"


def _dry_run(tmp_path: Path, ps: str, images: str = "", host: str = "arm64-runner") -> subprocess.CompletedProcess:
    """The script's --dry-run with a fake docker (its ps and images answers) and uname on PATH."""
    shims = tmp_path / "bin"
    shims.mkdir()
    (shims / "docker").write_text('#!/bin/sh\ncase "$1" in ps) printf "%s" "$FAKE_PS";; images) printf "%s" '
                                  '"$FAKE_IMAGES";; *) echo "unexpected docker $*" >&2; exit 9;; esac\n')
    (shims / "uname").write_text(f'#!/bin/sh\necho {host}\n')
    for shim in shims.iterdir():
        shim.chmod(0o755)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "docker-compose.yml").write_text("name: clearstream\nservices: {}\n")
    env = {"PATH": f"{shims}:/usr/bin:/bin", "FAKE_PS": ps, "FAKE_IMAGES": images}
    command = ["bash", str(SCRIPT), "--dry-run", str(tree)]  # the repo's own script, a fixed command
    return subprocess.run(command, capture_output=True, text=True, env=env, timeout=30, check=False)  # noqa: S603


def test_the_compose_script_refuses_production_s_host(tmp_path: Path) -> None:
    """Fail-before (c89f0791): no guard but the tree's `name: clearstream` (and no --dry-run)."""
    production = ("clearstream-app|clearstream|/home/user/.config/clearstream/docker-compose.yml\n"
                  "clearstream-engine|clearstream|/home/user/.config/clearstream/docker-compose.yml\n")
    run = _dry_run(tmp_path, production, "clearstream-nas:before-eb13598-20261204T170242Z\n", host="nas")
    assert run.returncode == 4, run.stderr
    for why in ("compose project clearstream", "named clearstream-app", "runs from /home/user/.config/clearstream",
                "production deploy backup", "nas is the owner's server"):
        assert why in run.stderr, (why, run.stderr)
    assert "unexpected docker" not in run.stderr, "nothing but ps and images before the checks pass"


def test_the_compose_script_refuses_a_lone_clearstream_container_and_a_leftover_run(tmp_path: Path) -> None:
    run = _dry_run(tmp_path, "clearstream-gluetun||\n")
    assert run.returncode == 4 and "named clearstream-gluetun" in run.stderr
    (tmp_path / "bin").rename(tmp_path / "bin1")
    (tmp_path / "tree").rename(tmp_path / "tree1")
    run = _dry_run(tmp_path, "ootb-app|clearstream-ootb|/storage/x/docker-compose.yml\n")
    assert run.returncode == 4 and "compose project clearstream-ootb" in run.stderr


def test_the_compose_script_runs_as_its_own_project_on_a_test_host(tmp_path: Path) -> None:
    run = _dry_run(tmp_path, "GITEA-ACTIONS-TASK-1-JOB-test||\nordertest-init-1|ordertest|/storage/o/compose.yml\n",
                   "clearstream-nas:local\n")
    if Path("/home/user/.config/clearstream").exists():  # the owner's server: refused whatever docker says
        assert run.returncode == 4 and "/home/user/.config/clearstream exists" in run.stderr
        return
    assert run.returncode == 0, run.stderr
    assert "-p clearstream-ootb" in run.stdout and "override" not in SCRIPT.read_text(encoding="utf-8").split(
        "set -euo pipefail", 1)[1], "caps go in a temporary file, never TREE's docker-compose.override.yml"


# --- the #412 follow-up: a failed mktemp never reaches the trap's rm, and the environment can't redirect the run ----
COMPOSE_WITH_ROOTS = ("name: clearstream\nservices:\n  app:\n    volumes:\n    - ${DATA_ROOT:-./volumes/data}:/data\n"
                      "    ports:\n    - ${CLEARSTREAM_BIND:-127.0.0.1}:8000:8000\n")


def _run_script(tmp_path: Path, mktemp: str, env_extra: dict[str, str] | None = None,
                dotenv: bool = False) -> tuple[subprocess.CompletedProcess, str]:
    """A real (not dry) run on a clean fake host: docker answers only ps and images (anything else fails), uname says
    a test host, ``mktemp`` is the given shell body, and every ``rm`` is logged and refused. The owner-server path check
    points at a folder that doesn't exist, so this runs on the owner's server too. Returns the run and the rm log."""
    shims = tmp_path / "bin"
    shims.mkdir()
    log = tmp_path / "rm.log"
    (shims / "docker").write_text('#!/bin/sh\ncase "$1" in ps|images) ;; *) echo "docker $*" >> "$DOCKER_LOG"; '
                                  'exit 9;; esac\n')
    (shims / "uname").write_text("#!/bin/sh\necho arm64-runner\n")
    (shims / "mktemp").write_text(f"#!/bin/sh\n{mktemp}\n")
    (shims / "rm").write_text(f'#!/bin/sh\necho "$*" >> {log}\nexit 1\n')
    for shim in shims.iterdir():
        shim.chmod(0o755)
    script = tmp_path / "no-vpn-compose.sh"
    script.write_text(SCRIPT.read_text(encoding="utf-8").replace("/home/user/.config/clearstream",
                                                                 str(tmp_path / "no-such-config")))
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "docker-compose.yml").write_text(COMPOSE_WITH_ROOTS)
    if dotenv:
        (tree / ".env").write_text("DATA_ROOT=/srv/real-install\n")
    env = {"PATH": f"{shims}:/usr/bin:/bin", "DOCKER_LOG": str(tmp_path / "docker.log"), "TMPDIR": str(tmp_path),
           **(env_extra or {})}
    run = subprocess.run(["bash", str(script), str(tree)], capture_output=True, text=True, env=env,  # noqa: S603, S607
                         timeout=30, check=False)
    return run, log.read_text() if log.exists() else ""


@pytest.mark.parametrize("mktemp", ["exit 1", "echo /", "echo /etc", "echo"])
def test_a_failed_or_odd_mktemp_stops_before_any_trap_or_rm(tmp_path: Path, mktemp: str) -> None:
    """The #412 follow-up: with CAPS=$(mktemp -d)/caps.yml after the trap, a failed mktemp left CAPS "/caps.yml" and
    the trap ran rm -r "/". Fail-before (1feb4902): rm is called (with "/")."""
    run, rms = _run_script(tmp_path, mktemp)
    assert run.returncode == 5, (run.returncode, run.stderr)
    assert "nothing was started" in run.stderr
    assert rms == "", f"rm ran: {rms!r}"
    assert not (tmp_path / "docker.log").exists(), "no docker call beyond the host checks"


def test_the_environment_or_a_dotenv_can_t_point_the_run_at_a_real_install(tmp_path: Path) -> None:
    run, rms = _run_script(tmp_path, "echo never-reached", {"DATA_ROOT": "/home/user/projects/clearstream/x",
                                                            "CLEARSTREAM_BIND": "192.0.2.1", "TZ": "UTC"}, dotenv=True)
    assert run.returncode == 4, run.stderr
    assert "DATA_ROOT is set" in run.stderr and "CLEARSTREAM_BIND is set" in run.stderr
    assert "TZ is set" not in run.stderr, "TZ, PUID and PGID change no folder"
    assert "TREE has a .env" in run.stderr and rms == ""
    # #416 review S1 (merge desk): COMPOSE_ENV_FILES names env files anywhere (a DATA_ROOT in one moves the binds).
    (tmp_path / "envfiles").mkdir()
    run, rms = _run_script(tmp_path / "envfiles", "echo never-reached", {"COMPOSE_ENV_FILES": "/x.env"})
    assert run.returncode == 4 and "COMPOSE_ENV_FILES is set" in run.stderr and rms == "", run.stderr


def test_the_empty_library_never_asks_qbittorrent_itself(authed: TestClient, fake_qbit: FakeQbit, monkeypatch) -> None:
    """The #412 follow-up: with the client down and Home's reading stale, the Library used grab.downloads_soon, which
    starts a background reading. Fail-before (1feb4902): it was called."""
    asked: list[int] = []
    monkeypatch.setattr(grab, "downloads_soon", lambda _s: asked.append(1) or "ok")
    fake_qbit.fail_with = httpx.ConnectError("down")
    _state(authed)._grab_downloads = (time.monotonic() - grab.CHECK_SECONDS - 1, "vpn")
    fake_qbit.calls.clear()
    stats = authed.get("/api/library").json()["stats"]
    assert asked == [] and stats["empty"] == empty_words(True, "vpn")
    # #416 review N1: whatever the route asks, only the Library's own torrent list goes to qBittorrent.
    assert set(fake_qbit.calls) <= {"/api/v2/torrents/info"}, fake_qbit.calls
