"""Who added what: downloads are attributed to the account that submitted them.

The library stays shared. Each download submission records its account; files in the downloads
volume (root 0) are traced back to their torrent by path, so a library item can name who added it.
Submissions from before accounts were recorded, and files placed directly in a media folder,
have no owner.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

log = logging.getLogger(__name__)


def _relative(content_path: str, save_root: str, name: str) -> str:
    try:
        return PurePosixPath(content_path).relative_to(PurePosixPath(save_root)).as_posix()
    except ValueError:
        return name


@dataclass
class Attribution:
    by_hash: dict[str, str] = field(default_factory=dict)
    prefixes: list[tuple[str, str]] = field(default_factory=list)  # (downloads-relative path, username)

    @classmethod
    def load(cls, db: Any, torrents: list[dict[str, Any]], save_root: str) -> Attribution:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT lower(info_hash) AS hash, COALESCE(rel_path, name) AS path, rel_path, username "
                "FROM submissions WHERE username IS NOT NULL AND kind != 'joined' ORDER BY created_at, id"
            ).fetchall()
            gone = removed_accounts(conn)
            known = {row["hash"]: row["rel_path"] for row in rows if row["hash"]}
            result = cls()
            paths: dict[str, str] = {}
            # Oldest first, so the latest real add wins: the same rule as may_manage and the Accounts counts
            # (round-2 audit: Downloads credited the first account ever to add a file, even a deleted one).
            # Playing someone's download ("joined") never makes it yours.
            for row in rows:
                owner = shown_owner(row["username"], gone)
                if row["hash"]:
                    result.by_hash[row["hash"]] = owner
                if row["path"]:
                    paths[row["path"].rstrip("/")] = owner
            for raw in torrents:
                digest = str(raw.get("hash", "")).lower()
                owner = result.by_hash.get(digest)
                rel = _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", ""))).rstrip("/")
                if owner is None or not rel:
                    continue
                paths.setdefault(rel, owner)
                # Remember where it landed so files stay attributed after the torrent is removed. Only when it
                # changed, and never at the cost of the request: title pages poll this every few seconds, and a
                # write on each poll failed them with "database is locked" when the disk stalled.
                if known.get(digest) != rel:
                    try:
                        conn.execute("PRAGMA busy_timeout=250")
                        conn.execute(
                            "UPDATE submissions SET rel_path=? WHERE lower(info_hash)=? AND rel_path IS NOT ?",
                            (rel, digest, rel),
                        )
                        known[digest] = rel
                    except sqlite3.OperationalError:
                        pass  # the next poll records it
        result.prefixes = list(paths.items())
        return result

    def owner(self, root_index: int | None, rel_path: str) -> str | None:
        if root_index != 0:
            return None
        for prefix, owner in self.prefixes:
            if rel_path == prefix or rel_path.startswith(prefix + "/"):
                return owner
        return None


REMOVED_ACCOUNT = "Removed account"
# Ownership of a deleted account's downloads moves to "removed:<name>". Usernames can't contain ":", so a
# member re-created with the same name never inherits the old member's downloads (round-2 security audit).
RETIRED_PREFIX = "removed:"


def removed_accounts(conn: Any) -> set[str]:
    """Names whose account was deleted and not re-created. Covers accounts deleted before ``retire_owner``
    existed, whose downloads still carry the bare name."""
    rows = conn.execute(
        "SELECT DISTINCT target FROM audit WHERE action='delete-account' "
        "AND target NOT IN (SELECT username FROM users)"
    ).fetchall()
    return {r[0] for r in rows}


def shown_owner(username: str | None, removed: set[str]) -> str | None:
    """What to call the person who asked for a download on screen: the name, or "Removed account"."""
    if username is None:
        return None
    if username.startswith(RETIRED_PREFIX) or username in removed:
        return REMOVED_ACCOUNT
    return username


def retire_owner(db: Any, username: str) -> int:
    """Hand a deleted account's downloads to "removed:<name>" so nobody inherits them. Only while no account
    by that name exists: account creation calls it too, for names deleted before this existed."""
    with db.connect() as conn:
        # Desk review of the day 27 ownership rule: a name made again never inherits the old account's hidden
        # Downloads rows (``torrents._hide``'s audit rows), as it never inherits its downloads.
        # Day 28: every hide action (a pending pause, removal or removal with files) and a hold's end.
        # Day 41 round 5 (desk P2): and Back's keeps (``kept-download``). Left on the name, the account made again
        # ended the removed account's keep with a save in the file (``watch.note_played_again``), and the sweep took
        # the kept copy for the new account's own.
        conn.execute("UPDATE audit SET username=? WHERE username=? AND action IN ('hide-download', "
                     "'hide-pause-download', 'hide-remove-download', 'hide-delete-download', 'hide-ended', "
                     "'kept-download') "
                     "AND NOT EXISTS (SELECT 1 FROM users WHERE username=?)",
                     (RETIRED_PREFIX + username, username, username))
        return conn.execute(
            "UPDATE submissions SET username=? WHERE username=? AND NOT EXISTS "
            "(SELECT 1 FROM users WHERE username=?)",
            (RETIRED_PREFIX + username, username, username),
        ).rowcount


def record(db: Any, username: str, action: str, target: str, detail: str | None = None) -> None:
    """Append to the admin activity log (downloads removed, accounts changed)."""
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO audit(created_at, username, action, target, detail) VALUES(?,?,?,?,?)",
            (time.time(), username, action, target[:300], detail),
        )


def record_done(db: Any, username: str, action: str, target: str, detail: str | None = None) -> None:
    """``record`` for an action already carried out (day 27, PT-94: the administrator's scans, mark clears and moves of
    another account's download): a failed write ("database is locked" while the root disk stalls) is logged, never
    raised, so the answer still says what happened. Play resumes and fronts downloads through these routes too."""
    try:
        record(db, username, action, target, detail)
    except sqlite3.Error:  # review: any database error, not only a lock
        log.exception("could not record an administrator action", extra={"action": action})
