#!/usr/bin/env python3
"""Make app/static/grain.png, the backdrop film grain (docs/UI.md "Day 33", Wrapped-style round).

The owner wants the grain of Spotify Wrapped's branding: fine (about one device pixel), monochrome, organic, with no
visible repeat, clearly there on a near-black ground. The day-30 grain was a 128 px tile of hard specks over every page
(a fixed full-screen layer: "looks too cheap"). This tile is the opposite on every count:

* 480x480, so the repeat is far past what a phone shows in one screen; the CSS draws it at 480/320/240/160 CSS px for a
  1x/1.5x/2x/3x screen, so one noise pixel is one DEVICE pixel (the grain is the finest thing the screen can show);
* gaussian noise, softened by a [0.45, 1, 0.45] kernel per axis (neighbours correlate by about 0.5, like film: not the
  salt-and-pepper of a random fill), wrapped, so it tiles without a seam. The CSS draws it twice, the second layer at
  4/5 of the first's size and offset, so what repeats at 480 px is only part of the grain (the lag-480 correlation
  falls from 1.0 to about 0.6) and the pair's period is 1920 px;
* four states by rank, so it is a 2-bit palette PNG (a gray+alpha picture of this size is an order of magnitude bigger):
  black at a small alpha, transparent, white at two alphas. Plain alpha blending, never a blend mode: no extra surface.
  White grain outweighs black, as on film over black: lit grains on a dark ground, not holes in it.

Run: python3 scripts/grain-tile.py [out.png]
"""
import random
import struct
import sys
import zlib
from pathlib import Path

SIZE, BITS = 480, 2
KERNEL = (0.45, 1.0, 0.45)
# rank bands (share of pixels), palette index = band: black, transparent, white (soft), white (bright)
SHARES = (0.22, 0.28, 0.28, 0.22)
PALETTE = [(0, 0, 0), (0, 0, 0), (255, 255, 255), (255, 255, 255)]
ALPHAS = [24, 0, 4, 7]
random.seed(3305)

field = [[random.gauss(0.0, 1.0) for _ in range(SIZE)] for _ in range(SIZE)]


def blur(rows):
    out = []
    for row in rows:  # across, wrapped
        out.append([KERNEL[0] * row[x - 1] + KERNEL[1] * row[x] + KERNEL[2] * row[(x + 1) % SIZE] for x in range(SIZE)])
    return [[KERNEL[0] * out[y - 1][x] + KERNEL[1] * out[y][x] + KERNEL[2] * out[(y + 1) % SIZE][x]
             for x in range(SIZE)] for y in range(SIZE)]


field = blur(field)
ranked = sorted(v for row in field for v in row)
cuts, acc = [], 0.0
for share in SHARES[:-1]:
    acc += share
    cuts.append(ranked[int(acc * len(ranked))])


def band(v):
    return sum(v > c for c in cuts)


rows = []
for y in range(SIZE):
    row, packed = bytearray(), 0
    for x in range(SIZE):
        packed = (packed << BITS) | band(field[y][x])
        if (x + 1) * BITS % 8 == 0:
            row.append(packed)
            packed = 0
    rows.append(b"\0" + bytes(row))


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, BITS, 3, 0, 0, 0))
       + chunk(b"PLTE", b"".join(bytes(c) for c in PALETTE)) + chunk(b"tRNS", bytes(ALPHAS))
       + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))
STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
out = Path(sys.argv[1]) if len(sys.argv) > 1 else STATIC / "grain.png"
out.write_bytes(png)
print(f"{out}: {len(png)} bytes, alphas {ALPHAS}")
