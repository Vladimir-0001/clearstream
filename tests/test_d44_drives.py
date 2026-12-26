"""Day 44: choosing the drive for films on the set-up page (app/routers/drives.py). The computer's own side, the helper
that install.sh leaves there, is tested in tests/test_install.py; here a small socket stands in for it."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import config
from app.config import drive_choice_file, with_films_drive
from app.routers import drives
from app.routers.drives import ENDED, SILENT, HelperError
from tests.conftest import FAKE_QBIT_PASS, FAKE_QBIT_USER, FakeQbit
from tests.test_accounts import create, member
from tests.test_firstrun import _new_install

LIST = "ok|Films|1A2B-3C4D|exfat|2000398934016|\nok|Big|0f-1|ext4|4000000000000|1500000000000\n" \
       "no|Safe|500000000000|it is locked with encryption\nend\n"


class Helper:
    """Answers one question for each connection, as systemd starts install.sh for each."""

    def __init__(self, folder: str) -> None:
        self.path = Path(folder) / "drives.sock"
        self.answers: dict[str, list[str]] = {"list": [LIST]}
        self.asked: list[str] = []
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(self.path))
        self.server.listen()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                line, _ = self.server.accept()
            except OSError:
                return
            with line:
                asked = line.makefile().readline().rstrip("\n")
                self.asked.append(asked)
                left = self.answers.get(asked, [""])
                with contextlib.suppress(OSError):  # the app hangs up on an answer that is too long
                    line.sendall((left.pop(0) if len(left) > 1 else left[0]).encode())


@pytest.fixture
def helper() -> Iterator[Helper]:
    with tempfile.TemporaryDirectory(prefix="static-") as folder:  # a socket's path has to be short
        made = Helper(folder)
        yield made
        made.server.shutdown(socket.SHUT_RDWR)
        made.server.close()


@pytest.fixture
def picker(settings, helper: Helper, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The settings docker-compose.picker.yml gives, for a new install with nothing downloaded."""
    downloads = tmp_path / "new-downloads"
    downloads.mkdir()
    (downloads / ".gitkeep").touch()  # Git keeps the folder with it, so every clone has it
    monkeypatch.setattr(config, "PLAIN_FOLDERS", (downloads, "/downloads"))
    monkeypatch.setattr(drives, "_start_again", lambda: None)
    return {"downloads_dir": downloads, "qbit_save_path": "/downloads", "media_dirs": (),
            "drives_dir": tmp_path / "media-drives", "drive_helper": helper.path}


def test_the_page_lists_the_drives_in_words(make_client, settings, picker, helper: Helper) -> None:
    client = _new_install(make_client, settings, **picker)
    assert client.get("/api/firstrun").json()["drives"] is True
    assert helper.asked == [], "the guide opens without waking a drive"
    assert client.get("/api/admin/drives").json() == {
        "offered": True, "connected": None, "because": None,
        "drives": [{"name": "Films", "id": "1A2B-3C4D", "words": "2.0 TB in all (exfat)"},
                   {"name": "Big", "id": "0f-1", "words": "1.5 TB free of 4.0 TB (ext4)"}],
        "others": [{"name": "Safe", "words": "500 GB: it is locked with encryption."}]}
    helper.answers["list"] = ["because|this system starts without systemd\nend\n"]
    assert client.get("/api/admin/drives").json()["because"] == "this system starts without systemd"


