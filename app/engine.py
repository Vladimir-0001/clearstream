"""The torrent engines behind ``state.qbit``, and the router that knows which one holds each torrent (day 27).

docs/TORRENT-ENGINES.md has the design. In short:
- ``TorrentEngine`` is everything the app asks of a torrent client. ``QbitClient`` (app/qbit.py) is the first
  engine; its rows, files, piece maps and errors are the shapes every engine answers in.
- ``DeadlineEngine`` is the opening engine's client (docs/OPENING-ENGINE.md "The engine's API"): libtorrent with
  per-piece deadlines in gluetun's namespace, speaking qBittorrent's Web API v2 plus ``/api/v2/clearstream/*`` on a
  Unix socket.
- ``EngineRouter`` takes ``state.qbit``'s place only when ``CLEARSTREAM_DEADLINE_ENGINE`` is on. It sends Play's
  adds (``top``: someone is waiting) to the opening engine while its health says the VPN is up, everything else to
  qBittorrent, and routes each later call by the torrent's hash. The engine hands a finished torrent to qBittorrent
  itself; once qBittorrent lists the hash complete and seeding (not while it rechecks), its row and its calls are
  qBittorrent's.

With the flag off (the default) ``state.qbit`` is the ``QbitClient`` itself: nothing here runs.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any, Protocol, TypeVar, runtime_checkable

import httpx

from app import legalhold
from app.qbit import (
    ACCOUNT,
    QbitClient,
    QbitError,
    QbitReadOnly,
    QbitRequestError,
    QbitUnavailable,
    normalize_hashes,
    with_trackers,
)
from app.torrentfile import InvalidTorrentError, validate_magnet, validate_torrent

log = logging.getLogger(__name__)

HEALTH_WAIT = 2.0  # seconds a Play add waits for the opening engine's health before it goes to qBittorrent
HEALTH_TTL = 5.0  # seconds an account's health answer is reused for its next Play add
ADD_WAIT = 5.0  # seconds a Play add waits for the engine to take it before it goes to qBittorrent instead
ENGINE_QUIET = 10.0  # seconds the engine's list isn't asked for after it didn't answer within HEALTH_WAIT
PENDING_WAIT = 2 * ENGINE_QUIET  # seconds a Play add the engine took may go unlisted before qBittorrent gets it
FALLEN_KEEP = 600.0  # seconds a Play add that fell back stays qBittorrent's whatever the engine lists (late takes)
REMOVED_KEEP = FALLEN_KEEP  # seconds a member's removal of an engine copy follows it into qBittorrent (a hand-over)
LOST_KEEP = FALLEN_KEEP  # day 47: seconds a held download the engine stopped listing stays on the list (no speed)
ENGINE_API = 1  # the engine API this adapter speaks (OPENING-ENGINE.md "The engine's API (v1, frozen)"); health's "api"
WARM_API = 1  # day 28: health's "warm" (opening_engine/lease.py WARM_API), the engine's warm class this adapter speaks
# qBittorrent's states once it holds a hash complete (opening_engine/handover.py DONE_STATES, the engine's own rule for
# letting go): before that, during the hand-over's recheck, its piece map reads half-checked; the engine's row stands.
QBIT_DONE_STATES = frozenset({"uploading", "stalledUP", "stoppedUP", "queuedUP", "forcedUP"})
T = TypeVar("T")
_DIGEST = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")  # an info hash: the journal's file names
# Day 28 (TORRENT-ENGINES.md "Day 28: the race and the warms through the engine"): set by the race (app/race.py) around
# a partner's add. A partner is a copy a press waits on, so the opening engine takes it as it takes Play's own add,
# while its health is up; on qBittorrent it keeps its ``top=False`` (the queue's back), as before.
PARTNER: contextvars.ContextVar[bool] = contextvars.ContextVar("engine_partner", default=False)


@runtime_checkable
class TorrentEngine(Protocol):
    """What the app asks of a torrent client. Answers use qBittorrent's Web API v2 shapes (``QbitClient``): a row of
    ``torrents/info``, a ``torrents/files`` entry, ``pieceStates`` (0 missing, 1 requested, 2 have). Errors are
    ``QbitError`` subclasses."""

    # --- info and state ---
    async def torrents(self, category: str | None = None) -> list[dict[str, Any]]: ...
    async def files(self, info_hash: str) -> list[dict[str, Any]]: ...
    async def properties(self, info_hash: str) -> dict[str, Any]: ...
    async def piece_states(self, info_hash: str) -> list[int]: ...
    async def transfer_info(self) -> dict[str, Any]: ...
    # --- add ---
    async def add_magnet(self, uri: str, *, save_path: str, category: str, trackers: bool = False,
                         top: bool = False, forced: str | None = None) -> None: ...
    async def add_torrent_file(self, filename: str, content: bytes, *, save_path: str, category: str,
                               top: bool = False, forced: str | None = None) -> None: ...
    # --- control ---
    async def pause(self, hashes: list[str]) -> None: ...
    async def resume(self, hashes: list[str]) -> None: ...
    async def delete(self, hashes: list[str], *, delete_files: bool) -> None: ...
    # --- priorities (the file selection is ``set_file_priority`` after the add, as for a season pack) ---
    async def top_priority(self, hashes: list[str]) -> None: ...
    async def set_file_priority(self, info_hash: str, file_ids: list[int], priority: int) -> None: ...
    async def toggle_first_last_piece_prio(self, hashes: list[str]) -> None: ...
    # --- the queue (the speed fixes' force start and its ``cs-forced`` tag; the opening engine has neither) ---
    async def force_start(self, hashes: list[str], value: bool = True) -> None: ...
    async def add_tags(self, hashes: list[str], tags: str) -> None: ...
    async def remove_tags(self, hashes: list[str], tags: str) -> None: ...
    # --- deadlines (optional: qBittorrent has none, ``QbitClient.focus`` does nothing) ---
    async def focus(self, info_hash: str, *, file: int, index: list[tuple[int, int]] | None, need: int, position: int,
                    bitrate: int | None = None, playing: bool = False,
                    seek_index: list[tuple[int, int]] | None = None,
                    positions: list[int] | None = None) -> None: ...


class DeadlineEngine(QbitClient):
    """The opening engine's client: ``QbitClient``'s HTTP code (breaker, shared reads, beta's refusals) on the
    engine's socket, with its token on every request instead of a cookie login, and its own calls."""

    def __init__(self, token: str, *, socket: str = "/run/engine/api.sock", timeout: float = 10.0,
                 transport: httpx.AsyncBaseTransport | None = None, readonly: bool = False,
                 readonly_accounts: str = "") -> None:
        # The socket, not a port: gluetun's firewall admits only qBittorrent's 8080 (docs/OPENING-ENGINE.md).
        super().__init__("http://engine", "engine", token, timeout=timeout,
                         transport=transport or httpx.AsyncHTTPTransport(uds=socket), readonly=readonly,
                         readonly_accounts=readonly_accounts)
        self._client.headers["X-Engine-Token"] = token
        # Health's "focus": "file" (a v1-compatible addition the engine announces): it keeps one deadline window per
        # file. Until it says so, one per torrent, and the gate lets only one file of a torrent move it (item 9).
        self.focus_per_file = False
        self.warms = False  # day 28: health's "warm": 1, the engine takes the greedy layer's warms (``add_warm``)
        # Round 4: health's "warm_file": "pick": a warm's file may be the app's to name (``add_warm(pick=True)``, then a
        # focus on that file): a season pack's episode. Absent (an engine before it): no pack is warmed.
        self.warm_pick = False

    async def login(self, *, trial: bool = False) -> None:
        # The token header is the login; a 403 after it is a wrong token (``_request``: QbitAuthError).
        self._logged_in = True

    async def _add(self, data: dict[str, str], files: dict[str, Any] | None = None, *, top: bool = False,
                   tags: str | None = None) -> None:
        await super()._add({**data, "clearstream_play": "true"}, files, top=top, tags=tags)  # the deadlines

    @staticmethod
    async def _before_metadata(call: Awaitable[T], empty: T) -> T:
        """The engine answers 409 for a magnet's files, properties or piece map before its metadata is in, where
        qBittorrent answers an empty list: the empty answer, as every caller expects."""
        try:
            return await call
        except QbitRequestError as exc:
            if "HTTP 409" not in str(exc):
                raise
            return empty

    async def files(self, info_hash: str) -> list[dict[str, Any]]:
        return await self._before_metadata(super().files(info_hash), [])

    async def properties(self, info_hash: str) -> dict[str, Any]:
        return await self._before_metadata(super().properties(info_hash), {})

    async def piece_states(self, info_hash: str) -> list[int]:
        return await self._before_metadata(super().piece_states(info_hash), [])

    # The engine has no queue and no tags (its API answers 404 for both): a Play copy in it never waits for a download
    # slot, which is all force start buys in qBittorrent, so these ask nothing (docs/TORRENT-ENGINES.md "Force start").
    async def force_start(self, hashes: list[str], value: bool = True) -> None:
        return None

    async def add_tags(self, hashes: list[str], tags: str) -> None:
        return None

    async def remove_tags(self, hashes: list[str], tags: str) -> None:
        return None

    async def focus(self, info_hash: str, *, file: int, index: list[tuple[int, int]] | None, need: int, position: int,
                    bitrate: int | None = None, playing: bool = False,
                    seek_index: list[tuple[int, int]] | None = None,
                    positions: list[int] | None = None) -> None:
        body: dict[str, Any] = {"hash": normalize_hashes([info_hash]), "file": int(file),
                                "index": None if index is None else [[int(a), int(b)] for a, b in index],
                                "need": int(need), "position": int(position), "playing": bool(playing)}
        if bitrate:
            body["bitrate"] = int(bitrate)
        if seek_index:
            body["seek_index"] = [[int(a), int(b)] for a, b in seek_index]
        if positions and len(positions) > 1:
            body["positions"] = [int(p) for p in positions]
        await self._request("POST", "/api/v2/clearstream/focus", json=body)

    async def health(self) -> dict[str, Any]:
        """``{"vpn": "up"|"down", "interface", "listen_port", "dht_nodes", "torrents", "api", ...}``; a 503 (vpn_down)
        raises ``QbitRequestError``."""
        data = (await self._request("GET", "/api/v2/clearstream/health")).json()
        return dict(data) if isinstance(data, dict) else {}

    # --- warms (day 28: the greedy layer's, opening_engine/lease.py; health "warm": 1). Not the engines' interface. ---
    async def add_warm(self, link: str | bytes, *, save_path: str, category: str, lease: float, warm_bytes: int,
                       trackers: bool = True, pick: bool = False) -> None:
        """A warm: in no list, only its opening fetched, removed with its files unless ``renew_warms`` keeps it within
        ``lease`` s. ``link``: an index's magnet (``trackers``: given PUBLIC_TRACKERS, as ``QbitClient.add_tagged``
        does) or a .torrent. ``pick`` (round 4, ``warm_pick``): its file is the app's to name with a focus, and until
        then it fetches nothing (a season pack's episode)."""
        data = {"savepath": save_path, "category": category, "clearstream_warm": str(int(lease)),
                "clearstream_warm_bytes": str(max(1, int(warm_bytes)))}
        if pick:
            data["clearstream_warm_file"] = "pick"
        if isinstance(link, bytes):
            await self._add(data, files={"torrents": ("warm.torrent", link, "application/x-bittorrent")})
        else:
            await self._add({**data, "urls": with_trackers(link) if trackers else link})

    async def renew_warms(self, hashes: list[str], lease: float) -> set[str]:
        """Each of ``hashes`` still a warm holds ``lease`` s more; returns those (none asked: the look alone)."""
        form = {"hashes": "|".join(h.lower() for h in hashes), "lease": str(int(lease))}
        data = (await self._request("POST", "/api/v2/clearstream/warm", data=form)).json()
        held = data.get("held") if isinstance(data, dict) else None
        return {str(h).lower() for h in held} if isinstance(held, list) else set()

    async def adopt_warm(self, info_hash: str, save_path: str) -> None:
        """The press takes this warm: an ordinary Play copy in ``save_path`` (moved in the background), listed."""
        await self._request("POST", "/api/v2/clearstream/adopt",
                            data={"hash": normalize_hashes([info_hash]), "savepath": save_path})


def _hash_of_magnet(uri: str) -> str | None:
    try:
        return validate_magnet(uri, max_length=65536).info_hash.lower()  # with_trackers may have lengthened it
    except InvalidTorrentError:
        return None


def _hash_of_file(content: bytes) -> str | None:
    try:
        return validate_torrent(content, len(content) + 1).info_hash.lower()
    except InvalidTorrentError:
        return None


class EngineRouter:
    """``state.qbit`` with the opening engine attached: a ``TorrentEngine`` over two. ``_held`` is the hashes the
    engine holds; ``_both`` those qBittorrent lists too, complete and seeding (the end of the engine's hand-over),
    which are qBittorrent's from then on. Every other hash is qBittorrent's. qBittorrent-only parts (the version, the
    breaker's times, ``on_torrents``) are qBittorrent's, so the status page still reads qBittorrent."""

    def __init__(self, qbittorrent: QbitClient, opening: DeadlineEngine, *, play: bool = True) -> None:
        self.qbittorrent = qbittorrent
        self.opening = opening
        self.play = play  # Play's adds go to the opening engine (while its health is up)
        self._held: set[str] = set()
        self._both: set[str] = set()
        self._rows: dict[str, dict[str, Any]] = {}  # the engine's last full list by hash, for when it doesn't answer
        # By account (qbit.ACCOUNT): (monotonic expiry, up). Rule 9: one account's Play add never spares another's
        # health ask, so B's add costs the same work whether or not A just pressed Play. Expired entries go at each
        # look, with no size cap (an evicting cap would let A's adds cost B an ask).
        self._health: dict[str | None, tuple[float, bool]] = {}
        self._quiet_until = 0.0  # monotonic: the engine's list is skipped (its last rows stand in) until then
        # Day 47 (docs/STREAMING.md "Day 47: a download the engine stops listing"). ``_lost``: held downloads the
        # engine's answered list (or a per-hash read's 404) left out while qBittorrent doesn't list them either, by
        # hash: (monotonic expiry, its last row). An engine shutting down or restarting answers a short or empty list;
        # dropping the row made the file look finished (no download holds it): its "finished" mark stopped the web
        # player's info polls mid-film. Its row stands in, with no speed, until the engine or qBittorrent lists it
        # again, a member removes it, or LOST_KEEP passes. ``engine_answered``: the engine's last list answered (False
        # from the start until one does: after an app restart its downloads are not known yet).
        self._lost: dict[str, tuple[float, dict[str, Any]]] = {}
        self.engine_answered = False
        # Round 5: the wall clock (tests inject theirs) and when this process's router began: ``recover`` never judges
        # a copy added since, nor one younger than ABANDON_AFTER.
        self.wall: Callable[[], float] = time.time
        self.started_at = self.wall()
        # Day 27 round 2 (TORRENT-ENGINES.md items 7, 8). ``_pending``: Play adds the engine took and hasn't listed yet,
        # by hash: (monotonic time taken, the adder's account, the same add to qBittorrent), so a press is never
        # stranded by an engine that dies before its next list (``_rescue``). ``_fallen``: hashes whose Play add went
        # to qBittorrent after an engine attempt, until a monotonic expiry: qBittorrent's whatever the engine says,
        # and any copy the engine took anyway, late, is removed from it without its files (``_drop``).
        self._pending: dict[str, tuple[float, str | None, Callable[[], Awaitable[None]]]] = {}
        self._fallen: dict[str, float] = {}
        self._dropping: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        # Round 3. ``_abandoned``: fallen-back hashes whose qBittorrent add failed too: nobody holds what the engine
        # wrote for that press, so its copy goes WITH its files, unless they are anyone else's (``_discard``).
        # ``_removed``: engine-held hashes a member removed (a hand-over may still put the copy in qBittorrent after
        # the app's qBittorrent delete ran), by hash: (monotonic expiry, delete_files, the remover, wall time of the
        # removal). Whichever client ends up holding the copy loses it, unless another account wants it since
        # (``_follow_removal``).
        self._abandoned: set[str] = set()
        self._removed: dict[str, tuple[float, bool, str | None, float]] = {}
        self._following: set[str] = set()
        # Day 28 round 2 (``uncertain``): hashes whose warm's adopt went unanswered: their engine copy may be a press's,
        # so nothing here ever deletes its files (``_discard``), only the copy. Held as long as ``_fallen`` holds them.
        self._unsure: set[str] = set()
        # The app's ownership rules, wired by ``main.build_state`` (None in a bare router: the safe answer).
        # ``claimed``: (hash, account, since) -> another account added or joined it since (``torrents.claimed_since``,
        # ``_others_took_part``'s rule); ``shares_files``: (engine row, qBittorrent's list, its file paths) -> its files
        # are also someone else's (``torrents.shares_files``, the library included). Both read SQLite: a worker thread.
        # Round 4: a folder (``build_state``: data_dir/engine-pending) holding each ``_pending`` press as one JSON file
        # until the engine lists it, so ``recover`` can make it again after a restart. None: memory only.
        self.journal: Path | None = None
        self.claimed: Callable[[str, str | None, float], bool] | None = None
        self.shares_files: Callable[[dict[str, Any], list[dict[str, Any]], list[str] | None], bool] | None = None

    # --- qBittorrent's own parts ---
    @property
    def on_torrents(self) -> Callable[[list[dict[str, Any]]], None] | None:
        return self.qbittorrent.on_torrents

    @on_torrents.setter
    def on_torrents(self, listener: Callable[[list[dict[str, Any]]], None] | None) -> None:
        self.qbittorrent.on_torrents = listener

    @property
    def _answered_at(self) -> float:
        return self.qbittorrent._answered_at

    @property
    def _down_until(self) -> float:
        return self.qbittorrent._down_until

    @property
    def _failed_at(self) -> float:
        return self.qbittorrent._failed_at

    async def version(self) -> str:
        return await self.qbittorrent.version()

    async def preferences(self) -> dict[str, Any]:
        """qBittorrent's settings (the drive's folders, ``drives.save_on_the_drive``): the engine has none."""
        return await self.qbittorrent.preferences()

    async def set_preferences(self, changes: dict[str, Any]) -> None:
        await self.qbittorrent.set_preferences(changes)

    async def aclose(self) -> None:
        tasks = [t for t in self._tasks if not t.done()]
        if tasks:  # a rescue or a drop in flight gets ADD_WAIT, as watch.drain_background gives its own
            _done, left = await asyncio.wait(tasks, timeout=ADD_WAIT)
            for task in left:
                task.cancel()
            await asyncio.gather(*left, return_exceptions=True)
        await self.opening.aclose()
        await self.qbittorrent.aclose()

    # --- routing ---
    def engine_for(self, info_hash: str) -> TorrentEngine:
        digest = info_hash.strip().lower()
        if digest in self._fallen:
            return self.qbittorrent
        return self.opening if digest in self._held and digest not in self._both else self.qbittorrent

    # --- the safety net's background work (items 7, 8) ---
    def _background(self, coro: Awaitable[None], account: str | None = None) -> None:
        """Run ``coro`` beside the call that noticed the need, as ``account`` (a fresh context: never the account of
        whoever's list noticed it), kept until it ends. No answer waits on it (rule 9: B's list costs B no time for
        A's rescue)."""

        async def run() -> None:
            ACCOUNT.set(account)
            await coro

        task = contextvars.Context().run(asyncio.get_running_loop().create_task, run())
        self._tasks.add(task)

        def done(finished: asyncio.Task[None]) -> None:
            self._tasks.discard(finished)
            if not finished.cancelled() and (exc := finished.exception()) is not None:
                log.warning("opening engine background call failed", extra={"error": repr(exc)[:200]})

        task.add_done_callback(done)

    def _fall_back(self, digest: str, *, rescuing: bool = False) -> None:
        """``digest``'s Play add goes to qBittorrent now: routed there for FALLEN_KEEP, and never the engine's row. The
        caller drops the engine's copy (``_drop``) once qBittorrent took the add, or ``_abandon``s it if qBittorrent
        refused it too (round 3: dropping first left the engine's partial files with nobody holding them)."""
        self._fallen[digest] = time.monotonic() + FALLEN_KEEP
        self._lost.pop(digest, None)
        self._held.discard(digest)
        self._both.discard(digest)
        if self._pending.pop(digest, None) is not None and not rescuing:
            self._journal_drop(digest)  # round 5: a second press's fall-back settles the kept press too
        self._rows.pop(digest, None)

    async def _fall_back_add(self, digest: str, to_qbittorrent: Callable[[], Awaitable[None]]) -> None:
        """The fall-back's own add to qBittorrent. Taken: the engine's copy (if it took the add too) goes without its
        files, which are qBittorrent's now. Refused: abandoned (its copy goes with the files it wrote for this press,
        unless they are anyone else's), and the error goes to the caller, so the press says it failed or retries."""
        try:
            await to_qbittorrent()
        except Exception:  # (desk review: not a cancellation at shutdown, whose add qBittorrent may have taken)
            self._abandon(digest)
            raise
        self._abandoned.discard(digest)
        self._drop(digest)

    def _abandon(self, digest: str) -> None:
        log.warning("Play add refused by both engines; the engine's copy goes with the files it wrote",
                    extra={"hash": digest})
        self._abandoned.add(digest)
        self._discard(digest)

    def _discard(self, digest: str) -> None:
        """Round 3: remove an abandoned press's copy from the engine WITH the files the engine wrote for it. Never a
        file anyone else holds: not when qBittorrent lists the hash after all (then they are qBittorrent's: dropped
        without them), nor when its files are, contain or are inside another download's or a library file older than
        the add (``shares_files``; not knowing counts as shared). Not listed by the engine yet: a later list asks
        again."""
        if digest in self._dropping:
            return
        self._dropping.add(digest)

        async def discard() -> None:
            try:
                self.opening._read_cache.clear()
                row = next((r for r in await asyncio.wait_for(self.opening.torrents(), HEALTH_WAIT)
                            if str(r.get("hash", "")).lower() == digest), None)
                if row is None:
                    return
                others = await self.qbittorrent.torrents()
                if any(str(r.get("hash", "")).lower() == digest for r in others):
                    self._abandoned.discard(digest)  # qBittorrent holds it after all: the files are its own
                    await asyncio.wait_for(self.opening.delete([digest], delete_files=False), ADD_WAIT)
                    return
                files = [str(f.get("name") or "") for f in await self.opening.files(digest)]
                check = self.shares_files
                shared = True if check is None else await asyncio.to_thread(check, row, others, files or None)
                if digest not in self._abandoned:  # desk review: another press's add was taken meanwhile: its files
                    shared = True
                if digest in self._unsure:  # round 2: an adopt that went unanswered: maybe a press's files, kept
                    shared = True
                await asyncio.wait_for(self.opening.delete([digest], delete_files=not shared), ADD_WAIT)
                if shared:
                    log.warning("an abandoned Play copy's files are shared; removed without them",
                                extra={"hash": digest})
            except (QbitError, asyncio.TimeoutError, ValueError) as exc:
                log.info("opening engine copy not discarded yet", extra={"hash": digest, "error": str(exc)[:200]})
            finally:
                self._dropping.discard(digest)

        self._background(discard())

    def _follow_removal(self, digest: str) -> None:
        """Round 3: qBittorrent lists a hash a member removed from the engine (its hand-over's add landed after the
        app's qBittorrent delete, which found nothing). The removal follows it there, unless anyone, the member too
        (a fresh press of their own), added or joined it since (``torrents.claimed_since``). Desk review: always
        WITHOUT files. The route's file guards (a member never deletes a finished copy's files, ``shares_files``)
        were judged on the engine's row at removal time; by now the copy may be finished or overlap another download,
        and the engine's own with-files job already takes the files it wrote."""
        removed = self._removed.get(digest)
        if removed is None or digest in self._following:
            return
        self._following.add(digest)
        _until, delete_files, account, at = removed

        async def follow() -> None:
            try:
                check = self.claimed
                wanted = True if check is None else await asyncio.to_thread(check, digest, account, at)
                if not wanted and digest in self._removed:  # (desk review: a press during the check cancels it)
                    await self.qbittorrent.delete([digest], delete_files=False)
                    log.info("a removal during a hand-over followed the copy into qBittorrent", extra={"hash": digest})
                self._removed.pop(digest, None)
            except QbitError as exc:
                log.info("the removal didn't reach qBittorrent yet", extra={"hash": digest, "error": str(exc)[:200]})
            finally:
                self._following.discard(digest)

        self._background(follow(), account)

    def _drop(self, digest: str) -> None:
        """Remove ``digest`` from the engine WITHOUT its files: qBittorrent's copy writes the same files under the same
        save path, and they are qBittorrent's now. One at a time per hash; a later list that still sees it asks
        again."""
        if digest in self._dropping:
            return
        self._dropping.add(digest)

        async def drop() -> None:
            try:
                await asyncio.wait_for(self.opening.delete([digest], delete_files=False), ADD_WAIT)
            except (QbitError, asyncio.TimeoutError) as exc:
                log.info("opening engine copy not removed yet", extra={"hash": digest, "error": str(exc)[:200]})
            finally:
                self._dropping.discard(digest)

        self._background(drop())

    def _rescue(self, digest: str, why: str) -> None:
        """Item 7: the engine took Play's add and then didn't list it (it died, hangs, or lost it): the same add, the
        same save path, as the adder, to qBittorrent. A late reappearance in the engine is dropped (``_fallen``)."""
        taken = self._pending.get(digest)
        if taken is None:
            return
        _at, account, to_qbittorrent = taken
        log.warning("opening engine never listed a Play add; adding it to qBittorrent", extra={"hash": digest,
                                                                                              "why": why})
        self._fall_back(digest, rescuing=True)  # (its kept press stays until the rescue's add settles)
        self._background(self._rescue_add(digest, to_qbittorrent), account)

    async def _rescue_add(self, digest: str, to_qbittorrent: Callable[[], Awaitable[None]]) -> None:
        """A rescue's add (round 3: its failure was logged only, the engine's partial files left behind). Refused: the
        engine's copy is abandoned (``_fall_back_add``) and the hash is in neither list, so the waiting Play sees its
        copy gone and starts the next one or says it failed, as for a removed copy."""
        try:
            await self._fall_back_add(digest, to_qbittorrent)
        except QbitError as exc:
            log.error("a Play add the engine lost was refused by qBittorrent too", exc_info=exc,
                      extra={"hash": digest, "error": str(exc)[:200]})
        self._journal_drop(digest)  # settled either way (a cancel, at shutdown, leaves it for the next start-up)

    def _journal_path(self, digest: str) -> Path | None:
        return None if self.journal is None or not _DIGEST.match(digest) else self.journal / f"{digest}.json"

    async def _journal_put(self, digest: str, press: dict[str, Any]) -> None:
        """Round 4: the press on disk (0600, written whole), with its adder and when. A failed write is logged and
        the press goes on: only a restart before the engine lists it would then strand it, as before round 4."""
        path = self._journal_path(digest)
        if path is None:
            return
        entry = {**press, "hash": digest, "account": ACCOUNT.get(), "at": self.wall()}

        def write() -> None:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            part = path.with_suffix(".part")
            part.write_text(json.dumps(entry))
            part.chmod(0o600)
            part.replace(path)

        try:
            await asyncio.to_thread(write)
        except OSError as exc:
            log.warning("could not keep a Play add for a restart", extra={"hash": digest, "error": str(exc)[:200]})
        if digest not in self._pending:
            self._journal_drop(digest)  # round 5: settled while it was written (listed, deleted, fallen back)

    def _journal_drop(self, digest: str) -> None:
        path = self._journal_path(digest)
        if path is not None:
            legalhold.set_aside(path)  # unlinked, or kept aside under the legal hold

    def _settle(self, listed: set[str] | None) -> None:
        """After each list: the pending adds the engine now lists are its own; the others are rescued once
        PENDING_WAIT passed, or at once when the engine's connection failed (its client's breaker: the process is
        gone). ``listed``: the hashes the engine just listed, None when it didn't answer."""
        now = time.monotonic()
        self._fallen = {h: until for h, until in self._fallen.items() if until > now}
        self._abandoned &= set(self._fallen)
        self._unsure &= set(self._fallen)  # (round 2: as long as the fall-back holds the hash)
        self._removed = {h: r for h, r in self._removed.items() if r[0] > now}
        dead = listed is None and self.opening._down_until > now
        for digest, (at, _account, _add) in list(self._pending.items()):
            if listed is not None and digest in listed:
                del self._pending[digest]
                self._journal_drop(digest)
            elif dead or now - at >= PENDING_WAIT:
                self._rescue(digest, "unreachable" if dead else "not listed")

    async def _each(self, hashes: list[str], call: Callable[[TorrentEngine, list[str]], Awaitable[None]]) -> None:
        """``call`` once per engine with its share of ``hashes``, qBittorrent's first; an empty list goes to
        qBittorrent (its own refusal, ``normalize_hashes``)."""
        ours = [h for h in hashes if self.engine_for(h) is self.qbittorrent]
        if ours or not hashes:
            await call(self.qbittorrent, ours)
        if len(ours) < len(hashes):
            await call(self.opening, [h for h in hashes if self.engine_for(h) is self.opening])

    # --- info and state ---
    async def torrents(self, category: str | None = None) -> list[dict[str, Any]]:
        """qBittorrent's list with the opening engine's torrents in it. A hash both list (a hand-over) is the engine's
        row until qBittorrent's says complete and seeding (``QBIT_DONE_STATES``), then qBittorrent's: while it rechecks,
        its piece map reads half-checked. When the engine doesn't answer, its last rows stand in with no speed.

        The engine is asked beside qBittorrent, for at most HEALTH_WAIT (merge desk item 1: a hung engine added its 10 s
        timeout to every list, Get & play's polls included); one that didn't answer in time isn't asked again for
        ENGINE_QUIET, so a hung engine costs one list HEALTH_WAIT, not every list."""
        quiet = time.monotonic() < self._quiet_until
        engine = (None if quiet
                  else asyncio.ensure_future(asyncio.wait_for(self.opening.torrents(category), HEALTH_WAIT)))
        try:
            rows = await self.qbittorrent.torrents(category)
        except BaseException:
            if engine is not None:
                engine.cancel()
                await asyncio.gather(engine, return_exceptions=True)
            raise
        listed = {str(row.get("hash", "")).lower() for row in rows}
        # Round 3: a hand-over landed after a member's removal. Round 4: only an untagged row, as the hand-over adds it
        # (a tagged one is the app's own, made without the router: a warm, a forced add; never the removed copy).
        untagged = {str(row.get("hash", "")).lower() for row in rows if not str(row.get("tags") or "").strip()}
        for digest in listed & untagged & set(self._removed):
            self._follow_removal(digest)
        done = {str(row.get("hash", "")).lower() for row in rows
                if float(row.get("progress") or 0) >= 1 and row.get("state") in QBIT_DONE_STATES}
        try:
            if engine is None:
                raise QbitUnavailable("opening engine quiet after a list it didn't answer")
            opening = await engine
        except (QbitError, asyncio.TimeoutError, ValueError) as exc:  # (ValueError: an answer that isn't JSON)
            if isinstance(exc, asyncio.TimeoutError):
                self._quiet_until = time.monotonic() + ENGINE_QUIET
            if not quiet:
                log.warning("opening engine list failed", extra={"error": str(exc)[:200] or type(exc).__name__})
            # #150 B: ``engine_away`` marks a stand-in, so playback-info can say "The download is restarting".
            opening = [{**row, "dlspeed": 0, "dlspeed_carried": False, "upspeed": 0, "engine_away": True}
                       for h, row in self._rows.items()
                       if h in self._held and (category is None or row.get("category") == category)]
            self.engine_answered = False
            self._settle(None)
        else:
            self.engine_answered = True
            if category is None:
                fresh = {str(row.get("hash", "")).lower(): dict(row) for row in opening}
                self._lose([h for h in self._rows if h in self._held and h not in self._both
                            and h not in fresh and h not in listed])
                self._rows = fresh
                for digest in [h for h in self._held if h not in self._rows and h in listed]:
                    self._held.discard(digest)  # handed over: the engine forgot it, qBittorrent has it
                    self._both.discard(digest)
                self._settle(set(self._rows))
        lost = self._lost_rows({str(row.get("hash", "")).lower() for row in opening}, listed, category)
        opening = [*opening, *lost.values()]
        added = False
        for row in opening:
            digest = str(row.get("hash", "")).lower()
            if digest in lost:  # (day 47) a stand-in: the engine holds it no longer, nor qBittorrent yet
                rows.append(row)
                added = True
                continue
            if digest in self._fallen:  # qBittorrent's (it fell back): the engine's late copy goes, its row never shows
                self._rows.pop(digest, None)
                # (round 3: with the files it wrote when qBittorrent refused the press too, else without them)
                if digest in self._abandoned:
                    self._discard(digest)
                else:
                    self._drop(digest)
                continue
            self._held.add(digest)  # (one the app didn't add this run, after a restart: adopted)
            if digest in done or (digest in self._both and digest in listed):
                self._both.add(digest)  # the hand-over is done: qBittorrent's row and calls from now on
                continue
            if digest in listed:  # qBittorrent is still taking it (its recheck): the engine's row and calls stand
                rows = [r for r in rows if str(r.get("hash", "")).lower() != digest]
            rows.append(row)
            added = True
        if category is None and added and self.qbittorrent.on_torrents is not None:
            with contextlib.suppress(Exception):
                self.qbittorrent.on_torrents(rows)  # the last full answer a stall decides by (PT-75) has them too
        return rows

    def _lose(self, digests: Iterable[str]) -> None:
        """Day 47: these held downloads went missing from the engine's answer (or a read's 404) with qBittorrent not
        holding them: their last rows stand in for LOST_KEEP (``_lost``)."""
        for digest in digests:
            row = self._rows.get(digest)
            if row is None or digest in self._lost:
                continue
            self._lost[digest] = (time.monotonic() + LOST_KEEP, dict(row))
            self._held.discard(digest)  # (its reads go to qBittorrent: "not found" there reads as unanswered)
            log.warning("opening engine lost a download", extra={"hash": digest[:8]})

    def _lost_rows(self, opening: set[str], listed: set[str], category: str | None) -> dict[str, dict[str, Any]]:
        """The stand-ins for ``_lost`` downloads neither client lists now, by hash; one either lists, or past its
        expiry, leaves ``_lost``."""
        now = time.monotonic()
        for digest in [h for h, (until, _row) in self._lost.items() if h in opening or h in listed or until <= now]:
            del self._lost[digest]
        return {h: {**row, "dlspeed": 0, "dlspeed_carried": False, "upspeed": 0, "engine_away": True}
                for h, (_until, row) in self._lost.items() if category is None or row.get("category") == category}

    async def _read(self, info_hash: str, read: Callable[[TorrentEngine], Awaitable[T]]) -> T:
        """A per-hash read from its holder. The engine's, at most HEALTH_WAIT (item 10: a hung engine made each
        piece-map ask wait the client's 10 s), then ``QbitUnavailable``, which the gate and the polls already treat as
        "not answering" (the gate serves the last map). On a 404 from the opening engine (during the post-handover
        window before ``torrents()`` refreshes ``_held``), drop ``_held`` and fall back seamlessly to qBittorrent."""
        engine = self.engine_for(info_hash)
        if engine is self.qbittorrent:
            return await read(engine)
        try:
            return await asyncio.wait_for(read(engine), HEALTH_WAIT)
        except asyncio.TimeoutError as exc:
            raise QbitUnavailable("opening engine didn't answer in time") from exc
        except QbitRequestError as exc:
            if "not found" not in str(exc).lower():
                raise
            digest = info_hash.strip().lower()
            if digest not in self._both:
                self._lose([digest])  # (day 47: kept on the list until a client lists it again)
            self._held.discard(digest)
            self._both.discard(digest)
            self._rows.pop(digest, None)
            return await read(self.qbittorrent)

    async def files(self, info_hash: str) -> list[dict[str, Any]]:
        return await self._read(info_hash, lambda engine: engine.files(info_hash))

    async def properties(self, info_hash: str) -> dict[str, Any]:
        return await self._read(info_hash, lambda engine: engine.properties(info_hash))

    async def piece_states(self, info_hash: str) -> list[int]:
        return await self._read(info_hash, lambda engine: engine.piece_states(info_hash))

    async def transfer_info(self) -> dict[str, Any]:
        """qBittorrent's, with the speeds of what the opening engine alone holds (its last rows) added."""
        info = await self.qbittorrent.transfer_info()
        own = [row for h, row in self._rows.items() if h in self._held and h not in self._both]
        if own:
            for key, field in (("dl_info_speed", "dlspeed"), ("up_info_speed", "upspeed")):
                info[key] = int(info.get(key) or 0) + sum(int(row.get(field) or 0) for row in own)
        return info

    # --- add ---
    async def _opening_up(self) -> bool:
        """The engine takes Play's adds: its health answers within HEALTH_WAIT with ``vpn: up`` and the API this
        adapter speaks (``api == ENGINE_API``: an engine on another version is never met silently). Reused for
        HEALTH_TTL per account (``_health``), up or not."""
        account, now = ACCOUNT.get(), time.monotonic()
        self._health = {a: entry for a, entry in self._health.items() if entry[0] > now}
        if (cached := self._health.get(account)) is not None:
            return cached[1]
        try:
            health = await asyncio.wait_for(self.opening.health(), HEALTH_WAIT)
        except (QbitError, asyncio.TimeoutError, ValueError) as exc:
            log.info("opening engine down; Play adds to qBittorrent", extra={"error": str(exc)[:200]})
            up = False
            # Round 2 (desk MINOR): an engine that doesn't answer takes no warms until it answers again (the greedy
            # layer then asks it nothing more; its warms end with their lease)
            self.opening.warms = False
        else:
            up = health.get("vpn") == "up" and health.get("api") == ENGINE_API
            self.opening.focus_per_file = health.get("focus") == "file"  # the engine's, the same for every account
            self.opening.warms = health.get("warm") == WARM_API
            self.opening.warm_pick = self.opening.warms and health.get("warm_file") == "pick"
            if health.get("vpn") == "up" and not up:
                log.warning("opening engine speaks another API; Play adds to qBittorrent",
                            extra={"api": str(health.get("api"))[:20], "wanted": ENGINE_API})
        self._health[account] = (time.monotonic() + HEALTH_TTL, up)
        return up

    async def takes_warms(self) -> bool:
        """Day 28: the greedy layer's next warm goes to the opening engine (``DeadlineEngine.add_warm``): Play's adds
        go there (``play``), its health is up (``_opening_up``, as the caller's account) and says ``"warm": 1``."""
        return self.play and await self._opening_up() and self.opening.warms

    def hold(self, digest: str) -> None:
        """Day 28: a warm the press adopted is the engine's Play copy now: routed there before its next list."""
        digest = digest.strip().lower()
        self._removed.pop(digest, None)
        self._fallen.pop(digest, None)
        self._both.discard(digest)
        self._held.add(digest)

    def unanswered(self) -> None:
        """Round 2 (desk MINOR): one of the greedy layer's calls (as this account, bounded at HEALTH_WAIT) found the
        engine not answering: as after a list it didn't answer, it isn't listed for ENGINE_QUIET, and this account's
        next Play add goes straight to qBittorrent (its health entry, as an add that failed sets it), so the press
        that found it pays that one wait, not two more. Another account's health ask is never spared (rule 9)."""
        self._quiet_until = time.monotonic() + ENGINE_QUIET
        self._health[ACCOUNT.get()] = (time.monotonic() + HEALTH_TTL, False)
        self.opening.warms = False

    def uncertain(self, digest: str) -> None:
        """Round 2 (desk MAJOR): an adopt of this warm went unanswered, so the engine may hold it as a Play copy now,
        or still as a warm. The press goes to qBittorrent, as a fall-back's does (``_fall_back``, item 8): any copy
        of it the engine lists goes WITHOUT its files (qBittorrent's copy writes those files), and nothing here ever
        deletes it with them. A warm left over ends with its lease."""
        digest = digest.strip().lower()
        self._unsure.add(digest)
        self._fall_back(digest)

    async def _add(self, digest: str | None, top: bool, to_opening: Callable[[], Awaitable[None]],
                   to_qbittorrent: Callable[[], Awaitable[None]], press: dict[str, Any] | None = None) -> None:
        """``press``: what makes the add again (``_journal_put``): the magnet or the .torrent, its save path and
        category, as the caller passed them."""
        # Desk review: a hash still qBittorrent's (``_fallen``: another press's add fell back, or is being rescued) goes
        # straight there, so a second press never puts it in the engine beside qBittorrent's copy (item 8 again).
        if digest:
            self._removed.pop(digest, None)  # round 3: someone adds it again: an earlier removal no longer follows it
        if (top or PARTNER.get()) and self.play and digest and digest not in self._fallen and await self._opening_up():
            try:
                await asyncio.wait_for(to_opening(), ADD_WAIT)
            except QbitReadOnly:
                raise  # a refusal of this account (beta's) is the answer: qBittorrent would refuse it too
            except (QbitError, asyncio.TimeoutError) as exc:  # any other: qBittorrent, so a press is never stranded
                log.warning("opening engine add failed; adding to qBittorrent",
                            extra={"error": str(exc)[:200] or type(exc).__name__})
                self._health[ACCOUNT.get()] = (time.monotonic() + HEALTH_TTL, False)  # the next press: straight there
                # Item 8: the engine may have taken it anyway (answered after ADD_WAIT, or a fault after the add). It
                # is qBittorrent's now: removed from the engine without its files once qBittorrent took the add, and
                # whenever it shows up there; with the files it wrote if qBittorrent refused it too (round 3).
                self._fall_back(digest)
                await self._fall_back_add(digest, to_qbittorrent)
                return
            else:
                self._held.add(digest)
                self._both.discard(digest)
                self._fallen.pop(digest, None)
                self._abandoned.discard(digest)  # (desk review: an earlier abandon never takes this press's files)
                self._pending[digest] = (time.monotonic(), ACCOUNT.get(), to_qbittorrent)  # item 7, until listed
                if press is not None:  # round 4: and on disk, so a restart before the engine lists it rescues it
                    # Round 5: in the background (a stalled disk never delays the press), as the adder. Day 28: with
                    # its ``top`` (a race partner's is False: made again, it keeps the queue's back)
                    self._background(self._journal_put(digest, {**press, "top": top}), ACCOUNT.get())
                return
        if digest and digest in self._fallen:  # an earlier press's fall-back: the engine's copy follows this add's fate
            await self._fall_back_add(digest, to_qbittorrent)
            return
        await to_qbittorrent()

    async def add_magnet(self, uri: str, *, save_path: str, category: str, trackers: bool = False,
                         top: bool = False, forced: str | None = None) -> None:
        # ``forced`` (day 27b, Play's add force-started in the add): qBittorrent's only. The engine has no queue.
        def add(engine: QbitClient, forced: str | None = None) -> Callable[[], Awaitable[None]]:
            return lambda: engine.add_magnet(uri, save_path=save_path, category=category, trackers=trackers, top=top,
                                             forced=forced)

        await self._add(_hash_of_magnet(uri), top, add(self.opening), add(self.qbittorrent, forced),
                        {"magnet": uri, "trackers": trackers, "save_path": save_path, "category": category})

    async def add_torrent_file(self, filename: str, content: bytes, *, save_path: str, category: str,
                               top: bool = False, forced: str | None = None) -> None:
        def add(engine: QbitClient, forced: str | None = None) -> Callable[[], Awaitable[None]]:
            return lambda: engine.add_torrent_file(filename, content, save_path=save_path, category=category, top=top,
                                                   forced=forced)

        await self._add(_hash_of_file(content), top, add(self.opening), add(self.qbittorrent, forced),
                        {"filename": filename, "torrent": base64.b64encode(content).decode(), "save_path": save_path,
                         "category": category})

    # --- control ---
    async def pause(self, hashes: list[str]) -> None:
        await self._each(hashes, lambda engine, group: engine.pause(group))

    async def resume(self, hashes: list[str]) -> None:
        await self._each(hashes, lambda engine, group: engine.resume(group))

    async def set_download_limit(self, hashes: list[str], limit: int) -> None:
        """Binge-ahead's YIELD_RATE and its lift (readyahead ``_yield``, ``_lift``): qBittorrent's limit for what it
        holds. Before, the router had no such call: the AttributeError ended a ready-ahead run half way (its row
        already "yielded") and a player's resume of that episode (``resume_watched``, ``unthrottle``).

        The opening engine has no per-torrent limit (its API answers 404 to ``setDownloadLimit``), so a copy only it
        holds is skipped: it goes on at full speed, and the caller's own record (the row, ``_trickled``) stays as it
        set it, so the lift later is the same skip. The engine hands a copy to qBittorrent once it is finished."""
        held = [h for h in hashes if self.engine_for(h) is self.opening]
        if held:
            log.info("download limit not set: the opening engine has none", extra={"hashes": len(held), "limit": limit})
        ours = [h for h in hashes if self.engine_for(h) is self.qbittorrent]
        if ours or not hashes:
            await self.qbittorrent.set_download_limit(ours, limit)

    async def delete(self, hashes: list[str], *, delete_files: bool) -> None:
        """An engine-held torrent is deleted in the engine first (that cancels a hand-over in flight), then in
        qBittorrent too, which may list it already (a hand-over) or soon; qBittorrent ignores a hash it lacks.

        An engine that doesn't answer (merge desk item 2) never keeps qBittorrent's delete from running: a handed-over
        copy (``_both``) is qBittorrent's to delete. Only a copy the engine alone holds then stays; the error says so.
        """
        held = [h for h in hashes if h.strip().lower() in self._held]
        asked = time.time()  # (desk review: a press during the awaits below is after the removal, and counts)
        stranded: QbitUnavailable | None = None
        late: list[str] = []
        for h in hashes:
            digest = h.strip().lower()
            if self._lost.pop(digest, None) is not None:  # (day 47) its stand-in goes; a late hand-over copy follows
                self._removed[digest] = (time.monotonic() + REMOVED_KEEP, delete_files, ACCOUNT.get(), asked)
            self._pending.pop(digest, None)  # desk review: a deleted add is never rescued into qBittorrent later
            self._journal_drop(digest)  # (nor after a restart)
            if digest in self._fallen:  # a fallen-back Play add (item 8): any late engine copy goes too
                if delete_files:
                    late.append(digest)  # desk review: with the files the caller deletes, never left on disk
                else:
                    self._drop(digest)  # without the files it shares with qBittorrent's copy
        if late:
            try:
                await asyncio.wait_for(self.opening.delete(late, delete_files=True), ADD_WAIT)
            except (QbitError, asyncio.TimeoutError) as exc:
                log.info("opening engine copy not removed yet", extra={"error": str(exc)[:200]})
        if held:
            try:
                await asyncio.wait_for(self.opening.delete(held, delete_files=delete_files), ADD_WAIT)
            except QbitRequestError as exc:
                if "not found" not in str(exc):  # a 404: the engine has already handed it over
                    raise
            except (QbitUnavailable, asyncio.TimeoutError) as exc:
                log.warning("opening engine delete failed; deleting in qBittorrent", extra={"error": str(exc)[:200]})
                if any(h.strip().lower() not in self._both for h in held):
                    stranded = QbitUnavailable("the opening engine didn't answer; its download is still there")
        await self.qbittorrent.delete(hashes, delete_files=delete_files)
        if stranded is not None:
            raise stranded
        for h in held:
            digest = h.strip().lower()
            if digest not in self._both:
                # Round 3: the engine may be handing it over (a delete without files leaves the hand-over's
                # qBittorrent copy by design: the router's own drop needs that). The member's removal follows the
                # copy into qBittorrent if it shows up there (``_follow_removal``).
                self._removed[digest] = (time.monotonic() + REMOVED_KEEP, delete_files, ACCOUNT.get(), asked)
            self._held.discard(digest)
            self._both.discard(digest)
            self._rows.pop(digest, None)

    # --- qBittorrent's alone (day 32: the caretaker's set-aside, Undo and settle move a finished download's data) ---
    async def set_location(self, hashes: list[str], location: str) -> None:
        """Move finished downloads' data: qBittorrent's call, which the engine's frozen v1 API has no place for. A hash
        only the opening engine holds (it hands a finished copy over to qBittorrent) is refused before anything moves,
        and its caller tries again later. Day 32: the router lacked this, so every caretaker set-aside ended in an
        AttributeError on production (docs/LIBRARY-CARETAKER.md "Day 32")."""
        held = [h for h in hashes if self.engine_for(h) is self.opening]
        if held:
            raise QbitUnavailable("the opening engine still holds this download; it moves once qBittorrent has it")
        await self.qbittorrent.set_location(hashes, location)

    # --- priorities ---
    async def top_priority(self, hashes: list[str]) -> None:
        await self._each(hashes, lambda engine, group: engine.top_priority(group))

    async def set_file_priority(self, info_hash: str, file_ids: list[int], priority: int) -> None:
        engine = self.engine_for(info_hash)
        if engine is self.qbittorrent:
            await engine.set_file_priority(info_hash, file_ids, priority)
            return
        try:
            await engine.set_file_priority(info_hash, file_ids, priority)
        except QbitRequestError as exc:
            if "not found" not in str(exc).lower():
                raise
            digest = info_hash.strip().lower()
            self._held.discard(digest)
            self._both.discard(digest)
            self._rows.pop(digest, None)
            await self.qbittorrent.set_file_priority(info_hash, file_ids, priority)

    async def toggle_first_last_piece_prio(self, hashes: list[str]) -> None:
        await self._each(hashes, lambda engine, group: engine.toggle_first_last_piece_prio(group))

    # --- the queue: qBittorrent's share as asked; the engine's share asks nothing (``DeadlineEngine.force_start``) ---
    async def force_start(self, hashes: list[str], value: bool = True) -> None:
        await self._each(hashes, lambda engine, group: engine.force_start(group, value))

    async def add_tags(self, hashes: list[str], tags: str) -> None:
        await self._each(hashes, lambda engine, group: engine.add_tags(group, tags))

    async def remove_tags(self, hashes: list[str], tags: str) -> None:
        await self._each(hashes, lambda engine, group: engine.remove_tags(group, tags))

    async def focus(self, info_hash: str, *, file: int, index: list[tuple[int, int]] | None, need: int, position: int,
                    bitrate: int | None = None, playing: bool = False,
                    seek_index: list[tuple[int, int]] | None = None,
                    positions: list[int] | None = None) -> None:
        engine = self.engine_for(info_hash)
        if engine is self.qbittorrent:
            return
        await self.opening.focus(info_hash, file=file, index=index, need=need, position=position,
                                 bitrate=bitrate, playing=playing, seek_index=seek_index, positions=positions)


RECOVER_WINDOW = FALLEN_KEEP  # seconds back a restart looks for removals and audit rows (``recover``)


ABANDON_AFTER = 60.0  # s: an engine copy younger than this, or added since this process began, is never abandoned
RECOVER_TRY = 5.0  # s before ``recover_soon`` asks again while qBittorrent doesn't answer; doubled each time


def _journal_read(folder: Path | None, now: float) -> list[dict[str, Any]]:
    """The presses ``EngineRouter._journal_put`` kept within RECOVER_WINDOW of ``now`` (wall). Round 5: an older one
    is deleted, never made again: days later the member has long since chosen another copy. A file that isn't a press
    is skipped (and left for a look)."""
    if folder is None or not folder.is_dir():
        return []
    presses = []
    for path in sorted(folder.glob("*.json")):
        try:
            press = json.loads(path.read_text())
        except (OSError, ValueError):
            log.warning("unreadable engine journal entry", extra={"file": path.name})
            continue
        if not (isinstance(press, dict) and _DIGEST.match(str(press.get("hash", ""))) and path.stem == press["hash"]
                and (press.get("magnet") or press.get("torrent"))):
            continue
        if now - float(press.get("at") or 0) > RECOVER_WINDOW:
            legalhold.set_aside(path)  # unlinked, or kept aside under the legal hold
            log.info("an old kept Play add expired", extra={"hash": press["hash"]})
            continue
        presses.append(press)
    return presses


def _again(qbittorrent: QbitClient, press: dict[str, Any]) -> Callable[[], Awaitable[None]]:
    """The kept press made again into qBittorrent: the same magnet or .torrent, save path and category, Play's front
    of the queue (as the router's own ``to_qbittorrent``, less the add's force start)."""
    save_path, category = str(press.get("save_path") or ""), str(press.get("category") or "")
    top = press.get("top", True) is not False  # day 28: a race partner's (False) keeps the queue's back
    if press.get("magnet"):
        return lambda: qbittorrent.add_magnet(str(press["magnet"]), save_path=save_path, category=category,
                                              trackers=bool(press.get("trackers")), top=top)
    content = base64.b64decode(str(press["torrent"]))
    return lambda: qbittorrent.add_torrent_file(str(press.get("filename") or "press.torrent"), content,
                                                save_path=save_path, category=category, top=top)
REMOVALS = {"cancel-download": True, "delete-download": True, "remove-download": False}  # audit action -> files
# Audit actions that take a copy out of qBittorrent (torrents.py's KEEP_EXPIRED, EXPIRED_MAGNET, PT-60's refusal)
ENDS = {*REMOVALS, "expire-download", "expire-magnet", "refuse-magnet"}


async def recover_soon(state: Any, *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
    """Round 5: ``recover`` at start-up, and again with a doubling wait while qBittorrent doesn't answer, for as long
    as RECOVER_WINDOW lasts (the journal's entries expire then anyway). ``sleep``: tests inject theirs."""
    router = state.qbit
    began, wait = router.wall() if isinstance(router, EngineRouter) else time.time(), RECOVER_TRY
    while await recover(state) is None:
        if not isinstance(router, EngineRouter) or router.wall() - began + wait > RECOVER_WINDOW:
            log.warning("engine recovery gave up: qBittorrent didn't answer within RECOVER_WINDOW")
            return
        await sleep(wait)
        wait *= 2


async def recover(state: Any) -> dict[str, list[str]] | None:
    """Round 4 (TORRENT-ENGINES.md "Round 4"): the router's safety state lives in memory, so a restart (a deploy
    mid-press) forgot it. Rebuilt at start-up from qBittorrent's and the engine's lists and the audit rows
    (``submissions``, ``audit``), each of the three flows as the router keeps it while running:

    - **pending** (item 7): a Play add the engine took and hadn't listed yet, kept on disk (``journal``: a
      ``submissions`` row can't make it again, its catalog link is a search's in-memory token), that neither client
      lists and nothing removed, kept or expired since (an ``audit`` row after it): ``_pending``, timed from the press,
      as the adder. The usual ``_settle`` then rescues it into qBittorrent if the engine still doesn't list it after
      PENDING_WAIT, or at once while the engine doesn't answer.
    - **fallen** (items 8, round 3): an unfinished engine copy qBittorrent also lists is a fall-back's: qBittorrent's,
      and the engine's copy goes without its files. An engine copy nobody's press recorded (no ``submissions`` row at
      all) is an abandoned one: it goes with the files it wrote, unless they are anyone else's (``_discard``).
    - **removed** (round 3): a member's removal of the last RECOVER_WINDOW, with no add of the hash since and the
      engine no longer holding it: ``_removed``, so a hand-over that lands later still loses the copy as asked.

    Returns what it rebuilt, by flow, or None when qBittorrent didn't answer: nothing is judged then
    (``recover_soon`` asks again)."""
    router = state.qbit
    if not isinstance(router, EngineRouter):
        return {}
    try:
        qrows = await router.qbittorrent.torrents()
    except QbitError as exc:
        log.warning("engine recovery waits: qBittorrent didn't answer", extra={"error": str(exc)[:200]})
        return None
    try:
        router.opening._read_cache.clear()
        erows: list[dict[str, Any]] | None = await asyncio.wait_for(router.opening.torrents(), HEALTH_WAIT)
    except (QbitError, asyncio.TimeoutError, ValueError):
        erows = None
    queued = {str(r.get("hash", "")).lower() for r in qrows}
    engine = {str(r.get("hash", "")).lower(): r for r in erows or []}
    since = router.wall() - RECOVER_WINDOW

    def read() -> tuple[list[Any], list[Any], set[str]]:
        with state.db.connect() as conn:
            adds = conn.execute(
                "SELECT lower(info_hash), username, kind, source, provider, created_at FROM submissions "
                "WHERE created_at >= ? AND info_hash IS NOT NULL ORDER BY created_at", (since,)).fetchall()
            audits = conn.execute("SELECT lower(target), lower(detail), username, action, created_at FROM audit "
                                  "WHERE created_at >= ? ORDER BY created_at", (since,)).fetchall()
            marks = ",".join("?" * len(engine))
            known = {str(r[0]) for r in conn.execute(
                f"SELECT DISTINCT lower(info_hash) FROM submissions WHERE lower(info_hash) IN ({marks})",  # noqa: S608
                list(engine))} if engine else set()
        return adds, audits, known

    adds, audits, known = await asyncio.to_thread(read)
    last_add: dict[str, Any] = {}
    for row in adds:
        last_add[str(row[0])] = row
    ended: dict[str, float] = {}  # hash -> the latest audit row about it
    removals: dict[str, Any] = {}
    for target, detail, username, action, at in audits:
        digest = detail if detail and len(detail) in (40, 64) else target
        if action in ENDS:  # round 5: only what removes a copy ends a kept press (a keep or a hide doesn't)
            ended[digest] = float(at)
        if action in REMOVALS and username:
            removals[digest] = (username, REMOVALS[action], float(at))
    rebuilt: dict[str, list[str]] = {"pending": [], "fallen": [], "abandoned": [], "removed": [], "unknown": []}
    now, wall = time.monotonic(), router.wall()
    presses = await asyncio.to_thread(_journal_read, router.journal, wall)
    # Round 5 (desk review, MAJOR): recovery runs beside live requests, and the Play route writes its submissions row
    # only after the add returns (or never, on "database is locked"). So a hash this process's router took, or a kept
    # press, is known whatever the table says.
    known |= set(router._pending) | router._held | {str(p["hash"]) for p in presses}

    for digest, row in engine.items():
        if digest in queued and float(row.get("progress") or 0) < 1:
            router._fall_back(digest)
            router._drop(digest)  # qBittorrent's copy writes these files: never deleted
            rebuilt["fallen"].append(digest)
        elif digest not in queued and digest not in known:
            added = float(row.get("added_on") or 0)
            if added <= 0 or added >= router.started_at or wall - added < ABANDON_AFTER:
                continue  # added since this process began, too young, or not known when: never deleted when unsure
            # Merge desk review of round 5 (MAJOR): "no submissions row" is no proof nobody pressed (the row write
            # swallows "database is locked"; the journal goes once the engine lists the copy), so recovery never
            # deletes a copy's files on it: an old copy nobody is known to hold is left to the engine (it hands it to
            # qBittorrent when complete, an ordinary download then). Only the live router abandons, on a refusal it saw.
            rebuilt["unknown"].append(digest)
    for press in presses:
        digest, at = str(press["hash"]), float(press.get("at") or 0)
        if digest in router._pending:
            continue  # desk review: a live re-press since the restart is newer than the journal's
        if digest in queued or digest in engine or ended.get(digest, 0.0) > at:
            router._journal_drop(digest)  # listed after all, or removed, kept or expired since: settled
            continue
        router._pending[digest] = (now - max(0.0, wall - at), press.get("account"), _again(router.qbittorrent, press))
        rebuilt["pending"].append(digest)
    for digest, (username, files, at) in removals.items():
        added_since = digest in last_add and float(last_add[digest][5]) > at
        if added_since or digest in engine:
            continue  # added again since (a new download), or the engine still holds it (that delete failed)
        router._removed[digest] = (now + REMOVED_KEEP - max(0.0, wall - at), files, username, at)
        rebuilt["removed"].append(digest)
    if any(rebuilt.values()):
        log.warning("engine recovery after a restart", extra={k: len(v) for k, v in rebuilt.items()})
    router._settle(set(engine) if erows is not None else None)  # rescues what is already past PENDING_WAIT
    return rebuilt
