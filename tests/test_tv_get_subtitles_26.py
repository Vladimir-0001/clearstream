"""Bug #26 (apps/tv-web/README.md "Bug #26: Get English subtitles on the TV"): the owner couldn't get subtitles on The
Sopranos on the projector. Production, Dec 23: the TV app's "Get English subtitles" asked find.vtt with no ``at`` and
the server answered 409 "Get subtitles runs only when picked" twice; an iPhone's press on the same episode was 200.

Each test runs the whole TV app (apps/tv-web/tests/subs26_driver.js on tv_harness, no Chrome) playing one file, and
answers every subtitle ask it makes (the list, each .vtt, the kept pick's PUT) with the REAL server route through this
app's TestClient. The subtitle provider is a fake one (no real downloads).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import subfinder, subtitles
from tests.test_d29_subs_p0 import Provider, _films
from tests.test_d38_get_subtitles import SAME_SITE, _fresh, _serve_sidecars  # noqa: F401 (_fresh is autouse)

NODE = shutil.which("node")
DRIVER = Path(__file__).resolve().parents[1] / "apps" / "tv-web" / "tests" / "subs26_driver.js"
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node for the TV app")


class HeldProvider(Provider):
    """Finds like ``Provider`` once ``gate`` is set: the press is still at the provider while Off is picked."""

    def __init__(self, gate: threading.Event) -> None:
        super().__init__(("en",))
        self.gate = gate

    async def search(self, wanted: subfinder.Wanted) -> list[subfinder.Found]:
        await asyncio.to_thread(self.gate.wait)
        return await super().search(wanted)


def _other_press(authed: TestClient, media_id: int) -> None:
    """Another screen (an iPhone) presses Get English subtitles for this file and it is found."""
    other = authed.get(f"/api/media/{media_id}/subtitles/find.vtt?at=0", headers=SAME_SITE)
    assert other.status_code == 200 and other.headers.get("x-subtitle-track") == "fen", other.text


def _play(authed: TestClient, scenario: str, media_id: int, gate: threading.Event | None = None,
          on_press: Any = None) -> dict[str, Any]:
    """Run the TV app on ``scenario``; return its "done" report plus every server answer it got. ``on_press`` runs
    once, when the TV's own find.vtt ask arrives and before it is answered."""
    proc = subprocess.Popen([NODE or "node", str(DRIVER), json.dumps({"scenario": scenario, "media": media_id})],  # noqa: S603
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
    assert proc.stdin and proc.stdout
    lock, answered = threading.Lock(), []
    console: list[str] = []

    def write(msg: dict[str, Any]) -> None:
        with lock:
            assert proc.stdin
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

    pressed: list[int] = []

    def ask(msg: dict[str, Any]) -> None:
        if on_press is not None and msg["path"].endswith("/find.vtt") and not pressed:
            pressed.append(1)
            on_press()
        path = msg["path"] + ("?" + msg["query"] if msg.get("query") else "")
        r = authed.request(msg["method"], path, json=msg.get("body"), headers=SAME_SITE)
        answered.append({"method": msg["method"], "path": msg["path"], "query": msg.get("query") or "",
                         "status": r.status_code, "text": r.text if r.status_code >= 400 else "",
                         "warning": r.headers.get("x-subtitle-warning") or ""})
        write({"n": msg["ask"], "status": r.status_code, "body": r.text,
               "headers": {k.lower(): v for k, v in r.headers.items()}})

    done: dict[str, Any] | None = None
    with ThreadPoolExecutor(max_workers=4) as pool:
        try:
            for line in proc.stdout:
                if not line.startswith("@@"):
                    console.append(line.rstrip())
                    continue
                msg = json.loads(line[2:])
                if "done" in msg:
                    done = msg["done"]
                    break
                if msg.get("other"):
                    _other_press(authed, media_id)
                    write({"n": msg["ask"], "status": 204, "body": "", "headers": {}})
                elif msg.get("release"):
                    assert gate is not None
                    gate.set()
                    write({"n": msg["ask"], "status": 204, "body": "", "headers": {}})
                else:
                    pool.submit(ask, msg)
        finally:
            if gate is not None:
                gate.set()  # never leave a held search behind
            proc.stdin.close()
            proc.wait(timeout=30)
    assert done is not None and "error" not in done, (done, console[-20:])
    done["answered"] = answered
    return done


def _film(authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch, provider: Any) -> tuple[Any, int]:
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, provider)
    _serve_sidecars(monkeypatch)
    return state, ids["Film.mkv"]


def _presses(done: dict[str, Any]) -> list[dict[str, Any]]:
    return [a for a in done["answered"] if a["path"].endswith("/find.vtt")]


def _kept(authed: TestClient, media_id: int) -> Any:
    return (authed.get(f"/api/playback/{media_id}").json().get("tracks") or {}).get("subtitle")


