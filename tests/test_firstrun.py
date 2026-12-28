"""Day 31: the first-run setup (docs/SETUP.md "The first-run setup"; app/routers/firstrun.py). A new install's first
administrator gets the guide; an install that had its administrator never does (production), unless its administrator
asks again. The guide's folders are as the library scan saw them, and the guide changes none (the review of #394)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.config import Settings
from app.deps import require_admin
from app.indexer import MediaIndexer
from tests.test_accounts import MEMBER_PASSWORD, create, member


def _new_install(make_client: Callable[[Settings], TestClient], settings: Settings, **update: object) -> TestClient:
    client = make_client(settings.model_copy(update={"admin_password_hash": None, **update}))
    answer = client.post("/api/auth/setup", json={
        "bootstrap_token": settings.bootstrap_token_path.read_text().strip(), "password": MEMBER_PASSWORD})
    assert answer.status_code == 200, answer.text
    assert answer.json()["firstrun"] is True, "the new install's administrator gets the guide"
    client.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
    return client


def test_a_new_install_opens_the_guide_until_done(make_client, settings) -> None:
    client = _new_install(make_client, settings)
    assert client.get("/api/auth/session").json()["firstrun"] is True
    assert client.get("/api/firstrun").json()["pending"] is True
    assert client.post("/api/firstrun/done").json() == {"pending": False}
    assert client.get("/api/auth/session").json()["firstrun"] is False, "done or skipped: not again by itself"
    assert client.post("/api/firstrun/again").json() == {"pending": True}
    assert client.get("/api/auth/session").json()["firstrun"] is True, "Settings' Run setup again"


def test_an_install_that_had_its_administrator_never_sees_it(authed: TestClient) -> None:
    """Production: configured before the guide existed, so the setting was never made."""
    assert authed.get("/api/auth/session").json()["firstrun"] is False
    assert authed.get("/api/firstrun").json()["pending"] is False


def test_a_member_never_gets_it_nor_reads_it(make_client, settings) -> None:
    client = _new_install(make_client, settings)
    create(client)
    other = member(client)
    assert other.get("/api/auth/session").json()["firstrun"] is False
    assert other.get("/api/firstrun").status_code == 403
    assert other.post("/api/firstrun/done").status_code == 403


def test_the_guide_says_each_part_in_words_and_never_a_secret(make_client, settings) -> None:
    client = _new_install(make_client, settings)
    view = client.get("/api/firstrun").json()
    assert [f["name"] for f in view["libraries"]] == ["Downloads folder"]
    assert view["libraries"][0]["state"] in ("ready", "reading") and "can_mark" not in view["libraries"][0], "read only"
    assert view["downloads"]["state"] == "ok" and "connected" in view["downloads"]["words"]
    assert {k["name"] for k in view["keys"]} >= {"tmdb", "opensubtitles"}
    assert all(k["without"].startswith("Without it") for k in view["keys"]), "what goes without each"
    assert "api_key" not in str(view["keys"]), "never a field or a value"


def _films(root: Path, count: int) -> None:
    for i in range(count):
        (root / f"Film.{i:02d}.2020.mkv").write_bytes(b"video")


def test_the_library_page_reads_the_scan_and_changes_nothing(make_client, settings, tmp_path: Path) -> None:
    """The review of #394, B1/B2: a folder was called "ready, mark it" from any entry in it (a late drive's bare mount
    point with one download; an empty Films folder), and the guide could place the marker, which switches the
    library guard off. Now each folder is as the scan last saw it, and the guide changes nothing."""
    films, shows = tmp_path / "Films", tmp_path / "Shows"
    films.mkdir()
    (shows / "Films").mkdir(parents=True)  # a bare folder with only an empty folder in it
    _films(films, 12)
    client = _new_install(make_client, settings, media_dirs=[films, shows])
    indexer = client.app.state.cs.indexer
    indexer.scan()
    folders = {f["name"]: f for f in client.get("/api/firstrun").json()["libraries"]}
    assert (folders["Films"]["state"], folders["Films"]["words"]) == ("ready", "Ready: 12 files in your library.")
    assert folders["Shows"]["state"] == "empty", "before: ready (any entry), with Mark as my library"
    # The drive is late: its mount point is bare but for one download that landed there meanwhile.
    for f in films.iterdir():
        f.unlink()
    (films / "Stray.Download.2024.mkv").write_bytes(b"video")
    indexer.scan()
    late = {f["name"]: f for f in client.get("/api/firstrun").json()["libraries"]}
    assert late["Films"]["state"] == "held", "before: ready, mark it (marking would have let the library go)"
    assert "kept for now" in late["Films"]["words"]
    assert client.get("/api/firstrun").json()["library_note"], "the scan's own words, as Settings has them"
    assert not any(p.name == ".clearstream-library" for p in films.iterdir()), "the guide writes nothing"
    assert client.post("/api/firstrun/library/1/marker").status_code in (404, 405), "no marker route"


def test_a_missing_folder_and_a_bare_mount_point_say_so(make_client, settings, tmp_path: Path) -> None:
    films, gone = tmp_path / "Films", tmp_path / "Gone"
    films.mkdir()
    _films(films, 12)
    client = _new_install(make_client, settings, media_dirs=[films, gone])
    indexer = client.app.state.cs.indexer
    indexer.scan()
    for f in films.iterdir():
        f.unlink()  # the drive's mount point, bare
    indexer.scan()
    folders = {f["name"]: f for f in client.get("/api/firstrun").json()["libraries"]}
    assert folders["Films"]["state"] == "empty" and "Its 12 files and everyone's places" in folders["Films"]["words"]
    assert folders["Gone"]["state"] == "missing"
    assert "kept" not in folders["Gone"]["words"], "the merge-up's N2: it never had files, so nothing is kept"


def test_after_a_restart_a_bare_root_is_read_before_it_says_ready(make_client, settings, tmp_path: Path) -> None:
    """The review of #394's merge-up, S1: the rows are last run's, so until the first scan after a restart a root
    whose drive is now bare (or gone) said "Ready: 12 files"."""
    films = tmp_path / "Films"
    films.mkdir()
    _films(films, 12)
    client = _new_install(make_client, settings, media_dirs=[films])
    cs = client.app.state.cs
    cs.indexer.scan()
    for f in films.iterdir():
        f.unlink()  # the drive's mount point, bare
    cs.indexer = MediaIndexer(cs.db, cs.settings.media_roots)  # a restart: the rows stay, the scan's state doesn't
    folder = {f["name"]: f for f in client.get("/api/firstrun").json()["libraries"]}["Films"]
    assert folder["state"] == "reading", "before: Ready: 12 files in your library."
    cs.indexer.scan()
    folder = {f["name"]: f for f in client.get("/api/firstrun").json()["libraries"]}["Films"]
    assert folder["state"] == "empty"


def test_an_empty_downloads_folder_is_fine_on_a_new_install(make_client, settings, tmp_path) -> None:
    """The hands-on pass: a new install's empty downloads folder read "check the drive is plugged in"."""
    fresh = tmp_path / "fresh-downloads"
    fresh.mkdir()
    client = _new_install(make_client, settings, downloads_dir=fresh)
    client.app.state.cs.indexer.scan()
    folder = client.get("/api/firstrun").json()["libraries"][0]
    assert (folder["state"], folder["words"]) == ("ready", "Empty for now: Get & play saves what it downloads here.")


