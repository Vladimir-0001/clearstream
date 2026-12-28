"""Day 32 (docs/SOURCES.md): something to grab on day one, and honest words. The stranger walkthrough of day 31 found a
fresh install with nothing to grab from (a "Local index" nobody set up; the public-domain source off and never
mentioned) and errors that hid a cause the server knew ("try again in a moment", "The server had a problem")."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

from app import grab
from app.config import Settings
from app.providers.base import SearchResult
from app.providers.catalog import LocalIndexProvider
from app.releases import Match, Target, match_release
from app.watch import _named
from tests.conftest import FakeQbit, login
from tests.test_accounts import create, member
from tests.test_sources import ARCH_MAGNET

NOTLD = Target("movie", "tt0063350", "Night of the Living Dead", "1968")


def _state(client: TestClient):
    return client.app.state.cs


def _home(client: TestClient, monkeypatch) -> dict:
    """Home's answer, with a fixed slate (the catalog is offline in tests)."""
    async def slate(_state: object, _user: str, *, refresh: bool = False) -> dict:
        return {"hero": {"id": "tt1375666", "title": "Inception"}, "for_you": [], "explore": []}

    monkeypatch.setattr("app.recommend.recommendations", slate)
    return client.get("/api/entertainment/recommendations").json()


def test_a_fresh_install_has_the_public_domain_source_on() -> None:
    assert Settings.model_fields["providers_enabled"].default_factory() == ["internet_archive"]


def test_a_public_domain_item_s_year_counts_toward_get_and_play() -> None:
    """The Internet Archive names "Night of the Living Dead" and gives 1968 apart: before, "No year"."""
    item = SearchResult(id="a", provider="internet_archive", provider_name="Internet Archive",
                        title="Night of the Living Dead", license_name="Public Domain Mark", license_caveat="",
                        published="1968-01-01")
    assert not isinstance(match_release(item.title, NOTLD), Match), "the name alone has no year"
    assert _named(item, object()) == "Night of the Living Dead 1968"
    assert isinstance(match_release(_named(item, object()), NOTLD), Match)
    remake = item.model_copy(update={"published": "1990-01-01"})
    assert not isinstance(match_release(_named(remake, object()), NOTLD), Match), "the 1990 remake isn't the film"
    named = item.model_copy(update={"title": "Night Of The Living Dead 720p 1968"})
    assert _named(named, object()) == named.title, "a name with its own year is kept as it is"


def test_the_guide_says_where_films_come_from_and_keeps_the_source_in_one_click(authed: TestClient) -> None:
    view = authed.get("/api/firstrun").json()
    assert [s["id"] for s in view["steps"]][:3] == ["account", "library", "sources"]
    assert view["steps"][2]["title"] == "Where films come from"
    archive = next(s for s in view["sources"] if s["id"] == "internet_archive")
    assert archive["public"] and archive["on"] and archive["kind"] == "public"
    assert view["grab"]["state"] == "ok" and "Internet Archive" in view["grab"]["words"]
    assert "optional" not in next(s for s in view["steps"] if s["id"] == "downloads")["text"].lower()

    assert authed.put("/api/sources/public/internet_archive", json={"on": False}).status_code == 204
    assert "internet_archive" not in _state(authed).registry.enabled
    off = next(s for s in authed.get("/api/firstrun").json()["sources"] if s["id"] == "internet_archive")
    assert off["on"] is False
    assert _state(authed).db.get_setting(grab.OFF) == '["internet_archive"]', "kept across restarts"
    grab.apply_off(_state(authed))
    assert "internet_archive" not in _state(authed).registry.enabled

    assert authed.put("/api/sources/public/internet_archive", json={"on": True}).status_code == 204
    assert "internet_archive" in _state(authed).registry.enabled
    assert authed.put("/api/sources/public/catalog_x", json={"on": True}).status_code == 404


def test_only_the_administrator_keeps_or_tests_a_source(authed: TestClient) -> None:
    create(authed)
    other = member(authed)
    assert other.put("/api/sources/public/internet_archive", json={"on": False}).status_code == 403
    assert other.post("/api/catalogs/test", json={"url": "http://index.example/api"}).status_code == 403


def test_test_indexer_answers_in_words_and_saves_nothing(authed: TestClient) -> None:
    answer = authed.post("/api/catalogs/test", json={"url": "http://index.example/api", "api_key": "k"}).json()
    assert answer["ok"] is False and answer["words"].startswith("It didn’t answer as an indexer")
    assert all(c["id"] != "catalog_test" for c in authed.get("/api/catalogs").json())
    assert authed.post("/api/catalogs/test", json={"url": "ftp://x"}).status_code == 422


