"""
The "archives" tool group: look inside the game's containers and string files on the user's own disk.

- MPQ archives of the Diablo II era (format version 1): mpq_list, mpq_stat, mpq_read, mpq_grep, mpq_extract, mpq_create
- string tables (.tbl) and Resurrected's JSON strings: read_strings, tbl_to_json, json_to_tbl, check_strings
- compiled tables (.bin): bin_table_info, read_bin_table (fields decoded with the 1.14d layouts of
  Nugwa628/d2-114d-codex; see archives_bin.py)

Every tool here reads (and three write) local paths the caller names, so the group is for a local stdio server; a
hosted deployment leaves it out. Register it with

    from d2mcp import tools_archives
    for f in tools_archives.tools():
        mcp.add_tool(f)

No `from __future__ import annotations` here: the tools' annotations must be real objects.
"""

import functools
import os
import re
import struct
import time
from pathlib import Path
from typing import Callable

from . import archives_bin as binfmt
from . import archives_mpq as mpq
from . import archives_strcheck as strcheck
from . import archives_tbl as tbl
from .archives_codecs import CodecError

GROUP = "archives"

READ_CHUNK = 24_000          # characters of a text member returned per mpq_read call
LIST_MAX = 1000
EXTRACT_MAX = 5000
EXTRACT_SECONDS = 100        # unpacking is pure Python; stop and report rather than run on
STRINGS_MAX = 100
BIN_ROWS_MAX = 50             # records decoded per read_bin_table call with columns=
BIN_ROWS_ALL = 20             # ... and with every field
BIN_REPLY_MAX = 24_000        # characters of one read_bin_table reply; it stops at a record boundary
BIN_FILE_MAX = 32 << 20       # the largest 1.14d table is well under 1 MB
TEXT_SHOWN = 400             # characters of one string shown in search results
GREP_LIMIT_MAX = 1000
GREP_FILES_MAX = 5000
GREP_FILE_MAX = 16 << 20     # skip single text members larger than 16 MB
GREP_TEXT_EXTS = (".txt", ".ini", ".cfg", ".csv", ".tsv", ".json", ".log", ".xml", ".toml")
_MPQ_EXT = (".mpq",)
_TABLE_NAMES = ("string", "expansionstring", "patchstring")
SUPPORTED = ("stored, imploded (PKWARE DCL), and multi-compressed with zlib, bzip2, PKWARE, Huffman and ADPCM "
             "(mono and stereo), plain or encrypted (with or without the position-adjusted key), in sectors or as "
             "a single unit")


def _safe(f: Callable) -> Callable:
    """A tool never raises to the caller: what goes wrong comes back as a short message."""
    @functools.wraps(f)
    def wrapper(*args, **kwargs) -> str:
        try:
            return f(*args, **kwargs)
        except (mpq.MpqError, tbl.TblError, CodecError, binfmt.BinError) as e:
            return f"Couldn't do that: {e}."
        except FileNotFoundError as e:
            return f"No such file or folder: {e.filename}"
        except PermissionError as e:
            return f"Not allowed to open: {e.filename}"
        except IsADirectoryError as e:
            return f"That's a folder, not a file: {e.filename}"
        except OSError as e:
            return f"Couldn't do that: {e}"
        except Exception as e:  # a tool's last line of defence
            return f"Couldn't do that: {type(e).__name__}: {e}"
    return wrapper


def _path(p: str) -> Path:
    if not isinstance(p, str) or not p.strip():
        raise mpq.MpqError("no path given")
    return Path(p.strip()).expanduser()


def _size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    for unit in ("KB", "MB", "GB"):
        n /= 1024
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
    return f"{n} B"


def _open(path: str, listfile: str | None = None, names: bool = True) -> mpq.MpqArchive:
    archive = mpq.MpqArchive(_path(path))
    try:
        if names or listfile:
            archive.load_names(_path(listfile) if listfile else None)
    except Exception:
        archive.close()
        raise
    return archive


def _names_line(archive: mpq.MpqArchive) -> str:
    total = len(archive.members)
    named = sum(1 for m in archive.members if m.name)
    if archive.listfile_source is None:
        return (f"This archive has no (listfile), so its {total:,} files have no known names: they're listed as "
                "FileNNNNNNNN.xxx (the block number) and can be read by that name. To name them, pass listfile= "
                "the path of a text file of member names, one per line.")
    line = f"Names: {named:,} of {total:,} files, from {archive.listfile_source}."
    if named < total:
        line += (f" The other {total - named:,} are listed as FileNNNNNNNN.xxx; a fuller list of names can be "
                 "passed as listfile=.")
    return line


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")


def _clip(text: str, n: int = TEXT_SHOWN) -> str:
    text = _escape(text)
    return text if len(text) <= n else f"{text[:n]}... ({len(text):,} characters)"


# ----------------------------------------------------------------------
# What a binary member is
# ----------------------------------------------------------------------


def _describe_binary(name: str, head: bytes, size: int) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        at = head.find(b"fmt ")
        if 0 <= at and at + 24 <= len(head):
            fmt, channels, rate, _bps, _align, bits = struct.unpack_from("<HHIIHH", head, at + 8)
            return f"WAVE sound: {'PCM' if fmt == 1 else f'format {fmt}'}, {channels} channel(s), {rate} Hz, {bits}-bit"
        return "WAVE sound"
    if head[:4] in (b"MPQ\x1a", b"MPQ\x1b"):
        return "an MPQ archive"
    if ext == "dc6" and len(head) >= 24 and head[:4] == b"\x06\0\0\0":
        directions, frames = struct.unpack_from("<II", head, 16)
        return f"DC6 sprite: {directions} direction(s), {frames} frame(s) each"
    if ext == "dcc" and len(head) >= 15 and head[0] == 0x74:
        return f"DCC sprite: version {head[1]}, {head[2]} direction(s), {struct.unpack_from('<I', head, 3)[0]} frame(s) each"
    if ext == "tbl" and len(head) >= tbl.HEADER.size:
        _crc, count, hash_size, _version, start, _tries, end = tbl.HEADER.unpack_from(head)
        if end == size and start == tbl.HEADER.size + 2 * count + tbl.NODE.size * hash_size:
            return f"string table: {count:,} strings (read it with read_strings)"
        return "a .tbl that isn't a string table (font metrics, probably)"
    if ext == "bin" and len(head) >= 4:
        count = struct.unpack_from("<I", head)[0]
        if count and (size - 4) % count == 0:
            return f"compiled table: {count:,} records of {(size - 4) // count} bytes (see bin_table_info)"
        return "a .bin that isn't a plain record table"
    if ext == "pcx" and head[:1] == b"\x0a":
        return "PCX image"
    known = {"ds1": "DS1 map preset", "dt1": "DT1 tile set", "cof": "COF animation component file",
             "dat": "palette or data file", "pl2": "PL2 palette tables", "d2": "animation data"}
    return known.get(ext, "binary data")


def _hex_dump(data: bytes) -> str:
    lines = []
    for i in range(0, len(data), 16):
        row = data[i:i + 16]
        lines.append(f"{i:04x}  {row.hex(' '):<47}  {''.join(chr(b) if 32 <= b < 127 else '.' for b in row)}")
    return "\n".join(lines)


