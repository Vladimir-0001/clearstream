"""GPU video encoding (NVIDIA NVENC, Intel VA-API) with automatic CPU fallback.

Re-encoding video is the one thing that saturates the NAS's CPU, and a CPU spike from downloads or indexing
stalls every converted stream at once. When the container can reach an NVIDIA GPU, video is decoded, scaled and
encoded there instead; ffmpeg's CPU work shrinks to demuxing, audio and muxing. Design, setup and measurements:
docs/GPU-ENCODING.md.

Encoders, best first:

* ``cuda``  - NVDEC decode, ``scale_cuda`` (resize + 10-bit to 8-bit) and ``h264_nvenc``; frames never leave the GPU.
* ``nvenc`` - CPU decode and scaling, ``h264_nvenc`` encode (sources NVDEC cannot decode, such as AV1 on Turing).
* ``vaapi`` - Intel Quick Sync through VA-API (``h264_vaapi``): VA-API decode when the driver takes the source (CPU
  decode + upload otherwise), ``scale_vaapi``, and HDR tone-mapped on the CPU between them. Only when this host has
  no NVIDIA device and a render node whose vendor is Intel (0x8086; ``render_node``). AMD is not tested and not used.
* ``cpu``   - ``libx264``, the original path.

``detect`` runs real test encodes once (an encoder listed by ``ffmpeg -encoders`` may still have no device or
driver behind it). Each session then walks ``chain``: an encoder that exits before writing any output (NVENC
session limit, driver error, unsupported stream) is replaced by the next one, so a GPU problem costs one ffmpeg
start, never a failed Play. Repeated GPU failures switch NVIDIA off until a later re-check, and Intel off until the
server restarts (``failed``; docs/GPU-ENCODING.md "Intel (VA-API)").

Settings (environment):

* ``CLEARSTREAM_GPU``: ``auto`` (default) uses the GPU when the test encode passes; ``off`` forces the CPU.
* ``CLEARSTREAM_GPU_DECODE``: ``auto`` (default) or ``off`` (keep decoding on the CPU, encode on the GPU).
* ``CLEARSTREAM_GPU_MAX_SESSIONS``: concurrent GPU encodes (default 4; GeForce drivers cap NVENC sessions per
  system, and the fallback covers anything else using them).
* ``CUDA_CACHE_PATH``: where CUDA keeps compiled ``scale_cuda`` kernels (without a writable cache every ffmpeg
  start recompiles them, about 3.5 s). Defaults to ``<data_dir>/cuda-cache`` (persisting across container
  recreates; falls back to the system temp directory if no writable ``data_dir`` is available).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

CPU, NVENC, CUDA, VAAPI = "cpu", "nvenc", "cuda", "vaapi"
GPU_ENCODERS = (CUDA, NVENC, VAAPI)
NVIDIA, INTEL = "nvidia", "intel"
DEFAULT_MAX_SESSIONS = 4
DETECT_TIMEOUT = 30.0
READY_TIMEOUT = 5.0  # a conversion waits this long for a detection still running, then uses the CPU
FAILURE_LIMIT = 3  # consecutive GPU start failures before the GPU is switched off
# Day-13 review: out-of-memory failures in a row, with no GPU run succeeding between and at most one session of ours on
# the GPU, before it is switched off too (``failed``): its memory is held by something else. Day 14 (PT-44): one per
# start at most, counted at its ``nvenc`` run, so only a start in which every GPU encoder ran out of memory counts.
MEMORY_FAILURE_LIMIT = 5
# Day 14 (PT-44, docs/SECURITY.md "Day 14: PT-43 to PT-46"): how often a GPU run is checked for its first output, when
# it counts as a success (``Encoder._watch_output``). A start killed before then is neither a success nor a failure.
OUTPUT_POLL = 0.5
RECHECK_SECONDS = 600.0
DEVICE = Path("/dev/nvidiactl")
# Intel (docs/GPU-ENCODING.md "Intel (VA-API)"): a render node's number says nothing about its maker (renderD128 is the
# NVIDIA card on the desktop), so ``render_node`` reads each node's PCI vendor here and takes the first Intel one.
DRM_CLASS = Path("/sys/class/drm")
INTEL_VENDOR = "0x8086"
# VA-API decodes these on Gen9.5 (UHD 630, Coffee Lake) and newer. AV1 only from Gen12, gated like NVDEC's by
# ``Status.decode_av1``. Anything else is decoded on the CPU and uploaded (``transcode._video_args``).
VAAPI_DECODE = {
    "hevc": {"yuv420p", "yuvj420p", "yuv420p10le"},
    "h264": {"yuv420p", "yuvj420p"},
    "vp9": {"yuv420p", "yuv420p10le"},
    "av1": {"yuv420p", "yuv420p10le"},
    "mpeg2video": {"yuv420p"},
}
# NVDEC decodes these on Ampere/Ada+ (and Turing for H.264/HEVC/VP9/MPEG-2). ``av1`` is gated at runtime by
# ``Status.decode_av1`` (probed in ``detect()``) so Turing cards and Debian FFmpeg 5.1 (defaulting to libdav1d
# without CUDA hwaccel) never pay a failing spawn or trip ``FAILURE_LIMIT``.
GPU_DECODE = {
    "hevc": {"yuv420p", "yuvj420p", "yuv420p10le"},
    "h264": {"yuv420p", "yuvj420p"},  # NVDEC has no 10-bit or 4:2:2 H.264
    "vp9": {"yuv420p", "yuv420p10le"},
    "av1": {"yuv420p", "yuv420p10le"},
    "mpeg2video": {"yuv420p"},
}
# Valid 128x128 1-frame AV1 IVF (77 bytes) used by detect() to probe hardware AV1 NVDEC without needing an AV1 encoder.
_AV1_SAMPLE = base64.b64decode(
    "REtJRgAAIABBVjAxgACAAAEAAAABAAAAAQAAAAAAAAAhAAAAAAAAAAAAAAASAAoKAAAAAzf/5//MAjIREACP4AAAkAAAgAHFeFKYzSw="
)
# The failure came from NVENC itself (session limit, driver/API mismatch, no device): another GPU encoder
# would fail the same way. Anything else (a decode problem) may still work with CPU decoding + NVENC.
_ENCODER_FAILURE = re.compile(r"nvenc|OpenEncodeSession|InitializeEncoder|NV_ENC|No capable devices|CUDA_ERROR"
                              r"|vaapi_encode|Failed to (?:initialise|create) VAAPI|vaInitialize", re.I)
# A failure whose output names the GPU at all (NVENC, CUDA, its decoder or hwaccel setup). Only these count towards
# FAILURE_LIMIT (day 5, docs/IOS-PLAYBACK.md "Day 5"): a damaged file's start fails with the decoder's or the audio's
# words ("Invalid data found", "Rematrix is needed…"), and three of those used to switch NVENC off for every viewer.
# transcode.gpu_fault reads the same words to tell a GPU failure from the file's.
GPU_NAMED = re.compile(r"nvenc|NV_ENC|OpenEncodeSession|InitializeEncoder|No capable devices|cuda|cuvid|nvdec|hwaccel"
                       r"|vaapi|VA-API|libva|vaInitialize|iHD_drv|\bva\w+\(\) failed", re.I)
# Consumer drivers refuse sessions beyond their limit with "out of memory"; that is load, not a broken GPU.
_SESSION_LIMIT = re.compile(r"OpenEncodeSessionEx failed: out of memory|incompatible client key", re.I)
# Day 12 (pentest PT-40, docs/SECURITY.md "Day 12: PT-38 to PT-40"): the GPU refusing *this stream's* parameters, which
# still names it. A 32x32 H.264 file printed "Video width 32 not within range from 48 to 4096" (NVDEC's size check,
# with "hwaccel initialisation returned error") and "InitializeEncoder failed: invalid param (8): Frame Dimension less
# than the minimum supported value" (NVENC's) on the RTX 2080 SUPER, so one forced re-encode counted two failures and a
# second one switched NVENC off for the whole house for RECHECK_SECONDS. NVDEC's capability refusals (size, macroblock
# count, a profile or chroma format it lacks) and NVENC's parameter errors (NV_ENC_ERR_INVALID_PARAM = 8,
# NV_ENC_ERR_UNSUPPORTED_PARAM = 12, ffmpeg's own size check against the encoder's caps) are the file's, not the
# GPU's: the session still moves on (and skips NVENC for an NVENC refusal), but they never count towards FAILURE_LIMIT.
# Device, driver, session and CUDA errors ("OpenEncodeSessionEx failed: unsupported device", "CUDA_ERROR_*", a bare
# "InitializeEncoder failed" or "hwaccel initialisation returned error") still count, as on day 5.
#
# Day-12 review (docs/SECURITY.md "Day 12 review fixes"): NVENC's parameter codes alone ("invalid param (8)",
# "unsupported param (12)", NV_ENC_ERR_*_PARAM) are no longer the file's. A driver that rejects one of our own options
# ("-tune hq", the preset, low's "-maxrate"/"-level": "invalid param (8): Invalid Level.") prints the same code for
# every film, and would then never switch NVENC off: every Play would pay a failed NVENC start. Only the size and
# capability phrases below say the stream was refused; with one of them the code is the file's (the 32x32 case), on its
# own it counts. And a real GPU failure in the same output (``_GPU_BROKEN``) counts whatever else it says.
_STREAM_REFUSED = re.compile(
    r"not within range from \d+ to \d+|Frame Dimension (?:less|greater) than|(?:Width|Height) \d+ (?:exceeds|below)"
    r"|Hardware is lacking required capabilities|macroblock count \d+ exceeds"
    r"|No support for codec \w+|Codec not supported|does not support (?:codec )?av1", re.I)
# The device, driver, session or CUDA failing: the GPU's fault even beside a size refusal (day-12 review). Day 13
# (PT-42): every CUDA error but running out of memory, which is ``_GPU_MEMORY``'s.
_GPU_BROKEN = re.compile(r"CUDA_ERROR_(?!OUT_OF_MEMORY\b)\w+|OpenEncodeSessionEx failed|No capable devices"
                         r"|no encode device|unsupported device|Driver does not support"
                         r"|Cannot load lib(?:cuda|nvidia|nvcuvid)"
                         r"|vaInitialize failed|Failed to initialise VAAPI|Failed to create a VAAPI device"
                         r"|va_openDriver\(\) returns -?\d+|GPU HANG", re.I)
# Day 13 (pentest PT-42, docs/SECURITY.md "Day 13: PT-41 and PT-42"): the GPU out of memory for this start. A large
# in-range stream (an 8192x8192 HEVC passes the size pre-check) makes NVDEC's frame pool or the CUDA scaler's buffers
# fail to allocate ("cuMemAlloc(...) failed -> CUDA_ERROR_OUT_OF_MEMORY: out of memory", "Failed to allocate CUDA
# frame"), and so do the other sessions' frames on a busy card. Either way the file's or the load's, never a broken GPU:
# like ``_SESSION_LIMIT`` it moves the session on (after a decode-side one ``nvenc`` decodes on the CPU) and never
# counts. Three such forced re-encodes switched NVENC off for the house for RECHECK_SECONDS. Beside a real device,
# driver or session error (``_GPU_BROKEN``) it still counts, as a size refusal does. Day 15 (docs/GPU-ENCODING.md
# "Day 15: a real NVDEC out-of-memory"): the RTX 2080 SUPER, idle, printed "decoder->cvdl->cuvidCreateDecoder(...)
# failed -> CUDA_ERROR_OUT_OF_MEMORY: out of memory" for the pentest's 8192x8192 HEVC Main 10 (the modelled words
# plus the loader's prefix), then filter-graph errors from the software fallback; ``nvenc`` played it (exit 0).
_GPU_MEMORY = re.compile(r"CUDA_ERROR_OUT_OF_MEMORY|out of memory|Failed to allocate (?:a )?CUDA frame"
                         r"|Cannot allocate memory", re.I)
# NVENC itself named: after an out-of-memory failure, another GPU encoder would fail the same way only then.
_NVENC_NAMED = re.compile(r"nvenc|OpenEncodeSession|InitializeEncoder|NV_ENC", re.I)
STDERR_TAIL = 4096


@dataclass
class Status:
    encode: bool = False
    decode: bool = False
    reason: str = "not checked yet"
    checked: float = field(default_factory=time.time)
    # Day-13 review: out-of-memory failures in a row on a GPU nothing else of ours used (``failed``). Kept on this
    # answer, so a new detection (or a test's own Status) starts from none.
    memory_failures: int = 0
    decode_av1: bool = False  # True only when detect() proved hardware AV1 NVDEC works with this ffmpeg build
    vendor: str = NVIDIA  # whose GPU ``encode`` is about: NVIDIA (``cuda``/``nvenc``) or INTEL (``vaapi``)
    node: str = ""  # Intel: the render node detect() proved (``render_node``)
    rate: str = ""  # Intel: the rate control the driver took without a cap (``vaapi_options``)
    capped: str = ""  # Intel: and with one


_status: Status | None = None
_detection: asyncio.Task[Status] | None = None
_active = 0
_failures = 0
_deaths = 0  # GPU runs in a row that died mid-film (``lost``); reset by a clean end or by our stop after output
_recheck_at = 0.0
_data_dir: Path | None = None


def configure(data_dir: Path | None) -> None:
    """Remember the app's persistent ``data_dir`` so ``CUDA_CACHE_PATH`` survives container recreates."""
    global _data_dir
    _data_dir = Path(data_dir) if data_dir is not None else None