def test_no_source_says_add_one_not_try_again(make_client: Callable[[Settings], TestClient], settings: Settings,
                                              monkeypatch) -> None:
    client = make_client(settings.model_copy(update={"providers_enabled": []}))
    login(client)
    resp = client.get("/api/search", params={"q": "x"})
    assert resp.status_code == 409 and resp.json()["detail"] == grab.NO_SOURCE_WORDS
    view = client.get("/api/firstrun").json()
    assert view["working"] == 0 and view["steps"][-1]["title"] == "Almost ready"
    home = _home(client, monkeypatch)
    assert home["hero"] is None and home["setup"]["actions"][0] == {"label": "Add a source", "href": "#/connections"}


def test_home_features_titles_once_the_install_can_grab(authed: TestClient, monkeypatch) -> None:
    _state(authed)._grab_downloads = (time.monotonic(), "ok")
    home = _home(authed, monkeypatch)
    assert "setup" not in home and home["hero"]["title"] == "Inception"


ADD = {"provider": "archlinux_releases", "magnet_url": ARCH_MAGNET, "title": "Arch Linux 2026.09.01",
       "license_name": "GPL", "attest_rights": True}


def test_no_vpn_says_so_on_a_download(authed: TestClient, fake_qbit: FakeQbit, monkeypatch) -> None:
    """No VPN at all (no helper, no gluetun.env, never seen one): a 4xx in words, never "The server had a problem"."""
    fake_qbit.fail_with = httpx.ConnectError("no route to qbittorrent")
    _state(authed)._grab_downloads = None
    _state(authed)._grab_fails = grab.OFF_AFTER - 1  # Home's reading: one failure already seen (two flip it)
    resp = authed.post("/api/torrents/from-result", json={
        "provider": "archlinux_releases", "magnet_url": ARCH_MAGNET, "title": "Arch Linux 2026.09.01",
        "license_name": "GPL", "attest_rights": True})
    assert resp.status_code == 424, resp.text
    assert resp.json()["detail"] == grab.VPN_WORDS
    assert "qbittorrent" not in resp.json()["detail"].lower(), "app.js friendlyError would hide it"
    _state(authed)._grab_downloads = (time.monotonic(), "vpn")  # Home's reading after two failures (tested below)
    home = _home(authed, monkeypatch)
    assert home["setup"]["title"] == grab.VPN_OFF and home["setup"]["text"] == grab.VPN_HOW  # day 32, round 2
    step = authed.get("/api/firstrun").json()
    assert step["downloads"]["state"] == "off" and "VPN" in step["downloads"]["words"]
    assert step["steps"][-1]["title"] == "Ready to watch"
    _state(authed).db.set_setting(grab.SEEN, "1")  # one was set up and is gone: that is something to mend
    step = authed.get("/api/firstrun").json()
    assert step["downloads"]["state"] == "look" and step["steps"][-1]["title"] == "Almost ready"


def test_production_without_a_helper_says_down_never_vpn(authed: TestClient, fake_qbit: FakeQbit, monkeypatch) -> None:
    """#407 B1: production has no host helper, no secrets/access folder and a VPN set up by hand, seen once
    (``vpn_seen=1``, read from production's database on day 32). A qBittorrent restart or a crash-looping gluetun there
    is "down": the old 503, so Get & play tries the next copy and offers Try again; never "need a VPN"."""
    state = _state(authed)
    state.db.set_setting(grab.SEEN, "1")
    assert not (state.settings.data_dir / "secrets" / "access").exists()
    fake_qbit.fail_with = httpx.ConnectError("restarting")
    resp = authed.post("/api/torrents/from-result", json=ADD)
    assert resp.status_code == 503, resp.text
    step = authed.get("/api/firstrun").json()["downloads"]
    assert step["state"] == "broken" and "VPN" not in step["words"]


def test_a_vpn_saved_in_connectors_with_the_client_down_is_down(authed: TestClient, fake_qbit: FakeQbit,
                                                                monkeypatch) -> None:
    state = _state(authed)
    folder = state.settings.data_dir / "secrets" / "access" / "vpn"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "gluetun.env").write_text("VPN_SERVICE_PROVIDER=mullvad\n")
    fake_qbit.fail_with = httpx.ConnectError("down")
    assert authed.post("/api/torrents/from-result", json=ADD).status_code == 503


def test_vpn_needs_positive_evidence() -> None:
    """The helper's "unconfigured" is evidence; its "unknown" (no helper) alone never is; a VPN it sees is a VPN."""
    state = SimpleNamespace(settings=SimpleNamespace(data_dir=Path("/nonexistent-cs")), _access=None)
    assert grab.vpn_missing(state, {"state": "unconfigured"}) is True
    assert grab.vpn_missing(state, {"state": "outside"}) is False
    assert grab.vpn_missing(state, {"state": "degraded"}) is False


