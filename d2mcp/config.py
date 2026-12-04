"""
Settings, read from the environment once, when the package is first imported:

- D2MCP_DATA_DIR    where everything fetched or built is kept (default: ./data under the current directory)
- DECOMP_DIR        a folder of Ghidra output for the decomp tools (optional, see decomp.py)
- DIABLO2_ORG_URL   the site the knowledge base is fetched from (default https://diablo2.org)
- D2MCP_USER_AGENT  the User-Agent for requests to diablo2.org and GitHub
- D2MCP_REFRESH     0 turns the background downloads off (the standalone server only)

A host that embeds the tools sets these before importing d2mcp.
"""

from __future__ import annotations

import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("D2MCP_DATA_DIR", "").strip() or "data").expanduser().resolve()
USER_AGENT = os.environ.get("D2MCP_USER_AGENT", "").strip() or "D2-MCP/0.1 (+https://github.com/diablo2org/D2-MCP)"
