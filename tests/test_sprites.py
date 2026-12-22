"""
The sprites group without its DCC part: DC6, COF and palette code on tiny sprites built here, and the tools on files
in a temporary folder. No game files, no network. The PNG tests are skipped without Pillow. Nothing here needs
d2mcp/sprites_dcc.py; its tests are in test_sprites_dcc.py.
"""

import asyncio
import os
import random
import struct
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("D2MCP_DATA_DIR", tempfile.mkdtemp(prefix="d2mcp-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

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


def _rgba(image) -> list:
    raw = image.convert("RGBA").tobytes()
    return [tuple(raw[i:i + 4]) for i in range(0, len(raw), 4)]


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


# ----------------------------------------------------------------------
# Bytes
# ----------------------------------------------------------------------


def test_dc6_round_trip_and_layout():
    dirs = [[_frame(5, 4, 1, ox=-2, oy=3), _frame(300 // 100, 7, 2)], [_frame(130, 2, 3), _frame(1, 1, 4, colours=(0,))]]
    data = sprites.encode_dc6(dirs)
    sprite = sprites.decode_dc6(data)
    assert sprite.directions == dirs and not sprite.warnings
    assert sprite.header["termination"] == b"\xee" * 4
    assert struct.unpack_from("<iII", data) == (6, 1, 0) and struct.unpack_from("<II", data, 16) == (2, 2)
    # Rows are stored bottom-up; a transparent row is a lone 0x80; runs stop at 127.
    one = Frame(3, 2, 0, 0, bytes([0, 0, 0, 0, 5, 0]))
    assert sprites.dc6_frame_data(one) == bytes([0x81, 1, 5, 0x80, 0x80])
    assert sprites.dc6_row_runs(bytes([7] * 130)) == bytes([127]) + bytes([7] * 127) + bytes([3, 7, 7, 7, 0x80])
    assert sprites.decode_dc6(data, pixels=False).frames()[0].pixels == b""
    assert sprites.sniff(data) == "dc6" and sprites.sniff(b"", "x.COF") == "cof"


def test_dc6_warnings_and_refusals():
    big = [[Frame(257, 1, 0, 0, bytes([1]) * 257)]]
    with pytest.raises(SpriteError, match="256"):
        sprites.encode_dc6(big)
    sprite = sprites.decode_dc6(sprites.encode_dc6(big, allow_large=True))
    assert any("256" in w and "257x1" in w for w in sprite.warnings)
    odd = sprites.decode_dc6(sprites.encode_dc6([[_frame(2, 2, 1)]], termination=b"\x01\x02\x03\x04"))
    assert any("termination" in w for w in odd.warnings)
    good = sprites.encode_dc6([[Frame(2, 2, 0, 0, bytes([1, 1, 1, 1]))]])
    cut = sprites.decode_dc6(good[:-6] + b"\xee" * 6)  # the frame loses its last row
    assert any("doesn't fit" in w for w in cut.warnings)
    for junk in (b"", b"\x06\0\0\0" + bytes(30), bytes(100)):
        with pytest.raises(SpriteError):
            sprites.decode_dc6(junk)
    with pytest.raises(SpriteError):
        sprites.encode_dc6([[_frame(2, 2, 1)], []])


def test_frame_box_and_bounds():
    f = Frame(10, 4, -3, 2)
    assert f.box() == (-3, -1, 7, 3)
    assert sprites.bounds([f, Frame(2, 2, 8, 10)]) == (-3, -1, 10, 11)


def test_cof():
    cof = sprites.parse_cof(_cof([(1, "hth"), (5, "1hs"), (8, "")], frames=3, directions=2))
    assert (cof.directions, cof.frames_per_direction, cof.speed) == (2, 3, 256)
    assert [(layer.name, layer.weapon_class) for layer in cof.layers] == [("TR", "hth"), ("RH", "1hs"), ("S1", "")]
    assert cof.box == (-10, 10, -40, 2) and cof.triggers == [0, 0, 1]
    assert cof.draw_order(1, 2) == [1, 5, 8] and not cof.warnings
    assert sprites.parse_cof(_cof([(1, "hth")], 1, 1, extra=b"xx")).warnings
    with pytest.raises(SpriteError):
        sprites.parse_cof(_cof([(1, "hth")], 4, 8)[:-1])


def test_palette_and_colormap():
    pal = sprites.parse_palette(_palette_bytes())
    assert pal[1] == (1, 3, 7) and len(pal) == 256
    with pytest.raises(SpriteError):
        sprites.parse_palette(bytes(100))
    assert sprites.nearest_index(pal, pal[77]) == (77, True)
    assert sprites.nearest_index(pal, pal[0])[0] != 0  # an opaque pixel never becomes the transparent index
    tables = bytes(range(256)) + bytes(reversed(range(256)))
    assert sprites.colormap(tables, 1)[3] == 252
    with pytest.raises(SpriteError):
        sprites.colormap(tables, 2)


# ----------------------------------------------------------------------
# Tools
# ----------------------------------------------------------------------


def test_tools_register_and_describe():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("test")
    for f in TOOLS.values():
        mcp.add_tool(f)
    listed = asyncio.run(mcp.list_tools())
    assert [t.name for t in listed][:4] == ["sprite_info", "sprite_to_png", "cof_to_png", "png_to_dc6"]
    assert [t.name for t in listed][4:] == (["png_to_dcc"] if tools_sprites.sprites_dcc else [])
    assert all(t.description and "\n        " not in t.description for t in listed)


def test_sprite_info(folder):
    dc6 = folder / "panel.dc6"
    dc6.write_bytes(sprites.encode_dc6([[_frame(300, 3, 1, colours=(1, 2)), _frame(4, 4, 2)]], b"\0\0\0\0", allow_large=True))
    text = TOOLS["sprite_info"](str(dc6))
    assert "1 direction(s) x 2 frame(s)" in text and "0: 300x3 at 0,0" in text and "Legacy Diablo II" in text
    assert "wider or taller than 256" in text and "termination" in text

    walk = folder / "walk.dc6"
    walk.write_bytes(sprites.encode_dc6([[_frame(20, 30, d * 10 + n, ox=-10, oy=2) for n in range(3)] for d in range(4)]))
    good, bad = folder / "good.cof", folder / "bad.cof"
    good.write_bytes(_cof([(1, "hth")], frames=3, directions=4))
    bad.write_bytes(_cof([(1, "hth")], frames=5, directions=4))
    text = TOOLS["sprite_info"](str(walk), cof=str(good))
    assert "4 direction(s) x 3 frame(s)" in text and "20x30 px, x -10 to 9, y -27 to 2" in text and "Matches good.cof" in text
    assert "WARNING" in TOOLS["sprite_info"](str(walk), cof=str(bad)) and "4 directions x 5 frames" in TOOLS["sprite_info"](str(walk), cof=str(bad))
    assert "Direction 2:" in TOOLS["sprite_info"](str(walk), direction=2) and "no direction 9" in TOOLS["sprite_info"](str(walk), direction=9)

    text = TOOLS["sprite_info"](str(bad))
    assert "4 directions x 5 frames, 1 layers" in text and "TR hth" in text and "frame 4 attack" in text and "0: TR" in text

    assert "no file" in TOOLS["sprite_info"](str(folder / "missing.dc6"))
    (folder / "notes.txt").write_text("hello")
    assert "isn't a DC6" in TOOLS["sprite_info"](str(folder / "notes.txt"))
    (folder / "broken.dc6").write_bytes(b"\x06\0\0\0" + bytes(30))
    assert TOOLS["sprite_info"](str(folder / "broken.dc6")).startswith("Couldn't read")


def test_without_dcc_module(folder, monkeypatch):
    """What a build without sprites_dcc.py does, whether or not this one has it."""
    monkeypatch.setattr(tools_sprites, "sprites_dcc", None)
    made = tools_sprites.tools()
    assert [f.__name__ for f in made] == ["sprite_info", "sprite_to_png", "cof_to_png", "png_to_dc6"]
    assert all("no DCC support" in f.__doc__ for f in made[:2])
    dcc = folder / "walk.dcc"
    dcc.write_bytes(b"\x74\x06\x01" + bytes(40))
    for text in (made[0](str(dcc)), made[1](str(dcc), str(folder / "walk.png"), "act1", palette_dir=str(folder / "palette"))):
        assert "DCC support isn't included in this build" in text
    dc6 = folder / "a.dc6"
    dc6.write_bytes(sprites.encode_dc6([[_frame(4, 4, 1)]]))
    assert "1 direction(s) x 1 frame(s)" in made[0](str(dc6))


def test_tools_without_pillow(folder, monkeypatch):
    monkeypatch.setattr(sprites_png, "available", lambda: False)
    dc6 = folder / "a.dc6"
    dc6.write_bytes(sprites.encode_dc6([[_frame(4, 4, 1)]]))
    for text in (
        TOOLS["sprite_to_png"](str(dc6), str(folder / "a.png"), "act1", palette_dir=str(folder / "palette")),
        TOOLS["png_to_dc6"]([str(folder / "a.png")], str(folder / "b.dc6"), "act1"),
    ):
        assert "images extra" in text and "d2mcp[images]" in text
    assert "1 direction(s) x 1 frame(s)" in TOOLS["sprite_info"](str(dc6))
    assert not list(folder.glob("*.png"))


@needs_pillow
def test_dc6_to_png_and_back(folder):
    from PIL import Image

    pal_dir = str(folder / "palette")
    pal = sprites.parse_palette(_palette_bytes())
    dirs = [[_frame(9, 6, 1, ox=-4, oy=2), _frame(5, 8, 2, ox=1, oy=0)], [_frame(7, 7, 3), _frame(2, 3, 4, ox=3, oy=3)]]
    src = folder / "icon.dc6"
    src.write_bytes(sprites.encode_dc6(dirs))

    # One frame, at its own size, through the palette, index 0 transparent.
    text = TOOLS["sprite_to_png"](str(src), str(folder / "one.png"), "act1", direction=1, frame=1, palette_dir=pal_dir)
    assert text.startswith("Wrote") and "offsets=[[3, 3]]" in text
    image = Image.open(folder / "one.png").convert("RGBA")
    f = dirs[1][1]
    assert image.size == (2, 3)
    assert _rgba(image) == [(*pal[v], 255) if v else (*pal[0], 0) for v in f.pixels]

    # Frame files and back: the same frames exactly.
    text = TOOLS["sprite_to_png"](str(src), str(folder / "f.png"), str(folder / "palette" / "ACT1" / "pal.dat"), sheet=False)
    assert "4 PNG files" in text and "offsets=[[-4, 2], [1, 0], [0, 0], [3, 3]]" in text
    files = [str(folder / f"f_d{d:02d}_f{n:03d}.png") for d in range(2) for n in range(2)]
    text = TOOLS["png_to_dc6"](files, str(folder / "back.dc6"), "ACT1", directions=2, palette_dir=pal_dir,
                               offsets=[[-4, 2], [1, 0], [0, 0], [3, 3]])
    assert text.startswith("Wrote") and "exact palette colour" in text
    assert sprites.decode_dc6((folder / "back.dc6").read_bytes()).directions == dirs

    # A sheet and back: every frame becomes a whole cell, and the picture is the same.
    text = TOOLS["sprite_to_png"](str(src), str(folder / "sheet.png"), pal_dir + "/ACT1")
    assert "directions=2, frames_per_direction=2, offsets=[[-4, 3]]" in text
    sheet = Image.open(folder / "sheet.png")
    assert sheet.size == (2 * 11, 2 * 11)
    text = TOOLS["png_to_dc6"]([str(folder / "sheet.png")], str(folder / "sheet.dc6"), "act1", directions=2,
                               frames_per_direction=2, offsets=[[-4, 3]], palette_dir=pal_dir)
    assert text.startswith("Wrote")
    TOOLS["sprite_to_png"](str(folder / "sheet.dc6"), str(folder / "sheet2.png"), "act1", palette_dir=pal_dir)
    assert Image.open(folder / "sheet2.png").tobytes() == sheet.tobytes()

    # Scale, colour shift, and the refusals.
    shift = folder / "shift.dat"
    shift.write_bytes(bytes(range(256)) + bytes([9] * 256))
    TOOLS["sprite_to_png"](str(src), str(folder / "tint.png"), "act1", direction=0, frame=0, scale=2, palette_dir=pal_dir,
                           colormap=str(shift), colormap_index=1)
    tint = Image.open(folder / "tint.png").convert("RGBA")
    assert tint.size == (18, 12)
    assert set(_rgba(tint)) == {(*pal[9], 255), (*pal[0], 0)}
    assert "no table 2" in TOOLS["sprite_to_png"](str(src), str(folder / "t2.png"), "act1", palette_dir=pal_dir,
                                                  colormap=str(shift), colormap_index=2)
    assert "already exists" in TOOLS["sprite_to_png"](str(src), str(folder / "one.png"), "act1", palette_dir=pal_dir)
    assert "No palette" in TOOLS["sprite_to_png"](str(src), str(folder / "x.png"), "act9", palette_dir=pal_dir)
    assert "no frame 7" in TOOLS["sprite_to_png"](str(src), str(folder / "x.png"), "act1", frame=7, palette_dir=pal_dir)
    assert "being read" in TOOLS["png_to_dc6"]([str(folder / "one.png")], str(folder / "one.png"), "act1", palette_dir=pal_dir, overwrite=True)


@needs_pillow
def test_png_to_dc6_matching_and_large(folder):
    from PIL import Image

    pal_dir = str(folder / "palette")
    pal = sprites.parse_palette(_palette_bytes())
    image = Image.new("RGBA", (3, 1))
    r, g, b = pal[40]
    image.putdata([(r, g, b, 255), (r, g + 1, b, 255), (r, g, b, 100)])
    image.save(folder / "near.png")
    text = TOOLS["png_to_dc6"]([str(folder / "near.png")], str(folder / "near.dc6"), "act1", palette_dir=pal_dir)
    assert "1 of 2 opaque pixels weren't palette colours" in text and "1 half-transparent" in text
    assert sprites.decode_dc6((folder / "near.dc6").read_bytes()).frames()[0].pixels == bytes([40, 40, 0])

    Image.new("RGBA", (257, 2), (*pal[5], 255)).save(folder / "wide.png")
    text = TOOLS["png_to_dc6"]([str(folder / "wide.png")], str(folder / "wide.dc6"), "act1", palette_dir=pal_dir)
    assert "257x2" in text and "256" in text and not (folder / "wide.dc6").exists()
    text = TOOLS["png_to_dc6"]([str(folder / "wide.png")], str(folder / "wide.dc6"), "act1", palette_dir=pal_dir, allow_large=True)
    assert text.startswith("Wrote") and "WARNING" in text
    assert "doesn't divide" in TOOLS["png_to_dc6"]([str(folder / "wide.png")], str(folder / "w2.dc6"), "act1",
                                                   palette_dir=pal_dir, frames_per_direction=2)
    assert "one pair per frame" in TOOLS["png_to_dc6"]([str(folder / "near.png")], str(folder / "o.dc6"), "act1",
                                                       palette_dir=pal_dir, offsets=[[0, 0], [1, 1]])


def test_trimmed():
    f = Frame(4, 3, -2, 5, bytes([0, 0, 0, 0, 0, 7, 8, 0, 0, 0, 0, 0]))
    t = sprites_png.trimmed(f)
    assert (t.width, t.height, t.offset_x, t.offset_y, t.pixels) == (2, 1, -1, 4, bytes([7, 8]))
    assert f.left + 1 == t.left and f.top + 1 == t.top
    assert sprites_png.trimmed(Frame(2, 2, 1, 1, bytes(4))).pixels == b"\0"


@needs_pillow
def test_cof_to_png_draw_order_and_sheet(folder):
    from PIL import Image

    pal_dir = str(folder / "palette")
    pal = sprites.parse_palette(_palette_bytes())

    # 2 layers: TR (comp 1) and RH (comp 5), 1 dir, 2 frames.
    # Frame 0 draws TR then RH (RH on top); Frame 1 draws RH then TR (TR on top).
    cof_dir = folder / "ba" / "COF"
    tr_dir = folder / "ba" / "TR"
    rh_dir = folder / "ba" / "RH"
    for d in (cof_dir, tr_dir, rh_dir):
        d.mkdir(parents=True)

    cof_bytes = bytearray()
    cof_bytes += struct.pack("<BBBB I 4i i", 2, 2, 1, 20, 0, -2, 2, -2, 2, 256)
    cof_bytes += struct.pack("<BBBBB4s", 1, 1, 1, 0, 0, b"hth\0")  # TR
    cof_bytes += struct.pack("<BBBBB4s", 5, 0, 0, 0, 0, b"hth\0")  # RH
    cof_bytes += bytes([0, 0])  # triggers
    cof_bytes += bytes([1, 5, 5, 1])  # frame 0: TR then RH; frame 1: RH then TR
    cof_path = cof_dir / "banuhth.cof"
    cof_path.write_bytes(bytes(cof_bytes))

    tr_dc6 = tr_dir / "batrlitnuhth.dc6"
    rh_dc6 = rh_dir / "barhlitnuhth.dc6"
    tr_dc6.write_bytes(sprites.encode_dc6([[Frame(2, 2, 0, 1, bytes([10, 10, 10, 10])),
                                            Frame(2, 2, 0, 1, bytes([10, 10, 10, 10]))]]))
    rh_dc6.write_bytes(sprites.encode_dc6([[Frame(1, 1, 0, 0, bytes([20])),
                                            Frame(1, 1, 0, 0, bytes([20]))]]))

    # Single frame 0: RH (20) should overwrite TR (10) at (0, 0)
    out0 = folder / "cof_f0.png"
    res0 = TOOLS["cof_to_png"](str(cof_path), str(out0), "act1", direction=0, frame=0, palette_dir=pal_dir)
    assert res0.startswith("Wrote") and "TR=batrlitnuhth.dc6" in res0 and "RH=barhlitnuhth.dc6" in res0
    px0 = _rgba(Image.open(out0).convert("RGBA"))
    assert px0[0] == (*pal[20], 255) and px0[1] == (*pal[10], 255)

    # Single frame 1: TR (10) drawn after RH (20), so TR wins at (0, 0)
    out1 = folder / "cof_f1.png"
    res1 = TOOLS["cof_to_png"](str(cof_path), str(out1), "act1", direction=0, frame=1, palette_dir=pal_dir)
    assert res1.startswith("Wrote")
    px1 = _rgba(Image.open(out1).convert("RGBA"))
    assert px1[0] == (*pal[10], 255)

    # Whole direction sheet (2 frames side by side) + explicit component skip
    sheet_out = folder / "cof_sheet.png"
    res_s = TOOLS["cof_to_png"](str(cof_path), str(sheet_out), "act1", direction=0, components={"RH": ""},
                                palette_dir=pal_dir)
    assert res_s.startswith("Wrote") and "2 frames" in res_s and "Missing layers: RH" in res_s
    assert Image.open(sheet_out).size == (4, 2)
