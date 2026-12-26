#!/usr/bin/env python3
"""Clearstream's host helper and its first watchdog (day 30; docs/OPERATIONS.md "Health page: the host helper").

The app runs in a container and never gets the Docker socket or host root (docs/SECURITY.md "Day 30: the host
helper"). Settings → Health still needs two things only the host can do: measure the parts the container can't see
(the other containers, the Cloudflare tunnel, Tailscale, the Docker disk) and restart one of them when the
administrator presses "Fix it". This helper does both and nothing else:

- ``serve``: a unix socket (0600, in a 0700 folder the app mounts at /run/helper) that takes one JSON line,
  ``{"token": ..., "action": NAME}``, and answers one JSON line. ``NAME`` must be one of ``ACTIONS``; there are no
  arguments, no container names and no commands in a request, so nothing a request says reaches a command line.
  Restarts are capped here too (``Limits``), whatever the app asks.
- ``watchdog``: one check of every rule in rules.json, run every minute by clearstream-watchdog.timer. A rule is data:
  a named signal and when it is bad, for how many checks and seconds, its guards, one action from ``ACTIONS``, a
  cool-down, an hourly cap and its alert (docs/SELF-HEALING.md). Each action is logged, sent as a phone alert and
  shown on the Health page ("Fixed itself at 21:04: restarted outside access").
- ``status``: the same snapshot ``serve`` answers, printed (for the person installing it).

Python 3.10 standard library only: it runs on the host's own python3.
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import datetime
import errno
import fcntl
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

HOME = Path.home()
STATE_DIR = Path(os.environ.get("CLEARSTREAM_HELPER_STATE", HOME / ".local/state/clearstream/host-helper"))
SOCKET_PATH = Path(os.environ.get("CLEARSTREAM_HELPER_SOCKET",
                                  HOME / ".local/state/clearstream/helper-run/helper.sock"))
TOKEN_FILE = Path(os.environ.get("CLEARSTREAM_HELPER_TOKEN_FILE", HOME / ".config/clearstream/secrets/helper-token"))
NODE = os.environ.get("NODE", str(HOME / ".local/bin/node"))
NOTIFY = HOME / "<private checkout>"
QBIT_WATCHDOG_STATE = HOME / ".local/state/clearstream/qbit-watchdog"  # deployment/qbit-watchdog's last restart
# Day 39: the cold-boot self-heal's verdict (deployment/boot-heal, root-run, world-readable; gone after a reboot until
# its first run, 90 s in). Rule boot-heal-failed. CLEARSTREAM_HELPER_BOOT_HEAL, read at each check, moves it (tests:
# tests/conftest.py points it away from the host's real one).
BOOT_HEAL_STATE = Path("/run/clearstream-boot-heal/state.json")
BOOT_HEAL_STATES = ("fine", "healed", "failed")  # "skipped" says nothing about recovery

# The parts, by the names production uses (docs/OPERATIONS.md). Fixed here: a request can't name a container.
APP, ENGINE, QBIT, GLUETUN = "clearstream-app", "clearstream-engine", "clearstream-qbittorrent", "clearstream-gluetun"
BITMAGNET, BITMAGNET_DB, BETA = "bitmagnet", "bitmagnet-postgres", "clearstream-beta"
CONTAINERS = (APP, ENGINE, QBIT, GLUETUN, BITMAGNET, BITMAGNET_DB, BETA)
# THE list of what lives in Gluetun's network namespace (#528 review nit: one list): they restart after it, start
# only with it running and healthy, and no Fix it touches them unless the person opts in (VPN_STACK_FIXES below).
IN_VPN_NETNS = (QBIT, ENGINE, BITMAGNET)
TUNNEL_UNIT = "clearstream-cloudflare.service"
TUNNEL_METRICS = "http://127.0.0.1:49314/metrics"  # the unit's --metrics address (deployment/cloudflare)
# The first-MB probe's two doors (day 31; docs/SELF-HEALING.md "outside-access-slow"), set in the helper's unit, which
# the app can't change; unset: the probe and its rule do nothing.
PUBLIC_URL = os.environ.get("CLEARSTREAM_HELPER_PUBLIC_URL", "")
TAILNET_URL = os.environ.get("CLEARSTREAM_HELPER_TAILNET_URL", "")
PROBE_PATHS = ("/static/vendor/hls.light.min.js", "/static/fonts/InterVariable.woff2", "/static/app.js")  # ~1.2 MB
PROBE_BYTES = 1024 * 1024
PROBE_TIMEOUT = 15.0  # seconds: slower than this reads as no answer (None)
PROBE_EVERY = 300.0  # seconds between probes (each moves ~2 MB: one MB through each door)
PROBE_MIN_BYTES = 256 * 1024  # the static files together under a MB but at least this: timed and scaled to a MB
# #382 review S3: the slow-tunnel rule acts only when nobody else used the tunnel across its whole span, and the app's
# presence count is 0 (read-only from its database; unset in doors.env: the rule never acts)
QUIET_SPAN = 900.0  # seconds, the rule's span
QUIET_KEEP = 2400.0  # seconds of request-count samples kept
# One-minute timer with 10 s accuracy. Allow jitter, but never bridge a missed minute with two distant failures.
MIN_CHECK_GAP = 30.0
MAX_CHECK_GAP = 110.0
APP_DB = os.environ.get("CLEARSTREAM_HELPER_APP_DB", "")
# Disk tier 2 (day 31; docs/SELF-HEALING.md "Disk, tier 2"): what "Clean up" may remove, by fixed rules only. The plan
# is measured afresh at the press: the app's word is never trusted, and nothing outside these rules is ever touched.
SHM = Path("/dev/shm")  # noqa: S108 - the folder cleaned, never a temp file written
SBX_ROOT = SHM / f"clearstream-sbx-{os.getuid()}"  # the sandbox kit's data folders, one per sandbox name
# Day 37 (desk review of fbcebcbc, M2): never a glob. /dev/shm is listed once (its direct entries only) and each name
# must match one of these whole; the plan keeps each entry's exact path and its device and inode, and Clean up removes
# only that same entry, re-checked the moment before (Host._still_stale).
SHM_DIRS = (re.compile(r"clearstream-promises-[A-Za-z0-9._-]{1,80}"),  # gate evidence
            re.compile(r"cs-sheet-browser-[A-Za-z0-9._-]{1,80}"))  # test browsers left on the tmpfs
# Day 37 (the lead, after the g519a incident): a name only says where to look. Clean up removes a folder only when its
# creator marked it as its own: this file directly inside, a regular file of the same owner, never a link. Written by
# sandbox.sh up (a sandbox's data folder), promises.py (its default gate folder) and tests/sheet_browser.js (its
# browser profile). A folder from before the marker, or anyone else's look-alike, is never removed. Loose files (the
# teams' *pytest*.txt and *-node*.txt) can carry no marker, so Clean up no longer removes any file.
CLEAN_MARKER = ".clearstream-cleanable"
SBX_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")  # a sandbox's name (its data folder under SBX_ROOT)
STALE_DAYS = 2.0  # by the newest file inside: nothing touched in two days
IMAGE_REPOS = ("clearstream-nas", "clearstream-engine")
IMAGE_DAYS = 3.0  # an image tag younger than this is kept
RELEASE_DAYS = 14.0  # release-* tags (they double as the teams' test images) kept longer
KEEP_ROLLBACKS = 3  # the newest before-* tags per repository, always kept
# Day 37 (desk, production 12-09; the lead's rule): every rollback tag made in the last 7 days is kept, by the time in
# its name. A before-* tag points at the image a deploy replaced, often built long before, so the image's own age
# (IMAGE_DAYS) said nothing about it: the dry run planned 64 rollback tags from 12-03 to 12-08.
ROLLBACK_DAYS = 7.0
def clean_roots_refusal() -> str | None:
    """Why Clean up must not run now, or None. Day 37 (the g519a incident: a test that left SHM at its default emptied a
    live gate sandbox in the real /dev/shm). Fails closed: SHM must be an absolute, real directory (not a link, not /)
    and SBX_ROOT a direct child of it. Under pytest both must also sit inside a pytest temp folder (``pytest-of-``),
    so a test that forgets to redirect them is refused instead of cleaning the host."""
    roots = (SHM, SBX_ROOT)
    if not all(isinstance(r, Path) and r.is_absolute() and len(r.parts) > 1 for r in roots):
        return "its folders are not set"
    if SHM.is_symlink() or not SHM.is_dir() or SBX_ROOT.parent != SHM or SBX_ROOT.is_symlink():
        return "its folders are not where they should be"
    if under_test():
        for root in roots:
            if not any(part.startswith("pytest-of-") for part in Path(os.path.realpath(root)).parts):
                return f"a test left {root} outside its own folder"
    return None


def under_test() -> bool:
    """Day 37 (desk, #545 review Minor 2): pytest is running this, in a test, at collection or anywhere it is loaded
    (the helper itself never imports it)."""
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or "pytest" in sys.modules


def entry_in_clean_roots(path: Path) -> bool:
    """The entry sits directly in SHM or SBX_ROOT, and that folder's path is its real path: no link anywhere in it
    (#545 review Minor 1: a root swapped for a link after the plan resolved to itself, so the old check always held)."""
    return (path.name not in ("", ".", "..") and path.parent in (SHM, SBX_ROOT)
            and os.path.realpath(path.parent) == str(path.parent))


DIR_NOFOLLOW = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


MAX_DEPTH = 64  # folder levels Clean up walks or removes; a deeper folder is left alone (marker review m4)
MOUNTINFO = "/proc/self/mountinfo"  # this process's mount table (#547 review M1: a bind mount from the same filesystem)


def mount_points() -> list[str] | None:
    """Every mount point this process sees (/proc/self/mountinfo field 5, with its octal escapes such as \\040 for a
    space decoded). #547 review M1: a bind mount of a folder from the same filesystem has the same st_dev, so only the
    mount table shows it. None when the table can't be read: Clean up then removes no folder (as with the locks)."""
    try:
        text = Path(MOUNTINFO).read_text()
    except (OSError, UnicodeDecodeError):
        return None
    out = []
    for line in text.splitlines():
        fields = line.split(" ")
        if len(fields) > 4:
            out.append(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4]))
    return out


def mounted_inside(real: str, mounts: list[str]) -> bool:
    """A mount point at the folder ``real`` (a real path) or anywhere under it."""
    return any(m == real or m.startswith(real.rstrip("/") + "/") for m in mounts)


FDINFO = "/proc/self/fdinfo"  # each open file's mount id (the lead, #547 round 3)


def mnt_id(fd: int) -> int | None:
    """The id of the mount an open file or folder is on (``mnt_id:`` in /proc/self/fdinfo/<fd>), or None if it can't be
    read. The lead (#547 round 3): a bind mount from the same filesystem has the folder's st_dev but its own mount id,
    so the removal compares each folder it opens with the top folder's."""
    try:
        text = Path(FDINFO, str(fd)).read_text()
    except OSError:
        return None
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key == "mnt_id" and value.strip().isdigit():
            return int(value.strip())
    return None


def marker_text(st: os.stat_result) -> str:
    """What a creator writes in CLEAN_MARKER: its folder's own device and inode, "<st_dev>:<st_ino>" in decimal (marker
    review m2, the lead: a copied marker, cp -a or rsync -a, names the folder it came from, so it doesn't count)."""
    return f"{st.st_dev}:{st.st_ino}"


def marker_ok(st: os.stat_result, folder_fd: int) -> bool:
    """Day 37: the open folder ``folder_fd`` (``st``, its fstat) holds CLEAN_MARKER as its creator left it: a regular
    file (never a link; never opened past one, and a FIFO never blocks) of the folder's owner, this user, with one name
    only (m2: a hard-linked copy, cp -al, has two), on the folder's device, naming this very folder."""
    try:
        fd = os.open(CLEAN_MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd)
    except OSError:
        return False
    try:
        mark = os.fstat(fd)
        if not (stat.S_ISREG(mark.st_mode) and mark.st_uid == st.st_uid == os.getuid() and mark.st_nlink == 1
                and mark.st_dev == st.st_dev):
            return False
        return os.read(fd, 64).decode("ascii", "replace").strip() == marker_text(st)
    except OSError:
        return False
    finally:
        os.close(fd)


def remove_folder_at(parent_fd: int, name: str, expect: tuple[int, int] | None = None) -> None:
    """Removes the folder ``name`` in the open folder ``parent_fd`` and everything in it, by open folders only: a link
    at any level is unlinked itself, never followed (#545 review Minor 1; shutil.rmtree's dir_fd needs Python 3.11 and
    the host runs 3.10). Day 37 (the desk's marker review):
    - ``expect``, the planned (device, inode): the folder as opened must be that very folder, still marked, read
      through the open folder itself (m1: a folder swapped in after the last check was removed);
    - never across a mount: an entry or folder on another device stops it (M1: a bind or FUSE mount inside); so does
      a folder it opens on another mount than the top folder (``mnt_id``), and any entry that is a mount point in
      the mount table read at the start (#547 round 3, the lead: a bind mount from the same filesystem, made even
      after the plan; an unreadable mount id or table removes nothing);
    - iterative, at most MAX_DEPTH levels (m4: a very deep tree raised RecursionError).
    The marker itself goes last, just before the folder (#547 review nit 2: a removal that stops part-way still
    reads as Clean up's own, never as "not marked").
    Raises OSError and stops at the first refusal or error; what was removed before it stays removed."""
    top = os.open(name, DIR_NOFOLLOW, dir_fd=parent_fd)
    stack: list[tuple[int, list[os.DirEntry[str]], str, str]] = []
    try:
        st = os.fstat(top)
        if expect is not None:
            if (st.st_dev, st.st_ino) != expect:
                raise OSError(errno.ESTALE, "not the folder Clean up checked", name)
            if not marker_ok(st, top):
                raise OSError(errno.EPERM, "not marked", name)
        dev, mount, mounts = st.st_dev, mnt_id(top), mount_points()
        try:
            where = os.readlink(f"/proc/self/fd/{top}")  # the open folder's own path, as the mount table names it
        except OSError:
            where = None
        if mount is None or mounts is None or where is None:
            raise OSError(errno.EPERM, "the mount table or mount id can't be read", name)
        points = set(mounts)
        if mounted_inside(where, mounts):
            raise OSError(errno.EXDEV, "a mount point in it", name)
        with os.scandir(top) as found:
            # popped from the end: the marker first in the list is the last entry to go
            stack.append((top, sorted(found, key=lambda e: e.name != CLEAN_MARKER), name, where))
        top = -1
        while stack:
            fd, entries, here, here_path = stack[-1]
            if not entries:
                stack.pop()
                os.close(fd)
                os.rmdir(here, dir_fd=stack[-1][0] if stack else parent_fd)
                continue
            entry = entries.pop()
            entry_path = os.path.join(here_path, entry.name)
            if entry.stat(follow_symlinks=False).st_dev != dev or entry_path in points:
                raise OSError(errno.EXDEV, "on another device (a mount)", entry.name)
            if not entry.is_dir(follow_symlinks=False):
                os.unlink(entry.name, dir_fd=fd)
                continue
            if len(stack) >= MAX_DEPTH:
                raise OSError(errno.ELOOP, "too deep", entry.name)
            child = os.open(entry.name, DIR_NOFOLLOW, dir_fd=fd)
            try:
                if os.fstat(child).st_dev != dev or mnt_id(child) != mount:
                    raise OSError(errno.EXDEV, "on another device (a mount)", entry.name)
                with os.scandir(child) as found:
                    stack.append((child, list(found), entry.name, entry_path))
            except BaseException:
                os.close(child)
                raise
    finally:
        if top >= 0:
            os.close(top)
        for fd, *_ in stack:
            os.close(fd)


KEEP_IMAGES = HOME / ".config/clearstream/host-helper/keep-images.txt"  # repo:tag lines kept (install.sh seeds)
KEEP_DIR = HOME / ".local/state/clearstream/keep-images.d"  # the desk's *.txt: open PRs' gate images (#382 review B1)
# Always kept, whatever the keep files say or whether they can be read (#382 re-review SF1): the merge desk's
# standing keeps and the teams' pytest image.
KEEP_FLOOR = frozenset({"release-6d244b6", "release-6d244b6-l", "pdl-688d265-643902c8"})
ROLLBACK_STAMP = re.compile(r"(\d{8})T(\d{4,6})Z?$")  # the time at the end of a before-*/rollback-* tag
CLEANUP_TTL = 600.0  # the dry run's figure is reused this long (Health asks every 30 s)
CLEANUP_STALE = 3 * CLEANUP_TTL  # a status serves an older figure than this as "measuring" (#547 review Minor 2)
LOCKS_FILE = "/proc/locks"  # the kernel's list of held file locks (day 37: a locked folder is never removed)
WALK_LIMIT = 20000  # entries looked at per folder; a bigger folder counts as fresh (left alone)

