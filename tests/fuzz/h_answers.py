"""Answers from other programs (day 31; docs/FUZZING.md "Harnesses"): ffprobe's JSON about a stranger's file, the
catalog's metadata, and qBittorrent's torrent list. Each keeps the shape its program always writes and fuzzes the
values a file, a catalog entry or a torrent's name decides, which is what an attacker controls."""

from __future__ import annotations

import json
import re
from typing import Any

from tests.fuzz import h_http
from tests.fuzz.engine import Choices, Reject, Violation, harness

TEXT = ["", "und", "eng", "en", "‮eng", "x" * 3000, "\u0000", "N/A", "Commentary", "SDH", "Forced", "\ud800",
        "<script>", "../../etc/passwd", "\U0001f3ac", "default"]
NUMS = ["0", "-1", "1", "N/A", "", "1e309", "nan", "inf", "-inf", "99999999999999999999999", "0/0", "1/0", "24000/1001",
        "1/1000000000", "3.5", "٣", "0x10", " 5 ", "1" * 5000]
CODECS = ["h264", "hevc", "av1", "vp9", "mpeg4", "aac", "ac3", "eac3", "dts", "truehd", "opus", "flac", "mp3",
          "subrip", "ass", "hdmv_pgs_subtitle", "mov_text", "dvd_subtitle", "mjpeg", "png", "", "unknown", "\u0000"]


def _scalar(c: Choices, kind: str, confuse: bool = True) -> Any:
    """A value of ``kind``; ``confuse``: one in ten is of another type (qBittorrent's versions disagree), never in
    ffprobe's JSON, whose types are fixed (a tag is always a string)."""
    if confuse and c.chance(10):
        return c.pick([None, True, [], {}, -1, 2**64, 1e308, "NaN", "x"])  # JSON has no NaN: qBittorrent can't send one
    if kind == "num":
        return c.pick(NUMS) if c.chance(2) else c.pick([0, 1, 2, 6, 8, -1, 48000, 10**12, 2**63])
    if kind == "codec":
        return c.pick(CODECS)
    return c.pick(TEXT) if not c.chance(5) else c.text(30)


def _probe(c: Choices) -> dict[str, Any]:
    def _scalar_(c: Choices, kind: str) -> Any:
        return _scalar(c, kind, confuse=False)

    streams = []
    for i in range(c.below(12) if not c.chance(20) else 300):
        kind = c.pick(["video", "audio", "subtitle", "attachment", "data", "", None])
        s: dict[str, Any] = {"index": c.pick([i, i, -1, 2**40, "1"]), "codec_type": kind,
                             "codec_name": _scalar_(c, "codec"), "profile": _scalar_(c, "text")}
        for key in ("width", "height", "channels", "bit_rate", "r_frame_rate", "avg_frame_rate", "duration",
                    "sample_rate", "bits_per_raw_sample", "nb_frames", "start_time", "level", "pix_fmt",
                    "color_transfer", "field_order", "channel_layout"):
            if c.chance(2):
                s[key] = _scalar_(c, "num" if key not in ("pix_fmt", "color_transfer", "field_order",
                                                        "channel_layout") else "text")
        if c.chance(2):
            s["tags"] = {k: _scalar_(c, "text") for k in ("language", "title", "handler_name", "BPS", "DURATION")
                         if c.chance(2)}
        if c.chance(2):
            s["disposition"] = {k: c.pick([0, 1, "1", None]) for k in ("default", "forced", "attached_pic",
                                                                       "hearing_impaired", "comment")}
        streams.append(s)
    fmt = {k: _scalar_(c, "num") for k in ("duration", "bit_rate", "size", "start_time", "nb_streams") if c.chance(2)}
    if c.chance(3):
        fmt["format_name"] = c.pick(["matroska,webm", "mov,mp4,m4a,3gp,3g2,mj2", "mpegts", "avi", "", "\u0000"])
    if c.chance(3):
        fmt["tags"] = {"title": _scalar_(c, "text")}
    probe = {"streams": streams, "format": fmt}
    if c.chance(15):
        probe["chapters"] = [{"start_time": _scalar_(c, "num"), "tags": {"title": _scalar_(c, "text")}}] * c.below(50)
    return probe


def _int(c: Choices) -> int:
    """qBittorrent's numbers are JSON integers, of any size a torrent's metadata claims."""
    return c.pick([0, 1, -1, 2**31, 2**63 - 1, 2**63, 2**64, 10**30, 8640000, 1_700_000_000, -(2**63)])


@harness("ffprobe-json", targets=["app/transcode.py", "app/subtitles.py", "app/language.py", "app/health.py"],
         max_len=1024, ci_runs=1500)
def ffprobe_json(data: bytes) -> None:
    """transcode.plan and the readers after it take any probe ffprobe could print about a file: a plan or a
    clean refusal (ValueError/TypeError are bugs too: a file's tags decide them)."""
    from app import language, subtitles, transcode

    c = Choices(data)
    raw = _probe(c)
    json.dumps(raw, default=str)  # what the probe cache stores
    mime = c.pick(["video/mp4", "video/x-matroska", "video/mp2t", "video/x-msvideo", "application/octet-stream"])
    plan = transcode.plan(raw, mime, hevc=c.chance(2))
    for call in (transcode.quality, transcode.low_plan, transcode.optional_low, transcode.video_cap,
                 transcode.cap_floor, transcode.rates, transcode.cpu_low_cost, transcode.cpu_low_need):
        call(plan)
    subtitles._embedded_tracks(raw["streams"])
    audio = plan.get("audio") or []
    language.pick_audio(audio, c.pick(["en", "es", "ja", ""]))
    language.pick_subtitle(plan.get("subtitles") or [], "en", c.pick(["en", "fr", ""]))