def _never_kept_the_press(done: dict[str, Any]) -> None:
    puts = [a["body"] for a in done["asked"] if a["path"].endswith("/tracks")]
    assert not any(isinstance(b, dict) and isinstance(b.get("subtitle"), dict) and b["subtitle"].get("id") == "find"
                   for b in puts), puts
    assert not any("find" in v for _k, v in done["kept"]), done["kept"]


def _found_and_shown(done: dict[str, Any], authed: TestClient, media_id: int, pressed: bool = True) -> None:
    presses = _presses(done)
    if pressed:
        assert presses and presses[-1]["status"] == 200, f"the TV's press was refused: {presses}"
        assert "at=" in presses[-1]["query"], presses
        assert done["looking"] == "Getting English subtitles…", done["looking"]
    else:
        assert not presses, presses
    assert done["subs"].strip() == "A found line.", done
    on = [r["label"] for r in done["menu"] if r["on"]]
    assert on and on[0] != "Get English subtitles" and on[0].startswith("English"), done["menu"]
    assert not any(r["label"] == "Get English subtitles" for r in done["menu"]), done["menu"]
    assert not done["toast"], done["toast"]
    # The found file's own words, once (the server's warning for it), never the "Getting…" line left behind.
    warned = [a["warning"] for a in done["answered"] if a["path"].endswith((".vtt",)) and a["status"] == 200]
    assert done["note"] in ("", *warned) or subtitles.OUT_OF_SYNC in done["note"], (done["note"], warned)
    _never_kept_the_press(done)
    kept = _kept(authed, media_id)
    assert isinstance(kept, dict) and kept["id"] == "fen" and kept["language"] == "en", kept


def test_a_press_on_the_tv_finds_and_shows_them(authed: TestClient, media_root: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: find.vtt with no ``at``: 409 "Get subtitles runs only when picked", a generic toast, nothing shown,
    and {"id": "find"} kept as the pick (production 81261, 01:17:24-35Z)."""
    _state, media_id = _film(authed, media_root, monkeypatch, Provider())
    done = _play(authed, "not-found-yet", media_id)
    assert done["before"]["asks"] == 0 and not done["before"]["toast"], "nothing starts by itself"
    assert {"label": "Get English subtitles", "on": False} in done["before"]["menu"], done["before"]
    _found_and_shown(done, authed, media_id)


def test_a_press_with_a_stale_list_shows_the_file_found_since(authed: TestClient, media_root: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """Production 81261: the TV's list is from 00:33:49Z, the English file was kept at 00:36:36Z by another press, and
    the TV's own press comes after that (here: the other press runs right as the TV's press reaches the server)."""
    _state, media_id = _film(authed, media_root, monkeypatch, Provider())
    done = _play(authed, "stale-list", media_id, on_press=lambda: _other_press(authed, media_id))
    assert {"label": "Get English subtitles", "on": False} in done["before"]["menu"], "the TV's list is the old one"
    _found_and_shown(done, authed, media_id)


def test_opening_subtitles_offers_a_file_found_since_the_episode_opened(authed: TestClient, media_root: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: the TV asked the list once, at open, so it kept offering "Get English subtitles" (and its 409)
    for an hour after the English file existed (production 81261, 00:36Z kept, 409s at 01:17, 01:36, 01:43Z)."""
    _state, media_id = _film(authed, media_root, monkeypatch, Provider())
    done = _play(authed, "found-elsewhere", media_id)
    assert {"label": "Get English subtitles", "on": False} in done["before"]["menu"], done["before"]
    _found_and_shown(done, authed, media_id, pressed=False)