def _is_text(head: bytes) -> bool:
    if not head:
        return True
    if b"\0" in head:
        return False
    odd = sum(1 for b in head if b < 32 and b not in (9, 10, 13, 26))
    return odd * 50 <= len(head)


def _decode_text(data: bytes) -> tuple[str, str]:
    try:
        return data.decode("utf-8-sig"), "UTF-8"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "Latin-1"


# ----------------------------------------------------------------------
# MPQ
# ----------------------------------------------------------------------


@_safe
def mpq_list(path: str, pattern: str | None = None, limit: int = 200, start: int = 0,
             listfile: str | None = None) -> str:
    """List what's inside an MPQ archive on the local disk (Diablo II and its mods: d2data.mpq, d2exp.mpq,
    patch_d2.mpq...). Returns the archive's header facts, how many files it holds, how many have names, a count by
    file type, then the members: name, size, packed size and how each is stored. path: the .mpq file. pattern:
    optional filter, shell wildcards (*.txt, data\\global\\excel\\*) or a plain piece of the name; case and slash
    direction don't matter. limit: members shown, 1 to 1000 (default 200); start: skip this many, to page.
    Names come from the archive's own (listfile); an archive without one is said to have none, and its members are
    listed as FileNNNNNNNN.xxx. listfile: optional path of a text file of member names (one per line) to name them.
    Limits: MPQ format version 1 only (not the archives of later Blizzard games, nor Resurrected's CASC storage)."""
    limit = max(1, min(int(limit), LIST_MAX))
    start = max(0, int(start))
    with _open(path, listfile) as archive:
        members = archive.members
        out = [f"{archive.path.name}: MPQ format {archive.format_version}, {len(members):,} files (block table "
               f"{archive.block_count:,}, hash table {archive.hash_count:,}), sector size {archive.sector_size:,}, "
               f"{_size(archive.file_size)} on disk, {_size(sum(m.size for m in members))} unpacked.",
               _names_line(archive)]
        matched = archive.match(pattern)
        types: dict[str, int] = {}
        for m in matched:
            name = m.label
            ext = name.rsplit(".", 1)[-1].lower() if "." in name.rsplit("\\", 1)[-1] else "(none)"
            types[ext] = types.get(ext, 0) + 1
        if not matched:
            out.append(f"Nothing matches '{pattern}'." if pattern else "The archive is empty.")
            return "\n".join(out)
        top = sorted(types.items(), key=lambda kv: (-kv[1], kv[0]))
        out.append(("Matching '%s': %s files. " % (pattern, f"{len(matched):,}") if pattern else "")
                   + "By type: " + ", ".join(f"{ext} {n:,}" for ext, n in top[:20])
                   + (f", and {len(top) - 20} more types" if len(top) > 20 else ""))
        shown = matched[start:start + limit]
        if not shown:
            out.append(f"start={start} is past the last of {len(matched):,}.")
            return "\n".join(out)
        out.append(f"Members {start + 1:,} to {start + len(shown):,} of {len(matched):,} (name, size, packed, storage):")
        for m in shown:
            out.append(f"{m.label}\t{m.size:,}\t{m.packed_size:,}\t{m.storage}"
                       + (f"\tlocale {m.locale:#06x}" if m.locale else ""))
        if start + len(shown) < len(matched):
            out.append(f"{len(matched) - start - len(shown):,} more: pass start={start + len(shown)}, or narrow the pattern.")
        return "\n".join(out)


@_safe
def mpq_read(path: str, member: str, start: int = 0, listfile: str | None = None) -> str:
    """Read one member of an MPQ archive on the local disk. A text member (the .txt data tables, .ini, lists) comes
    back as text, 24,000 characters per call: pass start (a character offset; the reply says where to continue) for
    the rest. A binary member comes back as a short summary instead: size, how it's stored, what kind of file it
    looks like (sound, sprite, string table, compiled table...) and a hex dump of its first 64 bytes; use
    mpq_extract to get the file itself, read_strings for .tbl string tables. path: the .mpq file. member: the full
    name inside the archive, e.g. data\\global\\excel\\Weapons.txt (case and slash direction don't matter), or
    FileNNNNNNNN.xxx for an unnamed one as mpq_list shows it. listfile: optional external list of names, only
    needed to decrypt an encrypted member the archive doesn't name.
    Reads: stored, imploded (PKWARE DCL) and multi-compressed members (zlib, bzip2, PKWARE, Huffman, ADPCM mono and
    stereo), encrypted or not, sectored or single-unit. Not read: LZMA and sparse compression, patch files, and
    archives newer than format version 1. The table is whatever is in that archive: say which archive (and so
    which patch or mod) it came from."""
    start = max(0, int(start))
    with _open(path, listfile) as archive:
        m = archive.find(member)
        if m is None:
            near = archive.match("*" + member.replace("/", "\\").rsplit("\\", 1)[-1])[:8]
            hint = (" Members with that file name: " + ", ".join(x.label for x in near) + "." if near
                    else " mpq_list with a pattern shows what's there.")
            return f"{archive.path.name} has no member named {member}.{hint}"
        head = archive.read(m, max_bytes=4096)[:4096]
        where = f"{m.label} in {archive.path.name}"
        if not _is_text(head):
            methods = archive.sector_methods(m)
            packing = ", ".join(f"{k} x{v}" for k, v in sorted(methods.items()))
            return (f"{where}: binary, {m.size:,} bytes ({m.packed_size:,} packed; {m.storage}"
                    f"{'; sectors: ' + packing if packing else ''}).\n"
                    f"Looks like: {_describe_binary(m.label, head, m.size)}.\n"
                    f"First {min(64, len(head))} bytes:\n{_hex_dump(head[:64])}\n"
                    "Use mpq_extract to write the file to disk.")
        text, encoding = _decode_text(archive.read(m))
        if start >= len(text) and text:
            return f"{where} has {len(text):,} characters; start={start} is past the end."
        chunk = text[start:start + READ_CHUNK]
        end = start + len(chunk)
        note = f"; continue with start={end}" if end < len(text) else ""
        return (f"{where}: text ({encoding}), {m.size:,} bytes, characters {start:,} to {end:,} of {len(text):,}{note}\n"
                f"{chunk}")


def _target(out_dir: Path, name: str) -> Path | None:
    """Where a member goes under out_dir, or None if its name would land outside it."""
    parts = name.replace("\\", "/").split("/")
    if any(p in ("", ".", "..") or ":" in p or "\0" in p for p in parts):
        return None
    target = (out_dir.joinpath(*parts)).resolve()
    root = out_dir.resolve()
    if target == root or root not in target.parents:
        return None
    return target