def _writable_dir(path: Path) -> bool:
    """True when ``path`` (or its nearest existing ancestor) is a writable directory."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe.is_dir() and os.access(probe, os.W_OK)


def default_cuda_cache_path(data_dir: Path | None = None) -> Path:
    """Persistent folder for compiled CUDA kernels (avoids ~3.5 s JIT recompile after container recreates)."""
    candidates: list[Path] = []
    chosen = data_dir if data_dir is not None else _data_dir
    if chosen is not None:
        candidates.append(Path(chosen))
    env_dir = os.environ.get("CLEARSTREAM_DATA_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.append(Path("/data"))
    for folder in candidates:
        if _writable_dir(folder):
            return folder / "cuda-cache"
    return Path(tempfile.gettempdir()) / "clearstream-cuda-cache"


def _setting(name: str, default: str) -> str:
    return os.environ.get(name, default).strip().lower() or default


def max_sessions() -> int:
    try:
        return max(0, int(_setting("CLEARSTREAM_GPU_MAX_SESSIONS", str(DEFAULT_MAX_SESSIONS))))
    except ValueError:
        return DEFAULT_MAX_SESSIONS


def _run(args: list[str]) -> str | None:
    """Run a probe command; None on success, else the end of its error output."""
    try:
        done = subprocess.run(args, capture_output=True, timeout=DETECT_TIMEOUT, check=False)  # noqa: S603 - fixed argv
    except (subprocess.SubprocessError, OSError) as exc:
        return str(exc)
    return None if done.returncode == 0 else done.stderr.decode(errors="replace").strip()[-300:] or "failed"


def detect(data_dir: Path | None = None) -> Status:
    """Prove NVENC (and NVDEC + scale_cuda) work with real tiny encodes. Blocking; call from a thread."""
    if _setting("CLEARSTREAM_GPU", "auto") in {"off", "cpu", "0", "false", "no"}:
        return Status(reason="switched off (CLEARSTREAM_GPU=off)")
    exe = shutil.which("ffmpeg")
    if exe is None:
        return Status(reason="ffmpeg is not installed")
    if not DEVICE.exists():
        node = render_node()
        if node is None:
            return Status(reason=f"no NVIDIA device ({DEVICE} is missing) and no Intel render node")
        return _detect_vaapi([exe, "-hide_banner", "-nostdin", "-loglevel", "error"], node)
    cache_path = Path(os.environ.setdefault("CUDA_CACHE_PATH", str(default_cuda_cache_path(data_dir))))
    with contextlib.suppress(OSError):
        cache_path.mkdir(parents=True, exist_ok=True)
    base = [exe, "-hide_banner", "-nostdin", "-loglevel", "error"]
    # Encode with the session options so a driver too old for them fails here, not at Play.
    nvenc = [*nvenc_options(25), "-forced-idr", "1", "-force_key_frames", "expr:gte(t,n_forced*1)"]
    error = _run([*base, "-f", "lavfi", "-i", "color=black:s=320x240:r=25:d=0.5", "-pix_fmt", "yuv420p",
                  *nvenc, "-f", "null", "-"])
    if error is not None:
        return Status(reason=f"NVENC test encode failed: {error}")
    if _setting("CLEARSTREAM_GPU_DECODE", "auto") in {"off", "cpu", "0", "false", "no"}:
        return Status(encode=True, reason="NVENC encode; decoding on the CPU (CLEARSTREAM_GPU_DECODE=off)")
    with tempfile.TemporaryDirectory(prefix="clearstream-gpu-") as tmp:
        sample = str(Path(tmp) / "sample.mp4")
        # Prefer a 10-bit HEVC sample (warms 10-bit scale_cuda kernels too), but decouple NVDEC detection from
        # 10-bit hevc_nvenc: cards without 10-bit HEVC encode still have working NVDEC + scale_cuda for H.264/HEVC.
        sample_error = _run([*base, "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=0.5", "-pix_fmt", "p010le",
                             "-c:v", "hevc_nvenc", "-profile:v", "main10", sample])
        if sample_error is not None:
            sample_error = _run([*base, "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=0.5", "-pix_fmt", "yuv420p",
                                 "-c:v", "h264_nvenc", sample])
        error = sample_error or _run(
            [*base, *cuda_input(), "-i", sample, "-vf", "scale_cuda=w=160:h=120:format=nv12", *nvenc,
             "-f", "null", "-"])
        if error is not None:
            return Status(encode=True, reason=f"NVENC encode; GPU decoding unavailable: {error}")
        av1_sample = Path(tmp) / "sample.ivf"
        av1_sample.write_bytes(_AV1_SAMPLE)
        # Probe AV1 NVDEC with the exact input flags sessions use (no -c:v override): fails cleanly on Turing
        # and on Debian FFmpeg 5.1 (default libdav1d without CUDA hwaccel) so AV1 stays on NVENC there.
        decode_av1 = _run([*base, *cuda_input(), "-i", str(av1_sample),
                           "-vf", "scale_cuda=w=64:h=64:format=nv12", "-f", "null", "-"]) is None
    return Status(encode=True, decode=True, decode_av1=decode_av1,
                  reason="NVDEC decode, CUDA scaling and NVENC encode")


def render_node(drm: Path | None = None) -> str | None:
    """The first render node (``/dev/dri/renderD*``) whose PCI vendor is Intel, or None. Its number varies by host and
    by which cards are in it, and renderD128 can be any maker's, so only the vendor file counts."""
    drm = drm or DRM_CLASS
    try:
        nodes = sorted(drm.glob("renderD*"), key=lambda node: int(node.name[len("renderD"):] or 0))
    except (OSError, ValueError):
        return None
    for node in nodes:
        try:
            vendor = (node / "device" / "vendor").read_text().strip().lower()
        except OSError:
            continue
        if vendor == INTEL_VENDOR and Path("/dev/dri", node.name).exists():
            return str(Path("/dev/dri", node.name))
    return None


