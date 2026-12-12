"""Day 37 B (the lead; docs/SELF-HEALING.md "Day 37 B: the storage row names each full drive"): each drive over its
line is named with its own free space, both when both are; the films drive alone gets calm advice and no button, never
an offer to delete library content; a button says what it frees when the films drive is over its line too. The same
strings render at phone width in tests/d37_storage_row.cjs (browser gates: the desk's desktop only).
"""

from __future__ import annotations

import os
from typing import Any

from app import hosthealth
from app.storage import VolumeUsage

GB = 1024**3
ADVICE = "Remove films you’re done with, or add a drive."


def _vol(name: str, total_gb: float, free_gb: float, device: int | None = None) -> VolumeUsage:
    total, free = int(total_gb * GB), int(free_gb * GB)
    return VolumeUsage(name=name, path=f"/{name}", total_bytes=total, used_bytes=total - free, free_bytes=free,
                       device=device)


def _snap(free_gb: float, total_gb: float = 230, frees_gb: float = 2.3, device: int | None = None) -> dict[str, Any]:
    return {"containers": {}, "disk": {"free": int(free_gb * GB), "total": int(total_gb * GB), "build_cache": 0,
                                       "device": device},
            "cleanup": {"bytes": int(frees_gb * GB), "folders": 0, "images": 3, "build_cache": 0}}


def test_the_films_drive_alone_gets_calm_advice_and_no_button() -> None:
    """Production 12-09 (/downloads under 10 %, the system disk at 10.4 %): its own number, what a person can do."""
    volumes = [_vol("downloads", 1900, 94.8), _vol("data", 230, 24.0), _vol("config", 230, 24.0)]
    row = hosthealth._storage(_snap(24.0), volumes, 5 * GB)
    assert (row["state"], row["fix"]) == ("look", None)
    assert row["words"] == f"The downloads drive is getting full: 95 GB free. {ADVICE}"
    assert "frees" not in row


def test_the_films_drive_almost_full_alone() -> None:
    volumes = [_vol("downloads", 1900, 3.0), _vol("data", 230, 60.0)]
    row = hosthealth._storage(_snap(60.0), volumes, 5 * GB)
    assert (row["state"], row["fix"]) == ("broken", None)
    assert row["words"] == ("The downloads drive is almost full: 3.0 GB free. New downloads wait until space is freed. "
                            f"{ADVICE}")


def test_the_system_disk_alone_offers_clean_up_without_films_advice() -> None:
    volumes = [_vol("downloads", 1900, 900)]
    row = hosthealth._storage(_snap(20.0), volumes, 5 * GB)
    assert (row["state"], row["fix"], row["frees"]) == ("look", "clean-up", int(2.3 * GB))
    assert row["words"] == "The system disk is getting full (20 GB free)."


def test_both_are_named_each_with_its_own_number() -> None:
    volumes = [_vol("downloads", 1900, 3.0)]
    row = hosthealth._storage(_snap(20.0), volumes, 5 * GB)
    assert (row["state"], row["fix"]) == ("broken", "clean-up")
    assert row["words"] == ("The downloads drive is almost full (3.0 GB free), and the system disk is getting full "
                            "(20 GB free). New downloads wait until space is freed. Clean up frees space on the system "
                            f"disk only. {ADVICE}")


def test_both_at_the_same_level_read_as_one_sentence() -> None:
    volumes = [_vol("downloads", 1900, 94.8), _vol("data", 230, 20.0)]
    row = hosthealth._storage(_snap(20.0), volumes, 5 * GB)
    assert row["words"] == ("The downloads drive (95 GB free) and the disk with Clearstream’s database (20 GB free) are "
                            f"both getting full. Clean up frees space on the system disk only. {ADVICE}")


def test_both_without_the_helper_names_both_and_offers_nothing() -> None:
    volumes = [_vol("downloads", 1900, 3.0), _vol("data", 230, 2.5)]
    row = hosthealth._storage(None, volumes, 5 * GB)
    assert (row["state"], row["fix"]) == ("broken", None)
    assert row["words"] == ("The downloads drive (3.0 GB free) and the disk with Clearstream’s database (2.5 GB free) "
                            f"are both almost full. New downloads wait until space is freed. {ADVICE}")


def test_free_up_space_says_what_it_frees_too() -> None:
    """No helper dry run, build cache worth clearing: the row's button is "Free up space"."""
    volumes = [_vol("downloads", 1900, 94.8)]
    snap = {"containers": {}, "disk": {"free": 20 * GB, "total": 230 * GB, "build_cache": 4 * GB}}
    row = hosthealth._storage(snap, volumes, 5 * GB)
    assert row["fix"] == "prune-build-cache"
    assert "Free up space frees space on the system disk only." in row["words"]


