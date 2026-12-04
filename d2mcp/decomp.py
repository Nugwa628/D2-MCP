"""
Read Ghidra decompile dumps of Diablo II's binaries, one folder per game version ('1.00' to '1.14d') in the
folder the DECOMP_DIR environment variable names. Each version folder holds <binary>.c (e.g. D2Game.dll.c), the
whole binary's decompiled C with every function headed '/* ==== <addr> <name> ==== */' (or
'... (table-only...) ==== */' for one reached only through a function-pointer table). The dumps are your own:
made offline with Ghidra from your game files, never fetched. Used by the decomp_search and decomp_function
tools. Read-only, and never takes a path from the caller: versions and binaries are checked against what's on
disk. Without DECOMP_DIR the tools say they aren't set up.
"""

from __future__ import annotations

import bisect
import os
import re
from pathlib import Path

_dir = os.environ.get("DECOMP_DIR", "").strip()
DECOMP_DIR = Path(_dir).expanduser() if _dir else None

VERSION_RE = re.compile(r"\d\.\d\d[a-z]?")
HEADER_RE = re.compile(r"^/\* ==== ([0-9a-fA-F]+) (\S+)( \(table-only[^)]*\))? ==== \*/$", re.M)
LABEL_CHARS = 32  # Ghidra names a string s_<its first 32 characters, punctuation as _>_<addr>

MAX_HITS = 30
PER_BINARY = 10  # when searching every binary, so one busy DLL doesn't hide the rest
LINE_CHARS = 220
MAX_FUNCTION_LINES = 250


def _version_key(v: str):
    m = re.fullmatch(r"(\d)\.(\d\d)([a-z]?)", v)
    return (int(m[1]), int(m[2]), m[3]) if m else (99, 99, v)


def versions() -> list[str]:
    if DECOMP_DIR is None or not DECOMP_DIR.is_dir():
        return []
    return sorted((p.name for p in DECOMP_DIR.iterdir() if p.is_dir() and VERSION_RE.fullmatch(p.name)), key=_version_key)


def check_version(version: str) -> str:
    v = (version or "").strip().lstrip("vV")
    have = versions()
    if DECOMP_DIR is None:
        raise ValueError("The decompiled binaries aren't set up: set DECOMP_DIR to a folder of Ghidra output, "
                         "one subfolder per game version (see the README).")
    if not have:
        raise ValueError("The decompiled binaries aren't available on this machine right now.")
    if v not in have:
        raise ValueError(f"No decompiled binaries for version '{version}'. Versions: {', '.join(have)}.")
    return v


def binaries(version: str) -> list[str]:
    """The binaries decompiled for a version, e.g. 'D2Game.dll', 'Game.exe'."""
    folder = DECOMP_DIR / check_version(version)
    return sorted((p.name.removesuffix(".c") for p in folder.glob("*.c") if p.is_file()), key=str.lower)


def check_binary(version: str, binary: str) -> str:
    """The binary's name as on disk; 'd2game', 'D2Game.dll' and 'd2game.dll.c' all work."""
    have = binaries(version)
    want = (binary or "").strip().lower().removesuffix(".c")
    for b in have:
        if want in (b.lower(), b.lower().rsplit(".", 1)[0]):
            return b
    merged = " (1.14b and later merged the DLLs into Game.exe)" if _version_key(check_version(version)) >= (1, 14, "") else ""
    raise ValueError(f"No binary '{binary}' in {version}{merged}. Binaries: {', '.join(have)}.")


def _text(version: str, binary: str) -> str:
    return (DECOMP_DIR / version / f"{binary}.c").read_text(encoding="latin-1")


def _headers(text: str) -> tuple[list[int], list[tuple[str, str, bool]]]:
    """Offsets of every function header, and each one's (address, name, table-only)."""
    offs, info = [], []
    for m in HEADER_RE.finditer(text):
        offs.append(m.start())
        info.append((m[1].lower(), m[2], bool(m[3])))
    return offs, info


def _pattern(query: str) -> tuple[re.Pattern, str]:
    """A regex for the query, and what kind of search it is. A number (decimal or 0x hex) matches as a constant in
    either base; text matches as written (case-insensitive) and, when it has punctuation or spaces, also as the
    Ghidra label of a string that contains it."""
    q = query.strip()
    if re.fullmatch(r"-?(0x[0-9a-fA-F]+|\d+)", q):
        neg = q.startswith("-")
        n = int(q.lstrip("-"), 0)
        alts = [f"0x0*{n:x}", str(n)] if n >= 10 else [str(n), f"0x0*{n:x}"]
        if neg:
            alts = [f"-{a}" for a in alts]
        return re.compile(r"(?<![\w.])(?:" + "|".join(alts) + r")(?![\w.])", re.I), f"constant {n} / 0x{n:x}"
    alts = [re.escape(q)]
    label = re.sub(r"[^A-Za-z0-9]", "_", q.replace("\\\\", "\\"))[:LABEL_CHARS]
    if label != q and len(label.strip("_")) >= 3:
        alts.append(r"\bs_\w*" + re.escape(label))
    return re.compile("|".join(alts), re.I), "text" + (f" (strings as Ghidra labels: s_...{label}...)" if len(alts) > 1 else "")


