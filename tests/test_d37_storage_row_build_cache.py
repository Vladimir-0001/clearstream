"""Day 37: what the desk read on production's Health page, 2026-12-09 ~19:00Z (docs/SELF-HEALING.md "Two symptoms
from production's Health page").

(b) The storage row said "Getting full: 22 GB free": the system disk's free space (10.4 %, above its line), while the
    drive under its line was /downloads (1.9 TB, 94.8 GB free). It also offered Clean up, which frees Docker's disk
    only, so a press left the row at "look".
(c) Clean up and the snapshot promised 1.727 GB of build cache (`docker system df`'s Reclaimable); the prune Clean up
    runs freed 0 B, because every record older than 48 h had a newer child.
Each test fails before this change."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from app import hosthealth
from app.storage import VolumeUsage
from tests.test_d30_host_helper import Clock, FakeRunner, helper

GB = 1024**3


@pytest.fixture(autouse=True)
def _no_real_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Clean up removes real folders: every test here points it at tmp_path, never the host's /dev/shm (day 37: a
    first draft of the clean-up test below ran without this and emptied a live gate sandbox's data folder)."""
    shm = tmp_path / "shm"
    (shm / "clearstream-sbx-1000").mkdir(parents=True)
    monkeypatch.setattr(helper, "SHM", shm)
    monkeypatch.setattr(helper, "SBX_ROOT", shm / "clearstream-sbx-1000")
    monkeypatch.setattr(helper, "KEEP_IMAGES", tmp_path / "keep-images.txt")
    monkeypatch.setattr(helper, "KEEP_DIR", tmp_path / "keep-images.d")
    # The desk: refuse any real path outside tmp_path, whatever the helper's folders say.
    real_rmtree, real_unlink = helper.shutil.rmtree, Path.unlink

    def _inside(path: Any) -> Path:
        found = Path(path).resolve()
        if not found.is_relative_to(tmp_path.resolve()):
            raise AssertionError(f"Clean up reached outside the test's folder: {found}")
        return found

    monkeypatch.setattr(helper.shutil, "rmtree", lambda path, *a, **k: real_rmtree(_inside(path), *a, **k))
    real_remove = helper.remove_folder_at  # day 37: Clean up removes through an open folder; the same refusal
    monkeypatch.setattr(helper, "remove_folder_at", lambda fd, name, **kw: (
        _inside(Path(os.readlink(f"/proc/self/fd/{fd}")) / name), real_remove(fd, name, **kw))[-1])
    monkeypatch.setattr(Path, "unlink", lambda self, *a, **k: real_unlink(_inside(self), *a, **k))
NOW = 1_800_000_000.0  # the fake clock's start (2027-01-15)


def _vol(name: str, total_gb: float, free_gb: float) -> VolumeUsage:
    total, free = int(total_gb * GB), int(free_gb * GB)
    return VolumeUsage(name=name, path=f"/{name}", total_bytes=total, used_bytes=total - free, free_bytes=free)


def _snap(free_gb: float, total_gb: float = 230, frees_gb: float = 2.3) -> dict[str, Any]:
    return {"containers": {}, "disk": {"free": int(free_gb * GB), "total": int(total_gb * GB), "build_cache": 0},
            "cleanup": {"bytes": int(frees_gb * GB), "folders": 0, "images": 3, "build_cache": 0}}


# ------------------------------------------------------------------------- (b) the storage row
def test_b_production_the_row_names_the_downloads_drive_and_offers_no_clean_up() -> None:
    volumes = [_vol("downloads", 1900, 94.8), _vol("data", 230, 24.0), _vol("config", 230, 24.0)]  # one disk, 10.4 %
    row = hosthealth._storage(_snap(24.0), volumes, 5 * GB)
    assert row["state"] == "look"
    assert row["words"] == "The downloads drive is getting full: 95 GB free. Remove films you’re done with, or add a drive."
    assert row["fix"] is None  # Clean up frees the system disk only: offered here, a press left the row at "look"


def test_b_the_system_disk_under_its_line_still_offers_clean_up() -> None:
    volumes = [_vol("downloads", 1900, 900), _vol("data", 230, 20.0)]
    row = hosthealth._storage(_snap(20.0), volumes, 5 * GB)
    assert (row["state"], row["fix"], row["frees"]) == ("look", "clean-up", int(2.3 * GB))
    assert row["words"] == "The disk with Clearstream’s database is getting full: 20 GB free."


def test_b_almost_full_names_the_drive_with_the_fewest_bytes() -> None:
    volumes = [_vol("downloads", 1900, 3.0), _vol("data", 230, 2.5)]
    row = hosthealth._storage(None, volumes, 5 * GB)
    assert row["state"] == "broken"
    assert row["words"].startswith("The downloads drive (3.0 GB free) and the disk with Clearstream’s database (2.5 GB "
                                   "free) are both almost full.")  # day 37 B: both named
    assert row["fix"] is None  # no helper reading: nothing to offer


