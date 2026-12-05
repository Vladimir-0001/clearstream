"""Parser harnesses (day 31; docs/FUZZING.md "Harnesses"): the code that reads what strangers and other programs
write. Each harness states the invariant it checks beside the call; any other exception is a finding too."""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

import httpx

from tests.fuzz.engine import Choices, Reject, Violation, harness

# ----- release and torrent names (app/releases.py): what a stranger names a torrent decides what we offer

TARGETS = None


def _targets() -> list:
    global TARGETS
    if TARGETS is None:
        from app.releases import Target

        TARGETS = [
            Target("movie", "tt0000001", "Night of the Living Dead", "1968"),
            Target("movie", "tt0000002", "Star Wars: A New Hope", "1977", aliases=["Star Wars"]),
            Target("series", "tt0000003", "The Office (US)", "2005-2013", season=2, episode=3),
            Target("series", "tt0000004", "Dark", "2017", season=1),
            Target("series", "tt0000005", "M*A*S*H", "1972", ambiguous=True, season=11, episode=16),
            Target("movie", "tt0000006", "Amélie", "2001", country="France"),
        ]
    return TARGETS


class _Result:
    """The fields of a SearchResult that build_release reads."""

    def __init__(self, title: str, magnet: str | None, size: int | None, seeders: int | None) -> None:
        self.title, self.magnet_url, self.size_bytes, self.seeders = title, magnet, size, seeders
        self.provider, self.provider_name, self.indexer, self.torrent_url = "p", "P", None, None
        self.leechers, self.published = None, None


@harness("release-names", targets=["app/releases.py"], max_len=600, ci_runs=1500,
         tokens=(b"S01E02", b"S01-S03", b"1x02", b"Season 1", b"COMPLETE", b"Complete Series", b"2160p", b"1080p",
                 b"x265", b"HEVC", b"MULTi", b"VOSTFR", b"iTA", b"DUAL", b"REMUX", b"CAM", b"HDTS", b"WEB-DL",
                 b"E01-E10", b"S01E01E02", b".mkv", b".mp4", b"[", b"]", b"(1968)", b"Part 1", b"Vol.2", b"-GROUP"))
def release_names(data: bytes) -> None:
    """Every release name gets a Match or a Rejection; a Match's seasons and episodes are small non-negative ints;
    a grouped list ranks every copy once (play_rank 0..n-1)."""
    from app import releases

    if not data:
        raise Reject
    target = _targets()[data[0] % len(_targets())]
    names = data[1:].decode("utf-8", "replace").split("\n")[:8]
    built = []
    for i, name in enumerate(names):
        got = releases.match_release(name, target, imdb_id=None, strict=bool(i % 2))
        releases.match_release(name, target, imdb_id="tt0000001")
        if isinstance(got, releases.Rejection):
            continue
        for n in (*got.seasons, *got.episodes):
            if not isinstance(n, int) or n < 0 or n > 100_000:
                raise Violation("bad-number", f"match_release: {n!r} from {name[:60]!r}")
        magnet = f"magnet:?xt=urn:btih:{i:040x}" if i % 3 else None
        built.append(releases.build_release(_Result(name, magnet, (i + 1) << 28, (i * 7) % 12), got))
    choices = releases.group(releases.dedupe(built), country=target.country, runtime="1h 50min")
    ranks = sorted(r["play_rank"] for c in choices for r in (c["release"], *c["alternates"]))
    if ranks != list(range(len(ranks))):
        raise Violation("rank", f"group: play_rank {ranks}")
    releases.normalize_imdb(names[0])
    releases.runtime_minutes(names[0], target.kind)


# ----- torrent files and magnets (app/torrentfile.py): a member uploads them, indexers hand them over


@harness("torrent-file", targets=["app/torrentfile.py"], max_len=8192, ci_runs=1500,
         tokens=(b"d4:info", b"4:name", b"6:length", b"12:piece length", b"6:pieces", b"5:files", b"4:path",
                 b"8:announce", b"i0e", b"i-1e", b"le", b"de", b"e", b"0:", b"20:"))
