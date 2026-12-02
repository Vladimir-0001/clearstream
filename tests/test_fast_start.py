"""Library Play without disk waits: remembered paths, stamp-keyed and persisted probe plans."""

import asyncio
from pathlib import Path

from app import transcode
from app.routers import media


def test_probe_plan_survives_a_restart_and_needs_no_stat(tmp_path, settings, monkeypatch):
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    runs = []

    def fake_ffprobe(path):
        runs.append(path)
        return {"streams": [{"codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p"}],
                "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "60"}}

    def no_stat(self, *args, **kwargs):
        raise AssertionError("stat must not run when the indexed stamp is known")

    monkeypatch.setattr(transcode, "_run_ffprobe", fake_ffprobe)
    monkeypatch.setattr(Path, "stat", no_stat)
    path = tmp_path / "missing-on-purpose.mp4"
    first = asyncio.run(transcode.probe(path, "video/mp4", stamp=(10, 1.5), db=db))
    transcode._probe_cache.clear()  # what a restart does
    second = asyncio.run(transcode.probe(path, "video/mp4", stamp=(10, 1.5), db=db))
    assert first == second and len(runs) == 1
    asyncio.run(transcode.probe(path, "video/mp4", stamp=(11, 1.5), db=db))  # a changed file is probed again
    assert len(runs) == 2


def test_resolved_paths_are_reused_briefly(authed, monkeypatch):
    state = authed.app.state.cs
    state.indexer.scan()
    item = next(i for i in authed.get("/api/media").json()["items"] if i["kind"] == "video")
    real, calls = media.safe_join, []
    monkeypatch.setattr(media, "safe_join", lambda *a: calls.append(a) or real(*a))
    media._resolved.clear()
    first, _ = media._resolve(state, item["id"])
    second, _ = media._resolve(state, item["id"])
    assert first == second and second.is_file()
    assert len(calls) == 1  # the second request did not walk the disk again
    monkeypatch.setattr(media, "RESOLVE_TTL", -1)
    media._resolved.clear()
    media._resolve(state, item["id"])
    media._resolve(state, item["id"])
    assert len(calls) == 3  # expired entries are resolved again