# Intel rate control, best first (docs/GPU-ENCODING.md "Intel (VA-API)"): constant quality like libx264's CRF and
# NVENC's -cq when the driver has it (ICQ), constant QP otherwise; with a bitrate cap (``transcode.video_cap``),
# quality-defined VBR under the cap (QVBR), plain VBR otherwise. ``detect`` keeps the first each driver takes.
VAAPI_RATES = ("ICQ", "CQP")
VAAPI_CAPPED_RATES = ("QVBR", "VBR")


def vaapi_options(quality: int, cap: int | None = None, found: Status | None = None) -> list[str]:
    """``h264_vaapi`` settings matched to the libx264 profile: no B-frames (decode and presentation times stay equal so
    fragments join exactly), High profile at level 4.1, the rate control ``detect`` proved. Keyframes are forced by the
    caller; VA-API makes every forced keyframe an IDR."""
    found = found or _status or Status()
    args = ["-c:v", "h264_vaapi", "-bf", "0", "-profile:v", "high", "-level:v", "4.1"]
    if cap:
        rate = found.capped or VAAPI_CAPPED_RATES[0]
        args += ["-rc_mode", rate, "-b:v", str(cap), "-maxrate", str(cap), "-bufsize", str(cap * 2)]
        return [*args, "-global_quality", str(quality)] if rate == "QVBR" else args
    rate = found.rate or VAAPI_RATES[0]
    return [*args, "-rc_mode", rate, "-qp" if rate == "CQP" else "-global_quality", str(quality)]


