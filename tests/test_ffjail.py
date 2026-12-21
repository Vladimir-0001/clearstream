"""The ffmpeg/ffprobe jail (app/ffjail.py, docs/SECURITY.md "ffmpeg jail").

The unit tests run everywhere. The behaviour tests run the real ffmpeg through the jail and need Landlock (Linux
5.13+, not blocked by the container's seccomp profile) and ffmpeg; they skip otherwise.
"""

from __future__ import annotations

import os
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import ffjail

ROOT = Path(__file__).resolve().parents[1]
JAIL = ROOT / "app" / "ffjail.py"


def test_gate_ports_takes_only_the_loopback_gate_urls_port() -> None:
    argv = ["ffmpeg", "-i", "http://127.0.0.1:41234/abc/file.mkv", "-i", "http://127.0.0.1:8000",
            "http://localhost:9000/", "http://127.0.0.1:99999/", "http://127.0.0.1:x/", "https://127.0.0.1:443/",
            "/media/http://127.0.0.1:7000/"]
    assert ffjail.gate_ports(argv) == {41234, 8000}


def test_caretaker_output_is_only_an_existing_caretaker_temp_file(tmp_path: Path) -> None:
    temp = tmp_path / ".clearstream.caretaker.abc.mkv"
    temp.write_bytes(b"")
    assert ffjail.caretaker_output(["ffmpeg", "-i", "x", str(temp)]) == str(temp)
    assert ffjail.caretaker_output(["ffmpeg", str(temp), "-f", "null", "-"]) is None  # not the output
    assert ffjail.caretaker_output(["ffmpeg", str(tmp_path / ".clearstream.caretaker.gone.mkv")]) is None
    link = tmp_path / ".clearstream.caretaker.link.mkv"
    link.symlink_to(tmp_path / "elsewhere")
    assert ffjail.caretaker_output(["ffmpeg", str(link)]) is None
    other = tmp_path / "film.mkv"
    other.write_bytes(b"")
    assert ffjail.caretaker_output(["ffmpeg", str(other)]) is None
    assert ffjail.caretaker_output([]) is None


def test_scrubbed_env_keeps_what_ffmpeg_and_drivers_read() -> None:
    env = {"PATH": "/usr/bin", "LANG": "C.UTF-8", "LC_ALL": "C", "NVIDIA_VISIBLE_DEVICES": "all",
           "CUDA_CACHE_PATH": "/data/cuda-cache", "LIBVA_DRIVER_NAME": "iHD", "CLEARSTREAM_QBIT_PASSWORD": "x",
           "CLEARSTREAM_SECRET_KEY": "x", "HOME": "/nonexistent", "PYTHONPATH": "/srv", "LD_PRELOAD": "/x.so"}
    assert ffjail.scrubbed_env(env) == {
        "PATH": "/usr/bin", "LANG": "C.UTF-8", "LC_ALL": "C", "NVIDIA_VISIBLE_DEVICES": "all",
        "CUDA_CACHE_PATH": "/data/cuda-cache", "LIBVA_DRIVER_NAME": "iHD", "HOME": "/tmp"}


def test_export_policy_reads_media_and_writes_only_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CUDA_CACHE_PATH", raising=False)
    monkeypatch.delenv(ffjail.READ_ENV, raising=False)
    monkeypatch.delenv(ffjail.WRITE_ENV, raising=False)
    settings = SimpleNamespace(data_dir=Path("/data"), cache_dir=None, art_cache_dir=None,
                               hls_cache_dir=Path("/data/cache/hls"), trickplay_dir=Path("/data/cache/trickplay"),
                               media_roots=[Path("/downloads"), Path("/media/films")], demo_seed_dir=None)
    ffjail.export_policy(settings)
    assert os.environ[ffjail.READ_ENV].split(os.pathsep) == ["/downloads", "/media/films"]
    write = os.environ[ffjail.WRITE_ENV].split(os.pathsep)
    assert write == ["/data/cache", "/data/cache/hls", "/data/cache/art", "/data/cache/trickplay", "/data/previews",
                     "/data/subtitles", "/data/cuda-cache"]
    for path in write:  # never the database, secrets, engine state or /config
        assert path.startswith(("/data/cache", "/data/previews", "/data/subtitles", "/data/cuda-cache")), path


