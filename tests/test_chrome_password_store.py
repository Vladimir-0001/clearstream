"""Every Chrome we start ourselves passes --password-store=basic (12-28, #308).

Without it Chrome asks the desktop keyring for its cookie key. On 12-28 gnome-keyring could not read login.keyring and
never answered, so every http page load in a test Chrome waited forever (file:// pages still worked). Playwright passes
the flag itself; a launcher that runs the Chrome binary with its own arguments must pass it too. docs/SANDBOX.md
"12-28: a stuck sheet-browser file ends red".
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# A quoted "--headless" argument: how each of our own launchers starts Chrome.
LAUNCH = re.compile(r"""['"]--headless(=new)?['"]""")
# Not launchers: a fake process table for the DevTools-port scan.
NOT_LAUNCHERS = {"tests/test_sandbox_d19.py"}


def launchers():
    files = subprocess.run(["git", "ls-files", "*.py", "*.js", "*.cjs", "*.mjs", "*.sh"],  # noqa: S603, S607
                           cwd=ROOT, check=True, capture_output=True, text=True).stdout.split()
    for rel in files:
        path = ROOT / rel
        if rel in NOT_LAUNCHERS or rel == "tests/test_chrome_password_store.py" or not path.is_file():
            continue
        lines = path.read_text(errors="replace").splitlines()
        for i, line in enumerate(lines):
            if LAUNCH.search(line):
                yield rel, i + 1, "\n".join(lines[max(0, i - 2):i + 4])


def test_the_scan_finds_our_launchers():
    found = {rel for rel, _, _ in launchers()}
    assert {"tests/sheet_browser.js", "tests/dump_dom.cjs", "tests/d24_first_reload.cjs"} <= found, found


def test_every_own_chrome_launch_passes_password_store_basic():
    missing = [f"{rel}:{n}" for rel, n, near in launchers() if "--password-store=basic" not in near]
    assert not missing, (
        "These start Chrome without --password-store=basic, so a keyring that never answers hangs every page load: "
        + ", ".join(missing))
