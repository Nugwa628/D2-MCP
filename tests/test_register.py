"""
The package imports, registers on a FastMCP server and answers sensibly with no data at all.

Run with `pytest`, or `python tests/test_register.py`. It uses an empty temporary data folder and no network.
"""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

# Before d2mcp is imported: an empty data folder, and no decomp folder.
os.environ["D2MCP_DATA_DIR"] = tempfile.mkdtemp(prefix="d2mcp-test-")
os.environ.pop("DECOMP_DIR", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.fastmcp import FastMCP  # noqa: E402

import d2mcp  # noqa: E402
from d2mcp.server import build_server  # noqa: E402

TOOLS = [
    "search_knowledge_base", "lookup_column", "read_d2r_guide", "read_article", "search_downloads", "get_download",
    "search_game_data", "read_game_data", "game_data_coverage", "diff_tables",
    "find_symbol", "search_code", "read_code", "compare_versions", "read_d2r_json", "d2moo_pull_requests",
    "decomp_search", "decomp_function",
    "calculate",
    "mod_changes", "lint_tables",
    "mpq_list", "mpq_read", "mpq_extract", "mpq_create", "read_strings", "tbl_to_json", "json_to_tbl", "check_strings",
    "bin_table_info", "read_bin_table",
    "sprite_info", "sprite_to_png", "png_to_dc6", "png_to_dcc",
    "drop_chances", "monster_stats", "item_affixes", "hit_chance",
    "frame_breakpoints", "attack_speed",
    "function_across_versions", "function_fingerprint", "function_index_status",
    "inspect_save",
    "inspect_ds1", "inspect_dt1",
]


def _names(mcp) -> list[str]:
    return [t.name for t in asyncio.run(mcp.list_tools())]


def _call(mcp, name: str, args: dict) -> str:
    try:
        result = asyncio.run(mcp.call_tool(name, args))
    except Exception as e:  # a tool that raises reaches the client as an error result with this text
        return str(e)
    content = result[0] if isinstance(result, tuple) else result
    return "\n".join(c.text for c in content)


def test_registers_every_tool_in_order():
    mcp = FastMCP("test")
    tools = d2mcp.register(mcp)
    assert list(tools) == TOOLS
    assert _names(mcp) == TOOLS
    assert all(t.description for t in asyncio.run(mcp.list_tools()))


def test_default_public_code_sources():
    expected = {
        "iblis-codex": "CaptainLegbreak/Iblis-Codex",
        "d2-114d-codex": "Nugwa628/d2-114d-codex",
        "d2gamma": "Nugwa628/d2gamma",
        "d2rai-toolkit": "Nugwa628/d2rAI-toolkit",
    }
    sources = d2mcp.default_codebases()
    assert {key: sources[key].repo for key in expected} == expected
    assert sources["d2rai-toolkit"].game == "d2r"
    mcp = FastMCP("test")
    d2mcp.register(mcp, groups=("code",))
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    for name in ("find_symbol", "search_code", "read_code"):
        assert expected.keys() <= set(tools[name].inputSchema["properties"]["source"]["enum"])
    assert "d2rai-toolkit" not in tools["read_d2r_json"].inputSchema["properties"]["source"]["enum"]


def test_groups_and_sources():
    mcp = FastMCP("test")
    d2mcp.register(mcp, groups=("calc", "decomp"))
    assert _names(mcp) == ["decomp_search", "decomp_function", "calculate"]

    mcp = FastMCP("test")
    mine = d2mcp.CodeBase("Example", "example/example")
    d2mcp.register(mcp, {**d2mcp.default_codebases(), "example": mine}, groups=("code",),
                   doc_suffix={"find_symbol": "    'example' is a source too."})
    tool = next(t for t in asyncio.run(mcp.list_tools()) if t.name == "find_symbol")
    assert "example" in tool.inputSchema["properties"]["source"]["enum"]
    assert tool.description.endswith("'example' is a source too.")


def test_standalone_server_without_data():
    mcp = build_server(refresh=False)
    assert _names(mcp) == TOOLS
    for name, args in [
        ("search_knowledge_base", {"query": "skills"}),
        ("read_d2r_guide", {}),
        ("search_game_data", {"query": "Enigma"}),
        ("game_data_coverage", {}),
        ("find_symbol", {"name": "D2SkillsTxt"}),
        ("compare_versions", {"source": "d2hausos", "path": "D2Game", "from_version": "v1.00", "to_version": "v1.01"}),
        ("d2moo_pull_requests", {}),
        ("decomp_search", {"version": "1.13c", "query": "Monsters"}),
        ("read_bin_table", {"path": "weapons.bin"}),
    ]:
        assert "set up" in _call(mcp, name, args), name
    assert _call(mcp, "calculate", {"code": "2 + 2"}) == "4"


if __name__ == "__main__":
    test_registers_every_tool_in_order()
    test_default_public_code_sources()
    test_groups_and_sources()
    test_standalone_server_without_data()
    print("ok")
