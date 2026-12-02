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


async def run(func: Callable[..., T], /, *args: Any) -> T:
    """``asyncio.to_thread`` on the background pool."""
    call = functools.partial(contextvars.copy_context().run, func, *args)
    return await asyncio.get_running_loop().run_in_executor(_pool, call)


async def probe(func: Callable[..., T], /, *args: Any) -> T:
    """``asyncio.to_thread`` on the probe pool: for ffprobe runs and similar reads a request waits on."""
    call = functools.partial(contextvars.copy_context().run, func, *args)
    return await asyncio.get_running_loop().run_in_executor(_probe_pool, call)


def low_priority() -> list[str]:
    """``nice -n NICE`` to prefix a background encoder's command, when the image has ``nice`` (coreutils)."""
    found = shutil.which("nice")
    return [found, "-n", str(NICE)] if found else []
