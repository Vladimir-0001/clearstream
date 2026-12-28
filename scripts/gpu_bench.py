"""GPU (NVENC) vs CPU (libx264) conversion benchmark on real library files.

For each file and encoder it runs the conversion the app would start, built by the app's own code
(``transcode.hls_args`` with the options ``app.vod`` adds for the full-timeline iPhone/greedy-cache
stream, or the 2-second legacy HLS profile with ``--profile hls``), for ``--seconds`` of film from
``--start``, and reports:

* time to the first complete fragment (what a viewer waits for after pressing Play or seeking);
* realtime speed (seconds of film converted per second);
* CPU seconds and average cores used by ffmpeg (what competes with downloads and indexing);
* output bitrate and size, and whether every fragment duration equals the CPU run's (keyframe grid);
* with ``--ssim``, SSIM and PSNR of the output against the source scaled the same way.

Day 15 (docs/SANDBOX.md "Day 15", 1): the GPU gate. The bench shares production's one NVENC GPU, so a run with a GPU
encoder (``nvenc``, ``cuda``) goes through the kit's gate (``scripts/sandbox/gpugate.py``), as ``sandbox.sh up --gpu``
does. Run it from the host with the image to bench:

    python3 scripts/gpu_bench.py --image clearstream-nas:IMAGE --ssim /downloads/film.mkv ...

The host side checks production first (refused with exit 3 while it streams, 4 when it can't be read), then runs this
script in a container of IMAGE with the GPU, the checkout read-only at /src and each film read-only, labelled as a
sandbox (``clearstream.sandbox=gpubench-PID``), with ``gpugate.py watch`` beside it: at the first family stream the
watcher stops the container and the bench ends with exit 3 and the reason. Inside, the bench runs only with the host's
fresh pass (``--gate-pass``, at most PASS_FRESH s old). A GPU bench run any other way is refused (exit 4) with the
command to use; ``--encoders cpu`` needs no gate (it then skips GPU detection too). ``SBX_GATE_LOG_FILE`` and
``SBX_DRY_RUN=1`` are gpugate's test hooks (the dry run prints the docker command instead of running it).

It only reads the media files and writes under a scratch directory (``--out``), which it removes.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# The app's modules load after the gate (``load_app``): the host side needs none of them, and a refused run starts
# nothing at all.
gpu: Any = None
transcode: Any = None
vod: Any = None

KIT = Path(__file__).resolve().parent / "sandbox"
GPU_ENCODERS = ("nvenc", "cuda")
PASS_FRESH = 120.0  # s: how old the host's gate pass may be when the bench starts inside the container
GATE_MOUNT = "/gpu-gate"  # where the container sees the pass (read-only)
DEVICES = ("/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools", "/dev/nvidia-modeset")
NVIDIA_LIBS = Path.home() / ".config" / "clearstream" / "nvidia-libs"  # deployment/gpu/install-nvidia-libs.sh
STREAMING, UNREADABLE = 3, 4  # gpugate's exit codes


def load_app() -> None:
    global gpu, transcode, vod
    from app import gpu as g
    from app import transcode as t
    from app import vod as v

    gpu, transcode, vod = g, t, v


def gate_module() -> Any:
    """The kit's gate (scripts/sandbox/gpugate.py), loaded by path: no sys.path change, no copy."""
    spec = importlib.util.spec_from_file_location("gpugate", KIT / "gpugate.py")
    if spec is None or spec.loader is None:
        raise SystemExit(f"gpu_bench: the GPU gate is missing ({KIT / 'gpugate.py'})")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def say(msg: str) -> None:
    print(f"gpu_bench: {msg}", file=sys.stderr, flush=True)


def uses_gpu(encoders: str) -> bool:
    return any(e.strip() in GPU_ENCODERS for e in encoders.split(","))


def pass_ok(path: Path, now: float | None = None) -> tuple[bool, str]:
    """The host's gate pass (``--gate-pass``): (fresh and quiet, why not)."""
    now = time.time() if now is None else now
    try:
        got = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        return False, f"the gate pass can't be read ({type(exc).__name__})"
    if not isinstance(got, dict) or got.get("code") != 0 or not isinstance(got.get("at"), int | float):
        return False, "the gate pass isn't a quiet check"
    age = now - got["at"]
    if not -5 <= age <= PASS_FRESH:
        return False, f"the gate pass is {age:.0f} s old (at most {PASS_FRESH:.0f} s)"
    return True, ""