@_safe
def mpq_extract(path: str, member_or_pattern: str, out_dir: str, listfile: str | None = None, limit: int = 200,
                overwrite: bool = False) -> str:
    """Extract members of an MPQ archive on the local disk into a folder, keeping their folder structure
    (data\\global\\excel\\Weapons.txt becomes <out_dir>/data/global/excel/Weapons.txt). Reports what it wrote.
    path: the .mpq file. member_or_pattern: one member's full name, or a pattern for several: shell wildcards
    (*.txt, data\\global\\excel\\*, * for everything) or a plain piece of the name; case and slash direction don't
    matter. out_dir: the folder to write into (created if missing). listfile: optional external list of member
    names for an archive that lacks its own. limit: most files written per call, 1 to 5000 (default 200).
    overwrite: existing files are left alone and reported unless this is true.
    It never writes outside out_dir: a member whose name would land elsewhere is refused. Unpacking is pure Python
    and stops after about 100 seconds, saying how far it got: run it again (files already written are skipped) or
    narrow the pattern. Same format support and limits as mpq_read."""
    limit = max(1, min(int(limit), EXTRACT_MAX))
    out_root = _path(out_dir)
    if out_root.exists() and not out_root.is_dir():
        return f"{out_root} exists and isn't a folder."
    with _open(path, listfile) as archive:
        exact = archive.find(member_or_pattern) if not any(c in member_or_pattern for c in "*?[") else None
        todo = [exact] if exact is not None else archive.match(member_or_pattern)
        if not todo:
            return f"{archive.path.name}: nothing matches '{member_or_pattern}'. {_names_line(archive)}"
        out_root.mkdir(parents=True, exist_ok=True)
        wrote, skipped, refused, failed = [], [], [], []
        total = 0
        began = time.monotonic()
        stopped = ""
        for i, m in enumerate(todo):
            if len(wrote) >= limit:
                stopped = f"Stopped at the limit of {limit} files"
            elif time.monotonic() - began > EXTRACT_SECONDS:
                stopped = f"Stopped after {EXTRACT_SECONDS} seconds"
            if stopped:
                stopped += f": {len(todo) - i:,} of {len(todo):,} not looked at yet. Run it again to carry on."
                break
            target = _target(out_root, m.label)
            if target is None:
                refused.append(m.label)
                continue
            if target.exists() and not overwrite:
                skipped.append(m.label)
                continue
            try:
                data = archive.read(m)
            except (mpq.MpqError, CodecError) as e:
                failed.append(f"{m.label}: {e}")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if _target(out_root, m.label) != target:    # a folder on the way turned out to be a link elsewhere
                refused.append(m.label)
                continue
            target.write_bytes(data)
            wrote.append(m.label)
            total += len(data)

        def some(names: list[str]) -> str:
            return "\n".join("  " + n for n in names[:25]) + (f"\n  ... and {len(names) - 25:,} more" if len(names) > 25 else "")

        out = [f"Wrote {len(wrote):,} file(s), {_size(total)}, from {archive.path.name} into {out_root.resolve()}."]
        if wrote:
            out.append(some(wrote))
        if skipped:
            out.append(f"Left alone, already there ({len(skipped):,}; pass overwrite=true to replace):\n{some(skipped)}")
        if refused:
            out.append(f"Refused, the name would land outside the folder ({len(refused):,}):\n{some(refused)}")
        if failed:
            out.append(f"Couldn't unpack ({len(failed):,}):\n{some(failed)}")
        if stopped:
            out.append(stopped)
        return "\n".join(out)


@_safe
def mpq_create(src_dir: str, out_path: str, compression: str = "zlib", overwrite: bool = False) -> str:
    """Pack a folder into a new MPQ archive (format version 1, as Diablo II 1.x uses) on the local disk. Every file
    under src_dir goes in under its path relative to src_dir, with backslashes (src_dir/data/global/excel/x.txt
    becomes data\\global\\excel\\x.txt), plus a (listfile) naming them all. src_dir: the folder to pack. out_path:
    the .mpq to write; an existing file is refused unless overwrite is true. compression: 'zlib' (default),
    'bzip2', 'pkware', 'implode' (the older whole-file PKWARE flag) or 'store'.
    After writing, the archive is opened again with this package's reader and every member compared with its
    source file; the result says so. That is the only check made: the output has not been loaded by the game
    itself, so try it in the game before relying on it. Members aren't encrypted. It only makes a new archive; it
    can't add to or change an existing one. Member names must fit Latin-1."""
    src = _path(src_dir)
    out = _path(out_path)
    if not src.is_dir():
        return f"{src} isn't a folder."
    if out.exists() and not overwrite:
        return f"{out} already exists. Pass overwrite=true to replace it."
    if compression not in mpq.COMPRESSIONS:
        return f"Unknown compression '{compression}': one of {', '.join(mpq.COMPRESSIONS)}."
    files: dict[str, bytes] = {}
    out_resolved = out.resolve()
    for p in sorted(src.rglob("*")):
        if p.is_file() and p.resolve() != out_resolved:
            files[str(p.relative_to(src)).replace(os.sep, "\\")] = p.read_bytes()
    if not files:
        return f"{src} has no files to pack."
    if any(n.lower() == mpq.LISTFILE for n in files):
        return "The folder has its own (listfile) at the top; remove it, one is written for you."
    mpq.write_mpq(out, files, compression)
    bad = []
    with mpq.MpqArchive(out) as archive:
        archive.load_names()
        for name, data in files.items():
            try:
                if archive.read(name) != data:
                    bad.append(name)
            except (mpq.MpqError, CodecError) as e:
                bad.append(f"{name} ({e})")
        listed = len(archive.members)
    if bad or listed != len(files) + 1:
        out.unlink(missing_ok=True)
        return ("The archive didn't read back the same, so it was deleted. Differing: "
                + ", ".join(bad[:10]) + f" ({len(bad)} of {len(files)}).")
    return (f"Wrote {out.resolve()}: {len(files):,} files plus (listfile), {_size(sum(map(len, files.values())))} "
            f"packed to {_size(out.stat().st_size)} with {compression}. Read back with this package's reader: every "
            "member is identical to its source file. Not tested in the game itself.")


@_safe
def mpq_stat(path: str, member: str, listfile: str | None = None) -> str:
    """Inspect metadata for one member of an MPQ archive on the local disk without returning its full contents:
    existence, block index, uncompressed and packed sizes, compression ratio, storage flags, locale, sector
    compression methods, and whether it looks like text or a recognised binary format. path: the .mpq file.
    member: the full name inside the archive, e.g. data\\global\\excel\\Skills.txt (case and slash direction don't
    matter), or FileNNNNNNNN.xxx for an unnamed member. listfile: optional external list of member names.
    Limits: MPQ format version 1 only, matching mpq_read."""
    with _open(path, listfile) as archive:
        m = archive.find(member)
        if m is None:
            near = archive.match("*" + member.replace("/", "\\").rsplit("\\", 1)[-1])[:8]
            hint = (" Members with that file name: " + ", ".join(x.label for x in near) + "." if near
                    else " mpq_list with a pattern shows what's there.")
            return f"{archive.path.name} has no member named {member}.{hint}"
        head = archive.read(m, max_bytes=4096)[:4096]
        methods = archive.sector_methods(m)
        packing = ", ".join(f"{k} x{v}" for k, v in sorted(methods.items()))
        ratio = f"{(m.packed_size / m.size) * 100:.1f}%" if m.size else "n/a"
        kind = "text" if _is_text(head) else f"binary ({_describe_binary(m.label, head, m.size)})"
        lines = [
            f"{m.label} in {archive.path.name}:",
            f"  block: {m.block}, offset: {m.offset:#x}, flags: {m.flags:#010x}"
            + (f", locale: {m.locale:#06x}" if m.locale else ""),
            f"  size: {m.size:,} bytes ({_size(m.size)}), packed: {m.packed_size:,} bytes ({_size(m.packed_size)}, {ratio})",
            f"  storage: {m.storage}" + (f"; sectors: {packing}" if packing else ""),
            f"  kind: {kind}",
        ]
        return "\n".join(lines)


