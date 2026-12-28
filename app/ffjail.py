#!/usr/local/bin/python3 -IS
"""The ffmpeg/ffprobe jail (docs/SECURITY.md "ffmpeg jail", security team 2026-12-15).

Every media file the app touches is parsed by ffmpeg or ffprobe, and a crafted file that hits a decoder bug runs
code as the app's user. This file is installed as ``ffmpeg`` and ``ffprobe`` ahead of the real ones on the image's
PATH (the Dockerfile's ``/usr/local/lib/clearstream/ffjail``), so every call site, which finds them with
``shutil.which``, runs them through it. Before it ``exec``s the real binary it

* drops the app's environment down to what ffmpeg and the GPU drivers read (the app's ``.env`` holds keys);
* restricts files with Landlock: read-only system folders and media, writable output folders, and nothing of
  ``/config``, the database or ``/data/secrets``. Landlock's ptrace rule also keeps it out of the app's
  ``/proc/PID/environ`` and memory, and its scopes stop signals and abstract sockets out of the jail;
* allows no TCP connect or bind but the loopback partial-file gate's port named in its own arguments;
* allows, through seccomp, only Unix sockets and TCP sockets (no UDP, raw or packet sockets) and no io_uring.

The policy comes from the app (``export_policy``: ``CLEARSTREAM_FFJAIL_READ``/``_WRITE``, set once from Settings);
``CLEARSTREAM_FFMPEG_JAIL=0`` turns the jail off. A kernel without Landlock runs ffmpeg with the environment and
seccomp parts only; ``status()`` tells the app's log which. It runs as ``python3 -IS`` on every ffmpeg start, so it
imports only ``ctypes``, ``os``, ``struct`` and ``sys`` (about 12 ms; ``re`` and ``platform`` cost 60 ms more).
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys

REAL = {"ffmpeg": "/usr/bin/ffmpeg", "ffprobe": "/usr/bin/ffprobe"}
READ_ENV, WRITE_ENV, SWITCH_ENV = "CLEARSTREAM_FFJAIL_READ", "CLEARSTREAM_FFJAIL_WRITE", "CLEARSTREAM_FFMPEG_JAIL"
SYSTEM_WRITE = ("/tmp", "/dev/shm")  # noqa: S108 - the container's own tmpfs; CUDA's shared memory
# Read-only for every run: the binary, its libraries, fonts and drivers. /etc holds no app secret in the image.
SYSTEM_READ = ("/usr", "/lib", "/lib64", "/bin", "/etc", "/proc", "/sys", "/opt/nvidia")
# What ffmpeg, its libraries and the NVIDIA/VA-API drivers read from the environment; everything else is dropped.
KEEP_ENV = ("PATH", "LANG", "LANGUAGE", "TZ", "LD_LIBRARY_PATH", "CUDA_CACHE_PATH", "CUDA_VISIBLE_DEVICES",
            "FONTCONFIG_FILE", "FONTCONFIG_PATH")
KEEP_PREFIXES = ("LC_", "NVIDIA_", "LIBVA_", "VDPAU_")
CARETAKER_TEMP = ".clearstream.caretaker."  # caretaker._new_remux_temp: the one file ffmpeg writes beside media
GATE = "http://127.0.0.1:"  # transcode.input_protocols: the partial-file gate's loopback URL
# The /dev nodes every run may open (read/write, no ioctl). GPU nodes are given only to a run that asks for the GPU in
# its own arguments (``gpu_devices``): a crafted file parsed by ffprobe or a CPU ffmpeg never reaches a GPU driver.
DEV_PLAIN = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom")
RENDER = "/dev/dri/renderD"  # a VA-API render node, named by the run: ``-init_hw_device vaapi=va:/dev/dri/renderD129``
NVIDIA_CODECS = ("_nvenc", "_cuvid")
NVIDIA_HWACCELS = ("cuda", "cuvid", "nvdec")

# Landlock (linux/landlock.h)
FS_EXECUTE, FS_WRITE_FILE, FS_READ_FILE, FS_READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
FS_TRUNCATE, FS_IOCTL_DEV = 1 << 14, 1 << 15
FS_BY_ABI = {1: (1 << 13) - 1, 2: (1 << 14) - 1, 3: (1 << 15) - 1, 4: (1 << 15) - 1, 5: (1 << 16) - 1}
READ = FS_EXECUTE | FS_READ_FILE | FS_READ_DIR
FILE_ONLY = FS_EXECUTE | FS_WRITE_FILE | FS_READ_FILE | FS_TRUNCATE | FS_IOCTL_DEV  # rights a file rule may hold
NET_BIND_TCP, NET_CONNECT_TCP = 1, 2
SCOPE_ABSTRACT_UNIX, SCOPE_SIGNAL = 1, 2
RULE_PATH_BENEATH, RULE_NET_PORT = 1, 2
CREATE_RULESET_VERSION = 1
SYS = {"x86_64": (444, 445, 446), "aarch64": (444, 445, 446)}

# seccomp (linux/seccomp.h, linux/filter.h, linux/audit.h)
ARCH = {"x86_64": (0xC000003E, 41, 425), "aarch64": (0xC00000B7, 198, 425)}  # audit arch, socket, io_uring_setup
LD_W_ABS, JEQ_K, JGE_K, AND_K, RET_K = 0x20, 0x15, 0x35, 0x54, 0x06
RET_ALLOW, RET_KILL, RET_ERRNO = 0x7FFF0000, 0x80000000, 0x00050000
EPERM, EAFNOSUPPORT, ESOCKTNOSUPPORT = 1, 97, 94
AF_UNIX, AF_INET, AF_INET6, SOCK_STREAM = 1, 2, 10, 1
PR_SET_NO_NEW_PRIVS, PR_SET_SECCOMP, SECCOMP_MODE_FILTER = 38, 22, 2

_libc = ctypes.CDLL(None, use_errno=True)
_libc.syscall.restype = ctypes.c_long


def abi() -> int:
    """The kernel's Landlock ABI version, 0 without Landlock (or off at boot, or blocked by a seccomp profile)."""
    calls = SYS.get(os.uname().machine)
    if calls is None:
        return 0
    version = _libc.syscall(ctypes.c_long(calls[0]), None, ctypes.c_size_t(0), ctypes.c_uint32(CREATE_RULESET_VERSION))
    return max(int(version), 0)