def test_a_vpn_container_that_is_gone_on_an_install_that_had_one_is_down(authed: TestClient, fake_qbit: FakeQbit,
                                                                         monkeypatch) -> None:
    """#407 B1' (merge desk): Docker drops a stopped, restarting or recreating container's name, and a crash-looping
    gluetun's restart wait outlasts the second look. Production (no helper, nothing saved) whose gluetun is down must
    read "down", never "need a VPN". The download client answering once is what marks it. Fail-before: 424."""
    state = _state(authed)
    asyncio.run(grab.downloads(state))  # Home's reading: the client answers, so this install has its VPN
    state._grab_downloads = state._grab_refused = None
    fake_qbit.fail_with = httpx.ConnectError("gluetun is restarting")
    resp = authed.post("/api/torrents/from-result", json=ADD)
    assert resp.status_code == 503, resp.text
    assert grab.ever_seen(state)
    assert grab.vpn_missing(state, {"state": "unconfigured"}) is True, "the helper's word still counts"


def test_only_the_client_answering_marks_it(authed: TestClient, fake_qbit: FakeQbit, monkeypatch) -> None:
    """Re-check N2: a gluetun with no set-up crash-loops; only the download client answering marks the install. A
    failed write of the mark is never "not answering" (S1)."""
    state = _state(authed)
    assert grab.vpn_missing(state) is True and not grab.ever_seen(state)

    def full(_state: object) -> None:
        raise OSError("database or disk is full")

    marks = grab.seen
    monkeypatch.setattr(grab, "seen", full)
    for _ in range(grab.OFF_AFTER + 1):
        state._grab_downloads = None
        assert asyncio.run(grab.downloads(state)) == "ok"
    assert state._grab_fails == 0
    monkeypatch.setattr(grab, "seen", marks)
    state._grab_downloads = None  # a fresh start: no reading yet
    asyncio.run(grab.read_at_start(state))
    assert grab.ever_seen(state) and grab.vpn_missing(state) is False, "the reading at start marks it"


def test_a_member_told_no_vpn_hears_who_to_ask(authed: TestClient, fake_qbit: FakeQbit, monkeypatch) -> None:
    """#407 N6: a member can't open Settings → Connectors; the 424 says who to ask. Fail-before: VPN_WORDS."""
    create(authed)
    other = member(authed)
    fake_qbit.fail_with = httpx.ConnectError("no route to qbittorrent")
    resp = other.post("/api/torrents/from-result", json=ADD)
    assert resp.status_code == 424, resp.text
    assert resp.json()["detail"] == grab.VPN_MEMBER


def _ns(version: Callable[[], object]) -> SimpleNamespace:
    return SimpleNamespace(qbit=SimpleNamespace(version=version))


def test_home_never_flips_on_one_slow_reading(monkeypatch) -> None:
    """#407 B1: one failed or slow version call keeps the last good reading; OFF_AFTER in a row say why."""
    async def fails() -> str:
        raise TimeoutError

    async def why(_state: object) -> str:
        return "down"

    monkeypatch.setattr(grab, "_why", why)
    state = _ns(fails)
    state._grab_downloads = (time.monotonic() - grab.CHECK_SECONDS - 1, "ok")
    assert asyncio.run(grab.downloads(state)) == "ok", "one failure: the last good reading stands"
    state._grab_downloads = (time.monotonic() - grab.CHECK_SECONDS - 1, "ok")
    assert asyncio.run(grab.downloads(state)) == "down", "two in a row"


def test_the_why_is_kept_and_never_a_500(monkeypatch) -> None:
    """#407 S2 (kept REFUSAL_SECONDS) and S3 (an exception is "down")."""
    asked: list[int] = []

    def broken(_state: object, _card: object = None) -> bool:
        asked.append(1)
        raise RuntimeError("disk")

    monkeypatch.setattr(grab, "vpn_missing", broken)
    state = SimpleNamespace(settings=SimpleNamespace(data_dir=Path("/nonexistent-cs")))
    assert asyncio.run(grab.refused(state)) == "down"
    assert asyncio.run(grab.refused(state)) == "down" and len(asked) == 1, "the second refusal is instant"


def test_a_members_hero_never_points_at_settings(monkeypatch) -> None:
    """#407 N5."""
    monkeypatch.setattr(grab, "working", lambda _s: ["Internet Archive"])
    for reading, words in (("down", grab.DOWN_MEMBER), ("vpn", grab.VPN_ASK)):  # the title says off until a VPN
        monkeypatch.setattr(grab, "downloads_soon", lambda _s, r=reading: r)
        member_hero = grab.hero(object(), admin=False)
        assert member_hero["text"] == words and all("#/system" not in a["href"] for a in member_hero["actions"])
        assert grab.hero(object(), admin=True)["actions"][0]["href"] == "#/system"


