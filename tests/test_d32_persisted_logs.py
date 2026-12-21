"""Day 32: the app's log outlives its container (app/logging_setup.py, scripts/applog.py; docs/OPERATIONS.md
"Persisted logs").

`docker logs` ends at a deploy: a new container is a new log, so the night's tracebacks and 5xx were gone by morning.
The same finished lines now also go to a size-capped, rotated file on the data volume, written by the logging thread
alone (a stalled disk never stalls a request).
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import logging_setup
from app.config import Settings

NAS = Path(__file__).resolve().parents[1]
APPLOG = NAS / "scripts" / "applog.py"


@pytest.fixture(autouse=True)
def _restore_logging():
    yield
    logging_setup.configure_logging("INFO", True)  # no file: closes ours, the next test starts clean


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x]


def test_the_file_has_the_stdout_line_minus_the_path(tmp_path, capsys):
    f = tmp_path / "logs" / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    logging.getLogger("clearstream.access").info(
        "request", extra={"method": "GET", "path": "/api/titles/tt0111161", "_route": "/api/titles/{title_id}",
                          "status": 503, "client": "192.168.1.15", "signed_in": False})
    assert logging_setup.flush_logging()
    out = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")][-1]
    on_disk = _lines(f)[-1]
    assert out["path"] == "/api/titles/tt0111161" and "route" not in out  # stdout is as it was
    assert on_disk.pop("route") == "/api/titles/{title_id}" and "path" not in on_disk
    out.pop("path")
    assert out == on_disk and on_disk["status"] == 503
    # The access line's fields are the ones docs/SECURITY.md allows: no title, name or query, and a route, not a path.
    assert set(on_disk) == {"ts", "level", "logger", "msg", "request_id", "method", "status", "client", "signed_in"}


def test_file_is_private(tmp_path):
    f = tmp_path / "logs" / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    logging.getLogger("t").info("x")
    assert logging_setup.flush_logging()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert stat.S_IMODE(f.parent.stat().st_mode) == 0o700


def test_a_restart_appends_and_does_not_truncate(tmp_path):
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    logging.getLogger("t").info("before the deploy")
    assert logging_setup.flush_logging()
    logging_setup.configure_logging("INFO", True, log_file=f)  # the next container
    logging.getLogger("t").info("after the deploy")
    assert logging_setup.flush_logging()
    assert [r["msg"] for r in _lines(f)] == ["before the deploy", "after the deploy"]


def test_size_is_capped_by_rotation(tmp_path):
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f, file_max_bytes=2000, file_backups=2)
    for i in range(300):
        logging.getLogger("t").info("line %d %s", i, "x" * 50)
    assert logging_setup.flush_logging()
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["app.log", "app.log.1", "app.log.2"]  # the oldest rotated copy was dropped
    assert sum(p.stat().st_size for p in tmp_path.iterdir()) <= 3 * 2200
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in tmp_path.iterdir())
    assert _lines(f)[-1]["msg"].startswith("line 299 ")  # the newest line is in the current file


def _fresh_logger_line(f: Path, **extra) -> dict:
    logging.getLogger("clearstream.test").info("event", extra=extra)
    assert logging_setup.flush_logging()
    return _lines(f)[-1]


def test_keys_that_name_a_person_a_title_or_a_download_never_reach_the_file(tmp_path):
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    line = _fresh_logger_line(
        f, username="zelda", user="zelda", account="zelda", title="tt0111161", identity="tt0111161:movie",
        hash="a" * 8, info_hash="0123456789abcdef0123456789abcdef01234567", session="aabbccddeeff001122334455",
        sid="x", file="Some Film (2001).mkv", path="/downloads/Some Film (2001).mkv",
        query="some film", media_id=7, status="ok")
    assert "media_id" not in line and line["status"] == "ok"  # a media id joins to a viewing history; the status stays
    assert not (set(line) & logging_setup.PERSISTED_DROPPED_KEYS), line


def test_a_hash_or_session_id_inside_a_text_never_reaches_the_file(tmp_path):
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    h, sid = "0123456789abcdef0123456789abcdef01234567", "aabbccddeeff001122334455"
    logging.getLogger("clearstream.test").warning(f"gone {h} and {sid}", extra={"reason": f"no {h}", "n": 3})
    assert logging_setup.flush_logging()
    text = f.read_text()
    assert h not in text and sid not in text and "gone {id} and {id}" in text and _lines(f)[-1]["n"] == 3


def test_the_request_id_survives_the_scrub(tmp_path):
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    token = logging_setup.request_id_var.set("0123456789abcdef0123456789abcdef")  # 32 hex, a uuid4().hex
    try:
        assert _fresh_logger_line(f)["request_id"] == "0123456789abcdef0123456789abcdef"
    finally:
        logging_setup.request_id_var.reset(token)


def test_the_artwork_lookup_line_has_no_title_in_the_file(tmp_path):
    """app/artsource.py logs ``title=<identity>`` when a lookup fails; stdout keeps it, the file never does."""
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    logging.getLogger("clearstream.artsource").info("artwork lookup failed", extra={"title": "tt0111161:movie", "error": "Timeout"})
    assert logging_setup.flush_logging()
    assert "tt0111161" not in f.read_text() and _lines(f)[-1]["error"] == "Timeout"


@pytest.fixture
def logged_client(make_client, settings):
    return make_client(settings.model_copy(update={"log_json": True, "log_level": "INFO"}))


def test_a_real_access_line_names_the_route_not_the_path(logged_client, settings, tmp_path):
    from tests.conftest import login

    login(logged_client)
    logged_client.get("/api/admin/accounts/zelda-secret-name")
    logged_client.get("/api/media/987654/health")
    logged_client.get("/hls/aabbccddeeff001122334455/segment-7.ts")  # no route: its first segment only
    logged_client.get("/api/auth/session?playback_token=SECRET-TOKEN-VALUE")
    assert logging_setup.flush_logging()
    f = settings.log_file_path
    text = f.read_text()
    for secret in ("zelda-secret-name", "987654", "aabbccddeeff001122334455", "segment-7", "SECRET-TOKEN-VALUE"):
        assert secret not in text, secret
    routes = {r.get("route") for r in _lines(f) if r.get("msg") == "request"}
    assert {"/api/admin/accounts/{username}", "/api/media/{media_id}/health", "/hls/{…}"} <= routes, routes
    assert all("path" not in r for r in _lines(f))
    assert all(r.get("client") for r in _lines(f) if r.get("msg") == "request")  # the address is kept: 7 days


def test_a_stalled_data_disk_never_holds_stdout(tmp_path, capsys):
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    import threading

    gate = threading.Event()

    class Stalled:
        def write(self, text):
            gate.wait(10)

        def seek(self, *a):
            return 0

        def tell(self):
            return 0

        def flush(self):
            pass

        def close(self):
            pass

    logging_setup._file_handler.stream = Stalled()
    logging.getLogger("t").info("file writer is now stuck")
    for i in range(50):
        logging.getLogger("t").info("while stuck %d", i)
    # The stdout listener is another thread; under a loaded runner it can take seconds to get 50 lines out. Poll once a
    # second (the repo's timing lint bans shorter waits) up to 30 s, and keep what was read each time.
    deadline = time.monotonic() + 30
    seen = ""
    while True:
        seen += capsys.readouterr().out
        if "while stuck 49" in seen or time.monotonic() >= deadline:
            break
        time.sleep(1)
    gate.set()
    assert "while stuck 49" in seen  # stdout kept going while the file's thread waited on the disk
    assert logging_setup.flush_logging(5)


def test_a_full_file_queue_drops_its_lines_and_never_blocks(tmp_path):
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    handler = logging_setup._FileQueueHandler(logging_setup.queue.Queue(1))
    handler.setFormatter(logging_setup.PersistedFormatter())
    before = logging_setup._FileQueueHandler.dropped
    for _ in range(3):
        handler.handle(logging.makeLogRecord({"msg": "x", "levelno": 20, "levelname": "INFO"}))
    assert logging_setup._FileQueueHandler.dropped == before + 2


def test_a_new_utc_day_starts_a_new_file_and_old_days_are_deleted(tmp_path):
    f = tmp_path / "app.log"
    now = datetime.now(timezone.utc)
    logging_setup.configure_logging("INFO", True, log_file=f, file_keep_days=7)
    h = logging_setup._file_handler

    def at(when: datetime, msg: str) -> None:
        rec = logging.makeLogRecord({"msg": msg, "levelno": 20, "levelname": "INFO", "created": when.timestamp()})
        h.handle(rec)

    at(now - timedelta(days=2), "two days ago")
    at(now - timedelta(days=1), "yesterday")
    at(now, "today")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["app.log", "app.log.1", "app.log.2"]
    assert f.read_text().strip() == "today" and (tmp_path / "app.log.1").read_text().strip() == "yesterday"
    # A day's file older than the cap goes at the next rotation, whatever the count.
    old = (tmp_path / "app.log.2")
    import os

    os.utime(old, (now.timestamp() - 8 * 86400,) * 2)
    h.prune()
    assert not old.exists() and (tmp_path / "app.log.1").exists()


def test_a_file_left_by_an_earlier_day_starts_a_new_one_at_its_first_line(tmp_path):
    import os

    f = tmp_path / "app.log"
    f.write_text("from the deploy before\n")
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).timestamp()
    os.utime(f, (yesterday, yesterday))
    logging_setup.configure_logging("INFO", True, log_file=f)
    logging.getLogger("t").info("first line of today")
    assert logging_setup.flush_logging()
    assert (tmp_path / "app.log.1").read_text() == "from the deploy before\n"
    assert [r["msg"] for r in _lines(f)] == ["first line of today"]


def test_an_existing_logs_folder_is_made_private(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    logging_setup.configure_logging("INFO", True, log_file=folder / "app.log")
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_an_existing_custom_log_folder_is_made_private_too(tmp_path):
    folder = tmp_path / "my-own-folder"  # a custom CLEARSTREAM_LOG_DIR, not named "logs"
    folder.mkdir()
    folder.chmod(0o755)
    logging_setup.configure_logging("INFO", True, log_file=folder / "app.log")
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_a_folder_that_cant_be_tightened_still_logs_and_says_so_once(tmp_path, capsys, monkeypatch):
    folder = tmp_path / "shared"  # writable, but not ours to chmod (a group-writable host folder, CIFS, NFS)
    folder.mkdir()
    real = Path.chmod

    def chmod(self, mode, *a, **kw):
        if self == folder:
            raise PermissionError(1, "Operation not permitted")
        return real(self, mode, *a, **kw)

    monkeypatch.setattr(Path, "chmod", chmod)
    logging_setup.configure_logging("INFO", True, log_file=folder / "app.log")
    logging.getLogger("t").info("still logging")
    assert logging_setup.flush_logging()
    assert logging_setup.log_file_note() is None  # the file is on
    assert any(r["msg"] == "still logging" for r in _lines(folder / "app.log"))
    warns = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    warns = [w for w in warns if w.get("msg") == "log folder not made private"]
    assert len(warns) == 1 and warns[0]["level"] == "WARNING" and warns[0]["error"] == "PermissionError"


def test_a_media_id_and_ffmpeg_stderr_never_reach_the_file_but_stay_on_stdout(tmp_path, capsys):
    """A line logged inside a request shares its request_id with the access line (the client address): a media id there
    would join to a viewing history. ffmpeg's stderr often names its input file."""
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    log = logging.getLogger("clearstream.playback")
    log.info("start", extra={"media_id": 4711, "media": "Some Film", "media_ids": [1, 2], "stderr": "Input #0, /films/a.mkv",
                             "status": 200})
    log.warning("again", extra={"media_id": 9, "stderr": "x"})
    assert logging_setup.flush_logging()
    for key in ("media_id", "media", "media_ids", "stderr"):
        assert all(key not in r for r in _lines(f)), key
    text = f.read_text()
    assert "4711" not in text and "Some Film" not in text and "a.mkv" not in text
    assert _lines(f)[0]["status"] == 200 and _lines(f)[0]["request_id"]
    out = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    assert out[0]["media_id"] == 4711 and out[0]["stderr"].endswith("a.mkv")  # stdout keeps them