def status() -> str:
    """One line for the app's start-up log: whether ffmpeg runs jailed here, and how."""
    if os.environ.get(SWITCH_ENV, "1") == "0":
        return f"ffmpeg jail off ({SWITCH_ENV}=0)"
    version = abi()
    parts = ["environment", "seccomp" if os.uname().machine in ARCH else "no seccomp (unknown arch)"]
    parts.append(f"Landlock ABI {version}" if version else "no Landlock: files and TCP unrestricted")
    return "ffmpeg jail: " + ", ".join(parts)


def export_policy(settings: object) -> None:
    """Set the folders the jail allows from the app's Settings, for every ffmpeg/ffprobe started from now on: read
    the media roots (and the demo's seed folder), write the caches ffmpeg renders into. ``/config``, the database,
    ``/data/secrets`` and the rest of ``/data`` stay out of reach."""
    data = str(getattr(settings, "data_dir"))  # noqa: B009 - Settings without importing app.config (the jail is fast)
    cache = str(getattr(settings, "cache_dir", None) or os.path.join(data, "cache"))
    read = [*map(str, getattr(settings, "media_roots", [])), getattr(settings, "demo_seed_dir", None)]
    # Every folder an ffmpeg run writes into, as its caller names it: the HLS, art (artwork.cache_dir), trickplay
    # and subtitle caches, previews.render's thumbnails and clips (routers/media.py: data_dir / "previews"; missing
    # here, every /preview answered 422, desk CPU A/B 2026-12-16), subfinder's folder and CUDA's kernel cache.
    write = [cache, getattr(settings, "hls_cache_dir", None),
             getattr(settings, "art_cache_dir", None) or os.path.join(data, "cache", "art"),
             getattr(settings, "trickplay_dir", None), os.path.join(data, "previews"), os.path.join(data, "subtitles"),
             os.environ.get("CUDA_CACHE_PATH") or os.path.join(data, "cuda-cache")]
    os.environ[READ_ENV] = os.pathsep.join(dict.fromkeys(str(p) for p in read if p))
    os.environ[WRITE_ENV] = os.pathsep.join(dict.fromkeys(str(p) for p in write if p))


def scrubbed_env(env: dict[str, str]) -> dict[str, str]:
    kept = {k: v for k, v in env.items() if k in KEEP_ENV or k.startswith(KEEP_PREFIXES)}
    kept["HOME"] = "/tmp"  # noqa: S108 - fontconfig's cache; /tmp is the container's own tmpfs
    return kept


def gate_ports(argv: list[str]) -> set[int]:
    ports = set()
    for arg in argv:
        digits = arg[len(GATE):].partition("/")[0] if arg.startswith(GATE) else ""
        if digits.isdigit() and len(digits) <= 5 and 0 < int(digits) < 65536:
            ports.add(int(digits))
    return ports


def caretaker_output(argv: list[str]) -> str | None:
    """The caretaker's remux target (an existing private temp file beside the media, the last argument), if any."""
    last = argv[-1] if argv else ""
    if os.path.basename(last).startswith(CARETAKER_TEMP) and os.path.isfile(last) and not os.path.islink(last):
        return last
    return None


