---
name: d2-mcp
description: Use D2-MCP tools whenever working with Diablo II (Legacy 1.00-1.14d or Resurrected) MPQ archives, .txt/.bin data tables, .tbl/JSON string tables, .dc6/.dcc/.cof sprites, .d2s saves, breakpoints, drop odds, decompiled game binaries, or Phrozen Keep knowledge base lookups. Never write throwaway scripts to read MPQs or parse D2 binary formats when D2-MCP is connected.
---

# Diablo II Modding with D2-MCP

## Golden Rule

**Never compile or write ad-hoc Python, C, or Rust scripts to read Diablo II MPQ archives, `.tbl` string tables, compiled `.bin` tables, `.dc6`/`.dcc`/`.cof` sprites, or `.d2s` saves when D2-MCP is available.** Use D2-MCP's built-in tools so work stays fast, verified, and consistent across conversations and context compactions.

Always state which game version (e.g. `1.09d`, `1.13c`, `1.14d`, `d2r`) or archive an answer comes from.

## Quick Tool Guide

### Archives & Game Files (local stdio server)
- **Inspect / read MPQs:** `mpq_list`, `mpq_read`, `mpq_extract`, `mpq_create`
- **Strings (`.tbl` and D2R JSON):** `read_strings`, `tbl_to_json`, `json_to_tbl`, `check_strings`
- **Compiled `.bin` tables:** `bin_table_info`, `read_bin_table`

### Data Tables & Mod Checking
- **Vanilla tables by patch:** `search_game_data`, `read_game_data`, `diff_tables`, `game_data_coverage`
- **Column docs:** `lookup_column`, `read_d2r_guide`
- **Mod diffs & linting (local):** `mod_changes`, `lint_tables`

### Sprites & Animations (local stdio server)
- `sprite_info`: directions, frames, sizes, offsets, COF layers and draw order
- `sprite_to_png`: decode DC6/DCC frames or sheets to PNG
- `png_to_dc6`, `png_to_dcc`: encode PNG frames back to DC6/DCC

### Source Code, Knowledge Base & Decomp
- **Knowledge base:** `search_knowledge_base`, `read_article`, `search_downloads`, `get_download`
- **Reconstructions & D2R repos:** `find_symbol`, `search_code`, `read_code`, `compare_versions`, `read_d2r_json`, `d2moo_pull_requests`
- **Decompiled binaries (Ghidra):** `decomp_search`, `decomp_function`, `function_across_versions`, `function_fingerprint`

### Gameplay Math & Saves
- **Drops & combat:** `drop_chances`, `monster_stats`, `item_affixes`, `hit_chance`, `calculate`
- **Breakpoints:** `frame_breakpoints`, `attack_speed`
- **Character saves (local):** `inspect_save`

## Best Practices
- Prefer `read_game_data` / `search_game_data` / `lookup_column` over guessing table columns or patch mechanics from memory.
- Prefer `mpq_list` with a narrow `pattern` before `mpq_read` or `mpq_extract`.
- For `.tbl` edits, convert with `tbl_to_json` and rebuild with `json_to_tbl` so the hash table and CRC-16 checksum stay valid.
- When citing Ghidra decomp output (`decomp_function`), state that it is code reading (not a live game test) and include version, binary, and address.
