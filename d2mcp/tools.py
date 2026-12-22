"""
The tools, and register(), which adds them to a FastMCP server.

They're built per call to register() rather than at import, because some of their parameters depend on what the
host passes in: the `source` parameter of the code tools lists exactly the code sources given. That's also why
this module doesn't use `from __future__ import annotations`: the tools' annotations must be real objects.

Groups, in the order they're registered:
- knowledge  diablo2.org's knowledge base and download catalogue (library.py, d2r_guide.py)
- gamedata   the game's data tables by patch (gamedata.py, table_diff.py)
- code       game and server reconstructions, research specs and D2R modding repos (d2moo.py, d2r_json.py)
- decomp     Ghidra output of Blizzard's binaries (decomp.py)
- calc       a sandboxed calculator (calc.py)
- then any group with its own module, tools_<group>.py (see _EXTRA_ORDER)
"""

import asyncio
import importlib
import inspect
import json
import pkgutil
import re
from pathlib import Path
from typing import Callable, Literal

from . import calc, d2moo, d2r_guide, d2r_json, decomp, table_diff
from .d2moo import CodeBase
from .gamedata import D2R_VERSIONS, DEFAULT_VERSION, gamedata
from .library import format_bytes, library

CORE_GROUPS = ("knowledge", "gamedata", "code", "decomp", "calc")
# Further groups live in their own modules, d2mcp/tools_<group>.py, each exporting tools() -> list of functions.
# One that is present is a group; this is the order they register in, and any other tools_*.py follows by name.
_EXTRA_ORDER = ("modcheck", "archives", "sprites", "dropcalc", "breakpoints", "internals", "saves", "crashlog")


def _extra_groups() -> tuple[str, ...]:
    here = [str(Path(__file__).resolve().parent)]
    found = {m.name[len("tools_"):] for m in pkgutil.iter_modules(here) if m.name.startswith("tools_")}
    return tuple(g for g in _EXTRA_ORDER if g in found) + tuple(sorted(found - set(_EXTRA_ORDER)))


GROUPS = CORE_GROUPS + _extra_groups()

READ_CHUNK = 24_000  # characters of an article returned per read_article call
DATA_ROW_CHARS = 6000
VERSION_DIFF_BYTES = 60_000
_SAFE_PATH = re.compile(r"[\w./ +()\[\]{}@#,=~'&-]+")

NO_LIBRARY = ("The diablo2.org knowledge base isn't set up: nothing has been downloaded yet. It's fetched from the "
              "site when the server starts with background refresh on.")
NO_D2R_GUIDE = ("The D2R Data Guide isn't set up: clone github.com/ThePhrozenKeep/D2R-RotW-DataGuide into the data "
                "folder's repos/D2R-RotW-DataGuide.")
NO_GAME_DATA = ("The game data tables aren't set up: none have been imported. Import them from your own game files "
                "with `python -m d2mcp.tables` (see the README).")

D2R_SOURCES_DOC = """
    Diablo II: Resurrected modding sources (every result from them is D2R only, never Legacy or 1.13c): 'd2rmm'
    (D2RMM, the D2R mod manager: src/bridge/ModAPI.d.ts is the ModAPI that mod.js scripts call, D2RMM.readJson,
    writeJson, readTsv, writeTsv, readTxt, copyFile, getConfigJSON...; DOCS.md and README.md; and .claude/*.md, its
    notes on D2R's files, mechanics, the modding API and mod examples), 'd2rmm-mods' (D2RMM's own example mods, each
    a mod.js plus mod.json config: expanded stash/cube/inventory, stackable runes, loot colours...), 'd2r-vanilla'
    (unmodded D2R files from patch 2.4/2.5, before 2.6 and Reign of the Warlock: Data/Global/UI/Layouts/*.json, the
    UI layouts (hd and controller variants), Data/Local/Lng/strings/*.json, Additional Jsons/ items.json,
    uniques.json, sets.json (data/hd/items: item code to HD asset), missiles.json, monsters.json, plus 2.4's Excel
    .txt; read a JSON file by key with read_d2r_json), 'd2r-howto' (HighTechLowIQ's D2R modding guide: README.md
    walks through mod folders and -mod/-txt, new items with HD graphics, sets, stash tabs, maps, menus, runes, with
    the example mods' files under mods/), 'd2rl-plugins' (eezstreet's D2RLoader plugins for D2R 3.x and the ini
    options they add), 'd2r-spriteedit' (eezstreet's SpriteEdit: how D2R's .sprite format is read and written, in C#)
    and 'd2rai-toolkit' (Nugwa628's D2R engine, mechanics and format notes in knowledge/ and Python tools in modkit/)."""

DECOMP_DOC = """
    This is Ghidra's decompiled output of Blizzard's own binaries (every DLL and EXE of each patch), not source
    code: function names are Ghidra's (FUN_<address>, Ordinal_<n>, thunk_...) or ours, variables are Ghidra's, and
    strings appear as labels like s_Data_Global_Monsters__6fb75f54 (the string's first 32 characters, punctuation
    as _; labelled in 1.00 to 1.10 and partly 1.14d, but hardly at all in 1.11 to 1.13d). Reading it is code reading, not testing: say what the code appears to do, not that you ran it. Cite
    version, binary and address (e.g. 1.09d D2Game.dll FUN_6fce44f0 @6fce44f0). In public replies quote only short
    snippets (a few lines), never whole functions. 1.14b and 1.14d have every DLL merged into Game.exe. For clean
    names use D2MOO (1.10f) or Redivivus (1.14d) first; these dumps are for other patches and for checking what a
    given patch's binary really does."""


