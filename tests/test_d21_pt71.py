"""Day 21, server: pentest PT-71 (docs/SECURITY.md "Day 21: PT-71").

GUARD_CAP (PT-68) counted a member's magnets *waiting* for their details, not the ones *held*: when a guard's
METADATA_WAIT ran out, ``_guard_until_checked`` returned and the dead magnet stayed in qBittorrent, unchecked and out
of the count, so a member could hold 30 more every 30 min (1,440 a day). With 1,200 held, every account's Library took
13 ms -> 1.1 s, and its per-title pass over every download held the event loop (another account's session check 43 ->
237-724 ms).

Now: (1) a member's magnet still without its details at the end of its wait is removed (files kept; nothing was
written), the activity log says so and the member's Downloads names it for a day; an administrator's are not; (2) the
Library reads the downloads once per request (``library.Fetching``) and matches only downloads with their details by
name, so 1,200 dead downloads cost it a path parse each, not one per library file and title. METADATA_WAIT and
METADATA_POLL are module constants tests patch (no kit needed). A fake qBittorrent; nothing is downloaded.
"""

from __future__ import annotations

import time
from threading import Event

import pytest

from app import watch
from app.qbit import QbitError
from app.routers import library, torrents
from tests import test_local_index, test_watch_pack_episode
from tests.test_d18_security import _magnet, _spy_deletes, _until, pack  # noqa: F401 - fixture
from tests.test_d20_pt68 import _digest, _waiting
try:
    from tests.test_library import seed_show
except ImportError:  # public export: private test tooling, see private_only.txt
    seed_show = None
from tests.test_library_pack_episode import E01, E02, _pack_fetching_episode_2, _show_item
from tests.test_watch_member_view import _put

# Round 4's fixtures (the Get & play pack scenario): the local index, a show it has as a pack, and a qBittorrent with
# file lists. ``pack`` (day 18) works on this qBittorrent too: it reads file lists through its own fake.
net, show, fake_qbit = test_local_index.net, test_watch_pack_episode.show, test_watch_pack_episode.fake_qbit


def _short_wait(monkeypatch: pytest.MonkeyPatch, wait: float = 2.0) -> None:
    # Day 25 (docs/CI.md "Day 25"): 2 s, not 0.6. A guard that never saw its magnet listed ends at the wait without
    # removing it, and on a loaded CI worker the fake's listing (``_no_details``, right after the add) came later than
    # 0.6 s: CI run 3380 held one magnet ("was 12"), and the Jetson's xdist runs failed the first test below.
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.05)
    monkeypatch.setattr(torrents, "METADATA_WAIT", wait)  # production: 1800 s


def _no_details(fake_qbit, digest: str, name: str) -> None:
    _put(fake_qbit, digest, name, state="metaDL")
    fake_qbit.torrents[digest]["has_metadata"] = False  # as qBittorrent 5.1's list says it


def _expired(state) -> list[tuple[str, str, str]]:
    with state.db.connect() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT username, target, detail FROM audit WHERE action = ? ORDER BY id", (torrents.EXPIRED_MAGNET,))]


def _dead(fake_qbit, n: int) -> list[str]:
    """``n`` downloads that never get their details (the pentest's held magnets), each its own name."""
    hashes = []
    for i in range(n):
        h = f"{0xF00000 + i:040x}"
        fake_qbit.torrents[h] = {"hash": h, "name": f"pt71-held-{i}", "state": "metaDL", "progress": 0,
                                 "has_metadata": False, "size": 0, "num_seeds": 0, "dlspeed": 0,
                                 "added_on": int(time.time()), "save_path": "/downloads",
                                 "content_path": f"/downloads/pt71-held-{i}"}
        hashes.append(h)
    return hashes


# ----- 1. a member's magnet without its details at the end of its wait is removed, and said


