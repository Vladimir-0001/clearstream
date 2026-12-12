"""Day 37: two symptoms the desk read on production's Health page, 2026-12-09 ~19:00Z (docs/SELF-HEALING.md).

A. Clean up's dry run planned 64 ``before-*`` rollback tags dated 12-03 to 12-08. The lead's rule keeps every rollback
   tag from the last 7 days; a before-* tag points at the image a deploy replaced, built long before the tag, so the
   image's own age didn't keep it.
B. The storage row said "Getting full: 22 GB free": the system disk's free space (10.4 %, above its line), while the
   drive under its line was /downloads (1.9 TB, 94.8 GB free). Each test fails before this change."""

from __future__ import annotations

import calendar
import time
from typing import Any

from app import hosthealth
from app.storage import VolumeUsage
from tests.test_d30_host_helper import Clock, helper
from tests.test_d31_self_heal import DAY, _image, clock, disk  # noqa: F401 - the fixtures

GB = 1024**3
PROD_NOW = float(calendar.timegm(time.strptime("2026-12-09 19:00:00", "%Y-%m-%d %H:%M:%S")))


def _at(c: Clock, now: float) -> Clock:
    c.now = now
    return c


# ------------------------------------------------------------------------- A. rollback tags of the last 7 days
def test_a_rollback_tags_from_the_last_7_days_are_never_planned(disk: Any, clock: Clock) -> None:  # noqa: F811
    _, runner, host = disk
    _at(clock, PROD_NOW)
    days = ["20261203T101500Z", "20261204T032503Z", "20261205T120000Z", "20261206T000000Z", "20261207T235959Z",
            "20261208T032503Z", "20261208T060942Z"]
    runner.images = [  # each on an image built 20 days ago (the one the deploy replaced)
        *(_image(f"before-sha{i}-{d}", "0123456789abcdef"[i], 20, clock) for i, d in enumerate(days)),
        _image("clearstream-engine:before-39eae47030f7-20261208T060942Z", "e", 20, clock),
        _image("before-old-20261201T000000Z", "f", 20, clock),  # 8 days: past 7, and not one of the newest 3
    ]
    planned = [t for tags, _ in host._stale_images() for t in tags]
    assert planned == ["clearstream-nas:before-old-20261201T000000Z"]


def test_a_the_seven_days_count_from_the_time_in_the_tag(disk: Any, clock: Clock) -> None:  # noqa: F811
    _, runner, host = disk
    _at(clock, PROD_NOW)
    runner.images = [
        *(_image(f"before-new{n}-2026120{n}T120000Z", n, 30, clock) for n in "789"),  # the newest 3
        _image("before-in-20261202T190100Z", "a", 30, clock),  # 6 days 23:59 old: kept
        _image("before-out-20261202T185900Z", "b", 30, clock),  # 7 days 00:01 old: planned
        _image("rollback-20261205T0101", "c", 30, clock),  # rollback-*, a short time: kept
        _image("before-bad-20261340T000000Z", "d", 30, clock),  # not a real time: kept
    ]
    planned = {t for tags, _ in host._stale_images() for t in tags}
    assert planned == {"clearstream-nas:before-out-20261202T185900Z"}


def test_a_rollback_time_reads_utc() -> None:
    stamp = helper.ROLLBACK_STAMP.search("before-dcbc5ee4c424-20261208T032503Z")
    assert stamp is not None and helper._rollback_time(stamp) == PROD_NOW - DAY + (3 * 3600 + 25 * 60 + 3) - 19 * 3600


# ------------------------------------------------------------------------- B. the storage row names its drive
def _vol(name: str, total_gb: float, free_gb: float) -> VolumeUsage:
    total, free = int(total_gb * GB), int(free_gb * GB)
    return VolumeUsage(name=name, path=f"/{name}", total_bytes=total, used_bytes=total - free, free_bytes=free)


def test_b_production_the_row_names_the_downloads_drive_and_its_free_space() -> None:
    volumes = [_vol("downloads", 1900, 94.8), _vol("data", 230, 24.0), _vol("config", 230, 24.0)]  # 10.4 % free
    row = hosthealth._storage(None, volumes, 5 * GB)
    assert row["state"] == "look"
    assert row["words"] == "The downloads drive is getting full: 95 GB free. Remove films you’re done with, or add a drive."


def test_b_the_database_disk_when_it_is_the_one_over_its_line() -> None:
    volumes = [_vol("downloads", 1900, 900), _vol("data", 230, 20.0)]
    row = hosthealth._storage(None, volumes, 5 * GB)
    assert (row["state"], row["words"]) == ("look", "The disk with Clearstream’s database is getting full: 20 GB free.")


def test_b_almost_full_names_the_drive_too() -> None:
    volumes = [_vol("downloads", 1900, 3.0), _vol("data", 230, 2.5)]
    row = hosthealth._storage(None, volumes, 5 * GB)
    assert row["state"] == "broken"
    assert row["words"].startswith("The downloads drive (3.0 GB free) and the disk with Clearstream’s database (2.5 GB "
                                   "free) are both almost full.")
