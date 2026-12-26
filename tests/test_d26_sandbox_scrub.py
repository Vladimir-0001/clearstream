"""Day 26, privacy 2 (docs/SANDBOX.md "What the copy keeps", docs/SECURITY.md "Day 26: privacy 2"; user team day 26,
F3): the sandbox's scrubbed copy of production's database kept the family's catalog searches (509 ``search=`` keys) and
the title sheets they opened (546 ``/meta/`` rows), readable by any agent with a sandbox. The scrub now also clears
what no single account owns but still says what someone searched, opened, watched or downloaded, and keeps what the
sandbox needs: the library, the downloads themselves, Cinemeta's Browse pages, the artwork marks."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

try:
    from tests.test_sandbox_kit import FAMILY, kit, production_like
except ImportError:  # public export: private test tooling, see private_only.txt
    FAMILY = kit = production_like = None

SEARCHED = "sandbox private words"  # a stand-in for a family member's search (the test never uses a real one)
OPENED = "tt0070917"
BROWSE = "/catalog/movie/top/genre=Drama&skip=24.json"


def lived_in(path: Path) -> None:
    """production_like plus the shared rows that said what the family did (as production's database has them)."""
    production_like(path)
    conn = sqlite3.connect(path)
    rows = [
        (f"/catalog/movie/top/search={SEARCHED.replace(' ', '%20')}.json", '{"metas":[]}'),
        (f"/catalog/series/top/search={SEARCHED.replace(' ', '%20')}.json", '{"metas":[]}'),
        (f"/meta/movie/{OPENED}.json", '{"meta":{"id":"%s","name":"Opened"}}' % OPENED),  # noqa: UP031
        (f"/meta/series/{OPENED}.json", '{"meta":{}}'),
        ("/catalog/movie/top.json", '{"metas":[{"id":"tt1","name":"Popular"}]}'),
        (BROWSE, '{"metas":[]}'),
        ("/catalogs/addon.json", "{}"),  # any other upstream answer: not a Browse page, so it goes too
    ]
    conn.executemany("INSERT INTO entertainment_cache(key, payload, fetched_at) VALUES(?, ?, 1)", rows)
    conn.execute("INSERT INTO audit(created_at, username, action, target) VALUES(1, 'admin', 'download.remove', ?)",
                 (f"Opened ({OPENED}) added by quill",))
    conn.execute("INSERT INTO follow_grabs(title_id, season, episode, state, username, created_at, updated_at) "
                 "VALUES(?, 1, 2, 'done', 'marlo', 1, 1)", (OPENED,))
    conn.execute("INSERT INTO submissions(created_at, kind, source, name, username) "
                 "VALUES(1, 'magnet', 'magnet:?xt=urn:btih:def', 'Film 2', 'removed:quill')")
    conn.execute("INSERT INTO media_damage(media_id, at_seconds, rel_path, size, mtime, reports, reported_at, "
                 "reporters) VALUES(1, 120, 'Films/A.mkv', 10, 1, 2, 1, ?)", (json.dumps(["rowan", "marlo"]),))
    conn.execute("INSERT INTO settings(key, value) VALUES('metadata_guard:abc', 'rowan')")
    conn.execute("INSERT INTO settings(key, value) VALUES('metadata_guard:fff', 'sbx-member')")
    conn.execute("INSERT INTO settings(key, value) VALUES('artwork_overrides', ?)",
                 (json.dumps({OPENED: {"poster": True, "by": "admin", "at": 5.0}}),))
    conn.commit()
    conn.close()


def scrubbed(tmp_path: Path, adopt: str | None = None) -> tuple[sqlite3.Connection, dict, bytes]:
    src, dest = tmp_path / "prod.sqlite3", tmp_path / f"copy-{adopt}.sqlite3"
    lived_in(src)
    kit.backup_readonly(src, dest)
    report = kit.scrub(dest, kit.new_credentials(tmp_path / f"creds-{adopt}"), adopt=adopt)
    return sqlite3.connect(dest), report, dest.read_bytes()


def test_the_copy_keeps_no_search_title_sheet_or_activity_the_family_left(tmp_path: Path) -> None:
    conn, report, raw = scrubbed(tmp_path)
    keys = sorted(r[0] for r in conn.execute("SELECT key FROM entertainment_cache"))
    assert keys == sorted([BROWSE, "/catalog/movie/top.json"]), f"before: searches and title sheets stayed ({keys})"
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == 0, "before: the admin log said who removed what"
    for table in kit.ATTRIBUTED_TABLES:
        names = {r[0] for r in conn.execute(f"SELECT username FROM {table}")}  # noqa: S608 - fixed names
        assert names <= {None}, f"before: {table} said whose download it was ({len(names)} names)"
    assert conn.execute("SELECT reporters FROM media_damage").fetchall() == [("[]",)], "who saw the damaged spot"
    guards = dict(conn.execute("SELECT key, value FROM settings WHERE key LIKE 'metadata_guard:%'"))
    assert guards == {"metadata_guard:fff": "sbx-member"}, "a family member's waiting magnet"
    art = json.loads(conn.execute("SELECT value FROM settings WHERE key='artwork_overrides'").fetchone()[0])
    assert art == {OPENED: {"poster": True, "at": 5.0}}, "the mark stays, who made it goes"
    # What the sandbox needs stays: the library, the downloads (now nobody's), the counts of a damaged spot.
    assert conn.execute("SELECT count(*) FROM media").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM submissions").fetchone()[0] == 2
    assert conn.execute("SELECT reports FROM media_damage").fetchone()[0] == 2
    conn.close()
    # Not left in freed pages either (secure_delete + VACUUM), and the report says counts, never words.
    for gone in (SEARCHED.replace(" ", "%20"), f"/meta/movie/{OPENED}", "added by quill", "removed:quill", *FAMILY):
        assert gone.encode() not in raw, f"{gone!r} is still in the file's bytes"
    assert report["cleared"]["catalog_searches_and_titles"] == 5
    assert SEARCHED not in json.dumps(report) and OPENED not in json.dumps(report)


def test_adopt_gives_the_adopted_accounts_downloads_to_the_member_and_clears_the_rest(tmp_path: Path) -> None:
    conn, _, _ = scrubbed(tmp_path, adopt="rowan")
    owners = sorted((r[0] or "") for r in conn.execute("SELECT username FROM submissions"))
    assert owners == ["", kit.MEMBER], owners  # the adopted "Film" is the member's now; a retired name is cleared
    assert conn.execute("SELECT username FROM follow_grabs").fetchall() == [(None,)]
    conn.close()


def test_an_unreadable_artwork_row_is_dropped_not_copied(tmp_path: Path) -> None:
    src = tmp_path / "prod.sqlite3"
    production_like(src)
    conn = sqlite3.connect(src)
    conn.execute("INSERT INTO settings(key, value) VALUES('artwork_overrides', 'not json by rowan')")
    conn.commit()
    conn.close()
    dest = tmp_path / "copy.sqlite3"
    kit.backup_readonly(src, dest)
    kit.scrub(dest, kit.new_credentials(tmp_path / "creds"))
    conn = sqlite3.connect(dest)
    assert conn.execute("SELECT count(*) FROM settings WHERE key='artwork_overrides'").fetchone()[0] == 0
    conn.close()
