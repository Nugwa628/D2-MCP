"""Minimal MPQ (v1) reader for Diablo II archives: hash/block tables, encryption, zlib/bzip2/PKWARE implode."""
import struct, zlib, bz2

_CT = []
def _crypt_table():
    seed = 0x00100001
    t = [0] * 0x500
    for i in range(0x100):
        j = i
        for _ in range(5):
            seed = (seed * 125 + 3) % 0x2AAAAB
            hi = (seed & 0xFFFF) << 16
            seed = (seed * 125 + 3) % 0x2AAAAB
            t[j] = hi | (seed & 0xFFFF)
            j += 0x100
    return t
_CT = _crypt_table()

def hs(s, kind):
    s1, s2 = 0x7FED7FED, 0xEEEEEEEE
    for ch in s.upper().replace('/', '\\'):
        c = ord(ch)
        s1 = (_CT[(kind << 8) + c] ^ (s1 + s2)) & 0xFFFFFFFF
        s2 = (c + s1 + s2 + (s2 << 5) + 3) & 0xFFFFFFFF
    return s1

def decrypt(data, key):
    n = len(data) // 4
    out = []
    seed = 0xEEEEEEEE
    for v in struct.unpack('<%dI' % n, data[:n * 4]):
        seed = (seed + _CT[0x400 + (key & 0xFF)]) & 0xFFFFFFFF
        d = v ^ ((key + seed) & 0xFFFFFFFF)
        key = ((((~key) << 0x15) + 0x11111111) | (key >> 0x0B)) & 0xFFFFFFFF
        seed = (d + seed + (seed << 5) + 3) & 0xFFFFFFFF
        out.append(d)
    return struct.pack('<%dI' % n, *out) + data[n * 4:]

# ---- PKWARE DCL explode (port of zlib's contrib/blast) ----
_LITLEN = [11, 124, 8, 7, 28, 7, 188, 13, 76, 4, 10, 8, 12, 10, 12, 10, 8, 23, 8,
           9, 7, 6, 7, 8, 7, 6, 55, 8, 23, 24, 12, 11, 7, 9, 11, 12, 6, 7, 22, 5,
           7, 24, 6, 11, 9, 6, 7, 22, 7, 11, 38, 7, 9, 8, 25, 11, 8, 11, 9, 12,
           8, 12, 5, 38, 5, 38, 5, 11, 7, 5, 6, 21, 6, 10, 53, 8, 7, 24, 10, 27,
           44, 253, 253, 253, 252, 252, 252, 13, 12, 45, 12, 45, 12, 61, 12, 45,
           44, 173]
_LENLEN = [2, 35, 36, 53, 38, 23]
_DISTLEN = [2, 20, 53, 230, 247, 151, 248]
_BASE = [3, 2, 4, 5, 6, 7, 8, 9, 10, 12, 16, 24, 40, 72, 136, 264]
_EXTRA = [0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8]

def _construct(rep):
    lengths = []
    for b in rep:
        lengths += [(b & 15)] * ((b >> 4) + 1)
    count = [0] * 14
    for l in lengths:
        count[l] += 1
    offs = [0] * 14
    for l in range(1, 13):
        offs[l + 1] = offs[l] + count[l]
    sym = [0] * len(lengths)
    for s, l in enumerate(lengths):
        if l:
            sym[offs[l]] = s; offs[l] += 1
    return count, sym
_LIT, _LEN, _DIST = _construct(_LITLEN), _construct(_LENLEN), _construct(_DISTLEN)

def explode(src):
    pos = [0]; bitbuf = [0]; bitcnt = [0]
    def bits(n):
        v = bitbuf[0]
        while bitcnt[0] < n:
            v |= src[pos[0]] << bitcnt[0]; pos[0] += 1; bitcnt[0] += 8
        bitbuf[0] = v >> n; bitcnt[0] -= n
        return v & ((1 << n) - 1)
    def decode(h):
        count, sym = h
        code = first = index = 0
        for l in range(1, 14):
            code |= bits(1) ^ 1
            c = count[l]
            if code < first + c:
                return sym[index + (code - first)]
            index += c; first += c; first <<= 1; code <<= 1
        raise ValueError('bad code')
    lit = bits(8); dict_ = bits(8)
    out = bytearray()
    while True:
        if bits(1):
            sym = decode(_LEN)
            ln = _BASE[sym] + bits(_EXTRA[sym])
            if ln == 519:
                break
            sym = 2 if ln == 2 else dict_
            dist = (decode(_DIST) << sym) + bits(sym) + 1
            for _ in range(ln):
                out.append(out[-dist])
        else:
            out.append(decode(_LIT) if lit else bits(8))
    return bytes(out)

def decompress(data):
    m = data[0]; data = data[1:]
    if m & 0x10:
        data = bz2.decompress(data); m &= ~0x10
    if m & 0x08:
        data = explode(data); m &= ~0x08
    if m & 0x02:
        data = zlib.decompress(data); m &= ~0x02
    if m:
        raise NotImplementedError('compression mask %#x' % data[0])
    return data

class MPQ:
    def __init__(self, blob):
        off = 0
        while True:
            off = blob.find(b'MPQ\x1a', off)
            if off < 0:
                raise ValueError('no MPQ header')
            if off % 512 == 0:
                break
            off += 1
        self.b, self.base = blob, off
        hsize, asize, ver, sshift, hpos, bpos, hcount, bcount = struct.unpack_from('<IIHHIIII', blob, off + 4)
        self.sector = 512 << sshift
        ht = decrypt(blob[off + hpos: off + hpos + hcount * 16], hs('(hash table)', 3))
        bt = decrypt(blob[off + bpos: off + bpos + bcount * 16], hs('(block table)', 3))
        self.hashes = [struct.unpack_from('<IIHHI', ht, i * 16) for i in range(hcount)]
        self.blocks = [struct.unpack_from('<IIII', bt, i * 16) for i in range(bcount)]

    def find(self, name):
        n = len(self.hashes)
        i = hs(name, 0) % n; a, b = hs(name, 1), hs(name, 2)
        for _ in range(n):
            h1, h2, _l, _p, blk = self.hashes[i]
            if blk == 0xFFFFFFFF:
                return None
            if h1 == a and h2 == b and blk != 0xFFFFFFFE:
                return blk
            i = (i + 1) % n
        return None

    def read(self, name):
        blk = self.find(name)
        if blk is None:
            return None
        fpos, csize, fsize, flags = self.blocks[blk]
        raw = self.b[self.base + fpos: self.base + fpos + csize]
        key = None
        if flags & 0x10000:
            key = hs(name.replace('/', '\\').split('\\')[-1], 3)
            if flags & 0x20000:
                key = ((key + fpos) ^ fsize) & 0xFFFFFFFF
        if not flags & 0x300:
            return decrypt(raw, key) if key is not None else raw
        nsec = (fsize + self.sector - 1) // self.sector
        if flags & 0x1000000:
            return decompress(raw) if csize < fsize else raw
        st = raw[:(nsec + 1) * 4]
        if key is not None:
            st = decrypt(st, (key - 1) & 0xFFFFFFFF)
        offs = struct.unpack('<%dI' % (nsec + 1), st)
        out = bytearray()
        for i in range(nsec):
            chunk = raw[offs[i]:offs[i + 1]]
            if key is not None:
                chunk = decrypt(chunk, (key + i) & 0xFFFFFFFF)
            want = min(self.sector, fsize - i * self.sector)
            if len(chunk) < want:
                chunk = explode(chunk) if flags & 0x100 else decompress(chunk)
            out += chunk
        return bytes(out)

