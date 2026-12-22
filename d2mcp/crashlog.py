"""
Diablo II crash log parser and plain-language explainer (D2YYMMDD.txt in the game folder).

The game appends to the day's log on every start and every crash. A crash block starts with a
`PROGRAM:` header, followed by either `***** UNHANDLED EXCEPTION` (fault address + module) or a
`Halt` assertion (source line + expression/address), and a list of loaded modules. `Error opening
file:` lines right before the crash name missing game assets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class CrashModule:
    name: str
    base: int
    size: int


@dataclass
class Crash:
    time: str = ""
    kind: str = "exception"  # "exception" or "halt"
    what: str = ""
    module: str | None = None
    offset: int | None = None
    line: int | None = None
    address: int | None = None
    failed_files: list[str] = field(default_factory=list)


@dataclass
class Explanation:
    cause: str
    title: str
    detail: str
    known: bool


_TIME_PREFIX = re.compile(r"^\d{2}:\d{2}:\d{2}\.\d+\s+")
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
_MODULE_RE = re.compile(r"Base:([0-9a-fA-F]+)[hH]\s+Size:([0-9a-fA-F]+)[hH]\s+Name:(\S+)")
_LINE_RE = re.compile(r"line #(\d+)")


def _strip_time(raw: str) -> str:
    m = _TIME_PREFIX.match(raw)
    return raw[m.end():] if m else raw


def _parse_hex(s: str) -> int | None:
    try:
        return int(s, 16)
    except ValueError:
        return None


def _trailing_address(s: str) -> int | None:
    t = s.rstrip()
    run = 0
    for ch in reversed(t):
        if ch in "0123456789abcdefABCDEF":
            run += 1
        else:
            break
    if run < 6:
        return None
    return _parse_hex(t[len(t) - min(run, 8):])


def parse_crash_log(text: str) -> list[Crash]:
    """Parse every crash in a Diablo II D2YYMMDD.txt log, oldest first."""
    out: list[Crash] = []
    failed: list[str] = []
    cur: Crash | None = None
    modules: list[CrashModule] = []

    def finish() -> None:
        nonlocal cur
        if cur is not None:
            if cur.address is not None and cur.module is None:
                for m in modules:
                    if m.base <= cur.address < m.base + m.size:
                        cur.module = m.name
                        cur.offset = cur.address - m.base
                        break
            if cur.what or cur.module is not None:
                out.append(cur)
            cur = None
        modules.clear()

    for raw in text.splitlines():
        line = _strip_time(raw)
        if line.startswith("SE Realm startup at") or "Diablo II running under" in line:
            finish()
            failed.clear()
            continue
        if line.startswith("Error opening file:"):
            failed.append(line[len("Error opening file:"):].strip())
            if len(failed) > 20:
                failed.pop(0)
            continue
        if line.startswith("PROGRAM:"):
            finish()
            cur = Crash(failed_files=list(failed))
            failed.clear()
            continue
        if cur is None:
            continue

        if line.startswith("TIME:"):
            t = line[len("TIME:"):].lstrip()
            m = _TIMESTAMP.match(t)
            if m:
                cur.time = m.group(0)
        if line.startswith("*"):
            rest = line.lstrip("*").lstrip()
            if rest.startswith("UNHANDLED EXCEPTION:"):
                cur.kind = "exception"
                parts = rest[len("UNHANDLED EXCEPTION:"):].split()
                cur.what = parts[0] if parts else ""
        if line.startswith("Fault address:"):
            parts = line[len("Fault address:"):].split()
            if len(parts) >= 2:
                addr_s, sec_s = parts[0], parts[1]
                file_s = " ".join(parts[2:])
                cur.address = _parse_hex(addr_s)
                if ":" in sec_s and file_s and "unknown" not in file_s.lower():
                    section, off_s = sec_s.split(":", 1)
                    if section != "00":
                        cur.module = file_s.replace("/", "\\").rsplit("\\", 1)[-1].strip()
                        off = _parse_hex(off_s)
                        if off is not None:
                            cur.offset = off + (0x1000 if section == "01" else 0)
        if line.startswith("Halt") and (len(line) == 4 or not (line[4].isalnum() or line[4] == "_")):
            cur.kind = "halt"
        if line.startswith("Location"):
            rest = line[len("Location"):].lstrip()
            if rest.startswith(":"):
                lm = _LINE_RE.search(rest[1:])
                if lm:
                    cur.kind = "halt"
                    cur.line = int(lm.group(1))
        if line.startswith("Expression"):
            rest = line[len("Expression"):].lstrip()
            if rest.startswith(":"):
                expr = rest[1:].strip()
                if expr:
                    cur.what = expr
                    addr = _trailing_address(expr)
                    if addr is not None:
                        cur.address = addr
        mm = _MODULE_RE.search(line)
        if mm:
            base = _parse_hex(mm.group(1))
            size = _parse_hex(mm.group(2))
            if base is not None and size is not None:
                modules.append(CrashModule(mm.group(3), base, size))

    finish()
    return out


def levels_entry_lookup(levels_txt: str) -> Callable[[str], list[str]]:
    """Build a lookup from EntryFile stem (case-insensitive) to level names from Levels.txt."""
    by_entry: dict[str, list[str]] = {}
    lines = levels_txt.splitlines()
    if not lines:
        return lambda _name: []
    headers = [h.strip().lower() for h in lines[0].split("\t")]
    try:
        entry_col = headers.index("entryfile")
    except ValueError:
        return lambda _name: []
    name_col = headers.index("name") if "name" in headers else 0
    for row_s in lines[1:]:
        cells = row_s.split("\t")
        if entry_col >= len(cells):
            continue
        entry = cells[entry_col].strip().lower()
        if not entry or entry == "0":
            continue
        name = cells[name_col].strip() if name_col < len(cells) else ""
        if name:
            by_entry.setdefault(entry, []).append(name)
    return lambda stem: by_entry.get(stem.lower(), [])


def explain_crash(crash: Crash, levels_with_entry: Callable[[str], list[str]] | None = None) -> Explanation:
    """Return a plain-language explanation of one parsed Diablo II crash."""
    if crash.module is None and crash.address is not None:
        where = f"at address {crash.address:#x}, outside the game's code"
    else:
        mod = crash.module or "an unknown module"
        off = f" +{crash.offset:#x}" if crash.offset is not None else ""
        ln = f", line {crash.line}" if crash.line is not None else ""
        where = f"in {mod}{off}{ln}"

    last_failed = crash.failed_files[-1] if crash.failed_files else None
    mod_lc = (crash.module or "").lower()
    halt = crash.kind == "halt"

    def in_range(lo: int, hi: int) -> bool:
        return crash.address is not None and lo <= crash.address <= hi

    if last_failed:
        up = last_failed.lower().replace("/", "\\")
        pos = up.rfind("\\expansion\\")
        if pos >= 0 and up.endswith(".dc6") and "\\" not in up[pos + 11:]:
            name = last_failed[pos + 11:-4]
            levels = levels_with_entry(name) if (name and levels_with_entry) else []
            title = (f'The loading-screen image "{name}.dc6" doesn\'t exist' if name
                     else "A level's loading-screen image (EntryFile) is empty")
            which = f'"{name}.dc6"' if name else "an image with no name"
            used = f" Levels using it: {', '.join(levels)}." if levels else ""
            return Explanation(
                cause="entry_image",
                title=title,
                detail=(f"Levels.txt's EntryFile names the picture shown while a level loads "
                        f"(data/local/ui/eng/expansion/<EntryFile>.dc6). The game couldn't open {which} and "
                        f"crashed on the loading screen.{used} Set EntryFile to an image the game has "
                        "(Harrogath's is A5L1)."),
                known=True,
            )

    if halt and (in_range(0x6FB117A0, 0x6FB11840)
                 or ("d2client" in mod_lc and crash.line is not None and 965 <= crash.line <= 967)):
        return Explanation(
            cause="automap_range",
            title="A level is placed too far out in its act (automap positions overflow)",
            detail=("The automap stores positions in 16 bits: a level whose Levels.txt OffsetX - OffsetY or "
                    "OffsetX + OffsetY is too large halts the game as soon as a player, NPC or object is added "
                    "to the automap. Move the level's OffsetX/OffsetY closer to its act origin."),
            known=True,
        )

    if halt and crash.line == 1310 and crash.address == 0x6FDBD027:
        return Explanation(
            cause="automap_cel",
            title="AutoMap.txt has a rule without a valid picture (Cel1 = -1)",
            detail=("The game stops loading when an AutoMap.txt row starts with Cel1 = -1. Remove the empty "
                    "rule and rebuild AutoMap.bin from the corrected table."),
            known=True,
        )

    if halt and (in_range(0x6FD5C060, 0x6FD5C680)
                 or (crash.line in (2239, 2240) and (crash.address is None or in_range(0x6FD50000, 0x6FDF9000)))):
        axis = "height" if crash.line == 2240 else "width"
        return Explanation(
            cause="preset_size",
            title="A preset level's DS1 map isn't the size Levels.txt expects",
            detail=(f"When building a preset level, D2Common checks that the DS1's {axis} matches the level's "
                    "Levels.txt SizeX/SizeY (the DS1 dimension minus one, across all difficulties). Update "
                    "SizeX/SizeY in Levels.txt (and SizeX/SizeY in LvlPrest.txt if applicable) to match the DS1."),
            known=True,
        )

    if halt and in_range(0x6FB11900, 0x6FB11A40):
        return Explanation(
            cause="automap_reveal",
            title="A non-town level has LvlPrest AutoMap = 1",
            detail=("Only the five towns may have AutoMap = 1 in LvlPrest.txt; for any other level the game "
                    "halts while entering it. Set AutoMap to 0."),
            known=True,
        )

    if "d2lang" in mod_lc or (halt and crash.line == 208 and crash.address is not None and crash.address < 0x01000000):
        return Explanation(
            cause="string_table",
            title="A string table (.tbl) is damaged or its CRC checksum is wrong",
            detail=("The game checks each .tbl in data/local/lng at startup; a table saved without updating "
                    "its CRC-16 checksum halts D2Lang. Rebuild the .tbl with a tool that writes the checksum "
                    "(such as json_to_tbl)."),
            known=True,
        )

    if last_failed:
        f = last_failed.replace("\\", "/")
        low = f.lower()
        if low.endswith(".dt1"):
            kind, hint = ("tile library (DT1)",
                          "A level type in LvlTypes.txt lists it and the map's Dt1Mask selects it. "
                          "Supply the DT1 there or remove it from the level type.")
        elif low.endswith(".ds1"):
            kind, hint = ("map (DS1)",
                          "LvlPrest.txt points at it (File1-File6). Check the path and that the file is in the mod.")
        elif low.endswith((".dcc", ".cof")) or any(p in low for p in ("/objects/", "/monsters/", "/chars/")):
            kind, hint = ("sprite",
                          "An object, NPC or monster uses graphics that aren't in the game or mod.")
        elif low.endswith(".tbl"):
            kind, hint = ("string table", "Check the file exists in data/local/lng/<language>.")
        else:
            kind, hint = ("file", "Check the path exists in the mod or the game's archives.")
        base = f.rsplit("/", 1)[-1]
        return Explanation(
            cause="missing_file",
            title=f"The game couldn't open a {kind}: {base}",
            detail=f"{f}. {hint} (The crash itself was {where}.)",
            known=True,
        )

    what = "The game stopped on an internal check" if halt else f"The game crashed ({crash.what or 'unknown error'})"
    expr = f' "{crash.what}".' if halt and crash.what else ""
    return Explanation(
        cause="unknown",
        title=f"{what} {where}",
        detail=(f"This crash isn't a recognised map/table pattern.{expr} Look up the module offset or "
                "source line with decomp_function / find_symbol to inspect the failing check."),
        known=False,
    )