def _doc(f):
    """The docstring as it reads on a module-level function (continuation lines indented four spaces), however deep
    the function is nested here: it's sent as the tool's description as written."""
    lines = inspect.cleandoc(f.__doc__).split("\n")
    f.__doc__ = "\n".join([lines[0], *(("    " + line) if line else "" for line in lines[1:])])
    return f


def _add_doc(f, extra: str):
    f.__doc__ = (f.__doc__ or "").rstrip() + "\n" + extra.strip("\n")
    return f


def default_codebases() -> dict[str, CodeBase]:
    """The public game, server and Resurrected modding sources, by the name the tools' `source` takes."""
    return {**d2moo.codebases, **d2moo.d2r_codebases}


# ----------------------------------------------------------------------
# diablo2.org
# ----------------------------------------------------------------------


def _knowledge_tools() -> list[Callable]:
    @_doc
    def search_knowledge_base(query: str, category: str | None = None, limit: int = 8) -> str:
        """Search diablo2.org: the knowledge base (file guides for every data file such as Skills.txt, ItemStatCost.txt
        and CubeMain.txt, tutorials, references, Keep history) and the site's own pages (playing and modding guides,
        modding with AI, patches, history, and the mod, server, tool and community directory). Returns ranked articles
        with id, title, category, game version label, URL and the best-matching passage. Search with the file or column
        name and the specific terms the user used. category is an optional slug from the server instructions; limit is
        1 to 15."""
        if not library.ready:
            return NO_LIBRARY
        results = library.search_articles(query, max(1, min(limit, 15)), category or None)
        if not results:
            return "No articles matched. Try other terms, a file name, or no category."
        out = []
        for a in results:
            section, passage = library.passage(a, query)
            out.append(
                f"id: {a.id}\ntitle: {a.title}\ncategory: {a.category_title}\nversion label: {a.version_label or 'all versions'}\n"
                f"url: {a.url}\n{f'section: {section}{chr(10)}' if section else ''}passage: {passage}"
            )
        return "\n\n".join(out)

    @_doc
    def lookup_column(file: str, column: str) -> str:
        """Look up what a column does in a data file, e.g. file 'Skills.txt' and column 'srvdofunc'. Returns that
        column's entry from every file guide to the file, one per game version (1.10 to 1.14, 1.09, 1.08, 1.00 to
        1.06), with the section it's in, plus the Phrozen Keep's D2R Data Guide entry (Resurrected 3.x, Reign of the
        Warlock: type, description, value tables) and other articles that mention the column. Use it whenever a question names
        a column, and for each column you tell someone to set."""
        file, column = file.strip(), column.strip()
        if not column:
            raise ValueError("Give the column name.")
        if not library.ready and not d2r_guide.files():
            return NO_LIBRARY + " " + NO_D2R_GUIDE
        guides = library.file_guides(file) if file else []
        entries = library.column_entries(file, column) if guides else []
        parts = [
            f"guide: {a.title} (id {a.id})\nversion label: {a.version_label or 'all versions'}\nurl: {a.url}\n"
            f"{f'section: {section}{chr(10)}' if section else ''}\n{text}"
            for a, section, text in entries
        ]
        d2r = d2r_guide.column(file, column) if file else None
        if d2r:
            parts.append(f"guide: D2R Data Guide (Resurrected 3.x, Reign of the Warlock), {file}\n{d2r}")
        elif file and d2r_guide.has(file):
            parts.append(f"The D2R Data Guide to {file} has no entry for '{column}'. read_d2r_guide lists its columns.")
        if not guides:
            if not d2r_guide.has(file):
                parts.append(f"No file guide matches '{file}'. Give the data file's name, e.g. Skills.txt or ItemStatCost.txt.")
        elif not entries:
            parts.append(
                f"None of the guides to {file} has an entry for '{column}'. Check the spelling, or read one: "
                + ", ".join(f"{a.id} ({a.version_label or 'all versions'})" for a in guides)
            )
        mentions = library.column_mentions(column, {a.id for a, _, _ in entries})
        if mentions:
            parts.append("Also mentioned in: " + ", ".join(f"{a.id} ({a.title})" for a in mentions))
        return "\n\n---\n\n".join(parts)

    @_doc
    def read_d2r_guide(file: str = "") -> str:
        """The Phrozen Keep's Diablo II: Resurrected Data Guide (Reign of the Warlock edition) for one data file, e.g.
        'skills.txt' or 'enums': its overview and every column it documents, with the start of each description. Use
        lookup_column for one column's full entry, value tables included. Without file: the files it covers."""
        if not d2r_guide.files():
            return NO_D2R_GUIDE
        if not file.strip():
            return "D2R Data Guide files: " + ", ".join(d2r_guide.files())
        return d2r_guide.overview(file) or f"The D2R Data Guide has no page for '{file}'. Files: " + ", ".join(d2r_guide.files())

    @_doc
    def read_article(article: str, section: str | None = None, offset: int = 0) -> str:
        """Read a knowledge base article or site page as markdown, with its author, version label and URL. article is
        an id from search results (e.g. 'file-guides/skills-txt') or its diablo2.org URL. Long articles come in parts:
        the result lists the sections, so request one with section, or continue with offset."""
        if not library.ready:
            return NO_LIBRARY
        a = library.article(article)
        if not a:
            raise ValueError("No article with that id or URL. Use an id from search_knowledge_base.")
        body, start = a.body, max(0, offset)
        wanted = (section or "").strip().lower()
        if wanted:
            m = next((m for m in re.finditer(r"^(#{2,3}) (.+)$", body, re.M) if wanted in m.group(2).lower()), None)
            if not m:
                raise ValueError(f"No section matching '{section}'. Sections: {'; '.join(a.headings) or 'none'}")
            start = m.start()
        part = body[start : start + READ_CHUNK]
        header = (
            f"title: {a.title}\nurl: {a.url}\ncategory: {a.category_title}\nversion label: {a.version_label or 'all versions'}\n"
            + (
                f"source: diablo2.org's own page{f', updated {a.posted}' if a.posted else ''}\n"
                if a.site
                else f"posted by: {a.author}{f' ({a.credit})' if a.credit else ''}, {a.posted}\n"
            )
        )
        more = ""
        if start + READ_CHUNK < len(body):
            more = (
                f"\n\n[Part of a {len(body):,}-character article. Continue with offset={start + READ_CHUNK}, "
                f"or jump to a section: {'; '.join(a.headings)}]"
            )
        return f"{header}\n{part}{more}"

    @_doc
    def search_downloads(
        query: str,
        section: Literal["mods", "tools", "plugins", "game-files", "resources"] | None = None,
        available_only: bool = False,
    ) -> str:
        """Search the Phrozen Keep download catalogue: mods, modding tools, plugins (sounds, graphics, DLL code, maps),
        patch installers and clean game files. Returns id, title, version, category, status, size and a short
        description. Status "available" can be downloaded now, "pending" is saved but not hosted yet, "lost" means
        nobody has the file."""
        if not library.ready:
            return NO_LIBRARY
        results = library.search_downloads(query, 8, section or None, available_only)
        if not results:
            return "No downloads matched. Try broader terms or no section."
        return "\n\n".join(
            f"id: {d.id}\ntitle: {d.title}{f' ({d.version})' if d.version else ''}\ncategory: {d.category_path}\n"
            f"status: {d.status}\nsize: {format_bytes(d.bytes) or 'unknown'}\nuploaded: {d.uploaded or 'unknown'}\n"
            f"keep downloads: {d.keep_downloads}\nurl: {d.url}\ndescription: {d.description[:300]}"
            for d in results
        )

    @_doc
    def get_download(id: int) -> str:
        """Full details of one download by id from search_downloads: description, file name, size, checksum, dates,
        status and links."""
        if not library.ready:
            return NO_LIBRARY
        d = library.download(id)
        if not d:
            raise ValueError("No download with that id.")
        return json.dumps(
            {
                "id": d.id,
                "title": d.title,
                "version": d.version,
                "category": d.category_path,
                "status": d.status,
                "file": d.filename,
                "size": format_bytes(d.bytes),
                "sha256": d.sha256,
                "uploaded": d.uploaded,
                "keep_downloads": d.keep_downloads,
                "page": d.url,
                "direct_download": d.file_url or None,
                "description": d.description,
            },
            indent=1,
        )

    return [search_knowledge_base, lookup_column, read_d2r_guide, read_article, search_downloads, get_download]


