"""A QR code for Settings → Devices → Connect your phone (docs/IPHONE-APP.md): the server's address, which the iPhone
app's first screen scans. Byte mode, error correction level M, versions 1-10 (up to 213 bytes, far more than an
address). The page draws the modules itself, so nothing new is downloaded until the button is pressed, and the server
image needs no new package. The construction follows ISO/IEC 18004 as laid out by Project Nayuki's reference encoder;
tests/test_d31_phone_qr.py checks the matrices against the `qrcode` npm package's for every mask."""

from __future__ import annotations

from itertools import pairwise

# Per version 1-10, level M: error-correction codewords per block and the number of blocks.
_ECC_PER_BLOCK = (0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26)
_BLOCKS = (0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5)
_FORMAT_M = 0  # level M's two format bits
MAX_VERSION = 10


def _raw_modules(ver: int) -> int:
    """Modules left for data and error correction once the function patterns are drawn."""
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        align = ver // 7 + 2
        result -= (25 * align - 10) * align - 55
        if ver >= 7:
            result -= 36
    return result


def _data_codewords(ver: int) -> int:
    return _raw_modules(ver) // 8 - _ECC_PER_BLOCK[ver] * _BLOCKS[ver]


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _codewords(text: bytes, ver: int) -> list[int]:
    """The data in byte mode, padded, split into blocks with their error correction, interleaved."""
    bits: list[int] = []

    def put(value: int, n: int) -> None:
        bits.extend((value >> i) & 1 for i in reversed(range(n)))

    capacity = _data_codewords(ver) * 8
    put(0b0100, 4)
    put(len(text), 8 if ver < 10 else 16)
    for b in text:
        put(b, 8)
    put(0, min(4, capacity - len(bits)))
    put(0, -len(bits) % 8)
    pad = 0xEC
    while len(bits) < capacity:
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    data = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]

    blocks_n, ecc_len = _BLOCKS[ver], _ECC_PER_BLOCK[ver]
    raw = _raw_modules(ver) // 8
    short_n = blocks_n - raw % blocks_n
    short_len = raw // blocks_n
    divisor = _rs_divisor(ecc_len)
    blocks, k = [], 0
    for i in range(blocks_n):
        dat = data[k:k + short_len - ecc_len + (0 if i < short_n else 1)]
        k += len(dat)
        ecc = _rs_remainder(dat, divisor)
        if i < short_n:
            dat = [*dat, 0]
        blocks.append(dat + ecc)
    out = []
    for i in range(len(blocks[0])):
        for j, block in enumerate(blocks):
            if i != short_len - ecc_len or j >= short_n:
                out.append(block[i])
    return out


def _alignment_positions(ver: int, size: int) -> list[int]:
    if ver == 1:
        return []
    align = ver // 7 + 2
    step = (ver * 8 + align * 3 + 5) // (align * 4 - 4) * 2
    return list(reversed([size - 7 - i * step for i in range(align - 1)] + [6]))


def _penalty(m: list[list[bool]]) -> int:
    """ISO 18004's mask score: long runs, 2x2 blocks, finder-like runs, and the dark share."""
    size, score = len(m), 0
    lines = ["".join("1" if c else "0" for c in row) for row in m]
    lines += ["".join("1" if m[y][x] else "0" for y in range(size)) for x in range(size)]
    for line in lines:
        run = 1
        for a, b in pairwise(line):
            if a == b:
                run += 1
            else:
                score += run - 2 if run >= 5 else 0
                run = 1
        score += run - 2 if run >= 5 else 0
        padded = "0000" + line + "0000"
        for pattern in ("10111010000", "00001011101"):
            start = padded.find(pattern)
            while start != -1:
                score += 40
                start = padded.find(pattern, start + 1)
    for y in range(size - 1):
        for x in range(size - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    dark = sum(map(sum, m))
    total = size * size
    score += (abs(dark * 20 - total * 10) + total - 1) // total * 10 - 10
    return score


_MASKS = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)


def encode(text: str, mask: int | None = None) -> list[list[bool]]:
    """The QR code of ``text`` (UTF-8) as rows of modules, True for dark. ``mask`` forces one of the 8 masks (the
    tests); by default the one with the lowest penalty. Raises ValueError past version 10."""
    raw = text.encode("utf-8")
    fits = (v for v in range(1, MAX_VERSION + 1) if 4 + (8 if v < 10 else 16) + 8 * len(raw) <= _data_codewords(v) * 8)
    ver = next(fits, 0)
    if not ver:
        raise ValueError("too long for a QR code here")
    size = ver * 4 + 17
    modules = [[False] * size for _ in range(size)]
    function = [[False] * size for _ in range(size)]

    def setf(x: int, y: int, dark: bool) -> None:
        modules[y][x] = dark
        function[y][x] = True

    for i in range(size):
        setf(6, i, i % 2 == 0)
        setf(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                if 0 <= cx + dx < size and 0 <= cy + dy < size:
                    setf(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    positions = _alignment_positions(ver, size)
    last = len(positions) - 1
    for i, ax in enumerate(positions):
        for j, ay in enumerate(positions):
            if (i, j) in ((0, 0), (0, last), (last, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    setf(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)

    for x, y in _format_cells(size):  # reserved now, written once the mask is chosen
        setf(x, y, False)
    setf(8, size - 8, True)
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = ver << 12 | rem
        for i in range(18):
            dark = (bits >> i) & 1 == 1
            a, b = size - 11 + i % 3, i // 3
            setf(a, b, dark)
            setf(b, a, dark)

    data = _codewords(raw, ver)
    i = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not function[y][x] and i < len(data) * 8:
                    modules[y][x] = (data[i >> 3] >> (7 - (i & 7))) & 1 == 1
                    i += 1
        right -= 2

    def masked(msk: int) -> list[list[bool]]:
        return [[modules[y][x] ^ (not function[y][x] and _MASKS[msk](x, y)) for x in range(size)] for y in range(size)]

    if mask is None:
        mask = min(range(8), key=lambda k: (_penalty(_with_format(masked(k), size, k)), k))
    return _with_format(masked(mask), size, mask)


def _format_cells(size: int) -> list[tuple[int, int]]:
    """(x, y) of the 15 format bits, both copies, in bit order (bit 0 first)."""
    first = [(8, i) for i in range(6)] + [(8, 7), (8, 8), (7, 8)] + [(14 - i, 8) for i in range(9, 15)]
    second = [(size - 1 - i, 8) for i in range(8)] + [(8, size - 15 + i) for i in range(8, 15)]
    return first + second


def _with_format(m: list[list[bool]], size: int, msk: int) -> list[list[bool]]:
    data = _FORMAT_M << 3 | msk
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    bits = (data << 10 | rem) ^ 0x5412
    for i, (x, y) in enumerate(_format_cells(size)):
        m[y][x] = (bits >> (i % 15)) & 1 == 1
    return m


def rows(text: str) -> list[str]:
    """The modules as strings of 0 and 1, one per row, for the page to draw."""
    return ["".join("1" if c else "0" for c in row) for row in encode(text)]
