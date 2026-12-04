"""
The standalone server: every tool with the default sources, over stdio. Run it with `python -m d2mcp` or `d2-mcp`.

Nothing here may print to stdout (that's the MCP channel); logs go to stderr.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from mcp.server.fastmcp import FastMCP

from .config import DATA_DIR
from .gamedata import gamedata
from .library import library
from .refresh import start_jobs
from .tools import default_codebases, register


def instructions() -> str:
    categories = "\n".join(
        f"- {slug}: {c['title']} ({'Diablo II: Resurrected' if c.get('game') == 'd2r' else c.get('appliesTo') or 'all versions'})"
        for slug, c in sorted(library.categories.items())
    )
    return (
        "Tools for Diablo II modding and game-internals questions: diablo2.org (the Phrozen Keep knowledge base, the "
        "site's own pages and the download catalogue), the source code of D2MOO (1.10f game code), Redivivus (all of "
        "1.14d), d2hausos (all of 1.00), PvPGN (the Battle.net/realm server) and d2-dedicated-server, Diablo II: "
        "Resurrected modding sources (D2RMM and its mods, vanilla D2R JSON files, D2RLoader plugins, SpriteEdit; "
        "read_d2r_json), the game's data tables (.txt) by patch, Ghidra output of the game's binaries, and a "
        "calculator. Each group needs its data set up first; a tool whose data is missing says so. Say which game "
        "version an answer is for: Legacy patches differ, and Resurrected differs from all of them.\n\n"
        + ("Knowledge base categories, for search_knowledge_base:\n" + categories if categories
           else "The knowledge base isn't downloaded yet.")
    )


def build_server(refresh: bool | None = None) -> FastMCP:
    """Load what's on disk and make the server. refresh: run the background downloads (default: on, unless
    D2MCP_REFRESH=0)."""
    if refresh is None:
        refresh = os.environ.get("D2MCP_REFRESH", "1").strip().lower() not in ("0", "false", "no", "off")
    library.load_cache()
    gamedata.load()
    codebases = default_codebases()

    @asynccontextmanager
    async def lifespan(_server: FastMCP):
        tasks = start_jobs(codebases, refresh)
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()

    mcp = FastMCP("d2", instructions=instructions(), lifespan=lifespan)
    register(mcp, codebases)
    return mcp


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logging.getLogger(__name__).info("Data folder: %s", DATA_DIR)
    build_server().run()


if __name__ == "__main__":
    main()