def vaapi_input(node: str | None = None, decode: bool = True) -> list[str]:
    """Open the Intel device as ``va`` for the filters (``scale_vaapi``, ``hwupload``) and, with ``decode``, decode on
    it into VA-API surfaces. ``-threads`` and the surface pool as for NVDEC (``cuda_input``)."""
    node = node or (_status.node if _status else "") or "/dev/dri/renderD128"
    device = ["-init_hw_device", f"vaapi=va:{node}", "-filter_hw_device", "va"]
    if not decode:
        return device
    return [*device, "-hwaccel", "vaapi", "-hwaccel_device", "va", "-hwaccel_output_format", "vaapi",
            "-threads", str(DECODE_THREADS), "-extra_hw_frames", str(EXTRA_HW_FRAMES)]


def _detect_vaapi(base: list[str], node: str) -> Status:
    """Prove the Intel encoder with the session's options (the rate controls in order), then VA-API decode +
    ``scale_vaapi`` on a 10-bit HEVC sample (an 8-bit H.264 one if the driver can't make that)."""
    found = Status(vendor=INTEL, node=node)
    keyframes = ["-force_key_frames", "expr:gte(t,n_forced*1)", "-g", "9999", "-sc_threshold", "0"]
    source = ["-f", "lavfi", "-i", "color=black:s=320x240:r=25:d=0.5", "-vf", "format=nv12,hwupload"]
    error: str | None = "no rate control tried"
    for rate in VAAPI_RATES:
        found.rate = rate
        error = _run([*base, *vaapi_input(node, decode=False), *source, *vaapi_options(25, found=found), *keyframes,
                      "-f", "null", "-"])
        if error is None:
            break
    if error is not None:
        return Status(vendor=INTEL, node=node, reason=f"Intel VA-API test encode failed on {node}: {error}")
    for rate in VAAPI_CAPPED_RATES:
        found.capped = rate
        if _run([*base, *vaapi_input(node, decode=False), *source, *vaapi_options(25, 2_000_000, found), *keyframes,
                 "-f", "null", "-"]) is None:
            break
    else:
        found.capped = ""
        return Status(vendor=INTEL, node=node, rate=found.rate,
                      reason=f"Intel VA-API on {node} has no capped rate control ({'/'.join(VAAPI_CAPPED_RATES)})")
    found.encode = True
    if _setting("CLEARSTREAM_GPU_DECODE", "auto") in {"off", "cpu", "0", "false", "no"}:
        found.reason = f"Intel VA-API encode on {node}; decoding on the CPU (CLEARSTREAM_GPU_DECODE=off)"
        return found
    with tempfile.TemporaryDirectory(prefix="clearstream-gpu-") as tmp:
        sample = str(Path(tmp) / "sample.mp4")
        upload = ["-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=0.5"]
        sample_error = _run([*base, *vaapi_input(node, decode=False), *upload, "-vf", "format=p010le,hwupload",
                             "-c:v", "hevc_vaapi", "-profile:v", "main10", sample])
        if sample_error is not None:
            sample_error = _run([*base, *vaapi_input(node, decode=False), *upload, "-vf", "format=nv12,hwupload",
                                 "-c:v", "h264_vaapi", sample])
        error = sample_error or _run([*base, *vaapi_input(node), "-i", sample,
                                      "-vf", "scale_vaapi=w=160:h=120:format=nv12", *vaapi_options(25, found=found),
                                      "-f", "null", "-"])
    if error is not None:
        found.reason = f"Intel VA-API encode on {node}; VA-API decoding unavailable: {error}"
        return found
    found.decode = True
    found.reason = f"Intel VA-API decode, scaling and encode on {node} ({found.rate}, capped {found.capped})"
    return found