def test_never_an_offer_to_delete_library_content() -> None:
    for volumes, snap in (([_vol("downloads", 1900, 94.8)], _snap(60.0)), ([_vol("downloads", 1900, 3.0)], _snap(20.0)),
                          ([_vol("downloads", 1900, 3.0), _vol("data", 230, 2.5)], None)):
        words = hosthealth._storage(snap, volumes, 5 * GB)["words"].lower()
        assert "delete" not in words and "erase" not in words and "we can remove" not in words


def test_cant_work_out_never_trails_a_films_drive_only_row() -> None:
    """#540 review nit: "Clean up can't work out what it would free" showed under a films-drive-only row."""
    snap = {"containers": {}, "disk": {"free": 60 * GB, "total": 230 * GB, "build_cache": 0}, "cleanup": None}
    films = hosthealth._storage(snap, [_vol("downloads", 1900, 94.8)], 5 * GB)
    assert "can’t work out" not in films["words"]
    snap["disk"]["free"] = 20 * GB
    system = hosthealth._storage(snap, [_vol("downloads", 1900, 900)], 5 * GB)
    assert system["words"].endswith("Clean up can’t work out what it would free right now.")
    snap["disk"]["free"] = 60 * GB
    ok = hosthealth._storage(snap, [_vol("downloads", 1900, 900)], 5 * GB)  # day 31 S2: the ok row still says so
    assert ok["state"] == "ok" and "can’t work out" in ok["words"]


# ------------------------------------------------------------------ #552 review (4627d06d): one disk, library drives
def _one_disk(free_gb: float) -> list[VolumeUsage]:
    """The usual OSS install: downloads, data and config on the one 230 GB disk Docker uses too."""
    return [_vol(name, 230, free_gb, device=2049) for name in ("downloads", "data", "config")]


def test_r2_one_disk_is_named_once_and_clean_up_is_offered_for_it() -> None:
    """Major 1. Fails before: "The downloads drive (20 GB free) and the disk with Clearstream's database (20 GB free) are
    both getting full. Clean up frees space on the system disk only." One disk named twice, and Clean up does free it."""
    row = hosthealth._storage(_snap(20.0, device=2049), _one_disk(20.0), 5 * GB)
    assert (row["state"], row["fix"]) == ("look", "clean-up")
    assert row["words"] == f"The downloads drive is getting full: 20 GB free. {ADVICE}"


def test_r2_one_disk_almost_full() -> None:
    row = hosthealth._storage(_snap(4.0, device=2049), _one_disk(4.0), 5 * GB)
    assert (row["state"], row["fix"]) == ("broken", "clean-up")
    assert row["words"] == ("The downloads drive is almost full: 4.0 GB free. New downloads wait until space is freed. "
                            f"{ADVICE}")


def test_r2_one_disk_without_the_helper_is_named_once() -> None:
    row = hosthealth._storage(None, _one_disk(20.0), 5 * GB)
    assert (row["state"], row["fix"]) == ("look", None)
    assert row["words"] == f"The downloads drive is getting full: 20 GB free. {ADVICE}"


def test_r3_docker_on_the_films_disk_by_its_device_never_says_system_disk_only() -> None:
    """Docker's disk (the helper's st_dev) is the films drive's disk: neither "the system disk" a second time nor
    "frees space on the system disk only"."""
    row = hosthealth._storage(_snap(20.3, total_gb=230.5, device=2049), [_vol("downloads", 230, 20.0, device=2049)],
                              5 * GB)
    assert (row["state"], row["fix"]) == ("look", "clean-up")
    assert row["words"] == f"The downloads drive is getting full: 20 GB free. {ADVICE}"


TWO_DISKS = ("The downloads drive (90 GB free) and the system disk (90 GB free) are both getting full. Clean up frees "
             f"space on the system disk only. {ADVICE}")


def test_r3_two_disks_of_one_size_are_two_disks() -> None:
    """#552 r3, the lead: a 1 TB system SSD and a 1 TB USB downloads drive, both tight. Fails before: the 1 % size rule
    made them one disk, so the row dropped "frees space on the system disk only" next to a Clean up button that
    can't free the downloads drive. Now they're told apart by device."""
    row = hosthealth._storage(_snap(90.0, total_gb=1000, device=2049), [_vol("downloads", 1000, 90.0, device=2081)],
                              5 * GB)
    assert (row["state"], row["fix"]) == ("look", "clean-up")
    assert row["words"] == TWO_DISKS


