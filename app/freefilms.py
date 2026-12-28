"""Day 32 (docs/FREE-FILMS.md): films a fresh install can watch before anything is downloaded.

The stranger walkthrough of day 31 ended at "Downloads need a VPN": no library, no VPN, nothing to press. The owner's
words: self-sufficient, idiot-proof, beautiful. So Home leads with a short, hand-picked list of films that are in the
public domain or openly licensed, each one a plain MP4 on the Internet Archive that plays over HTTPS: no torrent, no
VPN, no download client.

**Only what the archive itself marks.** Each film below names the licence the archive's own item page gives it
(``licenseurl``) and links that page: Home shows the licence on the card and the source in the shelf. Nothing here is
found by search; an item joins the list by someone reading its page (docs/FREE-FILMS.md "Adding a film").

**A fetch makes an ordinary library file.** Pressing Play on one of these films fetches its MP4 (eight ranges at once:
the archive gives about 1 MB/s to a connection but scales with connections, docs/FREE-FILMS.md "Measured") into a
library root of its own, ``free_root``, then indexes it. From there it is any other film: the same title sheet, player,
resume point, hand-off and HLS fallback, and the household's Get & play never knows the difference. The downloads
folder can't take it (the app mounts it read-only), and a stream proxy would lose the player's other half.

**What it never does.** It asks only ``archive.org`` and its ``*.archive.org`` storage hosts, over HTTPS, and follows
a redirect only to those (never another host or plain HTTP). A file is kept only when it is a whole MP4 (its length
as the archive said, an ``ftyp`` box first); anything else is thrown away with its half file, and the person gets
words, not a status code. A fetch refuses when the drive hasn't the room (the same floor as the data folder's),
runs at most ``MAX_RUNNING`` at once, and asks the archive nothing for a film that is already here.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app import grab, playeronly

log = logging.getLogger(__name__)

MAX_RUNNING = 2  # fetches at once, whoever asks (each is eight connections to the archive)
PARTS = 8  # ranges fetched at the same time: the archive's per-connection speed is low, but scales with connections
BLOCK = 1024 * 1024  # bytes gathered before one write
MAX_REDIRECTS = 3
MIN_BYTES = 1024 * 1024  # a "film" smaller than this is an error page
MAX_BYTES = 2 * 1024**3
DEADLINE = 20 * 60.0  # s a fetch may take altogether
READ_TIMEOUT = 30.0  # s without a byte from the archive: this part gives up
ARCHIVE = "archive.org"
CC_BY_3 = "https://creativecommons.org/licenses/by/3.0/"
PD = "https://creativecommons.org/licenses/publicdomain/"
RUNS = "_free_runs"  # state attribute: imdb -> Run (privacy_manifest.py)

PUBLIC_DOMAIN = "Public domain in the US"  # not everywhere: another country may count from the maker's death


@dataclass(frozen=True)
class Film:
    imdb: str  # the catalog's id: the card opens the title sheet like any title
    title: str
    year: str
    minutes: int
    ia: str  # the archive's item
    file: str  # the MP4 inside it that plays
    size: int  # bytes, as the item lists it (only to size the wait and check the room)
    licence: str  # what the archive's item page says, in short
    licence_url: str
    sha1: str = ""  # the archive's own checksum of ``file`` (its item metadata); a download is kept only if it matches
    credit: str = ""  # the author line a CC BY licence asks to be shown ("© Blender Foundation")

    @property
    def licence_line(self) -> str:
        """What a card and the sheet print: the licence, and the credit the licence requires."""
        return f"{self.licence} · {self.credit}" if self.credit else self.licence

    @property
    def source_url(self) -> str:
        return f"https://archive.org/details/{self.ia}"

    @property
    def download_url(self) -> str:
        return f"https://{ARCHIVE}/download/{self.ia}/{self.file}"

    @property
    def file_name(self) -> str:
        """The library's name for it: "Title (Year).mp4", which the library matches to the film by name."""
        return f"{self.title} ({self.year}).mp4"

    @property
    def poster(self) -> str:
        return f"https://images.metahub.space/poster/small/{self.imdb}/img"


