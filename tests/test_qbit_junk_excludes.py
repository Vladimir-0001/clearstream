"""qBittorrent skips a torrent's Windows programs and shortcuts (owner-approved 2026-12-15, docs/SECURITY.md "Junk
files"): a new install's settings file turns it on, and ``app.cli qbit-exclude-junk`` adds it to an existing one
through the API without dropping anything already listed."""

from __future__ import annotations

import asyncio
import configparser
import json
import os
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from app import cli, volumes_init
from app.qbit import QbitClient

JUNK = ["*.exe", "*.scr", "*.bat", "*.lnk", "*.msi"]


def test_merge_keeps_existing_entries_and_adds_only_missing_ones() -> None:
    assert volumes_init.merge_excluded_names("") == "\n".join(JUNK)
    merged = volumes_init.merge_excluded_names("*.nfo\r\n*.EXE\n\n  sample*  \n")
    assert merged.split("\n") == ["*.nfo", "*.EXE", "sample*", "*.scr", "*.bat", "*.lnk", "*.msi"]
    assert volumes_init.merge_excluded_names(merged) == merged  # idempotent


def test_a_new_qbittorrent_settings_file_excludes_junk(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(os, "chown", lambda *a, **k: None)
    for rel in ("config/clearstream", "config/qbittorrent"):
        (tmp_path / rel).mkdir(parents=True)
    assert volumes_init.qbit_password(tmp_path, os.getuid(), os.getgid(), "") is None
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # keep qBittorrent's key case
    parser.read(tmp_path / volumes_init.QBIT_CONF)
    # The keys qBittorrent 5.1 reads (checked against qbittorrent-nox 5.1.0-1): the switch has no Session\ prefix.
    assert parser["BitTorrent"]["ExcludedFileNamesEnabled"] == "true"
    assert parser["BitTorrent"]["Session\\ExcludedFileNames"] == "*.exe, *.scr, *.bat, *.lnk, *.msi"
    assert parser["BitTorrent"]["Session\\DefaultSavePath"] == "/downloads"


class FakeQbit:
    def __init__(self, names: str, enabled: bool) -> None:
        self.prefs = {"excluded_file_names": names, "excluded_file_names_enabled": enabled, "save_path": "/downloads"}
        self.posts: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        if request.url.path == "/api/v2/app/preferences":
            return httpx.Response(200, json=self.prefs)
        if request.url.path == "/api/v2/app/setPreferences":
            changes = json.loads(parse_qs(request.content.decode())["json"][0])
            self.posts.append(changes)
            self.prefs.update(changes)
            return httpx.Response(200)
        return httpx.Response(404)


def _run(fake: FakeQbit) -> dict:
    client = QbitClient("http://qbit.test", "u", "p", transport=httpx.MockTransport(fake))

    async def go() -> dict:
        try:
            return await cli.exclude_junk(client)
        finally:
            await client.aclose()

    return asyncio.run(go())


def test_the_command_keeps_the_users_list_and_is_idempotent() -> None:
    fake = FakeQbit("*.nfo\n*.exe", enabled=False)
    first = _run(fake)
    assert first["changed"] == ["excluded_file_names", "excluded_file_names_enabled"]
    assert fake.posts == [{"excluded_file_names": "*.nfo\n*.exe\n*.scr\n*.bat\n*.lnk\n*.msi",
                           "excluded_file_names_enabled": True}]
    assert _run(fake)["changed"] == [] and len(fake.posts) == 1  # a second run writes nothing


def test_the_command_only_switches_on_a_complete_list() -> None:
    fake = FakeQbit("\n".join(JUNK), enabled=False)
    assert _run(fake)["changed"] == ["excluded_file_names_enabled"]
    assert fake.posts == [{"excluded_file_names_enabled": True}]


@pytest.mark.parametrize(("asked", "used"), [("/saves/Static", "/saves/Static"), ("/saves/Static/", "/saves/Static"),
                                             ("", "/downloads"), ("saves", "/downloads"), ("/a\nWebUI=x", "/downloads")])
def test_a_new_qbittorrent_saves_where_the_app_looks(tmp_path: Path, asked: str, used: str) -> None:
    for name in ("clearstream", "qbittorrent"):
        (tmp_path / "config" / name).mkdir(parents=True)
    assert volumes_init.qbit_password(tmp_path, os.getuid(), os.getgid(), "", "admin", asked) is None
    conf = (tmp_path / volumes_init.QBIT_CONF).read_text()
    assert f"Session\\DefaultSavePath={used}\n" in conf and f"Session\\TempPath={used}/temp\n" in conf
