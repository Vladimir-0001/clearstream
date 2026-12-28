"""Legal hold mode (docs/SECURITY.md "Legal hold mode"): with CLEARSTREAM_LEGAL_HOLD on, no log or record is deleted
on a timer; with it off, every path behaves as before. Render-free: temporary folders and databases only, never the
real /dev/shm or the host's state folder.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import health, legalhold, logging_setup
from app.config import Settings
from app.db import Database
from app.routers import torrents
from app.security import AuthService
from app.smartget import LINE_DAYS, SmartGet

ROOT = Path(__file__).parents[1]
DAY = 86400.0


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@pytest.fixture(params=[True, False], ids=["hold", "no-hold"])
def hold(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool:
    if request.param:
        monkeypatch.setenv(legalhold.ENV, "1")
    else:
        monkeypatch.delenv(legalhold.ENV, raising=False)
    return bool(request.param)


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", "y", "t", "0", "false", "no", "off", ""])
def test_the_flag_parses_like_settings(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(legalhold.ENV, value)
    try:
        expected = Settings().legal_hold
    except ValueError:  # pydantic's ValidationError: it refuses the word: the module must not read it as on either
        expected = False
    assert legalhold.active() is expected


def test_stray_spaces_err_on_the_side_of_the_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """A compose value with spaces around it still holds (pydantic would refuse it): the safe side for a hold."""
    monkeypatch.setenv(legalhold.ENV, " 1 ")
    assert legalhold.active() is True


def test_the_flag_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(legalhold.ENV, raising=False)
    assert legalhold.active() is False
    assert Settings().legal_hold is False


# ---------------------------------------------------------------- set_aside


def test_set_aside_moves_under_the_hold_and_deletes_without_it(tmp_path: Path, hold: bool) -> None:
    first = tmp_path / "abc.json"
    first.write_text("one")
    out = legalhold.set_aside(first)
    assert not first.exists()
    if hold:
        assert out is not None and out.parent == tmp_path / legalhold.FOLDER and out.read_text() == "one"
        first.write_text("two")  # the same name again in the same second: a second copy, never an overwrite
        again = legalhold.set_aside(first)
        assert again is not None and again != out and again.read_text() == "two" and out.read_text() == "one"
        assert oct((tmp_path / legalhold.FOLDER).stat().st_mode & 0o777) == "0o700"
    else:
        assert out is None and not (tmp_path / legalhold.FOLDER).exists()
    assert legalhold.set_aside(tmp_path / "missing.json") is None  # already gone: no error either way


# ---------------------------------------------------------------- the persisted app log


def _handler(path: Path, **kwargs: Any) -> logging_setup._FileHandler:
    return logging_setup._FileHandler(path, maxBytes=kwargs.pop("maxBytes", 0), backupCount=2, delay=True, **kwargs)


def test_log_prune_keeps_old_files_only_under_the_hold(tmp_path: Path, hold: bool) -> None:
    log = tmp_path / "app.log"
    old = time.time() - 30 * DAY
    for n in (1, 2, 3):
        (tmp_path / f"app.log.{n}").write_text(f"day {n}\n")
        os.utime(tmp_path / f"app.log.{n}", (old, old))
    handler = _handler(log, keep_days=7)  # __init__ prunes
    handler.prune()
    handler.close()
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == (["app.log.1", "app.log.2", "app.log.3"] if hold else [])


def test_log_rollover_keeps_every_file_only_under_the_hold(tmp_path: Path, hold: bool) -> None:
    log = tmp_path / "app.log"
    handler = _handler(log, keep_days=7)
    for n in range(5):  # five rollovers with backupCount=2: the stock handler keeps two
        log.write_text(f"generation {n}\n")
        handler.doRollover()
    handler.close()
    rotated = sorted((p for p in tmp_path.iterdir() if p.suffix[1:].isdigit()), key=lambda p: int(p.suffix[1:]))
    if hold:
        # every generation, newest at .1 (scripts/applog.py reads them in that order)
        assert [p.read_text() for p in rotated] == [f"generation {n}\n" for n in (4, 3, 2, 1, 0)]
    else:
        assert [p.read_text() for p in rotated] == ["generation 4\n", "generation 3\n"]


# ---------------------------------------------------------------- retention deletes


@pytest.fixture
def db(settings: Settings) -> Database:
    database = Database(settings.db_path)
    database.initialize(settings.admin_username)
    return database


def test_player_starts_keep_old_rows_only_under_the_hold(db: Database, hold: bool) -> None:
    now = time.time()
    with db.connect() as conn:
        conn.execute("INSERT INTO player_starts(username, device, at, start_first_ms) VALUES('ann','tv',?,100)",
                     (now - 400 * DAY,))
    assert health.record_start(db, "ann", "tv", {"start_first_ms": 200}, now=now)
    with db.connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM player_starts").fetchone()[0]
    assert count == (2 if hold else 1)


def test_expired_sessions_stay_only_under_the_hold(settings: Settings, db: Database, hold: bool) -> None:
    auth = AuthService(settings, db)
    token, _ = auth.create_session(settings.admin_username)
    with db.connect() as conn:
        conn.execute("UPDATE sessions SET expires_at = ?", (time.time() - DAY,))
    assert auth.get_session(token) is None  # expired either way: keeping the row changes no answer
    auth.create_session(settings.admin_username)  # the sign-in that used to sweep expired rows
    with db.connect() as conn:
        expired = conn.execute("SELECT COUNT(*) FROM sessions WHERE expires_at < ?", (time.time(),)).fetchone()[0]
    assert expired == (1 if hold else 0)
    assert auth.get_session(token) is None


def test_smart_grabs_keep_old_rows_only_under_the_hold(db: Database, hold: bool) -> None:
    smart = SmartGet.__new__(SmartGet)
    smart.state = SimpleNamespace(db=db)
    with db.connect() as conn:
        conn.execute("INSERT INTO smart_grabs(username, title_id, season, episodes, created_at) VALUES('ann','t',1,1,?)",
                     (time.time() - (LINE_DAYS + 5) * DAY,))
    smart._record("ann", "t", 1, 2, 1, None)
    with db.connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM smart_grabs").fetchone()[0]
    assert count == (2 if hold else 1)
    assert smart.grabs_since("ann", time.time() - DAY) == 1  # the count is bounded by time either way


def test_hide_audit_rows_stay_only_under_the_hold(db: Database, hold: bool) -> None:
    now = time.time()
    with db.connect() as conn:
        for detail in ("a", "a", "b"):
            conn.execute("INSERT INTO audit(created_at, username, action, target, detail) VALUES(?,?,?,?,?)",
                         (now - 400 * DAY, "ann", torrents.HIDE_ACTIONS[0], "x", detail))
    torrents._prune_hides(db, now - DAY, [])
    with db.connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
    assert count == (3 if hold else 2)  # off the hold: each hide's latest row stays, the older "a" goes


def _guarded(tree: ast.AST, needle: str) -> bool:
    """Every call whose SQL string contains ``needle`` sits inside ``if not legalhold.active():``."""
    found = False
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and ast.unparse(node.test) == "not legalhold.active()":
            for inner in ast.walk(node):
                if isinstance(inner, ast.Constant) and isinstance(inner.value, str) and needle in inner.value:
                    found = True
    total = sum(1 for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                and needle in n.value)
    return found and total == 1


def test_recommendation_feedback_delete_is_guarded() -> None:
    """The slate writer needs a catalog and providers to run; its one timed delete is checked in the source."""
    tree = ast.parse((ROOT / "app/recommend.py").read_text())
    assert _guarded(tree, "DELETE FROM recommendation_feedback WHERE username=? AND dismissed=0 AND shown_at<?")


# ---------------------------------------------------------------- host scripts


def test_beta_prune_keeps_logs_and_ledger_under_the_hold(tmp_path: Path, hold: bool,
                                                         monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    prune = _load("beta_prune_hold", ROOT / "scripts/beta/prune.py")
    monkeypatch.setattr(prune, "LEGAL_HOLD_MARKER", tmp_path / "no-marker")
    state = tmp_path / "beta"
    (state / "logs").mkdir(parents=True)
    old_log = state / "logs" / "beta-1111111.log"
    old_log.write_text("x")
    old = time.time() - 90 * DAY
    os.utime(old_log, (old, old))
    monkeypatch.setattr(prune, "STATE", state)
    monkeypatch.setattr(prune, "_current", lambda: set())
    calls: list[tuple[str, ...]] = []

    def docker(*args: str) -> SimpleNamespace:
        calls.append(args)
        out = "clearstream-nas:beta-1111111 sha256:1111aaaa\n" if args[:2] == ("image", "ls") else ""
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    monkeypatch.setattr(prune, "_docker", docker)
    assert prune.main(["--days", "30"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["legal_hold"] is hold
    assert old_log.exists() is hold
    assert report["files"] == ([] if hold else [old_log.name])
    removing = [c[0] for c in calls if c[0] in ("rmi", "builder")]  # the old beta image and the build cache
    if hold:
        assert removing == [] and report["images"] == [] and report["build_cache"] == "held"
        assert report["held_images"] == ["clearstream-nas:beta-1111111"]
    else:
        assert removing == ["rmi", "builder"] and report["images"] == ["clearstream-nas:beta-1111111"]


def test_beta_prune_marker_file_turns_the_hold_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(legalhold.ENV, raising=False)
    prune = _load("beta_prune_marker", ROOT / "scripts/beta/prune.py")
    marker = tmp_path / "ACTIVE"
    monkeypatch.setattr(prune, "LEGAL_HOLD_MARKER", marker)
    assert prune.legal_hold() is False
    marker.write_text("")
    assert prune.legal_hold() is True


def test_safe_update_keeps_every_db_snapshot_under_the_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    update = _load("safe_update_hold", ROOT / "deployment/safe-update.py")
    monkeypatch.delenv(legalhold.ENV, raising=False)
    monkeypatch.setattr(update, "LEGAL_HOLD_MARKER", tmp_path / "ACTIVE")
    assert update.legal_hold() is False
    (tmp_path / "ACTIVE").write_text("")
    assert update.legal_hold() is True
    monkeypatch.setattr(update, "LEGAL_HOLD_MARKER", tmp_path / "no-marker")
    monkeypatch.setenv(legalhold.ENV, "1")
    assert update.legal_hold() is True
    # the snapshot script's cleanup: keep 0 (the hold) removes nothing, keep 2 leaves two
    tail = update.SNAPSHOT_SCRIPT.split("shape = re.compile", 1)[1].split("\nprint(", 1)[0]
    for keep, left in ((0, 5), (2, 2)):
        data = tmp_path / f"data-{keep}"
        data.mkdir()
        for n in range(5):
            (data / f"clearstream.sqlite3.before-update-2026120{n}T000000Z").write_text("")
        scope: dict[str, Any] = {"os": os, "DATA": str(data), "needed": [], "keep": keep}
        exec("import re\nshape = re.compile" + tail, scope)  # noqa: S102 - the script's own cleanup lines
        assert len(list(data.iterdir())) == left
