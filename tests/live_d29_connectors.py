"""Day 29: one real call per connector, with the keys the owner gave (opt-in; never in CI).

Not a test_*.py file, so pytest never collects it. Run by hand, on the host (it needs the network):

    CLEARSTREAM_LIVE_CONNECTORS=1 python3 tests/live_d29_connectors.py [SECRETS_DIR]

SECRETS_DIR defaults to ~/.config/clearstream/secrets (tmdb-api-key, fanarttv-api-key, mediux-api-key,
opensubtitles-api-key, opensubtitles-username, opensubtitles-password). It makes exactly one call per connector, the
same one Settings → Connectors' Test makes (app/connectors.py ``test``), and prints only "ok" or the error kind: never a
key, a URL with a key, or an answer's body. The store lives in a temporary folder that is removed after.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

from app import connectors  # noqa: E402

FILES = {("tmdb", "api_key"): "tmdb-api-key", ("fanarttv", "api_key"): "fanarttv-api-key",
         ("mediux", "api_key"): "mediux-api-key", ("opensubtitles", "api_key"): "opensubtitles-api-key",
         ("opensubtitles", "username"): "opensubtitles-username",
         ("opensubtitles", "password"): "opensubtitles-password"}


async def main(secrets: Path) -> int:
    with tempfile.TemporaryDirectory() as folder:
        store = connectors.Store(Path(folder) / "connectors.json")
        store.load()
        for (name, field), file in FILES.items():
            try:
                value = (secrets / file).read_text(encoding="utf-8").strip()
            except OSError:
                continue
            store.update(name, fields={field: value})
        async with httpx.AsyncClient(headers={"User-Agent": "Clearstream live smoke test"}) as http:
            state = SimpleNamespace(http=http)
            for name in connectors.SPECS:
                result = await connectors.test(state, name, store)
                print(f"{name}: {'ok' if result['ok'] else result['error']}")
    return 0


if __name__ == "__main__":
    if os.environ.get("CLEARSTREAM_LIVE_CONNECTORS") != "1":
        print("opt-in: set CLEARSTREAM_LIVE_CONNECTORS=1 (makes one real call per connector)")
        raise SystemExit(0)
    where = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / ".config/clearstream/secrets"
    raise SystemExit(asyncio.run(main(where)))
