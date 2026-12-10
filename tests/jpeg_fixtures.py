"""Synthetic JPEG fixtures written in pure Python, so tests can make the encodings ffmpeg cannot write.

Every picture is a grid of flat 8x8 blocks (only DC coefficients), which is enough to make real, decodable baseline,
progressive and four-component (CMYK) JPEGs of any block-aligned size, with an optional EXIF block carrying an
orientation, a capture time and GPS. No external tool and no real photograph is involved.

    jpeg(blocks, progressive=False, cmyk=False, exif=None) -> bytes
    exif(orientation=None, taken=None, gps=None) -> APP1 payload bytes
"""
import struct

# ITU T.81 Annex K: the standard luminance DC table (categories 0-11)
DC_BITS = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0]
DC_VALS = list(range(12))


def _codes(bits, vals):
    """Canonical Huffman codes {symbol: (code, length)} from a DHT bits/values pair."""
    out, code, k = {}, 0, 0
    for length in range(1, 17):
        for _ in range(bits[length - 1]):
            out[vals[k]] = (code, length)
            code += 1
            k += 1
        code <<= 1
    return out


class _Bits:
    def __init__(self):
        self.out, self.acc, self.n = bytearray(), 0, 0

    def put(self, value, length):
        for i in range(length - 1, -1, -1):
            self.acc = (self.acc << 1) | ((value >> i) & 1)
            self.n += 1
            if self.n == 8:
                self.out.append(self.acc)
                if self.acc == 0xFF:
                    self.out.append(0)           # byte stuffing
                self.acc, self.n = 0, 0

    def flush(self):
        if self.n:
            self.put((1 << (8 - self.n)) - 1, 8 - self.n)   # pad with ones
        return bytes(self.out)


def _segment(marker, body):
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(body) + 2) + body


def _dht(cls, ident, bits, vals):
    return _segment(0xC4, bytes([(cls << 4) | ident]) + bytes(bits) + bytes(vals))


def _magnitude(v):
    """(category, bits) of a DC difference."""
    if v == 0:
        return 0, 0
    size = abs(v).bit_length()
    return size, v if v > 0 else v + (1 << size) - 1


def _ifd(entries, base, end_offset_next=0):
    """Little-endian IFD bytes for [(tag, type, count, value_bytes)]; values over 4 bytes go after the IFD."""
    head = struct.pack("<H", len(entries))
    extra = b""
    data_at = base + 2 + 12 * len(entries) + 4
    for tag, typ, count, value in entries:
        if len(value) <= 4:
            head += struct.pack("<HHI", tag, typ, count) + value.ljust(4, b"\0")
        else:
            head += struct.pack("<HHII", tag, typ, count, data_at + len(extra))
            extra += value + (b"\0" if len(value) % 2 else b"")
    return head + struct.pack("<I", end_offset_next) + extra


def _rational(*nums):
    return b"".join(struct.pack("<II", int(round(n * 10000)), 10000) for n in nums)


def exif(orientation=None, taken=None, gps=None):
    """An APP1 'Exif' payload: orientation (1-8), taken ('YYYY:MM:DD HH:MM:SS'), gps (lat, lon) in degrees."""
    ifd0 = []
    if orientation is not None:
        ifd0.append((0x0112, 3, 1, struct.pack("<H", orientation)))
    # sub-IFD offsets are fixed after IFD0 is sized: IFD0 holds orientation, ExifIFD pointer and GPS pointer
    n0 = len(ifd0) + (1 if taken else 0) + (1 if gps else 0)
    ifd0_size = 2 + 12 * n0 + 4
    pos = 8 + ifd0_size
    exif_ifd = gps_ifd = b""
    if taken:
        value = taken.encode() + b"\0"
        exif_ifd = _ifd([(0x9003, 2, len(value), value)], pos)
        ifd0.append((0x8769, 4, 1, struct.pack("<I", pos)))
        pos += len(exif_ifd)
    if gps:
        lat, lon = gps
        dms = []
        for v in (abs(lat), abs(lon)):
            d = int(v)
            m = int((v - d) * 60)
            dms.append((d, m, (v - d - m / 60) * 3600))
        gps_ifd = _ifd([(1, 2, 2, (b"N" if lat >= 0 else b"S") + b"\0"), (2, 5, 3, _rational(*dms[0])),
                        (3, 2, 2, (b"E" if lon >= 0 else b"W") + b"\0"), (4, 5, 3, _rational(*dms[1]))], pos)
        ifd0.append((0x8825, 4, 1, struct.pack("<I", pos)))
    ifd0.sort()
    tiff = b"II*\0" + struct.pack("<I", 8) + _ifd(ifd0, 8) + exif_ifd + gps_ifd
    return b"Exif\0\0" + tiff


