"""Administrator's on-demand library review. No member or Home response shares these objects."""
from __future__ import annotations

import asyncio
import hashlib
import json
import stat
import time
from collections import Counter, defaultdict
from pathlib import PurePosixPath
from typing import Any

from app import caretaker, health, readyahead, titlepick
from app.entertainment import Title
from app.releases import COUNTRIES, normalize
from app.routers import library, media, playback
from app.watch import catalog_episodes, library_episodes, row_match, target_for

DAY = 86400
QUIET = 183 * DAY
# qBittorrent's words for a finished download it still shares; a paused or stopped one is not shared.
SHARING = frozenset({"uploading", "stalledUP", "queuedUP", "forcedUP"})
Row = dict[str, Any]


def _titles(state: Any, only: int | None) -> list[Row]:
    """Library identity and folder splits, with only already-known metadata. Never make catalog calls here."""
    groups: dict[Any, Row] = {}
    with state.db.connect() as conn:
        for record in conn.execute("SELECT id, root_index, rel_path, kind, size, mtime, indexed_at FROM media "
                                   "WHERE kind='video' ORDER BY id"):
            row = dict(record)
            kind, name, year = library.file_identity(row)
            key = kind, normalize(name), year
            groups.setdefault(key, dict(kind=kind, name=name, year=year, rows=[]))["rows"].append(row)
    _check_files(state, [r for g in groups.values() for r in g["rows"]])
    matched = library.known_titles(state, list(groups.values()), library.cached_titles(state))
    merged: dict[Any, Row] = {}
    for (key, group), title in zip(groups.items(), matched, strict=True):
        identity = (group["kind"], title.id) if title else key
        group["title"] = title
        if identity in merged:
            merged[identity]["rows"].extend(group["rows"])
        else:
            merged[identity] = group
    return [{**g, "name": titlepick.shown(g["name"])} for g in library.split_unmatched(merged).values()
            if only is None or any(row["id"] == only for row in g["rows"])]


def _check_files(state: Any, rows: list[Row]) -> None:
    """Caretaker B2 across all titles, before narrowing a POST to one group. One stat per indexed video."""
    roots = state.settings.media_roots
    seen: dict[tuple[int, int], Row] = {}
    for row in rows:
        try:
            info = (roots[row["root_index"]] / row["rel_path"]).stat()
        except (OSError, IndexError):
            row["blocked"] = "unavailable"
            continue
        key = caretaker.file_key(info)
        if key in seen:
            seen[key]["blocked"] = row["blocked"] = "same file"
        elif info.st_nlink > 1 or not stat.S_ISREG(info.st_mode):
            row["blocked"] = "not a single file"
        elif health.sparse(info):
            row["blocked"] = caretaker.NOT_DOWNLOADED
        seen[key] = row


def _list_name(name: str) -> str:
    """Keep regional releases even when the shared catalog has no matching entry yet."""
    normalized = normalize(name)
    base, _, suffix = normalized.rpartition(" ")
    return base if base and suffix in COUNTRIES else normalized


def _facts(state: Any, rows: list[Row], unsure: dict[str, dict[int, Any]]) -> set[tuple[str, str]]:
    """One indexed read by media id. Viewer keys stay local for distinct counts across episodes."""
    by_id = {r["id"]: r for r in rows}
    for row in rows:
        row.update(points={}, last=0, following=False, dismissed=set(), supports_next=False,
                   halfway=set())
    ids = json.dumps(list(by_id))
    since = time.time() - playback.NEXT_UP_SECONDS
    with state.db.connect() as conn:
        for mid, who, pos, duration, at, hidden, provisional in conn.execute(
            "SELECT media_id,username,position,duration,updated_at,hidden,provisional FROM user_playback "
            "WHERE media_id IN (SELECT value FROM json_each(?))", (ids,)
        ):
            row = by_id[mid]
            row["last"] = max(row["last"], at)
            if hidden:
                row["dismissed"].add(who)
            if pos > 0:
                done = duration > 0 and pos >= duration * playback.FINISHED_AT
                continuing = not hidden and playback.continuing_at(pos, duration)
                row["points"][who] = (done, at, continuing)
                if continuing and readyahead._past_halfway(pos, duration):
                    row["halfway"].add(who)
                if done:
                    row.setdefault("ends", {})[who] = pos < duration
                if provisional and at >= since and (done or continuing) and row["series"]:
                    unsure[who][mid] = row
        for mid, at in conn.execute("SELECT media_id,max(at) FROM player_starts WHERE media_id IN "
                                    "(SELECT value FROM json_each(?)) AND start_playing_ms IS NOT NULL "
                                    "GROUP BY media_id", (ids,)):
            by_id[mid]["last"] = max(by_id[mid]["last"], at)
        listed = set()
        for kind, identity, title in conn.execute(
            "SELECT kind,title_id,CASE WHEN json_valid(payload) THEN json_extract(payload,'$.title') END "
            "FROM user_watchlist GROUP BY kind,title_id"
        ):
            listed.add((kind, identity))
            if isinstance(title, str):
                listed.add((kind, _list_name(title)))
    return listed


