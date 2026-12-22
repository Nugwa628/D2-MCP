"""
The "crashlog" tool group: read and explain Diablo II crash logs (D2YYMMDD.txt).

No `from __future__ import annotations` here: the tools' annotations must be real objects.
"""

from pathlib import Path
from typing import Callable

from . import crashlog

GROUP = "crashlog"
MAX_LOG_BYTES = 8 << 20


def analyze_crash_log(path: str | None = None, text: str | None = None, levels_txt: str | None = None,
                      limit: int = 20) -> str:
    """Parse and explain a Legacy Diablo II crash log (D2YYMMDD.txt from the game folder). Pass either path (a log
    file on the local disk, up to 8 MB) or text (pasted log contents directly). Extracts every crash block
    (UNHANDLED EXCEPTION or Halt assertion), resolves fault addresses against the loaded module list, collects
    preceding 'Error opening file:' lines, and diagnoses known modding crashes (missing EntryFile loading screen,
    16-bit automap overflow, AutoMap.txt Cel1=-1, preset DS1 size mismatch vs Levels.txt, non-town LvlPrest
    AutoMap=1, bad .tbl checksum, missing DT1/DS1/sprite). levels_txt: optional path to Levels.txt to name which
    levels reference a missing EntryFile image. limit: max crashes shown (most recent first, default 20)."""
    try:
        has_path = isinstance(path, str) and bool(path.strip())
        has_text = isinstance(text, str) and bool(text)
        if has_path == has_text:
            return "Pass either path (a D2YYMMDD.txt file on disk) or text (pasted log text), not both."

        if has_path:
            p = Path(path.strip()).expanduser()
            if not p.is_file():
                return f"No such file: {p}"
            if p.stat().st_size > MAX_LOG_BYTES:
                return f"{p} is larger than {MAX_LOG_BYTES >> 20} MB; pass a smaller slice as text=."
            raw = p.read_bytes().decode("latin-1", "replace")
            source = str(p)
        else:
            assert text is not None
            raw = text
            source = "pasted text"

        lookup = None
        if isinstance(levels_txt, str) and levels_txt.strip():
            lp = Path(levels_txt.strip()).expanduser()
            if not lp.is_file():
                return f"No such Levels.txt file: {lp}"
            lookup = crashlog.levels_entry_lookup(lp.read_bytes().decode("latin-1", "replace"))

        crashes = crashlog.parse_crash_log(raw)
        if not crashes:
            return f"No Diablo II crash blocks found in {source}."

        cap = max(1, min(int(limit), 100))
        shown = list(reversed(crashes))[:cap]
        lines = [f"Found {len(crashes)} crash(es) in {source}"
                 + (f" (showing the {len(shown)} most recent):" if len(shown) < len(crashes) else ":")]

        for idx, c in enumerate(shown, 1):
            exp = crashlog.explain_crash(c, lookup)
            when = f" [{c.time}]" if c.time else ""
            lines.append(f"\n#{idx}{when} ({c.kind}, cause={exp.cause}): {exp.title}")
            facts = []
            if c.what:
                facts.append(f"what: {c.what}")
            if c.module:
                loc = c.module + (f" +{c.offset:#x}" if c.offset is not None else "")
                facts.append(f"module: {loc}")
            if c.address is not None:
                facts.append(f"address: {c.address:#x}")
            if c.line is not None:
                facts.append(f"line: {c.line}")
            if facts:
                lines.append("  " + " | ".join(facts))
            if c.failed_files:
                recent = c.failed_files[-5:]
                lines.append("  recent failed files: " + ", ".join(recent))
            lines.append(f"  explanation: {exp.detail}")

        return "\n".join(lines)
    except OSError as e:
        return f"Couldn't read the crash log: {e}"
    except Exception as e:
        return f"Couldn't analyze the crash log: {type(e).__name__}: {e}"


def tools() -> list[Callable]:
    return [analyze_crash_log]
