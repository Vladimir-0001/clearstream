"""End-to-end Get & Play S1E1 ending journeys: release lookup, add, partial readiness,
/credits while partial vs finished, real FFmpeg HLS end playback, and app.js player state.

Exercises 5 distinct synthetic S1E1 series (no real accounts, personal content, real downloads,
or network listeners) through an isolated piece-by-piece FakeQbit and in-process FastAPI TestClient:
1. Harbor Signal S01E01 (single-episode MKV): black closing credits + distributor logo.
2. Night Watch S01E01 (Season 1 pack MKV): dark final scene (must not be skipped) + studio logo splitting credits.
3. Dustline S01E01 (single-episode MP4 with moov at tail, sparse keyframes): dense opening card + over-picture credits.
4. Brightwater S01E01 (single-episode MKV): over-picture credits to the end (guess fallback, no premature guess).
5. Paper Lantern (single-episode MKV): ten illustrated cards followed by a dark closing logo.

See docs/GETPLAY-EPISODE-END.md for recorded timings, findings, and client gaps.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import credits, partial, transcode, watch
from tests.conftest import FakeQbit, login
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_releases import _meta

PIECE = 64 * 1024
DURATION_S = 600.0
FPS = 4
NODE = shutil.which("node")
REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class SeriesSpec:
    imdb_id: str
    title: str
    year: str
    release_title: str
    filename: str
    is_pack: bool
    kind: str  # "standard" | "dark_scene_split" | "sparse_card_mp4" | "over_picture" | "illustrated"
    expected_start: float | None
    tolerance: float
    pre_credits_probe_s: float  # timestamp strictly before credits (e.g. dark final scene)
    in_credits_probe_s: float  # timestamp inside credits (or over-picture credits)
    player_action: str  # "autoplay" | "keep_watching" | "unattended" | "guess"
    # Day 51 (P0, docs/CREDITS.md "A scene after the credits"): False when something other than credits follows them
    # for longer than credits.FINAL_BREAK. The real detector then answers {start: None, credits, guess}: no card.
    final: bool = True


SERIES_SPECS: tuple[SeriesSpec, ...] = (
    SeriesSpec(
        imdb_id="tt9100001",
        title="Harbor Signal",
        year="2025–",
        release_title="Harbor.Signal.S01E01.1080p.WEB-DL.x264-SYN",
        filename="Harbor.Signal.S01E01.1080p.WEB-DL.x264-SYN.mkv",
        is_pack=False,
        kind="standard",
        expected_start=530.0,
        tolerance=credits.STEP + 0.5,
        pre_credits_probe_s=522.0,
        in_credits_probe_s=540.0,
        player_action="autoplay",
    ),
    SeriesSpec(
        imdb_id="tt9100002",
        title="Night Watch",
        year="2025–",
        release_title="Night.Watch.S01.1080p.WEB-DL.x264-SYN",
        filename="Night.Watch.S01E01.1080p.WEB-DL.x264-SYN.mkv",
        is_pack=True,
        kind="dark_scene_split",
        expected_start=520.0,
        tolerance=credits.STEP + 0.5,
        pre_credits_probe_s=508.0,  # inside the 495..520 s dark final scene: must NOT be skipped
        in_credits_probe_s=530.0,  # inside first credits block before the 548 s studio logo
        player_action="keep_watching",
    ),
    SeriesSpec(
        imdb_id="tt9100003",
        title="Dustline",
        year="2025–",
        release_title="Dustline.S01E01.1080p.WEB-DL.x264-SYN",
        filename="Dustline.S01E01.1080p.WEB-DL.x264-SYN.mp4",
        is_pack=False,
        kind="sparse_card_mp4",
        expected_start=532.0,
        tolerance=credits.DENSE_STEP + 0.5,
        pre_credits_probe_s=524.0,
        in_credits_probe_s=536.0,  # inside the 532..540 s opening credits card on black
        player_action="unattended",
        final=False,  # 60 s of picture after the 8 s card: credits or a scene, the server can't tell (day 51)
    ),
    SeriesSpec(
        imdb_id="tt9100004",
        title="Brightwater",
        year="2025–",
        release_title="Brightwater.S01E01.1080p.WEB-DL.x264-SYN",
        filename="Brightwater.S01E01.1080p.WEB-DL.x264-SYN.mkv",
        is_pack=False,
        kind="over_picture",
        expected_start=None,
        tolerance=1.5,
        pre_credits_probe_s=512.0,
        in_credits_probe_s=540.0,
        player_action="guess",
    ),
    SeriesSpec(
        imdb_id="tt9100005",
        title="Paper Lantern",
        year="2025–",
        release_title="Paper.Lantern.S01E01.1080p.WEB-DL.x264-SYN",
        filename="Paper.Lantern.S01E01.1080p.WEB-DL.x264-SYN.mkv",
        is_pack=False,
        kind="illustrated",
        expected_start=562.0,
        tolerance=0.25,
        pre_credits_probe_s=561.0,
        in_credits_probe_s=568.5,
        player_action="autoplay",
    ),
)


def _runs_to_end(fake):
    """A fake ``detect`` as ``detect_ending``: a found start runs to the end of the file (day 51)."""
    def ending(*args):
        start = fake(*args)
        return start, start is not None
    return ending


def _torznab_feed(items: list[tuple[str, str, int, str]], imdb: str) -> str:
    body = ""
    for title, digest, seeders, category in items:
        body += (
            f"<item><title>{title}</title><guid>{digest}</guid><size>{1_600_000_000}</size>"
            f'<enclosure url="magnet:?xt=urn:btih:{digest}" type="application/x-bittorrent;x-scheme-handler/magnet"/>'
            f'<torznab:attr name="category" value="{category}"/><torznab:attr name="seeders" value="{seeders}"/>'
            f'<torznab:attr name="infohash" value="{digest}"/><torznab:attr name="imdb" value="{imdb}"/></item>'
        )
    return f'<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>{body}</channel></rss>'


def _digest_for(spec: SeriesSpec) -> str:
    idx = SERIES_SPECS.index(spec) + 1
    return f"{idx:02x}" * 20


def _build_synthetic_episode(dest: Path, spec: SeriesSpec, *, full_size: bool = False) -> float:
    """Encode a 600 s synthetic S1E1 video with audio using real FFmpeg; returns encoding seconds."""
    t0 = time.monotonic()
    size, fps = ("640x360", 12) if full_size else ("320x180", FPS)
    common_v = f"size={size}:rate={fps}"
    audio = f"anullsrc=r=48000:cl=stereo:d={int(DURATION_S)}"

    if spec.kind == "standard":
        segments = [
            f"testsrc2={common_v}:duration=530",
            f"color=black:{common_v}:duration=58,drawbox=x=80:y=82:w=160:h=16:color=white:t=fill",
            f"testsrc2={common_v}:duration=12",
        ]
        gop = ["-g", str(fps * 2)]
    elif spec.kind == "dark_scene_split":
        # 495..520 s: dark final scene full of dim pixels (luma ~26-34, dim share >> MAX_DIM=0.05) -> NOT credits.
        # 520..548 s: credits run 1; 548..560 s: studio logo; 560..592 s: credits run 2; 592..600 s: end logo.
        segments = [
            f"testsrc2={common_v}:duration=495",
            f"color=c=#1c1c1c:{common_v}:duration=25,drawbox=x=0:y=0:w=320:h=90:color=#222222:t=fill",
            f"color=black:{common_v}:duration=28,drawbox=x=80:y=82:w=160:h=16:color=white:t=fill",
            f"testsrc2={common_v}:duration=12",
            f"color=black:{common_v}:duration=32,drawbox=x=80:y=82:w=160:h=16:color=white:t=fill",
            f"testsrc2={common_v}:duration=8",
        ]
        gop = ["-g", str(fps * 2)]
    elif spec.kind == "sparse_card_mp4":
        # Sparse keyframes every 30 s (0, 30, ..., 510, 540, 570): NO keyframe inside the 532..540 s opening card.
        # Forces credits.detect() keyframe pass to miss and dense pass (-skip_frame noref) find_card() to catch 532 s.
        segments = [
            f"testsrc2={common_v}:duration=532",
            f"color=black:{common_v}:duration=8,drawbox=x=90:y=84:w=140:h=12:color=white:t=fill",
            f"testsrc2={common_v}:duration=48,eq=brightness=-0.35",
            f"testsrc2={common_v}:duration=12",
        ]
        gop = ["-g", str(fps * 30), "-keyint_min", str(fps * 30), "-sc_threshold", "0"]
    elif spec.kind == "illustrated":
        # Ten three-second pages. A fixed ink border and changing names on light paper,
        # independent of the detector's 1 Hz, uncompressed unit fixtures.
        unit = 10 if full_size else 5
        pages = (f"color=c=0xe0d9bc:{common_v}:duration=30"
                 f",drawbox=x={4 * unit}:y={9 * unit}:w={8 * unit}:h={18 * unit}:color=0x484040:t={2 * unit}")
        for page in range(10):
            for line in range(9):
                x = (18 + (page * (line + 2) + line) % 15) * unit
                y = (8 + 2 * line) * unit
                pages += (f",drawbox=x={x}:y={y}:w={10 * unit}:h={unit}:color=0x242424:t=fill"
                          f":enable='gte(t,{page * 3})*lt(t,{(page + 1) * 3})'")
        segments = [
            f"testsrc2={common_v}:duration=562",
            pages,
            f"color=black:{common_v}:duration=8",
        ]
        gop = ["-g", str(fps * 2)]
    elif spec.kind == "over_picture":
        segments = [f"testsrc2={common_v}:duration={int(DURATION_S)}"]
        gop = ["-g", str(fps * 2)]
    else:
        raise ValueError(spec.kind)

    args = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-threads", "2"]
    for seg in segments:
        args += ["-f", "lavfi", "-i", seg]
    args += ["-f", "lavfi", "-i", audio]

    if len(segments) > 1:
        inputs = "".join(f"[{i}:v]" for i in range(len(segments)))
        args += ["-filter_complex", f"{inputs}concat=n={len(segments)}:v=1:a=0[v]", "-map", "[v]",
                 "-map", f"{len(segments)}:a"]
    else:
        args += ["-map", "0:v", "-map", "1:a"]

    args += [
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p", *gop,
        "-c:a", "aac", "-b:a", "64k", "-shortest", "-y", str(dest),
    ]
    subprocess.run(args, check=True, timeout=180)  # noqa: S603
    return time.monotonic() - t0


class PieceEpisodeQbit(FakeQbit):
    """Isolated FakeQbit that writes real synthetic S1E1 files piece-by-piece to disk.

    Simulates partial opening download (ready for playback while tail/credits pieces are still
    zeroed on disk and marked 0 in pieceStates) followed by full completion on demand.
    """

    def __init__(self, media_root: Path) -> None:
        super().__init__()
        self.media_root = media_root
        self.files: dict[str, list[dict[str, Any]]] = {}
        self.priorities: list[tuple[str, list[int], int]] = []
        self.toggled: list[str] = []
        self.forced: list[tuple[str, str]] = []
        self._sources: dict[str, tuple[SeriesSpec, bytes]] = {}
        self._have: dict[str, set[int]] = {}
        self._counts: dict[str, int] = {}
        self._disk_paths: dict[str, Path] = {}

    def register_episode(self, spec: SeriesSpec, source_bytes: bytes) -> str:
        digest = _digest_for(spec)
        self._sources[digest] = (spec, source_bytes)
        return digest

    def _piece_count(self, size: int) -> int:
        return max(1, math.ceil(size / PIECE))

    def _write_pieces(self, digest: str, pieces: set[int]) -> None:
        _, raw = self._sources[digest]
        dest = self._disk_paths[digest]
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            with dest.open("wb") as fh:
                fh.truncate(len(raw))
        with dest.open("r+b") as fh:
            for p in sorted(pieces):
                start = p * PIECE
                if start < len(raw):
                    fh.seek(start)
                    fh.write(raw[start:start + PIECE])

    def _materialize_on_add(self, digest: str) -> None:
        spec, raw = self._sources[digest]
        size = len(raw)
        n_pieces = self._piece_count(size)
        if spec.is_pack:
            # 3-episode season pack: E01 holds the real synthetic video; E02/E03 are sibling pack entries.
            sib = PIECE * 4
            names = [
                spec.filename,
                spec.filename.replace("S01E01", "S01E02"),
                spec.filename.replace("S01E01", "S01E03"),
            ]
            self.files[digest] = [
                {"index": 0, "name": f"{spec.release_title}/{names[0]}", "size": size, "progress": 0.0, "priority": 1},
                {"index": 1, "name": f"{spec.release_title}/{names[1]}", "size": sib, "progress": 0.0, "priority": 1},
                {"index": 2, "name": f"{spec.release_title}/{names[2]}", "size": sib, "progress": 0.0, "priority": 1},
            ]
            total_pieces = self._piece_count(size + 2 * sib)
            content_path = f"/downloads/{spec.release_title}"
            self._disk_paths[digest] = self.media_root / spec.release_title / names[0]
            total_size = size + 2 * sib
        else:
            self.files[digest] = [
                {"index": 0, "name": spec.filename, "size": size, "progress": 0.0, "priority": 1},
            ]
            total_pieces = n_pieces
            content_path = f"/downloads/{spec.filename}"
            self._disk_paths[digest] = self.media_root / spec.filename
            total_size = size

        self._counts[digest] = total_pieces
        self._have[digest] = set()
        self.torrents[digest] = {
            "hash": digest,
            "name": spec.release_title,
            "state": "downloading",
            "progress": 0.0,
            "added_on": int(time.time()),
            "save_path": "/downloads",
            "content_path": content_path,
            "size": total_size,
            "dlspeed": 4_000_000,
            "f_l_piece_prio": True,
            "num_seeds": 12,
            "num_leechs": 1,
            "tags": "",
        }
        # Create sparse file on disk immediately as qBittorrent does once metadata arrives.
        self._write_pieces(digest, set())

    def deliver_opening(self, digest: str, fraction: float = 0.45) -> set[int]:
        """Deliver opening pieces plus container index pieces (MP4 moov at tail / MKV cues), keeping credits missing."""
        spec, raw = self._sources[digest]
        ep_pieces = self._piece_count(len(raw))
        opening_end = max(3, min(ep_pieces - 3, int(ep_pieces * fraction)))
        tail_pieces = {ep_pieces - 1}
        if spec.filename.endswith(".mp4"):
            moov_pos = raw.rfind(b"moov")
            if moov_pos >= 4:
                tail_pieces = set(range((moov_pos - 4) // PIECE, ep_pieces))
        # Keep pieces between opening_end and tail_pieces strictly missing (0) so the credits mdat is absent.
        pieces = set(range(0, opening_end)) | tail_pieces
        self._write_pieces(digest, pieces)
        self._have[digest] = set(pieces)
        prog = len(pieces) / ep_pieces
        self.files[digest][0]["progress"] = prog
        self.torrents[digest].update(state="downloading", progress=prog, dlspeed=4_000_000)
        return pieces

    def finish_download(self, digest: str) -> Path:
        """Deliver all remaining pieces of S1E1, advance mtime, and transition qBit to completed."""
        _, raw = self._sources[digest]
        ep_pieces = self._piece_count(len(raw))
        missing = set(range(0, ep_pieces)) - self._have[digest]
        self._write_pieces(digest, missing)
        self._have[digest] = set(range(0, self._counts[digest]))
        dest = self._disk_paths[digest]
        st = dest.stat()
        os.utime(dest, (st.st_atime + 2.0, st.st_mtime + 2.0))
        self.files[digest][0]["progress"] = 1.0
        self.torrents[digest].update(
            state="stoppedUP",
            progress=1.0,
            dlspeed=0,
            completion_on=int(time.time()),
        )
        return dest

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v2/torrents/add":
            body = request.content.decode("utf-8", "replace")
            resp = super().handler(request)
            for digest in self._sources:
                if digest in body.lower():
                    self._materialize_on_add(digest)
            return resp
        if f"SID={self.sid}" not in request.headers.get("cookie", "") and path != "/api/v2/auth/login":
            return httpx.Response(403)
        form = dict(httpx.QueryParams(request.content.decode())) if request.method == "POST" else {}
        if path == "/api/v2/torrents/files":
            return httpx.Response(200, json=self.files.get(request.url.params["hash"], []))
        if path == "/api/v2/torrents/properties":
            return httpx.Response(200, json={"piece_size": PIECE})
        if path == "/api/v2/torrents/pieceStates":
            digest = request.url.params["hash"]
            count = self._counts.get(digest, 1)
            have = self._have.get(digest, set())
            return httpx.Response(200, json=[2 if p in have else 0 for p in range(count)])
        if path == "/api/v2/torrents/filePrio":
            ids = [int(i) for i in form["id"].split("|")]
            prio = int(form["priority"])
            self.priorities.append((form["hash"], ids, prio))
            for f in self.files.get(form["hash"], []):
                if f["index"] in ids:
                    f["priority"] = prio
            return httpx.Response(200)
        if path == "/api/v2/torrents/toggleFirstLastPiecePrio":
            digest = form["hashes"]
            self.toggled.append(digest)
            if digest in self.torrents:
                self.torrents[digest]["f_l_piece_prio"] = not self.torrents[digest].get("f_l_piece_prio")
            return httpx.Response(200)
        if path == "/api/v2/torrents/setForceStart":
            digest = form["hashes"]
            self.forced.append((digest, form["value"]))
            if digest in self.torrents:
                self.torrents[digest]["force_start"] = form["value"] == "true"
            return httpx.Response(200)
        if path in {"/api/v2/torrents/addTags", "/api/v2/torrents/removeTags"}:
            digest = form.get("hashes", "")
            if digest in self.torrents:
                tags = {t for t in str(self.torrents[digest].get("tags") or "").split(", ") if t}
                tags = tags | {form["tags"]} if path.endswith("/addTags") else tags - {form["tags"]}
                self.torrents[digest]["tags"] = ", ".join(sorted(tags))
            return httpx.Response(200)
        return super().handler(request)


def _fresh_qbit(client: Any) -> None:
    client.app.state.cs.qbit._read_cache.clear()
    partial.gate_for(client.app.state.cs).pieces._cache.clear()


def _install_series_routes(upstream: Any) -> None:
    by_imdb = {s.imdb_id: s for s in SERIES_SPECS}
    for spec in SERIES_SPECS:
        episodes = [
            {"season": 1, "episode": 1, "title": "Pilot", "released": "2025-01-01T00:00:00.000Z"},
            {"season": 1, "episode": 2, "title": "Aftermath", "released": "2025-01-08T00:00:00.000Z"},
            {"season": 1, "episode": 3, "title": "Signals", "released": "2025-01-15T00:00:00.000Z"},
        ]
        meta = _meta(spec.imdb_id, spec.title, "series", spec.year, videos=episodes)
        upstream.routes[f"v3-cinemeta.strem.io/meta/series/{spec.imdb_id}.json"] = (
            lambda _r, m=meta: httpx.Response(200, json=m)
        )

    def local_torznab(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        raw_imdb = params.get("imdbid", "")
        imdb = raw_imdb if raw_imdb.startswith("tt") else f"tt{raw_imdb}"
        spec = by_imdb.get(imdb)
        if not spec or params.get("offset", "0") != "0":
            return httpx.Response(200, text=_torznab_feed([], imdb[2:]))
        items = [(spec.release_title, _digest_for(spec), 30, "5000")]
        return httpx.Response(200, text=_torznab_feed(items, imdb[2:]))

    upstream.routes["bitmagnet/torznab/api"] = local_torznab


def _choose_s1e1_release(data: dict[str, Any], spec: SeriesSpec) -> dict[str, Any]:
    candidates = [r for c in data.get("choices", []) for r in [c["release"], *c.get("alternates", [])]]
    for r in candidates:
        if r.get("title") == spec.release_title:
            return r
    raise AssertionError(f"release {spec.release_title} not in choices: {[r.get('title') for r in candidates]}")


def _verify_app_js_player_state(
    spec: SeriesSpec,
    duration: float,
    partial_credits: dict[str, Any],
    finished_credits: dict[str, Any],
    partial_info: dict[str, Any],
    finished_info: dict[str, Any],
) -> dict[str, Any]:
    """Feed real API /credits replies into app.js via tests/player_harness.js to check Up next, Keep watching,
    countdown, and unattended stop."""
    assert NODE is not None, "node is required for app.js player-state checks"
    assert partial_info.get("downloading") and not partial_info.get("download_unknown")
    assert not finished_info.get("downloading") and not finished_info.get("download_unknown")
    payload = {
        "downloading": partial_info["downloading"],
        "refresh": {key: finished_info[key] for key in ("duration", "downloading", "download_unknown")
                    if key in finished_info},
        "imdb_id": spec.imdb_id,
        "title": spec.title,
        "duration": duration,
        "partial": partial_credits,
        "finished": finished_credits,
        "pre_s": spec.pre_credits_probe_s,
        "action": spec.player_action,
    }
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./tests/player_harness.js');
const cfg = JSON.parse(process.argv[1]);
const byClass = (t, name) => t.elements.find((e) => String(e.attrs?.class ?? '').split(/\s+/).includes(name));

(async () => {
  const opened = [], creditsCalls = [];
  let nowMs = 1_700_000_000_000, refresh, finished = false;
  const t = harness.player({
    position: 0,
    info: { mode: 'remux', duration: cfg.duration, downloading: cfg.downloading },
    intervals: (fn, ms) => {
      if (ms === 10000 && fn.toString().includes('playback-info')) refresh = fn;
      return false;
    },
    nas: harness.fakeNas({ others: [] }),
    context: {
      rightsRemembered: () => true,
      epShort: (s, e) => `S${s} E${e}`,
      sheetFor: () => ({ avail: {} }),
      refreshAvailability: async () => {},
      localFor: () => ({ media: { id: 2 } }),
      downloadFor: () => null,
      pressPlay: async () => {},
      titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
      cachedApi: async () => ({
        kind: 'series', id: cfg.imdb_id, title: cfg.title,
        episodes: [
          { season: 1, episode: 1, title: 'Pilot', released: '2025-01-01' },
          { season: 1, episode: 2, title: 'Aftermath', released: '2025-01-08' },
        ],
      }),
    },
  });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', "// A show's episodes on disk in words"), t.ctx);
  vm.runInContext(harness.between('// Season, then episode order', '// An episode row'), t.ctx);
  const OrigDate = t.ctx.Date;
  t.ctx.Date = class MockDate extends OrigDate {
    constructor(...args) { super(...(args.length ? args : [nowMs])); }
    static now() { return nowMs; }
  };
  if (cfg.action === 'unattended') {
    t.ctx.state.playerHandoff = true;
    t.ctx.state.unattended = 3;
  }
  const baseApi = t.ctx.api;
  t.ctx.api = (url, opts) => {
    if (finished && url.split('?')[0].endsWith('/playback-info')) return Promise.resolve(cfg.refresh);
    if (url.endsWith('/display')) {
      return Promise.resolve({
        title: cfg.title, subtitle: 'S1 E1 · Pilot', kind: 'series', title_id: cfg.imdb_id, season: 1, episode: 1,
        next: { media_id: 2, season: 1, episode: 2, last: 3, title: cfg.title,
                subtitle: 'S1 · E2 · Aftermath', episode_title: 'Aftermath' },
        next_status: { season: 1, episode: 2, title: 'Aftermath', state: 'ready', media_id: 2, progress: 1,
                       released: '2025-01-08T00:00:00.000Z' },
      });
    }
    if (url.endsWith('/credits')) {
      creditsCalls.push({ at: t.video()?.currentTime ?? 0, nowMs });
      return Promise.resolve(finished ? cfg.finished : cfg.partial);
    }
    return baseApi(url, opts);
  };
  const realOpen = t.ctx.openPlayer;
  t.ctx.openPlayer = (...args) => (args[0]?.id === 1 && !opened.length ? realOpen(...args) : void opened.push(args));
  const series = {
    title: {
      kind: 'series', id: cfg.imdb_id, title: cfg.title,
      episodes: [
        { season: 1, episode: 1, title: 'Pilot', released: '2025-01-01' },
        { season: 1, episode: 2, title: 'Aftermath', released: '2025-01-08' },
      ],
    },
    season: 1, episode: 1,
  };
  t.ctx.openPlayer({ id: 1, title: `${cfg.title} S01E01`, kind: 'video', mtime: 1 }, null, series, {});
  await t.flush(); await t.answer(); await t.plays(0);
  const go = byClass(t, 'upnext-go');
  const keepBtn = byClass(t, 'upnext-stay');
  const heading = byClass(t, 'upnext-label');
  const fills = [];
  go.style = { setProperty: (name, value) => { if (name === '--fill') fills.push(value); } };
  const at = async (sec, advanceMs = 0) => {
    nowMs += advanceMs;
    t.video().currentTime = sec;
    t.video().emit('timeupdate');
    await t.flush();
  };
  const cardShown = () => !byClass(t, 'player-upnext').hidden;

  // 1. At t = 65 s (partial): /credits returns {start: null}, card stays hidden.
  await at(65, 65_000);
  assert.equal(creditsCalls.length, 1);
  assert.equal(cardShown(), false);

  // 2. The next playback-info poll sees the completed file before the minute retry is due.
  assert.equal(typeof refresh, 'function', 'the partial episode must poll playback-info');
  await at(75, 10_000);
  assert.equal(creditsCalls.length, 1, 'no timed retry after only ten seconds');
  finished = true;
  await refresh();
  await t.flush();
  assert.equal(creditsCalls.length, 2, 'completion must trigger the second credits request immediately');
  assert.equal(creditsCalls[1].at, 75);
  assert.equal(cardShown(), false);
  await at(350, 275_000);
  assert.equal(creditsCalls.length, 2, 'the final answer must stop timed retries');
  assert.equal(cardShown(), false);

  // 3. Before credits (dark final scene / story): card MUST stay hidden so the last scene is never skipped.
  await at(cfg.pre_s, Math.max(1000, Math.round((cfg.pre_s - 350) * 1000)));
  assert.equal(cardShown(), false, `card appeared early at ${cfg.pre_s}s`);

  const target = Number.isFinite(cfg.finished.start) ? cfg.finished.start : cfg.finished.guess;
  assert.ok(Number.isFinite(target), 'expected finite credits start or guess');

  // 4. Right after found credits: Up next card activates. Only a guess (no credits found): no card over the story
  // (12-23, owner: "the next episode card pops too early"; docs/EPISODES.md); the real end moves on.
  await at(target + 1, 20_000);
  const guessOnly = cfg.action === 'guess';
  assert.equal(cardShown(), !guessOnly, guessOnly ? `card covered the story at the guess (${target + 1}s)` : `card did not show at ${target + 1}s`);

  const out = { calls: creditsCalls.length, shownAt: guessOnly ? null : target + 1, opened: 0, keepBtnText: keepBtn?.textContent ?? null,
                headingText: heading?.textContent ?? null };
  if (cfg.action === 'autoplay') {
    await at(target + 9, 8_000);
    assert.ok(fills.some((f) => parseFloat(f) > 0), 'countdown ring did not advance');
    // The card first appeared at target + 1. Waiting without playback must not use up the countdown.
    const frozenFill = fills.at(-1);
    await at(target + 9, 30_000);
    assert.equal(fills.at(-1), frozenFill, 'countdown moved while playback was frozen');
    await at(target + 15.75, 6_750);
    assert.equal(opened.length, 0, 'advanced before 15 seconds of credits played');
    await at(target + 16, 250);
    assert.equal(opened.length, 1, 'did not auto-advance after 15 s countdown');
    assert.equal(opened[0][0].id, 2, 'opened the wrong episode');
    await at(target + 17, 1_000);
    assert.equal(opened.length, 1, 'repeated handoff');
    out.opened = opened.length;
  } else if (cfg.action === 'keep_watching') {
    keepBtn.emit('click', { detail: 1 });
    await t.flush();
    assert.equal(cardShown(), false, 'Keep watching did not dismiss card');
    await at(target + 25, 24_000);
    assert.equal(cardShown(), false, 'card reappeared after Keep watching');
    assert.equal(opened.length, 0, 'auto-advanced despite Keep watching');
    out.opened = opened.length;
  } else if (cfg.action === 'unattended') {
    out.keepBtnText = keepBtn?.textContent ?? null;
    out.headingText = heading?.textContent ?? null;
    assert.equal(out.headingText, 'Still watching?');
    assert.equal(out.keepBtnText, 'Watch credits');
  } else if (cfg.action === 'guess') {
    // Verdict with guess is final: further playback does not retry /credits, no card, nothing moves on before the end.
    await at(target + 20, 70_000);
    assert.equal(creditsCalls.length, 2, 'retried /credits despite final guess verdict');
    assert.equal(cardShown(), false, 'card covered the story after the guess');
    assert.equal(opened.length, 0, 'moved on before the episode ended');
    // The real end moves on, once.
    t.video().currentTime = cfg.finished.duration;
    t.video().emit('ended');
    await t.flush();
    assert.equal(opened.length, 1, 'the real end did not move on');
    assert.equal(opened[0][0].id, 2, 'opened the wrong episode');
    out.calls = creditsCalls.length;
    out.opened = opened.length;
  }
  t.ctx.state.player?.destroy();
  console.log(JSON.stringify(out));
})().catch((err) => { console.error(err); process.exit(1); });
"""
    proc = subprocess.run(  # noqa: S603
        [NODE, "-e", script, json.dumps(payload)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, f"app.js player harness failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _decode_grey_frame(media_path: Path, at_s: float) -> bytes:
    """Decode one 64x36 full-range greyscale frame at at_s from an actual media file/stream."""
    args = [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-threads", "2",
        "-ss", f"{at_s:.3f}", "-i", str(media_path),
        "-frames:v", "1", "-vf", f"scale={credits.WIDTH}:{credits.HEIGHT}:flags=area:out_range=full,format=gray",
        "-f", "rawvideo", "-",
    ]
    proc = subprocess.run(args, capture_output=True, check=True, timeout=60)  # noqa: S603
    size = credits.WIDTH * credits.HEIGHT
    assert len(proc.stdout) >= size, f"no frame decoded at {at_s:.2f}s from {media_path.name}"
    return proc.stdout[:size]


def _verify_hls_end_playback(
    client: Any,
    media_id: int,
    spec: SeriesSpec,
    detected_start: float | None,
    scratch: Path,
) -> dict[str, Any]:
    """Start a real HLS session near the end, fetch playlist through #EXT-X-ENDLIST and actual segments,
    and decode real frames with FFmpeg before and after the credits boundary."""
    t0 = time.monotonic()
    seek_start = max(0.0, (detected_start if detected_start is not None else 522.0) - 20.0)
    started = client.get(f"/api/media/{media_id}/hls", params={"start": seek_start})
    assert started.status_code == 200, started.text
    body = started.json()
    sid = body["session"]
    begins = float(body.get("begins", seek_start))
    playlist_text = ""
    try:
        def _playlist_ready() -> str | None:
            r = client.get(f"/api/media/hls/{sid}/index.m3u8")
            if r.status_code == 200 and "#EXT-X-ENDLIST" in r.text:
                return r.text
            return None

        playlist_text = wait_until(_playlist_ready, timeout=45.0, step=0.1) or ""
        assert "#EXT-X-ENDLIST" in playlist_text, f"HLS playlist never reached ENDLIST for {spec.title}"

        # Parse EXT-X-MAP (if fMP4) and all media segment URIs + durations.
        init_uri = None
        segments: list[tuple[str, float]] = []
        pending_dur = 0.0
        for raw_line in playlist_text.splitlines():
            line = raw_line.strip()
            if line.startswith("#EXT-X-MAP:URI="):
                init_uri = line.split("URI=", 1)[1].strip('"')
            elif line.startswith("#EXTINF:"):
                pending_dur = float(line.split(":", 1)[1].split(",", 1)[0])
            elif line and not line.startswith("#"):
                segments.append((line, pending_dur))
                pending_dur = 0.0

        assert len(segments) >= 3, f"expected multiple end segments, got {len(segments)}"
        total_hls_dur = sum(d for _, d in segments)
        expected_tail = DURATION_S - begins
        assert abs(total_hls_dur - expected_tail) <= 8.0, (
            f"HLS tail duration {total_hls_dur:.1f}s deviated from expected {expected_tail:.1f}s"
        )

        # Fetch actual init + all end segments from the app's HLS endpoint and reassemble for FFmpeg verification.
        ext = ".mp4" if init_uri else ".ts"
        assembled = scratch / f"{spec.imdb_id}_end{ext}"
        total_bytes = 0
        with assembled.open("wb") as fh:
            if init_uri:
                init_resp = client.get(f"/api/media/hls/{sid}/{init_uri}")
                assert init_resp.status_code == 200 and len(init_resp.content) > 0
                fh.write(init_resp.content)
                total_bytes += len(init_resp.content)
            for seg_name, _ in segments:
                seg_resp = client.get(f"/api/media/hls/{sid}/{seg_name}")
                assert seg_resp.status_code == 200 and len(seg_resp.content) > 0
                fh.write(seg_resp.content)
                total_bytes += len(seg_resp.content)

        # Probe assembled end stream with real ffprobe to verify playable duration through the end.
        probe = subprocess.run(  # noqa: S603
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",  # noqa: S607
             "-of", "default=noprint_wrappers=1:nokey=1", str(assembled)],
            capture_output=True, text=True, check=True, timeout=30,
        )
        streamed_dur = float(probe.stdout.strip())
        assert streamed_dur >= expected_tail - 8.0, f"streamed tail too short: {streamed_dur:.2f}s"

        # Decode actual frames from the streamed end media: before credits, inside credits, and near the very end.
        pre_offset = max(1.0, spec.pre_credits_probe_s - begins)
        in_offset = max(1.0, spec.in_credits_probe_s - begins)
        end_offset = max(1.0, streamed_dur - 2.0)

        pre_frame = _decode_grey_frame(assembled, pre_offset)
        in_frame = _decode_grey_frame(assembled, in_offset)
        end_frame = _decode_grey_frame(assembled, end_offset)

        assert not credits.is_credits_frame(pre_frame), (
            f"{spec.title}: pre-credits frame at {spec.pre_credits_probe_s}s misclassified as credits"
        )
        if spec.kind == "illustrated":
            assert sum(v >= 150 for v in in_frame) > len(in_frame) * 0.7
            assert credits._ink_lines(in_frame)
            assert not credits.is_credits_frame(in_frame)
            assert max(end_frame) < 32
        elif spec.expected_start is not None:
            assert credits.is_credits_frame(in_frame) and credits.has_text(in_frame), (
                f"{spec.title}: streamed frame at {spec.in_credits_probe_s}s did not decode as black credits with text"
            )
        else:
            assert not credits.is_credits_frame(in_frame), (
                f"{spec.title}: over-picture frame at {spec.in_credits_probe_s}s misclassified as black credits"
            )
        assert len(end_frame) == credits.WIDTH * credits.HEIGHT
        return {
            "begins": round(begins, 2),
            "segments": len(segments),
            "bytes": total_bytes,
            "streamed_duration_s": round(streamed_dur, 2),
            "elapsed_s": round(time.monotonic() - t0, 3),
        }
    finally:
        client.delete(f"/api/media/hls/{sid}")


def _ffmpeg_works() -> bool:
    if not transcode.available():
        return False
    try:
        r1 = subprocess.run(["ffmpeg", "-version"], capture_output=True, check=False, timeout=10)  # noqa: S603, S607
        r2 = subprocess.run(["ffprobe", "-version"], capture_output=True, check=False, timeout=10)  # noqa: S603, S607
    except OSError:
        return False
    return r1.returncode == 0 and r2.returncode == 0


@pytest.fixture(scope="module")
def synthetic_episodes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[bytes, float]]:
    """Build all synthetic 600 s S1E1 video files once per module when real FFmpeg is available."""
    if not _ffmpeg_works():
        return {}
    out_dir = tmp_path_factory.mktemp("s1e1_videos")
    built: dict[str, tuple[bytes, float]] = {}
    for spec in SERIES_SPECS:
        dest = out_dir / spec.filename
        elapsed = _build_synthetic_episode(dest, spec)
        built[spec.imdb_id] = (dest.read_bytes(), elapsed)
    return built


