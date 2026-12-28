"""Clearstream's fuzz engine (day 31; docs/FUZZING.md). Standard library only: no new dependency in CI or the image.

A harness is a function of ``bytes`` registered with ``@harness``. The engine feeds it seeds, then mutations of the
inputs that reached new code, and records every input that broke one of Clearstream's invariants:

- **CI mode** (``mode="ci"``): a fixed seed and a fixed number of runs. Same code, same seed, same answer, on any
  host and under any load: nothing here reads the clock to decide what to run (docs/CI.md "The timing lint").
- **deep mode** (``mode="deep"``): runs until a wall-clock budget is spent, keeps the corpus it grew on disk and
  starts from it the next night (``scripts/fuzz/deep.sh`` on the Jetson).

Coverage guidance: ``sys.settrace`` records the line-to-line edges taken inside the harness's ``targets`` (app files);
an input that adds an edge joins the corpus. Structured harnesses (the HTTP API, the state machines) read their input
through ``Choices``, so the same mutations and the same minimiser work on programs as on bytes.

A finding is any exception out of a harness except ``Reject`` (the harness's "not interesting, skip"). Its signature,
the exception type and the innermost frame inside the app (or the harness when the app has none), dedupes it; the
minimiser then shrinks the input while the signature holds, and the result is written as a reproducer that
``tests/test_security_fuzz.py`` replays forever after (``tests/fuzz/regressions/``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import random
import resource
import signal
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

FUZZ = Path(__file__).resolve().parent
NAS = FUZZ.parents[1]
APP = str(NAS / "app") + os.sep
CORPUS = FUZZ / "corpus"
REGRESSIONS = FUZZ / "regressions"
DICTIONARY = FUZZ / "dictionary.txt"


class Reject(Exception):
    """Raised by a harness for an input it doesn't judge (a decoder refused it cleanly): not a finding."""


class Violation(AssertionError):
    """An invariant broke. ``kind`` names which (``5xx``, ``traceback``, ``cross-account``, ``outside-root`` …)."""

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind


class Hang(Exception):
    """One run took longer than the harness's ``deadline`` (deep mode's watchdog, or measured after the run)."""


@dataclasses.dataclass
class Harness:
    name: str
    func: Callable[[bytes], Any]
    targets: tuple[str, ...]  # app-relative paths whose edges guide the search ("app/releases.py", "app/providers/")
    tokens: tuple[bytes, ...] = ()  # the harness's own dictionary words, beside dictionary.txt's
    deadline: float = 10.0  # seconds one run may take before it is a Hang
    max_len: int = 4096  # inputs are cut to this many bytes
    setup: Callable[[], Any] | None = None  # once per process, before the first run (an app, a temp folder)
    teardown: Callable[[], Any] | None = None
    ci_runs: int = 400  # CI mode's runs (fixed: the same work on every host)
    needs: Callable[[], str | None] | None = None  # why the harness can't run here (no ffmpeg), or None
    memory_mb: float = 1024.0  # how much more this process may map while fuzzing (``memory_cap``)

    def seeds(self) -> list[bytes]:
        folder = CORPUS / self.name
        files = sorted(folder.iterdir()) if folder.is_dir() else []
        return [f.read_bytes()[: self.max_len] for f in files if f.is_file() and not f.name.startswith(".")] or [b""]


REGISTRY: dict[str, Harness] = {}


def harness(name: str, *, targets: Iterable[str], **kw: Any) -> Callable[[Callable[[bytes], Any]], Callable[[bytes], Any]]:
    def register(func: Callable[[bytes], Any]) -> Callable[[bytes], Any]:
        if name in REGISTRY:
            raise ValueError(f"two harnesses named {name}")
        REGISTRY[name] = Harness(name, func, tuple(targets), **kw)
        return func
    return register


def load_all() -> dict[str, Harness]:
    """Import every ``tests/fuzz/h_*.py`` (each registers its harnesses) and return the registry."""
    import importlib

    for path in sorted(FUZZ.glob("h_*.py")):
        importlib.import_module(f"tests.fuzz.{path.stem}")
    return REGISTRY