def test_export_policy_from_real_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.config import Settings

    monkeypatch.delenv("CUDA_CACHE_PATH", raising=False)
    monkeypatch.delenv(ffjail.READ_ENV, raising=False)
    monkeypatch.delenv(ffjail.WRITE_ENV, raising=False)
    ffjail.export_policy(Settings(data_dir=tmp_path / "data", downloads_dir=tmp_path / "dl",
                                  config_dir=tmp_path / "config"))
    write = os.environ[ffjail.WRITE_ENV].split(os.pathsep)
    data = str(tmp_path / "data")
    assert str(tmp_path / "dl") in os.environ[ffjail.READ_ENV].split(os.pathsep)
    assert all(p.startswith(data + os.sep) for p in write)
    assert not any(p.startswith((data + "/secrets", data + "/clearstream.sqlite3", str(tmp_path / "config")))
                   for p in write)


@pytest.mark.parametrize("machine", sorted(ffjail.ARCH))
def test_seccomp_program_jumps_stay_inside_the_program(machine: str) -> None:
    prog = ffjail.seccomp_program(machine)
    assert len(prog) % 8 == 0
    count = len(prog) // 8
    for i in range(count):
        code, jt, jf, _k = struct.unpack("=HBBI", prog[8 * i:8 * i + 8])
        if code & 7 == 5:  # BPF_JMP: both branches land on a later instruction
            assert i + 1 + jt < count and i + 1 + jf < count
    last = struct.unpack("=HBBI", prog[-8:])
    assert last[0] == ffjail.RET_K and last[3] == ffjail.RET_ALLOW


def test_jail_is_installed_ahead_of_the_real_ffmpeg() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "ENV PATH=/usr/local/lib/clearstream/ffjail:/opt/venv/bin:$PATH" in dockerfile
    for tool in ("ffmpeg", "ffprobe"):
        assert f"ln -s /srv/app/ffjail.py /usr/local/lib/clearstream/ffjail/{tool}" in dockerfile
    assert JAIL.read_text().startswith("#!/usr/local/bin/python3 -IS\n")
    assert JAIL.stat().st_mode & stat.S_IXOTH, "the shim is exec'd directly: keep app/ffjail.py executable"


def test_jail_imports_only_cheap_modules() -> None:
    """It runs before every ffmpeg start: no re/platform/pathlib (60 ms of imports through enum)."""
    code = f"import sys; sys.path.insert(0, {str(ROOT)!r}); import app.ffjail; print(' '.join(sorted(sys.modules)))"
    loaded = set(subprocess.run([sys.executable, "-IS", "-c", code], capture_output=True, text=True,  # noqa: S603
                                check=True).stdout.split())
    assert not loaded & {"re", "platform", "pathlib", "enum", "subprocess", "logging"}


# Behaviour: the real ffmpeg through the jail.

FFMPEG = shutil.which("ffmpeg", path="/usr/bin")
needs_jail = pytest.mark.skipif(not (sys.platform == "linux" and FFMPEG and ffjail.abi() >= 4),
                                reason="needs Linux Landlock ABI 4+ and /usr/bin/ffmpeg")


@pytest.fixture
def box() -> SimpleNamespace:
    # Not under /tmp: the jail lets ffmpeg write the container's /tmp, so a secret there would be in reach.
    base = Path(tempfile.mkdtemp(prefix=".ffjail-test-", dir=ROOT / "tests"))
    try:
        (base / "bin").mkdir()
        for tool in ("ffmpeg", "ffprobe"):
            (base / "bin" / tool).symlink_to(JAIL)
        for d in ("media", "cache", "secrets"):
            (base / d).mkdir()
        (base / "secrets" / "vpn").write_text("dummy, not a key\n")
        yield SimpleNamespace(base=base, ffmpeg=str(base / "bin" / "ffmpeg"))
    finally:
        shutil.rmtree(base)