def test_get_and_play_never_waits_long_on_a_bundled_source(monkeypatch) -> None:
    """#407 S1: PUBLIC_PLAY_SECONDS, then the lookup goes on without it; the search itself runs on (its cache)."""
    from app import watch
    from app.providers import ProviderError

    monkeypatch.setattr(watch, "PUBLIC_PLAY_SECONDS", 0.05)

    async def run() -> list[str]:
        release, done, finished = asyncio.Event(), asyncio.Event(), []

        async def slow() -> str:
            await release.wait()  # answers only once the lookup has given up on it
            finished.append("late")
            done.set()
            return "late"

        try:
            await asyncio.wait_for(watch._capped(slow()), 5)
            raise AssertionError("the cap didn't stop the wait")
        except ProviderError as exc:
            assert "Didn’t answer within" in str(exc)
        release.set()
        await asyncio.wait_for(done.wait(), 5)
        return finished

    assert asyncio.run(run()) == ["late"], "not cancelled: it finished in the background"


def test_films_come_only_from_curated_collections(authed: TestClient, upstream) -> None:
    """#407 B3 (lead decision): for video, archive.org's curated public-domain collections only; a self-declared
    Creative Commons licence on an open upload never makes a film a default source. Other media keep the licence."""
    def rendered(media_type: str) -> str:
        assert authed.get("/api/search", params={"q": "night", "provider": "internet_archive",
                                                 "media_type": media_type}).status_code == 200
        return dict(upstream.requests[-1].url.params.multi_items())["q"]

    video = rendered("video")
    assert video == "(night) AND mediatype:(movies) AND collection:(feature_films OR publicdomainmovies OR prelinger)"
    assert "licenseurl" not in video and "opensource_movies" not in video
    assert "licenseurl:" in rendered("audio")


def test_an_administrators_own_source_is_not_public() -> None:
    """#407 N2."""
    assert "internet_archive" in grab.bundled_ids() and "example_pd" not in grab.bundled_ids()


def test_a_local_index_nobody_set_up_is_skipped_and_explained(authed: TestClient) -> None:
    state = _state(authed)
    local = LocalIndexProvider(state.http, "http://gluetun:3333/torznab/api")
    state.registry.providers[local.id] = local
    state.registry.enabled.append(local.id)
    assert not local.dormant() and "Local index" in grab.working(state), "not known yet: asked"
    for _ in range(3):
        local.record("", "failed", "Source unreachable")
    assert local.dormant() and local.asleep() and "Local index" not in grab.working(state)
    assert local not in state.releases._providers()
    local.outcomes[""] = type(local.outcomes[""])([(t - 120, k, e) for t, k, e in local.outcomes[""]],
                                                  maxlen=local.outcomes[""].maxlen)
    assert local.dormant() and not local.asleep(), "a minute on: still not set up, but asked again"
    assert local in state.releases._providers() and "Local index" not in grab.working(state)
    assert next(c for c in authed.get("/api/catalogs").json() if c.get("local"))["words"].startswith("Not set up")
    row = next(c for c in authed.get("/api/catalogs").json() if c.get("local"))
    assert row["words"].startswith("Not set up")
    local.record("", "ok", None)
    assert not local.dormant(), "one answer and it's a source again"


def test_a_slow_local_index_at_boot_is_starting_not_unset(authed: TestClient) -> None:
    """#407 N3: timeouts are a slow index starting up; only refusals say nobody set it up."""
    state = _state(authed)
    local = LocalIndexProvider(state.http, "http://gluetun:3333/torznab/api")
    state.registry.providers[local.id] = local
    for _ in range(3):
        local.record("", "slow", "Timed out")
    assert not local.dormant() and local.never_answered()
    assert next(c for c in authed.get("/api/catalogs").json() if c.get("local"))["words"].startswith("Starting")


def test_the_start_probe_marks_a_missing_local_index(authed: TestClient, monkeypatch) -> None:
    state = _state(authed)
    local = LocalIndexProvider(state.http, "http://gluetun:3333/torznab/api")
    state.registry.providers[local.id] = local
    real = asyncio.sleep
    monkeypatch.setattr(grab.asyncio, "sleep", lambda _s: real(0))
    asyncio.run(grab.probe_local(state))
    assert local.dormant()


def test_no_insider_words_reach_a_stranger() -> None:
    from pathlib import Path

    for path in ("app/hosthealth.py", "app/routers/hosthealth.py", "app/static/health.js", "app/static/connectors.js"):
        text = Path(path).read_text(encoding="utf-8")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("#", "//")))
        assert "Ask the lead" not in code and "ask the lead" not in code, path
        assert "The family’s" not in code and "your family" not in code, path