def _render_node(value: str) -> str | None:
    """The render node in ``vaapi=va:/dev/dri/renderD128``, ``qsv=hw:/dev/dri/renderD128`` or a bare path."""
    path = value.rpartition(":")[2] if not value.startswith("/") else value
    number = path[len(RENDER):]
    return path if path.startswith(RENDER) and number.isdigit() and len(number) <= 4 else None


def gpu_devices(tool: str, argv: list[str]) -> list[str]:
    """The GPU device nodes this run asks for in its own arguments (the app builds them; a media file can't add an
    argument). NVIDIA: every ``/dev/nvidia*`` node, for ``-hwaccel cuda``, ``-init_hw_device cuda`` or an ``*_nvenc``/
    ``*_cuvid`` codec. VA-API/QSV: only the render node the run names. ffprobe and CPU runs get none."""
    if tool != "ffmpeg":
        return []
    nvidia, nodes = False, []
    for i in range(len(argv) - 1):  # no itertools: the jail imports only ctypes/os/struct/sys
        option, value = argv[i], argv[i + 1]
        codec = option in ("-c", "-codec", "-vcodec") or option.startswith(("-c:", "-codec:"))
        if (option == "-hwaccel" and value in NVIDIA_HWACCELS) or (codec and value.endswith(NVIDIA_CODECS)) \
                or (option == "-init_hw_device" and value.startswith("cuda")):
            nvidia = True
        elif option in ("-init_hw_device", "-vaapi_device", "-qsv_device", "-hwaccel_device"):
            node = _render_node(value)
            if node:
                nodes.append(node)
    if nvidia:
        names = os.listdir("/dev") if os.path.isdir("/dev") else []
        nodes += sorted(f"/dev/{name}" for name in names if name.startswith("nvidia"))
    return list(dict.fromkeys(nodes))


def _split(value: str | None) -> list[str]:
    return [p for p in (value or "").split(os.pathsep) if p]


class _Ruleset(ctypes.Structure):
    _fields_ = (("fs", ctypes.c_uint64), ("net", ctypes.c_uint64), ("scoped", ctypes.c_uint64))


def landlock(read: list[str], write: list[str], files: list[str], ports: set[int], version: int,
             devices: tuple[str, ...] | list[str] = ()) -> None:
    """Restrict this process (and the ffmpeg it becomes) to the given folders and loopback ports. Of ``/dev`` it may
    open only ``DEV_PLAIN`` (and ``/dev/shm``, written) and the GPU ``devices`` its own arguments asked for."""
    create, add, restrict = SYS[os.uname().machine]
    handled = FS_BY_ABI.get(version, FS_BY_ABI[5])
    attr = _Ruleset(handled, (NET_BIND_TCP | NET_CONNECT_TCP) if version >= 4 else 0,
                    (SCOPE_ABSTRACT_UNIX | SCOPE_SIGNAL) if version >= 6 else 0)
    size = ctypes.sizeof(_Ruleset) if version >= 6 else (16 if version >= 4 else 8)
    ruleset = _libc.syscall(ctypes.c_long(create), ctypes.byref(attr), ctypes.c_size_t(size), ctypes.c_uint32(0))
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    try:
        rules = [(p, handled & READ) for p in read] + [(p, handled) for p in write]
        rules += [(p, handled & (FS_READ_FILE | FS_WRITE_FILE)) for p in DEV_PLAIN]
        rules += [(p, handled & (READ | FS_WRITE_FILE | FS_IOCTL_DEV)) for p in devices]  # /dev/nvidia-caps: a folder
        if any(p.startswith(RENDER) for p in devices):
            rules.append(("/dev/dri", handled & FS_READ_DIR))  # libva/OpenCL list the folder; opening needs a rule
        # Its own threads' names: CUDA's cuInit writes /proc/self/task/TID/comm and fails without it (NVENC broke).
        rules.append((f"/proc/{os.getpid()}/task", handled & (READ | FS_WRITE_FILE | FS_TRUNCATE)))
        rules += [(p, handled & FILE_ONLY & (READ | FS_WRITE_FILE | FS_TRUNCATE)) for p in files]
        for path, access in rules:
            _allow_path(add, ruleset, path, access)
        if version >= 4:
            for port in sorted(ports):
                rule = struct.pack("=QQ", NET_CONNECT_TCP, port)
                if _libc.syscall(ctypes.c_long(add), ctypes.c_int(ruleset), ctypes.c_int(RULE_NET_PORT),
                                 ctypes.c_char_p(rule), ctypes.c_uint32(0)) < 0:
                    raise OSError(ctypes.get_errno(), "landlock_add_rule port")
        if _libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS")
        if _libc.syscall(ctypes.c_long(restrict), ctypes.c_int(ruleset), ctypes.c_uint32(0)) < 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(ruleset)


