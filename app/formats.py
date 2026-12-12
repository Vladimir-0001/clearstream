"""Which file extensions are video, in one place (day 38, #517 (a)).

The library (``indexer``), the download side (``partial``: which file of a torrent Play opens) and subtitle names
each kept their own list, and they drifted: the library never had MPEG-TS, so a .ts download got no ``stream``
(Play waited blind for 48 s on a copy whose whole opening was on disk) and a finished one stayed "Adding to your
library" for good. tests/test_d38_ts_library.py fails if a list stops matching these. A list that leaves a format
out on purpose does so here, with its reason. An extension alone is not the whole answer for .ts/.m2ts (TypeScript
uses .ts too): the library also checks the bytes (``indexer.mpeg_ts``).

Not here, because they don't decide "is this a video": the per-container lists that pick how a file is read or
repaired (``partial.MKV_SUFFIXES``/``MP4_SUFFIXES``, ``transcode.FAST_PROBE_SUFFIXES``/``MP4_SUFFIXES``,
``caretaker.REMUX_FORMATS``), and ``releases``' name parsing, which reads a release name's container for ranking.
"""

from __future__ import annotations

# The library's videos and the type each is stored with (``media.mime``). MPEG-TS is ``video/mp2t``: never
# browser-playable (``routers.media.BROWSER_PLAYABLE``), so it always plays through remux or transcode, never direct.
VIDEO_MIME: dict[str, str] = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
    ".mov": "video/quicktime", ".ogv": "video/ogg", ".avi": "video/x-msvideo",
    ".ts": "video/mp2t", ".m2ts": "video/mp2t",
}
VIDEO_SUFFIXES: frozenset[str] = frozenset(VIDEO_MIME)

# A downloading file plays through the gate (``transcode.input_protocols``), whose ffmpeg demuxer whitelist is
# ``transcode.GATE_FORMATS``. Each download suffix's demuxer, so the drift test can check the gate allows it.
GATE_DEMUXER: dict[str, str] = {
    ".mkv": "matroska", ".webm": "matroska", ".mp4": "mov", ".m4v": "mov", ".mov": "mov", ".avi": "avi",
    ".ts": "mpegts", ".m2ts": "mpegts",
}
# Downloads: every library video but .ogv (on purpose: the gate allows no ogg demuxer, so a downloading .ogv could
# not open before it finished; finished, the library plays it as any file). Releases with .ogv files are vanishingly
# rare; allowing ogg in the gate is a security review of its own (docs/SECURITY.md, the gate's demuxer list).
DOWNLOAD_SUFFIXES: frozenset[str] = frozenset(GATE_DEMUXER)
# MPEG-TS carries AAC as ADTS, which MP4 can't hold as it is: a copied soundtrack is repacked (``transcode``).
MPEG_TS_SUFFIXES: frozenset[str] = frozenset(s for s, demuxer in GATE_DEMUXER.items() if demuxer == "mpegts")

# Subtitle sidecars match a video's name with its extension cut off: wider on purpose (a sidecar beside a .wmv or
# .mpg still names that film, though the library doesn't list those files).
SUBTITLE_VIDEO_SUFFIXES: frozenset[str] = VIDEO_SUFFIXES | {".wmv", ".mpg", ".mpeg"}
