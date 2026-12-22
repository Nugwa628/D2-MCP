## Crash log

**Crash log** (Diablo II `D2YYMMDD.txt` logs, from disk or pasted text)

- `analyze_crash_log`: parse `PROGRAM:` / `UNHANDLED EXCEPTION` / `Halt` crash blocks, map fault addresses to loaded
  modules, collect preceding `Error opening file:` lines, and diagnose common modding causes:
  - missing `Levels.txt` `EntryFile` loading-screen `.dc6` (optionally cross-referenced against a `Levels.txt` file),
  - 16-bit automap coordinate overflow in `D2Client`,
  - `AutoMap.txt` row with `Cel1 = -1`,
  - preset DS1 width/height mismatch against `Levels.txt` `SizeX`/`SizeY`,
  - `LvlPrest.txt` `AutoMap = 1` on a non-town level,
  - damaged `.tbl` string table or wrong CRC-16 checksum in `D2Lang`,
  - missing `.dt1`, `.ds1`, `.dcc`/`.cof` sprite, or `.tbl` files.
