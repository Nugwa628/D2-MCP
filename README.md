# D2-MCP

Diablo II modding tools as an [MCP](https://modelcontextprotocol.io) server. It gives an assistant things to look up instead of guess: what a column in a data file does, what a row holds in each patch, where a function is defined in the game's reconstructed source, and what a patch's binary really does.

It covers Legacy Diablo II (1.00 to 1.14d) and Diablo II: Resurrected, and every result says which one it's about.

The repository holds code only. It ships no game files, data tables or site content: each group of tools fetches or reads its own data, as set out below.

## Tools

**Knowledge base** (diablo2.org: the Phrozen Keep's articles and file guides, the site's own pages, the download catalogue)

- `search_knowledge_base`: search articles, by category if you like.
- `read_article`: read one, by section or in parts.
- `lookup_column`: what a column of a data file does, in every version's file guide and the D2R Data Guide.
- `read_d2r_guide`: the D2R Data Guide's page for one data file.
- `search_downloads`, `get_download`: the download catalogue (mods, tools, plugins, patches).

**Data tables** (the game's `.txt` tables, by patch)

- `search_game_data`: find rows containing some text.
- `read_game_data`: one row, column by column, in one patch or compared across all of them.
- `diff_tables`: what changed in a table between two patches, matched by row key.
- `game_data_coverage`: which versions and tables are loaded.

**Source code** (reconstructions of the game and servers, and D2R modding repositories)

- `find_symbol`: where a function, struct, enum value or macro is defined.
- `search_code`: lines containing every word of a query.
- `read_code`: lines of a file, with a permalink.
- `compare_versions`: a diff between version branches, for a source that has them.
- `read_d2r_json`: a D2R JSON file (UI layout, item art map, strings) by key.
- `d2moo_pull_requests`: D2MOO's open pull requests and their diffs.

**Decompiled binaries** (Ghidra output)

- `decomp_search`: a string, constant or function name in one patch's binaries.
- `decomp_function`: one function's decompiled C, by name or address.

**Calculator**

- `calculate`: a sandboxed calculator for odds, expected values, breakpoints and small simulations.

## Install

Needs Python 3.10 or later, and git on the PATH for the source code tools.

```bash
git clone https://github.com/diablo2org/D2-MCP.git
cd D2-MCP
python3 -m venv .venv
.venv/bin/pip install -e .
```

## Run

```bash
.venv/bin/python -m d2mcp      # or: .venv/bin/d2-mcp
```

It speaks MCP over stdio, so normally an MCP client starts it. Any client works. With Claude Code:

```bash
claude mcp add d2 --env D2MCP_DATA_DIR=/path/to/data -- /path/to/D2-MCP/.venv/bin/python -m d2mcp
```

Or in a client's JSON configuration:

```json
{
  "mcpServers": {
    "d2": {
      "command": "/path/to/D2-MCP/.venv/bin/python",
      "args": ["-m", "d2mcp"],
      "env": { "D2MCP_DATA_DIR": "/path/to/data" }
    }
  }
}
```

Settings are environment variables:

| Variable | What it does | Default |
|---|---|---|
| `D2MCP_DATA_DIR` | Where everything fetched or built is kept. | `./data` under the current directory |
| `DECOMP_DIR` | Your folder of Ghidra output, for the decompiled binaries tools. | not set |
| `D2MCP_REFRESH` | `0` turns the background downloads off. | on |
| `DIABLO2_ORG_URL` | The site the knowledge base comes from. | `https://diablo2.org` |
| `D2MCP_USER_AGENT` | The User-Agent sent to diablo2.org and GitHub. | `D2-MCP/<version>` |

The server starts with no data at all. A tool whose data is missing says it isn't set up.

## Data

Everything lives in the data folder. The first start with background refresh on fetches the knowledge base and clones the code repositories, which takes a few minutes and about 400 MB. After that, a restart loads from disk and fetches nothing: each job records when it last ran in `.refreshed/`, so several servers can share one data folder.

| Group | Where the data comes from | Kept in |
|---|---|---|
| Knowledge base | Fetched from diablo2.org's public endpoints (`/llms-kb.txt`, `/llms-full.txt`, `/api/kb`, `/api/downloads`), every 6 hours. | `library/` |
| D2R Data Guide | Clone it yourself: `git clone https://github.com/ThePhrozenKeep/D2R-RotW-DataGuide data/repos/D2R-RotW-DataGuide`. | `repos/` |
| Source code | Cloned from GitHub (shallow), updated daily: D2MOO, Redivivus, d2hausos, PvPGN, d2-dedicated-server, D2RMM and its mods, D2RVanillaFIles, ModdingDiablo2Resurrected, D2RL-Plugins, SpriteEdit. | `<name>_repo/` |
| Data tables, Legacy | Your own game files. Nothing is downloaded. See below. | `gamedata/<version>/` |
| Data tables, Resurrected | Converted from a clone of blizzhackers/d2data. See below. | `gamedata/d2r/`, `gamedata/d2r-base/` |
| Decompiled binaries | Your own Ghidra output. Nothing is downloaded. See below. | wherever `DECOMP_DIR` points |

### Data tables

Import each version's tables from your own copy of the game: a folder of the `.txt` files from `data/global/excel`, a `.zip` of them, or an MPQ that holds them (`patch_d2.mpq`, `d2exp.mpq`).

```bash
D2MCP_DATA_DIR=/path/to/data .venv/bin/python -m d2mcp.tables import 1.13c /path/to/patch_d2.mpq
D2MCP_DATA_DIR=/path/to/data .venv/bin/python -m d2mcp.tables import 1.10 /path/to/folder-of-txt
```

The version is the name the tools will use (`1.09d`, `1.13c`, your mod's name). A `patch.txt` beside the tables is kept as that patch's version history.

For Resurrected:

```bash
git clone --depth 1 https://github.com/blizzhackers/d2data /path/to/data/repos/d2data
D2MCP_DATA_DIR=/path/to/data .venv/bin/python -m d2mcp.tables d2r
```

The data tools' descriptions name the versions the tools were written against (1.09d to 1.14d, `d2r`, `d2r-base`) and that set's gaps. If yours differ, pass your own description with `doc_override` (see below).

### Decompiled binaries

Point `DECOMP_DIR` at a folder with one subfolder per game version (`1.09d`, `1.13c`...), each holding one file per binary, named `<binary>.c` (`D2Game.dll.c`, `Game.exe.c`). Each file is the binary's decompiled C from Ghidra, with every function headed by a line of this form:

```
/* ==== 6fce44f0 FUN_6fce44f0 ==== */
```

That is the address, then the function's name. You make these yourself from your own game files; a Ghidra headless script that walks every function and writes its decompiled C under such a header is enough.

## Use the tools in your own server

`python -m d2mcp` is a thin wrapper. The tools can be added to any FastMCP server, alongside your own:

```python
from contextlib import asynccontextmanager
from mcp.server.fastmcp import FastMCP
import d2mcp   # set D2MCP_DATA_DIR before this import

codebases = {**d2mcp.default_codebases(), "mymod": d2mcp.CodeBase("MyMod", "me/my-mod")}

@asynccontextmanager
async def lifespan(_server):
    tasks = d2mcp.start_jobs(codebases)   # loads the code from disk, refreshes it and the knowledge base
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()

mcp = FastMCP("my-server", lifespan=lifespan)
d2mcp.register(mcp, codebases, doc_suffix={"find_symbol": "    'mymod' is my mod's source."})
```

- `codebases` is what the code tools' `source` parameter offers.
- `groups=("knowledge", "gamedata", "code", "decomp", "calc")` picks groups. Tools are listed in the order they're registered, so call `register` once per group to put your own tools in between.
- `doc_suffix` and `doc_override` add to or replace a tool's description, by tool name.
- `d2mcp.gamedata.add_live_version(...)` adds a mod's tables, read live from a git clone you keep.
- `d2mcp.every(name, hours, job, reload)` schedules your own refresh job on the same shared stamps.
- Load what's on disk before you serve: `d2mcp.library.library.load_cache()` and `d2mcp.gamedata.gamedata.load()`.

## Add a source

A source is a module in `d2mcp/` that owns one kind of data, plus its tools in `d2mcp/tools.py`:

1. Write `d2mcp/<source>.py`. Keep its files under `config.DATA_DIR`, load them from disk on start, and never fetch at import. If it downloads anything, give it a `refresh()` the scheduler can call.
2. Add its tools as a group in `tools.py`: a function that returns them, listed in `GROUPS` and in `build_tools`. The docstring is the tool's description, so write it for the assistant that will read it. When the data is missing, return a short message that says it isn't set up and how to set it up.
3. If it refreshes, add its job to `refresh.start_jobs`.
4. Add the tool names to `tests/test_register.py` and to this README, with where its data comes from.

To add a code repository instead, add a `CodeBase` to `d2mcp/d2moo.py`. Only public repositories, and say in the tool descriptions what it is and which game version it's for.

## Tests

```bash
.venv/bin/pip install pytest
.venv/bin/pytest
```

The tests use an empty temporary data folder and no network.

## Other Diablo II MCP servers

<!-- Add servers here: name, link, one line on what it covers. -->

## Licence

MIT. See [LICENSE](LICENSE).
