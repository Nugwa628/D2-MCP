"""Tests for Diablo II crash log parsing and explanation (d2mcp.crashlog / tools_crashlog)."""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("D2MCP_DATA_DIR", tempfile.mkdtemp(prefix="d2mcp-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from d2mcp import crashlog, tools_crashlog  # noqa: E402


SAMPLE_ENTRY_CRASH = """\
10:30:28.100 Diablo II running under Windows NT
10:30:29.000 Error opening file: data\\local\\ui\\eng\\expansion\\A5Custom.dc6
10:30:29.100 PROGRAM: Diablo II v1.13
10:30:29.100 TIME: 2026-09-27 10:30:29
10:30:29.100 ***** UNHANDLED EXCEPTION: ACCESS_VIOLATION (c0000005)
10:30:29.100 Fault address: 6FE12345 01:00011345 C:\\Games\\D2\\D2CMP.dll
"""

SAMPLE_HALT_PRESET = """\
12:00:00.000 PROGRAM: Diablo II v1.13
12:00:00.000 TIME: 2026-09-27 12:00:00
12:00:00.000 Halt
12:00:00.000 Location : , line #2240
12:00:00.000 Expression : Unrecoverable internal error 6fd5c200
12:00:00.000 Base:6fd50000h Size:000a9000h Name:D2Common.dll
"""

SAMPLE_D2LANG = """\
14:00:00.000 PROGRAM: Diablo II v1.13
14:00:00.000 TIME: 2026-09-27 14:00:00
14:00:00.000 Halt
14:00:00.000 Location : , line #208
14:00:00.000 Expression : Unrecoverable internal error 00001234
14:00:00.000 Base:00001000h Size:00010000h Name:D2Lang.dll
"""


def test_parse_and_explain_entry_image(tmp_path):
    levels = tmp_path / "Levels.txt"
    levels.write_text("Name\tId\tEntryFile\nAct 5 - Custom\t137\tA5Custom\n", encoding="utf-8")
    out = tools_crashlog.analyze_crash_log(text=SAMPLE_ENTRY_CRASH, levels_txt=str(levels))
    assert "cause=entry_image" in out
    assert 'A5Custom.dc6' in out
    assert "Act 5 - Custom" in out
    assert "D2CMP.dll +0x12345" in out


def test_parse_and_explain_halt_preset_size():
    crashes = crashlog.parse_crash_log(SAMPLE_HALT_PRESET)
    assert len(crashes) == 1
    c = crashes[0]
    assert c.kind == "halt"
    assert c.line == 2240
    assert c.module == "D2Common.dll"
    assert c.offset == 0xC200
    exp = crashlog.explain_crash(c)
    assert exp.cause == "preset_size"
    assert "height" in exp.detail


def test_parse_from_file_and_d2lang(tmp_path):
    log = tmp_path / "D2260927.txt"
    log.write_text(SAMPLE_D2LANG, encoding="utf-8")
    out = tools_crashlog.analyze_crash_log(path=str(log))
    assert "cause=string_table" in out
    assert "CRC-16" in out


def test_missing_dt1_and_validation_errors(tmp_path):
    missing_dt1 = (
        "Error opening file: data\\global\\tiles\\act1\\town\\custom.dt1\n"
        "PROGRAM: Diablo II v1.14\n"
        "TIME: 2026-09-27 15:00:00\n"
        "***** UNHANDLED EXCEPTION: ACCESS_VIOLATION\n"
    )
    out = tools_crashlog.analyze_crash_log(text=missing_dt1)
    assert "cause=missing_file" in out
    assert "tile library (DT1): custom.dt1" in out

    assert "not both" in tools_crashlog.analyze_crash_log()
    assert "not both" in tools_crashlog.analyze_crash_log(path="a", text="b")
    assert "No such file" in tools_crashlog.analyze_crash_log(path=str(tmp_path / "missing.txt"))
    assert "No Diablo II crash blocks" in tools_crashlog.analyze_crash_log(text="nothing here")
