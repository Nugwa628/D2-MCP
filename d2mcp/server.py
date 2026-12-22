"""
The standalone server: every tool with the default sources. Run it with `python -m d2mcp` or `d2-mcp`.

Over stdio by default, for an MCP client on the same machine. With --http it serves MCP over HTTP (streamable HTTP,
at /mcp) instead, for a hosted server anyone can add by URL. A hosted server leaves out the groups that read and
write files at paths the caller gives (they would reach the server's own disk), unless D2MCP_GROUPS says otherwise.

Nothing here may print to stdout (that's the MCP channel); logs go to stderr.
"""

from __future__ import annotations

import argparse
import logging
import os
from contextlib import asynccontextmanager

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from .config import DATA_DIR
from .gamedata import gamedata
from .library import library
from .refresh import start_jobs
from .tools import GROUPS, default_codebases, register

# Groups whose tools take paths on the machine the server runs on. Fine locally; never on a hosted server.
LOCAL_FILE_GROUPS = ("modcheck", "archives", "sprites", "saves")


def instructions() -> str:
    categories = "\n".join(
        f"- {slug}: {c['title']} ({'Diablo II: Resurrected' if c.get('game') == 'd2r' else c.get('appliesTo') or 'all versions'})"
        for slug, c in sorted(library.categories.items())
    )
    return (
        "Tools for Diablo II modding and game-internals questions: diablo2.org (the Phrozen Keep knowledge base, the "
        "site's own pages and the download catalogue), the source code of D2MOO (1.10f game code), Redivivus (all of "
        "1.14d), d2hausos (all of 1.00 to 1.09d), PvPGN (the Battle.net/realm server) and d2-dedicated-server, Diablo II: "
        "Resurrected modding sources (D2RMM and its mods, vanilla D2R JSON files, D2RLoader plugins, SpriteEdit, "
        "d2rai-toolkit's engine and format notes and Python modding tools; read_d2r_json), the game's data tables "
        "(.txt) by patch, Ghidra output of the game's binaries, and a calculator. For 1.14d, iblis-codex is "
        "Legbreak's byte-matching Game.exe reconstruction, d2-114d-codex has research specs and Ghidra tools, "
        "and d2gamma is a Rust reimplementation. Each group needs its data set up first; a tool whose data is "
        "missing says so. Say which game version an answer is for: Legacy patches differ, and Resurrected differs "
        "from all of them.\n\n"
        + ("Knowledge base categories, for search_knowledge_base:\n" + categories if categories
           else "The knowledge base isn't downloaded yet.")
    )


def build_server(refresh: bool | None = None, groups: tuple[str, ...] = GROUPS, **settings) -> FastMCP:
    """Load what's on disk and make the server. refresh: run the background downloads (default: on, unless
    D2MCP_REFRESH=0). groups: the tool groups to offer. settings: passed to FastMCP (host, port and so on)."""
    if refresh is None:
        refresh = os.environ.get("D2MCP_REFRESH", "1").strip().lower() not in ("0", "false", "no", "off")
    library.load_cache()
    gamedata.load()
    codebases = default_codebases()

    # Over stdio the lifespan runs once, for the whole session. Over stateless HTTP the SDK enters it for every
    # request, so there the jobs start on the first request and keep running: starting them per request reloaded
    # every source each time and cancelled the first downloads when the request ended.
    jobs: list = []

    @asynccontextmanager
    async def lifespan(_server: FastMCP):
        if settings.get("stateless_http"):
            if not jobs:
                jobs.extend(start_jobs(codebases, refresh))
            yield
            return
        tasks = start_jobs(codebases, refresh)
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()

    mcp = FastMCP("d2", instructions=instructions(), lifespan=lifespan, **settings)
    register(mcp, codebases, groups=groups)

    def start_background_jobs() -> None:
        """Start the refresh jobs now (HTTP mode, from a running event loop), rather than on the first request."""
        if not jobs:
            jobs.extend(start_jobs(codebases, refresh))

    mcp.start_background_jobs = start_background_jobs
    return mcp


def _env_list(name: str) -> list[str]:
    return [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]


def http_groups() -> tuple[str, ...]:
    """The groups a hosted server offers: D2MCP_GROUPS if set (comma-separated), else all but the local-file ones."""
    wanted = _env_list("D2MCP_GROUPS")
    if wanted:
        unknown = sorted(set(wanted) - set(GROUPS))
        if unknown:
            raise SystemExit(f"D2MCP_GROUPS: unknown group(s) {', '.join(unknown)}; known: {', '.join(GROUPS)}")
        return tuple(g for g in GROUPS if g in wanted)
    return tuple(g for g in GROUPS if g not in LOCAL_FILE_GROUPS)


def main() -> None:
    parser = argparse.ArgumentParser(prog="d2-mcp", description="Diablo II modding tools as an MCP server.")
    parser.add_argument("--http", action="store_true",
                        help="serve MCP over HTTP at /mcp instead of stdio (a hosted server; see the README)")
    parser.add_argument("--host", default=os.environ.get("D2MCP_HOST", "127.0.0.1"),
                        help="address to listen on with --http (default 127.0.0.1, or D2MCP_HOST)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("D2MCP_PORT", "8000")),
                        help="port to listen on with --http (default 8000, or D2MCP_PORT)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    log = logging.getLogger(__name__)
    log.info("Data folder: %s", DATA_DIR)
    if not args.http:
        build_server().run()
        return

    groups = http_groups()
    # Behind a proxy the Host header is the public name: list it in D2MCP_ALLOWED_HOSTS (comma-separated, e.g.
    # mcp.example.org), or the SDK's DNS-rebinding check refuses the requests. Unset: no Host check.
    hosts = _env_list("D2MCP_ALLOWED_HOSTS")
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(hosts),
        allowed_hosts=hosts + [f"{h}:*" for h in hosts],
        allowed_origins=[f"https://{h}" for h in hosts],
    )
    path = os.environ.get("D2MCP_HTTP_PATH", "").strip() or "/mcp"  # "/" serves MCP at the bare URL
    mcp = build_server(groups=groups, host=args.host, port=args.port, stateless_http=True, json_response=True,
                       transport_security=security, streamable_http_path=path)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request):  # for a host's health check
        from starlette.responses import PlainTextResponse
        mcp.start_background_jobs()  # the host's first health check after boot starts the loading
        return PlainTextResponse("ok")

    log.info("Serving over HTTP on %s:%d%s with groups: %s", args.host, args.port, path, ", ".join(groups))
    mcp.run("streamable-http")


if __name__ == "__main__":
    main()