def test_pt71_a_members_magnet_still_without_details_when_its_wait_ends_is_removed_and_said(pack, fake_qbit,  # noqa: F811
                                                                                          monkeypatch) -> None:
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    _short_wait(monkeypatch)
    deleted = _spy_deletes(state, monkeypatch)
    mine, admins = _digest(1), _digest(2)
    assert _magnet(rowan, mine, "Dead.Magnet.One").status_code == 201
    _no_details(fake_qbit, mine, "Dead.Magnet.One")
    assert _magnet(admin, admins, "Admins.Dead.Magnet").status_code == 201  # no guard: the administrator's own
    _no_details(fake_qbit, admins, "Admins.Dead.Magnet")
    assert _until(lambda: mine not in fake_qbit.torrents, 10), "was left in qBittorrent, unchecked, for good"
    assert deleted == [([mine], False)], "removed with its files kept (it has none)"
    # The row deletion commits before its worker returns and the awaiting guard task finishes. Observe both
    # completed effects in the same wait (CI 3894 / job 4410), rather than reading the cap once between them.
    assert _until(lambda: not torrents._guard_rows(state) and _waiting(state, "rowan") == 0)
    assert _until(lambda: _expired(state) == [("rowan", mine, torrents.NEVER_FOUND)], 5), _expired(state)
    time.sleep(0.3)
    assert admins in fake_qbit.torrents, "an administrator's magnet is never removed this way"
    # The member's Downloads says what happened, by the download's name (never its hash); only to them.
    removed = rowan.get("/api/torrents").json()["removed"]
    assert [(r["title"], r["message"]) for r in removed] == [("Dead Magnet One", torrents.NEVER_FOUND)]
    assert admin.get("/api/torrents").json()["removed"] == []
    # The activity log names it too, as a title.
    entry = next(e for e in admin.get("/api/admin/activity").json() if e["action"] == torrents.EXPIRED_MAGNET)
    assert entry["username"] == "rowan" and entry["title"] and mine not in entry["title"]