# A Trip to the Moon (1902) is left out on purpose: the library's name matcher (app/releases.py ``_YEAR``) reads
# years from 1920, so no file name could match that film (docs/FREE-FILMS.md "Known limits").
# Quick films first: the first Play a stranger makes arrives in seconds (62 MB), the long ones follow.
FILMS: tuple[Film, ...] = (
    Film("tt1254207", "Big Buck Bunny", "2008", 10, "BigBuckBunny_124", "Content/big_buck_bunny_720p_surround.mp4",
         61_878_609, "CC BY 3.0", CC_BY_3,
         sha1="3bdcef855ca17af11e96b8f8dbaeb4d3e54b996a",
         credit="© Blender Foundation"),
    Film("tt0807840", "Elephants Dream", "2006", 11, "ElephantsDream", "ed_1024.mp4",
         67_835_590, "CC BY", "https://creativecommons.org/licenses/by/3.0/us/",
         sha1="010d46d8eafcae7b3c447d2958ef3b537cb9ab81",
         credit="© Blender Foundation"),
    Film("tt1727587", "Sintel", "2010", 14, "Sintel", "sintel-2048-stereo_512kb.mp4",
         77_410_288, "CC BY 3.0", CC_BY_3,
         sha1="1918a22b3e9829605a3656949b0b5e2b96a4583b",
         credit="© Blender Foundation"),
    Film("tt0017925", "The General", "1927", 79, "The_General_Buster_Keaton", "The_General_512kb.mp4",
         302_790_246, PUBLIC_DOMAIN, PD,
         sha1="997b960772c967ef396a113c11f55aed54ab1182"),
    Film("tt0037638", "Detour", "1945", 68, "Detour", "Detour_512kb.mp4", 294_622_587, PUBLIC_DOMAIN, PD,
         sha1="8da56977d9edf3276fd6e26f209896ee98933df0"),
    Film("tt0055830", "Carnival of Souls", "1962", 83, "CarnivalofSouls", "CarnivalOfSouls_512kb.mp4",
         361_757_810, PUBLIC_DOMAIN, PD,
         sha1="b7a12965adf9e0abe8f891ed90ebf714414d9e20"),
    Film("tt0032599", "His Girl Friday", "1940", 92, "his_girl_friday", "his_girl_friday_512kb.mp4",
         401_207_987, PUBLIC_DOMAIN, PD,
         sha1="21a4edfcad455da8f87546415dedda5b558d0b2e"),
    Film("tt0063350", "Night of the Living Dead", "1968", 96, "night_of_the_living_dead_dvd", "Night.mp4",
         596_399_542, PUBLIC_DOMAIN, PD,
         sha1="cb11684acc8a2e42de05ad9f8eb960dfbb6d07ff"),
    Film("tt1172203", "Sita Sings the Blues", "2008", 82, "Sita_Sings_the_Blues", "Sita_Sings_the_Blues.mp4",
         507_536_373, "CC0", "https://creativecommons.org/publicdomain/zero/1.0/",
         sha1="71a8249c722b7cb54eb1a3284f64532eb4c332ee"),
)
BY_ID = {f.imdb: f for f in FILMS}


def listed(settings: Any) -> tuple[Film, ...]:
    """What this server offers: ``FILMS``, or in the public demo what is licensed worldwide (app/demofilms.py)."""
    if getattr(settings, "demo", False):
        from app.demofilms import TITLES  # (demofilms builds on this module)

        return TITLES
    return FILMS


def by_id(settings: Any, imdb: str) -> Film | None:
    if getattr(settings, "demo", False):
        return next((f for f in listed(settings) if f.imdb == imdb), None)
    return BY_ID.get(imdb)


def kind_of(film: Film) -> str:
    """A film, except the demo's one show."""
    return str(getattr(film, "kind", "movie"))


def named(kind: str, name: str, year: str = "", settings: Any = None) -> Film | None:
    """Day 34: the listed film a library file's name says, by its title AND its year, or None. Names compared as the
    Library does (releases.normalize): "Sintel.2010.1080p.mkv" is Sintel. A name without a year is none (review of
    #473): "Night of the Living Dead.mkv" is as likely the remake, and a wrong pin would be stored for good. The demo's
    one show is the exception: its episodes' names carry no year, and nothing else is in that library."""
    from app.releases import normalize

    found = [f for f in listed(settings) if kind == kind_of(f) and normalize(f.title) == normalize(name)
             and (bool(year) or kind == "series") and f.year.startswith(year)]
    return found[0] if len(found) == 1 else None

