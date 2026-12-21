"""The host helper's update actions and the Settings notes' alerts (day 31; docs/SECURITY.md "Day 31: the update
actions", docs/OPERATIONS.md "Updating safely" and "Phone alerts for the Settings notes").

The Health page's update card ("Check for updates", "Update now", "Undo last update") asks the host helper
(clearstream_helper.py, #377/#382), because the app never gets the Docker socket. Lead-approved 2026-12-04, with
these conditions, each pinned by tests/test_d31_update_actions.py:

- ``update-check`` is a read: answered at once from the last check (``check.json``), with the app's presence count
  ("N people are watching right now", read only from its database) and the last outcome; a check older than
  ``CHECK_FRESH`` starts in the background (``safe-update.py check``: a git fetch, or an image pull that never starts
  below the disk guard's floor).
- ``update-app`` and ``undo-update`` run ``deployment/safe-update.py update|undo --yes --json``: a fixed argv with no
  parameters, which names no container at all (that script recreates only the app, ``--no-deps``). Its conditions
  (fast-forward only, free space, the database snapshot, timeouts, the rollback) are its own docstring's.
- All three act only when the helper's unit sets their own opt-in, ``CLEARSTREAM_SAFE_UPDATE=1``, besides
  ``CLEARSTREAM_COMPOSE_FILE`` (#404 review S4: connectors switched on never switch on "Update now"). Production's
  sets neither, so there they answer ``not_configured`` and run nothing. The actions count against the helper's
  restart caps and cool-downs, run
  one at a time as a job, and send the owner a phone alert per press (the helper's own plumbing for connector actions,
  which ``join`` hands them to). No watchdog rule may name them (``WATCHDOG_ACTIONS`` is unchanged).

The Settings notes' phone alerts are a signal, no action: the app writes ``health-notes.json`` (0600) beside its
database once a minute (app/healthnotes.py), and ``app_note`` reads it, so rules.json's alert-only rules
(``NOTE_RULES``) can tell the owner. The data disk is also measured here directly, because a full data disk may stop
the app writing the file at all.

Joining it to clearstream_helper.py (one line in ``main``, after ``load_connector_actions()``)::

    update_actions.join(sys.modules[__name__])   # ACTIONS/CONNECTOR/CONNECTOR_READ/SIGNALS gain these names

and rules.json gains ``NOTE_RULES``. Python 3.10 standard library only, as the helper.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Protocol


class Runner(Protocol):  # clearstream_helper.Runner
    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]: ...


HERE = Path(__file__).resolve().parent
SAFE_UPDATE = HERE.parent / "safe-update.py"
NOT_CONFIGURED = "not_configured"  # the helpers' one code for "no Compose file named" (connector_actions too)
CHECK_FRESH = 60.0  # seconds a check is reused: a press of "Check for updates" checks again after that
CHECK_TIMEOUT = 1200.0  # a check (a git fetch, or an image pull)
SWITCH_TIMEOUT = 3600.0  # an update or undo: safe-update.py's own stage timeouts sum to less (build 30 min)
FORBIDDEN = ("gluetun", "qbittorrent", "bitmagnet")
NOTES_FILE = "health-notes.json"
NOTES_FRESH = 600.0  # an older notes file says nothing (the app is down: its own rules say so)
DATA_FLOOR = 1024**3  # the data disk's floor, as the app's CLEARSTREAM_DATA_MIN_FREE_BYTES default

# name -> (what the Health page and the log call it, counts as a restart for the helper's caps, interrupts viewing)
ACTIONS: dict[str, tuple[str, bool, bool]] = {
    "update-app": ("updated Static", True, True),
    "undo-update": ("went back to the version before the last update", True, True),
}
READS = {"update-check": ("checked for an update", False, False)}
NAMES = frozenset(ACTIONS) | frozenset(READS)
VERBS = {"update-app": "update", "undo-update": "undo", "update-check": "check"}
KINDS = ("library_held", "downloads_stopped", "downloads_disk_low", "data_disk_low", "key_dead", "source_failing")

_checking = threading.Lock()


def compose_files() -> list[str]:
    """Every entry of the unit's CLEARSTREAM_COMPOSE_FILE (#404 review S6), in order."""
    return [f.strip() for f in os.environ.get("CLEARSTREAM_COMPOSE_FILE", "").split(":") if f.strip()]


def enabled() -> bool:
    """#404 review S4 (lead decision): the update actions' own opt-in, CLEARSTREAM_SAFE_UPDATE=1 in the helper's
    unit, besides a Compose file. Connectors switched on (CLEARSTREAM_COMPOSE_FILE alone, maybe on production one day)
    never switch on "Update now"."""
    return os.environ.get("CLEARSTREAM_SAFE_UPDATE", "").strip() == "1" and bool(compose_files())


def state_dir() -> Path:
    return Path(os.environ.get("CLEARSTREAM_UPDATE_STATE", Path.home() / ".local/state/clearstream/updates"))