def _allow_path(add: int, ruleset: int, path: str, access: int) -> None:
    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError:
        return  # not there (no GPU, no /lib64): nothing to allow
    try:
        if not os.path.isdir(path):
            access &= FILE_ONLY
        rule = struct.pack("=Qi", access, fd)
        if access and _libc.syscall(ctypes.c_long(add), ctypes.c_int(ruleset), ctypes.c_int(RULE_PATH_BENEATH),
                                    ctypes.c_char_p(rule), ctypes.c_uint32(0)) < 0:
            raise OSError(ctypes.get_errno(), f"landlock_add_rule {path}")
    finally:
        os.close(fd)


def seccomp_program(machine: str) -> bytes:
    """A BPF filter: Unix and TCP sockets only, no io_uring, and nothing from another syscall ABI."""
    arch, sys_socket, sys_io_uring = ARCH[machine]

    def op(code: int, k: int, jt: int = 0, jf: int = 0) -> bytes:
        return struct.pack("=HBBI", code, jt, jf, k)

    errno = RET_ERRNO
    prog = [
        op(LD_W_ABS, 4),                         # 0  arch
        op(JEQ_K, arch, 1, 0),                   # 1  -> 3
        op(RET_K, RET_KILL),                     # 2  another ABI (i386 socketcall): kill
        op(LD_W_ABS, 0),                         # 3  syscall number
        op(JGE_K, 0x40000000, 0, 1),             # 4  x32 numbers (x86_64; aarch64 never has them) -> 5
        op(RET_K, RET_KILL),                     # 5
        op(JEQ_K, sys_io_uring, 0, 1),           # 6  -> 7, else 8
        op(RET_K, errno | EPERM),                # 7
        op(JEQ_K, sys_socket, 1, 0),             # 8  -> 10, else 9
        op(RET_K, RET_ALLOW),                    # 9  every other syscall
        op(LD_W_ABS, 16),                        # 10 socket(domain, type, protocol): domain
        op(JEQ_K, AF_UNIX, 7, 0),                # 11 -> 19
        op(JEQ_K, AF_INET, 2, 0),                # 12 -> 15
        op(JEQ_K, AF_INET6, 1, 0),               # 13 -> 15
        op(RET_K, errno | EAFNOSUPPORT),         # 14 packet, netlink, ...
        op(LD_W_ABS, 24),                        # 15 type (SOCK_CLOEXEC/NONBLOCK in the high bits)
        op(AND_K, 0xF),                          # 16
        op(JEQ_K, SOCK_STREAM, 1, 0),            # 17 -> 19
        op(RET_K, errno | ESOCKTNOSUPPORT),      # 18 UDP, raw
        op(RET_K, RET_ALLOW),                    # 19
    ]
    return b"".join(prog)


class _Fprog(ctypes.Structure):
    _fields_ = (("len", ctypes.c_ushort), ("filter", ctypes.c_char_p))


def seccomp(machine: str) -> None:
    prog = seccomp_program(machine)
    fprog = _Fprog(len(prog) // 8, prog)
    if _libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS")
    if _libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_SECCOMP")


def main(argv: list[str]) -> None:
    tool = os.path.basename(argv[0])
    real = REAL.get(tool)
    if real is None:
        sys.stderr.write(f"ffjail: run as ffmpeg or ffprobe, not {tool}\n")
        raise SystemExit(2)
    args = [real, *argv[1:]]
    env = dict(os.environ)
    if env.get(SWITCH_ENV, "1") == "0":
        os.execve(real, args, env)  # noqa: S606 - the real binary, by absolute path
    read, write = _split(env.get(READ_ENV)), _split(env.get(WRITE_ENV))
    machine = os.uname().machine
    version = abi()
    # A restriction the kernel refuses is reported and skipped, never fatal: a family's Play must not fail on it.
    if version:
        output = caretaker_output(argv)
        # Without the app's policy (a bare `docker run`), media is wherever the caller says: allow reading it all.
        try:
            # A bare `docker run` reads "/" (all of /dev too), so /dev is narrowed only under the app's policy.
            landlock([*SYSTEM_READ, *read] if read or write else ["/"], [*SYSTEM_WRITE, *write],
                     [output] if output else [], gate_ports(argv), version, gpu_devices(tool, argv))
        except OSError as error:
            sys.stderr.write(f"ffjail: Landlock not applied ({error})\n")
    if machine in ARCH:
        try:
            seccomp(machine)
        except OSError as error:
            sys.stderr.write(f"ffjail: seccomp not applied ({error})\n")
    os.execve(real, args, scrubbed_env(env))  # noqa: S606


if __name__ == "__main__":
    main(sys.argv)