SHELF_TITLE = "Free to watch now"
SHELF_TEXT = "Public-domain and openly licensed films from the Internet Archive. Each card says what its licence is."

# Words a person reads (the page shows them as they are).
ARCHIVE_DOWN = "The Internet Archive didn’t answer just now. Try again in a moment."
NOT_A_VIDEO = "What the Internet Archive sent wasn’t a video, so it was thrown away. Try again later."
CUT_SHORT = "The film stopped arriving part-way, so it wasn’t kept. Try again."
ELSEWHERE = "The Internet Archive pointed somewhere else, so Static stopped. Try again later."
CANT_SAVE = "Static couldn’t save the film to this drive. Check that the drive has room and isn’t read-only."
NO_ROOM = "There isn’t room on this drive for the film. Free some space, then try again."
WRONG_FILE = ("What arrived wasn’t the film Static expected (the Internet Archive’s copy has changed), so it was "
              "thrown away. Nothing was kept.")
BUSY = "Two free films are already on their way. Try again in a minute."


class Refused(Exception):
    def __init__(self, status: int, words: str) -> None:
        super().__init__(words)
        self.status = status
        self.words = words


class Failed(Exception):
    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


@dataclass
class Run:
    film: Film
    task: asyncio.Task[None] | None = None
    done: int = 0
    total: int = 0
    words: str = ""  # why it failed, when it did
    started: float = field(default_factory=time.monotonic)

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


def enabled(state: Any) -> bool:
    return bool(state.settings.free_films)


def runs(state: Any) -> dict[str, Run]:
    found: dict[str, Run] | None = getattr(state, RUNS, None)
    if found is None:
        found = {}
        setattr(state, RUNS, found)
    return found


def root_index(settings: Any) -> int | None:
    roots = settings.media_roots
    return roots.index(settings.free_root) if settings.free_root in roots else None


def path_of(settings: Any, film: Film) -> Path:
    return settings.free_root / film.file_name


def progress_of(state: Any, film: Film) -> int:
    run = runs(state).get(film.imdb)
    if run is None or not run.total:
        return 0
    return min(99, int(100 * run.done / run.total)) if run.running else min(100, int(100 * run.done / run.total))


def status(state: Any, film: Film) -> dict[str, Any]:
    """One film as a card or the sheet shows it: never a server path or a file name."""
    run = runs(state).get(film.imdb)
    # CI Turbo Slice 1: a fetch that just renamed ``half -> final`` is still running ``indexer.index_file``;
    # keep reporting ``fetching`` until the fetch task finishes so callers never read ``ready`` before the
    # library row is indexed (fixes the production & CI race on ``/api/entertainment/availability?library=true``).
    if run is not None and run.running:
        word, pct = "fetching", progress_of(state, film)
    elif path_of(state.settings, film).is_file():
        word, pct = "ready", 100
    elif run is not None and run.words:
        word, pct = "failed", 0
    else:
        word, pct = "available", 0
    out = {"id": film.imdb, "title": film.title, "year": film.year, "minutes": film.minutes, "size": film.size,
           "licence": film.licence_line, "licence_url": film.licence_url, "source_url": film.source_url,
           "state": word, "pct": pct}
    if word == "failed" and run is not None:
        out["words"] = run.words
    return out


async def astatus(state: Any, film: Film) -> dict[str, Any]:
    """``status`` off the event loop (it looks at the disk)."""
    return await asyncio.to_thread(status, state, film)


