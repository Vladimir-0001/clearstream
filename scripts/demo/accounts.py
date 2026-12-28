"""The demo's one account, in a new empty database (docs/APP-STORE-DEMO.md "Run, reset, roll back").

Run inside the demo image with no network, before the demo first opens the database (scripts/demo/demo.sh reset):

    docker run --rm --network none -i -v DATA:/data -v CREDENTIALS:/credentials:ro IMAGE python - < accounts.py

``/credentials`` is the 0600 file demo.sh keeps outside Git (``username=...`` and ``password=...`` lines). The account
is a member, never the administrator: the administrator signs in with ``CLEARSTREAM_ADMIN_PASSWORD_HASH``, a hash of a
random password nobody keeps (demo.sh), and the demo answers none of the administrator's pages anyway (app/demo.py).
It is also the guest "Look around" opens without a password: this script alone marks an account so.
The database must be new: a reset starts from nothing, so no reviewer's list, resume point or sign-in survives a night.
Prints one JSON line (the account's name, never its password).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from app.config import Settings
from app.db import Database
from app.security import AuthService


def read_credentials(path: Path) -> tuple[str, str]:
    fields = dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)
    return fields["username"].strip(), fields["password"].strip()


def main() -> None:
    username, password = read_credentials(Path(os.environ.get("DEMO_CREDENTIALS", "/credentials")))
    settings = Settings()
    if settings.admin_username == username:
        raise SystemExit("the demo account must not be the administrator")
    if settings.db_path.exists():
        raise SystemExit("the demo account goes into a new database only (demo.sh reset makes one)")
    db = Database(settings.db_path)
    db.initialize(owner=settings.admin_username)
    AuthService(settings, db).create_demo_guest(username, password)
    with db.connect() as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    print(json.dumps({"created": username}))


if __name__ == "__main__":
    main()
