"""
The archives group: MPQ reading and writing, the codecs, string tables, and the tools' replies.

Everything is built here from made-up bytes: no game files, no network. Run with `pytest`.
"""

import asyncio
import json
import os
import random
import struct
import sys
import tempfile
import zlib
from pathlib import Path

os.environ.setdefault("D2MCP_DATA_DIR", tempfile.mkdtemp(prefix="d2mcp-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from d2mcp import archives_codecs as codecs  # noqa: E402
from d2mcp import archives_mpq as mpq  # noqa: E402
from d2mcp import archives_tbl as tbl  # noqa: E402
from d2mcp import tools_archives as tools  # noqa: E402

RNG = random.Random(20)
TABLE = ("name\tcode\tlevel\r\n" + "".join(f"Thing {i}\tt{i:02d}\t{i * 3}\r\n" for i in range(400))).encode()
NOISE = bytes(RNG.randrange(256) for _ in range(9000))
SAMPLES = [b"", b"a", b"abcabcabcabcabcabc", bytes(5000), TABLE, NOISE,
           bytes(RNG.choice(b"abcd \n") for _ in range(7000))]


def wave(channels: int, count: int = 6000) -> bytes:
    """A small 16-bit PCM wave file: a slow sweep, so ADPCM follows it closely."""
    import math
    samples = []
    for i in range(count):
        for ch in range(channels):
            samples.append(int(9000 * math.sin(i / (23.0 + 9 * ch)) + 2000 * math.sin(i / 5.0)))
    data = struct.pack(f"<{len(samples)}h", *samples)
    fmt = struct.pack("<HHIIHH", 1, channels, 22050, 22050 * 2 * channels, 2 * channels, 16)
    return b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<I", 16) + fmt + b"data" \
        + struct.pack("<I", len(data)) + data


# ---------------------------------------------------------------------- codecs


@pytest.mark.parametrize("coded_literals", [False, True])
def test_pkware_round_trip(coded_literals):
    for data in SAMPLES:
        packed = codecs.implode(data, coded_literals)
        assert codecs.explode(packed) == data
    assert len(codecs.implode(TABLE)) < len(TABLE) // 2


def test_pkware_known_stream():
    # The worked example in the documentation of the format (zlib's contrib/blast): "AIAIAIAIAIAIA".
    assert codecs.explode(bytes.fromhex("00048224258f807f")) == b"AIAIAIAIAIAIA"
    with pytest.raises(codecs.CodecError):
        codecs.explode(b"\x07\x04\x00")
    with pytest.raises(codecs.CodecError):
        codecs.explode(codecs.implode(TABLE)[:40])


@pytest.mark.parametrize("data_type", range(9))
def test_huffman_round_trip(data_type):
    for data in SAMPLES:
        packed = codecs.huffman_compress(data, data_type)
        assert packed[0] == data_type
        assert codecs.huffman_decompress(packed) == data
    assert codecs.huffman_decompress(codecs.huffman_compress(TABLE, data_type), 10) == TABLE[:10]


def test_huffman_shrinks_skewed_data_and_rejects_bad_type():
    assert len(codecs.huffman_compress(bytes(4000))) < 600
    with pytest.raises(codecs.CodecError):
        codecs.huffman_decompress(b"\x0b\x00\x00")


@pytest.mark.parametrize("channels", [1, 2])
def test_adpcm_follows_the_signal(channels):
    pcm = wave(channels)[44:]
    packed = codecs.adpcm_compress(pcm, channels)
    assert len(packed) == 2 + 2 * channels + (len(pcm) // 2 - channels)
    out = codecs.adpcm_decompress(packed, channels)
    assert len(out) == len(pcm)
    a = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    b = struct.unpack(f"<{len(out) // 2}h", out)
    assert a[:channels] == b[:channels]
    assert max(abs(x - y) for x, y in zip(a, b)) < 600
    assert len(codecs.adpcm_decompress(packed, channels, 100)) == 100


def test_adpcm_special_codes():
    # First sample 1000; 0x80 repeats it; 0x81 only raises the step; then one step up and one down.
    out = codecs.adpcm_decompress(bytes((0, 4)) + struct.pack("<h", 1000) + bytes((0x80, 0x81, 0x01, 0x41)), 1)
    s = struct.unpack("<4h", out)
    assert s[0] == s[1] == 1000 and s[2] > 1000 and s[3] < s[2]


def test_multi_compression_masks():
    for mask in (codecs.MASK_ZLIB, codecs.MASK_BZIP2, codecs.MASK_PKWARE, codecs.MASK_HUFFMAN,
                 codecs.MASK_HUFFMAN | codecs.MASK_ZLIB, codecs.MASK_PKWARE | codecs.MASK_BZIP2):
        packed = codecs.compress(TABLE, mask)
        assert packed[0] == mask
        assert codecs.decompress(packed, len(TABLE)) == TABLE
    for channels, bit in ((1, codecs.MASK_ADPCM_MONO), (2, codecs.MASK_ADPCM_STEREO)):
        pcm = wave(channels, 1000)[44:]
        adpcm = codecs.adpcm_compress(pcm, channels)
        packed = bytes((bit | codecs.MASK_HUFFMAN,)) + codecs.huffman_compress(adpcm, 7)
        assert codecs.decompress(packed, len(pcm)) == codecs.adpcm_decompress(adpcm, channels)
        assert codecs.decompress(bytes((bit,)) + adpcm, len(pcm)) == codecs.adpcm_decompress(adpcm, channels)
    with pytest.raises(codecs.CodecError):
        codecs.decompress(b"\x12" + b"\0" * 8, 100)       # LZMA
    with pytest.raises(codecs.CodecError):
        codecs.decompress(b"\x02notzlib", 100)


# ---------------------------------------------------------------------- MPQ

FILES = {
    "data\\global\\excel\\Things.txt": TABLE,
    "data\\global\\excel\\empty.txt": b"",
    "data\\global\\sfx\\noise.bin": NOISE,
    "data\\local\\one.dat": b"x",
    "Readme.TXT": b"hello\r\n",
    "big\\zeros.dat": bytes(40000),
}


def test_hash_and_crypt_known_values():
    # Values from the published description of the format.
    assert mpq.hash_name("(hash table)", mpq.HASH_KEY) == 0xC3AF3770
    assert mpq.hash_name("(block table)", mpq.HASH_KEY) == 0xEC83B3A3
    assert mpq.hash_name("ARR\\UNITS.DAT", mpq.HASH_OFFSET) == mpq.hash_name("arr/units.dat", mpq.HASH_OFFSET) == 0xF4E6C69D
    data = bytes(range(64)) + b"abc"
    assert mpq.decrypt(mpq.encrypt(data, 0x1234ABCD), 0x1234ABCD) == data
    assert mpq.encrypt(data, 1)[:64] != data[:64] and mpq.encrypt(data, 1)[64:] == b"abc"


@pytest.mark.parametrize("compression", list(mpq.COMPRESSIONS))
@pytest.mark.parametrize("encrypted", [False, True])
@pytest.mark.parametrize("single_unit", [False, True])
def test_mpq_round_trip(tmp_path, compression, encrypted, single_unit):
    path = tmp_path / "t.mpq"
    mpq.write_mpq(path, FILES, compression, encrypt_files=encrypted, single_unit=single_unit, sector_shift=1)
    with mpq.MpqArchive(path) as a:
        assert a.sector_size == 1024 and a.format_version == 1
        a.load_names()
        assert a.listfile_source and len(a.members) == len(FILES) + 1
        assert {m.name for m in a.members} == set(FILES) | {mpq.LISTFILE}
        for name, data in FILES.items():
            m = a.find(name.upper().replace("\\", "/"))
            assert m is not None and m.size == len(data)
            assert a.read(m) == data
            if data:
                assert bool(m.flags & mpq.FLAG_ENCRYPTED) == encrypted
                assert bool(m.flags & mpq.FLAG_SINGLE_UNIT) == single_unit
        assert a.find("nope.txt") is None
        table = a.find("data\\global\\excel\\Things.txt")
        methods = a.sector_methods(table)
        want = {"store": "stored", "implode": "imploded"}.get(compression, compression)
        assert set(methods) == {want}
        assert a.read(table, max_bytes=10)[:10] == TABLE[:10]


def test_mpq_without_listfile_and_key_recovery(tmp_path):
    path = tmp_path / "t.mpq"
    mpq.write_mpq(path, FILES, "zlib", encrypt_files=True, listfile=False, sector_shift=0)
    with mpq.MpqArchive(path) as a:
        a.load_names()
        assert a.listfile_source is None and all(m.name is None for m in a.members)
        by_size = {m.size: m for m in a.members}
        # Encrypted, name unknown: the key comes out of the sector table.
        assert a.read(by_size[len(TABLE)]) == TABLE
        assert a.read(a.find(mpq.unnamed(by_size[len(TABLE)].block))) == TABLE
        assert a.read(by_size[40000]) == bytes(40000)
    # An external list names them.
    names = tmp_path / "names.txt"
    names.write_text("\n".join(FILES) + "\nnot\\there.txt\n")
    with mpq.MpqArchive(path) as a:
        a.load_names(names)
        assert {m.name for m in a.members} == set(FILES)
        assert a.read("readme.txt") == b"hello\r\n"
    # Stored and encrypted with no name: can't be read, and says so.
    mpq.write_mpq(path, {"a.bin": NOISE}, "store", encrypt_files=True, listfile=False)
    with mpq.MpqArchive(path) as a:
        with pytest.raises(mpq.MpqError):
            a.read(a.members[0])
        assert a.read("a.bin") == NOISE


def test_mpq_wave_sectors_and_sector_crc_flag(tmp_path):
    """An archive put together by hand: a wave member whose sectors are stored / Huffman+ADPCM, as the game's
    sound archives have them, with the sector-checksum flag and its extra table entry, behind 512 bytes of
    something else."""
    sector = 4096
    original = wave(1, 5000)
    first, rest = original[:sector], original[sector:]
    parts, expect = [first], bytearray(first)
    for i in range(0, len(rest), sector):
        pcm = rest[i:i + sector]
        adpcm = codecs.adpcm_compress(pcm, 1)
        parts.append(bytes((codecs.MASK_ADPCM_MONO | codecs.MASK_HUFFMAN,)) + codecs.huffman_compress(adpcm, 7))
        expect += codecs.adpcm_decompress(adpcm, 1)
    name = "data\\global\\sfx\\beep.wav"
    crcs = b"".join(struct.pack("<I", zlib.adler32(p)) for p in parts)
    offsets = [(len(parts) + 2) * 4]
    for p in parts + [crcs]:
        offsets.append(offsets[-1] + len(p))
    flags = mpq.FLAG_EXISTS | mpq.FLAG_COMPRESS | mpq.FLAG_ENCRYPTED | mpq.FLAG_FIX_KEY | mpq.FLAG_SECTOR_CRC
    key = mpq.file_key(name, 32, len(original), flags)
    body = mpq.encrypt(struct.pack(f"<{len(offsets)}I", *offsets), key - 1)
    body += b"".join(mpq.encrypt(p, key + i) for i, p in enumerate(parts)) + crcs
    hashes = [(0xFFFFFFFF, 0xFFFFFFFF, 0xFFFF, 0xFFFF, 0xFFFFFFFF)] * 4
    hashes[mpq.hash_name(name, mpq.HASH_OFFSET) % 4] = (mpq.hash_name(name, mpq.HASH_A), mpq.hash_name(name, mpq.HASH_B), 0, 0, 0)
    hash_table = mpq.encrypt(b"".join(struct.pack("<IIHHI", *h) for h in hashes), mpq.hash_name("(hash table)", 3))
    block_table = mpq.encrypt(struct.pack("<IIII", 32, len(body), len(original), flags), mpq.hash_name("(block table)", 3))
    total = 32 + len(body) + len(hash_table) + len(block_table)
    header = b"MPQ\x1a" + struct.pack("<IIHHIIII", 32, total, 0, 3, 32 + len(body), 32 + len(body) + len(hash_table), 4, 1)
    path = tmp_path / "sound.mpq"
    path.write_bytes(b"MZ" + bytes(510) + header + body + hash_table + block_table)
    with mpq.MpqArchive(path) as a:
        assert a.base == 512
        a.load_names()
        assert a.listfile_source is None
        m = a.find(name)
        assert "sector-crc" in m.storage and "encrypted+keyfix" in m.storage
        assert a.read(m) == bytes(expect)
        assert a.sector_methods(m) == {"stored": 1, "huffman+adpcm-mono": len(parts) - 1}
    reply = tools.mpq_read(str(path), name)
    assert "WAVE sound: PCM, 1 channel(s), 22050 Hz, 16-bit" in reply and "huffman+adpcm-mono" in reply
    assert "no (listfile)" in tools.mpq_list(str(path))


def test_mpq_rejects_what_it_cannot_read(tmp_path):
    p = tmp_path / "x.mpq"
    p.write_bytes(b"not an archive" * 100)
    with pytest.raises(mpq.MpqError):
        mpq.MpqArchive(p)
    p.write_bytes(b"MPQ\x1a" + struct.pack("<IIHHIIII", 44, 44, 1, 3, 0, 0, 0, 0) + bytes(12))
    with pytest.raises(mpq.MpqError, match="version 2"):
        mpq.MpqArchive(p)
    with pytest.raises(mpq.MpqError):
        mpq.write_mpq(p, {"a.txt": b"", "A.TXT": b""})


# ---------------------------------------------------------------------- string tables

STRINGS = [("hax", "Hand Axe"), ("ModStr1a", "to Strength"), ("colour", "\u00ffc1Red\u00ffc0 text"),
           ("multi", "line two\nline one"), ("dup", "first"), ("dup", "second"), ("x", ""), ("", "empty key"),
           ("\u00fcml\u00e4ut", "\u0416\u6f22")] + [(f"key{i}", f"String number {i}") for i in range(60)]


def raw_entries(pairs=STRINGS):
    return [(k.encode(), t.encode()) for k, t in pairs]


def test_tbl_build_parse_and_lookup():
    data = tbl.build_tbl(raw_entries())
    crc, count, hash_size, version, start, tries, end = tbl.HEADER.unpack_from(data)
    assert count == len(STRINGS) and hash_size == 71 and version == 1 and end == len(data)
    assert start == 21 + 2 * count + 17 * hash_size
    assert crc == tbl.crc16(data[start:])
    t = tbl.parse_tbl(data)
    assert t.entries == raw_entries() and t.crc_ok and not t.notes
    assert t.find(b"hax") == 0 and t.find(b"HAX") is None and t.find(b"missing") is None
    assert t.find(b"dup") == 4                       # the first of a repeated key
    assert t.find("\u00fcml\u00e4ut".encode()) == 8
    assert tries == t.max_tries >= 1
    # The lookup limit is honoured as the game honours it.
    t.max_tries = 0
    assert t.find(b"hax") == 0
    assert tbl.build_tbl(t.entries, t.hash_size, tries) == data


def test_tbl_known_values():
    assert tbl.crc16(b"123456789") == 0x29B1          # CRC-16/CCITT-FALSE check value
    assert tbl.key_hash(b"") == 0 and tbl.key_hash(b"a") == 0x61 and tbl.key_hash(b"ab") == 0x672
    assert tbl.key_hash(b"\xff") == 0x0FFFFFFF ^ 0xF0 and tbl.key_hash(b"\x80") == 0x0FFFFF80 ^ 0xF0  # signed bytes
    assert [tbl.next_prime_after(n) for n in (0, 1, 2, 3, 59, 869, 5391)] == [2, 2, 3, 5, 61, 877, 5393]


def test_tbl_json_round_trip_is_byte_exact():
    entries = raw_entries() + [(b"bad\xff", b"\xfe\xff raw")]
    data = tbl.build_tbl(entries, hash_size=97, max_tries=50)
    text = tbl.table_to_json(tbl.parse_tbl(data))
    doc = json.loads(text)
    assert doc["format"] == tbl.JSON_FORMAT and doc["hash_size"] == 97 and doc["max_tries"] == 50
    assert doc["entries"][0] == {"key": "hax", "text": "Hand Axe"}
    assert doc["entries"][-1] == {"key_hex": "626164ff", "text_hex": "feff20726177"}
    assert len(text.splitlines()) == len(entries) + 8           # one entry per line
    assert tbl.table_to_tbl(tbl.json_to_table(text)) == data
    # A bare list works, and gets a hash table and limit of its own.
    plain = json.dumps([{"key": k, "text": t} for k, t in STRINGS])
    rebuilt = tbl.parse_tbl(tbl.table_to_tbl(tbl.json_to_table(plain)))
    assert rebuilt.entries == raw_entries() and rebuilt.hash_size == 71


def test_tbl_rejects_bad_input():
    data = bytearray(tbl.build_tbl(raw_entries()))
    data[-2] ^= 1
    t = tbl.parse_tbl(bytes(data))
    assert not t.crc_ok and t.notes
    for bad in (b"", b"short", bytes(21), b"\xff" * 400):
        with pytest.raises(tbl.TblError):
            tbl.parse_tbl(bad)
    for bad in ("nope", "{}", '{"entries": [1]}', '{"entries": [{"key": "a"}]}', '{"entries": [{"key": "a", "text": 5}]}',
                '{"entries": [], "hash_size": "x"}', '{"entries": [{"key_hex": "zz", "text": ""}]}'):
        with pytest.raises(tbl.TblError):
            tbl.json_to_table(bad)
    with pytest.raises(tbl.TblError):
        tbl.build_tbl([(b"a\0b", b"")])


# ---------------------------------------------------------------------- tools


def make_game(tmp_path) -> dict[str, str]:
    """Three archives shaped like a base game, an expansion and a patch."""
    base = [("hax", "Hand Axe"), ("ModStr1a", "to Strength"), ("shared", "from string")]
    exp = [("r16", "Io Rune"), ("shared", "from expansionstring")]
    patch = [("shared", "from patchstring"), ("newkey", "\u00ffc4Gold\nSecond line")]
    old_patch = [("shared", "from the old patchstring"), ("gone", "only in the old patch")]
    lng = "data\\local\\lng\\eng\\"
    paths = {k: str(tmp_path / f"{k}.mpq") for k in ("base", "exp", "patch")}
    mpq.write_mpq(paths["base"], {lng + "string.tbl": tbl.build_tbl(raw_entries(base)),
                                  "data\\global\\excel\\Things.txt": TABLE,
                                  "data\\global\\excel\\things.bin": struct.pack("<I", 5) + bytes(5 * 24),
                                  "data\\global\\excel\\odd.bin": struct.pack("<I", 7) + bytes(30),
                                  "data\\global\\sfx\\noise.dat": NOISE}, "implode")
    mpq.write_mpq(paths["exp"], {lng.upper() + "expansionstring.tbl": tbl.build_tbl(raw_entries(exp)),
                                 lng + "patchstring.tbl": tbl.build_tbl(raw_entries(old_patch))}, "pkware")
    mpq.write_mpq(paths["patch"], {lng + "patchstring.tbl": tbl.build_tbl(raw_entries(patch)),
                                   "data\\local\\lng\\deu\\patchstring.tbl": tbl.build_tbl(raw_entries([("shared", "aus patchstring")]))},
                  "store")
    return paths


def test_tool_list_and_read(tmp_path):
    g = make_game(tmp_path)
    out = tools.mpq_list(g["base"])
    assert "base.mpq: MPQ format 1, 6 files" in out and "Names: 6 of 6 files, from the archive's (listfile)" in out
    assert "data\\global\\excel\\Things.txt\t%s\t" % f"{len(TABLE):,}" in out and "imploded" in out
    out = tools.mpq_list(g["base"], "*.BIN")
    assert "Matching '*.BIN': 2 files" in out and "Things.txt" not in out
    assert "Members 2 to 2 of 6" in tools.mpq_list(g["base"], limit=1, start=1)
    assert "Nothing matches" in tools.mpq_list(g["base"], "zzz")
    out = tools.mpq_read(g["base"], "DATA/global/excel/things.TXT")
    assert out.startswith("data\\global\\excel\\Things.txt in base.mpq: text") and "Thing 399\tt399\t1197" in out
    big = tmp_path / "big.mpq"
    mpq.write_mpq(big, {"long.txt": b"0123456789" * 5000})
    first = tools.mpq_read(str(big), "long.txt")
    assert "characters 0 to 24,000 of 50,000; continue with start=24000" in first
    assert "characters 48,000 to 50,000 of 50,000\n" in tools.mpq_read(str(big), "long.txt", start=48000)
    out = tools.mpq_read(g["base"], "data\\global\\sfx\\noise.dat")
    assert "binary, 9,000 bytes" in out and "0000  " in out and NOISE[:4].hex(" ") in out
    assert "compiled table: 5 records of 24 bytes" in tools.mpq_read(g["base"], "data\\global\\excel\\things.bin")
    assert "string table: 3 strings" in tools.mpq_read(g["base"], "data\\local\\lng\\eng\\string.tbl")
    assert "no member named nope\\things.txt. Members with that file name: data\\global\\excel\\Things.txt" in \
        tools.mpq_read(g["base"], "nope\\things.txt")
    assert tools.mpq_list(str(tmp_path / "missing.mpq")).startswith("No such file")
    (tmp_path / "junk.mpq").write_bytes(b"junk" * 300)
    assert "not an MPQ archive" in tools.mpq_list(str(tmp_path / "junk.mpq"))


def test_tool_extract_stays_inside_out_dir(tmp_path):
    g = make_game(tmp_path)
    out_dir = tmp_path / "out"
    reply = tools.mpq_extract(g["base"], "data\\global\\excel\\*", str(out_dir))
    assert "Wrote 3 file(s)" in reply
    assert (out_dir / "data" / "global" / "excel" / "Things.txt").read_bytes() == TABLE
    reply = tools.mpq_extract(g["base"], "*", str(out_dir))
    assert "Wrote 3 file(s)" in reply and "Left alone, already there (3" in reply
    (out_dir / "data" / "global" / "excel" / "Things.txt").write_bytes(b"changed")
    assert "Wrote 1 file(s)" in tools.mpq_extract(g["base"], "data/global/excel/things.txt", str(out_dir), overwrite=True)
    assert (out_dir / "data" / "global" / "excel" / "Things.txt").read_bytes() == TABLE
    assert "Stopped at the limit of 2 files" in tools.mpq_extract(g["base"], "*", str(tmp_path / "few"), limit=2)
    assert "nothing matches" in tools.mpq_extract(g["base"], "*.zzz", str(out_dir))

    evil = tmp_path / "evil.mpq"
    mpq.write_mpq(evil, {"..\\..\\escaped.txt": b"no", "C:\\windows\\x.txt": b"no", "a\\..\\..\\up.txt": b"no",
                         "ok\\fine.txt": b"yes"}, listfile=False)
    names = tmp_path / "evil-names.txt"
    names.write_text("..\\..\\escaped.txt\nC:\\windows\\x.txt\na\\..\\..\\up.txt\nok\\fine.txt\n")
    jail = tmp_path / "deep" / "jail"
    reply = tools.mpq_extract(str(evil), "*", str(jail), listfile=str(names))
    assert "Wrote 1 file(s)" in reply and "Refused, the name would land outside the folder (3)" in reply
    # The writer strips leading backslashes, so a UNC-style name is checked directly.
    assert tools._target(jail, "\\\\server\\share.txt") is None and tools._target(jail, "/etc/passwd") is None
    written = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file() and p.read_bytes() in (b"no", b"yes"))
    assert written == [os.path.join("deep", "jail", "ok", "fine.txt")]
    # A folder inside out_dir that is a link to somewhere else isn't followed.
    outside = tmp_path / "outside"
    outside.mkdir()
    link_root = tmp_path / "linked"
    link_root.mkdir()
    try:
        (link_root / "ok").symlink_to(outside, target_is_directory=True)
    except OSError:
        return
    reply = tools.mpq_extract(str(evil), "ok\\fine.txt", str(link_root), listfile=str(names))
    assert "Refused" in reply and not list(outside.iterdir())


def test_tool_create_round_trip(tmp_path):
    src = tmp_path / "mod"
    (src / "data" / "global" / "excel").mkdir(parents=True)
    (src / "data" / "global" / "excel" / "Things.txt").write_bytes(TABLE)
    (src / "data" / "noise.bin").write_bytes(NOISE)
    (src / "empty.txt").write_bytes(b"")
    for compression in mpq.COMPRESSIONS:
        out = tmp_path / f"{compression}.mpq"
        reply = tools.mpq_create(str(src), str(out), compression)
        assert "3 files plus (listfile)" in reply and "every member is identical" in reply and "Not tested in the game" in reply
        back = tmp_path / f"back-{compression}"
        assert "Wrote 4 file(s)" in tools.mpq_extract(str(out), "*", str(back))
        assert (back / "data" / "global" / "excel" / "Things.txt").read_bytes() == TABLE
        assert (back / "data" / "noise.bin").read_bytes() == NOISE and (back / "empty.txt").read_bytes() == b""
    assert "already exists" in tools.mpq_create(str(src), str(tmp_path / "zlib.mpq"))
    assert "Unknown compression" in tools.mpq_create(str(src), str(tmp_path / "n.mpq"), "lzma")
    assert "isn't a folder" in tools.mpq_create(str(tmp_path / "nowhere"), str(tmp_path / "n.mpq"))


def test_tool_read_strings_override_order(tmp_path):
    g = make_game(tmp_path)
    everything = [g["base"], g["exp"], g["patch"]]
    out = tools.read_strings(everything)
    assert ("1. patchstring.tbl [patch.mpq] (2 strings, numbers from 10000); 2. expansionstring.tbl [exp.mpq] "
            "(2 strings, numbers from 20000); 3. string.tbl [base.mpq] (3 strings, numbers from 0)") in out
    assert "Not used: patchstring.tbl [exp.mpq] (2 strings) is replaced by patchstring.tbl [patch.mpq]" in out
    lines = tools.read_strings(everything, key="shared").splitlines()
    hits = [line.strip() for line in lines[lines.index("'shared':") + 1:]]
    assert hits == ["patchstring.tbl [patch.mpq] #10000 (the game uses this one): from patchstring",
                    "expansionstring.tbl [exp.mpq] #20001 (also defined here, overridden by the one above): from expansionstring",
                    "string.tbl [base.mpq] #2 (also defined here, overridden by the one above): from string",
                    "patchstring.tbl [exp.mpq] #10000 (in a replaced file, not used): from the old patchstring"]
    assert "string.tbl [base.mpq] #0 (the game uses this one): Hand Axe" in tools.read_strings(everything, key="hax")
    assert "Keys are case-sensitive; there is: hax" in tools.read_strings(everything, key="HAX")
    out = tools.read_strings(everything, key="20000")
    assert "expansionstring.tbl [exp.mpq] #20000 (by number), key 'r16': Io Rune" in out
    assert "patchstring.tbl [patch.mpq] #10001 (by number), key 'newkey': \u00ffc4Gold\\nSecond line" in \
        tools.read_strings(everything, key="10001")
    assert "#1 (by number), key 'ModStr1a': to Strength" in tools.read_strings(g["base"], key="1")
    out = tools.read_strings(everything, search="FROM")
    assert "'FROM': 4 match(es):" in out and "(replaced file)" in out
    assert "first 1 shown" in tools.read_strings(everything, search="from", limit=1)
    assert "Nothing contains" in tools.read_strings(everything, search="zzzz")
    assert "aus patchstring" in tools.read_strings(g["patch"], key="shared", language="deu")
    assert "no string tables under data\\local\\lng\\fra\\" in tools.read_strings(g["patch"], language="fra")
    # A loose .tbl, a folder of them, and a mod folder.
    loose = tmp_path / "mod" / "Data" / "Local" / "LNG" / "ENG"
    loose.mkdir(parents=True)
    (loose / "PatchString.tbl").write_bytes(tbl.build_tbl(raw_entries([("shared", "from the mod")])))
    for source in (str(loose / "PatchString.tbl"), str(loose), str(tmp_path / "mod")):
        assert "(the game uses this one): from the mod" in tools.read_strings([g["base"], source], key="shared")
    assert "No string tables found" in tools.read_strings(str(tmp_path / "mod" / "Data"))


def test_tool_read_strings_resurrected(tmp_path):
    folder = tmp_path / "strings"
    folder.mkdir()
    (folder / "item-runes.json").write_bytes(b"\xef\xbb\xbf" + json.dumps([
        {"id": 10902, "Key": "r16", "enUS": "Io Rune", "deDE": "[fs]Io-Rune"},
        {"id": 10903, "Key": "r16L", "enUS": "Io", "deDE": "Io"}]).encode())
    (folder / "ui.json").write_text('[\r\n {"id": 5, "Key": "ok", "enUS": "OK\\nthen"},\r\n]\r\n')   # trailing comma
    (folder / "broken.json").write_text("[{")
    out = tools.read_strings(str(folder), key="r16")
    assert "Diablo II: Resurrected string files: 2 file(s), 3 strings; showing enUS." in out
    assert "item-runes.json id 10902, key 'r16': Io Rune" in out and "Problem: broken.json" in out
    assert "id 10903, key 'r16L': Io" in tools.read_strings(str(folder), key="10903")
    assert "key 'r16': [fs]Io-Rune" in tools.read_strings(str(folder), search="io-rune", language="deDE")
    assert "ui.json id 5, key 'ok': OK\\nthen" in tools.read_strings(str(folder / "ui.json"), search="ok")
    assert "fields in these files: deDE, enUS" in tools.read_strings(str(folder), key="r16", language="frFR")


def test_tool_tbl_json_tools(tmp_path):
    src = tmp_path / "patchstring.tbl"
    data = tbl.build_tbl(raw_entries(), hash_size=101, max_tries=99)
    src.write_bytes(data)
    js = tmp_path / "strings.json"
    reply = tools.tbl_to_json(str(src), str(js))
    assert f"{len(STRINGS)} strings from patchstring.tbl" in reply and "rebuilds it byte for byte" in reply
    assert "already exists" in tools.tbl_to_json(str(src), str(js))
    out = tmp_path / "out" / "patchstring.tbl"
    reply = tools.json_to_tbl(str(js), str(out))
    assert "every string and key lookup matches" in reply and "1 entries repeat an earlier key" in reply
    assert out.read_bytes() == data
    # Edit the JSON: change one string, add one at the end.
    doc = json.loads(js.read_text(encoding="utf-8"))
    doc["entries"][0]["text"] = "Hatchet"
    doc["entries"].append({"key": "brandnew", "text": "New \u00ffc1string"})
    js.write_text(json.dumps(doc), encoding="utf-8")
    assert "Wrote" in tools.json_to_tbl(str(js), str(out), overwrite=True)
    assert "#10000 (the game uses this one): Hatchet" in tools.read_strings(str(out), key="hax")
    assert f"#{10000 + len(STRINGS)} (the game uses this one): New \u00ffc1string" in tools.read_strings(str(out), key="brandnew")
    assert "(the game uses this one): Hatchet" in tools.read_strings(str(js), key="hax")      # the JSON itself
    js.write_text("{nope")
    assert tools.json_to_tbl(str(js), str(out), overwrite=True).startswith("Couldn't do that: not valid JSON")
    assert tools.tbl_to_json(str(js), str(tmp_path / "x.json")).startswith("Couldn't do that")


def test_tool_bin_table_info(tmp_path):
    g = make_game(tmp_path)
    assert "compiled table, 5 records of 24 bytes each" in tools.bin_table_info(g["base"], "data\\global\\excel\\things.bin")
    assert "isn't a plain record table" in tools.bin_table_info(g["base"], "data/global/excel/odd.bin")
    assert "pass member=" in tools.bin_table_info(g["base"])
    p = tmp_path / "t.bin"
    p.write_bytes(struct.pack("<I", 3) + bytes(3 * 10))
    assert "t.bin: compiled table, 3 records of 10 bytes each" in tools.bin_table_info(str(p))
    p.write_bytes(b"ab")
    assert "too short" in tools.bin_table_info(str(p))


def test_tools_register_on_a_server_and_never_raise(tmp_path):
    from mcp.server.fastmcp import FastMCP
    server = FastMCP("test")
    for f in tools.tools():
        server.add_tool(f)
    listed = asyncio.run(server.list_tools())
    assert [t.name for t in listed] == ["mpq_list", "mpq_stat", "mpq_read", "mpq_grep", "mpq_extract", "mpq_create",
                                        "read_strings", "tbl_to_json", "json_to_tbl", "check_strings",
                                        "bin_table_info", "read_bin_table"]
    assert all(t.description and len(t.description) > 200 for t in listed)
    by_name = {t.name: t for t in listed}
    assert by_name["mpq_read"].inputSchema["required"] == ["path", "member"]
    assert by_name["json_to_tbl"].inputSchema["required"] == ["json", "out"]
    g = make_game(tmp_path)

    def call(name, args):
        result = asyncio.run(server.call_tool(name, args))
        content = result[0] if isinstance(result, tuple) else result
        return "\n".join(c.text for c in content)

    assert "from patchstring" in call("read_strings", {"source": [g["base"], g["patch"]], "key": "shared"})
    assert "Hand Axe" in call("read_strings", {"source": g["base"], "key": "hax"})
    missing = str(tmp_path / "missing")
    for f in tools.tools():
        for args in (("", ""), (missing, missing), (str(tmp_path), str(tmp_path)), (g["base"], "\0")):
            n = f.__wrapped__.__code__.co_argcount - len(f.__wrapped__.__defaults__ or ())
            reply = f(*args[:n], *(["x"] * (n - 2)))
            assert isinstance(reply, str) and reply


def test_tool_mpq_stat(tmp_path):
    g = make_game(tmp_path)
    out = tools.mpq_stat(g["base"], "data/global/excel/things.txt")
    assert "data\\global\\excel\\Things.txt" in out
    assert "size:" in out and "packed:" in out and "kind: text" in out
    bin_out = tools.mpq_stat(g["base"], "data\\global\\excel\\things.bin")
    assert "binary (compiled table" in bin_out
    miss = tools.mpq_stat(g["base"], "data\\global\\excel\\nope.txt")
    assert "has no member named" in miss


def test_tool_mpq_grep(tmp_path):
    wide_row = "Fireball\t" + "\t".join(f"col{i}" for i in range(40)) + "\tMAGIC_NEEDLE_HERE\tend"
    archive = tmp_path / "grep.mpq"
    mpq.write_mpq(
        archive,
        {
            "data\\global\\excel\\skills.txt": f"skill\trest\r\n{wide_row}\r\nIceBolt\tfoo\r\n".encode(),
            "data\\global\\excel\\misc.txt": b"name\tcode\r\nPotion\thp1\r\nmagic_needle_here\tmp1\r\n",
            "data\\global\\sfx\\hit.wav": b"RIFF\x00\x00\x00\x00WAVEmagic_needle_here\x00\x00",
        },
        compression="zlib",
    )
    out = tools.mpq_grep(str(archive), "magic_needle_here")
    assert "2 match(es)" in out
    assert "[Fireball]" in out and "..." in out
    assert "misc.txt:3 [magic_needle_here]" in out
    assert "hit.wav" not in out

    # Case-sensitive matches only exact case
    cs = tools.mpq_grep(str(archive), "MAGIC_NEEDLE_HERE", case_sensitive=True)
    assert "1 match(es)" in cs and "skills.txt:2" in cs

    # Pattern filter narrows files and skips binary even when pattern matches .wav
    only_skills = tools.mpq_grep(str(archive), "magic_needle_here", pattern="*skills*")
    assert "1 match(es)" in only_skills and "misc.txt" not in only_skills
    wav_scan = tools.mpq_grep(str(archive), "magic_needle_here", pattern="*.wav")
    assert "0 match(es)" in wav_scan and "skipped 1 binary" in wav_scan

    # Limit truncation and empty query validation
    limited = tools.mpq_grep(str(archive), "magic_needle_here", limit=1)
    assert "stopped at limit=1" in limited
    assert tools.mpq_grep(str(archive), "").startswith("Couldn't do that")
