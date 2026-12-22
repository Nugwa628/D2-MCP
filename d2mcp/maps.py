"""
Read-only parsers for Legacy Diablo II map presets (.ds1) and tile libraries (.dt1).

Formats follow the documented DS1 version ladder (v1-v18+) and DT1 v7 header/tile/sub-block layout.
Zero external dependencies; bounded against malformed/hostile inputs.
"""

from __future__ import annotations

import struct
from collections import Counter
from dataclasses import dataclass, field

MAX_WALL_LAYERS = 4
MAX_FLOOR_LAYERS = 2
MAX_DIM = 4096
MAX_MISSING_BYTES = 256
DT1_HEADER_LEN = 276
DT1_TILE_LEN = 96
DT1_BLOCK_LEN = 20

ORIENTATION_NAMES = {
    0: "floor",
    1: "left wall",
    2: "right wall",
    3: "top-right corner",
    4: "top-left corner",
    5: "right-end wall",
    6: "left-end wall",
    7: "south corner",
    8: "left door",
    9: "right door",
    10: "special (10)",
    11: "special (11)",
    12: "pillar",
    13: "shadow",
    14: "tree",
    15: "roof",
    16: "lower wall (16)",
    17: "lower wall (17)",
    18: "lower wall (18)",
    19: "lower wall (19)",
}


class MapError(ValueError):
    """A malformed or unreadable DS1/DT1 file."""


@dataclass
class Ds1Object:
    kind: int
    id: int
    x: int
    y: int
    flags: int = 0


@dataclass
class Ds1Group:
    x: int
    y: int
    width: int
    height: int
    unknown: int = 0


@dataclass
class Ds1NpcPath:
    x: int
    y: int
    point_count: int


@dataclass
class Ds1Info:
    version: int
    width: int
    height: int
    act: int
    tag_type: int
    wall_layers: int
    floor_layers: int
    has_shadow: bool
    has_tag: bool
    files: list[str] = field(default_factory=list)
    non_empty_floor_cells: int = 0
    non_empty_wall_cells: int = 0
    non_empty_shadow_cells: int = 0
    objects: list[Ds1Object] = field(default_factory=list)
    groups: list[Ds1Group] = field(default_factory=list)
    npc_paths: list[Ds1NpcPath] = field(default_factory=list)
    trailing_bytes: int = 0
    missing_bytes: int = 0


@dataclass
class Dt1TileInfo:
    index: int
    direction: int
    roof_height: int
    sound: int
    animated: int
    height: int
    width: int
    orientation: int
    main_index: int
    sub_index: int
    rarity: int
    blocked_subtiles: int
    block_count: int


@dataclass
class Dt1Info:
    version_major: int
    version_flags: int
    tiles: list[Dt1TileInfo] = field(default_factory=list)

    def orientation_counts(self) -> Counter[int]:
        return Counter(t.orientation for t in self.tiles)


class _Reader:
    def __init__(self, data: bytes):
        self.real_len = len(data)
        self.buf = data + bytes(MAX_MISSING_BYTES)
        self.pos = 0

    def remaining(self) -> int:
        return max(0, len(self.buf) - self.pos)

    def need(self, n: int) -> None:
        if n < 0 or n > self.remaining():
            raise MapError(f"truncated DS1 at offset {self.pos} (needed {n} bytes)")

    def i32(self) -> int:
        self.need(4)
        v = struct.unpack_from("<i", self.buf, self.pos)[0]
        self.pos += 4
        return v

    def cstring(self) -> str:
        end = self.buf.find(b"\x00", self.pos)
        if end < 0:
            raise MapError(f"unterminated string at offset {self.pos}")
        raw = self.buf[self.pos:end]
        self.pos = end + 1
        return raw.decode("latin-1", "replace")

    def dwords(self, count: int) -> tuple[int, ...]:
        nbytes = count * 4
        self.need(nbytes)
        vals = struct.unpack_from(f"<{count}I", self.buf, self.pos)
        self.pos += nbytes
        return vals