def test_an_unmatched_single_segment_path_is_not_kept_as_typed(logged_client, settings):
    logged_client.get("/some-name-a-person-typed")
    logged_client.get("/probe/some-name/deeper")
    assert logging_setup.flush_logging()
    text = settings.log_file_path.read_text()
    assert "some-name" not in text and "typed" not in text
    routes = {r.get("route") for r in _lines(settings.log_file_path) if r.get("msg") == "request"}
    assert {"/{…}", "/probe/{…}"} <= routes, routes


def test_an_unwritable_log_file_is_said_once_and_the_administrator_sees_it(tmp_path, capsys):
    import os

    if os.geteuid() == 0:
        pytest.skip("root can write a read-only file")
    f = tmp_path / "app.log"
    f.write_text("")
    f.chmod(0o400)  # a root-owned app.log, as a first run as root leaves it
    logging_setup.configure_logging("INFO", True, log_file=f)
    out = capsys.readouterr().out
    assert out.count('"msg": "log file off"') == 1 and '"level": "WARNING"' in out
    assert logging_setup.log_file_note() == "PermissionError"
    logging_setup.configure_logging("INFO", True, log_file=tmp_path / "ok" / "app.log")
    assert logging_setup.log_file_note() is None


def test_status_tells_only_the_administrator_that_the_log_file_is_off(make_client, settings, monkeypatch):
    from tests.conftest import login

    c = make_client(settings)
    login(c)
    monkeypatch.setattr("app.routers.system.log_file_note", lambda: "PermissionError")
    assert c.get("/api/system/status").json()["log_file_off"] == "PermissionError"
    assert c.post("/api/auth/logout").status_code in (200, 204)