async def offer(state: Any, imdb: str, answer: dict[str, Any]) -> dict[str, Any] | None:
    """The title sheet's answer carries this for a free film (never for any other title): Play fetches it.

    Only while it is the household's best way to this film (round 2 of the desk's review): a copy already here is
    always offered (it plays); otherwise the answer must be the full one (the quick library-only answer, ``partial``,
    can't see downloads), the household must hold no films of its own (the shelf's rule) and nothing for this title may
    be downloading, or Get & play's usual path, which finds a full-quality copy, wins.

    With no VPN set up yet there is no usual path: Get & play can't fetch anything, so the free copy is the only way to
    this film, in the quick answer too and whatever else the library holds (docs/NEWCOMER-TEST.md, finding 3)."""
    film = by_id(state.settings, imdb)
    if film is None or not enabled(state):
        return None
    no_vpn = await grab.never_set_up(state)
    ready_only = playeronly.asked()

    def now() -> dict[str, Any] | None:
        if path_of(state.settings, film).is_file():
            return status(state, film)
        if ready_only:
            return None  # the store app and the demo play what's here and fetch nothing
        # A partial (library-only) answer has no downloads to say: it never offers, or Play would fetch the free copy
        # while the title downloads (round 3). The full answer follows and offers (or not). Without a VPN nothing
        # downloads, so the free copy is the only one there is: offered at once, whatever else the household has.
        if answer.get("downloads"):
            return None
        if not no_vpn and (answer.get("partial") or household_has_films(state)):
            return None
        return status(state, film)

    return await asyncio.to_thread(now)


def household_has_films(state: Any, *, any_root: bool = False) -> bool:
    """Whether the library holds a video of its own: one outside the free-films folder (``any_root``: in any folder,
    the free one too). Blocking: a worker thread."""
    with state.db.connect() as conn:
        if any_root:
            row = conn.execute("SELECT 1 FROM media WHERE kind = 'video' LIMIT 1").fetchone()
        else:
            row = conn.execute("SELECT 1 FROM media WHERE kind = 'video' AND root_index IS NOT ? LIMIT 1",
                               (root_index(state.settings),)).fetchone()
    return row is not None


async def library_empty(state: Any) -> bool:
    """True when no video is in the library at all, a fetched free film included (so "Play your files" would open
    an empty page, and once a free film is here it opens that film)."""
    return not await asyncio.to_thread(household_has_films, state, any_root=True)


def setup_hero(setup: dict[str, Any], free: dict[str, Any] | None, empty: bool) -> dict[str, Any]:
    """Day 32 (docs/FREE-FILMS.md): Home's setup hero (app/grab.py hero) on a fresh install. With the free films on, it
    says what plays right now and opens the quickest one (a member is told whom to ask for more); an
    empty library never offers "Play your files" (a member met it with nothing to explain it, user team P1-1). That
    holds with the feature off too: the action is dropped whenever ``empty``, not only for the free films."""
    actions = [a for a in setup["actions"] if not (empty and a["href"] == "#/library")]
    if not free:
        return {**setup, "actions": actions}
    first = free["films"][0]
    admin = any(a["href"] in ("#/connections", "#/system") for a in actions)
    more = "" if admin else " For more, ask whoever runs Static here to set up downloads."
    return {"title": "Watch something free, right now",
            "text": ("Public-domain and openly licensed films from the Internet Archive, with no download client and "
                     f"no VPN. Press Play: the film is fetched, then it starts.{more}"),
            "actions": [{"label": f"Play {first['title']}", "href": f"#/title/movie/{first['id']}"}, *actions]}


def shelf_now(state: Any) -> dict[str, Any]:
    """Home's shelf (blocking: file checks), cards shaped like any title's plus the licence as the card's one line."""
    films = []
    for film in listed(state.settings):
        info = status(state, film)
        films.append({"id": film.imdb, "kind": kind_of(film), "title": film.title, "year": film.year,
                      "poster": film.poster, "backdrop": None,
                      "reason": f"{film.licence_line} · {film.year}", "state": info["state"],
                      "licence": film.licence_line, "source_url": film.source_url})
    text, name, url = SHELF_TEXT, "Internet Archive", f"https://{ARCHIVE}/details/feature_films"
    if getattr(state.settings, "demo", False):
        from app import demofilms

        text, (name, url) = demofilms.SHELF_TEXT, demofilms.SHELF_SOURCE
    # ``source_name``: the words in ``text`` that link to ``source_url`` (app/static/free.js freeShelf).
    return {"title": SHELF_TITLE, "text": text, "source_name": name, "source_url": url, "films": films}