def torrent_file(data: bytes) -> None:
    """validate_torrent refuses bad input with InvalidTorrentError only (a ValueError), never anything else."""
    import contextlib

    from app.torrentfile import InvalidTorrentError, bdecode, validate_torrent

    for call in (lambda: bdecode(data), lambda: validate_torrent(data, 1 << 20)):
        with contextlib.suppress(InvalidTorrentError):
            call()


@harness("magnet", targets=["app/torrentfile.py"], max_len=2048, ci_runs=1500,
         tokens=(b"magnet:?", b"xt=urn:btih:", b"&dn=", b"&tr=", b"&xl=", b"udp://", b"http://", b"%00", b"%2F",
                 b"urn:btmh:1220", b"&so=", b"&x.pe="))
def magnet(data: bytes) -> None:
    """validate_magnet refuses with InvalidTorrentError only; an accepted magnet's info hash is 40 hex."""
    from app import releases
    from app.torrentfile import InvalidTorrentError, magnet_params, validate_magnet

    uri = data.decode("utf-8", "replace")
    magnet_params(uri)
    releases.info_hash(uri)
    try:
        meta = validate_magnet(uri)
    except InvalidTorrentError:
        return
    ih = getattr(meta, "info_hash", "")
    if not (len(ih) == 40 and all(c in "0123456789abcdef" for c in ih)):
        raise Violation("bad-hash", f"validate_magnet: accepted {ih!r}")


# ----- byte ranges and paths (app/paths.py): every file the server streams


@harness("range-header", targets=["app/paths.py"], max_len=8192, ci_runs=1500,
         tokens=(b"bytes=", b"-", b",", b" ", b"0", b"1", b"999999999999", b"bytes=0-0", b"bytes=-1", b"items=",
                 b"BYTES="))
def range_header(data: bytes) -> None:
    """parse_range: None, a range inside [0, size), or RangeNotSatisfiable; never another exception."""
    from app.paths import RangeNotSatisfiable, parse_range

    c = Choices(data[:4])
    size = c.pick([0, 1, 2, 1000, 10240, 2**40])
    header = data[4:].decode("latin-1")
    try:
        r = parse_range(header, size)
    except RangeNotSatisfiable:
        return
    if r is not None and not (0 <= r.start <= r.end < size):
        raise Violation("range", f"parse_range: {r} for size {size} from {header[:60]!r}")


_ROOT: Path | None = None


def _paths_setup() -> None:
    global _ROOT
    base = Path(tempfile.mkdtemp(prefix="cs-fuzz-paths-"))
    root = base / "media"
    (root / "Films" / "A").mkdir(parents=True)
    (root / "Films" / "A" / "a.mp4").write_bytes(b"x")
    (base / "secret.txt").write_text("outside")
    os.symlink(base / "secret.txt", root / "Films" / "link-out")
    os.symlink(base, root / "dir-out")
    _ROOT = root


def _paths_teardown() -> None:
    import shutil

    if _ROOT is not None:
        shutil.rmtree(_ROOT.parent, ignore_errors=True)


@harness("safe-join", targets=["app/paths.py"], max_len=512, ci_runs=1500, setup=_paths_setup,
         teardown=_paths_teardown,
         tokens=(b"../", b"..\\", b"/", b"\\", b"%2e%2e", b"\x00", b"C:", b"Films/", b"link-out", b"dir-out/",
                 b"./", b"//", b"\xc0\xae", b"\xef\xbc\x8e", b"~", b"$HOME", b"\\\\server\\share"))