def nvenc_options(quality: int) -> list[str]:
    """``h264_nvenc`` settings matched to the libx264 profile: no B-frames (like ``-tune zerolatency``, so decode
    and presentation times stay equal and fragments join exactly), constant quality capped like the CPU path,
    spatial AQ for flat areas. Keyframes are forced by the caller."""
    return ["-c:v", "h264_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", str(quality), "-b:v", "0",
            "-bf", "0", "-spatial-aq", "1", "-profile:v", "high", "-level:v", "4.1"]


# NVDEC decodes into a fixed pool of at most 32 surfaces: the stream's reference + reorder frames, 5 working
# surfaces, one per decoder thread and the extra frames asked for here (more than 32 and the decoder won't open; the
# session falls back to ``nvenc``). Frames held downstream come from the same pool, and FFmpeg's defaults (a thread
# per core, no extra frames) emptied it on some films: "No decoder surfaces left", then "hardware accelerator failed
# to decode picture" for every frame (a 3 h H.265 film took 98 s for 20 s of video) or a failed filter reinit on
# H.264. Two threads and 12 spare frames ran clean on the 44 HEVC files measured then (docs/GPU-ENCODING.md, "Decoder
# surfaces"). Day 9 (U9-1, docs/GPU-ENCODING.md "Day 9: CUDA decode threads (U9-1)"): not on every H.264. A scale_cuda
# with nothing to do (same size, already nv12) hands the decoder's own surfaces to NVENC, whose queue holds about 16;
# a one-reference stream (Constrained Baseline: the kit's films, a library 1080p) then gets 20 surfaces in all and
# wrote 20 frames, then sound only. Fewer threads don't help (one less surface); the fix is ``passthrough=0`` on the
# CUDA scale (transcode._video_args; a copy, so the pool holds only the stream), which keeps these numbers right up
# to 13 reference + reorder frames.
DECODE_THREADS = 2
EXTRA_HW_FRAMES = 12


def cuda_input() -> list[str]:
    return ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
            "-threads", str(DECODE_THREADS), "-extra_hw_frames", str(EXTRA_HW_FRAMES)]


def current() -> Status:
    """What the last detection found (an empty ``Status`` before it ran)."""
    return _status or Status()


def status() -> dict[str, Any]:
    current = _status or Status()
    return {"encode": current.encode, "decode": current.decode, "reason": current.reason,
            "active": _active, "max_sessions": max_sessions(), "vendor": current.vendor}


def _switch_off(reason: str, **extra: Any) -> None:
    """Repeated GPU failures: the CPU converts from now on. NVIDIA is checked again after RECHECK_SECONDS, as before.

    Intel (docs/GPU-ENCODING.md "Intel (VA-API)", lead 2026-12-27): off until the server restarts. The UHD 630 shares
    the host with the family's films; an iGPU that hangs (i915 GPU reset) tends to hang again, and a re-check every
    10 min would put each new film back on it. ``absent`` then says so, and the admin line below names the cause."""
    global _status, _recheck_at
    vendor = _status.vendor if _status is not None else NVIDIA
    _status = Status(reason=reason, vendor=vendor)
    if vendor == INTEL:
        _recheck_at = 0.0
        log.warning("ADMIN: Intel GPU encoding switched off until the server restarts; conversions use the CPU",
                    extra={"reason": reason[:300], **extra})
    else:
        _recheck_at = time.monotonic() + RECHECK_SECONDS
        log.warning("gpu encoding switched off until a re-check", extra={"seconds": RECHECK_SECONDS, **extra})


