#!/usr/bin/env python3
"""Make app/static/grain.png, the film-grain tile (docs/UI.md "Day 30: film grain").

A 64x64 tile of random 2-bit noise as a palette PNG: two dark and two light specks, each with its own alpha, so the
intensity is set here and the CSS has nothing to dial. styles.css draws it at 64px with overlay blending, so a speck is
1 CSS pixel and black stays black (the owner's pick, "finer"). Run: python3 scripts/grain-tile.py [strength [out.png]];
strength 1.0 is today's tile. The beta's first, "aggressive" setting drew it at 128px without blending; "less" was
0.5 of that (docs/UI.md "Day 30: film grain").
"""
import random
import struct
import sys
import zlib
from pathlib import Path

SIZE, BITS = 64, 2
strength = float(sys.argv[1]) if len(sys.argv) > 1 else 1.0
# Dark strong, dark faint, light faint, light strong: alpha out of 255.
palette = [(0, 0, 0), (0, 0, 0), (255, 255, 255), (255, 255, 255)]
alphas = [min(255, round(a * strength)) for a in (40, 16, 16, 36)]
random.seed(30)
rows = []
for _ in range(SIZE):
    row, acc = bytearray(), 0
    for x in range(SIZE):
        acc = (acc << BITS) | random.randrange(1 << BITS)  # noqa: S311 - a picture's noise, seeded on purpose
        if (x + 1) * BITS % 8 == 0:
            row.append(acc)
            acc = 0
    rows.append(b"\0" + bytes(row))


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, BITS, 3, 0, 0, 0))
       + chunk(b"PLTE", b"".join(bytes(c) for c in palette)) + chunk(b"tRNS", bytes(alphas))
       + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))
STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
out = Path(sys.argv[2]) if len(sys.argv) > 2 else STATIC / "grain.png"
out.write_bytes(png)
print(f"{out}: {len(png)} bytes, alphas {alphas}")