def jpeg(blocks, progressive=False, cmyk=False, exif_payload=None, icc=None):
    """A real JPEG from `blocks`: rows of per-block colours (tuples of 1, 3 or 4 component values, 0-255).
    Three components are written as YCbCr values as given (pass (y, cb, cr)); four are Adobe CMYK. `icc`: profile
    bytes embedded as one APP2 ICC_PROFILE segment (under 64 KB)."""
    rows, cols = len(blocks), len(blocks[0])
    nc = len(blocks[0][0])
    assert (nc == 4) == bool(cmyk), "four components are CMYK"
    h, w = rows * 8, cols * 8
    out = b"\xff\xd8"
    if exif_payload:
        out += _segment(0xE1, exif_payload)
    if icc:
        out += _segment(0xE2, b"ICC_PROFILE\0\x01\x01" + icc)
    if cmyk:
        out += _segment(0xEE, b"Adobe" + struct.pack(">HHHB", 100, 0, 0, 0))     # transform 0: plain CMYK
    else:
        out += _segment(0xE0, b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0")
    out += _segment(0xDB, b"\x00" + bytes([1] * 64))                            # quantisation table 0: all ones
    comps = b"".join(bytes([i + 1, 0x11, 0]) for i in range(nc))
    out += _segment(0xC2 if progressive else 0xC0, bytes([8]) + struct.pack(">HH", h, w) + bytes([nc]) + comps)
    dc = _codes(DC_BITS, DC_VALS)
    out += _dht(0, 0, DC_BITS, DC_VALS)

    def dc_scan(bits):
        pred = [0] * nc
        for r in range(rows):
            for c in range(cols):
                for k in range(nc):
                    coef = (blocks[r][c][k] - 128) * 8          # flat block: DC = 8 * (level - 128)
                    size, extra = _magnitude(coef - pred[k])
                    pred[k] = coef
                    bits.put(*dc[size])
                    if size:
                        bits.put(extra, size)
                    if not progressive:
                        bits.put(*ac[0x00])                     # EOB: every AC coefficient is zero

    if not progressive:
        ac_bits = [0, 1] + [0] * 14
        ac = _codes(ac_bits, [0x00])
        out += _dht(1, 0, ac_bits, [0x00])
        out += _segment(0xDA, bytes([nc]) + b"".join(bytes([i + 1, 0x00]) for i in range(nc)) + bytes([0, 63, 0]))
        b = _Bits()
        dc_scan(b)
        return out + b.flush() + b"\xff\xd9"
    # progressive: one interleaved DC scan, then one AC scan per component that is a single end-of-band run
    out += _segment(0xDA, bytes([nc]) + b"".join(bytes([i + 1, 0x00]) for i in range(nc)) + bytes([0, 0, 0]))
    b = _Bits()
    dc_scan(b)
    out += b.flush()
    count = rows * cols
    n = count.bit_length() - 1
    symbol = n << 4                                            # EOBn: a run of count blocks
    ac_bits = [1] + [0] * 15
    for k in range(nc):
        out += _dht(1, 0, ac_bits, [symbol])
        out += _segment(0xDA, bytes([1, k + 1, 0x00, 1, 63, 0]))
        b = _Bits()
        b.put(0, 1)
        if n:
            b.put(count - (1 << n), n)
        out += b.flush()
    return out + b"\xff\xd9"


RED, BLUE, GREEN = (76, 85, 255), (29, 255, 107), (150, 44, 21)       # approximate YCbCr


def halves(cols=4, rows=2, left=RED, right=BLUE):
    """Left half one colour, right half another: orientation shows in where each colour lands."""
    return [[left if c < cols // 2 else right for c in range(cols)] for _ in range(rows)]
