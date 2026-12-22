"""
Sprites to pictures and back: frames of palette indices (sprites.Frame) drawn through a palette to RGBA images, laid
out as sheets, and images matched back to palette indices. This is the only sprite module that needs Pillow
(`pip install d2mcp[images]`); call available() first, the rest raises ImportError without it.

    image = render_frame(frame, palette)                     # PIL image, index 0 transparent
    sheet = render_sheet(sprite.directions, palette)         # Sheet: image, cell size, the offsets to rebuild it
    data = png_bytes(image)
    pixels, stats = match_palette(open_image(data), palette) # bytes of indices, and how exact the match was
"""

from __future__ import annotations

import io
import sys
from dataclasses import dataclass

from .sprites import Frame, SpriteError, bounds, nearest_index

MISSING = ("Reading and writing PNG needs Pillow, which isn't installed: install the images extra, "
           "`pip install \"d2mcp[images]\"` (or `pip install pillow`), and restart the server.")
MAX_PIXELS = 48_000_000  # the largest picture written or read


def available() -> bool:
    try:
        import PIL.Image  # noqa: F401
    except ImportError:
        return False
    return True


@dataclass
class Sheet:
    image: object  # PIL.Image.Image
    columns: int
    rows: int
    cell_width: int  # before scaling
    cell_height: int
    offset_x: int  # the frame offsets that a whole cell has, as a frame
    offset_y: int


def render_frame(frame: Frame, palette: list[tuple[int, int, int]], shift: bytes | None = None):
    """One frame as an RGBA image its own size. shift: a 256-byte colour-shift table applied to the indices first
    (index 0 stays transparent whatever the table says)."""
    from PIL import Image

    size = (frame.width, frame.height)
    if not frame.width or not frame.height:
        return Image.new("RGBA", (max(1, frame.width), max(1, frame.height)), (0, 0, 0, 0))
    indices = frame.pixels.translate(b"\0" + shift[1:]) if shift else frame.pixels
    image = Image.frombytes("P", size, indices)
    image.putpalette([c for rgb in palette for c in rgb])
    out = image.convert("RGB")
    out.putalpha(Image.frombytes("L", size, frame.pixels.translate(_OPAQUE)))
    return out


_OPAQUE = bytes([0] + [255] * 255)


def render_sheet(rows: list[list[Frame]], palette: list[tuple[int, int, int]], shift: bytes | None = None,
                 scale: int = 1) -> Sheet:
    """Frames as one picture: a row per list, every cell the size of the box that holds all the frames, each frame
    placed in its cell by its offsets (so an animation's frames stay registered)."""
    from PIL import Image

    frames = [f for row in rows for f in row]
    left, top, right, bottom = bounds(frames)
    cw, ch = max(1, right - left), max(1, bottom - top)
    columns = max(len(row) for row in rows)
    if cw * columns * ch * len(rows) * scale * scale > MAX_PIXELS:
        raise SpriteError(
            f"The sheet would be {cw * columns * scale}x{ch * len(rows) * scale} px; that's more than this writes in "
            "one picture. Ask for one direction, one frame, or a smaller scale."
        )
    image = Image.new("RGBA", (cw * columns, ch * len(rows)), (0, 0, 0, 0))
    for r, row in enumerate(rows):
        for c, f in enumerate(row):
            if f.width and f.height:
                image.paste(render_frame(f, palette, shift), (c * cw + f.left - left, r * ch + f.top - top))
    return Sheet(scaled(image, scale), columns, len(rows), cw, ch, left, bottom - 1)


def scaled(image, scale: int):
    from PIL import Image

    if scale == 1:
        return image
    return image.resize((image.width * scale, image.height * scale), Image.NEAREST)