def _jailed(box: SimpleNamespace, *args: str, **env: str) -> subprocess.CompletedProcess[bytes]:
    full = {"PATH": "/usr/bin:/bin", ffjail.READ_ENV: str(box.base / "media"), ffjail.WRITE_ENV: str(box.base / "cache"),
            **env}
    return subprocess.run([sys.executable, "-IS", box.ffmpeg, "-nostdin", "-hide_banner", "-v", "error", *args],  # noqa: S603
                          capture_output=True, env=full, timeout=60, check=False)


@needs_jail
def test_jailed_ffmpeg_encodes_into_the_cache(box: SimpleNamespace) -> None:
    out = box.base / "cache" / "seg.ts"
    done = _jailed(box, "-f", "lavfi", "-i", "testsrc2=s=64x64:d=0.2", "-f", "mpegts", str(out))
    assert done.returncode == 0, done.stderr
    assert out.stat().st_size > 0


@needs_jail
@pytest.mark.skipif(not os.path.exists("/dev/nvidiactl"), reason="needs an NVIDIA GPU")
def test_jailed_ffmpeg_encodes_with_nvenc(box: SimpleNamespace) -> None:
    """cuInit names its threads through /proc/self/task/TID/comm; without that write it fails (OS call failed)."""
    out = box.base / "cache" / "nv.ts"
    done = _jailed(box, "-f", "lavfi", "-i", "testsrc2=s=320x240:d=0.2", "-c:v", "h264_nvenc", "-f", "mpegts", str(out))
    assert done.returncode == 0, done.stderr
    assert out.stat().st_size > 0


@needs_jail
def test_jailed_ffmpeg_cannot_read_secrets_or_write_outside(box: SimpleNamespace) -> None:
    read = _jailed(box, "-f", "data", "-i", str(box.base / "secrets" / "vpn"), "-map", "0", "-c", "copy",
                   "-f", "data", "-")
    assert read.returncode != 0 and b"dummy" not in read.stdout
    write = _jailed(box, "-f", "lavfi", "-i", "testsrc2=s=64x64:d=0.2", "-f", "mpegts",
                    str(box.base / "media" / "planted.ts"))
    assert write.returncode != 0 and not (box.base / "media" / "planted.ts").exists()
    parent = _jailed(box, "-f", "data", "-i", f"/proc/{os.getpid()}/environ", "-map", "0", "-c", "copy",
                     "-f", "data", "-")
    assert parent.returncode != 0 and not parent.stdout


@needs_jail
def test_jailed_ffmpeg_gets_no_app_environment(box: SimpleNamespace) -> None:
    done = _jailed(box, "-f", "data", "-i", "/proc/self/environ", "-map", "0", "-c", "copy", "-f", "data", "-",
                   CLEARSTREAM_QBIT_PASSWORD="dummy-not-a-password")
    assert done.returncode == 0, done.stderr
    assert b"PATH=" in done.stdout and b"dummy-not-a-password" not in done.stdout


@needs_jail
def test_jailed_ffmpeg_reaches_only_the_gate_port(box: SimpleNamespace) -> None:
    with socket.socket() as other, socket.socket() as gate:
        for s in (other, gate):
            s.bind(("127.0.0.1", 0))
            s.listen(4)
        other_port, gate_port = other.getsockname()[1], gate.getsockname()[1]
        other.settimeout(0.5)
        gate.settimeout(5)
        # The gate URL in the arguments (any argument: here the user agent) opens its port and no other.
        denied = _jailed(box, "-user_agent", f"http://127.0.0.1:{gate_port}/", "-rw_timeout", "1000000",
                         "-i", f"http://localhost:{other_port}/x.mkv", "-f", "null", "-")
        assert denied.returncode != 0
        with pytest.raises(TimeoutError):
            other.accept()
        _jailed(box, "-rw_timeout", "1000000", "-i", f"http://127.0.0.1:{gate_port}/x.mkv", "-f", "null", "-")
        conn, _ = gate.accept()
        conn.close()