def _episodes(rows: list[Row], title: Title | None, now: float) -> None:
    """Latest visible finish within Continue's window protects the next local episode, including alternate copies.
    So does watching past halfway now: autoplay opens the next one soon."""
    latest: dict[str, tuple[float, bool, Row]] = {}
    target = target_for(title) if title else None
    for row in rows:
        season, numbers = library_episodes(row["rel_path"])
        match = row_match(row, target) if target else None
        if title and match and match.seasons and match.episodes:
            season = match.seasons[0]
            numbers = set(catalog_episodes(title, season, match.episodes, row["rel_path"]))
        row.update(season=season, numbers=sorted(numbers))
        if not season or not numbers:
            continue
        for who, (done, at, continuing) in row["points"].items():
            # A peek or hidden partial is still protected itself, but never replaces a Continue card.
            if who in row["unreachable"] or not (done or continuing) or at < now - playback.NEXT_UP_SECONDS:
                continue
            # Day 41 round 12 (docs/STREAMING.md "Day 41 round 12: one tie-break"): Home's ``playback.point_rank``.
            # Was the first of equal stamps (the lowest media id): Home recommended E3 after E1 and E2 were finished
            # at one moment while this protected E2, so a stale removal pick of E3 was accepted.
            if who not in latest or playback.point_rank(latest[who][0], latest[who][2]["id"], latest[who][1]) < (
                    playback.point_rank(at, row["id"], done)):
                latest[who] = (at, done, row)
    local = sorted((r["season"], r["numbers"][0]) for r in rows if r["season"] and r["numbers"])
    for who, (at, done, source) in latest.items():
        # Watching now and past halfway: autoplay opens the next episode in minutes, the same rule that fetches it.
        soon = who in source["halfway"] and who not in source["dismissed"] and at >= now - readyahead.BINGE_WINDOW
        if not soon and not playback.next_from_finish(
                at, who in source["dismissed"], not done, now - playback.NEXT_UP_SECONDS):
            continue
        after = source["season"], max(source["numbers"])
        following, _ = media.next_regular(title, after, local)
        if following:
            copies = [r for r in rows if r["season"] == following[0] and following[1] in r["numbers"]]
            # A missing catalog episode also has a Next Up card. Its source is the only evidence for it.
            if not copies:
                source["supports_next"] = True
            for row in copies:
                if who not in row["dismissed"]:
                    source["supports_next"] = row["following"] = True


def _pick(row: Row) -> str:
    version = (row["root_index"], row["rel_path"], row["size"], row["mtime"], row["indexed_at"])
    return str(row["id"]) + "-" + hashlib.sha256(repr(version).encode()).hexdigest()[:24]


