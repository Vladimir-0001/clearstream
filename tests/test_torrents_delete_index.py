"""Deleting a download with its files forgets its library rows at once (not at the next scan)."""

import time


def _row(state, rel):
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES(0, ?, 'x', 'video', 'video/mp4', 1, 0, ?)", (rel, time.time()))


def _rels(state):
    with state.db.connect() as conn:
        return sorted(r["rel_path"] for r in conn.execute("SELECT rel_path FROM media WHERE root_index=0"))


def test_deleting_with_files_forgets_library_rows(authed, fake_qbit):
    state = authed.app.state.cs
    h, other = "ab" * 20, "cd" * 20
    fake_qbit.torrents[h] = {"hash": h, "name": "Film (1960) [720p]", "progress": 0.02, "state": "downloading",
                             "content_path": "/downloads/Film (1960) [720p]"}
    fake_qbit.torrents[other] = {"hash": other, "name": "Film.1960.mkv", "progress": 0.5, "state": "downloading",
                                 "content_path": "/downloads/Film.1960.mkv"}
    for rel in ["Film (1960) [720p]/Film.mp4", "Film (1960) [720p] extra/keep.mp4", "Film.1960.mkv"]:
        _row(state, rel)
    assert authed.delete(f"/api/torrents/{h}?delete_files=true").status_code == 204
    assert _rels(state) == ["Film (1960) [720p] extra/keep.mp4", "Film.1960.mkv"]
    # Removing only the download (keeping files) leaves the library alone.
    assert authed.delete(f"/api/torrents/{other}").status_code == 204
    assert "Film.1960.mkv" in _rels(state)