def test_pt71_waits_for_guard_completion_after_its_row_is_removed(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """The row deletion commits in a worker before its awaiting guard task finishes (CI 3894 / job 4410)."""
    held, release = Event(), Event()
    keep_guard, waiting = torrents._keep_guard, _waiting
    observed: list[int] = []

    def keep_guard_with_gap(state, info_hash, username):
        keep_guard(state, info_hash, username)
        if info_hash == _digest(1) and username is None:
            held.set()
            assert release.wait(5), "the completed-state observation releases the guard's worker"

    def waiting_with_gap(state, username):
        count = waiting(state, username)
        if held.is_set() and not release.is_set():
            assert not torrents._guard_rows(state)
            assert count == 1, "the row is gone but the guard still holds its cap place"
            assert _expired(state) == [("rowan", _digest(1), torrents.NEVER_FOUND)]
            observed.append(count)
            release.set()
        return count

    monkeypatch.setattr(torrents, "_keep_guard", keep_guard_with_gap)
    monkeypatch.setitem(globals(), "_waiting", waiting_with_gap)
    try:
        test_pt71_a_members_magnet_still_without_details_when_its_wait_ends_is_removed_and_said(
            pack, fake_qbit, monkeypatch)
        assert observed == [1], "the completion check crossed the committed-row/pending-task gap"
    finally:
        release.set()  # release even if an assertion fails, so teardown never retains a held worker


def test_pt71_the_cap_now_bounds_the_magnets_a_member_holds(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """The pentest's probe: cap 3, four "half-hours" of three dead magnets each. Before: 12 held in qBittorrent, none
    guarded. Now each is removed when its wait ends: none held."""
    rowan, state = pack["member"], pack["state"]
    _short_wait(monkeypatch)
    monkeypatch.setattr(torrents, "GUARD_CAP", 3)  # production: 30
    held = []
    for rnd in range(4):
        for i in range(3):
            h = _digest(100 * rnd + i + 1)
            assert _magnet(rowan, h, f"Dead.{rnd}.{i}").status_code == 201
            _no_details(fake_qbit, h, f"Dead.{rnd}.{i}")
            held.append(h)
        assert _magnet(rowan, _digest(999), "Over.Cap").status_code == 429
        assert _until(lambda: _waiting(state, "rowan") == 0 and not torrents._guard_rows(state), seconds=10)
    assert [h for h in held if h in fake_qbit.torrents] == [], "was 12: the cap counted waiting, not held"
    assert len(_expired(state)) == 12


def test_pt71_a_magnet_whose_details_came_is_not_removed_when_its_wait_ends(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Details in but its file list not yet answered at the end of the wait: kept, as before (it is downloading)."""
    rowan, state = pack["member"], pack["state"]
    _short_wait(monkeypatch)
    h = _digest(3)
    assert _magnet(rowan, h, "Slow.Files").status_code == 201
    _put(fake_qbit, h, "Slow.Files", state="downloading")  # no file list in ``pack["listing"]``: never checked
    assert _until(lambda: not torrents._guard_rows(state), 10)
    assert h in fake_qbit.torrents and _expired(state) == []


def test_pt71_a_dead_magnet_another_account_joined_since_is_kept(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    _short_wait(monkeypatch, 1.0)
    h = _digest(4)
    assert _magnet(rowan, h, "Shared.Dead").status_code == 201
    _no_details(fake_qbit, h, "Shared.Dead")
    state.qbit._read_cache.clear()
    assert _magnet(admin, h, "Shared.Dead").json()["joined"] is True  # the administrator wants it too
    assert _until(lambda: not torrents._guard_rows(state), 10)
    assert h in fake_qbit.torrents and _expired(state) == [], "removing it would take someone else's download"


def test_pt71_an_older_add_by_someone_else_does_not_keep_a_members_dead_magnet(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Only an add or join *since* the member's counts: history from before can't be used to hold dead magnets."""
    rowan, state = pack["member"], pack["state"]
    _short_wait(monkeypatch)
    h = _digest(5)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'magnet', 'x', ?, 'Old.Name', 'admin')", (time.time() - 86400, h))
    torrents.invalidate_downloads_view()
    assert _magnet(rowan, h, "Old.Name").status_code == 201
    _no_details(fake_qbit, h, "Old.Name")
    assert _until(lambda: h not in fake_qbit.torrents, 10)
    assert _until(lambda: _expired(state) == [("rowan", h, torrents.NEVER_FOUND)], 5), _expired(state)


def test_pt71_a_removal_qbittorrent_does_not_answer_keeps_the_guard_row_for_the_next_start(pack, fake_qbit,  # noqa: F811
                                                                                          monkeypatch) -> None:
    rowan, state = pack["member"], pack["state"]
    _short_wait(monkeypatch)
    calls: list[list[str]] = []

    async def down(hashes: list[str], *, delete_files: bool) -> None:
        calls.append(hashes)
        raise QbitError("qBittorrent is not answering")

    monkeypatch.setattr(state.qbit, "delete", down)
    h = _digest(6)
    assert _magnet(rowan, h, "Unanswered").status_code == 201
    _no_details(fake_qbit, h, "Unanswered")
    assert _until(lambda: len(calls) == torrents.EXPIRE_TRIES and _waiting(state, "rowan") == 0, 10)
    assert torrents._guard_rows(state) == {h: "rowan"}, "kept: the next start watches it again and removes it"
    assert _expired(state) == []


# ----- 2. the Library reads the downloads once per request


CASES = [  # (content_path, name, progress): unfinished_local's shapes, single files, packs, trailing slashes, fallbacks
    ("/downloads/Film.2020/Film.2020.mkv", "Film.2020", 0.5), ("/downloads/Pack.S01", "Pack.S01", 0.2),
    ("/downloads/Pack.S01/", "Pack.S01", 0.3), ("/downloads/Done.Pack", "Done.Pack", 1.0),
    ("", "Named.Only", 0.0), ("/elsewhere/Out.Of.Root", "Out.Of.Root", 0.1), ("/downloads/A/B", "B", 0.4),
    ("/downloads/A", "A", 0.6), ("/downloads", "Root", 0.1), ("/downloads/Single.mkv", "Single.mkv", 0.7),
]
PATHS = ["Film.2020/Film.2020.mkv", "Pack.S01/E01.mkv", "Pack.S01", "Done.Pack/E1.mkv", "Named.Only/x.mkv",
         "Named.Only", "Out.Of.Root/x.mkv", "A/B/c.mkv", "A/c.mkv", "Single.mkv", "Single.mkv/x", "Other/x.mkv",
         "Pack.S01x/E01.mkv", "A//B/c.mkv"]


@pytest.mark.parametrize("order", [1, -1])
def test_pt71_fetching_answers_what_unfinished_local_answered(order: int) -> None:
    raws = [{"hash": f"{i:040x}", "content_path": c, "name": n, "progress": p}
            for i, (c, n, p) in enumerate(CASES)][::order]
    fetching = library.Fetching(raws, "/downloads")
    finished = {"Pack.S01/E01.mkv"}
    for root in (0, 1):
        for path in PATHS:
            row = {"root_index": root, "rel_path": path}
            for done in ((), finished):
                held = fetching.holder(row, done)
                assert (held is not None) == watch.unfinished_local(row, raws, "/downloads", done), (path, root, done)
                if held is not None:  # the download the old pass found first (``media.download_progress``'s too)
                    first = next(r for r in raws if watch.unfinished_local(row, [r], "/downloads", done))
                    assert held[1] is first, path


def _seed_titles(client, media_root) -> None:
    """Eight catalogued shows of five episodes and eight catalogued films, as the probe's library."""
    state = client.app.state.cs
    for s in range(8):
        videos = [{"season": 1, "episode": i, "title": f"E{i}", "released": "2020-01-01T00:00:00Z"} for i in range(1, 9)]
        state.entertainment._write_cache(f"/meta/series/tt71000{s:02d}.json", {"meta": {
            "id": f"tt71000{s:02d}", "name": f"Show Number {chr(65 + s)}", "releaseInfo": "2020", "videos": videos}})
        for e in range(1, 6):
            (media_root / f"Show.Number.{chr(65 + s)}.S01E0{e}.1080p.mkv").write_bytes(b"video")
    for f in range(8):
        state.entertainment._write_cache(f"/meta/movie/tt72000{f:02d}.json", {"meta": {
            "id": f"tt72000{f:02d}", "name": f"Film Number {chr(65 + f)}", "releaseInfo": "2019"}})
        (media_root / f"Film.Number.{chr(65 + f)}.2019.1080p.mkv").write_bytes(b"video")
    state.indexer.scan()


def test_pt71_twelve_hundred_dead_downloads_cost_the_library_one_look_each(authed, media_root, fake_qbit,
                                                                           monkeypatch) -> None:
    """Before: each of the 48 library files was compared with every download (57,600 path parses) and each of the 16
    titles matched every download's name (19,200 matches): 13 ms -> 1.1 s in the sandbox. Now one parse each, no
    match, and the same answer."""
    _seed_titles(authed, media_root)
    before = authed.get("/api/library", params={"page_size": 48}).json()
    _dead(fake_qbit, 1200)
    authed.app.state.cs.qbit._read_cache.clear()  # qBittorrent's one-second read cache: the list with them
    parsed, matched = [], []
    relative, match = watch._relative, library.match_release
    monkeypatch.setattr(watch, "_relative", lambda *a: parsed.append(a) or relative(*a))
    monkeypatch.setattr(library, "match_release", lambda *a, **k: matched.append(a[0]) or match(*a, **k))
    after = authed.get("/api/library", params={"page_size": 48}).json()
    assert len(parsed) <= 1200 + 10, f"was one per library file and download: {len(parsed)}"
    assert not [n for n in matched if n.startswith("pt71-held-")], "a download without its details names nothing"
    assert (after["items"], after["stats"], after["total"]) == (before["items"], before["stats"], before["total"])
    assert sum(1 for g in before["items"] if g["title"]) == 16, "every title catalogued: each has names to match"
    assert len(after["items"]) == 18 and fake_qbit.torrents and len(fake_qbit.torrents) == 1200


def test_pt71_a_magnet_without_details_is_no_downloading_episode_on_the_library_card(authed, media_root,
                                                                                    fake_qbit) -> None:
    """Lead decision (docs/ROADMAP.md, day 21): a magnet that hasn't found its details names no files, so the card
    counts the episode missing (as when it is removed); once its details come it is downloading, as before."""
    seed_show(authed, media_root)
    fake_qbit.torrents["c" * 40] = {"hash": "c" * 40, "name": "Example.S01E02.1080p.mkv", "progress": 0,
                                    "state": "metaDL", "has_metadata": False}
    card = authed.get("/api/library", params={"kind": "series"}).json()["items"][0]
    assert (card["summary"]["downloading"], card["summary"]["missing"]) == (0, 2)
    fake_qbit.torrents["c" * 40].update(state="downloading", has_metadata=True, progress=0.1)
    authed.app.state.cs.qbit._read_cache.clear()
    card = authed.get("/api/library", params={"kind": "series"}).json()["items"][0]
    assert (card["summary"]["downloading"], card["summary"]["missing"]) == (1, 1)


# ----- 3. the family's path: Get & play, the Library and Continue watching, with many downloads held


def test_pt71_get_and_play_the_library_and_continue_watching_are_unchanged_beside_many_dead_downloads(
        show, fake_qbit, media_root) -> None:
    """Round 5's pack: episode 1 watched to 1200 s, episode 2 downloading in the same pack. 1,200 dead downloads
    beside it change nothing the family sees: the Library lists and resumes episode 1, offers episode 2 as still
    coming (with its progress), and Home's Continue watching and the player resume at 1200 s."""
    client = show.client
    _, ids = _pack_fetching_episode_2(client, fake_qbit, media_root)
    plain = _show_item(client)
    _dead(fake_qbit, 1200)
    client.app.state.cs.qbit._read_cache.clear()
    item = _show_item(client)
    files = {f["media"]["rel_path"]: f for f in item["files"]}
    assert E01 in files and files[E01]["position"] == 1200 and E02 not in files
    assert item["resume"] is not None and item["resume"]["media"]["id"] == ids[E01]
    coming = {d["media"]["rel_path"]: d for d in item["downloading"]}
    assert E02 in coming and coming[E02]["progress"] is not None
    assert (item["files"], item["downloading"], item["summary"], item["resume"]) == (
        plain["files"], plain["downloading"], plain["summary"], plain["resume"])
    row = next(r for r in client.get("/api/playback").json() if r["media"]["id"] == ids[E01])
    assert row["position"] == 1200 and row["duration"] == 3000
    assert client.get(f"/api/playback/{ids[E01]}").json()["position"] == 1200

