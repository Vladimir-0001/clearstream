"""The opening engine's phase-2 parts that need no libtorrent (docs/OPENING-ENGINE.md "Phase 2"): the curated tracker
list and when it is appended, what a restart does with each torrent of the state folder (``adopt.decide``), and
retiring the engine to qBittorrent (``adopt.retire``). The same paths with the real engine: test_opening_engine_lt.py."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from opening_engine import adopt, handover, trackers

KEY = "ef" * 20


# --- trackers ---


def test_the_curated_list_is_the_shipped_config_file_and_equals_the_apps_public_trackers():
    from app.qbit import PUBLIC_TRACKERS

    assert trackers.load(None) == list(PUBLIC_TRACKERS)  # one list in three places (trackers.txt's header)
    assert trackers.DEFAULT_FILE.name == "trackers.txt"


def test_a_trackers_file_takes_comments_and_refuses_a_line_that_is_no_announce_url(tmp_path):
    good = tmp_path / "t.txt"
    good.write_text("# ours\nudp://a.example:1/announce  # first\n\nhttps://b.example/announce\nudp://a.example:1/announce\n")
    assert trackers.load(good) == ["udp://a.example:1/announce", "https://b.example/announce"]
    bad = tmp_path / "bad.txt"
    bad.write_text("udp://a.example:1/announce\ntracker.example:6969\n")
    with pytest.raises(ValueError, match="line 2"):
        trackers.load(bad)


def test_trackers_go_on_every_public_add_and_never_on_a_private_tracker_s_torrent():
    curated = ["udp://a/announce", "udp://b/announce"]
    # a .torrent: at once, without the ones it names, and never when private
    assert trackers.at_add(curated=curated, existing=["udp://a/announce"], is_torrent=True, private=False) == [
        "udp://b/announce"]
    assert trackers.at_add(curated=curated, existing=[], is_torrent=True, private=True) == []
    # a tracker-less magnet (Bitmagnet's): at once, as app/qbit.py with_trackers does
    assert trackers.at_add(curated=curated, existing=[], is_torrent=False, private=False) == curated
    # one naming only curated trackers: the app's add put its PUBLIC_TRACKERS (the same list) on a tracker-less one
    assert trackers.at_add(curated=curated, existing=["udp://b/announce"], is_torrent=False, private=False) == [
        "udp://a/announce"]
    # a magnet naming another tracker (maybe a private tracker's passkey): not before the metadata says it is public
    assert trackers.at_add(curated=curated, existing=["https://private.example/a/PASSKEY/announce"],
                           is_torrent=False, private=False) == []
    assert trackers.at_add(curated=curated, existing=["udp://a/announce", "https://private.example/announce"],
                           is_torrent=False, private=False) == []
    assert trackers.on_metadata(curated=curated, existing=["https://x/announce"], private=False) == curated
    assert trackers.on_metadata(curated=curated, existing=["https://x/announce"], private=True) == []


# --- the state folder ---


def _bencode(value: object) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, str):
        return _bencode(value.encode())
    if isinstance(value, list):
        return b"l" + b"".join(_bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        return b"d" + b"".join(_bencode(k) + _bencode(value[k]) for k in sorted(value)) + b"e"
    raise TypeError(type(value))


def _state(tmp: Path, *, torrent: bool = True, resume: bool = True, meta: dict[str, Any] | None = None) -> tuple[Path,
                                                                                                                 str]:
    # A pack of 4 files, as its resume data's 4 file priorities say (round 6: a one-file .torrent here made the
    # hand-over's ids 1 and 2 ids qBittorrent doesn't have, now left out: ``handover.qbit_ids``)
    info = _bencode({b"name": b"Pack", b"files": [{b"length": 1, b"path": [f"E0{i}.mkv".encode()]} for i in range(4)],
                     b"piece length": 16384, b"pieces": b"x" * 20})
    key = hashlib.sha1(info, usedforsecurity=False).hexdigest()
    for sub in ("torrents", "resume", "meta"):
        (tmp / sub).mkdir(parents=True, exist_ok=True)
    if torrent:
        (tmp / "torrents" / f"{key}.torrent").write_bytes(b"d4:info" + info + b"e")
    if resume:
        (tmp / "resume" / f"{key}.resume").write_bytes(_bencode({
            b"save_path": b"/downloads", b"file_priority": [4, 0, 0, 4], b"pieces": b"\x01\x00",
            b"trackers": [[b"udp://t.example:1/announce"]]}))
    (tmp / "meta" / f"{key}.json").write_text(json.dumps(meta if meta is not None else
                                                         {"category": "clearstream", "save_path": "/downloads"}))
    return tmp, key


def test_the_state_folder_is_read_without_libtorrent_and_a_damaged_file_counts_as_missing(tmp_path):
    state, key = _state(tmp_path)
    local = adopt.read_local(state, key)
    assert local.torrent is not None and local.resume is not None
    assert local.unwanted == [1, 2] and local.save_path == "/downloads"
    assert local.trackers == ["udp://t.example:1/announce"]
    assert adopt.keys(state) == [key]
    (state / "resume" / f"{key}.resume").write_bytes(b"d4:save")  # cut short by a crash
    (state / "torrents" / f"{key}.torrent").write_bytes(b"not bencoded")
    local = adopt.read_local(state, key)
    assert local.resume is None and local.torrent is None
    with pytest.raises(ValueError):
        adopt.bdecode(b"i1ee")


DONE = {"state": "stalledUP", "progress": 1.0}


@pytest.mark.parametrize(("files", "meta", "row", "known", "action"), [
    # qBittorrent holds it complete: the hand-over had finished before the restart
    ({"torrent": True, "resume": True}, {}, DONE, True, "forget"),
    # qBittorrent got it mid hand-over (added stopped): the steps go on there
    ({"torrent": True, "resume": True}, {"handover": "recheck"}, {"state": "stoppedDL", "progress": 0}, True,
     "finish_handover"),
    # qBittorrent's own copy, no hand-over of ours: never load it beside it
    ({"torrent": True, "resume": True}, {}, {"state": "downloading", "progress": 0.4}, True, "wait"),
    # qBittorrent can't be asked, and a hand-over was under way: wait, decide again later
    ({"torrent": True, "resume": True}, {"handover": "skip"}, None, False, "wait"),
    # the usual restart
    ({"torrent": True, "resume": True}, {}, None, True, "resume"),
    ({"torrent": True, "resume": True}, {}, None, False, "resume"),
    # a crash before the first resume save
    ({"torrent": True, "resume": False}, {}, None, True, "recheck"),
    # a magnet whose metadata never came, and no resume data
    ({"torrent": False, "resume": False}, {}, None, True, "drop"),
])
def test_a_restart_decides_each_torrent_from_its_files_and_qbittorrents_row(tmp_path, files, meta, row, known, action):
    state, key = _state(tmp_path, meta={"category": "clearstream", **meta}, **files)
    assert adopt.decide(adopt.read_local(state, key), row, qbit_known=known).action == action


class Qbit(handover.Qbit):
    """qBittorrent's few hand-over calls, recorded; rows by hash."""

    def __init__(self) -> None:
        super().__init__("http://qbit", "u", "p")
        self.rows: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []

    def login(self) -> None:
        self.calls.append(("login", {}))

    def info(self, key: str) -> dict[str, Any] | None:
        row = self.rows.get(key)
        if row and row["state"] == "checkingDL":
            row["state"] = "stoppedDL"
        return row

    def add(self, torrent: bytes, fields: dict[str, str]) -> None:
        self.calls.append(("add", fields))
        key = handover.info_hash(torrent[torrent.index(b"4:info") + 6:-1])
        self.rows[key] = {"state": "stoppedDL", "progress": 0.0}

    def form(self, path: str, fields: dict[str, str]) -> bytes:
        self.calls.append((path, fields))
        key = fields.get("hashes") or fields.get("hash") or ""
        if path.endswith("recheck"):
            self.rows[key]["state"] = "checkingDL"
        elif path.endswith("start"):
            self.rows[key]["state"] = "downloading"  # half there: qBittorrent fetches the rest
        return b""