# ----------------------------------------------------------------------
# Data tables (data/global/excel/*.txt) by patch
# ----------------------------------------------------------------------


def _data_version(version: str | None) -> str:
    if not gamedata.manifest:
        raise ValueError(NO_GAME_DATA)
    v = (version or DEFAULT_VERSION).strip().lstrip("v")
    if v not in gamedata.manifest:
        raise ValueError(f"No data for version '{version}'. Versions: {', '.join(gamedata.versions)}.")
    return v


def _fill_note(v: str, names: list[str]) -> str:
    """The version's caveat, when any of these tables came from its non-Blizzard fill."""
    m = gamedata.manifest[v]
    filled = {n.lower() for n in m.get("filled", [])}
    return f"\n\n[{v}: {m['note']}]" if v in D2R_VERSIONS or any(n.lower() in filled for n in names) else ""


def _data_coverage() -> str:
    return "\n".join(
        f"- {v}: {len(m['tables'])} tables"
        + (f"; not decoded yet: {', '.join(m['delta_only'])}" if m["delta_only"] else "")
        + (f". Note: {m['note']}" if m.get("note") else "")
        for v, m in gamedata.manifest.items()
    )


def _gamedata_tools() -> list[Callable]:
    @_doc
    def search_game_data(query: str, version: str | None = None, file: str | None = None, limit: int = 20) -> str:
        """Search the game's data tables (weapons.txt, UniqueItems.txt, Runes.txt, skills.txt...) for rows containing
        the text (case-insensitive), e.g. 'Enigma', 'Harlequin Crest', 'item_fastercastrate'. file optionally limits it
        to one table. Also searches that patch's patch.txt (Blizzard's version history) when file is unset or 'patch'.
        version: vanilla LoD '1.09d', '1.10', '1.11b', '1.12a', '1.13c', '1.13d' (the default) or '1.14d'; or
        Resurrected: 'd2r' (current 3.x tables with Reign of the Warlock: Warlock, heralds, desecrated zones, sunder
        charms; also strings-eng.txt, the English names) or 'd2r-base' (D2R's base tables without that content).
        1.12a, 1.13d and 1.14d lack many tables (weapons, armor, UniqueItems, SetItems, cubemain, skills...); the result
        says which, and 1.13c (complete, partly from a lightly modded copy) or 1.11b is the nearest full set. Then use read_game_data on a hit to see the whole row."""
        v = _data_version(version)
        q = query.lower().strip()
        if not q:
            return "Give some text to search for."
        names = gamedata.manifest[v]["tables"]
        if file and file.lower().removesuffix(".txt") != "patch":
            name = gamedata.file_name(v, file)
            if name is None:
                return gamedata.missing_note(v, file)
            names = [name]
        out = []
        for name in names:
            t = gamedata.table(v, name)
            for i, row in enumerate(t.rows):
                if q in "\t".join(row).lower():
                    cells = [f"{c}={x}" for c, x in zip(t.columns, row) if x.strip() and q in x.lower()]
                    out.append(f"{name} row {i}: {t.label(i)}  ({'; '.join(cells)[:200]})")
                    if len(out) >= limit:
                        break
            if len(out) >= limit:
                break
        if not file or file.lower().removesuffix(".txt") == "patch":
            for n, line in enumerate(gamedata.notes(v)):
                if q in line.lower() and len(out) < limit:
                    out.append(f"patch.txt line {n + 1}: {line.strip()[:200]}")
        gaps = gamedata.manifest[v]["delta_only"]
        note = f"\n\n[{v} lacks {len(gaps)} tables, including {', '.join(gaps[:8])}... Try 1.13c or 1.11b for those.]" if gaps else ""
        note += _fill_note(v, [line.split(" row ")[0] for line in out])
        if not out:
            return f"No rows in {v} contain '{query}'." + note
        return f"{v}:\n" + "\n".join(out) + note

    @_doc
    def read_game_data(file: str, row: str, version: str | None = None, columns: list[str] | None = None) -> str:
        """Show one row of a vanilla data table, column by column (empty columns left out), e.g. file='Runes.txt',
        row='Enigma' (the row's name or code, or 'row 12' from search_game_data). version: one patch as for
        search_game_data, or 'all' to compare the row across every patch that has the table: the first shows in full,
        later ones only the columns that changed. columns optionally limits which columns to show.
        With file='patch' it reads that patch's patch.txt around the line number given in row."""
        if not gamedata.manifest:
            return NO_GAME_DATA
        versions = gamedata.versions if (version or "").lower() == "all" else [_data_version(version)]
        if file.lower().removesuffix(".txt") == "patch":
            lines = gamedata.notes(versions[-1])
            start = max(0, int(re.sub(r"\D", "", row) or 1) - 1)
            return f"{versions[-1]} patch.txt, lines {start + 1}-{min(start + 120, len(lines))} of {len(lines)}:\n" + "\n".join(lines[start : start + 120])
        want = row.strip().lower()
        index = int(want[4:]) if re.fullmatch(r"row \d+", want) else None
        cols = {c.lower() for c in columns or []}
        out, previous, missing = [], None, []
        for v in versions:
            t = gamedata.table(v, file)
            if t is None:
                missing.append(v)
                continue
            if index is not None:
                i = index if index < len(t.rows) else None
            else:
                # The first column (the name, code or level) first, then the next two (MonLvl's row 15 has an AC of 90).
                i = next((i for i, r in enumerate(t.rows) if r and r[0].strip().lower() == want), None)
                if i is None:
                    i = next((i for i, r in enumerate(t.rows) if any(x.strip().lower() == want for x in r[:3])), None)
            if i is None:
                out.append(f"## {v}: no row '{row}' in {t.name}")
                continue
            cells = {c: x for c, x in zip(t.columns, t.rows[i]) if x.strip() and (not cols or c.lower() in cols)}
            if previous is None:
                shown = cells
                head = f"## {v} {t.name} row {i}: {t.label(i)}"
            else:
                shown = {c: cells.get(c, "(empty)") for c in {**previous, **cells} if cells.get(c) != previous.get(c)}
                head = f"## {v}: " + ("unchanged" if not shown else "changed")
            out.append(head + "".join(f"\n{c}: {x}" for c, x in shown.items()))
            previous = cells
        if not out:
            return gamedata.missing_note(versions[0], file)
        text = "\n\n".join(out)[:DATA_ROW_CHARS]
        text += "".join(_fill_note(v, [file.removesuffix(".txt") + ".txt"]) for v in versions if v not in missing)
        if missing:
            text += f"\n\n[{file} isn't available for {', '.join(missing)} (shipped as an undecoded patch delta or not in the source).]"
        return text

    @_doc
    def game_data_coverage() -> str:
        """Which patches' data tables are loaded (vanilla LoD and Resurrected), how many tables each has, and which ones are missing."""
        if not gamedata.manifest:
            return NO_GAME_DATA
        return (
            "Vanilla LoD data tables, from the Phrozen Keep's clean packs (1.09d, 1.10, 1.11b) and Blizzard's patch "
            "files (1.12a on). Blizzard's patches ship most tables as deltas against the 1.07 CD, which aren't decoded "
            "yet, so 1.12a, 1.13d and 1.14d are partial; 1.13c's are filled from a lightly modded patch_d2.mpq. "
            "Resurrected's current tables (d2r, d2r-base) come from blizzhackers/d2data, extracted from the game.\n" + _data_coverage()
        )

    @_doc
    def diff_tables(file: str, from_version: str, to_version: str, key_column: str | None = None, filter: str | None = None) -> str:
        """What changed in one data table between two patches, e.g. file='weapons.txt', from_version='1.10',
        to_version='1.13c'. Rows are matched by the table's key (code, name, index, skill, Id..., or key_column), not
        by position: lists rows added and removed, columns added and removed, and for each changed row only the cells
        that changed (column: old → new). filter keeps only rows whose key contains that text (e.g. 'Enigma', 'axe'):
        use it when the result is truncated. Versions as for search_game_data; 1.12a, 1.13d and 1.14d lack many
        tables, so diff against 1.13c or 1.11b. For one row across every patch, read_game_data version='all' is simpler."""
        try:
            a, b = _data_version(from_version), _data_version(to_version)
        except ValueError as e:
            return str(e)
        if "/" in file or "\\" in file or ".." in file:
            return "Give a table's file name only, e.g. 'weapons.txt'."
        for v in (a, b):
            if gamedata.file_name(v, file) is None:
                return gamedata.missing_note(v, file)
        old, new = gamedata.table(a, file), gamedata.table(b, file)
        try:
            text = table_diff.diff(old, new, a, b, key_column, filter)
        except ValueError as e:
            return str(e)
        return text + _fill_note(a, [old.name]) + _fill_note(b, [new.name])

    return [search_game_data, read_game_data, game_data_coverage, diff_tables]