def test_an_unwritable_folder_never_stops_the_site(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("not a folder")
    logging_setup.configure_logging("INFO", True, log_file=blocker / "logs" / "app.log")  # a file where a folder goes
    logging.getLogger("t").info("still logging")
    assert logging_setup.flush_logging()
    out = capsys.readouterr().out
    assert '"msg": "log file off"' in out and "still logging" in out
    assert "NotADirectoryError" in out and str(tmp_path) not in out  # the class and errno, never a path


def test_a_failed_write_drops_the_line_quietly(tmp_path, capsys):
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    before = logging_setup._FileHandler.failed

    class FullDisk:
        def write(self, text):
            raise OSError(28, "No space left on device")

        def seek(self, *a):
            return 0

        def tell(self):
            return 0

        def flush(self):
            pass

        def close(self):
            pass

    logging_setup._file_handler.stream = FullDisk()
    logging.getLogger("t").info("disk full")
    assert logging_setup.flush_logging()
    cap = capsys.readouterr()
    assert "disk full" in cap.out and "Traceback" not in cap.err
    assert logging_setup._FileHandler.failed == before + 1


def test_uvicorn_errors_reach_the_file_only(tmp_path, capsys, monkeypatch):
    f = tmp_path / "app.log"
    logging_setup.configure_logging("INFO", True, log_file=f)
    monkeypatch.setattr(logging.getLogger("uvicorn.error"), "propagate", False)  # as uvicorn's own logging config has it
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logging.getLogger("uvicorn.error").error("Exception in ASGI application", exc_info=True)
    assert logging_setup.flush_logging()
    rec = _lines(f)[-1]
    assert rec["logger"] == "uvicorn.error" and "RuntimeError: boom" in rec["exc"]
    assert len([r for r in _lines(f) if r["logger"] == "uvicorn.error"]) == 1
    assert "Exception in ASGI application" not in capsys.readouterr().out  # uvicorn's own handler prints that one


def test_no_file_means_no_uvicorn_tap(tmp_path):
    logging_setup.configure_logging("INFO", True)
    assert logging_setup._file_handler is None and logging_setup._uvicorn_tap is None
    assert not any(isinstance(h, logging_setup._QueueHandler) for h in logging.getLogger("uvicorn.error").handlers)


def test_settings_default_path_and_opt_out(tmp_path):
    s = Settings(data_dir=tmp_path, _env_file=None)
    assert s.log_file_path == tmp_path / "logs" / "app.log"
    assert s.log_file_mb * (s.log_file_count + 1) == 200  # the size backstop, in MB
    assert s.log_file_days == 7  # the age cap: docs say "7 days"
    assert Settings(data_dir=tmp_path, log_to_file=False, _env_file=None).log_file_path is None
    assert Settings(data_dir=tmp_path, log_dir=tmp_path / "elsewhere", _env_file=None).log_file_path == \
        tmp_path / "elsewhere" / "app.log"
    assert Settings(data_dir=tmp_path, log_dir="", _env_file=None).log_file_path == tmp_path / "logs" / "app.log"


def test_env_opt_out(tmp_path, monkeypatch):
    monkeypatch.setenv("CLEARSTREAM_LOG_TO_FILE", "false")
    assert Settings(data_dir=tmp_path, _env_file=None).log_file_path is None


def test_default_compose_keeps_the_log_on_a_volume():
    """The default stack mounts the data folder the log lives in, and doesn't switch the file off."""
    compose = (NAS / "docker-compose.yml").read_text()
    assert "${DATA_ROOT:-./volumes/data}:/data" in compose
    assert "CLEARSTREAM_LOG_TO_FILE" not in compose


# --- scripts/applog.py: reading last night's log ---------------------------------------------------------------
def _write_logs(folder: Path, now: datetime) -> None:
    folder.mkdir()

    def rec(minutes_ago: int, **kw):
        return json.dumps({"ts": (now - timedelta(minutes=minutes_ago)).isoformat(), "level": "INFO",
                           "logger": "clearstream.access", "msg": "request", **kw})

    (folder / "app.log.1").write_text(rec(600, status=200, path="/a") + "\n")
    (folder / "app.log").write_text("\n".join([
        rec(300, status=502, path="/b"),
        json.dumps({"ts": (now - timedelta(minutes=200)).isoformat(), "level": "ERROR", "logger": "x", "msg": "bad",
                    "exc": "Traceback ..."}),
        rec(10, status=200, path="/c"),
        "INFO:     plain uvicorn line",
    ]) + "\n")


def _applog(folder: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(APPLOG), "--dir", str(folder), *args],
        capture_output=True, text=True, timeout=30, check=False)