async def shelf(state: Any) -> dict[str, Any] | None:
    """What Home leads with on a fresh install; None when off or once the household has films of its own."""
    if not enabled(state):
        return None
    if await asyncio.to_thread(household_has_films, state):
        return None
    return await asyncio.to_thread(shelf_now, state)


# ------------------------------------------------------------------------------------------------------ fetching


def archive_url(url: httpx.URL) -> bool:
    host = url.host or ""
    return (url.scheme == "https" and (host == ARCHIVE or host.endswith("." + ARCHIVE)) and not url.userinfo
            and url.port in (None, 443))


async def probe(http: httpx.AsyncClient, film: Film) -> tuple[httpx.URL, int]:
    """Where the film really is and how long it is: the archive's download URL redirects to a storage host. Each hop
    is checked (HTTPS, the archive's own hosts), so nothing else is ever asked."""
    url = httpx.URL(film.download_url)
    for _ in range(MAX_REDIRECTS + 1):
        if not archive_url(url):
            raise Failed(ELSEWHERE)
        try:
            # Streamed and closed without reading the body: a host that ignores Range would otherwise send the film.
            async with http.stream("GET", url, headers={"Range": "bytes=0-0"}, follow_redirects=False) as resp:
                code, said = resp.status_code, resp.headers.get("content-range", "")
                where = resp.headers.get("location", "")
        except httpx.HTTPError as exc:
            log.info("free film probe failed", extra={"film": film.imdb, "error": repr(exc)[:200]})
            raise Failed(ARCHIVE_DOWN) from exc
        if code in (301, 302, 303, 307, 308):
            url = url.join(where)
            continue
        total = re.fullmatch(r"bytes 0-0/(\d+)", said)
        if code != 206 or total is None:
            log.info("free film probe answered", extra={"film": film.imdb, "status": code})
            raise Failed(ARCHIVE_DOWN)
        size = int(total.group(1))
        if not MIN_BYTES <= size <= MAX_BYTES:
            raise Failed(NOT_A_VIDEO)
        if size != film.size:
            raise Failed(WRONG_FILE)  # the item's file was replaced: it is no longer the film the list vouches for
        return url, size
    raise Failed(ELSEWHERE)


async def part(http: httpx.AsyncClient, url: httpx.URL, fd: int, first: int, last: int, run: Run) -> None:
    """Bytes ``first``..``last`` of the file, written where they belong, counted as they arrive."""
    at = first
    buffer = bytearray()

    async def flush() -> None:
        nonlocal at
        if buffer:
            data = bytes(buffer)
            buffer.clear()
            await asyncio.to_thread(os.pwrite, fd, data, at)
            at += len(data)

    try:
        async with http.stream("GET", url, headers={"Range": f"bytes={first}-{last}"}, follow_redirects=False,
                               timeout=httpx.Timeout(READ_TIMEOUT, connect=READ_TIMEOUT)) as resp:
            said = resp.headers.get("content-range", "")
            if resp.status_code != 206 or not said.startswith(f"bytes {first}-{last}/"):
                raise Failed(ARCHIVE_DOWN)
            async for chunk in resp.aiter_bytes(256 * 1024):
                take = chunk[: last + 1 - at - len(buffer)]  # never more than this part's own bytes
                buffer += take
                run.done += len(take)
                if len(buffer) >= BLOCK:
                    await flush()
            await flush()
    except httpx.HTTPError as exc:
        raise Failed(ARCHIVE_DOWN) from exc
    if at != last + 1:
        raise Failed(CUT_SHORT)