def test_with_free_films_the_guide_ends_at_them(make_client, settings) -> None:
    """docs/NEWCOMER-TEST.md, findings 4, 7 and 8: the folder isn't a drive, the user name is said, and the last page's
    button goes where something plays."""
    client = _new_install(make_client, settings, free_films=True)
    state = client.app.state.cs
    state.settings.free_root.mkdir(parents=True, exist_ok=True)  # Compose's volumes step makes it (app/volumes_init.py)
    for f in [f for root in state.settings.media_roots for f in root.rglob("*") if f.is_file()]:
        f.unlink()  # nothing of the household's own yet: Home shows the free films
    state.indexer.scan()
    view = client.get("/api/firstrun").json()
    assert (view["free"], view.get("own")) == (True, False)
    folder = next(f for f in view["libraries"] if f["name"] == "Free films")
    assert (folder["state"], folder["words"]) == (
        "ready", "Empty for now: a free film is saved here when you press Play.")
    assert f"your user name is {settings.admin_username}:" in view["steps"][0]["text"]


def test_with_films_of_its_own_the_guide_ends_at_the_library(make_client, settings, monkeypatch) -> None:
    """docs/NEWCOMER-TEST.md: Home shows no free films beside the household's own, so "Watch a free film" led nowhere."""
    client = _new_install(make_client, settings, free_films=True)
    state = client.app.state.cs
    state.indexer.scan()  # the fixture's library holds a film
    view = client.get("/api/firstrun").json()
    assert (view["free"], view.get("own")) == (False, False), "downloads work: the last page ends at Search, as before"

    async def no_vpn(*_a: object) -> str:
        return "vpn"

    async def gone() -> str:
        raise ConnectionError
    monkeypatch.setattr(state.qbit, "version", gone)
    monkeypatch.setattr("app.grab.refused", no_vpn)
    view = client.get("/api/firstrun").json()
    assert (view["free"], view.get("own")) == (False, True)
    assert "free films" not in view["steps"][-1]["text"] and "Your own files play already." in view["steps"][-1]["text"]


def test_step_1_says_the_name_of_whoever_is_signed_in(make_client, settings) -> None:
    """Only the settings' account administers today, so the second administrator is stood in for here."""
    client = _new_install(make_client, settings)
    client.app.dependency_overrides[require_admin] = lambda: SimpleNamespace(username="second")
    try:
        said = client.get("/api/firstrun").json()["steps"][0]["text"]
    finally:
        client.app.dependency_overrides.clear()
    assert "your user name is second:" in said
    assert f"your user name is {settings.admin_username}" not in said


def test_without_free_films_the_guide_never_mentions_them(make_client, settings) -> None:
    view = _new_install(make_client, settings).get("/api/firstrun").json()
    assert view["free"] is False
    assert "free film" not in str(view["libraries"]).lower() and "free films on Home" not in str(view["steps"])


def test_a_tv_session_never_opens_the_guide(make_client, settings) -> None:
    """The review of #394, N3: ``firstrun`` follows ``administers`` (not a TV, not the LAN port), as ``admin`` does."""
    client = _new_install(make_client, settings)
    started = client.post("/api/auth/device/start", json={"client": "Clearstream TV (webOS)"}).json()
    assert client.post("/api/auth/device/approve", json={"user_code": started["user_code"]}).status_code == 200
    tv = client.post("/api/auth/device/poll", json={"device_code": started["device_code"]}).json()
    assert tv["admin"] is False and tv.get("firstrun") is not True