# ----------------------------------------------------------------------
# Source code: D2MOO (1.10f game code), Redivivus (all of 1.14d), d2hausos (all of 1.00 to 1.09d), PvPGN (the server) and more
# ----------------------------------------------------------------------


def _d2r_label(cb: CodeBase) -> str:
    """A header that says what a source is where that matters: Resurrected, never mistaken for Legacy, or its note."""
    if cb.note:
        return f"[{cb.name}: {cb.note}]\n"
    if cb.game != "d2r":
        return ""
    era = " Files from D2R 2.4/2.5, before 2.6 and Reign of the Warlock: check a 3.x change against d2r_patches." if cb is d2moo.d2r_vanilla else ""
    return f"[{cb.name}: Diablo II: Resurrected, not Legacy or 1.13c.{era}]\n"


def _pulls_note(cb: CodeBase, paths: set[str] = frozenset(), query: str = "") -> str:
    """Points at open pull requests that change these files or match the query: pending fixes the code above lacks."""
    prs = {pr.number: pr for p in paths for pr in cb.pulls_touching(p)}
    if query:
        prs.update({pr.number: pr for pr in cb.search_pulls(query)})
    if not prs:
        return ""
    listed = "; ".join(f"#{pr.number} {pr.title}" for pr in sorted(prs.values(), key=lambda p: p.number))
    return f"\n[Open pull requests that touch this: {listed}. They're not merged; read them with {cb.name.lower()}_pull_requests.]"