def absent() -> bool:
    """Day 13 (docs/STREAMING.md "Day 13: server"): this server has no GPU it can encode on for as long as it runs:
    detection answered and found none, its settings switch it off, or its test encode failed (``start`` doesn't check
    again then). Not a GPU switched off after failed starts (checked again after RECHECK_SECONDS), nor one still being
    checked (no answer yet). Was ``transcode.gpu_absent`` reading ``_status`` and ``_recheck_at`` from outside."""
    return _status is not None and not _status.encode and not _recheck_at


def reset(found: Status | None = None) -> None:
    """Day 13, for tests: forget every GPU state (detection, sessions, failures, re-check). With ``found``, act as if
    detection had answered that, so nothing is detected (``start`` keeps it, as it keeps any answer). A detection still
    running from before is fenced off: its answer is dropped, never written over this state later."""
    global _status, _detection, _active, _failures, _deaths, _recheck_at
    _status, _detection, _active, _failures, _deaths, _recheck_at = found, None, 0, 0, 0, 0.0


def start() -> None:
    """Begin detection in the background. Idempotent; re-checks a GPU that repeated failures switched off."""
    global _detection
    loop = asyncio.get_running_loop()
    if _detection is not None and not _detection.done() and _detection.get_loop() is loop:
        return
    if _status is not None and (_status.encode or not _recheck_at or time.monotonic() < _recheck_at):
        return

    async def run() -> Status:
        global _status, _failures, _recheck_at
        found = await asyncio.to_thread(detect)
        if _detection is not asyncio.current_task():
            # Day 13: forgotten meanwhile (``reset``, a test's fixture): a test's earlier detection, finishing during
            # the next test, wrote its answer over the state that test had set.
            return found
        _status, _failures, _recheck_at = found, 0, 0.0
        log.info("gpu encoding", extra={"encode": found.encode, "decode": found.decode, "reason": found.reason})
        return found

    _detection = loop.create_task(run())


async def ready(timeout: float = READY_TIMEOUT) -> Status:
    start()
    if _detection is not None and not _detection.done():
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(_detection), timeout)
    return _status or Status(reason="detection still running")


def can_decode(found: Status, video: dict[str, Any] | None) -> bool:
    """True when NVDEC + scale_cuda can decode ``video`` on this host GPU and FFmpeg build."""
    if not found.decode or not video:
        return False
    codec = str(video.get("codec") or "")
    if codec == "av1" and not found.decode_av1:
        return False
    table = VAAPI_DECODE if found.vendor == INTEL else GPU_DECODE
    return video.get("pix_fmt") in table.get(codec, set())


# The VA-API branch is in transcode._video_args since #256 and carries the quality steps; True also moves ``auto``
# conversions there (``chain``).
VAAPI_WIRED = False


async def chain(info: dict[str, Any]) -> list[str]:
    """Encoders to try for one session, best first. Copied video needs no video encoder."""
    if info.get("copy_video"):
        return [CPU]
    found = await ready()
    if not found.encode:
        return [CPU]
    if found.vendor == INTEL:
        # #256: the 720/1080 steps (and ``low``) run on it (transcode._vaapi_video_args). The film's own conversion
        # (``auto``) stays on the CPU until VAAPI_WIRED: that one changes what every home screen gets, and waits for
        # its own proof on production's UHD 630.
        stepped = info.get("quality") not in (None, "auto")
        return [VAAPI, CPU] if VAAPI_WIRED or stepped else [CPU]
    decodable = can_decode(found, info.get("video"))
    return [CUDA, NVENC, CPU] if decodable else [NVENC, CPU]


class Hold:
    """A GPU session kept for a native VOD session's life (day 9, docs/STREAMING.md "Day 9: server"): counted in
    ``_active`` from ``hold()`` until ``release()``, and lent to that session's encoder runs (one at a time, ``busy``)
    instead of a claim of their own, so a seek's new run never finds the GPU full."""

    def __init__(self) -> None:
        self.live = True
        self.busy = False

    def release(self) -> None:
        global _active
        if self.live:
            self.live = False
            _active = max(0, _active - 1)


def hold() -> Hold | None:
    """Take a GPU session until ``Hold.release``; None when NVENC isn't working or every session is in use."""
    global _active
    if not (_status and _status.encode) or _active >= max_sessions():
        return None
    _active += 1
    return Hold()


def lendable(held: Hold | None) -> bool:
    """Can a run use this hold now (it is live, no other run has it, NVENC still works)?"""
    return held is not None and held.live and not held.busy and bool(_status and _status.encode)


def claim(encoder: str, held: Hold | None = None) -> bool:
    """Take a GPU slot (always succeeds for the CPU). With a live ``held``: the GPU runs on that hold, or not at all."""
    global _active
    if encoder == CPU:
        return True
    if held is not None and held.live:
        if not lendable(held):
            return False
        held.busy = True
        return True
    if not (_status and _status.encode) or _active >= max_sessions():
        return False
    _active += 1
    return True


def release(encoder: str, held: Hold | None = None) -> None:
    global _active
    if encoder == CPU:
        return
    if held is not None and held.busy:
        held.busy = False  # the hold's session stays counted until Hold.release
        return
    _active = max(0, _active - 1)


def succeeded(encoder: str) -> None:
    global _failures
    if encoder != CPU:
        _failures = 0
        if _status is not None:
            _status.memory_failures = 0  # day-13 review: the GPU had the memory for this one