def host_command(argv: list[str], image: str) -> str:
    """The command to run instead (``--gate-pass`` left out: the host writes its own)."""
    kept = [a for i, a in enumerate(argv) if a != "--gate-pass" and (i == 0 or argv[i - 1] != "--gate-pass")]
    return " ".join(["python3 scripts/gpu_bench.py", "--image", image, *kept])


def container_argv(args: argparse.Namespace, image: str, name: str, gate_dir: Path,
                   files: list[Path]) -> tuple[list[str], list[str]]:
    """``docker run -d`` for the bench's container, and the films' paths inside it. The films are bound read-only one
    by one (never their folders), the checkout read-only at /src."""
    repo = KIT.parent.parent
    mounts = ["--mount", f"type=bind,source={repo},target=/src,readonly",
              "--mount", f"type=bind,source={gate_dir},target={GATE_MOUNT},readonly"]
    inside = []
    for i, f in enumerate(files):
        target = f"/bench/{i}/film{f.suffix.lower()}" if re.fullmatch(r"\.[A-Za-z0-9]{1,5}", f.suffix) else \
            f"/bench/{i}/film"
        mounts += ["--mount", f"type=bind,source={f},target={target},readonly"]
        inside.append(target)
    devices = [a for d in DEVICES if Path(d).exists() for a in ("--device", d)]
    if NVIDIA_LIBS.is_dir():
        mounts += ["--mount", f"type=bind,source={NVIDIA_LIBS},target=/usr/local/nvidia/lib,readonly"]
    inner = ["--start", str(args.start), "--seconds", str(args.seconds), "--encoders", args.encoders,
             "--profile", args.profile, "--gate-pass", f"{GATE_MOUNT}/pass.json", *(["--ssim"] if args.ssim else [])]
    cmd = [*gate_module().docker(), "run", "-d", "--name", name, "--label", f"clearstream.sandbox={name}",
           *devices, *mounts, "-w", "/src", "-e", "PYTHONPATH=/src", "-e", "LD_LIBRARY_PATH=/usr/local/nvidia/lib",
           "--cpus", "4", "--memory", "4g", "--entrypoint", "python", image, "scripts/gpu_bench.py", *inner, *inside]
    return cmd, inside


def finish_watcher(watcher: subprocess.Popen, state: Path) -> dict:
    """Join a stop already in flight at container exit. Never wait out an idle poll."""
    def snapshot() -> dict:
        try:
            return json.loads(state.read_text())
        except (OSError, ValueError):
            return {}

    before = snapshot()
    if not before.get("stopping"):
        watcher.terminate()
    try:
        watcher.wait(timeout=10)
    except subprocess.TimeoutExpired:
        # The watcher owns a new session. Bound its docker child as well.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(watcher.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            watcher.wait(timeout=1)
    return snapshot() if before.get("stopping") else before