def test_r3_an_unknown_device_is_two_disks() -> None:
    """An older helper (no device) or a films drive without one: the safe side, two disks, even at one size."""
    for disk_dev, films_dev in ((None, 2049), (2049, None), (None, None)):
        row = hosthealth._storage(_snap(90.0, total_gb=1000, device=disk_dev),
                                  [_vol("downloads", 1000, 90.0, device=films_dev)], 5 * GB)
        assert row["words"] == TWO_DISKS, (disk_dev, films_dev)


def test_r3_a_device_that_is_not_a_number_is_unknown() -> None:
    snap = _snap(90.0, total_gb=1000)
    snap["disk"]["device"] = "2049"
    row = hosthealth._storage(snap, [_vol("downloads", 1000, 90.0, device=2049)], 5 * GB)
    assert row["words"] == TWO_DISKS


def test_r2_a_library_drive_is_a_films_drive() -> None:
    """Minor 1. Fails before: "A drive is getting full: 100 GB free." with a Clean up button that can't free it and no
    advice."""
    row = hosthealth._storage(_snap(20.0), [_vol("downloads", 1900, 900), _vol("media1", 1900, 100)], 5 * GB)
    assert row["fix"] == "clean-up"
    assert row["words"] == ("Films library drive 1 (100 GB free) and the system disk (20 GB free) are both getting "
                            f"full. Clean up frees space on the system disk only. {ADVICE}")
    alone = hosthealth._storage(_snap(120.0), [_vol("downloads", 1900, 900), _vol("media1", 1900, 100)], 5 * GB)
    assert (alone["fix"], alone["words"]) == (None, f"Films library drive 1 is getting full: 100 GB free. {ADVICE}")


def test_r2_two_films_drives_name_one_and_no_app_drive() -> None:
    row = hosthealth._storage(_snap(120.0), [_vol("downloads", 1900, 150), _vol("media1", 1900, 100)], 5 * GB)
    assert row["fix"] is None
    assert row["words"] == f"Films library drive 1 is getting full: 100 GB free. {ADVICE}"


def test_r2_cant_work_out_comes_before_the_films_advice() -> None:
    """Nit 1: "Clean up can't work out …" never after the films advice on a row without the button."""
    snap = {**_snap(20.0), "cleanup": None}
    row = hosthealth._storage(snap, [_vol("downloads", 1900, 100)], 5 * GB)
    assert row["fix"] is None
    assert row["words"].endswith(f"Clean up can’t work out what it would free right now. {ADVICE}")


def test_r3_the_helper_reports_dockers_disk_by_device(tmp_path: Any) -> None:
    """The helper's disk reading carries st_dev of the path it measured (/var/lib/docker, else /): the app matches it."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "deployment" / "host-helper" / "clearstream_helper.py"
    spec = importlib.util.spec_from_file_location("helper_r3_device", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)

    class Runner(helper.Runner):
        def __init__(self, docker: bool) -> None:
            self.docker, self.asked = docker, []

        def disk(self, path: str) -> tuple[int, int] | None:
            return (1, 2) if self.docker or path == "/" else None

        def device(self, path: str) -> int | None:
            self.asked.append(path)
            return {"/var/lib/docker": 2081, "/": 2049}[path]

    host = helper.Host.__new__(helper.Host)
    for docker, want in ((True, 2081), (False, 2049)):
        host.runner = Runner(docker)
        assert host.docker_device() == want
    assert helper.Runner().device(str(tmp_path)) == os.stat(tmp_path).st_dev
    assert helper.Runner().device(str(tmp_path / "missing")) is None


def test_r3_24_drives_of_one_size_name_the_full_one() -> None:
    """The lead (the owner's 200+ TB server behind a SAS HBA): 24 identical 20 TB drives, each its own device, one
    full. Fails before: one size, so Docker's 20 TB disk read as the films disk, and the row named "a" library drive.
    Now the full one is named by its number, and Clean up says it frees the system disk only."""
    drives = [_vol("downloads", 20_000, 9_000, device=2100)]
    drives += [_vol(f"media{i}", 20_000, 300.0 if i == 17 else 9_000, device=2100 + i) for i in range(1, 24)]
    row = hosthealth._storage(_snap(90.0, total_gb=20_000, device=2049), drives, 5 * GB)
    assert (row["state"], row["fix"]) == ("look", "clean-up")
    assert row["words"] == ("Films library drive 17 (300 GB free) and the system disk (90 GB free) are both getting "
                            f"full. Clean up frees space on the system disk only. {ADVICE}")
    calm = hosthealth._storage(_snap(9_000.0, total_gb=20_000, device=2049), drives, 5 * GB)
    assert (calm["fix"], calm["words"]) == (None, f"Films library drive 17 is getting full: 300 GB free. {ADVICE}")