def png_bytes(image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def open_image(source):
    """A picture (PNG or anything else Pillow reads) from bytes or a path, as RGBA."""
    from PIL import Image

    image = Image.open(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source)
    if image.width * image.height > MAX_PIXELS:
        raise SpriteError(f"The picture is {image.width}x{image.height} px, more than this reads.")
    return image.convert("RGBA")


@dataclass
class MatchStats:
    pixels: int = 0  # opaque pixels
    inexact: int = 0  # of them, how many weren't a palette colour and took the nearest
    worst: int = 0  # the largest squared RGB distance among those
    translucent: int = 0  # pixels with an alpha that is neither 0 nor 255

    def add(self, other: "MatchStats") -> None:
        self.pixels += other.pixels
        self.inexact += other.inexact
        self.worst = max(self.worst, other.worst)
        self.translucent += other.translucent


def match_palette(image, palette: list[tuple[int, int, int]]) -> tuple[bytes, MatchStats]:
    """An RGBA image as palette indices, row by row. A pixel with alpha below 128 becomes 0 (transparent); any other
    takes the palette entry of its exact colour, or else the nearest by RGB distance, never index 0."""
    raw = image.tobytes()
    words = memoryview(raw).cast("I")
    counts = {}
    for word in words:
        counts[word] = counts.get(word, 0) + 1
    stats = MatchStats()
    table = {}
    for word, n in counts.items():
        r, g, b, a = word.to_bytes(4, sys.byteorder)
        if 0 < a < 255:
            stats.translucent += n
        if a < 128:
            table[word] = 0
            continue
        index, exact = nearest_index(palette, (r, g, b))
        table[word] = index
        stats.pixels += n
        if not exact:
            stats.inexact += n
            pr, pg, pb = palette[index]
            stats.worst = max(stats.worst, (pr - r) ** 2 + (pg - g) ** 2 + (pb - b) ** 2)
    return bytes(map(table.__getitem__, words)), stats


def split_sheet(image, columns: int, rows: int) -> list:
    """A sheet's cells as images, row by row. The picture must divide evenly."""
    if image.width % columns or image.height % rows:
        raise SpriteError(
            f"The sheet is {image.width}x{image.height} px, which doesn't divide into {columns} columns and {rows} "
            "rows of equal cells."
        )
    cw, ch = image.width // columns, image.height // rows
    return [image.crop((c * cw, r * ch, (c + 1) * cw, (r + 1) * ch)) for r in range(rows) for c in range(columns)]


def compose_frames(ordered_frames: list[Frame], palette: list[tuple[int, int, int]],
                   shift: bytes | None = None, box: tuple[int, int, int, int] | None = None):
    """Composite several frames back to front onto one transparent RGBA canvas aligned by their offsets.
    box: optional (left, top, right, bottom) canvas bounds; defaults to bounds(ordered_frames)."""
    from PIL import Image

    non_empty = [f for f in ordered_frames if f.width and f.height]
    left, top, right, bottom = box if box is not None else bounds(non_empty)
    cw, ch = max(1, right - left), max(1, bottom - top)
    if cw * ch > MAX_PIXELS:
        raise SpriteError(f"The composite frame would be {cw}x{ch} px; that's more than this writes.")
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    for f in non_empty:
        layer = render_frame(f, palette, shift)
        canvas.alpha_composite(layer, (f.left - left, f.top - top))
    return canvas, (left, top, right, bottom)


def trimmed(frame: Frame) -> Frame:
    """The frame cut down to its opaque pixels, with the offsets moved so it's drawn in the same place. A frame
    with none becomes a single transparent pixel."""
    w, h, px = frame.width, frame.height, frame.pixels
    rows = [y for y in range(h) if any(px[y * w:(y + 1) * w])]
    if not rows:
        return Frame(1, 1, frame.offset_x, frame.offset_y, b"\0")
    y0, y1 = rows[0], rows[-1] + 1
    x0 = min(len(px[y * w:(y + 1) * w]) - len(px[y * w:(y + 1) * w].lstrip(b"\0")) for y in rows)
    x1 = max(len(px[y * w:(y + 1) * w].rstrip(b"\0")) for y in rows)
    cut = b"".join(px[y * w + x0:y * w + x1] for y in range(y0, y1))
    return Frame(x1 - x0, y1 - y0, frame.offset_x + x0, frame.offset_y - (h - y1), cut)