def on_host(args: argparse.Namespace) -> int:
    """``--image``: the gate, then the bench in a container the gate's watcher can stop (see the module's note)."""
    gate = gate_module()
    files = [f.resolve() for f in args.files]
    missing = [str(f) for f in files if not f.is_file()]
    if missing:
        raise SystemExit(f"gpu_bench: no such file: {', '.join(missing)}")
    code, _, msg = gate.check()
    say(msg)
    if code:
        say("refusing the GPU bench")
        return code
    gated = time.time()
    name = f"gpubench-{os.getpid()}"
    with tempfile.TemporaryDirectory(prefix="gpu-bench-gate-") as tmp:
        gate_dir = Path(tmp)
        os.chmod(gate_dir, 0o755)  # the container's user reads the pass  # noqa: S103
        (gate_dir / "pass.json").write_text(json.dumps({"code": 0, "at": gated, "by": "gpu_bench.py --image"}) + "\n")
        os.chmod(gate_dir / "pass.json", 0o644)
        cmd, _ = container_argv(args, args.image, name, gate_dir, files)
        if os.environ.get("SBX_DRY_RUN") == "1":
            print(" ".join(cmd))
            print(f"(dry run: would start gpugate.py watch --sandbox {name} --stop {name} --since {gated:.3f})")
            return 0
        docker = gate.docker()
        r = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603 - built argv
        if r.returncode:
            say(f"docker run failed: {r.stderr.strip()[-300:]}")
            return 1
        state = gate_dir / "watch.json"
        every = args.gate_every or gate.EVERY
        watcher = subprocess.Popen([sys.executable, str(KIT / "gpugate.py"), "watch", "--sandbox", name,  # noqa: S603
                                    "--stop", name, "--state", str(state), "--since", f"{gated:.3f}",
                                    "--every", f"{every:g}"],
                                   stdout=sys.stderr, stderr=sys.stderr, start_new_session=True)
        say(f"GPU gate: watching production every {every:g} s while {name} runs")
        try:
            subprocess.run([*docker, "logs", "-f", name], check=False)  # noqa: S603 - the bench's own output
            waited = subprocess.run([*docker, "wait", name], capture_output=True, text=True, check=False)  # noqa: S603
            rc = int(waited.stdout.strip() or 1) if waited.stdout.strip().lstrip("-").isdigit() else 1
        finally:
            try:
                stopped = finish_watcher(watcher, state)
            finally:
                subprocess.run([*docker, "rm", "-f", name], capture_output=True, check=False)  # noqa: S603
        if stopped.get("stopped"):
            say(stopped.get("message", "GPU GATE: the watcher stopped the bench"))
            return STREAMING
        return rc


def build(path: Path, info: dict[str, Any], encoder: str, start: float, seconds: float, out: Path,
          profile: str) -> list[str]:
    if profile == "vod":  # as app.vod._start_run builds an encoded run
        args = transcode.hls_args(path, info, start, 0, out, encoder=encoder, keyframes=vod.SEGMENT_SECONDS,
                                  mobile=True)
        args[args.index("-f"):args.index("-f")] = ["-hls_ts_options", "use_editlist=0"]
        args[args.index("-hls_time") + 1] = str(vod.SEGMENT_SECONDS)
    else:
        args = transcode.hls_args(path, info, start, 0, out, encoder=encoder)
    args[args.index("-i"):args.index("-i")] = ["-t", f"{seconds:.3f}"]
    return args


def quality(path: Path, out: Path, start: float, seconds: float) -> dict[str, float | None]:
    size = subprocess.run(  # noqa: S603 - fixed argv
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",  # noqa: S607
         "-of", "csv=p=0", str(out / "init.mp4")], capture_output=True, text=True, check=True)
    width, height = size.stdout.strip().split(",")[:2]
    ref = f"scale={width}:{height}:flags=bicubic,format=yuv420p"
    report = subprocess.run(  # noqa: S603 - fixed argv
        # Day 15: these arguments used to sit inside the noqa comment, so --ssim ran without the bench's output as
        # its first input and printed no SSIM or PSNR.
        ["ffmpeg", "-hide_banner", "-nostdin", "-i", str(out / "index.m3u8"),  # noqa: S607
         "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(path), "-lavfi",
         f"[1:v]{ref},split[r1][r2];[0:v]format=yuv420p,split[d1][d2];[d1][r1]ssim;[d2][r2]psnr", "-f", "null", "-"],
        capture_output=True, text=True, check=False).stderr
    ssim = re.search(r"SSIM .*All:([\d.]+)", report)
    psnr = re.search(r"PSNR .*average:([\d.]+)", report)
    return {"ssim": float(ssim[1]) if ssim else None, "psnr": float(psnr[1]) if psnr else None}


