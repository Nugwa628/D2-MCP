"""
Diablo II modding tools as an MCP server: diablo2.org's knowledge base and downloads, the game's data tables by
patch, the source of the game and server reconstructions, Ghidra output of the binaries, and a calculator.

Run it standalone (`python -m d2mcp`), or add the tools to your own FastMCP server:

    from d2mcp import register, default_codebases, start_jobs
    codebases = default_codebases()
    register(mcp, codebases)          # and start_jobs(codebases) in the server's lifespan

Settings come from the environment when the package is imported: see config.py.
"""

from .config import DATA_DIR
from .d2moo import CodeBase
from .refresh import every, start_jobs
from .tools import GROUPS, build_tools, default_codebases, register

__version__ = "0.1.0"
__all__ = ["DATA_DIR", "GROUPS", "CodeBase", "build_tools", "default_codebases", "every", "register", "start_jobs"]
