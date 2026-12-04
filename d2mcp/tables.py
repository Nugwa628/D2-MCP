"""
Import the game's data tables into the data folder, from your own files (see gamedata.py):

    python -m d2mcp.tables import <version> <folder of .txt | .zip | .mpq>
    python -m d2mcp.tables d2r        # Resurrected, from <data dir>/repos/d2data (a clone of blizzhackers/d2data)

Restart the server afterwards to load them.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from .gamedata import build_d2r, import_version


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = sys.argv[1:]
    if args == ["d2r"]:
        build_d2r()
    elif len(args) == 3 and args[0] == "import":
        import_version(args[1], Path(args[2]))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