def run(path: Path, encoder: str, args: argparse.Namespace, scratch: Path) -> dict[str, Any]:
    raw = transcode._run_ffprobe(path)
    info = transcode.plan(raw, "video/x-matroska") | {"copy_video": False}  # always measure an encode
    out = scratch / f"{path.stem[:40]}-{encoder}"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    argv = build(path, info, encoder, args.start, args.seconds, out, args.profile)
    load = os.getloadavg()[0]
    before = os.times()
    began = time.monotonic()
    proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)  # noqa: S603 - built argv
    first = None
    while proc.poll() is None:
        if first is None and (out / "seg00000.m4s").exists():
            first = time.monotonic() - began
        time.sleep(0.02)
    wall = time.monotonic() - began
    after = os.times()
    error = proc.stderr.read().decode(errors="replace").strip()[-300:] if proc.stderr else ""
    segments = sorted(out.glob("seg*.m4s"))
    playlist = (out / "index.m3u8").read_text() if (out / "index.m3u8").exists() else ""
    cpu = (after.children_user - before.children_user) + (after.children_system - before.children_system)
    result: dict[str, Any] = {
        "file": path.name, "encoder": encoder, "profile": args.profile, "ok": proc.returncode == 0,
        "source": f"{(info['video'] or {}).get('codec')} {(info['video'] or {}).get('width')}x"
                  f"{(info['video'] or {}).get('height')} {(info['video'] or {}).get('pix_fmt')}",
        "first_fragment_s": round(first if first is not None else wall, 2), "wall_s": round(wall, 2),
        "speed_x": round(args.seconds / wall, 2), "cpu_s": round(cpu, 1), "cores": round(cpu / wall, 2),
        "kbps": round(sum(f.stat().st_size for f in segments) * 8 / args.seconds / 1000),
        "durations": re.findall(r"#EXTINF:([\d.]+)", playlist), "load1": round(load, 1),
    }
    if error and proc.returncode:
        result["error"] = error
    if args.ssim and result["ok"]:
        result |= quality(path, out, args.start, args.seconds)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--start", type=float, default=600.0)
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--encoders", default="cpu,nvenc,cuda")
    parser.add_argument("--profile", choices=["vod", "hls"], default="vod")
    parser.add_argument("--ssim", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--image", help="day 15: run the bench in a container of IMAGE, behind the GPU gate (host)")
    parser.add_argument("--gate-pass", type=Path, help=argparse.SUPPRESS)  # the host's pass, inside the container
    parser.add_argument("--gate-every", type=float, default=None, help=argparse.SUPPRESS)  # tests: the watcher's look
    args = parser.parse_args(argv)
    if args.image:
        return on_host(args)
    if uses_gpu(args.encoders):
        # Day 15: a GPU bench runs only behind the gate (the host's fresh pass, its watcher beside the container).
        ok, why = pass_ok(args.gate_pass) if args.gate_pass else (False, "")
        if not ok:
            say(f"GPU GATE: {why + '. ' if why else ''}A GPU bench shares production's NVENC, so it runs behind the "
                f"kit's GPU gate, from the host: {host_command(sys.argv[1:] if argv is None else argv, 'IMAGE')} "
                "(--encoders cpu needs no gate)")
            return UNREADABLE
    load_app()
    began = time.monotonic()
    if uses_gpu(args.encoders):
        found = gpu.detect()  # it runs NVENC: only behind the gate
        print(json.dumps({"detect": found.reason, "encode": found.encode, "decode": found.decode,
                          "detect_s": round(time.monotonic() - began, 2)}), flush=True)
    else:
        print(json.dumps({"detect": "skipped (--encoders cpu: no GPU)"}), flush=True)
    scratch = args.out or Path(tempfile.mkdtemp(prefix="gpu-bench-"))
    rows = []
    try:
        for path in args.files:
            baseline = None
            for encoder in args.encoders.split(","):
                row = run(path, encoder, args, scratch)
                baseline = baseline if baseline is not None else row["durations"]
                row["same_grid"] = row["durations"] == baseline
                row["fragments"] = len(row.pop("durations"))
                rows.append(row)
                print(json.dumps(row), flush=True)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print("\n| File | Source | Encoder | First fragment | Speed | CPU cores | kbit/s | SSIM | Same grid |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in rows:
        print(f"| {r['file'][:32]} | {r['source']} | {r['encoder']} | {r['first_fragment_s']} s | {r['speed_x']}x | "
              f"{r['cores']} | {r['kbps']} | {r.get('ssim') or '-'} | {r['same_grid']} |")
    return 0 if all(r["ok"] and r["same_grid"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