@needs_jail
def test_jailed_ffmpeg_has_no_udp(box: SimpleNamespace) -> None:
    done = _jailed(box, "-f", "lavfi", "-i", "testsrc2=s=64x64:d=0.2", "-f", "mpegts", "udp://127.0.0.1:9")
    assert done.returncode != 0


@needs_jail
def test_jail_switch_off_runs_ffmpeg_unconfined(box: SimpleNamespace) -> None:
    done = _jailed(box, "-f", "data", "-i", str(box.base / "secrets" / "vpn"), "-map", "0", "-c", "copy",
                   "-f", "data", "-", CLEARSTREAM_FFMPEG_JAIL="0")
    assert done.returncode == 0 and b"dummy" in done.stdout


def _installed(box: SimpleNamespace) -> Path:
    """The jail as the image installs it, first on PATH as ``ffmpeg``/``ffprobe`` (with this interpreter, as the
    image's /usr/local/bin/python3 may not exist here), so the app's own call sites run through it."""
    shims = box.base / "shims"
    shims.mkdir()
    body = JAIL.read_text().split("\n", 1)[1]
    for tool in ("ffmpeg", "ffprobe"):
        (shims / tool).write_text(f"#!{sys.executable} -IS\n{body}")
        (shims / tool).chmod(0o755)
    return shims


@needs_jail
def test_jailed_previews_render_a_thumbnail_and_a_clip(box: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """#675 desk A/B (2026-12-16): every /preview answered 422 through the jail, as previews.render writes into
    <data_dir>/previews, which the policy left out. The real render, through the jail, on a synthetic film."""
    import asyncio

    from app import previews
    from app.config import Settings

    film = box.base / "media" / "Synthetic Film (2024).mkv"
    made = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=8",  # noqa: S603
                           "-f", "lavfi", "-i", "sine=d=8", "-c:v", "mpeg4", "-q:v", "5", "-c:a", "aac", str(film)],
                          capture_output=True, check=False)
    assert made.returncode == 0, made.stderr
    for var in (ffjail.READ_ENV, ffjail.WRITE_ENV, ffjail.SWITCH_ENV, "CUDA_CACHE_PATH"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PATH", f"{_installed(box)}:/usr/bin:/bin")
    settings = Settings(data_dir=box.base / "data", downloads_dir=box.base / "media", config_dir=box.base / "config")
    ffjail.export_policy(settings)
    assert shutil.which("ffmpeg") == str(box.base / "shims" / "ffmpeg")
    directory = settings.data_dir / "previews"
    directory.mkdir(parents=True)

    thumb = asyncio.run(previews.render(film, "video/x-matroska", directory))
    assert thumb.parent == directory and thumb.read_bytes()[:3] == b"\xff\xd8\xff"  # a JPEG
    clip = asyncio.run(previews.render(film, "video/x-matroska", directory, clip=True))
    shown = subprocess.run([shutil.which("ffprobe", path="/usr/bin") or "ffprobe", "-v", "error",  # noqa: S603
                            "-show_entries", "stream=codec_type,codec_name,width:format=duration", "-of", "json",
                            str(clip)], capture_output=True, text=True, check=True).stdout
    import json

    info = json.loads(shown)
    assert [(s["codec_type"], s["codec_name"], s["width"]) for s in info["streams"]] == [("video", "h264", 480)]
    assert 3.0 <= float(info["format"]["duration"]) <= 6.5

    # The control: the same render with <data_dir>/previews left out of the policy is refused by the jail.
    kept = os.environ[ffjail.WRITE_ENV].split(os.pathsep)
    monkeypatch.setenv(ffjail.WRITE_ENV, os.pathsep.join(p for p in kept if p != str(directory)))
    for done in (thumb, clip):
        done.unlink()
    with pytest.raises(previews.PreviewUnavailable):
        asyncio.run(previews.render(film, "video/x-matroska", directory))