def _code_tools(codebases: dict[str, CodeBase]) -> list[Callable]:
    if not codebases:
        return []
    Source = Literal[tuple(codebases)]
    default = "d2moo" if "d2moo" in codebases else next(iter(codebases))
    has_d2r = any(cb.game == "d2r" for cb in codebases.values())

    def _not_set_up(cb: CodeBase) -> str:
        """Why a source that was never downloaded can't answer; empty when its clone is on disk."""
        if cb.ready or cb.clone_dir.exists():
            return ""
        return (f"The {cb.name} source isn't set up: it hasn't been downloaded yet. It's cloned from GitHub when the "
                "server starts with background refresh on.")

    def _code(source: str) -> CodeBase:
        cb = codebases.get(source)
        if cb is None:
            raise ValueError(f"Unknown source '{source}'. Use one of: {', '.join(codebases)}.")
        if not cb.ready:
            if _not_set_up(cb):
                raise ValueError(_not_set_up(cb))
            raise ValueError(f"The {cb.name} source isn't loaded right now. Try the other source, or the knowledge base.")
        return cb

    @_doc
    def find_symbol(name: str, source: Source = default) -> str:
        """Find where a function, struct, enum value or macro is defined or declared, e.g. 'D2SkillsTxt' or
        'STATLIST_GetUnitStatUnsigned'. Returns file paths and line numbers, definitions first.
        source: 'd2moo' (1.10f game code: D2Common, D2Game; clean, well named) or 'redivivus' (all of 1.14d decompiled
        into C++: game code plus D2Client, D2Win, D2gfx, D2Sound, D2Net, Storm, Fog; names are reconstructions) or
        'd2hausos' (seperaGG's byte-matching decompilation of every DLL and EXE: 1.00 by default, and 1.01 to 1.09d with search_code's and read_code's version; link it, no credit line) or
        'pvpgn' (PvPGN, the private Battle.net and D2 realm server: bnetd, d2cs, d2dbs, and its conf/ templates) or
        'd2ds' (jaenster's d2-dedicated-server, in Zig: headless d2gs for 1.06b to 1.14d, realmd, d2ingress).
        For 1.14d, 'iblis-codex' is Legbreak's byte-matching Game.exe reconstruction in C++, 'd2-114d-codex'
        has Nugwa628's research specs and Ghidra tools, and 'd2gamma' is Nugwa628's Rust reimplementation.
        'd2history' has unofficial patch notes for 1.01 to 1.09d (unofficial_patch_notes/1.09d.md...), written from
        d2hausos's rebuilt source: start there for "what changed in patch X", then confirm in the code.
        The Diablo II: Resurrected sources (see search_code) work too, e.g. 'readJson' in 'd2rmm'."""
        cb = _code(source)
        hits = cb.find_symbol(name)
        if not hits:
            return "No definition found. Check the spelling, or try search_code with part of the name."
        return _d2r_label(cb) + "\n".join(f"{h.kind}: {h.path}:{h.line}  {h.text}" for h in hits)

    @_doc
    def search_code(query: str, path: str | None = None, source: Source = default, version: str = "") -> str:
        """Search the source for lines containing every word of the query (case-insensitive), e.g. 'srvdofunc'.
        Use it for column names from the data files, partial identifiers and comments. path optionally filters, e.g.
        'D2Game/src/SKILLS' (D2MOO), 'D2Client/UI' (Redivivus), 'src/d2cs' (PvPGN), 'apps/realmd' (d2ds) or
        'Layouts' (d2r-vanilla). Sources are as for find_symbol. For 1.14d, try 'Source/' in 'iblis-codex',
        'specs/data' in 'd2-114d-codex' for TSV field layouts (also specs for formats, items, treasure, combat
        and monsters), or 'crates/' in 'd2gamma' for Rust. Cite d2gamma as a reimplementation.
        version: for 'd2hausos' only, the patch to search: 'v1.00' (the default) to 'v1.09d' (see compare_versions).
        Returns up to 40 file:line hits."""
        cb = _code(source)
        if version.strip():
            hits = _versioned(cb, version.strip()).version_search(version.strip(), query, path or None)
            head = f"[{cb.name} {version.strip()}]\n"
            if not hits:
                return head + "No lines matched. Try fewer words, or another spelling."
            return head + "\n".join(f"{h.path}:{h.line}  {h.text}" for h in hits)
        hits = cb.search(query, path or None)
        if not hits:
            return _d2r_label(cb) + "No lines matched. Try fewer words, or another spelling." + _pulls_note(cb, query=query)
        return _d2r_label(cb) + "\n".join(f"{h.path}:{h.line}  {h.text}" for h in hits) + _pulls_note(cb, {h.path for h in hits}, query)

    if has_d2r:
        _add_doc(search_code, D2R_SOURCES_DOC)

    @_doc
    def read_code(path: str, start: int, end: int | None = None, source: Source = default, version: str = "") -> str:
        """Read lines of a source file, research spec or modding note, numbered, with a GitHub permalink to cite.
        Up to 300 lines per call.
        Start a little above a hit for context. source: the one the path came from, as for find_symbol and search_code.
        version: as for search_code ('d2hausos' only); give the same one the hit came from."""
        cb = _code(source)
        if version.strip():
            v = version.strip()
            path, body, start, end, total = _versioned(cb, v).version_read(v, path, start, end)
            return f"[{cb.name} {v}]\n{path} (lines {start}-{end} of {total})\nlink: {cb.version_url(v, path, start, end)}\n\n{body}"
        path, body, start, end, total = cb.read(path, start, end)
        return f"{_d2r_label(cb)}{path} (lines {start}-{end} of {total})\nlink: {cb.url(path, start, end)}{_pulls_note(cb, {path})}\n\n{body}"

    versioned = tuple(k for k, cb in codebases.items() if cb.versions)

    def _versioned(cb, version: str):
        if not cb.versions:
            raise ValueError(f"Only {', '.join(versioned) or 'no source'} has versions; leave version empty for {cb.name}.")
        if version not in cb.versions:
            raise ValueError(f"Unknown version. {cb.name} has: {', '.join(cb.versions)}.")
        return cb

    @_doc
    async def compare_versions(source: str, path: str, from_version: str, to_version: str) -> str:
        """What changed in the code between two patches: a git diff of a file or folder between version branches,
        a per-file summary first, then the changes, ignoring whitespace and #line directives. Only 'd2hausos'
        (seperaGG's byte-matching decompilation) has versions: 'v1.00' to 'v1.09d' ('v1.00', 'v1.01', 'v1.02', 'v1.03',
        'v1.04b', 'v1.04c', 'v1.05', 'v1.05b', 'v1.06', 'v1.06b', 'v1.07', 'v1.08', 'v1.09', 'v1.09b', 'v1.09d'), one branch each; search_code and read_code
        take the same version to read one.
        path: repo-relative, e.g. 'D2Game/AI' or 'D2Common/Skills.cpp' (find it with search_code first; '.' is the
        whole repo, usually too big). The diff is capped at 60 KB: when it's truncated, narrow the path to a subfolder
        or file from the summary. Use it for "what changed between 1.00 and 1.01 in X". For a patch's overview, read its
        notes first (read_code 'unofficial_patch_notes/1.09d.md', source='d2history'). It's code reading only: say
        which two versions you compared, link the compare page or the branches it gives, describe what the code does
        differently, and don't claim gameplay effects the diff doesn't show. Cite short snippets, never whole files."""
        cb = codebases.get(source)
        if cb is None or not cb.versions:
            return f"Only {', '.join(versioned) or 'no source'} has version branches to compare, not '{source}'."
        allowed = ", ".join(cb.versions)
        if from_version not in cb.versions or to_version not in cb.versions:
            return f"Unknown version. {cb.name} has: {allowed}."
        if from_version == to_version:
            return "Pick two different versions."
        if _not_set_up(cb):
            return _not_set_up(cb)
        p = path.strip().replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        p = p.rstrip("/") or "."
        parts = p.split("/")
        if (p.startswith(("/", "-", ":")) or ".." in parts or any(part.startswith("-") for part in parts)
                or not _SAFE_PATH.fullmatch(p) or len(p) > 300):
            return "Give a repo-relative path such as 'D2Game/AI' or 'D2Common/Skills.cpp' (no '..', no leading '/' or '-')."
        try:
            diff = await asyncio.to_thread(cb.version_diff, p, from_version, to_version, VERSION_DIFF_BYTES)
        except ValueError as e:
            return str(e)
        where = "" if p == "." else f"/{p}"
        head = (f"[{cb.name}: Diablo II {from_version.lstrip('v')} vs {to_version.lstrip('v')}, decompiled source, "
                f"diff of {p} ignoring whitespace and #line. Compare: {cb.web_url}/compare/{from_version}...{to_version} "
                f"Branches: {cb.web_url}/tree/{from_version}{where} and {cb.web_url}/tree/{to_version}{where} "
                "(link the repo, no credit line naming the author)]\n")
        if not diff:
            return head + f"No code changes in {p} between {from_version} and {to_version}."
        return head + diff

    tools = [find_symbol, search_code, read_code, compare_versions]

    json_sources = tuple(k for k, cb in codebases.items() if cb.game == "d2r" and k not in ("d2r-spriteedit", "d2rai-toolkit"))
    if json_sources:
        json_default = "d2r-vanilla" if "d2r-vanilla" in json_sources else json_sources[0]

        @_doc
        def read_d2r_json(file: str, key: str | None = None, source: Literal[json_sources] = json_default) -> str:
            """Read a Diablo II: Resurrected JSON file by key: a UI layout (e.g. 'hireablespanelhd.json',
            'bankexpansionlayouthd.json', 'controller/characterstatspanelhd.json'), the HD item art map ('items.json':
            item code to data/hd/items asset; 'uniques.json', 'sets.json'), 'missiles.json', 'monsters.json' or a strings
            file ('item-names.json'). Without key it outlines the file: a layout's widget tree (type and name of each
            widget, children indented), or a list's keys. key: a widget name in a layout ('HireablesPanel', 'Template'),
            an item code ('hax'), a strings Key, or a dotted path ('fields.rect'). source: 'd2r-vanilla' (the default:
            unmodded files from D2R 2.4/2.5, before Reign of the Warlock), or 'd2r-howto' or 'd2rmm-mods' for a mod's own
            JSON (modified copies, so say so). These are D2R only; Legacy has no JSON. Find files with search_code first."""
            cb = _code(source)
            want = file.strip().replace("\\", "/").lstrip("/")
            if not want.lower().endswith(".json"):
                want += ".json"
            paths = [p for p in cb.files if p.lower() == want.lower()] or [
                p for p in cb.files if p.lower().endswith("/" + want.lower())]
            if not paths:
                return f"No '{want}' in {cb.name}. Use search_code with source='{source}' to find the file."
            # The PC (non-controller) copy first when a name is in both.
            paths.sort(key=lambda p: ("/controller/" in p.lower(), len(p)))
            path = paths[0]
            try:
                data = d2r_json.parse("\n".join(cb.files[path]))
            except ValueError as e:
                return f"{path} isn't valid JSON even after removing comments ({e}). read_code shows it as text."
            head = _d2r_label(cb) + f"{path}\nlink: {cb.url(path)}\n" + (
                f"Also: {', '.join(paths[1:4])}\n" if len(paths) > 1 else "") + "\n"
            if not key:
                return head + d2r_json.summary(data)
            found = d2r_json.find(data, key)
            if found is None:
                return head + f"No '{key}' in it.\n\n" + d2r_json.summary(data)[:3000]
            return head + d2r_json.render(found)

        tools.append(read_d2r_json)

    if "d2moo" in codebases:
        @_doc
        def d2moo_pull_requests(query: str | None = None, number: int | None = None, offset: int = 0) -> str:
            """D2MOO's open pull requests: bug fixes and new code that are written but still awaiting review, so they're
            not in the master code that search_code and read_code show. Check them whenever D2MOO's code bears on an answer.
            With no arguments, lists them all. query keeps the ones whose title, description, files or diff contain every
            word, e.g. 'vendor' or 'SUnitNpc'. number shows one PR's description and full diff; for a long diff, continue
            with the offset the result gives. Cite the PR link and say it's unmerged and may change in review."""
            cb = codebases["d2moo"]
            if not cb.pulls and _not_set_up(cb):
                return _not_set_up(cb)
            if number is not None:
                pr = next((p for p in cb.pulls if p.number == number), None)
                if pr is None:
                    return f"No open pull request #{number}. It may be merged or closed: list the open ones with no arguments."
                diff = "\n\n".join(f"--- {f['path']} ({f['status']}, +{f['additions']} -{f['deletions']})\n{f['patch'] or '(no diff shown)'}" for f in pr.files)
                head = (
                    f"#{pr.number} {pr.title}{' (draft)' if pr.draft else ''} by {pr.author}, updated {pr.updated}\nlink: {pr.url}\n\n"
                    f"{pr.body.strip() or '(no description)'}\n\n"
                ) if offset == 0 else f"#{pr.number}, diff from offset {offset}:\n"
                part = diff[offset : offset + READ_CHUNK]
                more = f"\n\n[Diff is {len(diff):,} characters. Continue with offset={offset + READ_CHUNK}.]" if offset + READ_CHUNK < len(diff) else ""
                return head + part + more
            prs = cb.search_pulls(query) if query else cb.pulls
            if not prs:
                return "No open pull requests match." if query else "No open pull requests (or the list isn't loaded yet)."
            return "\n".join(
                f"#{pr.number} {pr.title}{' (draft)' if pr.draft else ''} by {pr.author}, updated {pr.updated}, "
                f"{len(pr.files)} file{'s' if len(pr.files) != 1 else ''}: {', '.join(pr.paths[:6])}{' ...' if len(pr.files) > 6 else ''}  {pr.url}"
                for pr in sorted(prs, key=lambda p: -p.number)
            )

        tools.append(d2moo_pull_requests)

    return tools