@pytest.fixture
def fake_qbit(media_root: Path) -> PieceEpisodeQbit:
    return PieceEpisodeQbit(media_root)


def _setup_member_client(make_client: Any, settings: Any, upstream: Any) -> tuple[Any, Any]:
    s = settings.model_copy(
        update={
            "local_index_url": "http://bitmagnet:3333/torznab/api",
            "local_index_budget_seconds": 1.0,
        }
    )
    admin = make_client(s)
    login(admin)
    _install_series_routes(upstream)
    create(admin, "viewer1")
    viewer = member(admin, "viewer1")
    return admin, viewer


def _run_getplay_readiness(viewer: Any, spec: SeriesSpec, fake_qbit: PieceEpisodeQbit) -> dict[str, Any]:
    """Run real Get & Play API sequence (releases -> from-result -> availability?plan=true) through partial ready."""
    t_rel0 = time.monotonic()
    rel_resp = viewer.get(
        f"/api/entertainment/releases/series/{spec.imdb_id}",
        params={"season": 1, "episode": 1, "wait": 5, "play": "true"},
    )
    assert rel_resp.status_code == 200, rel_resp.text
    releases_s = time.monotonic() - t_rel0
    release = _choose_s1e1_release(rel_resp.json(), spec)

    t_add0 = time.monotonic()
    add_resp = viewer.post(
        "/api/torrents/from-result",
        json={
            "provider": release["provider"],
            "magnet_url": release["magnet_url"],
            "title": release["title"],
            "attest_rights": True,
        },
    )
    assert add_resp.status_code == 201, add_resp.text
    add_s = time.monotonic() - t_add0
    digest = add_resp.json()["info_hash"].lower()
    assert digest == _digest_for(spec)

    # First availability poll triggers pack selection / force-start while 0 pieces are on disk.
    t_ready0 = time.monotonic()
    _fresh_qbit(viewer)
    first_avail = viewer.get(
        f"/api/entertainment/availability/series/{spec.imdb_id}",
        params={"hashes": digest, "plan": "true"},
    )
    assert first_avail.status_code == 200, first_avail.text
    if spec.is_pack:
        assert wait_until(lambda: any(p[0] == digest and p[1] == [1, 2] and p[2] == 0 for p in fake_qbit.priorities)), (
            f"season pack did not deselect E02/E03: {fake_qbit.priorities}"
        )

    # Deliver opening pieces (tail/credits still missing!) and poll availability until stream.ready == True.
    fake_qbit.deliver_opening(digest, fraction=0.45)

    def _ready_row() -> dict[str, Any] | None:
        _fresh_qbit(viewer)
        r = viewer.get(
            f"/api/entertainment/availability/series/{spec.imdb_id}",
            params={"hashes": digest, "plan": "true"},
        )
        assert r.status_code == 200, r.text
        for dl in r.json().get("downloads", []):
            if dl.get("hash") == digest and (dl.get("stream") or {}).get("ready"):
                return dl
        return None

    row = wait_until(_ready_row, timeout=15.0, step=0.05)
    assert row is not None, f"{spec.title} never reached stream.ready while partial"
    readiness_s = time.monotonic() - t_ready0
    media_id = int(row["stream"]["media"]["id"])
    return {
        "digest": digest,
        "media_id": media_id,
        "releases_s": round(releases_s, 4),
        "add_s": round(add_s, 4),
        "readiness_s": round(readiness_s, 4),
    }


