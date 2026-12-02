"""Stream segments can live on a RAM disk: a configurable directory, and old segments pruned."""

from types import SimpleNamespace

from app import transcode
from app.config import Settings


def test_hls_dir_setting_overrides_the_cache(tmp_path):
    s = Settings(config_dir=tmp_path, data_dir=tmp_path, cache_dir=tmp_path / "cache", hls_dir=tmp_path / "ram")
    assert s.hls_cache_dir == tmp_path / "ram"
    assert Settings(config_dir=tmp_path, data_dir=tmp_path, cache_dir=tmp_path / "cache").hls_cache_dir == tmp_path / "cache" / "hls"


def test_old_segments_are_pruned_and_production_still_counted(tmp_path):
    session = transcode.HlsSession("s", 1, tmp_path, SimpleNamespace(returncode=None))  # type: ignore[arg-type]
    for i in range(200):
        (tmp_path / f"seg{i:05d}.m4s").write_bytes(b"x")
    session.requested = 150
    assert session.prune() == 150 - transcode.HLS_KEEP_BEHIND
    assert not (tmp_path / "seg00000.m4s").exists() and (tmp_path / f"seg{150 - transcode.HLS_KEEP_BEHIND:05d}.m4s").exists()
    assert session.produced() == 200  # the throttle's lead still sees every segment written
