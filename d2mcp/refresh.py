"""
Background jobs that keep the data fresh: diablo2.org's knowledge base every 6 hours, each code source daily.

When each job last ran is kept as a file time in <data dir>/.refreshed/, so several servers sharing one data
folder fetch once between them, and a restart never triggers a fetch by itself: the others reload from disk.

A host runs them in its server's lifespan:

    @asynccontextmanager
    async def lifespan(_server):
        tasks = start_jobs(codebases)
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()

and can schedule its own jobs on the same stamps with every().
"""

from __future__ import annotations

import asyncio
import logging
import time

from .config import DATA_DIR
from .d2moo import CodeBase
from .library import library

log = logging.getLogger(__name__)

LIBRARY_REFRESH_HOURS = 6
CODE_REFRESH_HOURS = 24
STAMP_DIR = DATA_DIR / ".refreshed"


async def every(name: str, hours: float, job, reload=None) -> None:
    """Run job when its last run (by any process) is older than hours; otherwise, if another process ran it since we
    loaded, reload its result from disk. Checks hourly, so a restart never triggers a fetch by itself."""
    stamp = STAMP_DIR / name
    loaded = time.time()  # startup loaded the disk copy
    while True:
        try:
            last = stamp.stat().st_mtime if stamp.exists() else 0.0
            if time.time() - last >= hours * 3600:
                STAMP_DIR.mkdir(parents=True, exist_ok=True)
                stamp.touch()  # claim it first, so servers starting together don't all fetch
                await job()
                loaded = time.time()
            elif reload is not None and last > loaded:
                await reload()
                loaded = time.time()
        except Exception:
            log.exception("Background refresh of %s failed", name)
        last = stamp.stat().st_mtime if stamp.exists() else time.time()
        await asyncio.sleep(max(60.0, min(3600.0, last + hours * 3600 - time.time())))


async def reload_library() -> None:
    await asyncio.to_thread(library.load_cache)


def start_jobs(codebases: dict[str, CodeBase], refresh: bool = True) -> list[asyncio.Task]:
    """Start loading the code sources from disk and, with refresh, the library and code refresh jobs. Call it from
    a running event loop (a lifespan); cancel the tasks it returns on the way out. codebases: the dict given to
    register()."""
    tasks = [asyncio.create_task(cb.load_local()) for cb in codebases.values()]
    if refresh:
        tasks.append(asyncio.create_task(every("library", LIBRARY_REFRESH_HOURS, library.refresh, reload_library)))
        tasks += [asyncio.create_task(every(f"code-{key}", CODE_REFRESH_HOURS, cb.sync, cb.load_local))
                  for key, cb in codebases.items()]
    return tasks
