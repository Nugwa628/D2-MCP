"""
The DCC part of the sprites group (d2mcp/sprites_dcc.py): the codec on tiny sprites built here, and the tools on
.dcc files in a temporary folder. No game files, no network. The whole file is skipped when the package has no
sprites_dcc module; the PNG test is skipped without Pillow.
"""

import os
import random
import struct
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("D2MCP_DATA_DIR", tempfile.mkdtemp(prefix="d2mcp-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

sprites_dcc = pytest.importorskip("d2mcp.sprites_dcc")

from d2mcp import sprites, sprites_png, tools_sprites  # noqa: E402
from d2mcp.sprites import Frame, SpriteError  # noqa: E402

TOOLS = {f.__name__: f for f in tools_sprites.tools()}
needs_pillow = pytest.mark.skipif(not sprites_png.available(), reason="Pillow isn't installed")


def _palette_bytes() -> bytes:
    """256 distinct colours as a pal.dat (blue, green, red); index 0 is black."""
    out = bytearray()
    for i in range(256):
        out += bytes([(i * 7) % 256, (i * 3) % 256, i])
    return bytes(out)


def _frame(w, h, seed, colours=(0, 1, 2, 3, 200, 255), ox=0, oy=0) -> Frame:
    rnd = random.Random(seed)
    return Frame(w, h, ox, oy, bytes(rnd.choice(colours) for _ in range(w * h)))


def _fit(frames: list) -> list:
    """Random frames of one direction made encodable as DCC: at most 4 colours in every cell."""
    sprites_dcc.reduce_cell_colours(frames, sprites.parse_palette(_palette_bytes()))
    return frames


def _solid(w, h, seed, ox=0, oy=0) -> Frame:
    """A frame with opaque edges (so trimming keeps its size) and some holes inside."""
    f = _frame(w, h, seed, colours=(0, *range(1, 40)), ox=ox, oy=oy)
    px = bytearray(f.pixels)
    for y in range(h):
        for x in range(w):
            if x in (0, w - 1) or y in (0, h - 1):
                px[y * w + x] = px[y * w + x] or 9
    f.pixels = bytes(px)
    return f


def _cof(layers, frames, directions, extra=b"") -> bytes:
    out = bytearray([len(layers), frames, directions, 20]) + bytes(4) + struct.pack("<4ii", -10, 10, -40, 2, 256)
    for comp, wclass in layers:
        out += bytes([comp, 1, 1, 0, 0]) + wclass.encode().ljust(4, b"\0")
    out += bytes([0] * (frames - 1) + [1])
    for _ in range(directions * frames):
        out += bytes(c for c, _ in layers)
    return bytes(out) + extra


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "palette" / "ACT1").mkdir(parents=True)
    (tmp_path / "palette" / "ACT1" / "pal.dat").write_bytes(_palette_bytes())
    return tmp_path


@pytest.mark.parametrize("ndirs,nframes", [(1, 1), (1, 5), (4, 3)])
def test_dcc_round_trip(ndirs, nframes):
    rnd = random.Random(ndirs * 10 + nframes)
    dirs = [_fit([_solid(rnd.randrange(1, 40), rnd.randrange(1, 40), rnd.random(), rnd.randrange(-30, 5), rnd.randrange(-5, 30))
                  for _ in range(nframes)]) for _ in range(ndirs)]
    data = sprites_dcc.encode_dcc(dirs)
    assert sprites_dcc.decode_dcc(data).directions == dirs
    info = sprites_dcc.parse_dcc(data)
    assert len(info.directions) == ndirs and info.frames_per_direction == nframes
    assert [(f.width, f.height, f.offset_x, f.offset_y) for f in info.directions[-1].frames] == \
        [(f.width, f.height, f.offset_x, f.offset_y) for f in dirs[-1]]
    # The sizes in the headers are those of the same art as a DC6.
    assert info.dc6_size == len(sprites.encode_dc6(dirs))
    assert info.directions[0].frames[0].coded_bytes == len(sprites.dc6_frame_data(dirs[0][0]))
    assert sprites_dcc.decode_dcc(data, [ndirs - 1]).directions == [dirs[-1]]
    assert sprites.sniff(data) == "dcc"


def test_dcc_equal_cells_and_moving_frames():
    rnd = random.Random(5)
    flat = bytes(rnd.choice((0, 3, 4)) for _ in range(256))  # three colours: fits any cell layout
    other = bytes(rnd.choice((0, 5, 6)) for _ in range(256))
    still = Frame(16, 16, -8, 8, flat)
    moved = Frame(16, 16, -6, 9, flat)  # the same picture two pixels right, one down: other cell edges
    empty = Frame(16, 16, -8, 8, bytes(256))
    dirs = [[still, still, moved, empty, still, Frame(3, 2, -1, 0, bytes([3, 0, 4, 4, 3, 0]))]]
    data = sprites_dcc.encode_dcc(dirs)
    assert sprites_dcc.decode_dcc(data).directions == dirs
    repeat = sprites_dcc.encode_dcc([[still] * 6])
    change = sprites_dcc.encode_dcc([[still, Frame(16, 16, -8, 8, other)] * 3])
    assert sprites_dcc.decode_dcc(change).directions[0][3].pixels == other
    assert len(repeat) < len(change)  # frames that repeat cost a bit per cell


def test_dcc_cell_limit_and_reduction():
    pal = sprites.parse_palette(_palette_bytes())
    busy = [_frame(12, 12, 9, colours=tuple(range(0, 60)))]
    assert sprites_dcc.crowded_cells(busy)
    with pytest.raises(SpriteError, match="4"):
        sprites_dcc.encode_dcc([busy])
    before = busy[0].pixels
    changed = sprites_dcc.reduce_cell_colours(busy, pal)
    after = busy[0].pixels
    assert changed == sum(a != b for a, b in zip(before, after)) > 0
    assert all((a == 0) == (b == 0) for a, b in zip(before, after))  # transparency is untouched
    assert not sprites_dcc.crowded_cells(busy)
    assert sprites_dcc.decode_dcc(sprites_dcc.encode_dcc([busy])).directions == [busy]
    with pytest.raises(SpriteError):
        sprites_dcc.parse_dcc(b"\x00" * 40)
    with pytest.raises(SpriteError):
        sprites_dcc.decode_dcc(sprites_dcc.encode_dcc([busy])[:40])


def test_sprite_info_and_tools(folder, monkeypatch):
    assert [f.__name__ for f in tools_sprites.tools()] == ["sprite_info", "sprite_to_png", "cof_to_png", "png_to_dc6", "png_to_dcc"]
    frames = [_fit([_solid(20, 30, d * 10 + n, -10, 2) for n in range(3)]) for d in range(4)]
    dcc = folder / "walk.dcc"
    dcc.write_bytes(sprites_dcc.encode_dcc(frames))
    good, bad = folder / "good.cof", folder / "bad.cof"
    good.write_bytes(_cof([(1, "hth")], frames=3, directions=4))
    bad.write_bytes(_cof([(1, "hth")], frames=5, directions=4))
    text = TOOLS["sprite_info"](str(dcc), cof=str(good))
    assert "DCC sprite" in text and "4 direction(s) x 3 frame(s)" in text and "Matches good.cof" in text
    assert "20x30 px, x -10 to 9, y -27 to 2" in text
    assert "4 directions x 5 frames" in TOOLS["sprite_info"](str(dcc), cof=str(bad))
    assert "Direction 2:" in TOOLS["sprite_info"](str(dcc), direction=2)
    (folder / "broken.dcc").write_bytes(b"\x74\x06\x08" + bytes(5))
    assert TOOLS["sprite_info"](str(folder / "broken.dcc")).startswith("Couldn't read")
    monkeypatch.setattr(sprites_png, "available", lambda: False)
    assert "images extra" in TOOLS["png_to_dcc"]([str(folder / "a.png")], str(folder / "b.dcc"), "act1")


@needs_pillow
def test_dcc_to_png_and_back(folder):
    from PIL import Image

    pal_dir = str(folder / "palette")
    dirs = [_fit([_solid(18 + n, 25 - d, d * 7 + n, -9 - n, 3 + d) for n in range(3)]) for d in range(4)]
    src = folder / "walk.dcc"
    src.write_bytes(sprites_dcc.encode_dcc(dirs))
    text = TOOLS["sprite_to_png"](str(src), str(folder / "walk.png"), "act1", palette_dir=pal_dir)
    assert "directions=4, frames_per_direction=3, offsets=[[-11, 6]]" in text
    text = TOOLS["png_to_dcc"]([str(folder / "walk.png")], str(folder / "again.dcc"), "act1", directions=4,
                               frames_per_direction=3, offsets=[[-11, 6]], palette_dir=pal_dir)
    assert text.startswith("Wrote") and "hasn't been tried in the game" in text
    assert sprites_dcc.decode_dcc((folder / "again.dcc").read_bytes()).directions == dirs  # trimmed back to the same boxes
    TOOLS["sprite_to_png"](str(folder / "again.dcc"), str(folder / "walk2.png"), "act1", palette_dir=pal_dir)
    assert Image.open(folder / "walk2.png").tobytes() == Image.open(folder / "walk.png").tobytes()

    one = TOOLS["sprite_to_png"](str(src), str(folder / "d2.png"), "act1", direction=2, palette_dir=pal_dir)
    assert "a sheet of direction 2" in one and Image.open(folder / "d2.png").size[0] % 3 == 0

    # Art with too many colours per cell is refused, then reduced on request.
    rnd = random.Random(3)
    noisy = Image.new("RGBA", (16, 16))
    pal = sprites.parse_palette(_palette_bytes())
    noisy.putdata([(*pal[rnd.randrange(1, 256)], 255) for _ in range(256)])
    noisy.save(folder / "noisy.png")
    text = TOOLS["png_to_dcc"]([str(folder / "noisy.png")], str(folder / "noisy.dcc"), "act1", palette_dir=pal_dir)
    assert text.startswith("Not encoded") and "reduce_colours" in text and not (folder / "noisy.dcc").exists()
    text = TOOLS["png_to_dcc"]([str(folder / "noisy.png")], str(folder / "noisy.dcc"), "act1", palette_dir=pal_dir,
                               reduce_colours=True)
    assert text.startswith("Wrote") and "pixels were redrawn" in text
    assert sprites_dcc.decode_dcc((folder / "noisy.dcc").read_bytes()).frames()[0].width == 16
    (folder / "x.cof").write_bytes(_cof([(1, "hth")], 1, 1))
    assert "holds no pictures" in TOOLS["sprite_to_png"](str(folder / "x.cof"), str(folder / "c.png"), "act1")