def _credits_cache_rows(client: Any) -> list[list[Any]]:
    with client.app.state.cs.db.connect() as conn:
        rows = conn.execute("SELECT cache_key FROM probe_cache WHERE cache_key LIKE '[\"credits\"%'").fetchall()
    return [json.loads(r[0]) for r in rows]


@pytest.mark.skipif(not _ffmpeg_works(), reason="real FFmpeg not installed")
def test_getplay_s1e1_series_real_ffmpeg_partial_finished_and_end_playback(
    make_client: Any,
    settings: Any,
    upstream: Any,
    fake_qbit: PieceEpisodeQbit,
    synthetic_episodes: dict[str, tuple[bytes, float]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fresh_playback: Any,
) -> None:
    """Full real-FFmpeg Get & Play S1E1 ending matrix across five synthetic series."""
    credits._memory.clear()
    # Size partial readiness thresholds to ~25% of our compact 320x180 600 s test files so opening-ready is genuinely
    # partial while the 85-98% credits tail is still zeroed/missing on disk.
    monkeypatch.setattr(partial, "READY_BYTES", 4 * PIECE)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 2 * PIECE)
    monkeypatch.setattr(partial, "PROBE_START_BYTES", 2 * PIECE)
    monkeypatch.setattr(watch, "FIRST_LAST_AGAIN", (0.02, 0.05), raising=False)

    admin, viewer = _setup_member_client(make_client, settings, upstream)
    timings: list[dict[str, Any]] = []

    for spec in SERIES_SPECS:
        raw_bytes, encode_s = synthetic_episodes[spec.imdb_id]
        fake_qbit.register_episode(spec, raw_bytes)

        # 1. Release lookup -> add -> availability readiness (partial, tail missing).
        gp = _run_getplay_readiness(viewer, spec, fake_qbit)
        digest, media_id = gp["digest"], gp["media_id"]

        # Simulate SQLite having indexed the file while sparse/0 before completion to verify live-stat handling.
        with admin.app.state.cs.db.connect() as conn:
            conn.execute("UPDATE media SET size = 0 WHERE id = ?", (media_id,))

        # 2. Opening playback-info while partial must report an active partial download (fraction < 1).
        _fresh_qbit(viewer)
        pinfo_partial = viewer.get(f"/api/media/{media_id}/playback-info")
        assert pinfo_partial.status_code == 200, pinfo_partial.text
        dl_info = pinfo_partial.json().get("downloading")
        assert isinstance(dl_info, dict) and 0 < float(dl_info["fraction"]) < 1.0, pinfo_partial.json()

        # 3. /credits while partial (tail missing): MUST return {"start": None} with NO guess and NO cache poison.
        before_cache = len(_credits_cache_rows(admin))
        t_cp0 = time.monotonic()
        _fresh_qbit(viewer)
        partial_resp = viewer.get(f"/api/media/{media_id}/credits")
        assert partial_resp.status_code == 200, partial_resp.text
        partial_credits = partial_resp.json()
        credits_partial_s = time.monotonic() - t_cp0
        assert partial_credits == {"start": None}, (
            f"{spec.title}: partial /credits leaked verdict or guess: {partial_credits}"
        )
        assert len(_credits_cache_rows(admin)) == before_cache, f"{spec.title}: partial /credits poisoned probe_cache"

        # 4. Complete the download on disk (tail lands, mtime advances; no indexer rescan needed).
        fake_qbit.finish_download(digest)
        _fresh_qbit(viewer)

        # 5. /credits after completion: real FFmpeg detection, accurate start/guess, cached under live stat.
        t_cf0 = time.monotonic()
        finished_resp = viewer.get(f"/api/media/{media_id}/credits")
        assert finished_resp.status_code == 200, finished_resp.text
        finished_credits = finished_resp.json()
        credits_finished_cold_s = time.monotonic() - t_cf0

        assert abs(float(finished_credits["duration"]) - DURATION_S) <= 2.0, finished_credits
        if spec.expected_start is not None and not spec.final:
            # Day 51: found, but a picture follows the card for 60 s: where they start marks the episode watched,
            # and the card (a guess) never counts down over what might be a scene.
            assert finished_credits["start"] is None, f"{spec.title}: a card over a possible scene: {finished_credits}"
            assert abs(float(finished_credits["credits"]) - spec.expected_start) <= spec.tolerance, finished_credits
            assert finished_credits["guess"] == finished_credits["credits"], finished_credits
        elif spec.expected_start is not None:
            assert finished_credits.get("start") is not None, f"{spec.title}: missed credits: {finished_credits}"
            assert abs(float(finished_credits["start"]) - spec.expected_start) <= spec.tolerance, (
                f"{spec.title}: expected {spec.expected_start}±{spec.tolerance}, got {finished_credits}"
            )
            assert "guess" not in finished_credits
            if spec.kind == "dark_scene_split":
                assert float(finished_credits["start"]) >= 518.0, "dark final scene was mistaken for credits!"
                assert float(finished_credits["start"]) < 540.0, "credits started after mid-credits studio logo!"
        else:
            assert finished_credits["start"] is None
            assert "guess" in finished_credits
            expected_guess = float(finished_credits["duration"]) - credits.GUESS
            assert abs(float(finished_credits["guess"]) - expected_guess) <= 0.5

        cache_keys = _credits_cache_rows(admin)
        matching = [k for k in cache_keys if str(k[2]).endswith(spec.filename)]
        assert len(cache_keys) == before_cache + 1 and len(matching) == 1 and matching[0][3] == len(raw_bytes), (
            f"{spec.title}: cached under wrong file size: {matching}"
        )

        # Second /credits ask hits cache immediately.
        t_cc0 = time.monotonic()
        cached_resp = viewer.get(f"/api/media/{media_id}/credits")
        credits_finished_cached_s = time.monotonic() - t_cc0
        assert cached_resp.status_code == 200 and cached_resp.json() == finished_credits

        # 6. End-of-episode playback check via real HLS stream + FFmpeg frame decode (not just first frame!).
        _fresh_qbit(viewer)
        pinfo_done = viewer.get(f"/api/media/{media_id}/playback-info")
        assert pinfo_done.status_code == 200 and pinfo_done.json().get("downloading") is None, pinfo_done.json()
        hls_info = _verify_hls_end_playback(  # not final: where the credits start (day 51) still seeks the tail
            viewer, media_id, spec, finished_credits.get("start" if spec.final else "credits"), tmp_path
        )

        # 7. Real app.js player-state check (retry, no early skip on dark scene, countdown / Keep watching / Still watching).
        t_js0 = time.monotonic()
        player_out = _verify_app_js_player_state(
            spec if spec.final else replace(spec, player_action="guess"), float(finished_credits["duration"]),
            partial_credits, finished_credits,
            pinfo_partial.json(), pinfo_done.json(),
        )
        player_state_s = time.monotonic() - t_js0

        timings.append({
            "series": spec.title,
            "imdb_id": spec.imdb_id,
            "kind": spec.kind,
            "is_pack": spec.is_pack,
            "file_bytes": len(raw_bytes),
            "encode_s": round(encode_s, 3),
            "releases_s": gp["releases_s"],
            "add_s": gp["add_s"],
            "readiness_s": gp["readiness_s"],
            "credits_partial_s": round(credits_partial_s, 4),
            "credits_finished_cold_s": round(credits_finished_cold_s, 3),
            "credits_finished_cached_s": round(credits_finished_cached_s, 4),
            "detected_start": finished_credits.get("start"),
            "guess": finished_credits.get("guess"),
            "duration": round(float(finished_credits["duration"]), 2),
            "hls_end": hls_info,
            "player_state": player_out,
            "player_state_s": round(player_state_s, 3),
        })

    assert len(timings) == len(SERIES_SPECS)
    print("\nGETPLAY_EPISODE_END_TIMINGS=" + json.dumps(timings))