def test_b_almost_full_offers_clean_up_only_while_dockers_disk_is_under_its_line() -> None:
    """#538 review 4: "almost full" never offered a fix, even when the database shares Docker's disk."""
    volumes = [_vol("downloads", 1900, 900), _vol("data", 230, 2.5)]
    row = hosthealth._storage(_snap(2.5), volumes, 5 * GB)
    assert (row["state"], row["fix"], row["frees"]) == ("broken", "clean-up", int(2.3 * GB))
    films = [_vol("downloads", 1900, 3.0), _vol("data", 230, 60.0)]
    assert hosthealth._storage(_snap(60.0), films, 5 * GB)["fix"] is None  # the films drive alone: Clean up can't help


# ------------------------------------------------------------------------- (c) what the prune can free
def _rec(rid: str, size: str, used: str, *, parent: str = "", shared: bool = False, in_use: bool = False
         ) -> dict[str, Any]:
    stamp = f"{used}.123456789 +0000 UTC"
    return {"ID": rid, "Parent": parent, "CacheType": "regular", "Size": size, "Shared": str(shared).lower(),
            "InUse": str(in_use).lower(), "CreatedAt": stamp, "LastUsedAt": stamp, "Description": "x"}


OLD, RECENT = "2027-01-10 00:00:00", "2027-01-14 12:00:00"  # 5 days and 20 hours before NOW


def test_c_production_shape_old_records_under_a_newer_child_free_nothing() -> None:
    """The desk's `docker buildx du --verbose`: records over 48 h old, each with a child used 21 h ago."""
    records = [_rec("apt", "455MB", OLD), _rec("pip", "22.7MB", OLD, parent="apt"),
               _rec("new", "1.34kB", RECENT, parent="pip"), _rec("shared", "1.054GB", OLD, shared=True)]
    assert helper.prunable_cache(json.dumps(records), NOW) == 0


def test_c_only_whole_old_unshared_branches_count() -> None:
    records = [
        _rec("a", "1GB", OLD), _rec("a2", "200MB", OLD, parent="a"),  # an old branch: both go (1.2 GB)
        _rec("b", "500MB", OLD, in_use=True),  # in use: stays
        _rec("c", "300MB", OLD, shared=True), _rec("c2", "100MB", OLD, parent="c"),  # c2 goes; c is shared
        _rec("d", "700MB", "not a time"),  # a time it can't read: counted as not old
        _rec("e", "50MB", RECENT),
    ]
    assert helper.prunable_cache(json.dumps(records), NOW) == 1_000_000_000 + 200_000_000 + 100_000_000


def test_c_unreadable_output_promises_nothing() -> None:
    for out in ("", "Build Cache|2.989GB|2.152GB", "{}", "null", "[1, 2]"):
        assert helper.prunable_cache(out, NOW) == 0


def test_c_the_snapshot_and_clean_up_report_what_the_prune_frees(tmp_path: Path) -> None:
    class Prod(FakeRunner):
        def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
            if argv[:4] == ["docker", "system", "df", "-v"] and "{{json .BuildCache}}" in argv:
                self.calls.append(list(argv))
                return 0, json.dumps([_rec("apt", "1.7GB", OLD), _rec("new", "1kB", RECENT, parent="apt")])
            return super().run(argv, timeout)

    clock = Clock(NOW)
    host = helper.Host(Prod(), helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)
    assert host.build_cache() == 0  # "Reclaimable" said 1.727 GB (the summary line the old reading used)


def test_c_clean_up_reports_what_the_prune_reclaimed(tmp_path: Path) -> None:
    """#538 review 2: "freed" added the estimate whatever the prune did; a prune that frees 0 B adds 0."""
    class Pruned(FakeRunner):
        said = "ID\tRECLAIMABLE\tSIZE\tLAST ACCESSED\nTotal:\t0B\n"

        def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
            if argv[:3] == ["docker", "builder", "prune"]:
                self.calls.append(list(argv))
                return 0, self.said
            return super().run(argv, timeout)

    clock = Clock(NOW)
    runner = Pruned()
    host = helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)
    assert tmp_path / "shm" == helper.SHM and not str(helper.SBX_ROOT).startswith("/dev/shm")
    assert host.build_cache() == 2_152_000_000  # the estimate says 2.2 GB
    ok, why = host.clean_up()
    assert ok and why.startswith("freed about 0.0 GB: 0 old test folders")
    runner.said = "abc123\ttrue\t1.2GB\t3 days ago\nTotal:\t1.2GB\n"
    assert host.clean_up()[1].startswith("freed about 1.1 GB")  # 1.2e9 bytes, in GiB


def test_c_prune_reclaimed_reads_the_total_line() -> None:
    assert helper.prune_reclaimed("Total:\t1.727GB\n") == 1_727_000_000
    assert helper.prune_reclaimed("Total reclaimed space: 0B") == 0
    assert helper.prune_reclaimed("") == helper.prune_reclaimed("garbage") == 0