def parse_ds1(data: bytes) -> Ds1Info:
    """Parse a Diablo II DS1 map preset into structural metadata."""
    if len(data) < 12:
        raise MapError("file is too short to be a DS1 header")
    r = _Reader(data)
    version = r.i32()
    raw_w = r.i32()
    raw_h = r.i32()
    if raw_w < 0 or raw_h < 0 or raw_w >= MAX_DIM or raw_h >= MAX_DIM:
        raise MapError(f"implausible DS1 dimensions ({raw_w + 1}x{raw_h + 1})")
    width = raw_w + 1
    height = raw_h + 1
    act = r.i32() if version >= 8 else 0
    tag_type = r.i32() if version >= 10 else 0

    files: list[str] = []
    if version >= 3:
        nfiles = r.i32()
        if nfiles < 0 or nfiles > r.remaining():
            raise MapError(f"invalid DS1 file count {nfiles}")
        for _ in range(nfiles):
            files.append(r.cstring())

    if 9 <= version <= 13:
        r.i32()
        r.i32()

    if version >= 4:
        wall_layers = r.i32()
        if not 0 <= wall_layers <= MAX_WALL_LAYERS:
            raise MapError(f"invalid DS1 wall layer count {wall_layers}")
    else:
        wall_layers = 1

    if version >= 16:
        floor_layers = r.i32()
        if not 0 <= floor_layers <= MAX_FLOOR_LAYERS:
            raise MapError(f"invalid DS1 floor layer count {floor_layers}")
    else:
        floor_layers = 1

    cells = width * height
    has_tag = version < 4 or (version >= 10 and tag_type in (1, 2))
    non_empty_wall = 0
    non_empty_floor = 0
    non_empty_shadow = 0

    if version >= 4:
        for _ in range(wall_layers):
            tiles = r.dwords(cells)
            non_empty_wall += sum(1 for c in tiles if (c & 0xFF) != 0)
            r.dwords(cells)  # orientations
        for _ in range(floor_layers):
            tiles = r.dwords(cells)
            non_empty_floor += sum(1 for c in tiles if (c & 0xFF) != 0)
        shadow = r.dwords(cells)
        non_empty_shadow = sum(1 for c in shadow if (c & 0xFF) != 0)
        if has_tag:
            r.dwords(cells)
    else:
        wall_tiles = r.dwords(cells)
        non_empty_wall = sum(1 for c in wall_tiles if (c & 0xFF) != 0)
        floor_tiles = r.dwords(cells)
        non_empty_floor = sum(1 for c in floor_tiles if (c & 0xFF) != 0)
        r.dwords(cells)  # orientation
        r.dwords(cells)  # tag
        shadow = r.dwords(cells)
        non_empty_shadow = sum(1 for c in shadow if (c & 0xFF) != 0)

    if r.pos > r.real_len:
        raise MapError(f"DS1 cell layers truncated at offset {r.real_len} (needed {r.pos - r.real_len} more bytes)")

    objects: list[Ds1Object] = []
    if version >= 2:
        nobj = r.i32()
        rec_size = 20 if version >= 6 else 16
        if nobj < 0 or nobj * rec_size > r.remaining():
            raise MapError(f"invalid DS1 object count {nobj}")
        for _ in range(nobj):
            kind = r.i32()
            oid = r.i32()
            ox = r.i32()
            oy = r.i32()
            flags = r.i32() if version >= 6 else 0
            objects.append(Ds1Object(kind, oid, ox, oy, flags))

    groups: list[Ds1Group] = []
    if version >= 12 and tag_type in (1, 2):
        if version >= 18:
            r.i32()  # pre-group dword
        ngrp = r.i32()
        rec_size = 20 if version >= 13 else 16
        if ngrp < 0 or ngrp * rec_size > r.remaining():
            raise MapError(f"invalid DS1 group count {ngrp}")
        for _ in range(ngrp):
            gx, gy, gw, gh = r.i32(), r.i32(), r.i32(), r.i32()
            gunk = r.i32() if version >= 13 else 0
            groups.append(Ds1Group(gx, gy, gw, gh, gunk))

    npc_paths: list[Ds1NpcPath] = []
    if version >= 14 and r.pos < r.real_len:
        npaths = r.i32()
        if npaths < 0 or npaths > 100_000:
            raise MapError(f"invalid DS1 NPC path count {npaths}")
        pt_size = 12 if version >= 15 else 8
        for _ in range(npaths):
            npts = r.i32()
            px = r.i32()
            py = r.i32()
            if npts < 0 or npts * pt_size > r.remaining():
                raise MapError(f"invalid DS1 NPC path point count {npts}")
            r.pos += npts * pt_size
            npc_paths.append(Ds1NpcPath(px, py, npts))

    missing = max(0, r.pos - r.real_len)
    trailing = max(0, r.real_len - r.pos)
    return Ds1Info(
        version=version,
        width=width,
        height=height,
        act=act,
        tag_type=tag_type,
        wall_layers=wall_layers,
        floor_layers=floor_layers,
        has_shadow=True,
        has_tag=has_tag,
        files=files,
        non_empty_floor_cells=non_empty_floor,
        non_empty_wall_cells=non_empty_wall,
        non_empty_shadow_cells=non_empty_shadow,
        objects=objects,
        groups=groups,
        npc_paths=npc_paths,
        trailing_bytes=trailing,
        missing_bytes=missing,
    )


def parse_dt1(data: bytes) -> Dt1Info:
    """Parse a Diablo II DT1 tile library header and tile headers."""
    if len(data) < DT1_HEADER_LEN:
        raise MapError("file is too short to be a DT1 header (needs 276 bytes)")
    major, flags = struct.unpack_from("<ii", data, 0)
    if major != 7:
        raise MapError(f"unsupported DT1 version {major}.{flags} (only version 7 is readable)")
    tile_count, header_off = struct.unpack_from("<ii", data, 0x10C)
    if tile_count < 0 or header_off < 0:
        raise MapError(f"invalid DT1 header (tile_count={tile_count}, offset={header_off})")
    end = header_off + tile_count * DT1_TILE_LEN
    if end > len(data):
        raise MapError(f"DT1 tile headers run past EOF ({end} > {len(data)})")

    tiles: list[Dt1TileInfo] = []
    for i in range(tile_count):
        base = header_off + i * DT1_TILE_LEN
        direction = struct.unpack_from("<i", data, base + 0)[0]
        roof_height = struct.unpack_from("<h", data, base + 4)[0]
        sound = data[base + 6]
        animated = data[base + 7]
        height, width = struct.unpack_from("<ii", data, base + 8)
        orientation, main_index, sub_index, rarity = struct.unpack_from("<iiii", data, base + 20)
        sub_flags = data[base + 40:base + 65]
        blocked = sum(1 for b in sub_flags if b != 0)
        block_count = struct.unpack_from("<i", data, base + 80)[0]
        tiles.append(Dt1TileInfo(
            index=i,
            direction=direction,
            roof_height=roof_height,
            sound=sound,
            animated=animated,
            height=height,
            width=width,
            orientation=orientation,
            main_index=main_index,
            sub_index=sub_index,
            rarity=rarity,
            blocked_subtiles=blocked,
            block_count=block_count,
        ))
    return Dt1Info(version_major=major, version_flags=flags, tiles=tiles)