# ----- structured input: a byte string read as a stream of choices


class Choices:
    """Decisions drawn from the input's bytes. When the bytes run out every draw is the smallest choice, so a
    shorter input is a simpler program, which is what the minimiser shrinks towards (as Hypothesis does)."""

    def __init__(self, data: bytes) -> None:
        self.data, self.pos = data, 0

    def byte(self) -> int:
        if self.pos >= len(self.data):
            return 0
        self.pos += 1
        return self.data[self.pos - 1]

    def below(self, n: int) -> int:
        """0 <= x < n."""
        if n <= 1:
            return 0
        width = (n - 1).bit_length()
        value = 0
        for _ in range((width + 7) // 8):
            value = (value << 8) | self.byte()
        return value % n

    def pick(self, options: list[Any] | tuple[Any, ...]) -> Any:
        return options[self.below(len(options))]

    def chance(self, one_in: int) -> bool:
        return self.below(one_in) == one_in - 1

    def blob(self, limit: int = 64) -> bytes:
        n = self.below(limit + 1)
        out = self.data[self.pos: self.pos + n]
        self.pos += n
        return out

    def text(self, limit: int = 64) -> str:
        return self.blob(limit).decode("utf-8", "replace")

    @property
    def exhausted(self) -> bool:
        return self.pos >= len(self.data)


# ----- coverage


class Coverage:
    """Line-to-line edges taken in the target files, through ``sys.settrace`` on this thread and (``threads``) every
    thread started while tracing (an app's portal thread)."""

    def __init__(self, targets: tuple[str, ...]) -> None:
        self.prefixes = tuple(str(NAS / t) for t in targets)
        self.seen: set[int] = set()
        self._run: set[int] = set()
        self._wanted: dict[str, bool] = {}

    def _want(self, filename: str) -> bool:
        hit = self._wanted.get(filename)
        if hit is None:
            hit = self._wanted[filename] = filename.startswith(self.prefixes)
        return hit

    def _global(self, frame: Any, event: str, arg: Any) -> Any:
        if event != "call" or not self._want(frame.f_code.co_filename):
            return None
        code_id = (frame.f_code.co_filename, frame.f_code.co_firstlineno)  # stable across processes (not id())
        last = [frame.f_lineno]
        run = self._run

        def local(frame: Any, event: str, arg: Any) -> Any:
            if event == "line":
                line = frame.f_lineno
                run.add(hash((code_id, last[0], line)))
                last[0] = line
            return local
        return local

    @contextmanager
    def tracing(self) -> Iterator[None]:
        global ACTIVE
        self._run = set()
        ACTIVE = self
        old = sys.gettrace()
        sys.settrace(self._global)
        try:
            yield
        finally:
            sys.settrace(old)
            ACTIVE = None

    @contextmanager
    def threads(self) -> Iterator[None]:
        """Every thread started inside traces too, from its start: an app's portal thread and its worker pool are
        made in the harness's setup, before any run, and serve every request after."""
        threading.settrace(self._global)
        try:
            yield
        finally:
            threading.settrace(None)  # type: ignore[arg-type]

    def feature(self, key: str, amount: int) -> None:
        """A count the harness measured (reads, bytes, loop turns, rows) as coverage, in powers of two: an input
        that makes the code do 2x the work of any before joins the corpus, so the search climbs towards the
        input that makes it do unbounded work (as PerfFuzz does)."""
        self._run.add(hash((key, max(0, amount).bit_length())))

    def new_edges(self) -> int:
        fresh = self._run - self.seen
        self.seen |= fresh
        return len(fresh)


ACTIVE: Coverage | None = None  # the run in progress, for ``feature``


def feature(key: str, amount: int) -> None:
    """``Coverage.feature`` on the run in progress (nothing outside a fuzz run, as in a regression replay)."""
    if ACTIVE is not None:
        ACTIVE.feature(key, amount)


# ----- mutation

INTERESTING_NUMBERS = [b"0", b"-1", b"1", b"-0", b"255", b"256", b"65535", b"65536", b"2147483647", b"2147483648",
                       b"-2147483649", b"4294967296", b"9223372036854775807", b"18446744073709551616", b"1e308",
                       b"NaN", b"Infinity", b"-Infinity", b"0x10", b"00000000001", b"1" * 40, b"9" * 4400,
                       "٣".encode(), "²".encode(), "１".encode()]
INTERESTING_BYTES = [0x00, 0x01, 0x0A, 0x0D, 0x20, 0x22, 0x25, 0x27, 0x2E, 0x2F, 0x3A, 0x3C, 0x3E, 0x5C, 0x7F, 0x80,
                     0xC0, 0xED, 0xEF, 0xFE, 0xFF]
UNICODE = ["‮", "​", "﻿", "\u0000", "\ud800", "\U0001f3ac", "İ", "ß", "∕", "．",
           "․", "́", "\r\n", " "]


def _unicode_bytes(rnd: random.Random) -> bytes:
    choice = rnd.choice(UNICODE)
    if choice == "\ud800":
        return b"\xed\xa0\x80"  # a lone surrogate, as raw (invalid) UTF-8
    if rnd.random() < 0.1:
        return b"\xc0\xae"  # an overlong "."
    return choice.encode("utf-8")


class Mutator:
    def __init__(self, rnd: random.Random, tokens: list[bytes], max_len: int) -> None:
        self.rnd, self.tokens, self.max_len = rnd, tokens, max_len

    def mutate(self, data: bytes, corpus: list[bytes]) -> bytes:
        out = bytearray(data)
        for _ in range(1 + int(self.rnd.expovariate(0.7))):
            out = self._once(out, corpus)
        return bytes(out[: self.max_len])

    def _once(self, b: bytearray, corpus: list[bytes]) -> bytearray:
        r = self.rnd
        op = r.randrange(14)
        n = len(b)
        at = r.randrange(n + 1)
        if op == 0 and n:  # flip a bit
            i = r.randrange(n)
            b[i] ^= 1 << r.randrange(8)
        elif op == 1 and n:  # an interesting byte
            b[r.randrange(n)] = r.choice(INTERESTING_BYTES)
        elif op == 2 and n:  # delete a run
            k = min(n - at, 1 + int(r.expovariate(0.1)))
            del b[at: at + k]
        elif op == 3 and n:  # duplicate a run
            i = r.randrange(n)
            k = min(n - i, 1 + int(r.expovariate(0.1)))
            b[at:at] = b[i: i + k]
        elif op in (4, 5) and self.tokens:  # a dictionary word, inserted or over-written
            tok = r.choice(self.tokens)
            if op == 4:
                b[at:at] = tok
            else:
                b[at: at + len(tok)] = tok
        elif op == 6:  # a number replaced by an interesting one
            digits = [i for i, c in enumerate(b) if 0x30 <= c <= 0x39]
            num = r.choice(INTERESTING_NUMBERS)
            if digits:
                i = r.choice(digits)
                j = i
                while j < n and 0x30 <= b[j] <= 0x39:
                    j += 1
                b[i:j] = num
            else:
                b[at:at] = num
        elif op == 7 and len(corpus) > 1:  # splice with another corpus entry
            other = r.choice(corpus)
            if other:
                j = r.randrange(len(other) + 1)
                b = b[:at] + bytearray(other[j:])
        elif op == 8:  # unicode trouble
            b[at:at] = _unicode_bytes(r)
        elif op == 9 and n:  # truncate
            del b[r.randrange(n):]
        elif op == 10 and n:  # repeat a run many times (huge counts, deep nesting)
            i = r.randrange(n)
            k = min(n - i, 1 + r.randrange(8))
            b[i:i] = b[i: i + k] * r.choice([2, 16, 128, 1024])
        elif op == 11 and n:  # random bytes
            k = min(n - at, 1 + r.randrange(8))
            b[at: at + k] = bytes(r.randrange(256) for _ in range(k))
        elif op == 12 and n > 1:  # swap two runs
            i, j = sorted(r.sample(range(n), 2))
            b[i], b[j] = b[j], b[i]
        else:  # case flip
            if n:
                i = r.randrange(n)
                if 0x41 <= b[i] <= 0x5A or 0x61 <= b[i] <= 0x7A:
                    b[i] ^= 0x20
        return b


def dictionary(extra: Iterable[bytes] = ()) -> list[bytes]:
    words: list[bytes] = []
    if DICTIONARY.is_file():
        for line in DICTIONARY.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                words.append(line.encode("utf-8").decode("unicode_escape").encode("latin-1", "replace")
                             if "\\x" in line else line.encode("utf-8"))
    return [*words, *extra]


# ----- running one input


@dataclasses.dataclass
class Finding:
    harness: str
    signature: str
    kind: str
    summary: str
    trace: str
    data: bytes

    @property
    def id(self) -> str:
        return hashlib.sha256(f"{self.harness}:{self.signature}".encode()).hexdigest()[:12]


def _signature(exc: BaseException) -> tuple[str, str]:
    """(signature, kind): the exception's type (a Violation's kind) and the innermost app frame, else the innermost
    frame under tests/fuzz/, else the innermost frame."""
    kind = exc.kind if isinstance(exc, Violation) else type(exc).__name__
    frames = traceback.extract_tb(exc.__traceback__)
    where = next((f for f in reversed(frames) if f.filename.startswith(APP)), None) or \
        next((f for f in reversed(frames) if f.filename.startswith(str(FUZZ))), None) or \
        (frames[-1] if frames else None)
    place = f"{Path(where.filename).relative_to(NAS) if where.filename.startswith(str(NAS)) else where.filename}:" \
            f"{where.name}:{where.lineno}" if where else "?"
    if isinstance(exc, Violation):  # a violation found by a check names its place itself
        place = str(exc).split(":", 2)[1].strip()[:80] if str(exc).count(":") >= 2 else place
    return f"{kind}@{place}", kind


@contextmanager
def _watchdog(seconds: float) -> Iterator[list[bool]]:
    """Raise Hang in this (main) thread when a run outlasts ``seconds``; elsewhere, nothing (measured after). Yields a
    flag set once it fired: a harness may swallow the Hang (Starlette's TestClient with
    ``raise_server_exceptions=False`` catches BaseException and makes up a 500 with an empty body, 2026-12-25), so
    ``run_one`` reports a Hang whatever the run raised after it.

    CI 6324 (docs/FUZZING.md "A Hang Python swallowed"): the signal can land while the main thread runs a weakref
    callback or a ``__del__``; Python reports an exception from there as "unraisable" and carries on, so a one-shot
    timer left a 30 s sleep running. Our own unraisable Hang is taken off ``sys.unraisablehook`` (it is no test's
    warning) and fires again at once, until one lands where it stops the run."""
    fired = [False]
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "setitimer"):
        yield fired
        return

    def fire(signum: int, frame: Any) -> None:
        fired[0] = True
        raise Hang(f"one run took over {seconds:g} s")

    def swallowed(unraisable: Any) -> None:
        if isinstance(unraisable.exc_value, Hang):
            signal.setitimer(signal.ITIMER_REAL, 0.01)  # again, from the next place the run reaches
            return
        hook(unraisable)

    old, hook = signal.signal(signal.SIGALRM, fire), sys.unraisablehook
    sys.unraisablehook = swallowed
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield fired
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        sys.unraisablehook = hook
        signal.signal(signal.SIGALRM, old)