def test_retiring_hands_each_torrent_to_qbittorrent_with_a_recheck_and_empties_the_folder(tmp_path):
    state, key = _state(tmp_path)
    q = Qbit()
    report = adopt.retire(state, q, wait=5.0, sleep=lambda s: None)
    assert report == [{"hash": key[:8], "outcome": "handed_over", "how": "recheck", "qbit_state": "downloading",
                       "qbit_progress": 0.0, "seconds": report[0]["seconds"]}]
    names = [c[0].rsplit("/", 1)[-1] for c in q.calls if c[0] != "login"]
    assert names == ["add", "filePrio", "recheck", "start"]
    add = q.calls[1][1]
    assert add["stopped"] == "true" and add["skip_checking"] == "false" and add["savepath"] == "/downloads"
    assert q.calls[2][1] == {"hash": key, "id": "1|2", "priority": "0"}  # the pack's unwanted files stay unwanted
    assert adopt.keys(state) == []


def test_retiring_leaves_qbittorrents_own_copy_alone_and_sends_a_metadata_less_magnet_as_a_magnet(tmp_path):
    state, key = _state(tmp_path)
    q = Qbit()
    q.rows[key] = {"state": "downloading", "progress": 0.5}
    assert adopt.retire(state, q)[0]["outcome"] == "qbittorrent_holds_it"
    assert not any(c[0] == "add" for c in q.calls)

    state2, key2 = _state(tmp_path / "b", torrent=False)
    q2 = Qbit()
    assert adopt.retire(state2, q2)[0]["outcome"] == "added_as_magnet"
    urls = next(f["urls"] for p, f in q2.calls if p.endswith("/add"))
    assert urls.startswith(f"magnet:?xt=urn:btih:{key2}&tr=udp%3A%2F%2Ft.example")


def test_retiring_refuses_while_an_engine_holds_the_state_folder(tmp_path):
    state, _key = _state(tmp_path)
    held = adopt.hold_lock(state)
    try:
        with pytest.raises(SystemExit, match="another engine"):
            adopt.retire(state, Qbit())
    finally:
        held.close()
    assert adopt.keys(state)  # nothing touched


def test_a_failed_step_keeps_the_torrent_for_the_next_retire_run(tmp_path):
    state, key = _state(tmp_path)
    q = Qbit()

    def refuse(torrent: bytes, fields: dict[str, str]) -> None:
        raise handover.QbitError("qBittorrent refused the add")

    q.add = refuse
    assert adopt.retire(state, q)[0]["outcome"] == "failed"
    assert adopt.keys(state) == [key]