def test_a_press_that_finds_nothing_shows_the_server_s_words(authed: TestClient, media_root: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    _state, media_id = _film(authed, media_root, monkeypatch, Provider(languages=()))
    done = _play(authed, "nothing-found", media_id)
    presses = _presses(done)
    assert presses and presses[-1]["status"] == 422 and "at=" in presses[-1]["query"], presses
    detail = json.loads(presses[-1]["text"])["detail"]
    assert done["toast"] == detail and "couldn’t be loaded" not in done["toast"], (done["toast"], detail)
    assert done["looking"] == "Getting English subtitles…", done["looking"]
    assert not done["subs"].strip() and not done["note"], done
    assert [r["label"] for r in done["menu"] if r["on"]] == ["Off"], "what was on before the press is back"
    _never_kept_the_press(done)
    assert _kept(authed, media_id) in (None, "off"), _kept(authed, media_id)


def test_off_picked_while_finding_stays_off(authed: TestClient, media_root: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    gate = threading.Event()
    _state, media_id = _film(authed, media_root, monkeypatch, HeldProvider(gate))
    done = _play(authed, "off-while-finding", media_id, gate)
    presses = _presses(done)
    assert presses and presses[-1]["status"] == 200 and "at=" in presses[-1]["query"], presses
    assert _kept(authed, media_id) == "off", "the found track overrode the later Off"
    assert not done["subs"].strip(), done["subs"]
    assert not done["toast"] and not done["note"], done
    assert [r["label"] for r in done["menu"] if r["on"]] == ["Off"], done["menu"]
    _never_kept_the_press(done)


def test_off_picked_while_the_press_waits_in_line_stays_off(authed: TestClient, media_root: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """Batch 7 (seen once at load 23 in the test above: 'fen' kept after Off). The press's find.vtt reaches the server
    only after the Off picked later has been kept: a busy server serving it late, made on demand here. Fail-before:
    Find stamped its start after that Off and wrote the found track over it."""
    from app.routers import playback

    gate, off_kept = threading.Event(), threading.Event()
    _state, media_id = _film(authed, media_root, monkeypatch, HeldProvider(gate))
    original = playback.keep_tracks

    def keep(*args: Any, **kwargs: Any) -> Any:
        written = original(*args, **kwargs)
        if args[4] == "off":
            off_kept.set()
        return written

    monkeypatch.setattr(playback, "keep_tracks", keep)
    waited: list[bool] = []
    done = _play(authed, "off-while-finding", media_id, gate, on_press=lambda: waited.append(off_kept.wait(30)))
    assert waited == [True], "the TV never kept Off while its press waited"
    presses = _presses(done)
    assert presses and presses[-1]["status"] == 200 and "pick=" in presses[-1]["query"], presses
    assert _kept(authed, media_id) == "off", "the found track overrode the later Off"
    assert not done["subs"].strip(), done["subs"]
    assert [r["label"] for r in done["menu"] if r["on"]] == ["Off"], done["menu"]
    _never_kept_the_press(done)


def test_a_kept_press_turns_on_the_english_file_by_itself(authed: TestClient, media_root: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: a pick base TV apps saved ({"id": "find"}) matched nothing once the English file existed, so the
    next episode started with no subtitles. It means "the account's language", so English turns on with no press."""
    _state, media_id = _film(authed, media_root, monkeypatch, Provider())
    _other_press(authed, media_id)
    done = _play(authed, "remembered-found", media_id)
    _found_and_shown(done, authed, media_id, pressed=False)
    assert done["before"]["subs"].strip() == "A found line.", done["before"]


def test_a_kept_press_from_before_this_fix_never_starts_a_find(authed: TestClient, media_root: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: the pick base TV apps saved ({"id": "find"}) was picked again on every open: a find.vtt ask with no
    ``at`` (409) and "Those subtitles couldn't be loaded" before anyone pressed anything."""
    fake = Provider()
    _state, media_id = _film(authed, media_root, monkeypatch, fake)
    done = _play(authed, "remembered", media_id)
    assert not _presses(done), _presses(done)
    assert not done["toast"] and not done["before"]["toast"], done["toast"]
    assert not done["subs"].strip(), done["subs"]
    assert not fake.searched


def test_a_second_press_while_finding_waits_for_the_first(authed: TestClient, media_root: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before (desk review of 46441a4f): a second press started a second find; the first one's answer hid the
    second's "Getting…" note, and a failing second press put the press itself back as the track ("Get English
    subtitles" ticked, nothing on screen)."""
    gate = threading.Event()
    _state, media_id = _film(authed, media_root, monkeypatch, HeldProvider(gate))
    done = _play(authed, "double-press", media_id, gate)
    assert done["again"]["asks"] == 1, f"the second press asked again: {done['again']}"
    assert done["again"]["note"] == "Getting English subtitles…", done["again"]
    assert len(_presses(done)) == 1, _presses(done)
    _found_and_shown(done, authed, media_id)


def test_a_list_that_lands_late_never_brings_the_press_back(authed: TestClient, media_root: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before (desk review of 46441a4f): the list asked as Subtitles opened, answered while the press was still
    finding, landed after the found track was swapped in: "Get English subtitles" came back and English went."""
    gate = threading.Event()
    _state, media_id = _film(authed, media_root, monkeypatch, HeldProvider(gate))
    done = _play(authed, "late-list", media_id, gate)
    late = done["late"]
    assert not any(r["label"] == "Get English subtitles" for r in late), late
    on = [r["label"] for r in late if r["on"]]
    assert on and on[0].startswith("English"), late
    _found_and_shown(done, authed, media_id)


def test_the_viewer_s_row_keeps_focus_when_the_open_menu_redraws(authed: TestClient, media_root: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: a list that changed while Subtitles was open redrew it with the cursor on the ticked row (Off), not
    where the viewer had moved it."""
    _state, media_id = _film(authed, media_root, monkeypatch, Provider())
    done = _play(authed, "focus-kept", media_id)
    focus = done["focus"]
    assert focus["moved"] == "Get English subtitles", focus
    assert focus["after"].startswith("English"), focus
    assert focus["rows"][0].startswith("Off") and any(r.startswith("English") for r in focus["rows"]), focus
    _found_and_shown(done, authed, media_id, pressed=False)
