"""Threads for long background work.

``asyncio.to_thread`` shares one default pool (12 threads here) with every request's quick database and file
call. Credits detection (up to 600 s), library health checks, Roku thumbnail packing and cold-disk warm reads
held those threads for minutes at a time (audit 2026-11-17), so they run here instead: a few threads of their
own, where a busy pool only makes the next background job wait.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import shutil
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

T = TypeVar("T")

NICE = 10  # background encoders (artwork, previews) yield the CPU to playback transcodes and requests
THREADS = 4  # each job kind already runs one at a time; this leaves room for all of them at once

_pool = ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="clearstream-job")
# ffprobe and other short media reads a viewer waits for (Play, subtitles). Their own pool: on the default pool
# a slow disk had them hold the threads every quick database call needs, and on the job pool above they would
# queue behind a 600 s credits scan (round-2 audit: "ffprobe ... still use the default pool").
PROBE_THREADS = 4
_probe_pool = ThreadPoolExecutor(max_workers=PROBE_THREADS, thread_name_prefix="clearstream-probe")
# Bug #3 (the desk, #832 round 1): a subtitle fit made while someone watches is paced and may take hours. On the
# pool above it would hold one of the threads Roku previews, warm-ups and credits share, so it has one of its own.
# Made when first used and ended by ``close_fit`` (the app's lifespan), so a later start makes a fresh one.
_fit_pool: ThreadPoolExecutor | None = None
_fit_lock = threading.Lock()


def _fit_executor() -> ThreadPoolExecutor:
    global _fit_pool
    with _fit_lock:
        if _fit_pool is None:
            _fit_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clearstream-fit")
        return _fit_pool


async def run(func: Callable[..., T], /, *args: Any) -> T:
    """``asyncio.to_thread`` on the background pool."""
    call = functools.partial(contextvars.copy_context().run, func, *args)
    return await asyncio.get_running_loop().run_in_executor(_pool, call)


async def probe(func: Callable[..., T], /, *args: Any) -> T:
    """``asyncio.to_thread`` on the probe pool: for ffprobe runs and similar reads a request waits on."""
    call = functools.partial(contextvars.copy_context().run, func, *args)
    return await asyncio.get_running_loop().run_in_executor(_probe_pool, call)


async def fit(func: Callable[..., T], /, *args: Any) -> T:
    """``asyncio.to_thread`` on the subtitle fit's own single thread: one fit at a time, never a job thread."""
    call = functools.partial(contextvars.copy_context().run, func, *args)
    return await asyncio.get_running_loop().run_in_executor(_fit_executor(), call)


async def close_fit(timeout: float = 10.0) -> bool:
    """The app is stopping (after ``subsync.close`` stopped every read): fits not started are dropped and the
    thread ends. False when it was still busy after ``timeout``; it then ends once its fit does."""
    global _fit_pool
    with _fit_lock:
        pool, _fit_pool = _fit_pool, None
    if pool is None:
        return True
    done = asyncio.get_running_loop().run_in_executor(None, functools.partial(pool.shutdown, wait=True,
                                                                              cancel_futures=True))
    try:
        await asyncio.wait_for(done, timeout)
    except asyncio.TimeoutError:
        return False
    return True


def low_priority() -> list[str]:
    """``nice -n NICE`` to prefix a background encoder's command, when the image has ``nice`` (coreutils)."""
    found = shutil.which("nice")
    return [found, "-n", str(NICE)] if found else []