# ----------------------------------------------------------------------
# Ghidra decompiles of Blizzard's binaries (decomp.py)
# ----------------------------------------------------------------------


def _decomp_tools() -> list[Callable]:
    @_doc
    def decomp_search(version: str, query: str, binary: str | None = None) -> str:
        """Search one patch's decompiled binaries for a string literal (e.g. 'Data\\Global\\Monsters'), a constant
        (decimal or 0x hex; both spellings match) or a function name (e.g. 'FUN_6fc31020', 'Ordinal_10079').
        version: '1.00' to '1.14d' (the error lists them). binary optionally limits it to one, e.g. 'D2Game.dll',
        'D2Client', 'Game.exe'. Returns up to 30 hits as binary, function name, address and the matching line; read one
        with decomp_function."""
        try:
            return decomp.search(version, query, binary)
        except ValueError as e:
            return str(e)

    @_doc
    def decomp_function(version: str, binary: str, function_or_address: str) -> str:
        """One function's decompiled C from a patch's binary, by name (e.g. 'FUN_6fce44f0') or address ('6fce44f0' or
        '0x6fce44f0'; an address inside a function gives the function containing it). version and binary as for
        decomp_search. Up to 250 lines; says when it's truncated."""
        try:
            return decomp.function(version, binary, function_or_address)
        except ValueError as e:
            return str(e)

    return [_add_doc(decomp_search, DECOMP_DOC), _add_doc(decomp_function, DECOMP_DOC)]


