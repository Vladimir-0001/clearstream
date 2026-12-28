"""Better title artwork from the administrator's connectors (day 29; docs/CATALOG.md "Day 29: artwork connectors").

Cinemeta gives each title one poster and one backdrop. TMDB and Fanart.tv offer many of each, with languages and votes,
plus title logos and episode pictures. This module picks one of each by rule (``pick_*``) and the catalog shows the
picks in place of Cinemeta's (``EntertainmentCatalog._normal``); with a connector off or failing, Cinemeta's stay.

**Who asks.** Nobody: lookups run only from the server's own sweep (``ArtSources.round``) over the household titles
(the title index's shared entries: the library and Browse lists, what every member is shown anyway). A member's search,
title sheet or play never starts one, waits on one or changes one, and a call carries only the title's id and the
key. So the picks are household state, like Browse's pages (docs/SECURITY.md "Day 29: connectors").

**Rules.**
- Hero (``backdrop``): a textless backdrop (no language), the best by votes (``score``), measured for brightness
  (``luma``, the mean of a 16x9 grey thumbnail); one darker than DARK is skipped while a brighter one is left.
- Logo: the title's logo in the household language (else English), TMDB's best voted PNG, else Fanart.tv's most liked.
- Card (``poster``): the best voted poster in the household language (else English, else any).
- Episodes: TMDB's still of each episode (the page shows it where the NAS has no frame of its own).
- Synopsis (``overview``, bugfinder #266): TMDB's English overview, shown only where Cinemeta has no description
  (an obscure or foreign film's page said "No synopsis is available" while TMDB had one).

TMDB allows about 50 requests a second; this asks at most 4 (``TMDB_GAP``) and Fanart.tv 1 a second, and a 429 ends
the round. The picks are kept in one JSON file beside the title index, at most MAX_TITLES, refreshed after FRESH.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import httpx

from app import jobs

log = logging.getLogger("clearstream.artsource")

TMDB_API = "https://api.themoviedb.org/3"
TMDB_IMG = "https://image.tmdb.org/t/p/"
FANART_API = "https://webservice.fanart.tv/v3"
# The TMDB rendition each role is fetched at. artwork.widths_for tells the roles apart by it.
POSTER_SIZE, BACKDROP_SIZE, LOGO_SIZE, STILL_SIZE, LOOK_SIZE = "w500", "w1280", "original", "w300", "w300"
FILE_NAME = "artpicks.json"
FILE_VERSION = 1
MAX_TITLES = 4000  # as the title index's
FRESH = 30 * 86400  # picks are looked up again after this
MISSING_RETRY = 7 * 86400  # a title no connector knows is asked about again after this
FAILED_RETRY = 3600  # a lookup that failed (network, 5xx) is tried again after this
ROUND_TITLES = 60  # titles per round: about 130 TMDB calls (32 s at TMDB_GAP); a few hundred titles an hour
ROUND_EVERY = 600.0
FIRST_ROUND_AFTER = 60.0  # after startup: Browse's warm-up and the library scan come first
TMDB_GAP = 0.25
FANART_GAP = 1.0
DARK = 60.0  # mean luma (0-255) below which a backdrop is too dark for the hero
LOOKS = 3  # backdrop candidates measured for brightness, best voted first
OVERVIEW_MAX = 6000  # as the catalog's description
MAX_SEASONS = 40
SEASONS_PER_CALL = 20  # TMDB's append_to_response limit
MAX_JSON = 4 * 1024 * 1024
GENRE_TOP = 40  # of each genre's popular list (catalog_titles), after the library and Browse
# The most wanted titles whose picks are pre-encoded for everyone: about 400 KB each, so well under the household
# folder's 256 MB, which would otherwise trim and remake the same files every round.
PREWARM_TITLES = 300
LOOK_MAX_BYTES = 512 * 1024


class Limited(Exception):
    """An upstream said 429: this round stops."""


class Gap:
    """At most one call per ``seconds`` (shared by every lookup of one service)."""

    def __init__(self, seconds: float) -> None:
        self.seconds, self._next, self._lock = seconds, 0.0, asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            delay = self._next - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next = time.monotonic() + self.seconds


def score(vote_average: Any, vote_count: Any) -> float:
    """Votes, shrunk toward 5 for few votes: a 10 from one voter is worth less than an 8 from twenty."""
    try:
        average, count = float(vote_average or 0), float(vote_count or 0)
    except (TypeError, ValueError):
        return 0.0
    return (average * count + 5.0 * 3) / (count + 3)


def _language(image: dict[str, Any]) -> str | None:
    lang = image.get("iso_639_1")
    return None if lang in (None, "", "xx", "00") else str(lang)


def _best(images: Iterable[dict[str, Any]], *, key: Callable[[dict[str, Any]], float]) -> dict[str, Any] | None:
    return max(images, key=key, default=None)


def tmdb_score(image: dict[str, Any]) -> float:
    # A bigger image wins a tie: 4K over 1080p for the same votes.
    return score(image.get("vote_average"), image.get("vote_count")) + min(int(image.get("width") or 0), 4000) / 1e6


def pick_poster(posters: list[dict[str, Any]], language: str) -> str | None:
    for wanted in (language, "en", None):
        found = _best((p for p in posters if p.get("file_path") and (wanted is None or _language(p) == wanted)),
                      key=tmdb_score)
        if found:
            return f"{TMDB_IMG}{POSTER_SIZE}{found['file_path']}"
    return None


def pick_logo(tmdb_logos: list[dict[str, Any]], fanart_logos: list[dict[str, Any]], language: str) -> str | None:
    """A PNG logo (an SVG can't be resized here): TMDB's best voted in the language, else Fanart.tv's most liked."""
    for wanted in dict.fromkeys((language, "en")):
        found = _best((g for g in tmdb_logos
                       if str(g.get("file_path", "")).endswith(".png") and _language(g) == wanted), key=tmdb_score)
        if found:
            return f"{TMDB_IMG}{LOGO_SIZE}{found['file_path']}"
        liked = _best((g for g in fanart_logos if g.get("lang") == wanted and str(g.get("url", "")).startswith(
            "https://assets.fanart.tv/") and str(g["url"]).endswith(".png")),
            key=lambda g: float(g.get("likes") or 0))
        if liked:
            return str(liked["url"])
    return None


def backdrop_candidates(tmdb_backdrops: list[dict[str, Any]], fanart_backgrounds: list[dict[str, Any]]) -> list[str]:
    """Textless backdrops, best first: TMDB's by votes, then Fanart.tv's by likes (its backgrounds carry no text)."""
    tmdb = sorted((b for b in tmdb_backdrops if b.get("file_path") and _language(b) is None),
                  key=tmdb_score, reverse=True)
    fanart = sorted((b for b in fanart_backgrounds if str(b.get("url", "")).startswith("https://assets.fanart.tv/")
                     and str(b["url"]).endswith(".jpg") and b.get("lang") in (None, "", "00")),
                    key=lambda b: float(b.get("likes") or 0), reverse=True)
    return [f"{TMDB_IMG}{BACKDROP_SIZE}{b['file_path']}" for b in tmdb] + [str(b["url"]) for b in fanart]


def look_url(url: str) -> str:
    """A small rendition to measure brightness on (TMDB has one; Fanart.tv's are measured whole)."""
    return url.replace(f"/t/p/{BACKDROP_SIZE}/", f"/t/p/{LOOK_SIZE}/", 1)


def pick_backdrop(candidates: list[str], lumas: dict[str, float | None]) -> tuple[str | None, float | None]:
    """The first candidate measured bright enough; else the brightest measured; else the first."""
    measured = [(url, lumas[url]) for url in candidates if lumas.get(url) is not None]
    for url, value in measured:
        if value is not None and value >= DARK:
            return url, value
    if measured:
        return max(measured, key=lambda m: m[1] or 0.0)
    return (candidates[0], None) if candidates else (None, None)


async def luma(data: bytes) -> float | None:
    """Mean brightness (0-255) of a JPEG or PNG, from a 16x9 grey thumbnail ffmpeg makes; None if it can't."""
    from app.artwork import input_format

    fmt = input_format(data)
    if fmt is None or not shutil.which("ffmpeg"):
        return None
    proc = await asyncio.create_subprocess_exec(
        *jobs.low_priority(), shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
        "-threads", "1", "-max_pixels", "40000000", "-protocol_whitelist", "pipe", "-f", fmt, "-i", "pipe:0",
        "-vf", "scale=16:9,format=gray", "-frames:v", "1", "-f", "rawvideo", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _err = await asyncio.wait_for(proc.communicate(data), 20)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return None
    return sum(out) / len(out) if proc.returncode == 0 and out else None


class ArtSources:
    """The household titles' picks (event loop only, except the file's read and write in a worker thread)."""

    def __init__(self, http: httpx.AsyncClient, store: Any, path: Path | None, language: str = "en",
                 measure: Callable[[bytes], Any] = luma) -> None:
        self.http, self.store, self.path, self.language, self.measure = http, store, path, language, measure
        self.picks: dict[str, dict[str, Any]] = {}  # imdb id -> its picks (household titles only)
        self.calls = {"tmdb": 0, "fanarttv": 0, "looks": 0}  # upstream calls made, for tests and logs
        self._tmdb_gap, self._fanart_gap = Gap(TMDB_GAP), Gap(FANART_GAP)
        self.changed: Callable[[str], None] | None = None  # identity -> drop parsed copies (``attach``)
        # Day 36: (kind, id, TMDB's details, TMDB's id) -> keep the age rating they carry (``ratings.Ratings.take``)
        self.rated: Callable[[str, str, dict[str, Any], int], Any] | None = None
        self.loaded = False

    # --- reading ------------------------------------------------------------------------------------------------
    def get(self, identity: str) -> dict[str, Any] | None:
        """This title's picks, with full URLs, or None (never looked up, or nothing found)."""
        found = self.picks.get(identity)
        if not found or found.get("missing") or found.get("failed"):
            return None
        return found

    def due(self, kind: str, identity: str, now: float) -> bool:
        found = self.picks.get(identity)
        if found is None:
            return True
        if not found.get("failed") and not found.get("missing") and "overview" not in found:
            return True  # picks from before bugfinder #266 carry no synopsis yet: asked again once, most wanted first
        wait = FAILED_RETRY if found.get("failed") else MISSING_RETRY if found.get("missing") else FRESH
        return now - float(found.get("at") or 0) >= wait

    # --- calling ------------------------------------------------------------------------------------------------
    async def _json(self, service: str, url: str, params: dict[str, str]) -> dict[str, Any] | None:
        """One GET; None on 404. Raises Limited on 429 and httpx.HTTPError on anything else that isn't 200. Never logs
        the URL (it holds the key)."""
        await (self._tmdb_gap if service == "tmdb" else self._fanart_gap).wait()
        self.calls[service] += 1
        answer = await self.http.get(url, params=params, follow_redirects=False,
                                     headers={"Accept": "application/json"}, timeout=15.0)
        if answer.status_code == 404:
            return None
        if answer.status_code == 429:
            raise Limited(service)
        from app import connectors  # imported where used, as below

        if answer.status_code in (401, 403):  # day 31: the key stopped working; its card and Settings say so
            connectors.refused(self.store, service)
        if answer.status_code != 200:
            raise httpx.HTTPStatusError("upstream", request=answer.request, response=answer)
        connectors.accepted(self.store, service)
        if len(answer.content) > MAX_JSON:
            raise httpx.DecodingError("too large")
        body = answer.json()
        return body if isinstance(body, dict) else None

    async def find(self, kind: str, identity: str) -> int | None:
        """TMDB's id of this IMDb title, or None when it has none (404, or no result of the kind)."""
        key = self.store.value("tmdb", "api_key")
        found = await self._json("tmdb", f"{TMDB_API}/find/{identity}", {"api_key": key, "external_source": "imdb_id"})
        results = (found or {}).get("movie_results" if kind == "movie" else "tv_results") or []
        if not results or not isinstance(results[0], dict) or not isinstance(results[0].get("id"), int):
            return None
        return int(results[0]["id"])

    async def details(self, kind: str, tmdb_id: int, extra: str,
                      params: dict[str, str] | None = None) -> dict[str, Any] | None:
        """One TMDB title with ``extra`` appended (``append_to_response``); None on 404."""
        key = self.store.value("tmdb", "api_key")
        path = "movie" if kind == "movie" else "tv"
        return await self._json("tmdb", f"{TMDB_API}/{path}/{tmdb_id}",
                                {"api_key": key, "append_to_response": extra, **(params or {})})

    async def _tmdb(self, kind: str, identity: str) -> dict[str, Any] | None:
        key = self.store.value("tmdb", "api_key")
        tmdb_id = await self.find(kind, identity)
        if tmdb_id is None:
            return None
        languages = ",".join(dict.fromkeys((self.language, "en", "null")))
        # Day 36 (docs/PARENTAL.md): the age rating rides on this call (``release_dates`` for a film,
        # ``content_ratings``
        # for a show), so a new title's rating costs no request of its own.
        extra = "images,release_dates" if kind == "movie" else "images,external_ids,content_ratings"
        details = await self.details(kind, tmdb_id, extra, {"include_image_language": languages})
        if details is None:
            return None
        if self.rated is not None:
            self.rated(kind, identity, details, tmdb_id)
        details["stills"] = {}
        if kind == "series":
            seasons = sorted({s.get("season_number") for s in details.get("seasons") or []
                              if isinstance(s, dict) and isinstance(s.get("season_number"), int)
                              and s["season_number"] > 0})[:MAX_SEASONS]
            for start in range(0, len(seasons), SEASONS_PER_CALL):
                batch = seasons[start:start + SEASONS_PER_CALL]
                got = await self._json("tmdb", f"{TMDB_API}/tv/{tmdb_id}", {
                    "api_key": key, "append_to_response": ",".join(f"season/{n}" for n in batch)}) or {}
                for n in batch:
                    for ep in (got.get(f"season/{n}") or {}).get("episodes") or []:
                        if isinstance(ep, dict) and isinstance(ep.get("episode_number"), int) and ep.get("still_path"):
                            details["stills"][f"{n}:{ep['episode_number']}"] = str(ep["still_path"])
        return details

    async def _fanart(self, kind: str, identity: str, tmdb: dict[str, Any] | None) -> dict[str, Any]:
        key = self.store.value("fanarttv", "api_key")
        if kind == "movie":
            url = f"{FANART_API}/movies/{identity}"
        else:
            tvdb = ((tmdb or {}).get("external_ids") or {}).get("tvdb_id")
            if not isinstance(tvdb, int):
                return {}
            url = f"{FANART_API}/tv/{tvdb}"
        return await self._json("fanarttv", url, {"api_key": key}) or {}

    async def _look(self, url: str) -> float | None:
        """The brightness of one candidate, from its small rendition (no key is sent: image hosts are public)."""
        from app.artwork import allowed

        small = look_url(url)
        if not allowed(small):
            return None
        self.calls["looks"] += 1
        try:
            async with self.http.stream("GET", small, follow_redirects=False, timeout=15.0) as answer:
                if answer.status_code != 200:
                    return None
                data = bytearray()
                async for chunk in answer.aiter_bytes():
                    data += chunk
                    if len(data) > LOOK_MAX_BYTES:
                        return None
            return await self.measure(bytes(data))
        except httpx.HTTPError:
            return None

    async def lookup(self, kind: str, identity: str) -> dict[str, Any]:
        """Ask the connectors that are on about one title and pick. Raises Limited on a 429."""
        tmdb_on, fanart_on = self.store.ready("tmdb"), self.store.ready("fanarttv")
        now = time.time()
        try:
            tmdb = await self._tmdb(kind, identity) if tmdb_on else None
            fanart = await self._fanart(kind, identity, tmdb) if fanart_on else {}
        except Limited:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            log.info("artwork lookup failed", extra={"title": identity, "error": exc.__class__.__name__})
            return {"failed": True, "at": now}
        images = (tmdb or {}).get("images") or {}
        logos = fanart.get("hdmovielogo" if kind == "movie" else "hdtvlogo") or []
        logos += fanart.get("movielogo" if kind == "movie" else "clearlogo") or []
        backgrounds = fanart.get("moviebackground" if kind == "movie" else "showbackground") or []
        candidates = backdrop_candidates(images.get("backdrops") or [], backgrounds)
        lumas: dict[str, float | None] = {}
        for url in candidates[:LOOKS]:
            lumas[url] = await self._look(url)
            if (lumas[url] or 0) >= DARK:
                break
        backdrop, light = pick_backdrop(candidates, lumas)
        overview = (tmdb or {}).get("overview")  # no ``language`` asked: TMDB's default, English, as Cinemeta's text
        picks = {"overview": " ".join(overview.split())[:OVERVIEW_MAX] if isinstance(overview, str) else "",
                 "poster": pick_poster(images.get("posters") or [], self.language), "backdrop": backdrop,
                 "luma": None if light is None else round(light, 1), "logo": pick_logo(images.get("logos") or [], logos,
                                                                                         self.language),
                 "stills": (tmdb or {}).get("stills") or {}, "at": now}
        if not any(picks[k] for k in ("poster", "backdrop", "logo", "stills", "overview")):
            return {"missing": True, "at": now}
        return picks

    # --- the sweep ----------------------------------------------------------------------------------------------
    def on(self) -> bool:
        return self.store.ready("tmdb") or self.store.ready("fanarttv")

    async def round(self, titles: Iterable[tuple[str, str]], limit: int = ROUND_TITLES) -> int:
        """Look up to ``limit`` due titles of ``titles`` ((kind, id), most wanted first). Returns how many changed."""
        if not self.on():
            return 0
        changed, asked, now = 0, 0, time.time()
        for kind, identity in titles:
            if asked >= limit:
                break
            if not self.due(kind, identity, now):
                continue
            asked += 1
            try:
                found = await self.lookup(kind, identity)
            except Limited as exc:
                log.info("artwork connector asked us to slow down; round ended", extra={"connector": str(exc)})
                break
            before = self.picks.get(identity)
            if found.get("failed") and before and not before.get("failed"):
                before["at"] = found["at"] - FRESH + FAILED_RETRY  # keep the old picks; try again in an hour
                before.setdefault("overview", "")  # #1118 r1: pre-#266 picks too (due() asks again at once without it)
                continue
            self.picks[identity] = found
            if _shown(before) != _shown(found):
                changed += 1
                if self.changed is not None:
                    self.changed(identity)
        if len(self.picks) > MAX_TITLES:
            for identity in sorted(self.picks, key=lambda i: float(self.picks[i].get("at") or 0))[
                    :len(self.picks) - MAX_TITLES]:
                self.picks.pop(identity, None)
        if asked:
            await asyncio.to_thread(self.save)
        return changed

    # --- the file -----------------------------------------------------------------------------------------------
    def load(self) -> None:
        if self.path is None:
            self.loaded = True
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if isinstance(raw, dict) and raw.get("version") == FILE_VERSION and raw.get("language") == self.language:
            self.picks = {k: v for k, v in (raw.get("picks") or {}).items() if isinstance(v, dict)}
        self.loaded = True

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_name(f".{self.path.name}.part")
        part.write_text(json.dumps({"version": FILE_VERSION, "language": self.language, "picks": self.picks}),
                        encoding="utf-8")
        os.replace(part, self.path)


def _shown(picks: dict[str, Any] | None) -> tuple[Any, ...]:
    picks = picks or {}
    stills = tuple(sorted((picks.get("stills") or {}).items()))
    return (*(picks.get(k) for k in ("poster", "backdrop", "logo", "overview")), stills)


def still_url(path: str) -> str:
    return f"{TMDB_IMG}{STILL_SIZE}{path}"


# --- the app's wiring ---------------------------------------------------------------------------------------------
def of(state: Any) -> ArtSources:
    """The app's picks (one per AppState), attached to the catalog (``EntertainmentCatalog.art_picks``)."""
    found: ArtSources | None = getattr(state, "_artsources", None)
    if found is None:
        from app import connectors

        settings = state.settings
        found = ArtSources(state.http, connectors.of(state), (settings.cache_dir or settings.data_dir / "cache")
                           / FILE_NAME, settings.household_language)
        found.load()
        state._artsources = found
        attach(state, found)
        from app import ratings

        found.rated = ratings.of(state).take
    return found


def attach(state: Any, sources: ArtSources) -> None:
    catalog = getattr(state, "entertainment", None)
    if catalog is None:
        return
    catalog.art_picks = sources.get

    def changed(identity: str) -> None:
        # As an administrator's "Wrong artwork" mark (routers/entertainment.py mark_artwork): every parsed and
        # serialized copy of the title goes, so the next answer has the new picks.
        catalog.forget_parsed(identity)
        with catalog._index_lock:
            catalog._stale |= {f"/meta/{kind}/{identity}.json" for kind in ("movie", "series")}
        for bodies in (getattr(state, "_title_bodies", None) or {}).values():
            for kind in ("movie", "series"):
                bodies.pop((kind, identity), None)

    sources.changed = changed


def household_titles(state: Any) -> list[tuple[str, str]]:
    """The titles every member is shown, most wanted first: the library, then Browse by its place and popularity."""
    from app import titleindex

    index = titleindex.of(state)
    entries = sorted(index.entries.values(), key=lambda e: (not e.library, e.place, -(e.popularity or 0)))
    return [(e.kind, e.id) for e in entries]


async def catalog_titles(state: Any, top: int = GENRE_TOP) -> list[tuple[str, str]]:
    """The first ``top`` of every genre's popular list, films and shows, by rank across genres: where Home's
    recommendations (app/recommend.py) draw their hero and rows from. The server's own fetch of every genre, the same
    whoever is in the household, never the pages a member's tastes asked for (those follow its watches and My List)."""
    from app.entertainment import GENRES

    lists: list[list[tuple[str, str]]] = []
    for kind in ("movie", "series"):
        for genre in GENRES:
            try:
                page = await state.entertainment.popular(kind, genre)
            except Exception:  # noqa: BLE001 - one list that fails leaves the others
                log.info("a genre list for artwork was unavailable", extra={"kind": kind, "genre": genre})
                continue
            lists.append([(kind, t.id) for t in page[:top]])
    return [entry for rank in range(top) for entry in (one[rank] for one in lists if rank < len(one))]


def first_titles(settings: Any) -> list[tuple[str, str]]:
    """CLEARSTREAM_ART_SWEEP_FIRST's titles ("movie/tt…", "series/tt…"); anything else is ignored."""
    out = []
    for entry in getattr(settings, "art_sweep_first", None) or []:
        kind, _, identity = str(entry).strip().partition("/")
        if kind in ("movie", "series") and re.fullmatch(r"tt\d{5,12}", identity):
            out.append((kind, identity))
    return out


async def sweep_titles(state: Any, sources: ArtSources) -> list[tuple[str, str]]:
    """One round's order: the server's configured first titles, the household titles, then (a connector on) every
    genre's popular top."""
    titles = first_titles(state.settings) + household_titles(state)
    if sources.on():
        titles += await catalog_titles(state)
    return list(dict.fromkeys(titles))


async def run_forever(state: Any) -> None:
    """The sweep: a round every ROUND_EVERY seconds, while a connector is on. Then pre-encodes the picks it found
    into the household art folder (artwork.ArtCache.prewarm_household), so every member's first view is a hit."""
    from app import artwork, ratings

    await asyncio.sleep(FIRST_ROUND_AFTER)
    while True:
        try:
            sources = await asyncio.to_thread(of, state) if getattr(state, "_artsources", None) is None else of(state)
            titles = await sweep_titles(state, sources)
            await sources.round(titles)
            await ratings.of(state).round(sources, titles)  # day 36: the library's age ratings, a few a round
            artwork.prewarm_household(state, wanted_images(sources, titles[:PREWARM_TITLES]))
        except asyncio.CancelledError:
            raise
        except Exception:  # one bad round never ends the sweep
            log.exception("artwork sweep round failed")
        await asyncio.sleep(ROUND_EVERY)


def wanted_images(sources: ArtSources, titles: Iterable[tuple[str, str]]) -> list[str]:
    """The picked images of these titles, in their order: backdrop, logo and poster of each."""
    out: list[str] = []
    for _kind, identity in titles:
        picks = sources.get(identity)
        if picks:
            out += [u for u in (picks.get("backdrop"), picks.get("logo"), picks.get("poster")) if u]
    return out
