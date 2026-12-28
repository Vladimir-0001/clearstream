"""The host helper's socket (day 31; docs/FUZZING.md "The host helper"): a security boundary between the app and
the host. The app may only ask for a fixed list of actions; the helper must hold that line whatever the app sends,
because a compromised app is exactly who would send something else.

The harness loads ``deployment/host-helper/clearstream_helper.py`` (or the file ``CLEARSTREAM_FUZZ_HELPER`` names,
to fuzz a pull request's copy) with every path under a temporary folder, the real ``Helper`` and ``Host`` and a fake
``Runner`` that records every command instead of running it. Each input is sent through the real framing
(``_answer_one`` on a socket pair). Invariants:

- **no token, no work**: a request without the right token (or from another uid) runs no command at all, and is
  answered "refused" or "bad request";
- **the allowlist**: every command run is one of the helper's fixed commands (docker inspect/restart/builder/system/
  image/rmi, systemctl --user show/restart, the phone alert); nothing names docker.sock, and no word of the request
  ever reaches a command's arguments;
- **one answer**: always exactly one JSON line, never carrying the token.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

from tests.fuzz.engine import NAS, Choices, Violation, harness

TOKEN = "fuzz-helper-token-0123456789abcdef"
MARK = "zqx"  # every word the fuzzer writes into a request carries it; no command may
ALLOWED = (("docker", "inspect"), ("docker", "restart"), ("docker", "builder"), ("docker", "system"),
           ("docker", "image"), ("docker", "images"), ("docker", "rmi"), ("docker", "ps"), ("docker", "logs"),
           ("systemctl", "--user"), ("journalctl", "--user"),
           # connector_actions.py's fixed commands (#378): compose for its own services, its reads
           ("docker", "compose"), ("docker", "exec"), ("tailscale", "serve"), ("tailscale", "status"))
_MOD: Any = None
_DIR: Path | None = None


def _path() -> Path:
    return Path(os.environ.get("CLEARSTREAM_FUZZ_HELPER") or NAS / "deployment/host-helper/clearstream_helper.py")


def _absent() -> str | None:
    return None if _path().is_file() else f"no host helper in this checkout ({_path().relative_to(NAS)})"


class _Runner:
    def __init__(self) -> None:
        self.argv: list[list[str]] = []

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        self.argv.append([str(a) for a in argv])
        return 0, ""

    def get(self, url: str, timeout: float = 2.0) -> str | None:
        self.argv.append(["GET", url])
        return None

    def reachable(self, host: str, port: int, timeout: float = 3.0) -> bool:
        return False

    def disk(self, path: str) -> tuple[int, int] | None:
        return 10 << 30, 100 << 30

    def first_mb(self, base: str) -> float | None:
        return None

    def notify(self, title: str, text: str) -> None:
        self.argv.append(["notify", title, text])


def _setup() -> None:
    global _MOD, _DIR
    _DIR = Path(tempfile.mkdtemp(prefix="cs-fuzz-helper-"))
    for name in ("state", "shm", "home", "secrets"):
        (_DIR / name).mkdir()
    env = {"CLEARSTREAM_HELPER_STATE": str(_DIR / "state"), "CLEARSTREAM_HELPER_SOCKET": str(_DIR / "helper.sock"),
           "CLEARSTREAM_HELPER_TOKEN_FILE": str(_DIR / "secrets" / "token"), "CLEARSTREAM_HELPER_APP_DB": "",
           "CLEARSTREAM_HELPER_RULES": str(_path().with_name("rules.json"))}
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        spec = importlib.util.spec_from_file_location("clearstream_helper_fuzzed", _path())
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules["clearstream_helper_fuzzed"] = mod
        spec.loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    # Everything the helper would touch on a real host, under the temporary folder (clean_up deletes stale folders).
    mod.SHM = _DIR / "shm"
    mod.SBX_ROOT = _DIR / "shm" / "sbx"
    mod.HOME = _DIR / "home"
    for attr in ("QBIT_WATCHDOG_STATE", "KEEP_IMAGES", "KEEP_DIR", "NOTIFY"):
        if hasattr(mod, attr):
            setattr(mod, attr, _DIR / "home" / attr.lower())
    mod.SECRETS_DIR = _DIR / "secrets"
    mod.log = lambda message: None
    if hasattr(mod, "load_connector_actions"):
        mod.load_connector_actions()
    _MOD = mod


def _teardown() -> None:
    import shutil

    sys.modules.pop("clearstream_helper_fuzzed", None)
    if _DIR is not None:
        shutil.rmtree(_DIR, ignore_errors=True)


def _request(c: Choices, mod: Any) -> tuple[bytes, bool]:
    """(the bytes sent, whether they carry the right token in a well-formed request)."""
    mode = c.below(4)
    if mode == 0:
        return c.blob(1400), False  # framing: anything at all, up to past MAX_REQUEST
    actions = sorted(mod.ACTIONS) + sorted(getattr(mod, "CONNECTOR_READ", {}))
    action = c.pick([*actions, f"restart-{MARK}", f"../{MARK}", f"status;{MARK}", None, 7, [], f"{MARK}-status"])
    token: Any = c.pick([TOKEN, TOKEN, TOKEN, "", TOKEN[:-1], TOKEN + MARK, None, 1, [TOKEN], TOKEN.upper()])
    req: dict[str, Any] = {"token": token, "action": action}
    if c.chance(2):
        req["params"] = c.pick([{}, {"job": "0123456789ab"}, {"job": f"../{MARK}"}, {"job": 5}, [], f"{MARK}",
                                {"token_file": f"/etc/{MARK}"}, {"config_file": f"../../{MARK}"},
                                {"job": "0123456789ab", "x": MARK}, {f"{MARK}": 1}, None])
    if c.chance(6):
        req[c.pick(["argv", "cmd", "shell", MARK])] = f"docker -H unix:///var/run/docker.sock {MARK}"
    raw = json.dumps(req).encode()
    if mode == 2:  # framing around a good request: CRLF, two lines, NULs, padding past the limit
        raw = c.pick([raw + b"\r\n", raw + b"\n" + raw, b" " * c.below(1100) + raw, raw.replace(b",", b",\x00", 1),
                      raw + b"\n{\"token\": \"x\"}", raw[: c.below(len(raw) + 1)]])
    try:  # carries the token: read as the helper reads it (one stripped line up to MAX_REQUEST bytes)
        good = len(raw) <= mod.MAX_REQUEST and json.loads(raw.strip().decode("utf-8")) == req and token == TOKEN
    except ValueError:
        good = False
    return raw, good


@harness("host-helper", targets=[str(_path().parent) + os.sep], max_len=1500, ci_runs=600, setup=_setup,
         teardown=_teardown, needs=_absent, deadline=20.0,
         tokens=(b'"token"', b'"action"', b'"params"', b'"job"', b"restart-app", b"status", b"job-status",
                 b"clean-up", b"connect-cloudflare", b"apply-vpn", b"\n", b"\r\n", b"\\u0000", b"docker.sock"))
def host_helper(data: bytes) -> None:
    mod = _MOD
    assert mod is not None and _DIR is not None
    import shutil

    store_dir = _DIR / "state" / "run"
    shutil.rmtree(store_dir, ignore_errors=True)
    runner = _Runner()
    host = mod.Host(runner=runner, store=mod.Store(store_dir), clock=lambda: 1_800_000_000.0,
                    monotonic=lambda: 1000.0)
    helper = mod.Helper(host, TOKEN, background=False)
    c = Choices(data)
    stranger = c.chance(8)
    raw, good = _request(c, mod)
    real_peer = mod.peer_uid
    if stranger:
        mod.peer_uid = lambda conn: os.getuid() + 1
    a, b = socket.socketpair()
    try:
        b.sendall(raw[:1500])
        b.shutdown(socket.SHUT_WR)
        mod._answer_one(helper, a)
        answer = b.recv(1 << 20)
    finally:
        mod.peer_uid = real_peer
        a.close()
        b.close()
        # CI 6324: a quick status starts the slow readings in a thread that saves into store_dir; the next case
        # removes that folder first, so the save failed (FileNotFoundError) in a thread that outlived its case.
        if (slow := host._slow_thread) is not None:
            slow.join(10)
    lines = answer.split(b"\n")
    if answer and (len(lines) != 2 or lines[1]):
        raise Violation("framing", f"helper: {len(lines) - 1} answer lines")
    reply = json.loads(lines[0]) if answer else None
    if TOKEN.encode() in answer:
        raise Violation("secret", "helper: the answer carries the token")
    if (stranger or not good) and runner.argv:
        raise Violation("no-token-work", f"helper: ran {runner.argv[0][:3]} for a request without the token "
                                         f"(stranger={stranger}, answer={reply})")
    if stranger and reply and reply.get("error") != "refused":
        raise Violation("peer", f"helper: another uid was answered {reply}")
    for argv in runner.argv:
        line = " ".join(argv)
        if MARK in line or "docker.sock" in line or "-H" in argv:
            raise Violation("injection", f"helper: a request's words reached a command: {line[:120]!r}")
        if argv[0] not in ("GET", "notify") and tuple(argv[:2]) not in ALLOWED:
            raise Violation("allowlist", f"helper: ran a command outside the fixed set: {argv[:3]}")
