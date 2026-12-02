"""Run the channel in brs-node (brs-cli) and drive it like a remote: ECP key presses, typed text and screenshots.

    python3 scripts/drive.py out/clearstream-roku.zip SCRIPT OUTDIR

SCRIPT lines: `wait SECONDS` | `key NAME` (ECP names: Up Down Left Right Select Back Home Info Play ...)
| `text STRING` (typed like the Roku mobile app's keyboard) | `snap NAME` (OUTDIR/NAME.png) | `# comment`.
Env: REGISTRY=1 keeps the sign-in between runs; DEEPLINK=contentId=...,mediaType=... launches with a deep link.
The console log goes to OUTDIR/console.log. brs-cli saves a screenshot on Ctrl+S; ECP listens on 8060.
"""
from __future__ import annotations

import os
import pty
import select
import shutil
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

TOOLS = Path(os.environ.get("ROKU_TOOLS", Path.home() / ".cache/clearstream-apps/roku/tools"))
NODE = os.environ.get("NODE") or shutil.which("node") or str(Path.home() / ".local/bin/node")
ECP = os.environ.get("ECP", "http://127.0.0.1:8060")


def main() -> int:
    app, script, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), Path(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    shot = out / "_current.png"
    cmd = [NODE, str(TOOLS / "node_modules/brs-node/bin/brs.cli.js"), str(app), "--ecp", "-s", str(shot)]
    if os.environ.get("REGISTRY"):  # keep the sign-in between runs (brs-cli's registry.json)
        cmd.append("--registry")
    if os.environ.get("DEEPLINK"):  # e.g. contentId=tt0063350,mediaType=movie
        cmd += ["-k", os.environ["DEEPLINK"]]
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(cmd[0], cmd)
    log = open(out / "console.log", "wb")

    def pump(seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            ready, _, _ = select.select([fd], [], [], 0.05)
            if ready:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    return
                log.write(data)
                log.flush()

    def ecp(path: str) -> None:
        for _ in range(20):
            try:
                urllib.request.urlopen(urllib.request.Request(ECP + path, method="POST", data=b""), timeout=3).read()
                return
            except OSError:
                pump(0.5)
        print(f"ECP {path} failed", file=sys.stderr)

    try:
        pump(4)
        for line in script.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            verb, _, arg = line.partition(" ")
            if verb == "wait":
                pump(float(arg))
            elif verb == "key":
                ecp(f"/keypress/{arg}")
                pump(0.6)
            elif verb == "text":
                for ch in arg:
                    # brs-node does not URL-decode Lit_ keys: send path-safe characters raw.
                    ecp("/keypress/Lit_" + urllib.parse.quote(ch, safe=":@!$&'()*+,;="))
                    pump(0.3)
                pump(0.5)
            elif verb == "snap":
                shot.unlink(missing_ok=True)
                os.write(fd, b"\x13")
                for _ in range(100):
                    pump(0.1)
                    if shot.exists() and shot.stat().st_size > 0:
                        pump(0.3)
                        break
                if shot.exists():
                    shutil.move(shot, out / f"{arg}.png")
                    print(f"saved {out / (arg + '.png')}")
                else:
                    print(f"snapshot {arg} failed", file=sys.stderr)
    finally:
        os.kill(pid, 9)
        log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