def search(version: str, query: str, binary: str | None = None) -> str:
    v = check_version(version)
    if len((query or "").strip()) < 2:
        raise ValueError("Give at least two characters to search for.")
    targets = [check_binary(v, binary)] if binary else binaries(v)
    pat, kind = _pattern(query)
    cap = MAX_HITS if binary else PER_BINARY
    hits, counts = [], {}
    for b in targets:
        text = _text(v, b)
        found = list(pat.finditer(text))
        if not found:
            continue
        counts[b] = len(found)
        offs, info = _headers(text)
        shown, last_line = 0, None
        for m in found:
            if len(hits) >= MAX_HITS or shown >= cap:
                break
            start = text.rfind("\n", 0, m.start()) + 1
            if start == last_line:
                continue  # several matches on one line
            last_line = start
            end = text.find("\n", m.end())
            line = text[start : end if end != -1 else len(text)].strip()
            i = bisect.bisect_right(offs, m.start()) - 1
            addr, name, table_only = info[i] if i >= 0 else ("?", "(before the first function)", False)
            where = f"{b} {name} @{addr}" + (" (table-only)" if table_only else "")
            if HEADER_RE.fullmatch(line):
                line = "(the function's own header)"
            hits.append(f"{where}: {line[:LINE_CHARS]}")
            shown += 1
    if not hits:
        sparse = (1, 11, "") <= _version_key(v) < (1, 14, "") and not kind.startswith("constant")
        return f"{v}: nothing matched {kind} '{query}'" + (f" in {targets[0]}." if binary else " in any binary.") + (
            " [1.11 to 1.13d's dumps label almost no strings (they show as DAT_ or raw addresses), so a string search"
            " there usually misses: find the code in 1.10 or 1.14d, then its counterpart here.]" if sparse else ""
        )
    total = sum(counts.values())
    out = [f"{v}, {kind}: {total} matches in {len(counts)} binaries" + (f" ({', '.join(f'{b} {n}' for b, n in counts.items())})" if len(counts) > 1 else "") + f"; showing {len(hits)}."]
    out += hits
    if len(hits) < total:
        out.append("[More matches than shown: pass binary=, or a more specific query.]")
    return "\n".join(out)


def function(version: str, binary: str, function_or_address: str) -> str:
    v = check_version(version)
    b = check_binary(v, binary)
    text = _text(v, b)
    offs, info = _headers(text)
    want = (function_or_address or "").strip()
    if not want:
        raise ValueError("Give a function name or address.")
    addr = want.lower().removeprefix("0x")
    i = None
    if re.fullmatch(r"[0-9a-f]{5,8}", addr):
        i = next((n for n, x in enumerate(info) if x[0] == addr.zfill(8) or x[0] == addr), None)
        if i is None:  # an address inside a function: the one that starts at or before it
            starts = [int(x[0], 16) for x in info]
            order = sorted(range(len(starts)), key=starts.__getitem__)
            pos = bisect.bisect_right([starts[n] for n in order], int(addr, 16)) - 1
            if pos >= 0:
                i = order[pos]
    if i is None:
        i = next((n for n, x in enumerate(info) if x[1] == want), None)
    if i is None:
        i = next((n for n, x in enumerate(info) if x[1].lower() == want.lower()), None)
    if i is None:
        return f"No function '{function_or_address}' in {v} {b}. Use decomp_search to find one (it gives name and address)."
    start = offs[i]
    end = offs[i + 1] if i + 1 < len(offs) else len(text)
    first_line = text.count("\n", 0, start) + 1
    lines = text[start:end].rstrip().split("\n")
    addr, name, table_only = info[i]
    note = ""
    if want.lower().removeprefix("0x") not in (addr, name.lower()) and re.fullmatch(r"[0-9a-fA-F]{5,8}", want.lower().removeprefix("0x")):
        note = f" (the function containing {want})"
    head = f"{v} {b} {name} @{addr}{note}{' (table-only: reached only through a function-pointer table)' if table_only else ''}, {b}.c lines {first_line}-{first_line + len(lines) - 1}"
    if len(lines) > MAX_FUNCTION_LINES:
        body = "\n".join(lines[:MAX_FUNCTION_LINES])
        return f"{head}\n\n{body}\n\n[Truncated: showing {MAX_FUNCTION_LINES} of {len(lines)} lines.]"
    return f"{head}\n\n" + "\n".join(lines)