def test_a_chosen_drive_is_kept_and_the_app_starts_again(make_client, settings, picker, helper: Helper,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    monkeypatch.setattr(drives, "_start_again", started.set)
    helper.answers["use 1A2B-3C4D"] = ["in|Films\nend\n"]
    client = _new_install(make_client, settings, **picker)
    answer = client.post("/api/admin/drives", json={"id": "1A2B-3C4D"})
    assert (answer.status_code, answer.json()) == (200, {"name": "Films"})
    assert not started.is_set(), "the page gets its answer first"
    assert started.wait(10)
    new = settings.model_copy(update={"admin_password_hash": None, **picker})
    assert drive_choice_file(new).read_text() == "Films\n" and helper.asked == ["use 1A2B-3C4D"]

    after = with_films_drive(new)
    drive = picker["drives_dir"] / "Films"
    assert (after.downloads_dir, after.qbit_save_path, after.films_drive) == (drive / "Static", "/saves/Static", drive)
    assert after.media_roots[0] == drive / "Static" and after.media_roots[-1] == drive
    again = make_client(after)
    again.cookies = client.cookies
    assert again.get("/api/admin/drives").json() == {"offered": False}
    assert again.get("/api/firstrun").json()["drives"] is False


def test_a_choice_that_was_cut_short_is_finished(make_client, settings, picker, helper: Helper) -> None:
    client = _new_install(make_client, settings, **picker)
    assert client.post("/api/admin/drives", json={"id": None}).json()["detail"].startswith("No drive is connected")
    helper.answers["list"] = ["in|Films\nend\n"]
    assert client.get("/api/admin/drives").json()["connected"] == "Films"
    assert client.post("/api/admin/drives", json={}).json() == {"name": "Films"}


@pytest.mark.parametrize("wanted", ["", "a b", "../x", "x\nlist", "a|b", "x" * 65, 7, ["x"]])
def test_only_an_id_goes_to_the_helper(make_client, settings, picker, helper: Helper, wanted: object) -> None:
    client = _new_install(make_client, settings, **picker)
    assert client.post("/api/admin/drives", json={"id": wanted}).status_code == 422
    assert client.post("/api/admin/drives", json={"id": "x", "path": "/etc"}).status_code == 422
    assert helper.asked == []


def test_only_an_administrator_and_only_from_the_page(make_client, settings, picker, helper: Helper) -> None:
    client = _new_install(make_client, settings, **picker)
    create(client)
    person = member(client)
    assert person.get("/api/admin/drives").status_code == 403
    assert person.post("/api/admin/drives", json={"id": "1A2B-3C4D"}).status_code == 403
    del client.headers["X-CSRF-Token"]
    assert client.post("/api/admin/drives", json={"id": "1A2B-3C4D"}).status_code == 403
    client.cookies.clear()
    assert client.get("/api/admin/drives").status_code == 401
    assert helper.asked == []


@pytest.mark.parametrize("why", ["no helper", "own folder", "a file", "a download", "chosen"])
def test_not_offered_when_films_would_stay_behind(make_client, settings, picker, helper: Helper, fake_qbit: FakeQbit,
                                                  why: str) -> None:
    change: dict[str, Any] = {"no helper": {"drive_helper": None}, "own folder": {"qbit_save_path": "/elsewhere"},
                              "chosen": {"films_drive": Path("/media-drives/X")}}.get(why, {})
    if why == "a file":
        (picker["downloads_dir"] / "Film (2020)").mkdir()
        (picker["downloads_dir"] / "Film (2020)/film.mkv").touch()
    if why == "a download":
        fake_qbit.torrents["a" * 40] = {"hash": "a" * 40, "name": "Film", "state": "downloading", "progress": 0.1}
    client = _new_install(make_client, settings, **{**picker, **change})
    assert client.get("/api/firstrun").json()["drives"] is False
    assert client.get("/api/admin/drives").json() == {"offered": False}
    assert client.post("/api/admin/drives", json={"id": "1A2B-3C4D"}).status_code == 409
    assert helper.asked == []


def test_offered_before_a_vpn_is_set_up(make_client, settings, picker, helper: Helper, fake_qbit: FakeQbit) -> None:
    fake_qbit.fail_with = httpx.ConnectError("not running")
    client = _new_install(make_client, settings, **picker)
    assert client.get("/api/admin/drives").json()["offered"] is True


@pytest.mark.parametrize("answer", ["", "ok|Films|1|ext4|1|\n", "x" * 70_000 + "\nend\n"])
def test_a_broken_answer_becomes_one_plain_sentence(make_client, settings, picker, helper: Helper,
                                                    monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    helper.answers["list"] = [answer]
    client = _new_install(make_client, settings, **picker)
    got = client.get("/api/admin/drives")
    assert (got.status_code, got.json()["detail"]) == (409, SILENT)


def test_a_helper_that_is_gone_or_hangs_is_said_too(helper: Helper, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(HelperError, match="doesn't answer"):
        asyncio.run(drives._ask(helper.path.with_name("other.sock"), "list", 5))
    held = socket.socket(socket.AF_UNIX)
    path = helper.path.with_name("slow.sock")
    held.bind(str(path))
    held.listen()
    with held, pytest.raises(HelperError, match="doesn't answer"):
        asyncio.run(drives._ask(path, "list", 1))


def test_a_service_that_has_ended_says_how_to_bring_it_back(make_client, settings, picker, helper: Helper) -> None:
    client = _new_install(make_client, settings, **picker)
    helper.path.unlink()
    nothing = {"offered": True, "connected": None, "because": None, "drives": [], "others": [], "ended": ENDED}
    assert client.get("/api/admin/drives").json() == nothing and "sh install.sh --offer-drives" in ENDED
    for wanted in ("1A2B-3C4D", None):
        answer = client.post("/api/admin/drives", json={"id": wanted})
        assert (answer.status_code, answer.json()["detail"]) == (409, ENDED)
    picker["drives_dir"].mkdir()
    (picker["drives_dir"] / "a file").touch()
    assert client.get("/api/admin/drives").json() == nothing
    for name in ("Films", "Other"):
        (picker["drives_dir"] / name).mkdir()
    assert client.get("/api/admin/drives").json() == nothing, "Static never connects two; this isn't its doing"
    assert client.post("/api/admin/drives", json={}).status_code == 409
    assert not drive_choice_file(settings.model_copy(update=picker)).exists()


def test_a_choice_cut_short_is_finished_after_the_service_has_ended(make_client, settings, picker, helper: Helper) -> None:
    client = _new_install(make_client, settings, **picker)
    helper.path.unlink()
    (picker["drives_dir"] / "Films").mkdir(parents=True)
    view = client.get("/api/admin/drives").json()
    assert (view["connected"], view["ended"]) == ("Films", None)
    assert client.post("/api/admin/drives", json={"id": "0f-1"}).status_code == 409, "it can't be checked now"
    assert client.post("/api/admin/drives", json={}).json() == {"name": "Films"}
    assert drive_choice_file(settings.model_copy(update=picker)).read_text() == "Films\n" and helper.asked == []


def test_asked_once_more_while_systemd_ends_the_last_question(make_client, settings, picker, helper: Helper) -> None:
    helper.answers["list"] = ["", LIST]
    client = _new_install(make_client, settings, **picker)
    assert len(client.get("/api/admin/drives").json()["drives"]) == 2 and helper.asked == ["list", "list"]


def test_the_helpers_own_words_reach_the_page(make_client, settings, picker, helper: Helper) -> None:
    helper.answers["use 0f-1"] = ["sorry|That drive isn't here any more.\n"]
    client = _new_install(make_client, settings, **picker)
    answer = client.post("/api/admin/drives", json={"id": "0f-1"})
    assert (answer.status_code, answer.json()["detail"]) == (409, "That drive isn't here any more.")
    assert not drive_choice_file(settings.model_copy(update=picker)).exists()


@pytest.mark.parametrize("name", ["", "../etc", "a/b", ".hidden", "x" * 65, "a\nb"])
def test_a_spoiled_choice_changes_nothing(settings, picker, name: str) -> None:
    new = settings.model_copy(update=picker)
    drive_choice_file(new).parent.mkdir(parents=True, exist_ok=True)
    drive_choice_file(new).write_text(name)
    assert with_films_drive(new) is new


def test_no_picker_no_change(settings) -> None:
    drive_choice_file(settings).parent.mkdir(parents=True, exist_ok=True)
    drive_choice_file(settings).write_text("Films\n")
    assert with_films_drive(settings) is settings and settings.films_drive is None


class PreferenceQbit(FakeQbit):
    def __init__(self, **now: str) -> None:
        super().__init__()
        self.now: dict[str, Any] = now
        self.changed: list[dict[str, Any]] = []
        self.late = True  # it starts after the app

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/app/preferences":
            if self.late:
                self.late = False
                raise httpx.ConnectError("not running yet")
            return httpx.Response(200, json=self.now)
        if request.url.path == "/api/v2/app/setPreferences":
            self.changed.append(json.loads(httpx.QueryParams(request.content.decode())["json"]))
            return httpx.Response(200)
        return super().handler(request)


@pytest.mark.parametrize(("now", "changed"), [
    ({"save_path": "/downloads", "temp_path": "/downloads/temp"},
     [{"save_path": "/saves/Static", "temp_path": "/saves/Static/temp"}]),
    ({"save_path": "/downloads/", "temp_path": "/mine"}, [{"save_path": "/saves/Static"}]),
    ({"save_path": "/saves/Static", "temp_path": "/saves/Static/temp"}, []),
])
def test_unfinished_files_follow_to_the_drive(settings, now: dict[str, str], changed: list[dict[str, str]]) -> None:
    from app.qbit import QbitClient

    fake = PreferenceQbit(**now)

    async def go() -> None:
        after = settings.model_copy(update={"qbit_save_path": "/saves/Static"})
        qbit = QbitClient("http://qbit", FAKE_QBIT_USER, FAKE_QBIT_PASS, transport=httpx.MockTransport(fake.handler))
        await asyncio.wait_for(drives.save_on_the_drive(SimpleNamespace(settings=after, qbit=qbit), wait=0), 20)

    asyncio.run(go())
    assert fake.changed == changed
