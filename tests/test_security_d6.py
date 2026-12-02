"""Day 6, security team (docs/SECURITY.md "Day 6: PT-15"): ``copy_refused`` poisoning.

Day 5's ``copy_refused`` diagnostic marked a file version's shared stored plans on one report, from any client whose
User-Agent named an iPhone, for any file: a member with ``curl -A "…iPhone…"`` could make every Apple device in the
household re-encode any library film (a plain H.264 one too) on NVENC for 30 days, and only the administrator could
clear it (pentest cycle 6, PT-15). Now:

- a report counts only for a file whose Apple plan copies HEVC video (``transcode.copies_hevc_for_apple``); anything
  else is logged only, and a mark on anything else is never honoured;
- it marks the reporting account's own Apple devices; every account's only once a second account, or the
  administrator, reports it within the 30 days;
- who reported it never leaves the server.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import transcode
from app.routers import media
from tests.test_accounts import create, member
from tests.test_d5_applehevc import CHROME_MAC, HEV1_MP4, HEVC_MKV, IPHONE_APP, _starts, films  # noqa: F401

DAY = 86400.0
REPORT = {"event": "copy_refused", "mode": "remux", "native": True, "engine": "native", "position": 264}
# The pentest's sandbox film: plain H.264 + stereo AAC in an MP4, played "direct" everywhere.
H264_MP4 = {**HEV1_MP4, "streams": [
    {**HEV1_MP4["streams"][0], "codec_name": "h264", "codec_tag_string": "avc1", "pix_fmt": "yuv420p"},
    {**HEV1_MP4["streams"][1], "channels": 2}]}
CURL_IPHONE = "curl/8.5.0 (iPhone)"  # anything naming an iPhone passes transcode.apple_client


@pytest.fixture
def household(films: tuple[TestClient, dict[str, int]]) -> tuple[TestClient, dict[str, TestClient], dict[str, int]]:  # noqa: F811
    """The administrator, two members (``mallory`` the attacker, ``sister``) and three films: the HEVC MP4, the HEVC
    MKV and a plain H.264 MP4, with their plans stored as production has them."""
    admin, ids = films
    state = admin.app.state.cs  # type: ignore[attr-defined]
    root = Path(state.settings.downloads_dir)
    (root / "Sandbox.Test.Film.2026.1080p.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(80))
    state.indexer.scan()
    mid = admin.get("/api/media", params={"q": "Sandbox.Test"}).json()["items"][0]["id"]
    path, row = media._resolve(state, mid)
    for hevc in (False, True):
        key = (str(path), int(row["size"]), float(row["mtime"]), str(row["mime"]), hevc)
        transcode._store_plan(state.db, key, transcode.plan(H264_MP4, str(row["mime"]), hevc=hevc))
    ids["H264"] = mid
    for name in ("mallory", "sister"):
        create(admin, name)
    return admin, {"admin": admin, "mallory": member(admin, "mallory"), "sister": member(admin, "sister")}, ids


def _info(client: TestClient, mid: int, ua: str = IPHONE_APP) -> dict[str, Any]:
    resp = client.get(f"/api/media/{mid}/playback-info?hevc=true", headers={"User-Agent": ua})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _report(client: TestClient, mid: int, ua: str = IPHONE_APP) -> None:
    assert client.post(f"/api/media/{mid}/diagnostic", json=REPORT, headers={"User-Agent": ua}).status_code == 204


def _stored(client: TestClient, mid: int) -> list[dict[str, Any]]:
    state = client.app.state.cs  # type: ignore[attr-defined]
    path, row = media._resolve(state, mid)
    stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
    return [transcode._load_plan(state.db, k) for k in transcode._stored_keys(path, stamp, mime)]


def _marked(plan: dict[str, Any]) -> bool:
    return transcode.APPLE_REFUSED in plan or transcode.APPLE_REFUSED_BY in plan


# ----- the PT-15 exploit sequence

def test_pt15_a_member_cannot_mark_a_plain_h264_film(household) -> None:
    _, who, ids = household
    film, mallory = ids["H264"], who["mallory"]
    assert _info(mallory, film, CURL_IPHONE)["mode"] == "direct", "step 1: plays natively (and the plan is stored)"
    _report(mallory, film, CURL_IPHONE)  # step 2: still 204, logged only
    for name, client in who.items():  # step 3/4: nobody's Apple device re-encodes it, the reporter's included
        info = _info(client, film)
        assert info["mode"] == "direct" and "apple_reencode" not in info, name
    assert not any(_marked(p) for p in _stored(mallory, film)), "nothing stored"
    assert not any(_marked(p) for p in transcode._probe_cache.values()), "nothing cached"


def test_pt15_a_member_cannot_mark_a_film_for_other_accounts(household, monkeypatch) -> None:
    _, who, ids = household
    show, mallory = ids["Mr.Halfway"], who["mallory"]  # copied HEVC for Apple: a report can be about it
    seen = _starts(who["admin"], monkeypatch)
    _info(mallory, show, CURL_IPHONE)
    for _ in range(3):  # one account reporting again and again is still one account
        _report(mallory, show, CURL_IPHONE)
    for name in ("admin", "sister"):
        info = _info(who[name], show)
        assert info["mode"] == "remux" and "apple_reencode" not in info, f"{name}'s iPhone still gets the copy"
        who[name].get(f"/api/media/{show}/hls", headers={"User-Agent": IPHONE_APP},
                      params={"hevc": "true", "native_vod": "true"})
    assert seen == [("vod", True), ("vod", True)], "the other accounts' sessions copy"
    assert all(transcode.APPLE_REFUSED not in p for p in _stored(mallory, show)), "no household-wide mark"
    # ... and only the reporter's own Apple devices convert it (a non-Apple engine of theirs still copies)
    assert _info(mallory, show)["apple_reencode"] == "refused"
    assert "apple_reencode" not in _info(mallory, show, CHROME_MAC)


def test_an_hevc_mp4_already_converted_for_apple_is_not_marked(household) -> None:
    _, who, ids = household
    film = ids["Quiet.Lodger"]
    assert _info(who["mallory"], film)["apple_reencode"] == "hevc_mp4"
    _report(who["mallory"], film)
    _report(who["admin"], film)
    assert not any(_marked(p) for p in _stored(who["admin"], film)), "nothing copied for Apple: nothing to refuse"
    assert _info(who["sister"], film)["apple_reencode"] == "hevc_mp4", "the day-5 rule, unchanged"


def test_who_reported_never_reaches_a_client(household) -> None:
    _, who, ids = household
    show = ids["Mr.Halfway"]
    _report(who["mallory"], show)
    for name, client in who.items():
        for ua in (IPHONE_APP, CHROME_MAC):
            info = _info(client, show, ua)
            assert transcode.APPLE_REFUSED_BY not in info and "mallory" not in str(info), (name, ua)


# ----- the legitimate use still works

def test_an_accounts_own_hevc_refusal_converts_its_apple_devices(household, monkeypatch) -> None:
    _, who, ids = household
    show, sister = ids["Mr.Halfway"], who["sister"]
    seen = _starts(sister, monkeypatch)
    sister.get(f"/api/media/{show}/hls", headers={"User-Agent": IPHONE_APP}, params={"hevc": "true", "native_vod": "true"})
    _report(sister, show)
    info = _info(sister, show)
    assert (info["mode"], info["apple_reencode"], info["reason"]) == ("transcode", "refused",
                                                                     transcode.APPLE_REFUSED_REASON)
    transcode._probe_cache.clear()  # kept across a restart
    for native_vod in ("true", "false"):
        sister.get(f"/api/media/{show}/hls", headers={"User-Agent": IPHONE_APP},
                   params={"hevc": "true", "native_vod": native_vod})
    assert seen == [("vod", True), ("vod", False), ("event", False)], "later opens start converted"
    assert _info(sister, show)["apple_reencode"] == "refused"
    marks = [p[transcode.APPLE_REFUSED_BY] for p in _stored(sister, show)]
    assert all(set(m) == {"sister"} and abs(m["sister"] - time.time()) < 60 for m in marks), "both variants"


def test_the_administrators_report_is_household_wide(household) -> None:
    _, who, ids = household
    show = ids["Mr.Halfway"]
    _report(who["admin"], show)
    for name, client in who.items():
        assert _info(client, show)["apple_reencode"] == "refused", name
    assert all(abs(p[transcode.APPLE_REFUSED] - time.time()) < 60 for p in _stored(who["admin"], show))


def test_a_second_account_makes_it_household_wide(household) -> None:
    _, who, ids = household
    show = ids["Mr.Halfway"]
    _report(who["mallory"], show)
    assert "apple_reencode" not in _info(who["admin"], show)
    _report(who["sister"], show)
    for name, client in who.items():
        assert _info(client, show)["apple_reencode"] == "refused", name
    assert all(set(p[transcode.APPLE_REFUSED_BY]) == {"mallory", "sister"} for p in _stored(who["admin"], show))


def test_the_administrators_clear_removes_every_accounts_mark(household) -> None:
    admin, who, ids = household
    show = ids["Mr.Halfway"]
    _report(who["mallory"], show)
    assert who["mallory"].delete(f"/api/media/{show}/copy-refused").status_code == 403
    assert admin.delete(f"/api/media/{show}/copy-refused").status_code == 204
    assert not any(_marked(p) for p in _stored(admin, show))
    assert "apple_reencode" not in _info(who["mallory"], show), "the cached plan too"


# ----- the rules themselves

def test_an_accounts_mark_lasts_30_days_and_an_old_one_confirms_nothing(household) -> None:
    _, who, ids = household
    show = ids["Mr.Halfway"]
    state = who["admin"].app.state.cs  # type: ignore[attr-defined]
    path, row = media._resolve(state, show)
    stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
    for key in transcode._stored_keys(path, stamp, mime):
        transcode._store_plan(state.db, key, transcode._load_plan(state.db, key)
                              | {transcode.APPLE_REFUSED_BY: {"sister": time.time() - 31 * DAY}})
    transcode._probe_cache.clear()
    assert "apple_reencode" not in _info(who["sister"], show), "expired"
    _report(who["mallory"], show)
    assert "apple_reencode" not in _info(who["admin"], show), "an expired report is not a second account"
    assert all(set(p[transcode.APPLE_REFUSED_BY]) == {"mallory"} for p in _stored(who["admin"], show)), "dropped"


@pytest.mark.parametrize(("raw", "name"), [(H264_MP4, "film.mp4"), (HEV1_MP4, "Quiet.Lodger.mp4"),
                                           ({**HEVC_MKV, "streams": HEVC_MKV["streams"][1:]}, "audio.mkv")])
def test_a_mark_on_anything_but_copied_hevc_is_never_honoured(raw: dict[str, Any], name: str) -> None:
    # e.g. a household-wide mark a day-5 build made on an H.264 film: it no longer re-encodes it
    stored = transcode.plan(raw, "video/mp4", hevc=True) | {transcode.APPLE_REFUSED: time.time(),
                                                             transcode.APPLE_REFUSED_BY: {"mallory": time.time()}}
    info = transcode.for_client(stored, name, apple=True, account="mallory")
    assert info.get("apple_reencode") != "refused"
    assert not transcode.copies_hevc_for_apple(stored, name)


def test_marks_are_read_per_account_and_bounded() -> None:
    now = time.time()
    stored = transcode.plan(HEVC_MKV, "video/x-matroska", hevc=True) | {
        transcode.APPLE_REFUSED_BY: {"sister": now, "old": now - 31 * DAY, "odd": True, "text": "yes"}}
    assert transcode.refused_by(stored) == {"sister": now}
    assert transcode.for_client(stored, "s.mkv", apple=True, account="sister")["apple_reencode"] == "refused"
    for account in ("admin", "old", "odd", None):
        assert "apple_reencode" not in transcode.for_client(stored, "s.mkv", apple=True, account=account), account
    assert transcode.APPLE_REFUSED_BY not in transcode.for_client(stored, "s.mkv", apple=False)


def test_the_reporters_kept_are_bounded(household) -> None:
    _, who, ids = household
    show = ids["Mr.Halfway"]
    state = who["admin"].app.state.cs  # type: ignore[attr-defined]
    path, row = media._resolve(state, show)
    stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
    for i in range(transcode.APPLE_REFUSED_BY_MAX + 5):
        marks = transcode.refuse_copy(path, stamp, mime, state.db, account=f"a{i}").marks
    assert marks is not None and len(marks[transcode.APPLE_REFUSED_BY]) == transcode.APPLE_REFUSED_BY_MAX
    assert "a0" not in marks[transcode.APPLE_REFUSED_BY] and f"a{transcode.APPLE_REFUSED_BY_MAX + 4}" in marks[
        transcode.APPLE_REFUSED_BY], "the newest are kept"