def _line(name: str, rows: list[Row], listed: bool) -> Row:
    # Completion of one episode isn't completion of a season. Count each person once, including hidden saves.
    watched: dict[str, set[Any]] = defaultdict(set)
    partial = set()
    units = set()
    for r in rows:
        # Two cuts of a film are one story. An episode bundle can overlap individual copies.
        covered: set[Any] = {(r["season"], n) for n in r.get("numbers", [])}
        if not covered:
            covered.add(r["id"] if "season" in r else None)
        units.update(covered)
        for who, (done, _, _) in r["points"].items():
            if done:
                watched[who].update(covered)
            else:
                partial.add(who)
    partial.update(who for who, seen in watched.items() if seen != units)
    last = max(r["last"] for r in rows)
    following = any(r["following"] for r in rows)
    supports_next = any(r["supports_next"] for r in rows)
    active = any(r["active"] for r in rows)
    recent = any(r["reason"] == "playing" for r in rows)
    pack = all(r["reason"] == "part of a season download" for r in rows)
    downloading = any(r["reason"] == "still downloading" for r in rows)
    return dict(name=name, size=sum(r["size"] for r in rows), last=int(last // DAY) if last else None,
                partway=len(partial), finished=len(watched.keys() - partial), listed=listed, next=following,
                active=active, downloading=downloading, pack=pack,
                sharing=any(r.get("sharing") for r in rows),
                in_use=bool(partial or following or supports_next or active or recent or downloading or listed))


def _file(name: str, row: Row, listed: bool) -> Row:
    line = _line(name, [row], listed)
    line["pick"] = None if row["reason"] or line["in_use"] else _pick(row)
    return line


def _title(group: Row, listed: bool, now: float) -> Row:
    rows, title = group["rows"], group["title"]
    name, year = (title.title, title.year) if title else (group["name"], group["year"])
    if year:
        name += f" ({year})"
    if group["kind"] == "series":
        _episodes(rows, title, now)
        seasons: dict[int, list[Row]] = defaultdict(list)
        for row in rows:
            seasons[row["season"] if row["season"] is not None else -1].append(row)
        children = []
        for number, files in sorted(seasons.items()):
            season = _line(f"Season {number}" if number >= 0 else "Other episodes", files, listed)
            episodes = []
            copies = Counter(tuple(f["numbers"]) for f in files)
            seen: Counter[tuple[int, ...]] = Counter()
            for i, row in enumerate(sorted(files, key=lambda r: r["numbers"]), 1):
                numbers = row["numbers"]
                label = ("Episode " if len(numbers) == 1 else "Episodes ") + ", ".join(map(str, numbers))
                if numbers and copies[tuple(numbers)] > 1:
                    seen[tuple(numbers)] += 1
                    label += f" · Copy {seen[tuple(numbers)]}"
                line = _file(label if numbers else f"Copy {i}", row, listed)
                if numbers:
                    line.update(episode=min(numbers), end=max(numbers))
                episodes.append(line)
            children.append(dict(season, children=episodes))
        result = dict(_line(name, rows, listed), children=children)
    elif len(rows) > 1:
        result = dict(_line(name, rows, listed), children=[
            _file(f"Copy {i}", r, listed) for i, r in enumerate(rows, 1)])
    else:
        result = _file(name, rows[0], listed)
    # Being added is a touch too. Requiring the full interval also protects the first 30 days
    # on imports that kept an old file modification time.
    result["suggested"] = not result["in_use"] and all(
        not r["reason"] and max(r["last"], r["indexed_at"]) <= now - QUIET for r in rows)
    return result


def _inputs(state: Any, only: int | None) -> tuple[
    list[Row], set[tuple[str, str]], dict[str, dict[int, Any]], dict[str, tuple[list[Any], list[Any]]]
]:
    groups = _titles(state, only)
    rows = []
    for group in groups:
        for row in group["rows"]:
            row.update(series=group["kind"] == "series", unreachable=set())
            rows.append(row)
    unsure: dict[str, dict[int, Any]] = defaultdict(dict)
    listed = _facts(state, rows, unsure)
    # Only a resume competing with a recent finish can change Next. Even a one-title recheck
    # needs the other titles in that viewer's Continue window, including films.
    viewers = set()
    since = time.time() - playback.NEXT_UP_SECONDS
    for group in groups:
        if group["kind"] != "series":
            continue
        finished, partial = set(), set()
        for row in group["rows"]:
            for who, (done, at, continuing) in row["points"].items():
                if at < since or who in row["dismissed"]:
                    continue
                resume = continuing or row.get("ends", {}).get(who)
                if (done and who in partial) or (resume and who in finished):
                    viewers.add(who)
                if done:
                    finished.add(who)
                if resume:
                    partial.add(who)
    if not viewers:
        return groups, listed, unsure, {}
    with state.db.connect() as conn:
        candidates = {who: playback.continue_candidates(conn, who) for who in viewers}
    return groups, listed, unsure, candidates


async def _groups(state: Any, torrents: list[Row] | None, only: int | None = None) -> list[tuple[Row, Row]]:
    """Reuse the visibility and completion checks from Continue with one downloader read."""
    groups, listed, unsure, candidates = await asyncio.to_thread(_inputs, state, only)

    async def torrents_of() -> list[Row] | None:
        return torrents

    # Continue ignores a finish in an unfinished file. A stop just short of the end, however,
    # stays on the row as a partial. Check each file once, including finished episodes in a pack.
    finishes = [r for g in groups for r in g["rows"] if "ends" in r]
    for who, (rows, edge) in candidates.items():
        finishes.extend(edge)
        for r in rows + edge:
            if r["provisional"]:
                unsure[who].setdefault(r["id"], r)
    coming = await playback._downloading(state, finishes, torrents_of, remember=False)
    gone = {who: await playback.unreachable_points(state, who, points, torrents_of)
            for who, points in unsure.items()}
    windows = {who: {r["id"] for r in playback.continue_window(rows, edge, coming, gone.get(who, set()))}
               for who, (rows, edge) in candidates.items()}
    return await asyncio.to_thread(_project, state, torrents, groups, listed, coming, gone, windows)


def _project(state: Any, torrents: list[Row] | None, groups: list[Row], listed: set[tuple[str, str]],
             coming: set[int], gone: dict[str, set[int]], windows: dict[str, set[int]]) -> list[tuple[Row, Row]]:
    """Pair private working rows with their household-only projection. Never serialize the former."""
    rows = [r for group in groups for r in group["rows"]]
    now = time.time()
    alone = caretaker.left_alone(state.db)
    active = caretaker.active_media(state)
    downloads = caretaker.by_path(state, torrents) if torrents is not None else None
    with state.db.connect() as conn:
        moving = set(map(tuple, conn.execute("SELECT root_index, rel_path FROM caretaker_actions "
                                             "WHERE state IN ('moving','restoring','purging')")))
        # Episodes fetched ahead for somebody (app/readyahead.py), before they have opened one.
        ahead = {str(got).lower() for (got,) in conn.execute(
            "SELECT info_hash FROM ready_ahead WHERE info_hash IS NOT NULL AND state IN "
            "(SELECT value FROM json_each(?))", (json.dumps(readyahead.AHEAD),))}
    writable = {i for i, root in enumerate(state.settings.media_roots) if caretaker._writable(root)}
    for row in rows:
        mid = row["id"]
        if mid in coming:
            for who, short in row.get("ends", {}).items():
                _, at, _ = row["points"].pop(who)
                if short:
                    row["points"][who] = (False, at, who not in row["dismissed"])
        if row["series"]:
            for who, (done, at, continuing) in row["points"].items():
                if mid in gone.get(who, ()):
                    row["unreachable"].add(who)
                if continuing and who in windows and mid not in windows[who]:
                    row["points"][who] = (done, at, False)
        row["active"] = row["id"] in active
        if row["last"] > now - caretaker.RECENT_SECONDS:
            active.add(row["id"])
        holders = None
        if downloads is not None:
            path = PurePosixPath(caretaker.download_relative(state, row) or row["rel_path"])
            holders = [t for p in [path, *path.parents] for t in downloads.get(str(p), ())]
            row["sharing"] = any(t.get("state") in SHARING for t in holders)
            if any(str(t.get("hash", "")).lower() in ahead for t in holders):
                row["following"] = True
        row["reason"] = caretaker.kept_because(state, row, holders, alone, active=active) or row.get("blocked")
        if not row["reason"] and row["root_index"] not in writable and not (row["root_index"] == 0 and holders):
            row["reason"] = "read only"
        if (row["root_index"], row["rel_path"]) in moving:
            row["reason"] = "moving"
    pairs = []
    for group in groups:
        names = [_list_name(group["name"])]
        if title := group["title"]:
            names.extend([title.id, _list_name(title.title)])
        result = _title(group, any((group["kind"], key) in listed for key in names), now)
        pairs.append((group, result))
    return pairs


async def review(state: Any, torrents: list[Row] | None, summary: bool = False) -> Row:
    pairs = await _groups(state, torrents)
    return await asyncio.to_thread(_answer, state, pairs, summary)


def _answer(state: Any, pairs: list[tuple[Row, Row]], summary: bool) -> Row:
    titles = [public for _, public in pairs]
    if summary:
        suggestions = [t for t in titles if t["suggested"]]
        return {"count": len(suggestions), "size": sum(t["size"] for t in suggestions)}
    with state.db.connect() as conn:
        held = [dict(r) for r in conn.execute("SELECT id,label,size FROM caretaker_actions "
                                              "WHERE kind='prune' AND state='held' ORDER BY id DESC")]
    cfg = caretaker.config(state.db)
    return dict(titles=titles, held=held, keep_days=cfg["keep_days"], enabled=cfg["enabled"])


async def put_aside(state: Any, pick: str, suggested: bool) -> Row:
    """One reviewed file per request. Recheck after any preceding move, with fresh playback and download facts."""
    mid = int(pick.split("-")[0])
    async with caretaker.service(state)._lock, caretaker._moves(state):
        torrents = await caretaker._torrents_of(state)
        pairs = await _groups(state, torrents, only=mid)
        if not pairs:
            raise caretaker.Leave()
        group, fresh = pairs[0]
        row = next(r for r in group["rows"] if r["id"] == mid)
        if _file("", row, fresh["listed"])["pick"] != pick or (suggested and not fresh["suggested"]):
            raise caretaker.Leave()
        path = caretaker._root(state, row["root_index"]) / row["rel_path"]
        if (await asyncio.to_thread(caretaker.changed, path, row)
                or await asyncio.to_thread(caretaker.unfinished, state, row, torrents) is not None
                or await asyncio.to_thread(caretaker.playing, state, mid)):
            raise caretaker.Leave()
        action = await caretaker.set_aside(state, row, None, "Free up space", torrents, kind="prune")
        record = await asyncio.to_thread(caretaker._action, state.db, action)
        return {"action": action, "moving": record["state"] == "moving"}