def test_applog_reads_rotated_files_oldest_first_and_filters(tmp_path):
    now = datetime.now(timezone.utc)
    _write_logs(tmp_path / "logs", now)
    d = tmp_path / "logs"
    assert [json.loads(x)["path"] for x in _applog(d, "--status", "200").stdout.splitlines()] == ["/a", "/b", "/c"]
    assert [json.loads(x)["path"] for x in _applog(d, "--status", "500").stdout.splitlines()] == ["/b"]
    assert len(_applog(d, "--tracebacks").stdout.splitlines()) == 1
    assert [json.loads(x)["path"] for x in _applog(d, "--since", "6h", "--until", "4h").stdout.splitlines()] == ["/b"]
    assert _applog(d, "--level", "ERROR", "--count").stdout.strip() == "1"
    assert _applog(d, "--tail", "1").stdout.strip() == "INFO:     plain uvicorn line"
    assert _applog(d, "--grep", "/zzz").returncode == 1  # nothing matched


def test_applog_rejects_a_negative_tail_and_strips_control_characters(tmp_path):
    d = tmp_path / "logs"
    d.mkdir()
    (d / "app.log").write_text("plain \x1b[31mred\x07 text\n")
    r = _applog(d, "--tail", "-3")
    assert r.returncode == 2 and "--tail" in r.stderr
    out = _applog(d).stdout
    assert "\x1b" not in out and "\x07" not in out and "plain ?[31mred? text" in out


def test_applog_needs_a_log(tmp_path):
    r = _applog(tmp_path)
    assert r.returncode == 2 and "no app.log" in r.stderr
