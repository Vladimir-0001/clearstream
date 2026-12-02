"""CI lint: no blocking database or filesystem call directly inside an ``async def`` under app/.

On the NAS the root disk stalls for seconds and /cache is an ntfs-3g FUSE mount, so one ``stat`` or
``BEGIN IMMEDIATE`` on the event loop froze every request, other viewers' HLS segments included (round-2
audit #2 and #9: 6.3 s and 7.4 s freezes). Such calls belong in ``asyncio.to_thread``/``jobs.run`` or a plain
``def`` route (FastAPI runs those in its thread pool). Calls inside a nested ``def``/``lambda`` are fine: that
is the function handed to a thread.

ALLOWED lists the known offenders by owner. It may only shrink: when you fix one, delete its line (the second
test fails on a stale entry so the list can't rot). Don't add lines; fix the call. See docs/PERFORMANCE.md.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"

# Module-level functions that block on the disk or the database.
BLOCKING_FUNCS = {
    "open", "sqlite3.connect", "time.sleep",
    "os.stat", "os.lstat", "os.statvfs", "os.replace", "os.rename", "os.remove", "os.unlink", "os.utime",
    "os.scandir", "os.listdir", "os.makedirs", "os.mkdir", "os.rmdir", "os.walk", "os.fsync", "os.truncate",
    "os.path.exists", "os.path.isfile", "os.path.isdir", "os.path.getsize", "os.path.getmtime",
    "shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.copytree", "shutil.move", "shutil.rmtree",
    "shutil.disk_usage", "tempfile.mkstemp", "tempfile.mkdtemp",
    "subprocess.run", "subprocess.check_output", "subprocess.check_call", "subprocess.call",
}
# Path methods that touch the disk (names unusual enough on other types to keep false positives rare;
# not ``touch``, which HLS sessions use for their keep-alive).
BLOCKING_METHODS = {
    "stat", "lstat", "is_file", "is_dir", "exists", "unlink", "mkdir", "rmdir", "iterdir", "rglob",
    "read_bytes", "read_text", "write_bytes", "write_text", "resolve", "samefile",
}
# Database methods that borrow a pooled connection (and so can wait on the disk or another writer's lock).
DB_METHODS = {"connect", "get_setting", "set_setting", "ping", "initialize"}

# (file, enclosing async function, call) -> owner. Shrink only.
ALLOWED: dict[tuple[str, str, str], str] = {
    ("app/main.py", "create_app.lifespan", "<path>.mkdir"): "lead: startup, before the app serves",
    ("app/main.py", "create_app.lifespan", "app_state.db.initialize"): "lead: startup, before the app serves",
    ("app/readyahead.py", "ReadyAhead.forget", "self.state.db.connect"): "downloads",
    ("app/readyahead.py", "ReadyAhead.run_once", "self.state.db.connect"): "downloads",
    ("app/readyahead.py", "ReadyAhead._fill", "self.state.db.connect"): "downloads",
    ("app/readyahead.py", "ReadyAhead.candidates", "self.state.db.connect"): "downloads",
    ("app/trickplay.py", "Renderer._chunk", "<path>.unlink"): "streaming",
    ("app/trickplay.py", "Renderer._chunk", "<path>.is_file"): "streaming",
    ("app/trickplay.py", "Renderer._chunk", "shutil.copyfile"): "streaming",
    ("app/trickplay.py", "Renderer._chunk", "<path>.write_text"): "streaming",
    ("app/trickplay.py", "Renderer.render", "<path>.mkdir"): "streaming",
    ("app/trickplay.py", "Renderer.render", "<path>.exists"): "streaming",
    ("app/trickplay.py", "Renderer.render", "shutil.rmtree"): "streaming",
    ("app/trickplay.py", "Renderer.render", "<path>.is_file"): "streaming",
    ("app/trickplay.py", "Renderer.render", "<path>.write_text"): "streaming",
}


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = dotted(node.value)
        return f"{inner}.{node.attr}" if inner else node.attr
    if isinstance(node, ast.Call):
        return dotted(node.func) + "()"
    return ""


def blocking(call: ast.Call) -> str | None:
    name = dotted(call.func)
    if name in BLOCKING_FUNCS:
        return name
    if isinstance(call.func, ast.Attribute):
        attr = call.func.attr
        owner = dotted(call.func.value)
        if attr in DB_METHODS and (owner == "db" or owner.endswith(".db") or owner.endswith("_db")):
            return f"{owner}.{attr}"
        if attr in BLOCKING_METHODS and owner not in {"asyncio", "self._slots"}:
            return f"<path>.{attr}"
    return None


class Finder(ast.NodeVisitor):
    def __init__(self, rel: str) -> None:
        self.rel, self.stack, self.found = rel, [], []  # type: ignore[var-annotated]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.stack.append((node.name, False))
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.stack.append((node.name, False))
        self.generic_visit(node)
        self.stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.stack.append((node.name, True))
        self.generic_visit(node)
        self.stack.pop()

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.stack.append(("<lambda>", False))
        self.generic_visit(node)
        self.stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        if self.stack and self.stack[-1][1]:
            what = blocking(node)
            if what:
                where = ".".join(name for name, _ in self.stack)
                self.found.append((self.rel, where, what, node.lineno))
        self.generic_visit(node)


def scan() -> list[tuple[str, str, str, int]]:
    found = []
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP.parent).as_posix()
        finder = Finder(rel)
        finder.visit(ast.parse(path.read_text(), filename=rel))
        found += finder.found
    return found


def test_no_blocking_calls_inside_async_def() -> None:
    new = [f"{rel}:{line} {where}() calls {what}" for rel, where, what, line in scan()
           if (rel, where, what) not in ALLOWED]
    assert not new, ("Blocking call on the event loop; wrap it in asyncio.to_thread (or jobs.run), or make the "
                     "route a plain def:\n  " + "\n  ".join(new))


def test_allowlist_only_names_offenders_that_still_exist() -> None:
    present = {(rel, where, what) for rel, where, what, _line in scan()}
    stale = [f"{key} ({owner})" for key, owner in ALLOWED.items() if key not in present]
    assert not stale, "Fixed: delete these lines from ALLOWED:\n  " + "\n  ".join(stale)


def test_the_lint_catches_the_audited_patterns() -> None:
    sample = '''
async def handler(state, path):
    with state.db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
    path.is_file()
    os.replace(a, b)
    def worker():
        return path.stat()  # fine: handed to a thread
    await asyncio.to_thread(path.stat)  # fine: not called here
    await asyncio.to_thread(lambda: open(path).read())  # fine
'''
    finder = Finder("sample.py")
    finder.visit(ast.parse(sample))
    assert [(where, what) for _rel, where, what, _line in finder.found] == [
        ("handler", "state.db.connect"), ("handler", "<path>.is_file"), ("handler", "os.replace")]