def failed(encoder: str, stderr: str) -> bool:
    """Record a GPU encoder that exited before producing output. True: skip the other GPU encoders too.

    Only a failure whose output names the GPU (``GPU_NAMED``) counts towards switching it off; any other (the file's:
    damaged data, an audio track ffmpeg can't read) still moves this session to the next encoder, as before.

    Day 12 (PT-40): nor one where the GPU refused this stream's parameters (``_STREAM_REFUSED``: its size, a profile
    NVDEC lacks): the file's fault, which only the GPU's words name. An NVENC refusal still skips the other GPU
    encoders for this session (NVENC would refuse it again); an NVDEC one tries ``nvenc`` (CPU decoding) next.

    Day 13 (PT-42): nor one where the GPU ran out of memory (``_GPU_MEMORY``): load or the file's size, like the session
    limit. It skips the other GPU encoders only when NVENC itself failed; a decoder's tries ``nvenc`` next.

    Day-13 review (docs/STREAMING.md "Day 13: server", "Review fixes"): a GPU whose memory something else holds (every
    allocation fails) was then never switched off: each start paid a failing ``cuda`` run and a failing ``nvenc`` one
    (the session limit's "out of memory") before the CPU, ``encode`` stayed true and every ``low`` failed and was marked
    LOW_GPU_FAILED. Out-of-memory failures (``_GPU_MEMORY``, the session limit's included) now switch it off after
    MEMORY_FAILURE_LIMIT in a row, counted only with at most one session of ours on the GPU (not our own load) and reset
    by any GPU run that succeeds. PT-42's huge file can't: its start plays on ``nvenc`` (CPU decoding), which resets.

    Day 14 (PT-44, docs/SECURITY.md "Day 14: PT-43 to PT-46"): the crafted file's start could still count, one a start,
    when the member killed it before ``nvenc``'s first output (a DELETE, or the next start replacing it): ``cuda``'s
    out-of-memory had counted, and no success came. Five such starts in ~2 s switched NVENC off, a family film on NVENC
    or not. Now an out-of-memory counts only at the start's ``nvenc`` run, the last GPU encoder of every chain: it
    decodes and scales on the CPU, so NVDEC's memory plays no part, and only a card whose memory is held elsewhere
    fails it too. ``cuda``'s never counts, and tries ``nvenc`` next even when NVENC is named in it (its decoder's frame
    pool may be what took the memory); the session limit still skips the GPU. A crafted file's ``nvenc`` run plays
    (a success, now at its first output: ``Encoder._watch_output``), fails another way, or is killed: none counts."""
    global _failures
    if encoder == CPU:
        return True
    limit = bool(_SESSION_LIMIT.search(stderr))
    named = bool(GPU_NAMED.search(stderr))
    broken = bool(_GPU_BROKEN.search(stderr))
    # Day-12 review: a size/capability phrase only (an option code alone counts), and never beside a real GPU failure.
    refused = named and bool(_STREAM_REFUSED.search(stderr)) and not broken
    memory = named and bool(_GPU_MEMORY.search(stderr)) and not broken  # day 13 (PT-42)
    # Day-13 review: this run's own session is already given back here (a native VOD hold's still counts). Day 14
    # (PT-44): on the ``nvenc`` run only, so each start counts once at most, and only when every GPU encoder it ran
    # out of memory.
    others = _active
    held_elsewhere = (encoder == NVENC and (memory or (limit and bool(_GPU_MEMORY.search(stderr))))
                      and others <= 1)
    if held_elsewhere and _status is not None and _status.encode:
        _status.memory_failures += 1
    log.warning("gpu encoder failed before output; falling back",
                extra={"encoder": encoder, "session_limit": limit, "gpu_named": named, "stream_refused": refused,
                       "out_of_memory": memory, "memory_failures": _status.memory_failures if _status else 0,
                       "stderr": stderr[-300:]})
    if held_elsewhere and _status is not None and _status.encode and _status.memory_failures >= MEMORY_FAILURE_LIMIT:
        # Day 14: the reason says what was counted. It said "with the GPU otherwise idle" while one other session of
        # ours may run (the pentest's family film on NVENC).
        _switch_off(f"switched off after {MEMORY_FAILURE_LIMIT} out-of-memory GPU starts in a row (every GPU encoder "
                    f"of each start out of memory, {others} other GPU session(s) of ours running at the last): "
                    f"{stderr[-200:]}", other_sessions=others)
    if limit:
        return True
    if not named:
        return False
    if memory:
        # Day 14 (PT-44): NVENC named in ``nvenc``'s own run skips the GPU; in ``cuda``'s, ``nvenc`` is tried next.
        return encoder == NVENC and bool(_NVENC_NAMED.search(stderr))
    if refused:
        return bool(_ENCODER_FAILURE.search(stderr))
    _failures += 1
    if _failures >= FAILURE_LIMIT and _status is not None and _status.encode:
        _switch_off(f"switched off after {_failures} failed GPU starts: {stderr[-200:]}")
    return bool(_ENCODER_FAILURE.search(stderr))


def _clean_end() -> None:
    global _deaths
    _deaths = 0


def lost(encoder: str, stderr: str) -> bool:
    """A GPU run that died mid-film, after its first output (docs/GPU-ENCODING.md "Mid-film fallback"). Only a death
    whose output names the GPU (``GPU_NAMED``: a VA-API sync failure, an i915 hang, CUDA; not ``_SESSION_LIMIT``,
    which is load) returns True: the session's caller then resumes it on the CPU from where it stopped
    (``Encoder.gpu_lost``). Any other (a damaged file, a full disk) keeps the GPU for the restart. FAILURE_LIMIT named
    deaths in a row switch the GPU off (``_switch_off``). Its own count: every such run had a first output, which
    resets the start-failure one. A GPU run that ends cleanly, or that we stop after its output, resets it
    (``Encoder._supervise``)."""
    global _deaths
    named = bool(GPU_NAMED.search(stderr)) and not _SESSION_LIMIT.search(stderr)
    log.warning("gpu encoder died mid-film", extra={"encoder": encoder, "gpu_named": named, "stderr": stderr[-300:]})
    if encoder == CPU or not named:
        return False
    _deaths += 1
    if _deaths >= FAILURE_LIMIT and _status is not None and _status.encode:
        _switch_off(f"switched off after {_deaths} GPU runs in a row died mid-film: {stderr[-200:]}")
    return True


