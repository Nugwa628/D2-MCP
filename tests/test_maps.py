"""Tests for DS1 and DT1 inspection (d2mcp.maps / tools_maps)."""

import os
import struct
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("D2MCP_DATA_DIR", tempfile.mkdtemp(prefix="d2mcp-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from d2mcp import archives_mpq as mpq  # noqa: E402
from d2mcp import maps, tools_maps  # noqa: E402


def build_minimal_ds1(width: int = 3, height: int = 2, version: int = 18) -> bytes:
    """Build a synthetic v18 DS1 with 1 wall layer, 1 floor layer, 1 DT1 ref, and 2 objects."""
    buf = bytearray()
    buf += struct.pack("<iiiii", version, width - 1, height - 1, 0, 0)  # act=0 (Act 1), tag_type=0
    buf += struct.pack("<i", 1)
    buf += b"data\\global\\tiles\\act1\\town\\floor.dt1\x00"
    buf += struct.pack("<ii", 1, 1)  # 1 wall layer, 1 floor layer
    cells = width * height
    # Wall tiles (2 non-empty), orientations
    wall = [0x00100101, 0x00100201] + [0] * (cells - 2)
    orient = [1, 2] + [0] * (cells - 2)
    # Floor tiles (all non-empty), shadow (1 non-empty)
    floor = [0x00000101] * cells
    shadow = [0x08000001] + [0] * (cells - 1)
    buf += struct.pack(f"<{cells}I", *wall)
    buf += struct.pack(f"<{cells}I", *orient)
    buf += struct.pack(f"<{cells}I", *floor)
    buf += struct.pack(f"<{cells}I", *shadow)
    # Objects: 2 objects (same kind/id)
    buf += struct.pack("<i", 2)
    buf += struct.pack("<iiiii", 1, 42, 5, 5, 0)
    buf += struct.pack("<iiiii", 1, 42, 10, 5, 0)
    # NPC paths: 0
    buf += struct.pack("<i", 0)
    return bytes(buf)


def build_minimal_dt1(tile_specs: list[tuple[int, int, int, int]]) -> bytes:
    """Build a synthetic DT1 v7.6 with (orientation, main, sub, blocked_count) tiles."""
    header = bytearray(276)
    struct.pack_into("<ii", header, 0, 7, 6)
    struct.pack_into("<ii", header, 0x10C, len(tile_specs), 276)
    body = bytearray()
    for orient, main, sub, blocked in tile_specs:
        th = bytearray(96)
        struct.pack_into("<i", th, 0, 3)  # direction
        struct.pack_into("<h", th, 4, 80 if orient == 15 else 0)
        th[6] = 2  # sound
        struct.pack_into("<ii", th, 8, -80, 160)
        struct.pack_into("<iiii", th, 20, orient, main, sub, 1)
        for i in range(min(25, blocked)):
            th[40 + i] = 0x07
        struct.pack_into("<i", th, 80, 5)  # 5 blocks
        body += th
    return bytes(header + body)


def test_inspect_ds1_disk_and_mpq(tmp_path):
    raw = build_minimal_ds1(4, 3)
    ds1_path = tmp_path / "town.ds1"
    ds1_path.write_bytes(raw)

    out = tools_maps.inspect_ds1(str(ds1_path))
    assert "version: 18, size: 4x3 cells" in out
    assert "1 floor (12 cells), 1 wall (2 cells), shadow (1 cells)" in out
    assert "floor.dt1" in out
    assert "type 1 id 42 x2" in out

    archive = tmp_path / "maps.mpq"
    mpq.write_mpq(archive, {"data\\global\\tiles\\act1\\town\\town.ds1": raw}, compression="zlib")
    mpq_out = tools_maps.inspect_ds1(str(archive), member="data/global/tiles/act1/town/town.ds1")
    assert "town.ds1 in maps.mpq" in mpq_out
    assert "size: 4x3 cells" in mpq_out


def test_inspect_dt1_disk_and_mpq(tmp_path):
    raw = build_minimal_dt1([(0, 1, 0, 0), (1, 2, 3, 5), (15, 4, 1, 0)])
    dt1_path = tmp_path / "floor.dt1"
    dt1_path.write_bytes(raw)

    out = tools_maps.inspect_dt1(str(dt1_path), limit=2)
    assert "version: 7.6, tiles: 3" in out
    assert "o0 (floor): 1" in out
    assert "o1 (left wall): 1" in out
    assert "o15 (roof): 1" in out
    assert "#1: o1/m2/s3 160x-80 rarity=1 sound=2 blocked=5/25 blocks=5" in out
    assert "1 more tiles not shown" in out

    archive = tmp_path / "tiles.mpq"
    mpq.write_mpq(archive, {"data\\global\\tiles\\act1\\town\\floor.dt1": raw}, compression="store")
    mpq_out = tools_maps.inspect_dt1(str(archive), member="data\\global\\tiles\\act1\\town\\floor.dt1")
    assert "floor.dt1 in tiles.mpq" in mpq_out
    assert "roof=80" in mpq_out


def test_map_errors(tmp_path):
    bad = tmp_path / "bad.dt1"
    bad.write_bytes(b"short")
    assert tools_maps.inspect_dt1(str(bad)).startswith("Couldn't inspect DT1")
    assert tools_maps.inspect_ds1(str(bad)).startswith("Couldn't inspect DS1")
    assert "pass member=" in tools_maps.inspect_ds1(str(tmp_path / "a.mpq"))
    info = maps.parse_ds1(build_minimal_ds1(2, 2))
    assert info.width == 2 and info.height == 2