# Limits on what the socket may do, whatever the app asks (a compromised app included: SECURITY.md "Day 30").
ACTION_COOLDOWN = 120.0  # seconds before the same restart is taken again
RESTARTS_PER_HOUR = 6  # every fix the socket takes, together: restarts, prunes and clean-ups (day 37: all of them)
# The watchdog's own rule (docs/OPERATIONS.md "The first watchdog: outside access").
# The watchdog's rules are data (rules.json beside this file; docs/SELF-HEALING.md): each names a signal, when it is
# bad, how long, the guards, one action from ACTIONS, a cool-down, an hourly cap and its alert. The engine is below.
RULES_FILE = Path(os.environ.get("CLEARSTREAM_HELPER_RULES", Path(__file__).resolve().with_name("rules.json")))
TUNNEL_SETTLE = 180.0  # the guard "tunnel_settled": a tunnel up for less than this is still connecting
# Day 37: the VPN's tunnel changes (SELF-HEALING.md "Still open" 2). Gluetun recreates tun0 on every reconnect, so a
# new tun0 ifindex within one Gluetun start is a new tunnel (a new start is not: #531 review 3). Read from the host's
# /proc (Gluetun's PID from `docker inspect`, then its network namespace's /proc/PID/net/igmp), never `docker exec`
# into Gluetun (#528 m1).
PROC = Path("/proc")
VPN_TUNNEL_KEEP = 86400.0  # seconds of tunnel changes kept in vpn-tunnel.json
VPN_STORM_SPAN = 3600.0  # the signal vpn_tunnel_changes_1h counts changes in this span
# Gluetun's VPN_INTERFACE (its default, tun0, for OpenVPN and WireGuard alike). An install that renames it sets the same
# name here in helper.env, or the VPN connection row reads "down" and hides (#531 review nit). Never read from
# Gluetun's own environment: that holds the VPN's keys.
# A name Linux allows (15 characters at most) or tun0, with a journal line: a typo isn't silent (desk nit). Set below.
EVENTS_KEPT = 200
SNAPSHOT_TTL = 5.0  # seconds a snapshot is reused (the Health page asks every 30 s per open tab)
RECHECK_REUSE = 60.0  # "Check again" measures afresh at most this often (desk review S4)
DISK_TTL = 600.0  # `docker system df` walks the build cache: at most every 10 minutes, kept in disk.json
LOCK_WAIT = 2.0  # seconds a press waits for the state lock before "busy" (the app waits 5 s in all)
MAX_CLIENTS = 8  # socket connections answered at once; more are closed at once (desk review nit)
REQUEST_DEADLINE = 3.0  # seconds a client has to send its whole request
# Desk review B1, lead decision 2026-12-04: the VPN stack's restarts are a person's Fix it on a broken row only. The
# helper checks "broken" itself (Host.downloads_broken / vpn_broken), whatever the app says, and no rule may name them.
NEEDS_BROKEN = {"restart-downloads": "downloads_broken", "restart-vpn": "vpn_broken"}
# Day 37 (desk review of fbcebcbc, M1): the VPN stack's Fix it buttons are OFF unless the helper's unit sets
# CLEARSTREAM_HELPER_VPN_FIXES=1 (helper.env, written by install.sh on a yes). Production never sets it: its rule is
# that nothing but the qBittorrent watchdog or the owner touches Gluetun and what lives in its network. Off, the
# helper answers "not_configured" before any reading or cap, and its snapshot lists them in "fixes_off" so the
# Health page offers no button and says what to do instead.
VPN_FIXES_ENV = "CLEARSTREAM_HELPER_VPN_FIXES"


def vpn_fixes_on() -> bool:
    return os.environ.get(VPN_FIXES_ENV, "").strip() == "1"


def fixes_off() -> list[str]:
    return [] if vpn_fixes_on() else list(VPN_OPT_IN)


BROKEN_STATES = ("exited", "dead", "restarting", "paused")  # a container read as one of these is broken
PRESS_INSPECT_WAIT = 4.0  # seconds a press's own docker inspect may take (inside the app's 5 s wait, re-review nit)
QBIT_CHECKS_NEEDED = 3  # the qBittorrent watchdog's own threshold (deployment/qbit-watchdog CHECKS_NEEDED)
QBIT_FRESH = 120.0  # its timer runs every minute: a `bad` file older than two runs is not trusted (re-review S-B)
# Day 37 (b; docs/SELF-HEALING.md "qBittorrent's watchdog in the helper", the lead's approval): where the VPN fixes are
# on, the helper's watchdog runs deployment/qbit-watchdog's rules itself, with its own caps, log and alerts. Signals:
# qBittorrent's network as the app reads it (qbit-network.json beside its database: the helper never holds
# qBittorrent's password), the VPN's tunnel changes (Host.vpn_tunnel), and qBittorrent left in the network of a Gluetun
# that has since restarted. Guard: the container's own egress (only possible through the VPN). One runner: the helper
# marks ``helper-owns`` in the timer's folder each run; that timer, seeing it fresh, marks ``deferred`` and exits; the
# helper acts only while the timer is off or ``deferred`` is fresh. Production (no VPN fixes) marks nothing.
QBIT_ACTION = "restart-stuck-downloads"
QBIT_NETWORK_FILE = "qbit-network.json"  # app/healthnotes.py writes it once a minute
QBIT_NETWORK_FRESH = 150.0  # seconds: an older file is not trusted (the app writes every 60 s)
QBIT_TIMER = "clearstream-qbit-watchdog.timer"
QBIT_HANDSHAKE_FRESH = 180.0  # seconds a ``helper-owns`` or ``deferred`` mark counts (each is touched every minute)
EGRESS_URL = "https://1.1.1.1/cdn-cgi/trace"  # deployment/qbit-watchdog's EGRESS_URL
# The read-only actions: answered at once, no cap. job-status (re-review S-D): a connector action's outcome by its id.
MEASURING = ("status", "recheck", "job-status")
JOBS_KEPT = 20
WATCHDOG_ACTIONS = ("restart-outside-access", "prune-build-cache", "alert",  # the only actions a rule may name
                    "start-exited-container", QBIT_ACTION)
# Day 31 (docs/SELF-HEALING.md "start-exited-container, its limits"; lead decision 2026-12-04, an allowlist change in
# SECURITY.md): a container the Docker
# daemon couldn't start because a bind source was missing (a media drive late at boot, with `create_host_path: false`)
# stays Exited: Docker's restart policy only applies after a successful start. The watchdog's own action, never the
# socket's (not in ACTIONS): it only *starts* something stopped whose cause is gone, and checks that itself at the
# moment it acts (Host.start_exited). Only the app and qBittorrent, one container per rule (the rule's ``container``,
# review S1); qBittorrent only while Gluetun runs healthy (it lives in Gluetun's network namespace). Gluetun and
# Bitmagnet are never started or restarted here: they stay a person's Fix it on a broken row (desk review B1).
WATCHDOG_STARTS = {"start-exited-container": ("started what a late drive had kept from starting", True, False),
                   # day 37 (b): the watchdog's own, never the socket's; only with the VPN fixes on (Host.restart)
                   QBIT_ACTION: ("restarted downloads", True, False)}
# Day 37 (desk review of fbcebcbc, minor 4): the engine too. Production's engine binds the media drive's downloads
# folder (a long-syntax bind, which Docker never creates) and lives in Gluetun's network namespace
# (`docker inspect clearstream-engine`, read-only, 2026-12-09), so a late drive or a reboot that starts it before
# Gluetun leaves it Exited exactly as qBittorrent; without it Get & play loses its fast starts until someone notices.
# The same conditions as qBittorrent: only `docker start`, only once its cause is gone, Gluetun running healthy.
STARTABLE = (APP, QBIT, ENGINE)
# The soak's reboot-order (lead decision 2026-12-04): qBittorrent started before Gluetun fails with this and stays
# Exited; once Gluetun runs healthy, starting it is all it needs (qBittorrent only, the same caps).
# Docker 29 (production's 29.0.4; the Jetson soak's 29.6.2) says "cannot join network namespace of a non running
# container"; older daemons said "cannot join network of a non running container" (review N5): both are matched.
NETNS_ERROR = re.compile(r"cannot join network (?:namespace )?of a non running container", re.IGNORECASE)
MOUNT_ERROR = re.compile(r"(?:bind source path does not exist|error while creating mount source path)"
                         r"[:\s']*(/[^\s']+)?")
MAX_REQUEST = 1024  # bytes: a request is one short JSON line

# action name -> (what the Health page and the log call it, restarts something, interrupts someone watching)
ACTIONS: dict[str, tuple[str, bool, bool]] = {
    "status": ("checked the parts", False, False),
    "recheck": ("checked every part again", False, False),
    "job-status": ("checked a connector action", False, False),  # params {"job": its id}
    "restart-app": ("restarted Static", True, True),
    "restart-engine": ("restarted the engine that starts films fast", True, True),
    "restart-downloads": ("restarted downloads", True, True),
    "restart-vpn": ("restarted the VPN and downloads", True, True),
    "restart-outside-access": ("restarted outside access", True, True),
    "prune-build-cache": ("cleared old build files", False, False),
    "clean-up": ("cleaned up old test files and images", False, False),  # day 31: disk tier 2, a person's press only
}
# The container each restart action restarts (Host.restart runs exactly these).
ACTION_TARGET = {"restart-app": APP, "restart-engine": ENGINE, "restart-downloads": QBIT, "restart-vpn": GLUETUN}
# #528 review M-A: EVERY action restarting Gluetun or a container in its network (IN_VPN_NETNS), the engine
# included, is behind the switch: derived, so a new one can't be left out.
VPN_STACK_FIXES = tuple(a for a, c in ACTION_TARGET.items() if c == GLUETUN or c in IN_VPN_NETNS)
# #528 review m1 (lead decision): Switch (apply-vpn) recreates gluetun and qBittorrent, so it needs the same opt-in
# (connector_actions.py refuses it too, and reads gluetun's key only with it on).
VPN_OPT_IN = (*VPN_STACK_FIXES, "apply-vpn")
# Parameters (day 30, the shape the Connectors team's actions will use; SECURITY.md "Day 30: the host helper"): an
# action takes parameters only if PARAMS declares them, each checked by one of the validators below. A request's
# "params" must name exactly the declared ones, and Host.restart gets only the validated values (a Path, a choice, a
# name), never the request's raw words. No action takes any yet. Planned names (the lead fixes them):
# connector.cloudflared.enable {"token_file": secret_file()} / .disable; connector.tailscale.enable / .disable;
# vpn.apply {"config_file": secret_file()} / vpn.test.
SECRETS_DIR = HOME / ".config/clearstream/secrets"
SECRET_MAX = 64 * 1024


class BadParam(ValueError):
    """A parameter that isn't declared, is missing, or fails its validator: the request is refused, nothing runs."""


def secret_file(root: Path = SECRETS_DIR) -> Callable[[Any], Path]:
    """A secret passed by path, never inline: a regular file directly in ``root`` (no subfolder, no symlink, no ..),
    owned by this user, readable by it alone (0600 or stricter), at most 64 KB. The helper never reads or logs it; the
    action hands the path to its tool (e.g. cloudflared's --token-file)."""
    def check(value: Any) -> Path:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", Path(value).name) \
                or Path(value).name.startswith("."):
            raise BadParam("not a secret file name")
        path = Path(value)
        if path.parent != root or path.name in (".", ".."):
            raise BadParam("a secret file must be directly in the secrets folder")
        try:
            st = os.lstat(path)
        except OSError:
            raise BadParam("no such secret file") from None
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > SECRET_MAX:
            raise BadParam("a secret file must be a regular 0600 file of this user, at most 64 KB")
        return path
    return check


def choice(*allowed: str) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if value not in allowed:
            raise BadParam("not one of the allowed values")
        return str(value)
    return check


def name(pattern: str = r"[a-z0-9][a-z0-9-]{0,31}") -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise BadParam("not a valid name")
        return value
    return check


PARAMS: dict[str, dict[str, Callable[[Any], Any]]] = {
    "job-status": {"job": name(r"[0-9a-f]{12}")},  # re-review S-D: a connector action's job id, as "accepted" gave it
}


def check_params(action: str, params: Any) -> dict[str, Any]:
    """The validated parameters of ``action``: exactly the declared ones, each through its validator."""
    declared = PARAMS.get(action, {})
    if not isinstance(params, dict):
        raise BadParam("params must be an object")
    if set(params) != set(declared):
        raise BadParam("params must name exactly the action's declared parameters")
    return {key: declared[key](value) for key, value in params.items()}


# Connector actions (day 31, the Connectors team's deployment/host-helper/connector_actions.py; SECURITY.md "Day 30:
# the host helper", "Connector actions"): ACTIONS in this shape plus run(action, runner) -> (ok, words), each a fixed
# argv with no arguments. Merged by load_connector_actions() when that file is beside this one. They act only when the
# helper's unit sets CLEARSTREAM_COMPOSE_FILE (production's doesn't: "not set up here"), run in the foreground (connect
# answers the node's DNS name), never restart the app, and no watchdog rule may name them.
COMPOSE_FILE_ENV = "CLEARSTREAM_COMPOSE_FILE"
NOT_CONFIGURED = "not_configured"  # the error code of a connector action gated off (the Connectors page's contract)
CONNECTOR: dict[str, Callable[[str, Any], Any]] = {}
CONNECTOR_NAME = re.compile(r"(connect|disconnect)-[a-z]{2,20}|(test|apply)-vpn")
# Their READS (read(action, runner) -> dict): read-only snapshots, answered at once like "status": the token and the
# peer check, but no cap, no lock and no event; a crash answers "failed". Never in ACTIONS, so never a rule's action.
CONNECTOR_READ: dict[str, Callable[[str, Any], Any]] = {}
CONNECTOR_READ_NAME = re.compile(r"[a-z]{2,20}-status")


def load_connector_actions(path: Path | None = None) -> list[str]:
    """Merges connector_actions.py's actions; returns their names. A name that isn't a connector name, or that a core
    action already has, is refused (logged), so the file can never redefine restart-app or status."""
    path = path or Path(__file__).resolve().with_name("connector_actions.py")
    if not path.exists():
        return []
    import importlib.util

    spec = importlib.util.spec_from_file_location("connector_actions", path)
    if spec is None or spec.loader is None:
        return []
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    added = []
    for name, entry in dict(getattr(module, "ACTIONS", {})).items():
        if not isinstance(name, str) or not CONNECTOR_NAME.fullmatch(name) \
                or (name in ACTIONS and name not in CONNECTOR) \
                or not (isinstance(entry, tuple) and len(entry) == 3 and isinstance(entry[0], str)):
            log(f"connector action refused: {str(name)[:40]!r}")
            continue
        ACTIONS[name] = (entry[0], bool(entry[1]), bool(entry[2]))
        CONNECTOR[name] = module.run
        added.append(name)
    for name in dict(getattr(module, "READS", {})):
        if not isinstance(name, str) or not CONNECTOR_READ_NAME.fullmatch(name) or name in ACTIONS \
                or not callable(getattr(module, "read", None)):
            log(f"connector read refused: {str(name)[:40]!r}")
            continue
        CONNECTOR_READ[name] = module.read
        added.append(name)
    return added


def connector_ready() -> bool:
    return bool(os.environ.get(COMPOSE_FILE_ENV, "").strip())


# The watchdog's own, never the socket's: a rule that only tells the owner (runs nothing).
WATCH_ONLY = {"alert": ("sent the owner an alert", False, False)}
UNITS = (TUNNEL_UNIT, "clearstream-beta-nightly.service")  # the units a rule may read the state of


# #547 review nit 1: `clean-up-plan`'s stdout is its JSON only, so its log lines (an import-time one included) go to
# stderr. Every other command logs to stdout, the unit's journal.
_PLAN_RUN = __name__ == "__main__" and sys.argv[1:2] == ["clean-up-plan"]


def log(message: str) -> None:
    print(f"clearstream-helper: {message}", flush=True, file=sys.stderr if _PLAN_RUN else sys.stdout)


def vpn_interface(raw: str | None) -> str:
    """CLEARSTREAM_HELPER_VPN_INTERFACE, checked: a bad name is logged and tun0 used instead."""
    name = (raw or "").strip()
    if not name:
        return "tun0"
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", name):
        return name
    log(f"CLEARSTREAM_HELPER_VPN_INTERFACE {name[:40]!r} isn't an interface name; reading tun0")
    return "tun0"


VPN_INTERFACE = vpn_interface(os.environ.get("CLEARSTREAM_HELPER_VPN_INTERFACE"))


class Runner:
    """Runs a fixed argument list (never a shell) with a timeout; returns (exit code, output)."""

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        try:
            # S603: a fixed list from this file (Host.restart's or a measurement's), never a request's words
            done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 125, f"{type(exc).__name__}"
        return done.returncode, (done.stdout or "") + (done.stderr or "")

    def get(self, url: str, timeout: float = 2.0) -> str | None:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as answer:  # noqa: S310 - a fixed loopback URL
                return answer.read(1_000_000).decode("utf-8", "replace")
        except (OSError, ValueError):
            return None

    def reachable(self, host: str, port: int, timeout: float = 3.0) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    def disk(self, path: str) -> tuple[int, int] | None:
        try:
            st = os.statvfs(path)
        except OSError:
            return None
        return st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize

    def device(self, path: str) -> int | None:
        """The disk a path is on (st_dev), so the app can tell Docker's disk from its films drive (#552 r3)."""
        try:
            return os.stat(path).st_dev
        except OSError:
            return None

    def first_mb(self, base: str) -> float | None:  # the module's first_mb, here so tests fake it
        return first_mb(base)

    def notify(self, title: str, text: str) -> None:
        if NOTIFY.exists():
            self.run([NODE, str(NOTIFY), "--title", title, text], timeout=30)