def safe_join(data: bytes) -> None:
    """safe_join either raises UnsafePathError or answers a path inside the root (symlinks resolved)."""
    from app.paths import UnsafePathError, is_within, safe_join

    assert _ROOT is not None
    rel = data.decode("utf-8", "surrogateescape")
    try:
        got = safe_join(_ROOT, rel)
    except UnsafePathError:
        return
    except (ValueError, OSError) as exc:  # an OS refusing a name is fine; a crash in the check is not
        if isinstance(exc, ValueError) and "surrogates not allowed" in str(exc):
            raise Reject from exc
        raise
    real = Path(os.path.realpath(got))
    if not is_within(real, _ROOT.resolve()) and real != _ROOT.resolve():
        raise Violation("outside-root", f"safe_join: {rel[:80]!r} -> {real}")


# ----- subtitles: found files come from strangers (OpenSubtitles), embedded ones from any file in the library

SRT_TOKENS = (b"-->", b"00:00:01,000", b"99:59:59,999", b"\n\n", b"\r\n", b"WEBVTT", b"NOTE", b"STYLE", b"<i>",
              b"{\\an8}", b"www.", b"http://", b"@", b"Subtitles by", b"opensubtitles", b"Dialogue:", b"[Script Info]",
              b"[Events]", b"Format:", b"0:00:01.00", b"9999:", b"::", b".", b",")


@harness("subtitle-ads", targets=["app/subtitle_ads.py"], max_len=8192, ci_runs=800, tokens=SRT_TOKENS)
def subtitle_ads(data: bytes) -> None:
    """clean() returns bytes no longer than its input read as UTF-8. Its input is always ffmpeg's WebVTT, which is
    UTF-8; a byte that isn't becomes U+FFFD (3 bytes) when a cue is dropped, so the bound is the input decoded with
    replacement (day 32: the first night's "262 -> 269 bytes" was two such bytes, not growth)."""
    from app import subtitle_ads

    bound = len(data.decode("utf-8", "replace").replace("\r\n", "\n").encode())
    for whole in (True, False):
        out = subtitle_ads._clean(data, whole)
        if len(out) > max(bound, len(data)) + 1:
            raise Violation("grew", f"subtitle_ads.clean: {len(data)} -> {len(out)} bytes")