class Encoder:
    """One session's ffmpeg process, moving to the next encoder if one exits before writing output.

    Quacks like the ``asyncio.subprocess.Process`` the session code used (``returncode``, ``send_signal``,
    ``kill``, ``wait``): ``returncode`` stays None while a fallback may still start. It drains stderr itself so
    an error-spamming ffmpeg (a damaged file) can never block on a full pipe; ``stderr_tail`` keeps the end.
    """

    def __init__(self, encoders: list[str], build: Callable[[str], list[str]], produced: Callable[[], bool],
                 label: str = "", held: Hold | None = None) -> None:
        self._held = held  # a native VOD session's GPU session (``Hold``): its runs use it, never a claim of their own
        self._pending = list(encoders)
        self._build = build
        self._produced = produced
        self._label = label
        self._proc: asyncio.subprocess.Process | None = None
        self._supervisor: asyncio.Task[int] | None = None
        self._killed = False
        self._paused = False
        self.encoder = CPU
        self.returncode: int | None = None
        self.stderr_tail = ""
        # A GPU run died after its first output (not killed by us): the caller resumes the film on the CPU from where
        # this one stopped (``gpu.lost``). The encoder chain itself never restarts then: two encoders in one run.
        self.gpu_lost = False  # died mid-film and the output named the GPU (``lost``)
        self.died_mid_film = False  # any GPU run that stopped with an error after its output (not killed)

    async def start(self) -> Encoder:
        await self._spawn()
        self._supervisor = asyncio.create_task(self._supervise())
        return self

    async def _spawn(self) -> None:
        while self._pending:
            encoder = self._pending.pop(0)
            if not claim(encoder, self._held):
                continue
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    *self._build(encoder), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE)
            except BaseException:
                release(encoder, self._held)
                raise
            self.encoder = encoder
            if self._paused and not self._killed and self._proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.send_signal(signal.SIGSTOP)
            if encoder != CPU:
                log.info("gpu encode started", extra={"encoder": encoder, "path": self._label})
            return
        raise RuntimeError("no encoder could be started")  # unreachable: the chain always ends with the CPU

    async def _drain(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        tail = b""
        while chunk := await proc.stderr.read(65536):
            tail = (tail + chunk)[-STDERR_TAIL:]
            self.stderr_tail = tail.decode(errors="replace")

    async def _watch_output(self, proc: asyncio.subprocess.Process, encoder: str) -> None:
        """Day 14 (PT-44, docs/SECURITY.md "Day 14: PT-43 to PT-46"): a GPU run's first output is its success
        (``succeeded``), checked every OUTPUT_POLL while it runs. It was counted only at the run's exit, so a film
        playing on NVENC for an hour reset nothing, and a start killed after its output looked like no success."""
        while proc.returncode is None:
            await asyncio.sleep(OUTPUT_POLL)
            with contextlib.suppress(OSError):
                if proc.returncode is None and await asyncio.to_thread(self._produced):
                    succeeded(encoder)
                    return

    def _died_on_gpu(self) -> bool:
        """Does a GPU run that stopped with an error after its output count as a GPU death (``lost``)? A subclass
        says no for a stop it already handles (``transcode.Conversion``: the CUDA decoder's lost picture)."""
        return True

    def _stopped_by_us(self) -> bool:
        """Did this app end the run (``kill``: a seek, a stop, a quality change)? Never a GPU death; after output, a
        run that worked (desk review #1106 r1). A subclass adds its own stops (``transcode.Conversion.switch``)."""
        return self._killed

    async def _supervise(self) -> int:
        while True:
            proc, encoder = self._proc, self.encoder
            assert proc is not None
            self.stderr_tail = ""
            drain = asyncio.create_task(self._drain(proc))
            watch = asyncio.create_task(self._watch_output(proc, encoder)) if encoder != CPU else None
            try:
                code = await proc.wait()
                with contextlib.suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(drain, 2)
            finally:
                drain.cancel()
                if watch is not None:
                    watch.cancel()
                release(encoder, self._held)
            produced = await asyncio.to_thread(self._produced)
            if code == 0 or produced or self._killed or encoder == CPU or not self._pending:
                if code == 0 or produced:
                    succeeded(encoder)
                ours = self._stopped_by_us()
                if encoder in GPU_ENCODERS and (code == 0 or (produced and ours)):
                    _clean_end()  # most sessions end killed (a seek, a stop): an output then ours is a run that worked
                elif code != 0 and produced and not ours and encoder in GPU_ENCODERS and self._died_on_gpu():
                    self.died_mid_film = True
                    self.gpu_lost = lost(encoder, self.stderr_tail)
                self.returncode = code
                return code
            if failed(encoder, self.stderr_tail):
                self._pending = [e for e in self._pending if e not in GPU_ENCODERS]
            await self._spawn()
            if self._killed:
                self.kill()

    def send_signal(self, sig: int) -> bool:
        if sig == signal.SIGSTOP:
            self._paused = True
        elif sig == signal.SIGCONT:
            self._paused = False
        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.send_signal(sig)
                return True
            except ProcessLookupError:
                return False
        return False

    def kill(self) -> None:
        self._killed = True
        if self._proc is not None and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()

    async def wait(self) -> int:
        assert self._supervisor is not None
        return await asyncio.shield(self._supervisor)
