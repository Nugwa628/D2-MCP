"""
The "maps" tool group: read-only inspection of Legacy Diablo II DS1 map presets and DT1 tile libraries
on the local disk or inside an MPQ archive.

No `from __future__ import annotations` here: the tools' annotations must be real objects.
"""

from collections import Counter
from pathlib import Path
from typing import Callable

from . import archives_mpq as mpq
from . import maps
from .archives_codecs import CodecError

GROUP = "maps"
MAX_FILE = 64 << 20


def _load_bytes(path: str, member: str | None, listfile: str | None) -> tuple[str, bytes]:
    if not isinstance(path, str) or not path.strip():
        raise maps.MapError("no path given")
    p = Path(path.strip()).expanduser()
    if member is not None:
        with mpq.MpqArchive(p) as archive:
            if listfile:
                archive.load_names(Path(listfile).expanduser())
            m = archive.find(member)
            if m is None:
                raise maps.MapError(f"{p.name} has no member named {member}")
            return f"{m.label} in {p.name}", archive.read(m)
    if p.suffix.lower() == ".mpq":
        raise maps.MapError(f"{p.name} is an MPQ archive; pass member= to name the .ds1 or .dt1 inside it")
    if not p.is_file():
        raise maps.MapError(f"no such file: {p}")
    if p.stat().st_size > MAX_FILE:
        raise maps.MapError(f"{p} is larger than {MAX_FILE >> 20} MB")
    return p.name, p.read_bytes()


def inspect_ds1(path: str, member: str | None = None, listfile: str | None = None) -> str:
    """Inspect a Legacy Diablo II DS1 map preset on the local disk or inside an MPQ archive. Reports DS1 version,
    dimensions (width x height cells), act, tag type, floor/wall/shadow/tag layers, occupied cell counts, referenced
    DT1 files, object count with grouped (type, id) counts, substitution groups, and NPC walking paths.
    path: a .ds1 file on disk, or an .mpq archive when member= is also given. member: optional game path inside the
    MPQ (e.g. data\\global\\tiles\\act1\\town\\towne1.ds1). listfile: optional external listfile for the MPQ."""
    try:
        label, data = _load_bytes(path, member, listfile)
        info = maps.parse_ds1(data)
        lines = [
            f"{label}: DS1 map preset, {len(data):,} bytes",
            f"  version: {info.version}, size: {info.width}x{info.height} cells ({info.width * info.height:,}), "
            f"act: {info.act + 1} (raw {info.act}), tag_type: {info.tag_type}",
            f"  layers: {info.floor_layers} floor ({info.non_empty_floor_cells:,} cells), "
            f"{info.wall_layers} wall ({info.non_empty_wall_cells:,} cells), "
            f"shadow ({info.non_empty_shadow_cells:,} cells), tag={'yes' if info.has_tag else 'no'}",
            f"  dt1 files ({len(info.files)}):",
        ]
        for f in info.files:
            lines.append(f"    {f}")
        lines.append(f"  objects: {len(info.objects)}, groups: {len(info.groups)}, npc_paths: {len(info.npc_paths)}")
        if info.objects:
            counts = Counter((o.kind, o.id) for o in info.objects)
            top = counts.most_common(20)
            summary = ", ".join(f"type {k} id {oid} x{n}" for (k, oid), n in top)
            extra = f" (+{len(counts) - 20} more kinds)" if len(counts) > 20 else ""
            lines.append(f"  object breakdown: {summary}{extra}")
        if info.missing_bytes:
            lines.append(f"  note: {info.missing_bytes} trailing bytes were missing and padded with zeros")
        if info.trailing_bytes:
            lines.append(f"  note: {info.trailing_bytes} extra trailing bytes after the last block")
        return "\n".join(lines)
    except (maps.MapError, mpq.MpqError, CodecError, OSError) as e:
        return f"Couldn't inspect DS1: {e}"
    except Exception as e:
        return f"Couldn't inspect DS1: {type(e).__name__}: {e}"


def inspect_dt1(path: str, member: str | None = None, limit: int = 64, listfile: str | None = None) -> str:
    """Inspect a Legacy Diablo II DT1 tile library on the local disk or inside an MPQ archive. Reports DT1 version,
    total tile count, breakdown by orientation (floor, walls, doors, corners, shadow, roof, lower walls, special),
    and per-tile header fields (index, orientation, main, sub, width, height, roof_height, rarity, sound, animated,
    blocked sub-tiles out of 25, sub-block count). path: a .dt1 file on disk, or an .mpq archive when member= is
    given. member: optional game path inside the MPQ (e.g. data\\global\\tiles\\act1\\town\\floor.dt1). limit: max
    per-tile rows to list (1 to 500, default 64). listfile: optional external listfile for the MPQ."""
    try:
        cap = max(1, min(int(limit), 500))
        label, data = _load_bytes(path, member, listfile)
        info = maps.parse_dt1(data)
        oc = info.orientation_counts()
        orient_parts = [f"o{o} ({maps.ORIENTATION_NAMES.get(o, 'other')}): {n}"
                        for o, n in sorted(oc.items())]
        lines = [
            f"{label}: DT1 tile library, {len(data):,} bytes",
            f"  version: {info.version_major}.{info.version_flags}, tiles: {len(info.tiles)}",
            "  orientations: " + (", ".join(orient_parts) if orient_parts else "none"),
        ]
        shown = info.tiles[:cap]
        if shown:
            lines.append(f"  tiles 0..{len(shown) - 1} of {len(info.tiles)} "
                         "(idx: orient/main/sub, wxh, roof, rarity, sound, blocked/25, blocks):")
            for t in shown:
                anim = " anim" if t.animated else ""
                roof = f" roof={t.roof_height}" if t.roof_height else ""
                lines.append(
                    f"    #{t.index}: o{t.orientation}/m{t.main_index}/s{t.sub_index} "
                    f"{t.width}x{t.height}{roof} rarity={t.rarity} sound={t.sound}{anim} "
                    f"blocked={t.blocked_subtiles}/25 blocks={t.block_count}"
                )
        if len(info.tiles) > cap:
            lines.append(f"  ({len(info.tiles) - cap} more tiles not shown; raise limit= up to 500)")
        return "\n".join(lines)
    except (maps.MapError, mpq.MpqError, CodecError, OSError) as e:
        return f"Couldn't inspect DT1: {e}"
    except Exception as e:
        return f"Couldn't inspect DT1: {type(e).__name__}: {e}"


def tools() -> list[Callable]:
    return [inspect_ds1, inspect_dt1]