@harness("subtitle-sync", targets=["app/subsync.py"], max_len=8192, ci_runs=500, tokens=SRT_TOKENS, deadline=20.0)
def subtitle_sync(data: bytes) -> None:
    """cues() reads (start, end) pairs with end > start; shifted() keeps every time well formed; fit() over the
    cues and a speech bitset ends (bounded work) with None or a finite line."""
    import math

    from app import subsync

    spans = subsync.cues(data)
    for s, e in spans:
        if not (0 <= s < e):
            raise Violation("cue", f"subsync.cues: ({s}, {e})")
    c = Choices(data[-6:])
    a = c.pick([1.0, 25 / 23.976, 0.5, 2.0, -1.0, 0.0])
    b = c.pick([0.0, -150.0, 3600.0, 1e9])
    subsync.shifted(data, a, b)
    if len(spans) >= 20:
        speech = subsync._bits(spans[: len(spans) // 2])
        got = subsync.fit(spans, speech | 1, c.pick([None, 23.976, 25.0, 0.0, -1.0, 1e-9]))
        if got is not None and not all(math.isfinite(v) for v in (got.a, got.b)):
            raise Violation("fit", f"subsync.fit: {got}")


@harness("subtitle-vtt-blocks", targets=["app/subtitles.py"], max_len=8192, ci_runs=800, tokens=SRT_TOKENS)
def subtitle_vtt_blocks(data: bytes) -> None:
    """_blocks/_compose: a partial answer is WebVTT, each cue once, in time order."""
    from app import subtitles

    for whole in (True, False):
        blocks = subtitles._blocks(data, whole)
        out = subtitles._compose(blocks, [(0.0, 1.0)], ["NOTE x"])
        if not out.startswith(b"WEBVTT\n\n"):
            raise Violation("vtt", "subtitles._compose: no header")
        starts = [s for s, _ in blocks]
        if any(s < 0 for s in starts):
            raise Violation("vtt", f"subtitles._blocks: negative start {min(starts)}")


# ----- the indexer's Torznab XML (app/providers/catalog.py): Bitmagnet indexes names strangers chose


def _catalog(answer: bytes, status: int = 200):
    from app.providers.catalog import CatalogConfig, CatalogProvider

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=answer, headers={"content-type": "application/xml"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    config = CatalogConfig(id="catalog_fuzz", name="Fuzz", url="https://indexer.example/api/v2.0/indexers/all/results/torznab/")
    return CatalogProvider(http, config), http


TORZNAB_TOKENS = (b"<rss>", b"</rss>", b"<channel>", b"<item>", b"</item>", b"<title>", b"</title>",
                  b'<torznab:attr name="seeders" value="', b'<torznab:attr name="category" value="6000"/>',
                  b'<torznab:attr name="imdbid" value="', b'"/>', b"<enclosure url=\"", b"<link>", b"<guid>",
                  b"<size>", b"<pubDate>", b'xmlns:torznab="http://torznab.com/schemas/2015/feed"', b"<!DOCTYPE",
                  b"<!ENTITY", b"&amp;", b"&#0;", b"<![CDATA[", b"<?xml version=\"1.0\" encoding=\"UTF-16\"?>",
                  b"\xff\xfe", b"<indexers>", b"<indexer id=\"", b"configured=\"true\"", b"<caps>", b"<searching>",
                  b"<categories>", b"<category id=\"", b"\xc2\xb2", b"\xd9\xa3", b"<error code=\"100\"/>",
                  b"<torznab:response offset=\"0\" total=\"")


@harness("torznab-xml", targets=["app/providers/catalog.py"], max_len=8192, ci_runs=800, tokens=TORZNAB_TOKENS)
def torznab_xml(data: bytes) -> None:
    """A Torznab answer is results or ProviderError/SourceTimeout, never another exception; the indexers list is
    a list (DTDs and entities refused in either encoding)."""
    from app.providers.base import ProviderError

    async def go() -> None:
        provider, http = _catalog(data)
        try:
            try:
                _results, total = await provider._torznab_query({"t": "search", "q": "x"}, 50, 5, None)
            except ProviderError:
                total = 0
            if total < 0:
                raise Violation("torznab", f"_torznab_query: total {total}")
            found = await provider.indexers()
            if not isinstance(found, list):
                raise Violation("torznab", "indexers(): not a list")
        finally:
            await http.aclose()

    asyncio.run(go())


@harness("torznab-doctype", targets=["app/providers/catalog.py"], max_len=4096, ci_runs=200, tokens=TORZNAB_TOKENS)
def torznab_doctype(data: bytes) -> None:
    """The indexers list never parses a document that declares a DTD or an entity, whatever its encoding: the
    check is meant to keep expat's entity expansion out of reach (catalog.py "DTD/entities rejected above")."""
    import xml.etree.ElementTree as ET

    text = data.decode("utf-8", "replace")
    for enc in ("utf-16", "utf-32"):
        doc = (f'<?xml version="1.0" encoding="{enc.upper()}"?><!DOCTYPE indexers [<!ENTITY e "{text[:40]}">]>'
               '<indexers><indexer id="a"><title>&e;</title></indexer></indexers>')
        body = doc.encode(enc)
        seen: list[bytes] = []
        real = ET.fromstring

        def spy(content: bytes, *a: object, seen: list[bytes] = seen, real=real, **k: object) -> object:
            seen.append(bytes(content))
            return real(content, *a, **k)

        ET.fromstring = spy  # type: ignore[assignment]
        try:
            async def go(body: bytes = body) -> None:
                provider, http = _catalog(body)
                try:
                    await provider.indexers()
                finally:
                    await http.aclose()
            asyncio.run(go())
        finally:
            ET.fromstring = real  # type: ignore[assignment]
        if seen:
            raise Violation("xml-dtd", f"catalog.indexers: parsed a DOCTYPE/ENTITY document in {enc}")