def _grep_snippet(line: str, pos: int, match_len: int, context_chars: int) -> str:
    if len(line) <= context_chars:
        return line
    half = max(1, (context_chars - match_len) // 2)
    start = max(0, pos - half)
    end = min(len(line), start + context_chars)
    start = max(0, end - context_chars)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(line) else ""
    return f"{prefix}{line[start:end]}{suffix}"


@_safe
def mpq_grep(path: str, query: str, pattern: str | None = None, case_sensitive: bool = False,
             limit: int = 100, max_files: int = 500, context_chars: int = 160,
             listfile: str | None = None) -> str:
    """Search for text across members inside an MPQ archive on the local disk without extracting them first. Useful
    for tracing a skill, missile, monster token, sound or string key across data\\global\\excel\\*.txt in one call.
    path: the .mpq file. query: non-empty substring to search for. pattern: optional member filter (shell wildcards
    like data\\global\\excel\\*.txt or a substring; case and slash direction don't matter). Without pattern, only
    text-like extensions (.txt, .ini, .cfg, .csv, .tsv, .json, .log, .xml, .toml) are scanned so large binary assets
    are skipped automatically. Binary members containing NUL bytes and members over 16 MB are always skipped.
    case_sensitive: exact case when True (default False). limit: max matches returned, 1 to 1000 (default 100).
    max_files: max members scanned, 1 to 5000 (default 500). context_chars: clip wide lines (such as 250-column
    Excel rows) around the match and include the first TSV column as a row label. listfile: optional external list
    of member names. Limits: MPQ format version 1 only."""
    if not isinstance(query, str) or not query:
        return "Couldn't do that: query must be a non-empty string."
    limit = max(1, min(int(limit), GREP_LIMIT_MAX))
    max_files = max(1, min(int(max_files), GREP_FILES_MAX))
    context_chars = max(40, min(int(context_chars), 1000))
    needle = query if case_sensitive else query.lower()

    with _open(path, listfile) as archive:
        candidates = archive.match(pattern)
        if pattern is None:
            candidates = [m for m in candidates if m.label.lower().endswith(GREP_TEXT_EXTS)]
        if not candidates:
            return (f"{archive.path.name}: no matching text members to search"
                    + (f" for pattern '{pattern}'." if pattern else ".")
                    + f" {_names_line(archive)}")

        scanned = 0
        files_matched = 0
        matches: list[str] = []
        truncated_files = False
        truncated_matches = False
        skipped_binary = 0
        skipped_large = 0

        for m in candidates:
            if scanned >= max_files:
                truncated_files = True
                break
            if m.size > GREP_FILE_MAX:
                skipped_large += 1
                continue
            try:
                head = archive.read(m, max_bytes=4096)[:4096]
            except (mpq.MpqError, CodecError):
                continue
            if not _is_text(head):
                skipped_binary += 1
                continue
            scanned += 1
            try:
                raw = archive.read(m)
            except (mpq.MpqError, CodecError):
                continue
            text, _enc = _decode_text(raw)
            file_had_match = False
            for line_no, raw_line in enumerate(text.splitlines(), 1):
                hay = raw_line if case_sensitive else raw_line.lower()
                pos = hay.find(needle)
                if pos < 0:
                    continue
                if not file_had_match:
                    file_had_match = True
                    files_matched += 1
                row_tag = ""
                if "\t" in raw_line:
                    first = raw_line.split("\t", 1)[0].strip()
                    if first and len(first) <= 48:
                        row_tag = f" [{first}]"
                snippet = _grep_snippet(raw_line, pos, len(needle), context_chars)
                matches.append(f"{m.label}:{line_no}{row_tag}: {snippet}")
                if len(matches) >= limit:
                    truncated_matches = True
                    break
            if truncated_matches:
                break

        summary = [
            f"{archive.path.name}: {len(matches):,} match(es) for {query!r} across {files_matched:,} of "
            f"{scanned:,} text file(s) scanned"
            + (f" (pattern '{pattern}')" if pattern else "")
            + "."
        ]
        notes = []
        if skipped_binary:
            notes.append(f"skipped {skipped_binary:,} binary")
        if skipped_large:
            notes.append(f"skipped {skipped_large:,} >16 MB")
        if truncated_matches:
            notes.append(f"stopped at limit={limit}")
        if truncated_files:
            notes.append(f"stopped at max_files={max_files}")
        if notes:
            summary.append("Note: " + "; ".join(notes) + ".")
        if not matches:
            return "\n".join(summary)
        return "\n".join(summary + matches)


# ----------------------------------------------------------------------
# Strings
# ----------------------------------------------------------------------


class _Source:
    """One table of strings: a .tbl, or a Resurrected JSON file."""

    def __init__(self, label: str, kind: str, base: int = 0):
        self.label, self.kind, self.base = label, kind, base
        self.table: tbl.StringTable | None = None
        self.d2r: list[dict] | None = None
        self.shadowed_by: str | None = None
        self.note = ""

    def count(self) -> int:
        return len(self.table.entries) if self.table is not None else len(self.d2r or ())


def _kind_of(file_name: str) -> str:
    stem = file_name.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    return stem if stem in _TABLE_NAMES else "other"


def _tbl_source(label: str, file_name: str, data: bytes) -> _Source:
    kind = _kind_of(file_name)
    s = _Source(label, kind, tbl.BASES.get(kind, 0))
    s.table = tbl.parse_tbl(data)
    s.note = "; ".join(s.table.notes)
    return s


def _load_sources(source, language: str | None) -> tuple[list[_Source], list[str]]:
    items = [source] if isinstance(source, str) else list(source or ())
    sources: list[_Source] = []
    problems: list[str] = []
    lang = (language or "eng").strip()
    for item in items:
        p = _path(item)
        low = p.name.lower()
        if p.is_dir():
            found = False
            for folder in (p, _find_folder(p, ("data", "local", "lng", lang))):   # the folder itself, or a mod's
                if folder is None or found:
                    continue
                for f in sorted(folder.iterdir()):
                    if f.is_file() and f.suffix.lower() == ".tbl" and _kind_of(f.name) != "other":
                        sources.append(_tbl_source(f"{f.name} [{p.name}]", f.name, f.read_bytes()))
                        found = True
            if not found:
                for f in sorted(p.glob("*.json")):
                    try:
                        entries = tbl.parse_d2r_strings(f.read_bytes())
                    except tbl.TblError as e:
                        problems.append(f"{f.name}: {e}")
                        continue
                    s = _Source(f.name, "d2r")
                    s.d2r = entries
                    sources.append(s)
                    found = True
            if not found:
                problems.append(f"{p}: no string.tbl / expansionstring.tbl / patchstring.tbl and no Resurrected "
                                "strings .json files in that folder")
        elif low.endswith(_MPQ_EXT):
            with mpq.MpqArchive(p) as archive:
                got = 0
                for name in _TABLE_NAMES:
                    member = f"data\\local\\lng\\{lang}\\{name}.tbl"
                    m = archive.find(member)
                    if m is not None:
                        sources.append(_tbl_source(f"{name}.tbl [{p.name}]", name, archive.read(m)))
                        got += 1
                if not got:
                    problems.append(f"{p.name}: no string tables under data\\local\\lng\\{lang}\\ (another archive "
                                    "holds them, or pass language= the folder name, e.g. deu)")
        elif low.endswith(".json"):
            if tbl.is_table_json(p):
                s = _Source(p.name, _kind_of(p.name), tbl.BASES.get(_kind_of(p.name), 0))
                s.table = tbl.json_to_table(p.read_text(encoding="utf-8-sig"))
                s.table.hash_size = s.table.hash_size or tbl.next_prime_after(len(s.table.entries))
                sources.append(s)
            else:
                s = _Source(p.name, "d2r")
                s.d2r = tbl.parse_d2r_strings(p.read_bytes())
                sources.append(s)
        else:
            sources.append(_tbl_source(p.name, p.name, p.read_bytes()))
    # The game loads one file of each name: of several given, the last listed stands in for the earlier ones.
    last: dict[str, _Source] = {}
    for s in sources:
        if s.kind in _TABLE_NAMES:
            if s.kind in last:
                last[s.kind].shadowed_by = s.label
            last[s.kind] = s
    return sources, problems


def _find_folder(root: Path, parts: tuple[str, ...]) -> Path | None:
    here = root
    for part in parts:
        match = next((c for c in here.iterdir() if c.is_dir() and c.name.lower() == part.lower()), None) \
            if here.is_dir() else None
        if match is None:
            return None
        here = match
    return here


def _lookup_order(sources: list[_Source]) -> list[_Source]:
    """Classic tables in the order the game asks them for a key; tables with other names after, as listed."""
    live = [s for s in sources if s.table is not None and not s.shadowed_by]
    ordered = [s for kind in tbl.KEY_ORDER for s in live if s.kind == kind]
    return ordered + [s for s in live if s.kind == "other"]


@_safe
def read_strings(source: str | list[str], key: str | None = None, search: str | None = None, limit: int = 20,
                 language: str | None = None) -> str:
    """Look up the game's text strings in files on the local disk: Diablo II's string tables (string.tbl,
    expansionstring.tbl, patchstring.tbl) or Diablo II: Resurrected's JSON string files.
    source: one path or a list of paths, each a .tbl file; an MPQ archive (its data\\local\\lng\\<language>\\
    string.tbl, expansionstring.tbl and patchstring.tbl are read, whichever it holds: give d2data.mpq, d2exp.mpq
    and patch_d2.mpq together for the full set); a folder holding those .tbl files (or a mod folder with
    data/local/lng/<language>/ inside); a folder of Resurrected's data/local/lng/strings/*.json; one such .json; or
    a .json written by tbl_to_json.
    key: a string key (case-sensitive, e.g. 'hax' or 'ModStr1a'), or a string number (e.g. 22000, or an id in
    Resurrected's files). search: text to find in keys and strings, case ignored. limit: results shown for search,
    1 to 100 (default 20). With neither key nor search: what was loaded, with counts.
    language: for MPQs and mod folders the language folder (default eng; also deu, fra, esp, ita, pol, kor, chi,
    jpn...); for Resurrected the JSON field (default enUS; also deDE, frFR, zhTW...).
    For the classic tables the reply gives the order the game looks a key up in (patchstring, then
    expansionstring, then string; the first that has the key wins), which file each result is from, its number
    (string.tbl counts from 0, patchstring.tbl from 10000, expansionstring.tbl from 20000) and any lower-priority
    file that also defines the key. When several sources hold a file of the same name, the last one listed is the
    one used, as a patch or mod archive replaces the base game's. Line breaks show as \\n; colour codes show as
    \u00ffc plus a character. The strings are those of the files given: say which game version, patch or mod they
    belong to from where the files came from; Resurrected's files are Resurrected only."""
    limit = max(1, min(int(limit), STRINGS_MAX))
    sources, problems = _load_sources(source, language)
    if not sources:
        return "No string tables found. " + " ".join(problems)
    classic = [s for s in sources if s.table is not None]
    d2r = [s for s in sources if s.d2r is not None]
    field = (language or tbl.D2R_DEFAULT_LANGUAGE).strip()
    out: list[str] = []
    if classic:
        order = _lookup_order(sources)
        out.append("Diablo II string tables (.tbl). The game looks a key up in this order, first match wins: "
                   + "; ".join(f"{i + 1}. {s.label} ({s.count():,} strings"
                               + (f", numbers from {s.base}" if s.kind in tbl.BASES else ", not one of the game's three names")
                               + ")" for i, s in enumerate(order)) + ".")
        for s in classic:
            if s.shadowed_by:
                out.append(f"Not used: {s.label} ({s.count():,} strings) is replaced by {s.shadowed_by}, listed later.")
            if s.note:
                out.append(f"Note, {s.label}: {s.note}.")
    if d2r:
        fields = sorted({k for s in d2r for e in s.d2r[:50] for k in e if k not in ("id", "Key")})
        out.append(f"Diablo II: Resurrected string files: {len(d2r)} file(s), {sum(s.count() for s in d2r):,} strings; "
                   f"showing {field}" + (f" (fields in these files: {', '.join(fields)})" if field not in fields else "") + ".")
    out += [f"Problem: {p}" for p in problems]

    def d2r_text(e: dict) -> str:
        v = e.get(field)
        return _clip(v) if isinstance(v, str) else f"(no {field} text)"

    if key is not None and str(key).strip() != "":
        key = str(key)
        hits = []
        if classic:
            raw = key.encode("utf-8")
            used = False
            for s in _lookup_order(sources) + [s for s in classic if s.shadowed_by]:
                n = s.table.find(raw)
                if n is None:
                    continue
                text = _clip(s.table.entries[n][1].decode("utf-8", "replace"), 4000)
                if s.shadowed_by:
                    role = "in a replaced file, not used"
                elif not used:
                    role, used = "the game uses this one", True
                else:
                    role = "also defined here, overridden by the one above"
                copies = sum(1 for k, _t in s.table.entries if k == raw)
                hits.append(f"{s.label} #{s.base + n} ({role}{f'; the key appears {copies} times in this file, the first is found' if copies > 1 else ''}): {text}")
            if key.strip().isdigit():
                number = int(key.strip())
                # As the game does: 20000 and up is expansionstring, 10000 to 19999 patchstring, the rest string.
                home = "expansionstring" if number >= 20000 else "patchstring" if number >= 10000 else "string"
                for s in classic:
                    if s.shadowed_by or s.kind not in (home, "other"):
                        continue
                    n = number - s.base
                    if 0 <= n < s.count():
                        k, t = s.table.entries[n]
                        hits.append(f"{s.label} #{number} (by number), key '{k.decode('utf-8', 'replace')}': "
                                    f"{_clip(t.decode('utf-8', 'replace'), 4000)}")
        for s in d2r:
            for e in s.d2r:
                if e["Key"] == key or (key.strip().isdigit() and e.get("id") == int(key.strip())):
                    hits.append(f"{s.label} id {e.get('id')}, key '{e['Key']}': {d2r_text(e)}")
        if not hits:
            folded = key.lower()
            near = []
            for s in sources:
                keys = ([k.decode("utf-8", "replace") for k, _t in s.table.entries] if s.table is not None
                        else [e["Key"] for e in s.d2r])
                near += [k for k in keys if k.lower() == folded]
            hint = f" Keys are case-sensitive; there is: {', '.join(sorted(set(near))[:5])}." if near else \
                " Try search= for text or part of a key."
            out.append(f"No string with key or number '{key}'.{hint}")
        else:
            out.append(f"'{key}':")
            out += ["  " + h for h in hits[:STRINGS_MAX]]
        return "\n".join(out)

    if search is not None and search.strip() != "":
        needle = search.lower()
        hits = []
        total = 0
        for s in sources:
            if s.table is not None:
                for n, (k, t) in enumerate(s.table.entries):
                    ks, ts = k.decode("utf-8", "replace"), t.decode("utf-8", "replace")
                    if needle in ks.lower() or needle in ts.lower():
                        total += 1
                        if len(hits) < limit:
                            hits.append(f"{s.label} #{s.base + n}{' (replaced file)' if s.shadowed_by else ''}, key '{ks}': {_clip(ts)}")
            else:
                for e in s.d2r:
                    v = e.get(field)
                    if needle in e["Key"].lower() or (isinstance(v, str) and needle in v.lower()):
                        total += 1
                        if len(hits) < limit:
                            hits.append(f"{s.label} id {e.get('id')}, key '{e['Key']}': {d2r_text(e)}")
        if not hits:
            out.append(f"Nothing contains '{search}'.")
        else:
            out.append(f"'{search}': {total:,} match(es)" + (f", first {len(hits)} shown (raise limit, up to {STRINGS_MAX}, or search for more of the text)" if total > len(hits) else "") + ":")
            out += ["  " + h for h in hits]
        return "\n".join(out)

    out.append("Pass key= for one string (a key or a number), or search= for text.")
    return "\n".join(out)


_STRING_FOLDERS = ("strings", "strings-legacy")


def _d2r_files(source, what: str) -> tuple[list[tuple[str, list[dict]]], int | None]:
    """The Resurrected strings files in source, as (label, entries), and the next id from a next_string_id.txt near
    them, if there is one. source is what read_strings takes, or a mod folder holding data/local/lng/strings and
    strings-legacy (both are read). A file in a strings-legacy folder is labelled strings-legacy/<name>, so a mod's
    file is compared with the game's file of that folder and name."""
    items = [source] if isinstance(source, str) else list(source or ())
    files: list[tuple[str, list[dict]]] = []
    start = None
    problems: list[str] = []
    for item in items:
        p = _path(item)
        folders = [p]
        if p.is_dir() and not any(p.glob("*.json")):
            for lng in (p, _find_folder(p, ("data", "local", "lng"))):
                found = [lng / n for n in _STRING_FOLDERS if lng is not None and (lng / n).is_dir()]
                if found:
                    folders = found
                    break
        for folder in folders:
            for where in (folder.parent, folder, folder.parent.parent):
                note = where / "next_string_id.txt"
                if start is None and note.is_file():
                    numbers = re.findall(r"^\s*(\d+)\s*$", note.read_text(encoding="utf-8-sig", errors="replace"),
                                         re.M)
                    start = int(numbers[0]) if numbers else None
            home = folder if folder.is_dir() else folder.parent
            prefix = "strings-legacy/" if home.name.lower() == "strings-legacy" else ""
            sources, found_problems = _load_sources(str(folder), None)
            problems += found_problems
            files += [(prefix + s.label, s.d2r) for s in sources if s.d2r is not None]
    if problems:
        raise tbl.TblError(f"{what}: " + " ".join(problems))
    if not files:
        raise tbl.TblError(f"{what}: no Resurrected strings .json files (give the data/local/lng/strings folder, a "
                           "mod folder that has it, or .json files)")
    return files, start


@_safe
def check_strings(mod: str | list[str], vanilla: str | list[str], limit: int = 100) -> str:
    """Check a mod's Diablo II: Resurrected string files against the game's own for mistakes that crash the game or
    lose its text. Findings are errors (the notes this rests on say it crashes, loses records or collides), warnings
    (probably unintended) and notes; checks marked heuristic are not from those notes.
    Args: mod: the mod's data/local/lng/strings folder, a mod folder holding data/local/lng (its strings and
    strings-legacy are both read), or .json files; a list of paths works. vanilla: the same for the game's own
    strings, extracted from your install; give all of the files, since the check is only as complete as they are.
    A next_string_id.txt beside the vanilla strings folder (or in data/local/lng above it) starts the search for
    a free id. limit: findings shown, 1 to 1000 (default 100); the counts are always complete.
    Checks: missing-keys (a mod file replaces the game's whole file of that name, so the game's keys it lacks
    show as keys in game); placeholders (printf-style %d, %s, %+d, %1$s, %*d and the rest differing in number, order
    or type from the game's string of the same key and language; a missing argument crashes if the game formats the
    key itself, as it does for some; %% is a literal percent sign and takes no argument); ids (a new key, or an
    override with a changed id, whose id shares its low 16 bits with another string, since the game matches ids by
    their low 16 bits; ids above 65,535; a key with different ids in different files; an override whose id differs
    from the game's); languages (strings missing a language field the mod's files carry, strings changed in enUS
    that keep the game's text in another language, languages the game has and the mod doesn't, empty or non-text
    values); duplicate keys the game's file doesn't have. Heuristics, reported as notes or warnings: colour codes
    cut short, literal backslash sequences, positional and plain placeholders mixed, an override's changed id.
    Keys are matched ignoring case, as the toolkit does; that isn't verified against the game. Strings the mod
    leaves exactly as the game has them are not judged. It ends with the next free id, counting up from
    next_string_id.txt (or one above the highest id below 65,536) and skipping low 16 bits in use.
    Limits: only keys the game has can be compared, so the placeholders of a new key (and the ones the engine fills
    in for it) aren't checked. The rules are Nugwa628/d2rAI-toolkit's notes on build 93847, not read from the game.
    Classic .tbl tables aren't checked. No findings means these checks passed, not that the strings work in game."""
    limit = max(1, min(int(limit), 1000))
    mod_files, _ = _d2r_files(mod, "mod")
    game_files, start = _d2r_files(vanilla, "vanilla")
    return strcheck.report(strcheck.check(mod_files, game_files, start), limit)


@_safe
def tbl_to_json(path: str, out: str, overwrite: bool = False) -> str:
    """Convert a Diablo II string table (.tbl) on the local disk to a JSON file that can be edited and turned back
    with json_to_tbl. path: the .tbl file (extract it from an MPQ with mpq_extract first). out: the .json to write;
    an existing file is refused unless overwrite is true. The JSON has the table's version, hash table size and
    lookup limit, then "entries": one {"key", "text"} per line in string-number order (an entry's place in the list
    is its number, so add new strings at the end and don't reorder). Text is UTF-8; a key or text that isn't valid
    UTF-8 is kept exactly as "key_hex" / "text_hex". The reply says whether json_to_tbl would rebuild the same
    bytes from it."""
    src, dst = _path(path), _path(out)
    if dst.exists() and not overwrite:
        return f"{dst} already exists. Pass overwrite=true to replace it."
    data = src.read_bytes()
    table = tbl.parse_tbl(data)
    text = tbl.table_to_json(table)
    same = tbl.table_to_tbl(tbl.json_to_table(text)) == data
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(text, encoding="utf-8")
    hexed = text.count('_hex"')
    return (f"Wrote {dst.resolve()}: {len(table.entries):,} strings from {src.name} (version {table.version}, hash "
            f"table {table.hash_size:,}, lookup limit {table.max_tries:,}, crc {'ok' if table.crc_ok else 'WRONG in the source file'})."
            + (f" {hexed} field(s) weren't UTF-8 and are kept as hex." if hexed else "")
            + (" " + "; ".join(table.notes) + "." if table.notes else "")
            + (" Unchanged, json_to_tbl rebuilds it byte for byte." if same else
               " Unchanged, json_to_tbl rebuilds a table with the same strings, numbers and keys, but not the same "
               "bytes (this file wasn't laid out the usual way)."))


@_safe
def json_to_tbl(json: str, out: str, overwrite: bool = False) -> str:
    """Build a Diablo II string table (.tbl) from a JSON file on the local disk. json: the path of a .json as
    tbl_to_json writes it, or simply a list of {"key": ..., "text": ...} objects; the order of the entries is the
    string numbering. out: the .tbl to write (name it string.tbl, expansionstring.tbl or patchstring.tbl for the
    game to load it); an existing file is refused unless overwrite is true. Builds the index, the hash table
    (strings placed in number order, as the game's own files are) and the CRC-16 the game checks. "hash_size" and
    "max_tries" in the JSON are optional: by default the hash table is the next prime above the string count and
    the lookup limit exactly what the placement needs; a limit given too low is raised. The result is read back
    and every key looked up the way the game does before the reply. Limits: 65,535 strings, 65,534 bytes of text
    each; a key repeated in one file is found at its first entry only. Not tested in the game itself."""
    src, dst = _path(json), _path(out)
    if dst.exists() and not overwrite:
        return f"{dst} already exists. Pass overwrite=true to replace it."
    table = tbl.json_to_table(src.read_text(encoding="utf-8-sig"))
    data = tbl.table_to_tbl(table)
    back = tbl.parse_tbl(data)
    first: dict[bytes, int] = {}
    for n, (k, _t) in enumerate(table.entries):
        first.setdefault(k, n)
    if back.entries != table.entries or not back.crc_ok or any(back.find(k) != n for k, n in first.items()):
        return "The table built from that JSON didn't read back the same, so nothing was written."
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    repeats = len(table.entries) - len(first)
    return (f"Wrote {dst.resolve()}: {len(back.entries):,} strings, {len(data):,} bytes (hash table {back.hash_size:,}, "
            f"lookup limit {back.max_tries:,}, crc {back.crc:#06x}). Read back: every string and key lookup matches the JSON."
            + (f" {repeats} entries repeat an earlier key; a key lookup finds the first." if repeats else ""))


# ----------------------------------------------------------------------
# Compiled tables
# ----------------------------------------------------------------------


@_safe
def bin_table_info(path: str, member: str | None = None) -> str:
    """Say what a compiled Diablo II data table (.bin, the game's compiled form of a .txt table, e.g.
    data\\global\\excel\\weapons.bin) holds: its record count and record size. path: a .bin file on the local
    disk, or an MPQ archive with member= the .bin's name inside it. The file starts with a 32-bit record count,
    then fixed-size records, so the record size is (file size - 4) / count; when that doesn't divide evenly the
    file isn't a plain record table (the *code.bin files are compiled formulas, for one) and the reply says so.
    Limits: it reports the header only; read_bin_table decodes the fields of 1.14d files. The record count can be
    compared with the .txt table's rows (the compiler may skip rows such as 'Expansion' separators)."""
    p = _path(path)
    if member:
        with mpq.MpqArchive(p) as archive:
            m = archive.find(member)
            if m is None:
                return f"{p.name} has no member named {member}."
            data = archive.read(m)
            label = f"{m.label} in {p.name}"
    else:
        if p.name.lower().endswith(_MPQ_EXT):
            return "That's an MPQ archive: pass member= the .bin file's name inside it."
        data = p.read_bytes()
        label = p.name
    if len(data) < 4:
        return f"{label}: {len(data)} bytes, too short for a compiled table."
    count = struct.unpack_from("<I", data)[0]
    body = len(data) - 4
    if count == 0:
        return f"{label}: {len(data):,} bytes; record count 0" + (f", with {body:,} bytes after it." if body else ".")
    if body % count:
        return (f"{label}: {len(data):,} bytes. The first 4 bytes read as {count:,}, which doesn't divide the "
                f"remaining {body:,} bytes evenly, so this isn't a plain record table. First bytes: {data[:16].hex(' ')}")
    return (f"{label}: compiled table, {count:,} records of {body // count:,} bytes each ({len(data):,} bytes in all, "
            "4-byte count first). read_bin_table decodes the fields when they match the 1.14d layouts.")


def _bin_source(path: str, member: str | None):
    """The .bin's bytes, a label for replies, its file name, how to fetch a sibling .bin for link lookups (from the
    same folder, or the same folder in the MPQ), and the archive to close afterwards (or None)."""
    p = _path(path)
    if member:
        archive = mpq.MpqArchive(p)
        m = archive.find(member)
        if m is None:
            archive.close()
            raise mpq.MpqError(f"{p.name} has no member named {member}")
        if m.size > BIN_FILE_MAX:
            archive.close()
            raise mpq.MpqError(f"{m.label} is {_size(m.size)}, too big for a compiled table")
        folder = m.label.replace("/", "\\").rpartition("\\")[0]

        def fetch(name: str) -> bytes | None:
            sib = archive.find(f"{folder}\\{name}" if folder else name)
            return archive.read(sib) if sib is not None else None
        return archive.read(m), f"{m.label} in {p.name}", m.label, fetch, archive
    if p.name.lower().endswith(_MPQ_EXT):
        raise mpq.MpqError("that's an MPQ archive: pass member= the .bin file's name inside it")
    if p.stat().st_size > BIN_FILE_MAX:
        raise mpq.MpqError(f"{p.name} is {_size(p.stat().st_size)}, too big for a compiled table")

    def fetch(name: str) -> bytes | None:
        # Names are matched without case (the game's own are upper case, extracted copies often lower), so the
        # folder is listed rather than the path tried as given; one listing per linked table, read once.
        sib = next((f for f in p.parent.iterdir() if f.name.lower() == name.lower() and f.is_file()), None)
        return sib.read_bytes() if sib is not None else None
    return p.read_bytes(), p.name, p.name, fetch, None


@_safe
def read_bin_table(path: str, member: str | None = None, start: int = 0, limit: int = 3, key: str | None = None,
                   columns: str | list[str] | None = None, layout: bool = False) -> str:
    """Decode the records of a compiled Diablo II data table (.bin, e.g. data\\global\\excel\\weapons.bin)
    field by field, using the 1.14d field layouts of github.com/Nugwa628/d2-114d-codex (cloned into the data
    folder). path: a .bin file on the local disk, or an MPQ archive with member= the .bin's name inside it; the
    file name picks the layout, so pass the file under its game name.
    start, limit: which records (from 0; at most 20 per call, 50 with columns=; a long reply stops early and
    says where to carry on). key: instead, the record whose key code is this
    (e.g. 'hax' in weapons.bin; tables keyed by a code only). columns: only these columns (a list, or names
    separated by commas), shown even when 0; otherwise every field that isn't 0, empty or -1. layout=True: list
    the table's columns with offset, type and link instead of records.
    The file is checked first: count x the 1.14d record size must be exactly the bytes after the count, or it is
    refused. A file from another version with the same record size would still decode wrongly: say which game
    version the file comes from. Links to code-keyed tables (item types, items, body locations...) show the
    linked code, read from that table's .bin beside the file or in the same MPQ folder; links to name-keyed tables
    (skills, monsters, states...) show the index only, since a .bin keeps no names. String ids are numbers
    (look them up with read_strings; 5382 means no string); formula fields are offsets into the *code.bin
    buffer, not decoded; fields a table-specific callback writes (cubemain inputs and outputs, monstats skill
    modes, monstats2 composite choices, monpreset Place) show the parts of their slot that the codex's
    callbacks.md gives, as stored indexes. The layouts don't record sign: a large 2- or 4-byte value also shows
    its signed reading. Values are as stored in the file, before the fix-ups the
    game makes after loading. For the record count and size of any version's file, use bin_table_info."""
    lay = binfmt.layouts()
    if lay is None:
        return binfmt.not_set_up()
    data, label, name, fetch, archive = _bin_source(path, member)
    try:
        loaded = binfmt.load(name, data, lay)
        t = loaded.table
        head = (f"{label}: {t.name} ({t.txt_name} compiled), {len(loaded.records):,} records of {t.record_size:,} "
                f"bytes, decoded with the {binfmt.VERSION} layout (the record size matches; that alone doesn't "
                "prove the file is 1.14d).")
        if layout:
            lines = [head, f"{len(t.fields)} columns, by offset"
                     + (f"; key column {t.key_column}:" if t.key_column else ":")]
            for f in sorted(t.fields, key=lambda f: (f.is_callback, f.offset)):
                if f.is_callback:
                    known = binfmt.CALLBACKS.get(f.link)
                    where = (", ".join(f"{name} +{at(f.offset)}" + (f" ({n}x{size})" if n > 1 else "")
                                       for name, at, size, n in known[1]) + f" (callbacks.md {known[0]})"
                             if known else "bytes not given in callbacks.md")
                    lines.append(f"slot {f.offset} {f.column}: written by {f.link}: {where}")
                    continue
                size = f"bit {f.length}" if f.type_id == 26 else f"{binfmt.width(f)} bytes"
                lines.append(f"+{f.offset} {f.column}: {f.type} ({size})" + (f", {f.link}" if f.link else ""))
            return "\n".join(lines)
        wanted = None
        if columns:
            names = [c.strip() for c in (columns.split(",") if isinstance(columns, str) else columns) if c.strip()]
            wanted = []
            for n in names:
                f = t.column(n)
                if f is None:
                    return (f"{t.name} has no column named {n}. Its columns: "
                            + _clip(", ".join(f.column for f in t.fields), 1500))
                wanted.append(f)
        if key is not None:
            kf = t.key_field
            if kf is None or kf.type_id not in (9, 10, 12, 14):
                return (f"{t.name} isn't keyed by a code"
                        + (f" ({t.key_column} is stored as an index, not text)" if kf else "")
                        + ": pick records with start= instead.")
            want = key.strip()
            rows = [i for i, r in enumerate(loaded.records) if binfmt.value(kf, r) == want]
            if not rows:
                rows = [i for i, r in enumerate(loaded.records) if str(binfmt.value(kf, r)).lower() == want.lower()]
                if not rows:
                    return f"No record of {t.name} has {t.key_column} {want!r}."
            picked = rows[:BIN_ROWS_MAX]
        else:
            start = max(0, int(start))
            limit = max(1, min(int(limit), BIN_ROWS_MAX if wanted else BIN_ROWS_ALL))
            if start >= len(loaded.records):
                return f"{head}\nNo record {start}: the last is {len(loaded.records) - 1}."
            picked = list(range(start, min(start + limit, len(loaded.records))))
        links = binfmt.Links(lay, fetch)
        lines = [head]
        used = len(head)
        done = 0
        for i in picked:
            rec = loaded.records[i]
            shown = []
            for f in wanted or t.fields:
                v = binfmt.value(f, rec)
                if wanted is None and binfmt.is_empty(f, v):
                    continue
                shown.append(f"  {f.column} = {binfmt.render(f, v, links)}")
            block = [f"Record {i}:" + ("" if shown else " every field 0 or empty"), *shown]
            size = sum(len(line) + 1 for line in block)
            if done and used + size > BIN_REPLY_MAX:
                break
            lines += block
            used += size
            done += 1
        cut = picked[done:]
        if any("a name key)" in line for line in lines):
            lines.append("A name key is stored as its index (the row with that name, unless the .txt repeats a "
                         "name); the names themselves are only in the .txt.")
        if wanted is None:
            lines.append("Fields that are 0, empty or -1 are left out; name them in columns= to see them.")
        if cut and key is not None:
            lines.append(f"{len(cut)} more matching records ({', '.join(map(str, cut[:20]))}) didn't fit: read "
                         "them with start=.")
        elif cut or (key is None and picked[-1] + 1 < len(loaded.records)):
            nxt = cut[0] if cut else picked[-1] + 1
            lines.append(f"Records {nxt}-{len(loaded.records) - 1} follow: start={nxt}"
                         + (" (the reply was long, so it stopped early)." if cut else "."))
        return "\n".join(lines)
    finally:
        if archive is not None:
            archive.close()


def tools() -> list[Callable]:
    """The group's tools, in the order to register them."""
    return [mpq_list, mpq_stat, mpq_read, mpq_grep, mpq_extract, mpq_create, read_strings, tbl_to_json, json_to_tbl,
            check_strings, bin_table_info, read_bin_table]