@harness("catalog-meta", targets=["app/entertainment.py"], max_len=2048, ci_runs=1000)
def catalog_meta(data: bytes) -> None:
    """The catalog's metadata (Cinemeta, an outside service) becomes a Title or None; nothing in it reaches a page
    as a script or an outside image host's address."""
    from app import entertainment

    try:
        raw = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        c = Choices(data)
        raw = {"id": c.pick(["tt0000001", "tt" + "1" * 13, "x", None]), "name": c.pick(TEXT), "type": "movie",
               "poster": c.pick(["javascript:alert(1)", "https://images.metahub.space/poster/small/tt1/img",
                                 "http://169.254.169.254/", "data:image/png;base64,AA", "//evil.example/x.jpg"]),
               "background": c.pick(["https://evil.example/x.jpg", None]), "trailers": [{"source": c.pick(TEXT)}],
               "videos": [{"season": _scalar(c, "num"), "episode": _scalar(c, "num"), "released": _scalar(c, "text"),
                           "title": _scalar(c, "text")} for _ in range(c.below(6))],
               "year": _scalar(c, "num"), "imdbRating": _scalar(c, "num"), "genres": [_scalar(c, "text")],
               "runtime": _scalar(c, "text"), "cast": [_scalar(c, "text")], "links": [{"url": "javascript:x"}]}
    if not isinstance(raw, dict):
        raise Reject
    for kind in ("movie", "series"):
        title = entertainment.normalize(raw, kind)  # type: ignore[arg-type]
        if title is None:
            continue
        # Day 32: the URL fields only. The first night's "169.254.169.254" was an episode's release date, a text the
        # page shows as text and nothing fetches; the server fetches only poster/backdrop/logo (app/artwork.py, the
        # same allowlist on every redirect hop) and the trailer is a link built from an 11-character id.
        dumped = title.model_dump()
        urls = [("poster", dumped["poster"]), ("backdrop", dumped["backdrop"]), ("logo", dumped["logo"])]
        urls += [(f"episode still {n}", e["still"]) for n, e in enumerate(dumped["episodes"])]
        for field, url in urls:
            if url is not None and entertainment.artwork(url) != url:
                raise Violation("unsafe-url", f"entertainment.normalize: {field} {str(url)[:80]!r} is off the art hosts")
        trailer = dumped["trailer"]
        if trailer is not None and not re.fullmatch(r"https://www\.youtube\.com/watch\?v=[\w-]{11}", trailer):
            raise Violation("unsafe-url", f"entertainment.normalize: trailer {trailer[:80]!r}")
        entertainment.lean_meta(raw)
        entertainment.is_adult(raw)


@harness("qbit-answers", targets=["app/routers/torrents.py", "app/routers/system.py", "app/torrents.py",
                                  "app/partial.py", "app/watch.py"],
         max_len=1024, ci_runs=200, deadline=30.0, memory_mb=4096.0, setup=h_http._setup, teardown=h_http._teardown)
def qbit_answers(data: bytes) -> None:
    """qBittorrent's torrent list, with the values a torrent's creator or a broken client decides (its name, sizes,
    progress, paths, state), through the routes that read it, as A and as the administrator. No 5xx or traceback,
    and A still never sees B's download in progress."""
    app = h_http.APP
    assert app is not None
    app.reset()
    h_http.LOGGED.records.clear()
    c = Choices(data)
    for _ in range(c.below(6)):
        h = c.pick(["c" * 40, "C" * 40, "../" + "c" * 37, "", "\u0000" * 40, h_http.A_HASH])
        app.qbit.torrents[h or "empty"] = {
            "hash": h, "name": c.pick(TEXT) if not c.chance(3) else c.text(60),
            # a newer qBittorrent's state words, or none the app knows
            "state": c.pick(["downloading", "stalledDL", "pausedUP", "stoppedDL", "error", "missingFiles", "metaDL",
                             "forcedMetaDL", "checkingResumeData", "moving", "", "unknown"]),
            "progress": c.pick([0.0, 0.5, 1.0, 0.999999, 1e-9]),
            **{k: _int(c) for k in ("size", "downloaded", "dlspeed", "upspeed", "num_seeds", "num_leechs", "eta",
                                    "added_on")},
            # paths follow the torrent's own name: whatever its creator wrote
            "save_path": c.pick(["/downloads", "/downloads/", "/downloads/sub"]),
            "content_path": c.pick(["/downloads/x", "/downloads/" + c.text(40), "/downloads/../etc/passwd",
                                    "/downloads/a/../../etc", "/downloads/\u202ex", "/downloads"]),
            "category": c.pick(["clearstream", ""]), "tags": c.pick(["", "cs-play", "cs-play,cs-warm"]),
        }
    trail: list[str] = []
    asked: list[str] = []
    for who in ("a", "admin"):
        for path in ("/api/torrents", "/api/system/status", "/api/torrents/submissions", "/api/library"):
            req = {"route": {"method": "GET", "path": path, "needs": {"session"}}, "who": who, "path": path,
                   "params": {}, "headers": {}, "csrf": "own", "json": None, "content": None}
            h_http._check(req, h_http._send(req, app), app, trail, asked)