def ranges(total: int) -> list[tuple[int, int]]:
    size = -(-total // PARTS)
    return [(first, min(first + size, total) - 1) for first in range(0, total, size)]


def is_mp4(path: Path) -> bool:
    """An MP4's first box is its ``ftyp`` (a worker thread)."""
    with path.open("rb") as fh:
        return fh.read(12)[4:8] == b"ftyp"


def sha1_of(path: Path) -> str:
    """The file's SHA-1, read in blocks (a worker thread): the archive lists this for each file of an item."""
    digest = hashlib.sha1(usedforsecurity=False)
    with path.open("rb") as fh:
        while block := fh.read(BLOCK):
            digest.update(block)
    return digest.hexdigest()


def remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()


def sweep(settings: Any) -> int:
    """At startup: half files a stopped server left behind (a fetch always removes its own). Only ``*.mp4.part`` in the
    free-films folder, by the exact names found there. Blocking."""
    gone = 0
    try:
        found = [p for p in settings.free_root.iterdir() if p.name.endswith(".mp4.part") and p.is_file()]
    except OSError:
        return 0
    for path in found:
        remove(path)
        gone += 1
    return gone


async def fetch(state: Any, film: Film, run: Run) -> None:
    """The whole fetch: probe, ranges at once into a half file, check, rename into the library, index."""
    settings = state.settings
    final = path_of(settings, film)
    half = final.with_name(final.name + ".part")
    try:
        url, total = await probe(state.http, film)
        run.total = total
        fd = await asyncio.to_thread(os.open, half, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            await asyncio.to_thread(os.ftruncate, fd, total)
            jobs = [asyncio.ensure_future(part(state.http, url, fd, first, last, run)) for first, last in ranges(total)]
            try:
                await asyncio.wait_for(asyncio.gather(*jobs), DEADLINE)
            except BaseException:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)  # none still writes when the descriptor closes
                raise
            await asyncio.to_thread(os.fsync, fd)
        finally:
            await asyncio.to_thread(os.close, fd)
        if run.done != total:
            raise Failed(CUT_SHORT)
        if not await asyncio.to_thread(is_mp4, half):
            raise Failed(NOT_A_VIDEO)
        if film.sha1 and await asyncio.to_thread(sha1_of, half) != film.sha1:
            raise Failed(WRONG_FILE)
        await asyncio.to_thread(os.replace, half, final)
        index = root_index(settings)
        if index is not None:
            await asyncio.to_thread(state.indexer.index_file, index, final)
        run.done = total
    except Failed as exc:
        run.words = exc.words
    except asyncio.TimeoutError:
        run.words = ARCHIVE_DOWN
    except OSError as exc:
        log.warning("free film not saved", extra={"film": film.imdb, "error": repr(exc)[:200]})
        run.words = CANT_SAVE
    except Exception as exc:  # noqa: BLE001 - never a stack trace for a person; the log has it
        log.warning("free film failed", extra={"film": film.imdb, "error": repr(exc)[:200]})
        run.words = ARCHIVE_DOWN
    finally:
        await asyncio.to_thread(remove, half)  # gone already after a rename; a failed or cancelled fetch leaves none


def room_for(settings: Any, film: Film) -> bool:
    """Make the free folder and say whether the drive has room for the film (a worker thread). A folder that can't
    be made or read is ``Refused`` in words."""
    try:
        settings.free_root.mkdir(parents=True, exist_ok=True)
        room = shutil.disk_usage(settings.free_root).free
    except OSError as exc:
        raise Refused(409, CANT_SAVE) from exc
    return room >= film.size + settings.data_min_free_bytes


def look(settings: Any, film: Film) -> tuple[bool, bool]:
    """What the disk says before a fetch (worker thread): is the film already here, and is there room for it."""
    if path_of(settings, film).is_file():
        return True, True
    return False, room_for(settings, film)


async def start(state: Any, film: Film) -> dict[str, Any]:
    """Start fetching a film (or say how it stands): idempotent, so two presses are one fetch. Call from the loop.
    The disk is looked at once, in a worker thread; everything decided after that wait (here already, busy, the cap)
    is decided with no wait before the task exists, so a press that arrived meanwhile is seen."""
    settings = state.settings
    held = runs(state)
    before = held.get(film.imdb)
    was_running = before is not None and before.running
    here, room = await asyncio.to_thread(look, settings, film)
    run = held.get(film.imdb)
    # Another press began a run meanwhile, or the run that was going saved the film while the disk was looked at.
    meanwhile = run is not None and (run is not before or run.running or (was_running and not run.words))
    if here or meanwhile:
        return await astatus(state, film)
    if sum(1 for r in held.values() if r.running) >= MAX_RUNNING:
        raise Refused(429, BUSY)
    if not room:
        raise Refused(507, NO_ROOM)
    run = held[film.imdb] = Run(film)
    run.task = asyncio.get_running_loop().create_task(fetch(state, film, run))
    return await astatus(state, film)