def run_one(h: Harness, data: bytes) -> BaseException | None:
    """The exception ``data`` raises out of the harness (Reject is none). A run the watchdog stopped is a Hang, even
    when the harness turned the Hang into something else (a made-up 500) or swallowed it."""
    t0 = time.monotonic()
    fired = [False]
    try:
        with _watchdog(h.deadline) as fired:
            h.func(data)
    except Reject:
        return None if not fired[0] else Hang(f"one run took over {h.deadline:g} s")
    except (Hang, Exception) as exc:
        if fired[0] and not isinstance(exc, Hang):
            hang = Hang(f"one run took over {h.deadline:g} s (the harness then raised {type(exc).__name__})")
            hang.__cause__ = exc  # as ``raise ... from exc``: the report keeps what the harness raised
            return hang
        return exc
    except RecursionError as exc:  # pragma: no cover - RecursionError is an Exception; kept explicit
        return exc
    if fired[0] or time.monotonic() - t0 > h.deadline:
        return Hang(f"one run took over {h.deadline:g} s")
    return None


def minimise(h: Harness, data: bytes, signature: str, budget: int = 400) -> bytes:
    """The shortest input found (within ``budget`` runs) that still fails with ``signature``: delta debugging over
    chunks, then single bytes lowered towards 0."""
    def same(candidate: bytes) -> bool:
        exc = run_one(h, candidate)
        return exc is not None and _signature(exc)[0] == signature

    best, runs = data, 0
    chunk = max(1, len(best) // 2)
    while chunk >= 1 and runs < budget:
        i, shrunk = 0, False
        while i < len(best) and runs < budget:
            candidate = best[:i] + best[i + chunk:]
            runs += 1
            if same(candidate):
                best, shrunk = candidate, True
            else:
                i += chunk
        if not shrunk:
            chunk //= 2
    for i in range(len(best)):
        if runs >= budget:
            break
        for v in (0, 0x30, 0x61):
            if best[i] > v:
                candidate = best[:i] + bytes([v]) + best[i + 1:]
                runs += 1
                if same(candidate):
                    best = candidate
                    break
    return best


# ----- the loop


@dataclasses.dataclass
class Result:
    harness: str
    runs: int = 0
    corpus: int = 0
    edges: int = 0
    seconds: float = 0.0
    findings: dict[str, Finding] = dataclasses.field(default_factory=dict)
    skipped: str | None = None
    rss_mb_growth: float = 0.0

    def summary(self) -> dict[str, Any]:
        return {"harness": self.harness, "runs": self.runs, "corpus": self.corpus, "edges": self.edges,
                "seconds": round(self.seconds, 1), "skipped": self.skipped, "rss_mb_growth": self.rss_mb_growth,
                "findings": [{"id": f.id, "signature": f.signature, "kind": f.kind, "summary": f.summary[:300],
                              "bytes": len(f.data)} for f in self.findings.values()]}


def _rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def _vm_mb() -> float:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmSize:"):
                return int(line.split()[1]) / 1024
    except (OSError, ValueError):
        pass
    return 0.0


@contextmanager
def memory_cap(mb: float) -> Iterator[None]:
    """While fuzzing, this process may map at most ``mb`` more than it has: an input that asks for more gets a
    MemoryError (a finding) instead of the kernel killing the run (or CI's container, or the app's). The soft
    limit goes back afterwards, so the rest of a pytest worker's tests run as before."""
    vm = _vm_mb()
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    except (OSError, ValueError):
        yield
        return
    cap = int((vm + mb) * 1024 * 1024)
    if not vm or (hard != resource.RLIM_INFINITY and cap > hard):
        yield
        return
    resource.setrlimit(resource.RLIMIT_AS, (cap, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_AS, (soft, hard))


def fuzz(h: Harness, *, seed: int = 31, mode: str = "ci", runs: int | None = None, seconds: float = 60.0,
         corpus_dir: Path | None = None, minimise_budget: int = 300, rss_limit_mb: float | None = None,
         log: Callable[[str], None] | None = None, on_finding: Callable[[Finding], None] | None = None) -> Result:
    """Fuzz one harness. CI mode: exactly ``runs`` (default ``h.ci_runs``) runs from ``seed``, with NO coverage
    feedback: the seeds (and any corpus given) then mutations drawn only from the seeded RNG over that fixed list, so the
    same code and seed run the same inputs on any machine, load or thread timing (the lead, day 31: a fuzz test that can
    flake on CI is worse than none; coverage of the app's traced threads made it 1 failure in 3). Deep mode: until
    ``seconds`` have passed, coverage-guided, growing ``corpus_dir``."""
    result = Result(h.name)
    why = h.needs() if h.needs else None
    if why:
        result.skipped = why
        return result
    guided = mode != "ci"  # coverage feedback only off CI (deep mode, the Jetson)
    cov = Coverage(h.targets)
    threads = cov.threads() if guided else nullcontext()
    threads.__enter__()
    try:
        if h.setup:
            h.setup()
    except BaseException:
        threads.__exit__(None, None, None)
        raise
    t0 = time.monotonic()
    rss0 = _rss_mb()
    rss_limit_mb = rss_limit_mb or h.memory_mb
    cap = memory_cap(rss_limit_mb)
    cap.__enter__()
    try:
        rnd = random.Random(f"{seed}:{h.name}")  # noqa: S311 - reproducible fuzzing, not cryptography
        mut = Mutator(rnd, dictionary(h.tokens), h.max_len)
        corpus: list[bytes] = []
        seeds = h.seeds()
        if corpus_dir is not None and corpus_dir.is_dir():
            seeds += [p.read_bytes()[: h.max_len] for p in sorted(corpus_dir.iterdir()) if p.is_file()]
        limit = runs if runs is not None else (h.ci_runs if mode == "ci" else None)

        def done() -> bool:
            if limit is not None:
                return result.runs >= limit
            return time.monotonic() - t0 >= seconds

        def execute(data: bytes) -> None:
            result.runs += 1
            if guided:
                with cov.tracing():
                    exc = run_one(h, data)
                fresh = cov.new_edges()
            else:
                exc, fresh = run_one(h, data), 0
            if exc is not None:
                sig, kind = _signature(exc)
                if sig not in result.findings:
                    trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-6000:]
                    summary = f"{type(exc).__name__}: {exc}"[:4000]
                    exc = None  # its frames hold the run's memory (a MemoryError's especially)
                    try:
                        small = minimise(h, data, sig, minimise_budget) if minimise_budget else data
                    except Exception:  # noqa: BLE001 - the minimiser itself ran out (memory): keep the input as found
                        small = data
                    found = result.findings[sig] = Finding(h.name, sig, kind, summary, trace, small)
                    if on_finding:
                        on_finding(found)
                    if log:
                        log(f"{h.name}: NEW {sig} ({len(small)} bytes)")
            elif fresh:
                corpus.append(data)
                if corpus_dir is not None and mode == "deep":
                    corpus_dir.mkdir(parents=True, exist_ok=True)
                    name = hashlib.sha1(data).hexdigest()[:16]  # noqa: S324 - a file name, not security
                    (corpus_dir / name).write_bytes(data)

        for s in seeds:
            if done():
                break
            execute(s)
        if not corpus:
            corpus = list(seeds)
        while not done():
            parent = corpus[rnd.randrange(len(corpus))] if rnd.random() < 0.85 or not seeds else rnd.choice(seeds)
            execute(mut.mutate(parent, corpus))
        result.corpus, result.edges = len(corpus), len(cov.seen)
        result.rss_mb_growth = round(_rss_mb() - rss0, 1)
        if result.rss_mb_growth > rss_limit_mb:
            exc = Violation("memory", f"peak RSS grew {result.rss_mb_growth:.0f} MB over {result.runs} runs")
            result.findings["memory"] = Finding(h.name, "memory@run", "memory", str(exc), "", b"")
    finally:
        cap.__exit__(None, None, None)
        result.seconds = time.monotonic() - t0
        if h.teardown:
            h.teardown()
        threads.__exit__(None, None, None)
    return result


# ----- reproducers


def save_finding(f: Finding, folder: Path) -> Path:
    folder = folder / f.harness
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{f.id}.bin"
    path.write_bytes(f.data)
    (folder / f"{f.id}.txt").write_text(f"{f.signature}\n{f.summary}\n\n{f.trace}", encoding="utf-8")
    return path


def regressions(name: str) -> list[Path]:
    folder = REGRESSIONS / name
    return sorted(folder.glob("*.bin")) if folder.is_dir() else []


def write_summary(results: list[Result], path: Path) -> None:
    path.write_text(json.dumps([r.summary() for r in results], indent=1), encoding="utf-8")