def _read_at(folder: int, name: str) -> str:
    """A small text file under an open directory handle (the tunnel signal's /proc/PID reads)."""
    handle = os.open(name, os.O_RDONLY, dir_fd=folder)
    with os.fdopen(handle, encoding="utf-8", errors="replace") as file:
        return file.read(1 << 20)


class Store:
    """The helper's small files under STATE_DIR: limits.json, watchdog.json, events.jsonl. One flock serialises the
    socket's actions and the watchdog's, so the two never restart something at the same moment."""

    def __init__(self, root: Path = STATE_DIR) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def lock(self, wait: float | None = None, create: bool = True) -> Any:
        """The state lock. ``wait`` (the socket's): give up after that many seconds with ``Busy``, so a press never
        queues behind the watchdog's action while the app has already stopped waiting (desk review S2).
        ``create=False`` (the dry run): FileNotFoundError rather than make the lock file."""
        handle = open(self.root / "lock", "a" if create else "r")  # noqa: SIM115 - closed by the caller's ``with``
        if wait is None:
            fcntl.flock(handle, fcntl.LOCK_EX)
            return handle
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return handle
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    handle.close()
                    raise Busy from None
                time.sleep(0.1)

    def read(self, name: str) -> dict[str, Any]:
        try:
            data = json.loads((self.root / name).read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def budget(self, name: str) -> dict[str, Any]:
        """An absent file starts empty. Never overwrite unreadable limits as if no action had run."""
        try:
            data = json.loads((self.root / name).read_text())
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict):
            raise ValueError(f"invalid {name}")
        if name == "limits.json":
            day = data.get("watchdog_day", {})
            if not isinstance(day, dict) or any(not isinstance(times, list) for times in day.values()):
                raise ValueError("invalid watchdog_day")
        return data

    def _replace(self, name: str, text: str) -> None:
        # Only unlink the file we created. Repeated ENOSPC failures must not consume the remaining inodes.
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=f".{name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(text)
            os.replace(tmp, self.root / name)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def write(self, name: str, data: dict[str, Any]) -> None:
        self._replace(name, json.dumps(data))

    def events(self) -> list[dict[str, Any]]:
        try:
            lines = (self.root / "events.jsonl").read_text().splitlines()
        except OSError:
            return []
        out = []
        for line in lines[-EVENTS_KEPT:]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def add_event(self, event: dict[str, Any]) -> None:
        kept = self.events()[-(EVENTS_KEPT - 1):] + [event]
        self._replace("events.jsonl", "".join(json.dumps(e) + "\n" for e in kept))


class Busy(Exception):
    """Another action (often the watchdog's) holds the state lock."""


class CantTell(Exception):
    """A reading the helper couldn't take (Docker didn't answer, a stale file): it runs nothing on a guess."""


def event(by: str, action: str, ok: bool, why: str, now: float) -> dict[str, Any]:
    """One line of the log the Health page shows. ``id`` lets the app copy it into the activity log once (unique: two
    actions in one second no longer share one, desk review nit)."""
    return {"id": f"{int(now)}-{action}-{secrets.token_hex(3)}", "at": now, "by": by, "action": action, "ok": ok,
            "words": {**ACTIONS, **WATCH_ONLY, **WATCHDOG_STARTS}.get(action, (action,))[0], "why": why}


class Limits:
    """The socket's caps: one of each non-measuring action per ACTION_COOLDOWN (connectors too), RESTARTS_PER_HOUR
    pressed actions an hour (day 37: every non-measuring action counts, prune and clean-up included). Re-review S-C:
    the watchdog keeps its own caps (each rule's ``per_hour`` and ``cooldown``), so presses can never use up its
    slots; its actions still note ``last`` here, so a press right after one waits the cool-down."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def refusal(self, action: str, now: float) -> str | None:
        if action in MEASURING or action in WATCH_ONLY:
            return None
        data = self.store.budget("limits.json")
        last = float(data.get("last", {}).get(action, 0))
        if now - last < ACTION_COOLDOWN:
            return f"done {int(now - last)} s ago; try again in {int(ACTION_COOLDOWN - (now - last)) + 1} s"
        recent = [t for t in data.get("restarts", []) if now - float(t) < 3600]
        if len(recent) >= RESTARTS_PER_HOUR:  # day 37: every action, not only restarts (a prune or a clean-up too)
            return f"{RESTARTS_PER_HOUR} fixes in the last hour already; try again in an hour"
        return None

    def note(self, action: str, now: float, counted: bool = True) -> None:
        data = self.store.budget("limits.json")
        data.setdefault("last", {})[action] = now
        if counted and action not in MEASURING and action not in WATCH_ONLY:
            data["restarts"] = [t for t in data.get("restarts", []) if now - float(t) < 3600] + [now]
        self.store.write("limits.json", data)


_SIZE = re.compile(r"([\d.]+)\s*([kKMGT]?B)")
_UNITS = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}


def size_bytes(text: str) -> int:
    """``docker system df``'s "2.152GB" or "3.215GB (63%)" as bytes (0 when it isn't a size)."""
    found = _SIZE.search(text or "")
    return int(float(found.group(1)) * _UNITS.get(found.group(2), 1)) if found else 0


def prune_reclaimed(out: str) -> int:
    """`docker builder prune`'s last line, "Total:\t1.2GB", as bytes: what the prune freed (0 when it says nothing)."""
    totals = [line for line in (out or "").splitlines() if line.strip().lower().startswith("total")]
    return size_bytes(totals[-1].split(":", 1)[-1]) if totals else 0


CACHE_PRUNE_AGE = 48 * 3600.0  # the prune's --filter until=48h (Host.restart "prune-build-cache")


def _cache_used(text: Any) -> float | None:
    """`docker system df -v`'s "2026-09-09 20:58:25.847740873 +0000 UTC" as a Unix time; None when unreadable."""
    try:
        base, zone = str(text).split(".")[0], str(text).split(" ")[2]
        return datetime.datetime.strptime(f"{base} {zone}", "%Y-%m-%d %H:%M:%S %z").timestamp()
    except (IndexError, ValueError):
        return None


def prunable_cache(out: str, now: float) -> int:
    """Day 37 (desk, production 12-09): the bytes the prune can free, from ``docker system df -v``'s build cache
    records. Docker's "Reclaimable" (1.727 GB) counts every record no image shares, but the prune freed 0 B: each
    record older than 48 h had a newer child, and BuildKit removes a record only once its children are gone. So a
    record counts only when it is unshared, not in use, last used 48 h or more ago (an unreadable time: not), and
    every record built on it counts too. Anything unreadable counts nothing."""
    try:
        records = json.loads(out or "[]")
    except ValueError:
        return 0
    if not isinstance(records, list):
        return 0
    rows = {str(r.get("ID")): r for r in records if isinstance(r, dict) and r.get("ID")}
    children: dict[str, list[str]] = {}
    for rid, r in rows.items():
        for parent in str(r.get("Parent") or "").split(","):
            if parent.strip():
                children.setdefault(parent.strip(), []).append(rid)

    def old_enough(r: dict[str, Any]) -> bool:
        used = _cache_used(r.get("LastUsedAt") or r.get("CreatedAt"))
        return used is not None and now - used >= CACHE_PRUNE_AGE

    goes = {rid for rid, r in rows.items() if str(r.get("Shared")).lower() == "false"
            and str(r.get("InUse")).lower() == "false" and old_enough(r)}
    changed = True
    while changed:  # a record stays only while every record built on it goes too (no recursion: chains run long)
        stays = {rid for rid in goes if any(c not in goes for c in children.get(rid, []))}
        goes -= stays
        changed = bool(stays)
    return sum(size_bytes(str(rows[rid].get("Size") or "")) for rid in goes)