def argv(action: str) -> list[str]:
    """The one command for ``action``: no word of it comes from a request."""
    # -I (PT-103, cycle 33): isolated mode, so no PYTHON* variable, user site-packages or file beside the script can
    # load code into the update run (the helper's own unit is root-owned; safe-update.py is standard library only).
    cmd = [sys.executable, "-I", str(SAFE_UPDATE), VERBS[action], "--json",
           *[w for f in compose_files() for w in ("--compose", f)], "--state", str(state_dir())]
    if action in ACTIONS:
        cmd.append("--yes")
    if any(f in w.lower() for w in cmd for f in FORBIDDEN):  # a Compose path can't smuggle the VPN stack in either
        raise ValueError("refusing a command naming the VPN stack")
    return cmd


def _last_json(out: str) -> dict[str, Any] | None:
    for line in reversed(out.strip().splitlines()):
        try:
            got = json.loads(line)
        except ValueError:
            continue
        return got if isinstance(got, dict) else None
    return None


def run(action: str, runner: Runner, *, background: bool = False, **_: Any) -> tuple[bool, str]:
    """``update-app`` or ``undo-update``, in the foreground (the helper's job thread): (ok, the outcome's words)."""
    if action not in ACTIONS:
        return False, "not an action"
    if not enabled():
        return False, NOT_CONFIGURED
    try:
        rc, out = runner.run(argv(action), timeout=SWITCH_TIMEOUT)
    except ValueError as exc:
        return False, str(exc)
    rec = _last_json(out)
    if rec is None:
        return False, f"failed (exit {rc})"
    return bool(rec.get("ok")), str(rec.get("words") or "")[:600]


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def watching(app_db: str | None = None) -> int | None:
    """Accounts whose player saved a place in the last minute: a count, never who or what (the helper's
    ``nobody_watching`` reads the same). None when the database isn't named or can't be read."""
    path = app_db if app_db is not None else os.environ.get("CLEARSTREAM_HELPER_APP_DB", "")
    if not path:
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT COUNT(DISTINCT username) FROM user_playback WHERE updated_at > ?",
                               (time.time() - 60,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return int(row[0])


def _check_now(runner: Runner) -> None:
    try:
        runner.run(argv("update-check"), timeout=CHECK_TIMEOUT)
    finally:
        _checking.release()


def read(action: str, runner: Runner, *, background: bool = True, **_: Any) -> dict[str, Any]:
    """``update-check``: the card's whole snapshot, at once. Starts a fresh check in the background when the last is
    older than CHECK_FRESH (one at a time); ``checking`` says one is running."""
    if not enabled():
        return {"configured": False, "error": NOT_CONFIGURED}
    state = state_dir()
    check, last = _read_json(state / "check.json"), _read_json(state / "last.json")
    stale = time.time() - float(check.get("at") or 0) >= CHECK_FRESH
    started = False
    if stale and _checking.acquire(blocking=False):
        started = True
        if background:
            threading.Thread(target=_check_now, args=(runner,), daemon=True).start()
        else:
            _check_now(runner)
            check = _read_json(state / "check.json")
    undo = last.get("outcome") in ("updated", "undone") and bool(last.get("rollback_tag"))
    return {
        "configured": True,
        "checking": (started and background) or _checking.locked(),
        "update": bool(check.get("update")), "current": check.get("current"), "available": check.get("available"),
        "behind": check.get("behind"), "checked_at": check.get("at"), "check_words": check.get("words"),
        "last": {k: last.get(k) for k in ("at", "action", "outcome", "words")} if last else None,
        "undo": undo,
        # undo puts the update's database copy back only if that update changed the schema: the card says when
        "undo_snapshot_at": last.get("snapshot_at") if undo else None,
        "watching": watching(),
    }


def answer(action: str, runner: Runner, **kwargs: Any) -> dict[str, Any]:
    """The helper's answer for these names when it runs them itself (the contract test's view of ``join``)."""
    if action in READS:
        return {"ok": True, "snapshot": read(action, runner, **kwargs)}
    if action not in ACTIONS:
        return {"ok": False, "error": "unknown action"}
    if not enabled():
        return {"ok": False, "error": NOT_CONFIGURED, "words": "not set up here"}
    ok, why = run(action, runner)
    return {"ok": ok, "accepted": True, "words": ACTIONS[action][0], "why": why}


# ----- the Settings notes, for the watchdog's alert-only rules


def _read_notes_file(folder: Path, now: float) -> set[str] | None:
    """The kinds from a fresh ``health-notes.json``; None when the file is absent, unreadable or stale."""
    data = _read_json(folder / NOTES_FILE)
    if data and now - float(data.get("at") or 0) <= NOTES_FRESH:
        return {str(n.get("kind")) for n in data.get("notes") or [] if isinstance(n, dict)} & set(KINDS)
    return None


def _data_disk_low(folder: Path) -> bool:
    try:
        st = os.statvfs(folder)
        return st.f_bavail * st.f_frsize < DATA_FLOOR
    except OSError:
        return False


def notes(app_db: str | None = None, *, now: float | None = None) -> set[str] | None:
    """The kinds of note the app has now (``health-notes.json`` beside its database), plus ``data_disk_low`` measured
    here. None when nothing can be told (no database named, or no fresh file and the disk is fine)."""
    path = app_db if app_db is not None else os.environ.get("CLEARSTREAM_HELPER_APP_DB", "")
    if not path:
        return None
    folder = Path(path).parent
    now = time.time() if now is None else now
    kinds = _read_notes_file(folder, now)
    if _data_disk_low(folder):
        kinds = (kinds or set()) | {"data_disk_low"}
    return kinds


def app_note(reading: Any, cond: dict[str, Any], *, app_db: str | None = None, now: float | None = None) -> bool | None:
    """The signal ``app_note``: is the note ``cond["kind"]`` up now? (None: can't tell, which a rule reads as fine,
    and never triggers a recovered alert.) When ``health-notes.json`` is absent or stale, only ``data_disk_low`` is
    measured directly here; every other kind returns None even when the data disk is low (#480 review)."""
    kind = cond.get("kind")
    path = app_db if app_db is not None else os.environ.get("CLEARSTREAM_HELPER_APP_DB", "")
    if not path:
        return None
    folder = Path(path).parent
    at = time.time() if now is None else now
    from_file = _read_notes_file(folder, at)
    if kind == "data_disk_low":
        if _data_disk_low(folder):
            return True
        return None if from_file is None else ("data_disk_low" in from_file)
    return None if from_file is None else (kind in from_file)


_TEXTS = {
    "library_held": ("Static: a library drive needs a look",
                     "Static is keeping a library's titles because its drive looks missing or many files went at "
                     "once. Settings says what to check."),
    "downloads_stopped": ("Static: downloads stopped",
                          "Downloads stopped because the downloads disk filled up. They start again by themselves once "
                          "there is room."),
    "downloads_disk_low": ("Static: downloads disk nearly full",
                           "The downloads disk is nearly full, so downloads are paused. Delete something watched, or "
                           "add space."),
    "data_disk_low": ("Static: data disk nearly full",
                      "The disk with Static's database is nearly full. Sign-ins and saves fail once it's full: "
                      "free some space on it."),
    "key_dead": ("Static: a connector key stopped working",
                 "A connector key stopped working (subtitles or artwork). Update it in Settings > Connectors."),
    # Day 34 (app/sourcehealth.py): a source behind Rackett failed 3 times in a row with no success for 30 min, or
    # Rackett's health endpoint failed 2 polls in a row
    "source_failing": ("Static: a search source keeps failing",
                       "A search source behind Rackett keeps failing. Connections shows which one and its last error."),
}
# Day 34: the notes that also say once when they clear (the brief: alert once, every 6 h while failing, one recovered)
_RECOVERED = {
    "source_failing": ("Static: search sources working again",
                       "The search source that kept failing is answering again."),
}
# Alert-only (the helper's "alert"), a 6 h cool-down and 1 an hour: the lead's terms. No names, titles or counts.
NOTE_RULES: list[dict[str, Any]] = [
    {"name": f"note-{kind.replace('_', '-')}", "about": f"the Settings note {kind} is up (app/healthnotes.py)",
     "evidence": "day 31 Headless soak: a full data disk and a stopped download said nothing to anyone",
     "when": [{"signal": "app_note", "kind": kind, "op": "==", "value": True}],
     "checks": 2, "span": 60, "action": "alert", "cooldown": 21600, "per_hour": 1,
     "why": "the note has been up for {minutes} min", "title": title, "alert": text,
     "gave_up_title": title, "gave_up_alert": text,
     **({"recovered_title": _RECOVERED[kind][0], "recovered_alert": _RECOVERED[kind][1]} if kind in _RECOVERED else {})}
    for kind, (title, text) in _TEXTS.items()
]


def join(helper: Any) -> list[str]:
    """Hands these names to clearstream_helper's connector plumbing: the CLEARSTREAM_COMPOSE_FILE gate
    (``not_configured``), a job per press, the caps, an event and a phone alert per press; ``update-check`` answered
    at once as a read; ``app_note`` a signal. A name a core action already has is refused (nothing is redefined).
    Without CLEARSTREAM_SAFE_UPDATE=1 (#404 review S4) the two actions aren't added at all: a press is an unknown
    action, spends no cap and sends no alert; the read still answers ``not_configured``."""
    added = []
    for name, entry in ACTIONS.items() if enabled() else ():
        if name in helper.ACTIONS and name not in helper.CONNECTOR:
            helper.log(f"update action refused: {name}")
            continue
        helper.ACTIONS[name] = entry
        helper.CONNECTOR[name] = run
        added.append(name)
    for name in READS:
        if name not in helper.ACTIONS:
            helper.CONNECTOR_READ[name] = read
            added.append(name)
    helper.SIGNALS["app_note"] = app_note
    return added
