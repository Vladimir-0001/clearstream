#!/usr/bin/env python3
"""Remove Clearstream's own old, untagged images after an update, keeping the newest few as rollbacks (day 31).

Why (docs/OPERATIONS.md "What Clearstream looks after by itself"): each `docker compose up -d --build` moves the
image's tag to the new build and leaves the old one untagged. Nothing removes it, so an install that updates
every week fills its system disk in months, and a full system disk fails the app's database writes.

What goes: only images whose `org.opencontainers.image.title` label is Clearstream's (the app or the opening engine)
**and** that carry no tag at all. It keeps every image a container uses (running or stopped), and besides those the
newest KEEP (2) per kind by creation time as rollbacks. It runs `docker rmi ID`, never forced. A tagged image (a
rollback tag, a test image, anything someone named) is never touched: that is the Health page's Clean up press
(#382). If Docker's lists can't be read, nothing is removed.

``--rollbacks N`` (the safe update, deployment/safe-update.py; docs/OPERATIONS.md "Updating safely") also removes the
safe update's own ``rollback-<UTC>-<rev>`` tags of Clearstream images beyond the newest N per repository, by the time
in the tag, never one a container uses. Only that exact tag shape: production's ``before-*`` tags and every other name
stay. Without it (production's app-update.sh), no tag is touched.

    prune-images.py [--keep N] [--rollbacks N] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Sequence

TITLES = ("Clearstream NAS", "Clearstream opening engine")
KEEP = 2
ROLLBACK_TAG = re.compile(r"rollback-(\d{8}T\d{6}Z)-[0-9a-f]{7,12}")  # safe-update.py's TAG_RE

Runner = Callable[[Sequence[str]], str]


def docker(args: Sequence[str]) -> str:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True,  # noqa: S603, S607
                          timeout=120).stdout


def plan(run: Runner, keep: int = KEEP) -> list[str]:
    """The image ids to remove, oldest first. Raises on any unreadable list (then nothing is removed)."""
    used = set()
    containers = run(["ps", "-aq", "--no-trunc"]).split()
    if containers:
        used = {line.strip() for line in run(["inspect", "-f", "{{.Image}}", *containers]).splitlines() if line.strip()}
    ids = run(["images", "-q", "--no-trunc", "--filter", "dangling=true"]).split()
    if not ids:
        return []
    found = json.loads(run(["image", "inspect", *dict.fromkeys(ids)]))
    ours = [i for i in found
            if ((i.get("Config") or {}).get("Labels") or {}).get("org.opencontainers.image.title") in TITLES
            and not i.get("RepoTags")]
    remove = []
    for title in TITLES:
        spare = sorted((i for i in ours if i["Config"]["Labels"]["org.opencontainers.image.title"] == title
                        and i["Id"] not in used), key=lambda i: i.get("Created", ""), reverse=True)
        remove += [i["Id"] for i in spare[keep:]]  # images in use never count against the rollbacks
    return sorted(remove, key=lambda i: next(x.get("Created", "") for x in ours if x["Id"] == i))


def rollback_plan(run: Runner, keep: int, protect: frozenset[str] = frozenset()) -> list[str]:
    """The ``repo:rollback-*`` tags to remove, oldest first: beyond the newest ``keep`` per repository, Clearstream's
    images only, never one a container uses. Raises on any unreadable list (then nothing is removed)."""
    used = set()
    containers = run(["ps", "-aq", "--no-trunc"]).split()
    if containers:
        used = {line.strip() for line in run(["inspect", "-f", "{{.Image}}", *containers]).splitlines() if line.strip()}
    tags: dict[str, list[tuple[str, str, str]]] = {}  # repo -> (stamp, ref, image id)
    names: dict[str, int] = {}  # image id -> how many repo:tag names it has
    for line in run(["images", "--no-trunc", "--format", "{{.Repository}}\t{{.Tag}}\t{{.ID}}"]).splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[1] != "<none>":
            names[parts[2]] = names.get(parts[2], 0) + 1
        if len(parts) == 3 and (m := ROLLBACK_TAG.fullmatch(parts[1])):
            tags.setdefault(parts[0], []).append((m.group(1), f"{parts[0]}:{parts[1]}", parts[2]))
    if not tags:
        return []
    ids = sorted({i for found in tags.values() for _, _, i in found})
    titles = {i["Id"]: ((i.get("Config") or {}).get("Labels") or {}).get("org.opencontainers.image.title")
              for i in json.loads(run(["image", "inspect", *ids]))}
    remove = []
    for found in tags.values():
        # protect (#404 review S7): the tag the next undo needs, kept whatever its age, and not counted
        ours = sorted((t for t in found if titles.get(t[2]) in TITLES and t[1] not in protect), reverse=True)
        # An image a container uses keeps its last name; a second name of it is only a name (the Jetson run: the
        # running image had its own tag and two rollback tags, and the third stayed)
        remove += [t for t in ours[keep:] if t[2] not in used or names.get(t[2], 0) > 1]
    return [ref for _, ref, _ in sorted(remove)]


def main(argv: Sequence[str] | None = None, run: Runner = docker) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--keep", type=int, default=KEEP, help="untagged rollback images to keep per kind (default 2)")
    ap.add_argument("--rollbacks", type=int, default=None, metavar="N",
                    help="also keep only the newest N safe-update rollback tags per repository (default: touch none)")
    ap.add_argument("--protect", action="append", default=[], metavar="REPO:TAG",
                    help="a rollback tag never removed (the safe update's: what the next undo needs)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.rollbacks is not None:  # first: an image whose last rollback tag goes is then untagged, and pruned below
        try:
            refs = rollback_plan(run, max(1, a.rollbacks), frozenset(a.protect))
        except (subprocess.SubprocessError, OSError, ValueError, KeyError) as exc:
            print(f"prune-images: the rollback tags couldn't be read ({type(exc).__name__}); none removed",
                  file=sys.stderr)
            refs = []
        for ref in refs:
            if a.dry_run:
                print(f"would remove the rollback tag {ref}")
                continue
            try:
                run(["rmi", ref])  # the tag; the image too once nothing else names or uses it (never forced)
                print(f"prune-images: removed the old rollback {ref}")
            except subprocess.SubprocessError:
                print(f"prune-images: kept {ref} (Docker refused to remove it)", file=sys.stderr)
    try:
        ids = plan(run, max(0, a.keep))
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as exc:
        print(f"prune-images: Docker's image list couldn't be read ({type(exc).__name__}); nothing removed",
              file=sys.stderr)
        return 0
    removed = 0
    for image in ids:
        if a.dry_run:
            print(f"would remove {image[:19]}")
            continue
        try:
            run(["rmi", image])
            removed += 1
        except subprocess.SubprocessError:
            print(f"prune-images: kept {image[:19]} (Docker refused to remove it)", file=sys.stderr)
    print(f"prune-images: {'would remove' if a.dry_run else 'removed'} {len(ids) if a.dry_run else removed} old "
          f"Clearstream image(s), kept the newest {a.keep} untagged per kind and every image in use")
    return 0


if __name__ == "__main__":
    sys.exit(main())