def parse_started(text: str) -> float | None:
    """Docker's StartedAt ("2026-12-02T11:41:45.084431074Z") as a Unix time; None for the zero time."""
    try:
        base = text.strip().rstrip("Z").split(".")[0]
        at = calendar.timegm(time.strptime(base, "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None
    return at if at > 0 else None


def tunnel_connections(metrics: str | None) -> int | None:
    """cloudflared's ``cloudflared_tunnel_ha_connections`` (registered connections to Cloudflare's edge); None when
    its metrics didn't answer."""
    if metrics is None:
        return None
    found = re.search(r"^cloudflared_tunnel_ha_connections\s+([\d.e+]+)\s*$", metrics, re.M)
    return int(float(found.group(1))) if found else 0


def tunnel_total_requests(metrics: str | None) -> int | None:
    """Every request the tunnel has carried since cloudflared started (``cloudflared_tunnel_total_requests``)."""
    if metrics is None:
        return None
    found = re.search(r"^cloudflared_tunnel_total_requests\s+([\d.e+]+)\s*$", metrics, re.M)
    return int(float(found.group(1))) if found else None


def tunnel_requests(metrics: str | None) -> int | None:
    """Requests going through the tunnel right now (``cloudflared_tunnel_concurrent_requests_per_tunnel``): someone
    away from home is using Clearstream. Presence only: a count, never who or what."""
    if metrics is None:
        return None
    found = re.search(r"^cloudflared_tunnel_concurrent_requests_per_tunnel\s+([\d.e+]+)\s*$", metrics, re.M)
    return int(float(found.group(1))) if found else None


def first_mb(base: str, *, timeout: float = PROBE_TIMEOUT) -> float | None:
    """Seconds to receive the first MB through one door (day 31, rule "outside-access-slow"): the app's own static
    files (no sign-in, no family data), uncompressed and with a fresh query so no cache answers, on one connection
    as a browser would use it, stopping at 1 MB. None: the door didn't deliver a MB within ``timeout``."""
    import http.client
    from urllib.parse import urlsplit

    url = urlsplit(base)
    if url.scheme not in ("https", "http") or not url.hostname:
        return None
    conn_cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(url.hostname, url.port, timeout=timeout)
    tag, got, started = secrets.token_hex(6), 0, time.monotonic()
    try:
        for path in PROBE_PATHS:
            conn.request("GET", f"{path}?first-mb={tag}", headers={
                "Accept-Encoding": "identity", "Cache-Control": "no-cache",
                "User-Agent": "clearstream-helper first-MB probe",
                "X-Request-ID": f"probe-first-mb-{tag}"})  # the app's log shows it as a probe (#382 review nit)
            answer = conn.getresponse()
            if answer.status != 200:
                return None
            while got < PROBE_BYTES:
                chunk = answer.read(64 * 1024)
                if not chunk:
                    break
                got += len(chunk)
                if time.monotonic() - started > timeout:
                    return None
            if got >= PROBE_BYTES:
                return round(time.monotonic() - started, 3)
            answer.read()  # the rest of a file shorter than the remaining MB, then the next file
        if got >= PROBE_MIN_BYTES:  # #382 review nit: the files shrank under a MB; scaled to one, not silence
            return round((time.monotonic() - started) * PROBE_BYTES / got, 3)
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()
    return None  # under PROBE_MIN_BYTES in all: too little to time


def _rollback_time(stamp: re.Match[str]) -> float | None:
    """The UTC time in a rollback tag's name ("20261208T060942Z"); None when it isn't a real time."""
    try:
        return float(calendar.timegm(time.strptime(stamp.group(1) + stamp.group(2).ljust(6, "0"), "%Y%m%d%H%M%S")))
    except ValueError:
        return None


class Host:
    """What the helper measures and does on the host, through ``Runner``: tests pass a fake runner."""

    def __init__(self, runner: Runner | None = None, store: Store | None = None,
                 clock: Callable[[], float] = time.time, monotonic: Callable[[], float] = time.monotonic) -> None:
        self.runner = runner or Runner()
        self.store = store or Store()
        self.clock, self.monotonic = clock, monotonic
        self._snapshot: tuple[float, dict[str, Any], bool] | None = None  # (when, snapshot, quick)
        self._disk: tuple[float, dict[str, Any]] | None = None
        self._measuring = threading.Lock()
        self._slow_guard = threading.Lock()
        self._slow_thread: threading.Thread | None = None  # the background refresh of the slow figures, if running
        # #547 review Minor 2: bumped by a Clean up press and a prune; a background reading taken before either never
        # overwrites what they saved (it would advertise bytes already freed)
        self._generation = 0
        self._saving = threading.Lock()

    # ----- measuring
    def containers(self, timeout: float = 15.0) -> dict[str, dict[str, Any]]:
        fmt = "{{.Name}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{.State.StartedAt}}"
        # Only these fields: never `{{json .}}`, whose Config.Env carries secrets.
        _, out = self.runner.run(["docker", "inspect", "--format", fmt, *CONTAINERS], timeout=timeout)
        found: dict[str, dict[str, Any]] = {}
        for line in out.splitlines():
            parts = line.strip().split("|")
            if len(parts) == 4 and parts[0].lstrip("/") in CONTAINERS:
                found[parts[0].lstrip("/")] = {"status": parts[1], "health": parts[2] or None,
                                               "since": parse_started(parts[3])}
            for name in re.findall(r"No such (?:object|container): (\S+)", line):
                found.setdefault(name.lstrip("/"), {"status": "missing", "health": None, "since": None})
        # Re-review blocker A: only what Docker said. A container it didn't answer for (a timeout, a stall, an error)
        # is "unknown", never "missing": a failed reading must never look like a broken part.
        return {name: found.get(name, {"status": "unknown", "health": None, "since": None}) for name in CONTAINERS}

    def boot_heal(self) -> str | None:
        """The cold-boot self-heal's verdict. Skipped, pending and unreadable checks cannot prove recovery."""
        try:
            path = Path(os.environ.get("CLEARSTREAM_HELPER_BOOT_HEAL") or BOOT_HEAL_STATE)
            found = json.loads(_read_small(path, 65536))
        except (OSError, ValueError):
            return None
        state = found.get("state") if isinstance(found, dict) else None
        return state if state in BOOT_HEAL_STATES else None

    def tunnel(self) -> dict[str, Any]:
        _, out = self.runner.run(["systemctl", "--user", "show", TUNNEL_UNIT, "-p", "ActiveState", "-p", "LoadState",
                                  "-p", "ActiveEnterTimestampMonotonic"], timeout=10)
        props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        # "present": the unit is installed (the Connectors page shows "set up outside Clearstream" for it).
        present = props.get("LoadState", "loaded") not in ("not-found", "masked")
        active = props.get("ActiveState", "unknown")
        since = None
        try:
            mono = int(props.get("ActiveEnterTimestampMonotonic", "0")) / 1e6
            if mono > 0:
                since = self.clock() - (self.monotonic() - mono)
        except ValueError:
            pass
        watch = self.store.read("watchdog.json")
        return {"active": active, "since": since, "connections": tunnel_connections(self.runner.get(TUNNEL_METRICS)),
                "zero_since": (watch.get("outside-access") or {}).get("first_bad"), "present": present}

    def _tunnel_generation(self) -> str | None:
        """Gluetun's current tunnel as "STARTED#IFINDEX"; "down": Gluetun isn't running or has no tun0; None: can't
        tell (no Gluetun container, Docker didn't answer, or the PID isn't Gluetun's in this host's /proc, as under a
        Docker-in-Docker engine whose PIDs are its own)."""
        rc, out = self.runner.run(["docker", "inspect", "--format", "{{.State.Pid}}|{{.State.StartedAt}}", GLUETUN],
                                  timeout=10)
        parts = out.strip().split("|")
        # isdecimal and isascii (#531 review nit): isdigit takes "²", which int() refuses
        if rc != 0 or len(parts) != 2 or not (parts[0].isdecimal() and parts[0].isascii()) or not parts[1].strip():
            return None
        pid, started = int(parts[0]), parts[1].strip()
        if pid <= 0:
            return "down"
        try:  # one directory handle for both reads, so both are of the same process (#531 review nit)
            folder = os.open(PROC / str(pid), os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            return None  # gone between the inspect and here, or no such /proc
        try:
            if not _read_at(folder, "comm").startswith("gluetun"):
                return None
            igmp = _read_at(folder, "net/igmp")
        except OSError:
            return None
        finally:
            os.close(folder)
        found = re.search(rf"^(\d+)\s+{re.escape(VPN_INTERFACE)}(?=[\s:])", igmp, re.M)  # 10+ chars: "name:"
        return f"{started}#{found.group(1)}" if found else "down"

    def vpn_tunnel(self) -> dict[str, Any]:
        """The VPN tunnel's state and how many new tunnels came in the last hour, sampled each watchdog run (a minute
        apart, so two reconnects inside one minute count once). The first tunnel seen, and the same tunnel back after
        "down", are no change. So is the first tunnel of a new Gluetun start (the lead, #531 review 3): a deploy, a
        Switch or a reboot recreates Gluetun on purpose. Only tunnels within one container start count, so a crash
        loop sends no phone alert (no rule watches Gluetun's health; the Health page's Downloads row shows it).
        Kept in vpn-tunnel.json: the times of new tunnels, and the current tunnel's identity (Gluetun's start time
        and the interface's number). "changes_1h" is None while it can't tell."""
        now, gen = self.clock(), self._tunnel_generation()
        data = self.store.read("vpn-tunnel.json")
        changes = [t for t in data.get("changes", []) if isinstance(t, int | float) and 0 <= now - t <= VPN_TUNNEL_KEEP]
        last = data.get("last") if isinstance(data.get("last"), str) else None
        if gen not in (None, "down"):
            if last is not None and gen != last and gen.rpartition("#")[0] == last.rpartition("#")[0]:
                changes.append(now)
            last = gen
        state = None if gen is None else "down" if gen == "down" else "up"
        self.store.write("vpn-tunnel.json", {"at": now, "state": state, "last": last, "changes": changes})
        return self._tunnel_summary({"at": now, "state": state, "changes": changes})

    def _tunnel_summary(self, data: dict[str, Any]) -> dict[str, Any]:
        now, changes = self.clock(), [t for t in data.get("changes", []) if isinstance(t, int | float)]
        return {"state": data.get("state"), "at": data.get("at"),
                "changes_1h": None if data.get("state") is None
                else sum(1 for t in changes if 0 <= now - t < VPN_STORM_SPAN),
                "last_change": max(changes) if changes else None}

    def vpn_tunnel_saved(self) -> dict[str, Any] | None:
        """The watchdog's last tunnel reading, for the Health page (nothing measured; None before any, or when it
        is over 10 minutes old: the watchdog isn't running)."""
        data = self.store.read("vpn-tunnel.json")
        if not isinstance(data.get("at"), int | float) or not 0 <= self.clock() - data["at"] <= 600:
            return None
        return self._tunnel_summary(data)

    def tailscale(self) -> dict[str, Any]:
        """The host's own tailscaled. "present": its CLI runs (125: not installed); "dns": the node's name."""
        rc, out = self.runner.run(["tailscale", "status", "--json"], timeout=10)
        try:
            data = json.loads(out) if out.strip().startswith("{") else {}
        except ValueError:
            data = {}
        dns = str((data.get("Self") or {}).get("DNSName") or "").rstrip(".")
        return {"state": data.get("BackendState", "unknown"), "online": bool((data.get("Self") or {}).get("Online")),
                "present": rc != 125, "dns": dns if re.fullmatch(r"[a-z0-9.-]{1,253}", dns) else ""}

    def docker_disk(self) -> tuple[int, int] | None:
        """Free and total bytes of Docker's disk (statvfs: cheap, asked every minute by the disk rule)."""
        return self.runner.disk("/var/lib/docker") or self.runner.disk("/")

    def docker_device(self) -> int | None:
        """Docker's disk as a device number (st_dev of the path docker_disk measured). #552 r3, the lead: two disks of
        one size are two disks, so the app matches the films drive by this, never by size. Unknown: None (the app
        then treats them as two disks, the safe side)."""
        device = getattr(self.runner, "device", None)
        if device is None:
            return None
        return device("/var/lib/docker") if self.runner.disk("/var/lib/docker") else device("/")

    def build_cache(self, quick: bool = False, gen: int | None = None) -> int | None:
        """The build cache the prune (``docker builder prune --filter until=48h``) can free, in bytes
        (``prunable_cache``). `docker system df -v` walks it, so a reading is kept with its time in the state folder
        and reused for DISK_TTL: each watchdog run is a new process (desk review S3). Unreadable: 0 (nothing is
        promised or pruned on a guess). ``quick`` (a status call): the last reading at any age, or None when there is
        none yet (#547 review Minor 2: not measured is not 0), measured again in the background. ``gen``: the
        background pass's generation; its reading isn't saved once a press or a prune came after it started."""
        kept = self.store.read("disk.json")
        if isinstance(kept.get("at"), int | float) and 0 <= self.clock() - kept["at"] < DISK_TTL:
            return int(kept.get("build_cache") or 0)
        if quick:
            self.refresh_slow_later()
            return int(kept.get("build_cache") or 0) if isinstance(kept.get("at"), int | float) else None
        rc, out = self.runner.run(["docker", "system", "df", "-v", "--format", "{{json .BuildCache}}"], timeout=60)
        found = prunable_cache(out, self.clock()) if rc == 0 else 0
        self._save("disk.json", {"at": self.clock(), "build_cache": found}, gen)
        return found

    def _save(self, name: str, data: dict[str, Any], gen: int | None) -> None:
        """Saves a reading, unless it is a background one (``gen``) taken before a press or a prune since."""
        with self._saving:
            if gen is None or gen == self._generation:
                self.store.write(name, data)

    def _forget(self, name: str) -> None:
        """A press or a prune: what was saved is gone, and so is any background reading still being taken."""
        with self._saving:
            self._generation += 1
            self.store.write(name, {})

    # ----- disk tier 2: "Clean up" (day 31)
    def _walk(self, path: Path, locked: set[tuple[int, int, int]] | None = None) -> tuple[float, int] | None:
        """(newest mtime, bytes) of a folder, never following links; None past WALK_LIMIT entries, when the folder
        went meanwhile (left alone; #382 review S2: a folder removed after the glob never fails the dry run), or when
        ``locked`` names any entry in it (day 37: a held lock keeps the folder)."""
        def held(st: os.stat_result) -> bool:
            return locked is not None and (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino) in locked

        try:
            top = os.lstat(path)
        except OSError:
            return None
        if held(top):
            return None
        newest, size, seen, broke = top.st_mtime, 0, 0, []
        base = len(path.parts)
        # Day 37 (the desk's marker review): an unreadable folder anywhere keeps it (m3: os.walk skipped it silently,
        # and removal then stopped half-way); so does one more than MAX_DEPTH levels down (m4) or an entry on another
        # device (M1: a mount inside is never walked into or removed through).
        for root, dirs, files in os.walk(path, followlinks=False, onerror=broke.append):
            if broke or len(Path(root).parts) - base >= MAX_DEPTH:
                return None
            for name in dirs + files:
                seen += 1
                if seen > WALK_LIMIT:
                    return None
                try:
                    st = os.lstat(os.path.join(root, name))
                except OSError:
                    continue
                if held(st) or st.st_dev != top.st_dev:
                    return None
                newest = max(newest, st.st_mtime)
                if stat.S_ISREG(st.st_mode):
                    size += st.st_size
        return None if broke else (newest, size)

    def _busy_paths(self) -> list[str]:
        """Where this user's processes sit or hold a file open (working folder, open files, mapped files): a folder
        holding one is never removed. Day 37 (the lead): an open handle keeps a folder, not only a working folder."""
        found = []
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            with contextlib.suppress(OSError):
                found.append(os.readlink(f"/proc/{pid}/cwd"))
            try:
                fds = os.listdir(f"/proc/{pid}/fd")
            except OSError:
                fds = []
            for fd in fds:
                with contextlib.suppress(OSError):
                    target = os.readlink(f"/proc/{pid}/fd/{fd}")
                    if target.startswith("/"):
                        found.append(target.removesuffix(" (deleted)"))
            with contextlib.suppress(OSError, UnicodeDecodeError), open(f"/proc/{pid}/maps", encoding="utf-8") as maps:
                for line in maps:
                    parts = line.split(None, 5)
                    if len(parts) == 6 and parts[5].startswith("/"):
                        found.append(parts[5].strip().removesuffix(" (deleted)"))
        return found

    def _locked_inodes(self) -> set[tuple[int, int, int]] | None:
        """(major, minor, inode) of every file with a lock held on it now (flock, POSIX or OFD, from /proc/locks): a
        folder holding one is never removed. None when /proc/locks can't be read: Clean up then removes no folder."""
        found: set[tuple[int, int, int]] = set()
        try:
            text = Path(LOCKS_FILE).read_text()
        except (OSError, UnicodeDecodeError):
            return None
        for line in text.splitlines():
            m = re.search(r"\b([0-9a-f]+):([0-9a-f]+):(\d+) ", line)
            if m and "->" not in line:  # a waiter ("1: -> FLOCK ...") holds nothing yet
                found.add((int(m.group(1), 16), int(m.group(2), 16), int(m.group(3))))
        return found

    def _shm_candidates(self, containers: set[str] | None) -> list[Path]:
        """The exact entries Clean up may look at: direct entries of SHM whose whole name matches SHM_DIRS, and the
        sandbox folders directly in SBX_ROOT whose containers are all gone. ``containers`` None (Docker didn't list
        them): no sandbox folder (#382 review S1). Never a glob. Each must still carry CLEAN_MARKER (_stale_entry)."""
        out: list[Path] = []
        try:
            entries = sorted(os.listdir(SHM))
        except OSError:
            return out
        for entry in entries:
            if any(r.fullmatch(entry) for r in SHM_DIRS):
                out.append(SHM / entry)
        if containers is not None and SBX_ROOT.parent == SHM and SBX_ROOT.is_dir() and not SBX_ROOT.is_symlink():
            try:
                boxes = sorted(os.listdir(SBX_ROOT))
            except OSError:
                boxes = []
            # A sandbox's data folder whose containers are all gone (sandbox.sh down never ran)
            out += [SBX_ROOT / b for b in boxes if SBX_NAME.fullmatch(b)
                    and not any(c == f"clearstream-sbx-{b}" or c.startswith(f"clearstream-sbx-{b}-")
                                for c in containers)]
        return out

    def _kind_ok(self, path: Path, st: os.stat_result) -> bool:
        """The entry is still what its name promised: a folder (SHM_DIRS, or a sandbox's), the owner's own, never a
        link, directly in SHM (or SBX_ROOT, itself directly in SHM), and marked by its creator (CLEAN_MARKER)."""
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            return False
        if path.parent == SBX_ROOT and SBX_ROOT.parent == SHM:
            named = bool(SBX_NAME.fullmatch(path.name))
        else:
            named = path.parent == SHM and any(r.fullmatch(path.name) for r in SHM_DIRS)
        return named and self._marked(path, st)

    @staticmethod
    def _marked(path: Path, st: os.stat_result) -> bool:
        """Day 37: CLEAN_MARKER directly in the folder ``path`` (``st``, its lstat), as marker_ok requires it, read
        through the folder opened without following a link and checked to be the same folder."""
        try:
            fd = os.open(path, DIR_NOFOLLOW)
        except OSError:
            return False
        try:
            here = os.fstat(fd)
            return (here.st_dev, here.st_ino) == (st.st_dev, st.st_ino) and marker_ok(here, fd)
        finally:
            os.close(fd)

    def _stale_entry(self, path: Path, busy: list[str], locked: set[tuple[int, int, int]] | None = None,
                     mounts: list[str] | None = None) -> tuple[int, int, int] | None:
        """(device, inode, bytes) of a folder Clean up may remove now, or None: not the kind its name says or not
        marked, a process sits in it or holds a file in it open, a lock is held on anything in it (``locked`` None:
        the locks couldn't be read, so nothing), a mount point at or under it (#547 review M1; ``mounts`` None: the
        mount table couldn't be read, so nothing), too big to walk, or written to in the last STALE_DAYS."""
        if locked is None or mounts is None:
            return None
        try:
            st = os.lstat(path)
        except OSError:
            return None
        if not self._kind_ok(path, st):
            return None
        real = os.path.realpath(path)
        if any(b == real or b.startswith(real + os.sep) for b in busy) or mounted_inside(real, mounts):
            return None
        walked = self._walk(path, locked)
        if walked is None:
            return None
        newest, size = walked
        if self.clock() - newest < STALE_DAYS * 86400:
            return None
        return st.st_dev, st.st_ino, size

    def left_alone(self) -> list[dict[str, str]]:
        """Day 37 (the lead): every entry of Clean up's kinds, by name, that it never removes, with why: "not marked",
        "a link", "not a folder" or "another user's". The plan lists them and a press logs them, so a production dry
        run shows exactly what is there. A sandbox folder is listed whether or not its containers still run."""
        out = []
        for path in self._shm_candidates(set()):
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                why = "a link"
            elif not stat.S_ISDIR(st.st_mode):
                why = "not a folder"
            elif st.st_uid != os.getuid():
                why = "another user's"
            elif not self._marked(path, st):
                why = "not marked"
            else:
                continue
            out.append({"path": str(path), "why": why})
        return out

    def _stale_folders(self) -> list[tuple[Path, int]]:
        return [(path, size) for path, _, _, size in self._stale_plan()]

    def _stale_plan(self) -> list[tuple[Path, int, int, int]]:
        """(exact path, device, inode, bytes) of each stale entry, from one listing of SHM and SBX_ROOT."""
        busy, locked, mounts = self._busy_paths(), self._locked_inodes(), mount_points()
        rc, names = self.runner.run(["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=15)
        out = []
        for path in self._shm_candidates(set(names.split()) if rc == 0 else None):
            found = self._stale_entry(path, busy, locked, mounts)
            if found:
                out.append((path, *found))
        return out

    def _keep_names(self) -> set[str] | None:
        """The pinned images: KEEP_FLOOR, keep-images.txt (install.sh seeds the teams' test images) and the desk's
        keep-images.d/*.txt (open PRs' gate images). A line is "repo:tag", or a bare tag of either repository; "#"
        starts a comment anywhere on a line. None when a keep file or the folder exists but can't be read: the caller
        then plans no image (#382 re-review SF1; before, an unreadable list was skipped and its images planned)."""
        found: set[str] = set(KEEP_FLOOR)
        try:
            listed = sorted(n for n in os.listdir(KEEP_DIR) if n.endswith(".txt")) if KEEP_DIR.exists() else []
        except OSError:
            return None
        for path in [KEEP_IMAGES, *(KEEP_DIR / n for n in listed)]:
            if not path.exists():
                continue  # no list: the floor and the age rules still hold
            try:
                text = path.read_text()
            except (OSError, UnicodeDecodeError):
                return None
            found |= {line.split("#", 1)[0].strip() for line in text.splitlines()} - {""}
        return found

    def _in_use_images(self) -> set[str] | None:
        """Day 37 M2: the image ID of every container, running or stopped, from Docker's own list (not `system df`'s
        count): `docker ps -a -q` then `docker inspect` of those. None when either can't be read: plan no image."""
        rc, ids = self.runner.run(["docker", "ps", "-a", "-q", "--no-trunc"], timeout=30)
        if rc != 0:
            return None
        ids_list = [i for i in ids.split() if re.fullmatch(r"[0-9a-f]{12,64}", i)]
        if not ids_list:
            return set()
        rc, out = self.runner.run(["docker", "inspect", "--format", "{{.Image}}", *ids_list], timeout=60)
        found = {line.strip() for line in out.splitlines() if line.strip().startswith("sha256:")}
        if rc != 0 or len(found) == 0:
            return None  # containers there but no image read: can't tell which are used
        return found

    def _image_still_removable(self, iid: str, names: list[str], again: dict[str, tuple[list[str], int]]) -> bool:
        """The moment before removing an image: in ``again`` (the plan read afresh once, right before the removals:
        no container uses it, still not kept by the floor, the keep files or the newest-3 rollbacks), and every
        planned tag still names this very image (read now, per tag)."""
        if iid not in again or sorted(again[iid][0]) != sorted(names):
            return False
        for tag in names:
            rc, out = self.runner.run(["docker", "image", "inspect", "--format", "{{.Id}}", tag], timeout=30)
            if rc != 0 or out.strip() != iid:
                return False
        return True

    def _stale_images(self) -> list[tuple[list[str], int]]:
        return [(names, size) for _, names, size in self._stale_images_by_id()]

    def _stale_images_by_id(self) -> list[tuple[str, list[str], int]]:
        """(image ID, every tag of one image, bytes freed) for the images "Clean up" removes. #382 review B1:
        `docker system df -v` lists one row per image with only one of its tags, so the tags come from `docker image
        ls`, and the keep rules apply per image across all its tags: one kept tag keeps the image, and an image goes
        whole (its bytes count once, when its last tag goes). Day 37: never one a container uses (_in_use_images).
        Anything unreadable keeps everything (fails closed)."""
        rc, out = self.runner.run(["docker", "image", "ls", "--no-trunc", "--format",
                                   "{{.ID}}|{{.Repository}}|{{.Tag}}|{{.CreatedAt}}"], timeout=60)
        rc2, df = self.runner.run(["docker", "system", "df", "-v", "--format", "{{json .Images}}"], timeout=60)
        if rc != 0 or rc2 != 0:
            return []
        in_use = self._in_use_images()
        if in_use is None:
            return []  # day 37 M2: which images containers use can't be read: plan none
        try:
            usage = {str(i.get("ID")): i for i in json.loads(df or "[]")}
        except ValueError:
            return []
        tags: dict[str, list[tuple[str, str, float]]] = {}
        now, keep = self.clock(), self._keep_names()
        if keep is None:
            return []  # a keep list that can't be read keeps everything
        for line in out.splitlines():
            parts = line.split("|")
            if len(parts) != 4 or parts[2] in ("", "<none>"):
                continue
            iid, repo, tag, stamp = parts
            try:  # "2026-12-03 19:52:48 -0500 EST": the offset says the zone
                created = datetime.datetime.strptime(stamp[:25], "%Y-%m-%d %H:%M:%S %z").timestamp()
            except ValueError:
                created = now  # unreadable: as new, so kept
            tags.setdefault(iid, []).append((repo, tag, created))
        kept: set[str] = set()
        for repo in IMAGE_REPOS:  # the newest KEEP_ROLLBACKS rollback tags per repository, by the time in the tag
            rollbacks = []
            for iid, ts in tags.items():
                for r, t, _ in ts:
                    if r != repo or not t.startswith(("before-", "rollback-")):
                        continue
                    stamp = ROLLBACK_STAMP.search(t)
                    if stamp is None:  # a hand-made name without a readable time: kept (#382 re-review SF2)
                        kept.add(iid)
                    else:
                        rollbacks.append((stamp.group(1) + stamp.group(2).ljust(6, "0"), iid))
                        made = _rollback_time(stamp)
                        if made is None or (now - made) / 86400 < ROLLBACK_DAYS:  # a time it can't read: kept
                            kept.add(iid)
            kept |= {iid for _, iid in sorted(rollbacks, reverse=True)[:KEEP_ROLLBACKS]}
        out_plan = []
        for iid, ts in tags.items():
            row = usage.get(iid)
            if iid in kept or iid in in_use or row is None or str(row.get("Containers", "0")) not in ("0", ""):
                continue  # a kept rollback, one a container uses (either reading), or one Docker gave no usage for
            if any(r not in IMAGE_REPOS for r, _, _ in ts):
                continue  # also another project's
            if any(f"{r}:{t}" in keep or t in keep or t == "local"
                   or (now - c) / 86400 < (RELEASE_DAYS if t.startswith("release-") else IMAGE_DAYS) for r, t, c in ts):
                continue
            out_plan.append((iid, [f"{r}:{t}" for r, t, _ in ts], size_bytes(str(row.get("UniqueSize", "")))))
        return out_plan

    def _cleanup_or_none(self, quick: bool = False, gen: int | None = None) -> dict[str, Any] | None:
        """#382 review S2: the dry run's own failure is the snapshot's "cleanup": None (Clean up says it can't work
        out right now), never a failed status that blanks the whole Health page. #547 review Minor 2: a failure is
        saved too, so a status after a failing background dry run says so instead of serving an old figure; and
        "measuring" (not None) while there is no figure yet."""
        try:
            return self.cleanup_summary(quick, gen)
        except LookupError:
            return {"measuring": True}  # quick, and no figure yet (refresh_slow_later is measuring it)
        except Exception as exc:  # noqa: BLE001 - any failure of the dry run stays inside it
            log(f"clean-up dry run failed: {type(exc).__name__}")
            self._save("cleanup.json", {"failed": self.clock()}, gen)
            return None

    def cleanup_summary(self, quick: bool = False, gen: int | None = None) -> dict[str, Any]:
        """The dry run for the Health card ("Can free 4.2 GB · Clean up"): what Clean up would free, measured at most
        every CLEANUP_TTL s and kept in cleanup.json. ``quick`` (a status call): the last figure under
        CLEANUP_STALE s old, measured again in the background; none, or too old: LookupError ("measuring"); the last
        dry run failed: RuntimeError (the failure words)."""
        kept = self.store.read("cleanup.json")
        at = kept.get("at") if isinstance(kept.get("at"), int | float) else None
        if at is not None and 0 <= self.clock() - at < CLEANUP_TTL:
            return kept
        if quick:
            self.refresh_slow_later()
            if at is not None and 0 <= self.clock() - at < CLEANUP_STALE:
                return kept
            if "failed" in kept:
                raise RuntimeError("the last dry run failed")
            raise LookupError("no dry run yet")
        folders, images = self._stale_folders(), self._stale_images()
        cache = self.build_cache(gen=gen) or 0
        found = {"at": self.clock(), "bytes": sum(s for _, s in folders) + sum(s for _, s in images) + cache,
                 "folders": len(folders), "images": len(images), "build_cache": cache}
        self._save("cleanup.json", found, gen)
        return found

    def clean_up(self) -> tuple[bool, str]:
        """Clean up, by the plan measured now: the stale folders and files, the stale image tags (by tag, never
        forced), build cache older than 48 h."""
        refused = clean_roots_refusal()
        if not refused and under_test() and type(self.runner).run is Runner.run:
            refused = "a test gave it the real Docker"  # #545 review Minor 3: never a real rmi or prune from a test
        if refused:  # day 37 (the g519a incident): fail closed, nothing removed, not even images or cache
            return False, f"not cleaning up: {refused}"
        roots: dict[Path, tuple[int, int]] = {}
        for root in (SHM, SBX_ROOT):  # each folder as it is now (a real folder, never a link): removals happen in it
            with contextlib.suppress(OSError):
                st = os.lstat(root)
                if stat.S_ISDIR(st.st_mode):
                    roots[root] = (st.st_dev, st.st_ino)
        plan, images = self._stale_plan(), self._stale_images_by_id()
        freed, failed, gone_folders = 0, 0, 0
        busy, locked = self._busy_paths(), self._locked_inodes()  # #528 review nit: read once for the pass
        for path, dev, ino, size in plan:
            # Day 37 M2: re-checked the moment before: the same entry (device and inode) at the same exact path, still
            # the kind its name says, marked, the owner's, not a link, nobody in it or holding it open or locked, and
            # still stale. Anything else is skipped.
            # #547 review M1: the mount table read again for each folder, the moment before
            again = self._stale_entry(path, busy, locked, mount_points())
            if again is None or again[:2] != (dev, ino):
                continue
            if not entry_in_clean_roots(path) or path.parent not in roots:
                continue
            try:
                # #545 review Minor 1: through the root opened as it was at the start of the pass (never a link), and
                # the very entry checked in it (#528 review m2: device and inode), a folder (day 37: never a file)
                parent = os.open(path.parent, DIR_NOFOLLOW)
            except OSError:
                continue
            try:
                held = os.fstat(parent)
                last = os.lstat(path.name, dir_fd=parent)
                if ((held.st_dev, held.st_ino) != roots[path.parent] or (last.st_dev, last.st_ino) != (dev, ino)
                        or not stat.S_ISDIR(last.st_mode)):
                    continue
                remove_folder_at(parent, path.name, expect=(dev, ino))  # marker review m1: the opened folder itself
                freed += size
                gone_folders += 1
            except OSError:
                failed += 1
            finally:
                os.close(parent)
        removed = 0
        # Day 37 M2: the image plan read again right before the removals (#528 review nit: once, not per image): not
        # used by any container (Docker's own list), still not kept; then each tag still names this very image.
        fresh = {i: (n, size) for i, n, size in self._stale_images_by_id()} if images else {}
        for iid, names, size in images:
            if not self._image_still_removable(iid, names, fresh):
                continue
            gone = 0
            for tag in names:  # by tag, never --force: an image in use refuses
                rc, _ = self.runner.run(["docker", "rmi", tag], timeout=120)
                gone += rc == 0
                failed += rc != 0
            removed += gone
            if gone == len(names):
                freed += size  # its bytes go only with its last tag
        rc, out = self.runner.run(["docker", "builder", "prune", "--force", "--filter", "until=48h"], timeout=600)
        if rc == 0:
            freed += prune_reclaimed(out)  # day 37 (#538 review): what the prune says it reclaimed, not the estimate
        self.forget_build_cache()
        self._forget("cleanup.json")  # #547 review Minor 2: and a background dry run from before the press isn't saved
        alone = self.left_alone()
        for entry in alone:  # the lead: the result lists them too (here, in the helper's journal; the words count them)
            log(f"clean-up left alone ({entry['why']}): {entry['path']}")
        # the folders actually removed, not the plan's count (a folder skipped at the last check read as removed)
        why = (f"freed about {freed / 1024**3:.1f} GB: {gone_folders} old test folders, {removed} image "
               f"tags, old build cache" + (f"; {failed} couldn't go" if failed else "")
               + (f"; {len(alone)} left alone (not Clean up's)" if alone else ""))
        return failed == 0 or freed > 0, why

    def door_probe(self) -> dict[str, Any]:
        """The first-MB probe of both doors, at most every PROBE_EVERY s (kept in probe.json with its time, since each
        watchdog run is a new process); between probes, the last one. Doors not configured: nothing measured."""
        kept = self.store.read("probe.json")
        if not (PUBLIC_URL and TAILNET_URL):
            return {}
        if isinstance(kept.get("at"), int | float) and 0 <= self.clock() - kept["at"] < PROBE_EVERY:
            self.sample_requests()
            return kept
        found = {"at": self.clock(), "public": self.runner.first_mb(PUBLIC_URL),
                 "tailnet": self.runner.first_mb(TAILNET_URL)}
        self.store.write("probe.json", found)
        self.sample_requests(probed=True)
        return found

    def sample_requests(self, probed: bool = False) -> None:
        """#382 review S3: the tunnel's total request count each minute (``requests.json``, kept QUIET_KEEP s), with
        the probe's own requests counted apart, so ``tunnel_quiet`` can tell that nobody else used it all span."""
        data = self.store.read("requests.json")
        total = tunnel_total_requests(self.runner.get(TUNNEL_METRICS))
        now = self.clock()
        samples = data.get("samples", [])
        # A missing counter, gap or counter reset leaves no proof of a quiet interval across it.
        if total is None or (samples and (not 0 <= now - samples[-1][0] <= MAX_CHECK_GAP or total < samples[-1][1])):
            samples = []
        samples = [s for s in samples if 0 <= now - s[0] <= QUIET_KEEP]
        probes = (int(data.get("probe_requests", 0)) if samples else 0) + (len(PROBE_PATHS) if probed else 0)
        if total is not None:
            samples.append([now, total, probes])
            samples = samples[-(1 + int(QUIET_KEEP / MIN_CHECK_GAP)):]  # bounded even if the timer replays
        self.store.write("requests.json", {"samples": samples, "probe_requests": probes})

    def tunnel_quiet(self) -> bool:
        """No request through the tunnel but the probe's own across the last QUIET_SPAN s (a whole span sampled)."""
        samples = self.store.read("requests.json").get("samples", [])
        now = self.clock()
        old = [s for s in samples if now - s[0] >= QUIET_SPAN]
        if not old or not samples:
            return False  # not sampled across the whole span yet: not known to be quiet
        first, last = old[-1], samples[-1]
        if last[1] < first[1]:
            return False  # cloudflared restarted meanwhile: its counter began again
        return (last[1] - first[1]) - (last[2] - first[2]) <= 0

    def nobody_watching(self) -> bool:
        """#382 review S3: the app's presence count (accounts whose player saved progress in the last minute, as the
        Health page's ``watching``) is 0, read-only from its database (CLEARSTREAM_HELPER_APP_DB, in doors.env). A
        count only, never who or what. Unset or unreadable: not known to be 0, so the slow-tunnel rule doesn't act."""
        if not APP_DB:
            return False
        import sqlite3
        try:
            conn = sqlite3.connect(f"file:{APP_DB}?mode=ro", uri=True, timeout=5)
            try:
                count = conn.execute("SELECT COUNT(DISTINCT username) FROM user_playback WHERE updated_at > ?",
                                     (self.clock() - 60,)).fetchone()[0]
            finally:
                conn.close()
        except sqlite3.Error:
            return False
        return int(count) == 0

    def forget_build_cache(self) -> None:  # after a prune, the next reading is a fresh one
        self._forget("disk.json")

    def _broken_container(self, name: str) -> str | None:
        """Re-review blocker A: broken only from a positive reading of that container (exited, dead, restarting,
        paused, or unhealthy). A reading Docker didn't give raises ``CantTell``: nothing is restarted on a guess."""
        c = self.containers(timeout=PRESS_INSPECT_WAIT)[name]
        if c["status"] == "unknown":
            raise CantTell("Docker didn't answer for it")
        if c["status"] in BROKEN_STATES or c["health"] == "unhealthy":
            return f"{name} is {c['health'] if c['health'] == 'unhealthy' else c['status']}"
        return None

    def downloads_broken(self) -> str | None:
        """The helper's own reading of whether downloads are broken (lead decision on desk review B1: it never trusts
        the app's word for it): qBittorrent's container broken (a positive reading), or the qBittorrent watchdog's own
        threshold reached (``bad`` ≥ its CHECKS_NEEDED) in a file fresh enough to trust (re-review S-B). None: fine.
        ``CantTell``: Docker didn't answer, or the watchdog's count is at its threshold but too old to trust."""
        broken = self._broken_container(QBIT)
        if broken:
            return broken
        if self.helper_owns_qbit():  # #541 r2 Minor 2: the timer stands aside and writes bad=0; read it ourselves
            net = self.qbit_network()
            down = _qbit_no_network(net)  # #545 review Minor 4: a reading without DHT or status is "can't tell"
            if net is None or down is None:
                raise CantTell("qBittorrent's network reading is missing, too old or incomplete")
            return f"qBittorrent has no network (0 DHT nodes, {net['conn']})" if down else None
        path = QBIT_WATCHDOG_STATE / "bad"
        try:
            bad, age = int(path.read_text().strip() or 0), self.clock() - path.stat().st_mtime
        except (OSError, ValueError):
            return None  # no qBittorrent watchdog here: the container's reading decides
        if bad >= QBIT_CHECKS_NEEDED:
            if age > QBIT_FRESH:
                raise CantTell("the qBittorrent watchdog's last reading is too old to trust")
            return f"qBittorrent has no network ({bad} checks in a row by the qBittorrent watchdog)"
        return None

    def vpn_broken(self) -> str | None:
        """Gluetun broken, by the helper's own positive reading; ``CantTell`` when Docker didn't answer."""
        return self._broken_container(GLUETUN)

    def mount_blocked(self, name: str) -> str | None:
        """Day 31: why ``name`` is stopped, for the start-exited rules.
        - "ready": Exited (or never started) because a bind source was missing, and every bind source is there now,
          the one Docker named not empty (a drive that came back); or, qBittorrent only, because it started before
          Gluetun ("cannot join network namespace").
        - "waiting": a bind source is still missing, or the named one is an empty folder (the bare mount point).
        - "unreadable": a bind source is there but can't be read (review N3: an I/O error, a dead mount).
        - "fine": running, or stopped for another reason: not these rules'.
        - None: Docker didn't answer (cant_tell)."""
        # never `{{json .}}` (its Config.Env carries secrets): the state, its error and the bind sources only
        fmt = "{{.State.Status}}\n{{json .State.Error}}\n{{json .HostConfig.Binds}}\n{{json .HostConfig.Mounts}}"
        rc, out = self.runner.run(["docker", "inspect", "--format", fmt, name], timeout=PRESS_INSPECT_WAIT)
        lines = out.strip().split("\n")
        if rc != 0 or len(lines) != 4:
            return None
        try:
            error, binds, mounts = (json.loads(x) for x in lines[1:])
        except ValueError:
            return None
        stopped = isinstance(error, str) and lines[0] in ("exited", "created")
        if stopped and name in IN_VPN_NETNS and NETNS_ERROR.search(error):
            return "ready"  # started before Gluetun: start_exited (and the rule's vpn_healthy) wait for Gluetun healthy
        found = MOUNT_ERROR.search(error) if stopped else None
        if found is None:
            return "fine"
        named = found.group(1)
        # review N1: every bind source, not only the one Docker named (it stops at the first it misses)
        sources = {str(b).split(":", 1)[0] for b in (binds or []) if isinstance(b, str) and b.startswith("/")}
        sources |= {str(m.get("Source")) for m in (mounts or []) if isinstance(m, dict) and m.get("Type") == "bind"
                    and str(m.get("Source") or "").startswith("/")}
        if named:
            sources.add(named)
        if not sources:
            return "waiting"
        for source in sorted(sources):
            try:
                empty = False
                if source == named and stat.S_ISDIR(os.lstat(source).st_mode):
                    with os.scandir(source) as entries:
                        empty = not any(entries)
                else:
                    os.lstat(source)
            except FileNotFoundError:
                return "waiting"
            except PermissionError:
                if source != named:  # the desk's re-check F1: a root-only bind (qBittorrent's /etc/vpn
                    continue  # files, 0700) the helper's user can't look at; Docker reads it as root, so it's there
                return "unreadable"
            except OSError:
                return "unreadable"  # there, but it can't be read: plugging it in again isn't the answer
            if empty:
                return "waiting"  # the bare mount point, not the drive
        return "ready"

    def start_exited(self, name: str | None) -> tuple[bool, str]:
        """The action, for one container (review S1: the rule's own ``container``): start it if ``mount_blocked``
        reads "ready" now, qBittorrent only with Gluetun running and healthy. It reads afresh here, whatever the rule
        saw a minute ago; nothing ready starts nothing."""
        if name not in STARTABLE:
            return False, "not a container this rule may start"
        if self.mount_blocked(name) != "ready":
            return False, "it isn't waiting to start any more"
        if name in IN_VPN_NETNS:
            g = self.containers(timeout=PRESS_INSPECT_WAIT)[GLUETUN]
            if g["status"] != "running" or g["health"] != "healthy":
                return False, "downloads wait for the VPN"
        rc, _ = self.runner.run(["docker", "start", name], timeout=120)
        if rc != 0:
            return False, f"docker start {name} failed (exit {rc})"
        return True, (f"started {({APP: 'Static', QBIT: 'downloads', ENGINE: 'fast starts'})[name]} once what it "
                      "needed was back")

    def refresh_slow_later(self) -> None:
        """Day 37 (desk, production 20:33Z: the first status after a helper restart took 13.0 s, the next 0.03 s): the
        two slow figures, the build cache (`docker system df -v`) and Clean up's dry run (its image list), are measured
        on one background thread, never while a status call waits; the next status reads what it saved."""
        def measure(gen: int) -> None:
            try:
                self.build_cache(gen=gen)
                self._cleanup_or_none(gen=gen)
            finally:
                with self._slow_guard:
                    self._slow_thread = None

        with self._slow_guard:
            if self._slow_thread is not None:
                return
            thread = threading.Thread(target=measure, args=(self._generation,), name="slow-readings", daemon=True)
            thread.start()  # #547 review Minor 2: set only once it started (a failed start never blocks the next)
            self._slow_thread = thread

    def disk(self, quick: bool = False) -> dict[str, Any]:
        if quick:  # statvfs now (cheap); the build cache as last measured
            free_total = self.docker_disk()
            # #547 round 3 (the lead): a saved reading carries its time ("cleanup" has its own "at")
            return {"free": free_total[0] if free_total else None, "total": free_total[1] if free_total else None,
                    "build_cache": self.build_cache(quick=True),
                    "build_cache_at": self.store.read("disk.json").get("at")}
        now = self.monotonic()
        if self._disk and now - self._disk[0] < DISK_TTL:
            return self._disk[1]
        free_total = self.docker_disk()
        found = {"free": free_total[0] if free_total else None, "total": free_total[1] if free_total else None,
                 "device": self.docker_device(), "build_cache": self.build_cache(),
                 "build_cache_at": self.store.read("disk.json").get("at")}
        self._disk = (now, found)
        return found

    def qbit_watchdog_restart(self) -> float | None:
        try:
            return float((QBIT_WATCHDOG_STATE / "last-restart").read_text().strip())
        except (OSError, ValueError):
            return None

    # ----- day 37 (b): qBittorrent's watchdog in the helper (QBIT_ACTION)
    def qbit_network(self) -> dict[str, Any] | None:
        sample = self.qbit_sample()
        return None if sample is None else {"dht": sample["dht"], "conn": sample["conn"]}

    def qbit_sample(self) -> dict[str, Any] | None:
        """qBittorrent's DHT node count and connection status as the app last read them (``qbit-network.json`` beside
        its database, 0600). None: no database named, no file, unreadable, or older than QBIT_NETWORK_FRESH."""
        if not APP_DB:
            return None
        try:
            data = json.loads(_read_small(Path(APP_DB).parent / QBIT_NETWORK_FILE, 1024))
        except (OSError, ValueError):
            return None
        # #541 review 1: only the version written today; a later format is not guessed at
        if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1 \
                or not isinstance(data.get("at"), int | float) \
                or not 0 <= self.clock() - data["at"] <= QBIT_NETWORK_FRESH:
            return None
        dht, conn = data.get("dht"), data.get("conn")
        return {"at": data["at"], "dht": dht if isinstance(dht, int) and not isinstance(dht, bool) else None,
                "conn": conn if isinstance(conn, str) else None}

    def qbit_egress(self) -> bool:
        """qBittorrent's container reaches the internet (2xx/3xx). It lives behind Gluetun's firewall, so an answer
        can only have come through the VPN: then the fault is qBittorrent's, and a restart can't send traffic outside
        it. The only exec the helper runs, into qBittorrent, never Gluetun (#528 m1), and only for this guard."""
        rc, out = self.runner.run(["docker", "exec", QBIT, "curl", "-s", "-m", "10", "-o", "/dev/null", "-w",
                                   "%{http_code}", EGRESS_URL], timeout=20)
        return rc == 0 and re.fullmatch(r"[23]\d\d", out.strip()) is not None

    def qbit_timer_stands_aside(self, timer_state: str | None) -> bool:
        """The one-runner handshake, the helper's side: deployment/qbit-watchdog's timer isn't running here, or it
        marked ``deferred`` within QBIT_HANDSHAKE_FRESH (it saw ``helper-owns`` and exited without acting)."""
        if timer_state is not None and timer_state not in ("active", "activating", "reloading"):
            return True
        try:
            return 0 <= self.clock() - (QBIT_WATCHDOG_STATE / "deferred").stat().st_mtime <= QBIT_HANDSHAKE_FRESH
        except OSError:
            return False

    def _note_qbit_restart(self) -> None:
        """#541 review 4, the handback: the timer's own last-restart and 24 h restarts list learn of the helper's
        restart, so a timer that runs again keeps its cool-down and its daily cap counts both runners'."""
        now = int(self.clock())
        try:
            QBIT_WATCHDOG_STATE.mkdir(parents=True, exist_ok=True)
            part = QBIT_WATCHDOG_STATE / "last-restart.helper"  # #541 r2 nit: atomic, the timer never reads half
            part.write_text(f"{now}\n")
            os.replace(part, QBIT_WATCHDOG_STATE / "last-restart")
            with open(QBIT_WATCHDOG_STATE / "restarts", "a") as f:
                f.write(f"{now}\n")
        except OSError as exc:
            log(f"can't note the restart for the qBittorrent watchdog ({type(exc).__name__})")

    def qbit_restarts_today(self) -> int:
        """#541 r2 nit: the restarts in the timer's 24 h list (``restarts``: the timer's own and, since review 4, the
        helper's), so the helper's daily cap counts both runners' restarts, not only its own."""
        try:
            lines = (QBIT_WATCHDOG_STATE / "restarts").read_text().split()
        except OSError:
            return 0
        now = self.clock()
        return sum(1 for t in lines if t.isdigit() and 0 <= now - int(t) < 86400)

    def helper_owns_qbit(self) -> bool:
        """The helper marked ``helper-owns`` within QBIT_HANDSHAKE_FRESH: the timer stands aside, ``bad`` stays 0."""
        try:
            return 0 <= self.clock() - (QBIT_WATCHDOG_STATE / "helper-owns").stat().st_mtime <= QBIT_HANDSHAKE_FRESH
        except OSError:
            return False

    def helper_can_watch_qbit(self) -> bool:
        """#541 review 3: the helper takes the qBittorrent watchdog over only when it can act: the VPN fixes are on,
        the app's database is named (install.sh writes it empty) and its network file is fresh. Otherwise it marks
        nothing, and the timer keeps running."""
        return vpn_fixes_on() and bool(APP_DB) and self.qbit_network() is not None

    def mark_helper_owns(self) -> None:
        """The handshake's other side: tell the timer, each watchdog run, that the helper runs these rules here."""
        try:
            QBIT_WATCHDOG_STATE.mkdir(parents=True, exist_ok=True)
            (QBIT_WATCHDOG_STATE / "helper-owns").write_text(f"{int(self.clock())}\n")
        except OSError as exc:
            log(f"can't mark helper-owns for the qBittorrent watchdog ({type(exc).__name__})")

    def snapshot(self, fresh: bool = False) -> dict[str, Any]:
        """One reading at a time (desk review S4: each connection has a thread); "fresh" reuses one under
        RECHECK_REUSE s old, so a flood of rechecks measures at most once a minute. A plain status (not fresh) never
        waits on the slow figures (refresh_slow_later); "Check again" (fresh) still measures everything."""
        with self._measuring:
            now = self.monotonic()
            age = now - self._snapshot[0] if self._snapshot else None
            # #547 review Minor 1: "Check again" reuses only a full reading, never a status's quick one
            reuse = age is not None and not (fresh and self._snapshot[2])  # type: ignore[index]
            if reuse and age < (RECHECK_REUSE if fresh else SNAPSHOT_TTL):  # type: ignore[operator]
                return self._snapshot[1]  # type: ignore[index]
            if fresh:
                self._disk = None
                self.forget_build_cache()
            return self._measure(now, quick=not fresh)

    def _measure(self, now: float, quick: bool = False) -> dict[str, Any]:
        events = self.store.events()
        qbit_at = self.qbit_watchdog_restart()
        # #541 r2 Minor 1: the helper's own restart writes last-restart too; its event already shows it
        if qbit_at and not any(e.get("action") == QBIT_ACTION and abs(float(e.get("at") or 0) - qbit_at) <= 120
                               for e in events):
            events.append({"id": f"{int(qbit_at)}-qbit-watchdog", "at": qbit_at, "by": "watchdog",
                           "action": "restart-downloads", "ok": True, "words": "restarted downloads",
                           "why": "downloads had lost the network behind a working VPN"})
        snap = {"at": self.clock(), "containers": self.containers(), "tunnel": self.tunnel(),
                "tailscale": self.tailscale(), "disk": self.disk(quick), "cleanup": self._cleanup_or_none(quick),
                "events": sorted(events, key=lambda e: e.get("at", 0))[-20:],
                "jobs": self.store.read("jobs.json"),  # re-review S-D: connector actions, running and done
                "fixes_off": fixes_off(),  # day 37 M1: the Health page offers no button for these
                "vpn_tunnel": self.vpn_tunnel_saved()}  # day 37: the VPN's reconnects (the watchdog measures)
        self._snapshot = (now, snap, quick)
        return snap

    # ----- doing (each one a fixed command)
    def restart(self, action: str, params: dict[str, Any] | None = None) -> tuple[bool, str]:
        """``params``: check_params's validated values only (none of today's actions takes any)."""
        if action in VPN_OPT_IN and not vpn_fixes_on():  # day 37 M1 / #528 M-A, m1: whoever calls, never the VPN stack
            return False, "turned off on this server"
        if action in CONNECTOR:
            if not connector_ready():
                return False, "not set up here"
            try:
                # in the foreground: this job (one at a time, its own words) is the only background layer (#377
                # re-review 3 S1; #378's run would otherwise start its own thread and answer "started" at once)
                ok, words = CONNECTOR[action](action, self.runner, background=False)
            except Exception as exc:  # noqa: BLE001 - the connector module's failure is an answer, not a crash
                return False, f"failed ({type(exc).__name__})"
            return bool(ok), str(words)[:200]
        run = self.runner.run
        if action in ("restart-app", "restart-engine", "restart-downloads"):
            rc, out = run(["docker", "restart", "--time", "20", ACTION_TARGET[action]], timeout=120)
        elif action == "restart-outside-access":
            rc, out = run(["systemctl", "--user", "restart", TUNNEL_UNIT], timeout=60)
        elif action == "restart-vpn":
            rc, out = run(["docker", "restart", "--time", "20", ACTION_TARGET[action]], timeout=120)
            if rc == 0 and not self._healthy(GLUETUN, 120):
                return False, "the VPN didn't come back healthy within 2 minutes; downloads left as they were"
            if rc == 0:
                rc, out = run(["docker", "restart", "--time", "20", *IN_VPN_NETNS], timeout=180)
        elif action == "prune-build-cache":
            # Build cache only (never images, so every rollback tag stays), older than 48 h: what the agents cleared
            # by hand on 12-02 (RECOVERY-20261202.md: "build cache older than 48 h (3.2 GB)").
            rc, out = run(["docker", "builder", "prune", "--force", "--filter", "until=48h"], timeout=600)
            self.forget_build_cache()
        elif action == "clean-up":
            return self.clean_up()
        elif action == "start-exited-container":
            return self.start_exited((params or {}).get("container"))
        elif action == QBIT_ACTION:  # day 37 (b): the watchdog's own; never the socket's (not in ACTIONS)
            if not vpn_fixes_on():
                return False, "turned off on this server"
            rc, out = run(["docker", "restart", "--time", "20", QBIT], timeout=120)
            if rc == 0:
                self._note_qbit_restart()
        else:
            return False, "not an action"
        return rc == 0, "done" if rc == 0 else f"failed (exit {rc})"

    def _healthy(self, name: str, within: float) -> bool:
        deadline = self.monotonic() + within
        while self.monotonic() < deadline:
            _, out = self.runner.run(["docker", "inspect", "--format",
                                      "{{if .State.Health}}{{.State.Health.Status}}{{end}}", name], timeout=10)
            if out.strip() == "healthy":
                return True
            time.sleep(3)
        return False


class Helper:
    """The socket's rules: the token, the allowlist, the caps, one action at a time, every action logged."""

    def __init__(self, host: Host, token: str, *, background: bool = True) -> None:
        self.host, self.token, self.background = host, token, background
        self.limits = Limits(host.store)
        self._busy = threading.Lock()

    def handle(self, raw: bytes, peer_uid: int | None) -> dict[str, Any]:
        if peer_uid != os.getuid():  # fails closed: an unreadable peer is refused too (desk review nit)
            return {"ok": False, "error": "refused"}
        try:
            request = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {"ok": False, "error": "bad request"}
        if not isinstance(request, dict) or not isinstance(request.get("token"), str) or not self.token \
                or not hmac.compare_digest(request["token"].encode(), self.token.encode()):
            return {"ok": False, "error": "refused"}
        if set(request) - {"token", "action", "params"}:
            return {"ok": False, "error": "bad request"}  # nothing a request says goes unchecked
        action = request.get("action")
        if isinstance(action, str) and action in CONNECTOR_READ:  # read-only: at once, no cap, no lock
            if request.get("params", {}) != {}:
                return {"ok": False, "error": "bad params", "words": "this read takes no parameters"}
            try:
                snapshot = CONNECTOR_READ[action](action, self.host.runner)
            except (Exception, SystemExit) as exc:  # the module's failure is an answer, even SystemExit (re-review nit)
                log(f"{action} failed: {type(exc).__name__}")
                return {"ok": False, "error": "failed"}
            if not isinstance(snapshot, dict):
                return {"ok": False, "error": "failed"}
            return {"ok": True, "snapshot": snapshot}
        if not isinstance(action, str) or action not in ACTIONS:
            log(f"refused an unknown action ({str(action)[:40]!r})")
            return {"ok": False, "error": "unknown action"}
        try:
            params = check_params(action, request.get("params", {}))
        except BadParam as exc:
            log(f"{action} refused: {exc}")  # the reason only, never the value (it may name a secret's path)
            return {"ok": False, "error": "bad params", "words": str(exc)}
        if action == "status":
            return {"ok": True, "snapshot": self.host.snapshot()}
        if action == "recheck":
            return {"ok": True, "snapshot": self.host.snapshot(fresh=True)}
        if action == "job-status":  # re-review S-D: a connector action's outcome, polled by its id
            job = self.host.store.read("jobs.json").get(params["job"])
            return {"ok": True, "job": job} if job else {"ok": False, "error": "unknown job"}
        if action in VPN_OPT_IN and not vpn_fixes_on():  # day 37 M1, #528 M-A and m1: before any reading or cap
            log(f"{action} refused: the VPN stack's fixes are off here ({VPN_FIXES_ENV})")
            return {"ok": False, "error": NOT_CONFIGURED,
                    "words": "Restarting or switching the VPN, downloads or fast starts from here is turned off on "
                             "this server."}
        if action in CONNECTOR and not connector_ready():  # before any cap: production says so and spends nothing
            # "not_configured": the code Connectors (#378) reads (contract test pins it); the words are for people
            return {"ok": False, "error": NOT_CONFIGURED, "words": "not set up here"}
        if action in NEEDS_BROKEN:
            try:
                broken = getattr(self.host, NEEDS_BROKEN[action])()
            except CantTell as exc:  # re-review blocker A: a reading not taken never restarts anything
                log(f"{action} refused: can't tell ({exc})")
                return {"ok": False, "error": "cant_tell", "words": "couldn't check it just now; try again in a minute"}
            if broken is None:
                log(f"{action} refused: the helper's own reading says it isn't broken")
                return {"ok": False, "error": "not broken", "words": "it looks fine now, so there's nothing to fix"}
        if not self._busy.acquire(blocking=False):
            return {"ok": False, "error": "busy", "words": "Another fix is still running. Try again in a minute."}
        try:
            with self.host.store.lock(wait=LOCK_WAIT):
                now = self.host.clock()
                refused = self.limits.refusal(action, now)
                if not refused:
                    self.limits.note(action, now)
        except Busy:
            self._busy.release()
            return {"ok": False, "error": "busy", "words": "Another fix is still running. Try again in a minute."}
        except (OSError, ValueError):
            self._busy.release()
            return {"ok": False, "error": "cant_tell", "words": "Couldn't check or save the repair limits."}
        except BaseException:
            self._busy.release()
            raise
        if refused:
            self._busy.release()
            log(f"{action} refused: {refused}")
            return {"ok": False, "error": "limited", "words": refused}
        log(f"{action} asked by the app")
        # Re-review S-D: a connector action (up to minutes) is a job: answered "accepted" with its id at once, its
        # outcome (connect: the DNS name) in job-status and in status's "jobs".
        job = secrets.token_hex(6) if action in CONNECTOR else None
        if job:
            self._job(job, action=action, state="running", started=now)
        if self.background:
            # Answered first: restarting the app ends the very connection that asked.
            threading.Thread(target=self._run, args=(action, now, params, job), daemon=True).start()
            return {"ok": True, "accepted": True, "words": ACTIONS[action][0], **({"job": job} if job else {})}
        return {**self._run(action, now, params, job), **({"job": job} if job else {})}

    def _job(self, job: str, **fields: Any) -> None:
        with self.host.store.lock():
            jobs = self.host.store.read("jobs.json")
            jobs[job] = {**jobs.get(job, {}), **fields}
            kept = sorted(jobs.items(), key=lambda kv: kv[1].get("started", 0))[-JOBS_KEPT:]
            self.host.store.write("jobs.json", dict(kept))

    def _run(self, action: str, now: float, params: dict[str, Any] | None = None,
             job: str | None = None) -> dict[str, Any]:
        ok, why = False, "failed"
        try:
            if self.background and not job:
                time.sleep(1.0)
            ok, why = self.host.restart(action, params or {})
            with self.host.store.lock():
                self.host.store.add_event(event("admin", action, ok, why, now))
            self.host._snapshot = None
            log(f"{action}: {why}")
            # The owner hears of every press too, so restarts nobody pressed (a compromised app) can't go unnoticed.
            self.host.runner.notify(f"Static: {ACTIONS[action][0]} (Fix it)",
                                    f"Settings → Health {ACTIONS[action][0]}: {why}.")
            return {"ok": ok, "accepted": True, "words": ACTIONS[action][0], "why": why}
        finally:
            if job:
                self._job(job, state="done" if ok else "failed", ok=ok, words=str(why)[:200],
                          finished=self.host.clock())
            self._busy.release()


def peer_uid(conn: socket.socket) -> int | None:
    try:
        creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    except OSError:
        return None
    return struct.unpack("3i", creds)[1]


def serve(helper: Helper, path: Path = SOCKET_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    if path.exists() or path.is_symlink():
        path.unlink()
    old = os.umask(0o177)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(path))
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    server.listen(8)
    log(f"listening on {path}")
    clients = threading.BoundedSemaphore(MAX_CLIENTS)
    while True:
        conn, _ = server.accept()
        if not clients.acquire(blocking=False):  # too many at once: closed unanswered, nothing measured or run
            conn.close()
            continue
        threading.Thread(target=_answer, args=(helper, conn, clients), daemon=True).start()


def _answer(helper: Helper, conn: socket.socket, clients: threading.BoundedSemaphore | None = None) -> None:
    try:
        _answer_one(helper, conn)
    finally:
        if clients is not None:
            clients.release()


def _answer_one(helper: Helper, conn: socket.socket) -> None:
    with conn:
        if peer_uid(conn) != os.getuid():  # day 32 fuzz: another uid is refused before a byte is read, whatever it sent
            with contextlib.suppress(OSError):
                conn.settimeout(10.0)
                conn.sendall(json.dumps({"ok": False, "error": "refused"}).encode() + b"\n")
            return
        deadline = time.monotonic() + REQUEST_DEADLINE  # the whole request, not each read (desk review nit)
        raw = b""
        try:
            while b"\n" not in raw and len(raw) <= MAX_REQUEST:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                conn.settimeout(left)
                chunk = conn.recv(512)
                if not chunk:
                    break
                raw += chunk
        except OSError:
            return
        if len(raw) > MAX_REQUEST:
            reply: dict[str, Any] = {"ok": False, "error": "bad request"}
        else:
            try:
                reply = helper.handle(raw.strip(), peer_uid(conn))
            except Exception as exc:  # noqa: BLE001 - one bad request never stops the helper
                log(f"error: {type(exc).__name__}")
                reply = {"ok": False, "error": "failed"}
        conn.settimeout(10.0)
        with contextlib.suppress(OSError):
            conn.sendall(json.dumps(reply).encode() + b"\n")


# ----- the watchdog: one engine, its rules in rules.json (docs/SELF-HEALING.md)
def internet_up(runner: Runner) -> bool:
    """The internet answers (two resolvers' HTTPS ports, by address: no DNS): a restart can only help then."""
    return runner.reachable("1.1.1.1", 443) or runner.reachable("9.9.9.9", 443)


class Reading:
    """One watchdog run's measurements, each taken at most once however many rules read it."""

    def __init__(self, host: Host) -> None:
        self.host, self._seen = host, {}  # type: ignore[var-annotated]

    def get(self, name: str) -> Any:
        if name not in self._seen:
            self._seen[name] = getattr(self.host, name)()
        return self._seen[name]

    def get_flag(self, name: str) -> bool:
        return bool(self._seen.get(f"flag:{name}"))

    def set_flag(self, name: str) -> None:
        self._seen[f"flag:{name}"] = True

    def mount_blocked(self, name: str) -> str | None:
        key = f"mount:{name}"
        if key not in self._seen:
            self._seen[key] = self.host.mount_blocked(name)
        return self._seen[key]  # type: ignore[no-any-return]

    def unit(self, unit: str) -> str:
        key = f"unit:{unit}"
        if key not in self._seen:
            _, out = self.host.runner.run(["systemctl", "--user", "show", unit, "-p", "ActiveState"], timeout=10)
            props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
            self._seen[key] = props.get("ActiveState") or None
        return self._seen[key]  # type: ignore[no-any-return]


def _gb(n: int | None) -> float | None:
    return None if n is None else n / 1024**3


def _read_small(path: Path, limit: int) -> str:
    """At most ``limit`` bytes of a regular file, never through a link and never blocking (#541 review 2: the app's
    container writes that folder; a FIFO or a link to /dev/zero must not hang a run that holds the state lock)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
        return os.read(fd, limit).decode("utf-8", "replace")
    finally:
        os.close(fd)


def _running_since(r: Reading, name: str) -> float | None:
    """When ``name`` started, while it runs; None otherwise or when Docker didn't say."""
    c = r.get("containers")[name]
    return c["since"] if c["status"] == "running" else None


def _qbit_no_network(found: dict[str, Any] | None) -> bool | None:
    """deployment/qbit-watchdog's test: 0 DHT nodes and not "connected". None: the app couldn't tell (no fresh file,
    or qBittorrent didn't answer it)."""
    if not found or found.get("dht") is None or found.get("conn") is None:
        return None
    return found["dht"] == 0 and found["conn"] != "connected"


def _vpn_tunnel_new_s(r: Reading) -> float | None:
    """Seconds since the VPN's latest new tunnel, while qBittorrent hasn't restarted since (once per tunnel)."""
    last, since = r.get("vpn_tunnel").get("last_change"), _running_since(r, QBIT)
    if last is None or since is None or last <= since:
        return None
    return r.host.clock() - last


def _bitmagnet(r: Reading) -> str | None:
    """Both containers running confirms recovery. An uninstalled pair or unanswered inspect cannot."""
    found = r.get("containers")
    db, app = found[BITMAGNET_DB]["status"], found[BITMAGNET]["status"]
    if "unknown" in (db, app) or db == app == "missing":
        return None
    return "running" if db == app == "running" else "down"


def _qbit_orphaned(r: Reading) -> bool | None:
    """qBittorrent started before the Gluetun that runs now: it kept the old container's network namespace, which has
    no network at all (deployment/qbit-watchdog, day 31). None while either start time is unknown."""
    qbit, gluetun = _running_since(r, QBIT), _running_since(r, GLUETUN)
    return None if qbit is None or gluetun is None else qbit < gluetun


# What a rule may measure, by name, and the guards it may name. Each signal returns a value, or None (no answer: the
# condition's "missing" says whether that counts as bad). A rule names only these; it can't name a command.
SIGNALS: dict[str, Callable[[Reading, dict[str, Any]], Any]] = {
    "tunnel_connections": lambda r, c: r.get("tunnel")["connections"],
    "docker_free_gb": lambda r, c: _gb((r.get("docker_disk") or (None,))[0]),
    "build_cache_gb": lambda r, c: _gb(r.get("build_cache")),
    "container_health": lambda r, c: r.get("containers")[c["container"]]["health"],
    "container_status": lambda r, c: r.get("containers")[c["container"]]["status"],
    "unit_state": lambda r, c: r.unit(c["unit"]),
    # Day 31: seconds to the first MB through the public door and through the tailnet door (Host.door_probe)
    "public_first_mb_s": lambda r, c: r.get("door_probe").get("public"),
    "tailnet_first_mb_s": lambda r, c: r.get("door_probe").get("tailnet"),
    # Day 31: "ready" | "waiting" | "unreadable" | "fine" (Host.mount_blocked), one of STARTABLE
    "mount_blocked": lambda r, c: r.mount_blocked(c["container"]),
    # Day 37: new VPN tunnels in the last hour (Host.vpn_tunnel; None while it can't tell)
    "vpn_tunnel_changes_1h": lambda r, c: r.get("vpn_tunnel")["changes_1h"],
    # Day 37 (b): qBittorrent's watchdog (QBIT_ACTION)
    "qbit_no_network": lambda r, c: _qbit_no_network(r.get("qbit_sample")),
    "qbit_up_s": lambda r, c: None if _running_since(r, QBIT) is None else r.host.clock() - _running_since(r, QBIT),
    "vpn_tunnel_new_s": lambda r, c: _vpn_tunnel_new_s(r),
    "qbit_orphaned": lambda r, c: _qbit_orphaned(r),
    # Day 39: the cold-boot self-heal (deployment/boot-heal) and Bitmagnet's two containers
    "boot_heal": lambda r, c: r.get("boot_heal"),
    "bitmagnet": lambda r, c: _bitmagnet(r),
}
GUARDS: dict[str, Callable[[Reading], bool]] = {
    # Stopped on purpose, or failed (systemd's Restart=on-failure has it): not the watchdog's to start.
    "tunnel_active": lambda r: r.get("tunnel")["active"] == "active",
    "tunnel_settled": lambda r: r.get("tunnel")["since"] is None
    or r.host.clock() - r.get("tunnel")["since"] >= TUNNEL_SETTLE,
    # The internet answers: otherwise a restart can't help.
    "internet_up": lambda r: internet_up(r.host.runner),
    # Nobody away from home is mid-request through the tunnel (a slow tunnel still works: never cut a viewer off it)
    "tunnel_idle": lambda r: tunnel_requests(r.host.runner.get(TUNNEL_METRICS)) == 0,
    # #382 review S3: no outside request across the whole span (the gauge above is one sample), and nobody watching
    "tunnel_quiet": lambda r: r.host.tunnel_quiet(),
    "nobody_watching": lambda r: r.host.nobody_watching(),
    # Day 31: Gluetun runs and is healthy (qBittorrent lives in its network namespace)
    "vpn_healthy": lambda r: r.get("containers")[GLUETUN]["status"] == "running"
    and r.get("containers")[GLUETUN]["health"] == "healthy",
    # Day 37 (b): qBittorrent's watchdog. The VPN fixes are on (helper.env); deployment/qbit-watchdog's timer stands
    # aside (the one-runner handshake); qBittorrent's own egress works (only possible through the VPN).
    "vpn_fixes_on": lambda r: vpn_fixes_on(),
    "qbit_timer_retired": lambda r: r.host.qbit_timer_stands_aside(r.unit(QBIT_TIMER)),
    "qbit_egress": lambda r: bool(r.get("qbit_egress")),
}
OPS: dict[str, Callable[[Any, Any], bool]] = {
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
}
RULE_KEYS = {"name", "about", "evidence", "when", "only_if", "requires", "checks", "span", "action", "cooldown",
             "per_hour", "per_day", "container", "why", "title", "alert", "gave_up_title", "gave_up_alert",
             "recovered_title", "recovered_alert"}
PER_DAY_MAX = 3  # day 31: a rule's optional per_day cap (start-exited-container: 3 a day, lead decision 2026-12-04)
# Day 37 (desk review of fbcebcbc, minor 2): a daily cap per watchdog ACTION, across every rule that names it. A
# Cloudflare outage with the internet up reads as "no connection" all day: outside-access alone (cool-down 15 min,
# 2 an hour) could restart the tunnel ~48 times. Past this the watchdog says once that it stopped until tomorrow.
ACTION_PER_DAY = {"restart-outside-access": 6, "prune-build-cache": 4, "start-exited-container": 9,
                  QBIT_ACTION: 6}  # deployment/qbit-watchdog's DAY_CAP (#390 review S1)


def _named(value: Any, known: Any) -> bool:
    """``value`` is a string in ``known``. A list or an object where a name belongs is simply unknown, never a
    TypeError (#528 r2 review nit: ``"container": [...]`` raised "unhashable" past main's ValueError)."""
    return isinstance(value, str) and value in known


def rule_errors(rules: Any) -> list[str]:
    """What is wrong with a rules file (empty: it may run). A bad file runs no rule at all."""
    if not isinstance(rules, list) or not rules:
        return ["the rules file must be a non-empty list"]
    errors, names = [], set()
    started: set[Any] = set()  # #528 review m3: one start rule per container, so its caps are the container's
    for i, rule in enumerate(rules):
        where = f"rule {i + 1}"
        if not isinstance(rule, dict):
            errors.append(f"{where}: not an object")
            continue
        where = f"rule {rule.get('name', i + 1)!r}"
        errors += [f"{where}: unknown key {k!r}" for k in sorted(set(rule) - RULE_KEYS)]
        if not isinstance(rule.get("name"), str) or not re.fullmatch(r"[a-z0-9-]{1,40}", rule["name"]) \
                or rule["name"] in names:
            errors.append(f"{where}: needs a unique name of a-z, 0-9 and -")
        if isinstance(rule.get("name"), str):
            names.add(rule["name"])
        action = rule.get("action")
        if not _named(action, WATCHDOG_ACTIONS):  # never a VPN-stack restart, a connector or the app (desk review B1)
            errors.append(f"{where}: the action must be one of {', '.join(WATCHDOG_ACTIONS)}")
        conditions = rule.get("when")
        if not isinstance(conditions, list) or not conditions:
            errors.append(f"{where}: 'when' needs at least one condition")
            conditions = []
        for cond in conditions:
            if not isinstance(cond, dict) or not _named(cond.get("signal"), SIGNALS) \
                    or not _named(cond.get("op"), OPS) or "value" not in cond \
                    or not _named(cond.get("missing", "ok"), ("ok", "bad")):
                errors.append(f"{where}: a condition needs a known signal, op and value")
            elif cond["signal"].startswith("container_") and not _named(cond.get("container"), CONTAINERS):
                errors.append(f"{where}: a container condition needs one of the known containers")
            elif cond["signal"] == "unit_state" and not _named(cond.get("unit"), UNITS):
                errors.append(f"{where}: a unit condition needs one of the known units")
            elif cond["signal"] == "mount_blocked" and not _named(cond.get("container"), STARTABLE):
                errors.append(f"{where}: a mount_blocked condition needs the app, qBittorrent or the engine")
        for key in ("only_if", "requires"):
            guards = rule.get(key, [])
            if not isinstance(guards, list) or any(not _named(g, GUARDS) for g in guards):
                errors.append(f"{where}: unknown guard in {key}")
        for key, low in (("checks", 1), ("span", 0), ("cooldown", 60), ("per_hour", 1)):
            if not isinstance(rule.get(key), int | float) or rule[key] < low:
                errors.append(f"{where}: {key} must be a number of at least {low}")
        if isinstance(rule.get("per_hour"), int | float) and rule["per_hour"] > 6:
            errors.append(f"{where}: per_hour may be at most 6")
        if "per_day" in rule and (not isinstance(rule["per_day"], int) or not 1 <= rule["per_day"] <= PER_DAY_MAX):
            errors.append(f"{where}: per_day must be a whole number from 1 to {PER_DAY_MAX}")
        if action == "start-exited-container" and not isinstance(rule.get("per_day"), int):
            errors.append(f"{where}: start-exited-container needs a per_day cap")
        if action == "start-exited-container" and (
                not _named(rule.get("container"), STARTABLE)
                or any(c.get("container") != rule.get("container") for c in conditions
                       if isinstance(c, dict) and c.get("signal") == "mount_blocked")):
            errors.append(f"{where}: start-exited-container needs its container (the app, qBittorrent or the engine), "
                          "the same as its mount_blocked condition's")
        if action == "start-exited-container" and _named(rule.get("container"), started):
            errors.append(f"{where}: another rule starts {rule.get('container')} already (one start rule each)")
        if action == "start-exited-container" and isinstance(rule.get("container"), str):
            started.add(rule["container"])
        if action == "start-exited-container" and _named(rule.get("container"), IN_VPN_NETNS) \
                and "vpn_healthy" not in (rule.get("requires") if isinstance(rule.get("requires"), list) else []):
            errors.append(f"{where}: a container in the VPN's network starts only with requires vpn_healthy")
        if action == QBIT_ACTION:
            errors += _qbit_rule_errors(where, rule, conditions)
        if "container" in rule and action != "start-exited-container":
            errors.append(f"{where}: only start-exited-container takes a container")
        for key in ("why", "title", "alert", "gave_up_title", "gave_up_alert"):
            if not isinstance(rule.get(key), str) or not rule[key]:
                errors.append(f"{where}: needs its {key} text")
        # Day 34: an alert-only rule may say once that it is fine again (both texts, or neither)
        recovered = [k for k in ("recovered_title", "recovered_alert") if k in rule]
        if recovered and (action not in WATCH_ONLY or len(recovered) != 2
                          or not all(isinstance(rule[k], str) and rule[k] for k in recovered)):
            errors.append(f"{where}: recovered_title and recovered_alert go together, on an alert-only rule")
    return errors


def _qbit_rule_errors(where: str, rule: dict[str, Any], conditions: list[Any]) -> list[str]:
    """Day 37 (b): a rule restarting qBittorrent carries its guards, whatever else it says: only with the VPN fixes on
    and the timer standing aside, only with Gluetun healthy, and only once qBittorrent's own egress works, except for
    the orphaned case (qBittorrent in a gone Gluetun's network can't reach anything; the timer didn't ask either)."""
    def names(key: str) -> set[str]:
        found = rule.get(key)
        return {g for g in found if isinstance(g, str)} if isinstance(found, list) else set()

    orphaned = any(isinstance(c, dict) and c.get("signal") == "qbit_orphaned" and c.get("op") == "=="
                   and c.get("value") is True for c in conditions)
    errors = []
    if not {"vpn_fixes_on", "qbit_timer_retired"} <= names("only_if"):
        errors.append(f"{where}: {QBIT_ACTION} needs only_if vpn_fixes_on and qbit_timer_retired")
    if not ({"vpn_healthy"} if orphaned else {"vpn_healthy", "qbit_egress"}) <= names("requires"):
        errors.append(f"{where}: {QBIT_ACTION} needs requires vpn_healthy and qbit_egress (vpn_healthy alone only "
                      "for qbit_orphaned)")
    if not any(isinstance(c, dict) and c.get("signal") == "qbit_up_s" and c.get("op") == ">="
               and isinstance(c.get("value"), int | float) and c["value"] >= 300 for c in conditions):
        errors.append(f"{where}: {QBIT_ACTION} needs qbit_up_s >= 300 (never twice in five minutes, whoever restarted)")
    return errors


def load_rules(path: Path = RULES_FILE) -> list[dict[str, Any]]:
    try:
        rules = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"can't read {path}: {type(exc).__name__}") from None
    errors = rule_errors(rules)
    if errors:
        raise ValueError("; ".join(errors[:5]))
    return rules


def _eval(reading: Reading, cond: dict[str, Any]) -> tuple[bool, bool]:
    """Evaluate one condition: ``(holds, missing)``."""
    value = SIGNALS[cond["signal"]](reading, cond)
    if value is None:
        return cond.get("missing", "ok") == "bad", True
    try:
        return OPS[cond["op"]](value, cond["value"]), False
    except TypeError:
        return False, False


def _holds(reading: Reading, cond: dict[str, Any]) -> bool:
    return _eval(reading, cond)[0]


def _say(text: str, **values: Any) -> str:
    try:
        return text.format(**values)
    except (KeyError, IndexError, ValueError):
        return text


def run_rule(host: Host, reading: Reading, rule: dict[str, Any], st: dict[str, Any], now: float,
             save: Callable[[], None] = lambda: None, dry: bool = False,
             day_log: dict[str, list[float]] | None = None) -> str:
    """One rule, one check: "ok", "counting", "off:GUARD", "waiting:GUARD", "cooldown", "capped", "capped-day",
    "acted", "failed". ``dry`` (``watchdog --dry-run``): the same evaluation on a copy of the state, nothing run,
    sent or saved; where it would act it answers "would:ACTION". ``day_log``: each action's times in the last day,
    across rules (ACTION_PER_DAY)."""
    name = rule["name"]
    if dry:
        host = host if isinstance(host, _DryHost) else _DryHost(host)  # type: ignore[assignment]
        save = lambda: None  # noqa: E731
    for guard in rule.get("only_if", []):
        if not GUARDS[guard](reading):
            st.update(bad=0, first_bad=None)
            return f"off:{guard}"
    missing = False
    for cond in rule["when"]:  # in order: a cheap first condition spares the rest
        holds, is_missing = _eval(reading, cond)
        if not holds:
            missing = is_missing
            break
    else:
        holds = True
    if not holds:
        if missing:  # unreadable/stale signal: don't claim recovery, keep alerting state until a real reading clears it
            if st.get("bad"):
                log(f"{name}: no reading")
            st.update(bad=0, first_bad=None)
            return "ok"
        recovered = bool(st.get("alerting") and rule.get("recovered_alert"))
        if st.get("bad") or recovered:
            log(f"{name}: fine again")
        st.update(bad=0, first_bad=None, gave_up=None, alerting=None)
        if recovered:  # day 34: save before notifying so a crash can't double-send "working again"
            save()
            host.runner.notify(rule["recovered_title"], rule["recovered_alert"])
        return "ok"
    if rule["checks"] > 1:
        # Only an announced, still open alert may retain evidence across missed ticks. Before last_bad
        # existed, first_bad was the only observation time persisted for that streak. Never infer an open
        # incident from a previous action: a healthy reading clears alerting but preserves the cooldown.
        reminder = rule["action"] in WATCH_ONLY and st.get("alerting")
        previous = st.get("last_bad", st.get("first_bad") if reminder else None)
        gap = now - previous if previous is not None else None
        if not st.get("bad") or gap is None or gap < 0 or (gap > MAX_CHECK_GAP and not reminder):
            # Expire evidence only. Cooldowns, action histories and outstanding alerts survive a clock jump.
            st.update(bad=0, first_bad=None)
        elif gap < MIN_CHECK_GAP:
            return "counting"
        if any(c["signal"] == "qbit_no_network" for c in rule["when"]):
            # One app report stays readable for 150 s, long enough to fool three successive checks.
            sample = reading.get("qbit_sample")
            if not sample or (st["bad"] and sample["at"] <= st.get("report_at", 0)):
                return "counting"
            st["report_at"] = sample["at"]
        st["last_bad"] = now
    if not st.get("bad"):
        st["first_bad"] = now
    st["bad"] = int(st.get("bad") or 0) + 1
    log(f"{name}: bad ({st['bad']}/{rule['checks']})")
    if st["bad"] < rule["checks"] or now - st["first_bad"] < rule["span"]:
        return "counting"
    for guard in rule.get("requires", []):
        if not GUARDS[guard](reading):
            log(f"{name}: waiting, {guard} doesn't hold")
            return f"waiting:{guard}"
    acted = [t for t in st.get("acted", []) if now - float(t) < 3600]
    if now - float(st.get("last") or 0) < rule["cooldown"]:
        # #382 review S4: with a cool-down of an hour or more the hourly cap is never reached, so "still bad after
        # acting" is said here instead: once, when the rule is fully bad again inside its cool-down
        # (not for an alert-only rule: its own alert repeats after the cool-down)
        if (rule["action"] not in WATCH_ONLY and rule["cooldown"] * rule["per_hour"] >= 3600 and st.get("acted")
                and not st.get("gave_up")):
            st["gave_up"] = now
            host.runner.notify(rule["gave_up_title"], _say(rule["gave_up_alert"], per_hour=rule["per_hour"]))
        return "cooldown"
    day = [t for t in st.get("acted_day", []) if now - float(t) < 86400]
    if len(acted) >= rule["per_hour"] or ("per_day" in rule and len(day) >= rule["per_day"]):
        if not st.get("gave_up"):
            st["gave_up"] = now
            host.runner.notify(rule["gave_up_title"], _say(rule["gave_up_alert"], per_hour=rule["per_hour"]))
        return "capped"
    action = rule["action"]
    if action in ACTION_PER_DAY and day_log is not None:
        today = len([t for t in day_log.get(action, []) if now - float(t) < 86400])
        if action == QBIT_ACTION:  # #541 r2 nit: the timer's restarts count too (its list holds both runners')
            today = max(today, host.qbit_restarts_today())
        if today >= ACTION_PER_DAY[action]:
            if not st.get("gave_up_day"):
                st["gave_up_day"] = now
                host.runner.notify(rule["gave_up_title"],
                                   f"The watchdog has done this {today} times today, so it has stopped trying "
                                   "until tomorrow. Settings → Health still has Fix it.")
            return "capped-day"
        st["gave_up_day"] = None
    if action == QBIT_ACTION:  # day 37 (b): one restart a run, whichever rule asks first (the reading predates it)
        if reading.get_flag(f"acted:{action}"):
            return "cooldown"
        reading.set_flag(f"acted:{action}")
    if dry:
        return f"would:{action}"
    limits = Limits(host.store)  # re-review S-C: only the rule's own caps; presses never use up the watchdog's slots
    minutes = max(1, int(now - st["first_bad"]) // 60)
    # Noted before acting and saved at once (desk review S1): a run killed mid-action has still spent its cool-down.
    # gave_up cleared: a later cap window (still bad) alerts once more (re-review S-C: one alert per cap window)
    st.update(bad=0, first_bad=None, acted=[*acted, now], last=now, gave_up=None,
              **({"acted_day": [*day, now]} if "per_day" in rule else {}),
              **({"alerting": True} if action in WATCH_ONLY else {}))
    if day_log is not None and action in ACTION_PER_DAY:
        day_log[action] = [*(t for t in day_log.get(action, []) if now - float(t) < 86400), now]
    save()
    if rule["action"] not in WATCH_ONLY:
        limits.note(rule["action"], now, counted=False)  # a press waits its cool-down; the presses' count is theirs
    params = {"container": rule["container"]} if "container" in rule else None  # review S1: its own container only
    ok, why = (True, "alerted") if rule["action"] in WATCH_ONLY else host.restart(rule["action"], params)
    host.store.add_event({**event("watchdog", rule["action"], ok, _say(rule["why"], minutes=minutes) if ok else why,
                                  now), "rule": name})
    host._snapshot = None
    log(f"{name}: {rule['action']} after {minutes} min: {why}")
    host.runner.notify(rule["title"] if ok else f"{rule['title']} (failed)",
                       _say(rule["alert"], minutes=minutes) + ("" if ok else f" It failed: {why}."))
    return "acted" if ok else "failed"


class _DryRunner:
    """The runner for ``--dry-run``: only the reads below pass through; every other command is refused (and
    recorded), so a dry run can never restart, start, stop, prune, remove, pull, exec or phone (#528 r2 review: an
    allowlist of reads, not a list of known changes)."""

    READS = (["docker", "inspect"], ["docker", "image", "inspect"], ["docker", "image", "ls"], ["docker", "ps"],
             ["docker", "system", "df"], ["systemctl", "--user", "show"], ["tailscale", "status", "--json"])
    PASS = ("get", "reachable", "disk")  # cloudflared's loopback metrics, the internet check's TCP connect, statvfs

    def __init__(self, real: Any, probe: dict[str, Any] | None = None) -> None:
        self.real, self.refused = real, []  # type: ignore[var-annotated]
        self.probe = probe or {}  # the last saved first-MB probe: a dry run never fetches through a door

    def first_mb(self, base: str) -> float | None:
        """#528 review M-B: never a real download; the last saved figure for that door stands in (None: none saved)."""
        self.refused.append(["first_mb", base])
        value = self.probe.get("public" if base == PUBLIC_URL else "tailnet")
        return float(value) if isinstance(value, int | float) else None

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if not any(argv[:len(c)] == c for c in self.READS):
            self.refused.append(list(argv))
            return 125, "dry run"
        return self.real.run(argv, timeout)

    def notify(self, title: str, text: str) -> None:
        self.refused.append(["notify", title])

    def __getattr__(self, name: str) -> Any:  # only the reading methods; anything else is an AttributeError
        if name in self.PASS:
            return getattr(self.real, name)
        raise AttributeError(name)


class _DryHost(Host):
    """``--dry-run``'s Host (#528 review M-B): a real Host over a _DryRunner and a throwaway copy of the state, so
    every measurement that saves something (probe.json, requests.json, disk.json, cleanup.json) saves it in the copy,
    never in the helper's folder; restart() never acts (belt and braces)."""

    def restart(self, action: str, params: dict[str, Any] | None = None) -> tuple[bool, str]:
        return False, "dry run"


def _state_copy(store: Store, into: Path) -> None:
    """The state's regular files, copied under the state lock (so never half-way through the timer's write). No lock
    file yet (nothing has run here): copy without it rather than make one (#528 r2 review nit). Every save is a
    rename, so a file is never read half-written either way."""
    try:
        held = store.lock(create=False)
    except FileNotFoundError:
        held = contextlib.nullcontext()
    with held:
        for entry in os.scandir(store.root):
            if entry.is_file(follow_symlinks=False) and entry.name != "lock":
                shutil.copy2(entry.path, into / entry.name)


def clean_up_plan(host: Host) -> dict[str, Any]:
    """What Clean up would remove now, by exact path and tag, measured as the press would (day 37: the desk's check
    before lifting its hold). Read-only: Docker's reads only (_DryRunner), and nothing saved in the helper's state."""
    refused = clean_roots_refusal()
    if refused:
        return {"refused": refused}
    with tempfile.TemporaryDirectory(prefix="clearstream-helper-dry-") as scratch:
        runner = _DryRunner(host.runner)
        dry = _DryHost(runner, Store(Path(scratch)), clock=host.clock, monotonic=host.monotonic)
        return {"folders": [{"path": str(path), "bytes": size, "marked": _plan_marked(path)}
                            for path, size in dry._stale_folders()],
                "images": [{"tags": tags, "bytes": size} for tags, size in dry._stale_images()],
                "left_alone": dry.left_alone(),  # the lead: what matches by name but isn't Clean up's, and why
                "build_cache": True,  # a real press also runs docker builder prune --filter until=48h (marker review)
                "refused_commands": runner.refused}


def _plan_marked(path: Path) -> bool:
    """The plan's "marked": the very check Clean up makes (marker review nit: is_file() was true for every one)."""
    try:
        return Host._marked(path, os.lstat(path))
    except OSError:
        return False


def watchdog(host: Host, rules: list[dict[str, Any]] | None = None, dry: bool = False) -> dict[str, str]:
    """One check of every rule (clearstream-watchdog.timer, every minute). Returns each rule's outcome. ``dry``: what
    it WOULD do, from the saved state, without acting, alerting or saving (``watchdog --dry-run``)."""
    rules = load_rules() if rules is None else rules
    if dry:
        with tempfile.TemporaryDirectory(prefix="clearstream-helper-dry-") as scratch:
            _state_copy(host.store, Path(scratch))
            copy = Store(Path(scratch))
            runner = host.runner if isinstance(host.runner, _DryRunner) else _DryRunner(host.runner)
            runner.probe = copy.read("probe.json")
            dry_host = _DryHost(runner, copy, clock=host.clock, monotonic=host.monotonic)
            state = copy.budget("watchdog.json")
            day_log = copy.budget("limits.json").get("watchdog_day") or {}
            now, reading, out = host.clock(), Reading(dry_host), {}
            for rule in rules:
                try:
                    out[rule["name"]] = run_rule(dry_host, reading, rule, state.setdefault(rule["name"], {}), now,
                                                 dry=True, day_log=day_log)
                except Exception as exc:  # noqa: BLE001
                    out[rule["name"]] = f"error {type(exc).__name__}"
        return out
    store = host.store
    out = {}
    with store.lock():
        now, reading = host.clock(), Reading(host)
        state = store.budget("watchdog.json")
        limits = store.budget("limits.json")
        day_log = limits.get("watchdog_day", {})
        if any(rule.get("action") == QBIT_ACTION for rule in rules) and host.helper_can_watch_qbit():
            host.mark_helper_owns()  # the one-runner handshake (deployment/qbit-watchdog stands aside)

        def save_all() -> None:
            store.write("watchdog.json", state)
            data = store.budget("limits.json")
            data["watchdog_day"] = day_log
            store.write("limits.json", data)

        for rule in rules:
            st = state.setdefault(rule["name"], {})
            try:
                out[rule["name"]] = run_rule(host, reading, rule, st, now, save=save_all, day_log=day_log)
            except Exception as exc:  # noqa: BLE001 - one rule's failure never stops the others
                log(f"{rule['name']}: error {type(exc).__name__}")
                out[rule["name"]] = "error"
            save_all()
    return out


def read_token(path: Path = TOKEN_FILE) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["serve", "watchdog", "status", "clean-up-plan"])
    parser.add_argument("--dry-run", action="store_true",
                        help="watchdog only: evaluate every rule from the saved state and print what it WOULD do; "
                             "nothing is run, sent or saved")
    args = parser.parse_args(argv)
    host = Host()
    added = load_connector_actions()
    if added and not args.dry_run and args.command != "clean-up-plan":  # their stdout is JSON only (marker review)
        log(f"connector actions: {', '.join(added)} ({'on' if connector_ready() else 'not set up here'})")
    if args.command == "serve":
        token = read_token()
        if len(token) < 32:
            log(f"no token in {TOKEN_FILE} (run install.sh); not serving")
            return 2
        serve(Helper(host, token))
    elif args.command == "watchdog":
        try:
            rules = load_rules()
        except ValueError as exc:
            log(f"watchdog: no rule runs: {exc}")
            return 2
        if args.dry_run:
            import contextlib

            with contextlib.redirect_stdout(sys.stderr):  # any log line while measuring; stdout is the JSON only
                outcomes = watchdog(host, rules, dry=True)
            for rule, outcome in outcomes.items():
                print(json.dumps({"rule": rule, "outcome": outcome,
                                  "would_act": outcome.startswith("would:")}))
            return 0
        log("watchdog: " + ", ".join(f"{k} {v}" for k, v in watchdog(host, rules).items()))
    elif args.command == "clean-up-plan":
        import contextlib

        try:  # #547 review nit 1: stdout is the JSON only, an error included
            with contextlib.redirect_stdout(sys.stderr):
                plan: dict[str, Any] = clean_up_plan(host)
        except Exception as exc:  # noqa: BLE001 - the desk parses stdout; the traceback goes to stderr
            import traceback

            traceback.print_exc()
            print(json.dumps({"error": type(exc).__name__}))
            return 1
        print(json.dumps(plan, indent=2))
    else:
        print(json.dumps(host.snapshot(fresh=True), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