def test_getplay_s1e1_partial_to_finished_credits_journey_without_ffmpeg(
    make_client: Any,
    settings: Any,
    upstream: Any,
    fake_qbit: PieceEpisodeQbit,
    monkeypatch: pytest.MonkeyPatch,
    fresh_playback: Any,
) -> None:
    """CI-compatible (no FFmpeg required) Get & Play S1E1 ending journey across five synthetic series.

    Verifies release lookup, add, pack selection, partial readiness, /credits fail-closed while partial
    (no cache poison), live-stat /credits transition on completion, and app.js player-state transitions.
    """
    credits._memory.clear()
    monkeypatch.setattr(partial, "READY_BYTES", 4 * PIECE)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 2 * PIECE)
    monkeypatch.setattr(partial, "PROBE_START_BYTES", 2 * PIECE)
    monkeypatch.setattr(watch, "FIRST_LAST_AGAIN", (0.02, 0.05), raising=False)

    def fake_ffprobe(path: Path | str) -> dict[str, Any]:
        # Partial playback probes the local stream URL, finished playback probes the file.
        fmt = "mov,mp4,m4a,3gp,3g2,mj2" if Path(path).suffix == ".mp4" else "matroska,webm"
        return {
            "streams": [{"codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p"}],
            "format": {"format_name": fmt, "duration": str(DURATION_S)},
        }

    expected_by_name = {spec.filename: spec.expected_start for spec in SERIES_SPECS}
    detect_calls: list[str] = []

    def fake_detect(path: Path, _duration: float, _prefix: tuple[str, ...] = ()) -> float | None:
        detect_calls.append(path.name)
        return expected_by_name[path.name]

    # Exercise playback-info with the stub probe even in the CI image without FFmpeg.
    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "_run_ffprobe", fake_ffprobe)
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(fake_detect))

    admin, viewer = _setup_member_client(make_client, settings, upstream)
    synthetic_size = 12 * PIECE

    for spec in SERIES_SPECS:
        if spec.filename.endswith(".mp4"):
            moov = 2048
            blob = (
                (24).to_bytes(4, "big") + b"ftypisom" + b"\x00" * 12
                + (synthetic_size - 24 - moov).to_bytes(4, "big") + b"mdat"
                + b"\x00" * (synthetic_size - 32 - moov)
                + moov.to_bytes(4, "big") + b"moov" + b"\x00" * (moov - 8)
            )
        else:
            blob = b"\x1a\x45\xdf\xa3" + b"\x00" * (synthetic_size - 4)
        fake_qbit.register_episode(spec, blob)

        gp = _run_getplay_readiness(viewer, spec, fake_qbit)
        digest, media_id = gp["digest"], gp["media_id"]

        with admin.app.state.cs.db.connect() as conn:
            conn.execute("UPDATE media SET size = 0 WHERE id = ?", (media_id,))

        before_cache = len(_credits_cache_rows(admin))
        _fresh_qbit(viewer)
        pinfo_partial = viewer.get(f"/api/media/{media_id}/playback-info")
        assert pinfo_partial.status_code == 200
        partial_credits = viewer.get(f"/api/media/{media_id}/credits").json()
        assert partial_credits == {"start": None}
        assert len(_credits_cache_rows(admin)) == before_cache
        assert spec.filename not in detect_calls

        fake_qbit.finish_download(digest)
        _fresh_qbit(viewer)
        pinfo_done = viewer.get(f"/api/media/{media_id}/playback-info")
        assert pinfo_done.status_code == 200
        finished_credits = viewer.get(f"/api/media/{media_id}/credits").json()
        assert finished_credits["duration"] == DURATION_S
        if spec.expected_start is not None:
            assert finished_credits == {"start": spec.expected_start, "duration": DURATION_S}
        else:
            assert finished_credits == {"start": None, "duration": DURATION_S, "guess": DURATION_S - credits.GUESS}
        assert detect_calls.count(spec.filename) == 1
        assert viewer.get(f"/api/media/{media_id}/credits").json() == finished_credits
        assert detect_calls.count(spec.filename) == 1, "second /credits call must hit cache"

        if NODE is not None:
            _verify_app_js_player_state(
                spec, DURATION_S, partial_credits, finished_credits, pinfo_partial.json(), pinfo_done.json()
            )