# ----------------------------------------------------------------------
# Calculator (calc.py)
# ----------------------------------------------------------------------


def _calc_tools() -> list[Callable]:
    @_doc
    def calculate(code: str) -> str:
        """Run numbers instead of estimating them: drop odds over N runs, expected values, rune maths, breakpoints,
        frame counts, small Monte Carlo sims. code is a tiny Python subset: numbers, strings, lists, dicts,
        arithmetic, assignments, if/for/while, comprehensions, print(), list/dict/set/string methods, and these
        functions: abs min max sum round len range int float str sorted enumerate zip any all divmod pow format,
        sqrt exp log log10 log2 floor ceil comb perm factorial gcd prod fsum pi e inf, mean median stdev, random
        randint uniform choice choices shuffle sample seed. No imports or files. It ends after 5 s of CPU or 256 MB.
        The value of the last line is shown, plus anything printed. Example:
        'p = 1/2950\\nruns = 500\\nprint(f"{1-(1-p)**runs:.1%} for at least one")'. Show the result, not the code,
        unless someone asks how you worked it out; for a sim, say it's a simulation and how many trials."""
        return calc.run(code)

    return [calculate]


def build_tools(codebases: dict[str, CodeBase] | None = None, groups: tuple[str, ...] = GROUPS) -> dict[str, Callable]:
    """The tool functions of the given groups, by name, in registration order. codebases: the code sources the
    code tools offer, by the name their `source` parameter takes (default: default_codebases())."""
    unknown = set(groups) - set(GROUPS)
    if unknown:
        raise ValueError(f"Unknown group {', '.join(sorted(unknown))}. Groups: {', '.join(GROUPS)}.")
    if codebases is None:
        codebases = default_codebases()
    made = {
        "knowledge": _knowledge_tools,
        "gamedata": _gamedata_tools,
        "code": lambda: _code_tools(codebases),
        "decomp": _decomp_tools,
        "calc": _calc_tools,
    }
    def make(g: str) -> list[Callable]:
        if g in made:
            return made[g]()
        return importlib.import_module(f"{__package__}.tools_{g}").tools()

    return {f.__name__: f for g in GROUPS if g in groups for f in make(g)}


def register(mcp, codebases: dict[str, CodeBase] | None = None, groups: tuple[str, ...] = GROUPS,
             doc_suffix: dict[str, str] | None = None, doc_override: dict[str, str] | None = None) -> dict[str, Callable]:
    """Add the tools to a FastMCP server and return them by name.

    codebases: the code sources for find_symbol, search_code, read_code and the rest of the code group, by the name
    `source` takes; default_codebases() plus your own CodeBase objects, say. Keep the same dict for
    refresh.start_jobs, which loads and updates them.
    groups: which groups to add (see GROUPS). Tools are listed in the order they're registered, so a host that wants
    its own tools in between can call register once per group.
    doc_suffix: text to append to a tool's description, by tool name (to describe sources you added).
    doc_override: a whole replacement description, by tool name (when your data differs from what the text says).
    """
    tools = build_tools(codebases, groups)
    for name, f in tools.items():
        if doc_override and name in doc_override:
            f.__doc__ = doc_override[name]
        if doc_suffix and name in doc_suffix:
            _add_doc(f, doc_suffix[name])
        mcp.add_tool(f)
    return tools
