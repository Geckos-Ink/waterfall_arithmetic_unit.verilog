# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""Dependency-free image I/O for WGPU (PNG write/read, RGB332 decode)."""

from __future__ import annotations

from pathlib import Path
import struct
import zlib


def read_png(path: str | Path) -> list[list[tuple[int, int, int, int]]]:
    """Decode an 8-bit, non-interlaced grey/RGB/RGBA/palette PNG to RGBA rows."""
    data = Path(path).read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG file")
    pos, idat, palette = 8, b"", None
    width = height = ctype = 0
    while pos + 8 <= len(data):
        length, tag = struct.unpack_from(">I4s", data, pos)
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height, depth, ctype, _comp, _filt, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or interlace != 0 or ctype not in (0, 2, 3, 4, 6):
                raise ValueError("only 8-bit non-interlaced PNGs are supported")
            if width * height > 1 << 24:
                raise ValueError("PNG too large")
        elif tag == b"PLTE":
            palette = [tuple(body[i : i + 3]) for i in range(0, len(body), 3)]
        elif tag == b"IDAT":
            idat += body
        elif tag == b"IEND":
            break
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    stride = width * channels
    raw = zlib.decompressobj().decompress(idat, (stride + 1) * height + 1)
    if len(raw) < (stride + 1) * height:
        raise ValueError("truncated PNG data")
    rows: list[list[tuple[int, int, int, int]]] = []
    prev = bytearray(stride)
    for y in range(height):
        kind = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - channels] if i >= channels else 0
            b = prev[i]
            c = prev[i - channels] if i >= channels else 0
            if kind == 1:
                line[i] = (line[i] + a) & 0xFF
            elif kind == 2:
                line[i] = (line[i] + b) & 0xFF
            elif kind == 3:
                line[i] = (line[i] + (a + b) // 2) & 0xFF
            elif kind == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
        prev = line
        row = []
        for x in range(width):
            px = line[x * channels : (x + 1) * channels]
            if ctype == 3:
                row.append((*(palette[px[0]] if palette else (0, 0, 0)), 255))
            elif ctype == 0:
                row.append((px[0], px[0], px[0], 255))
            elif ctype == 4:
                row.append((px[0], px[0], px[0], px[1]))
            elif ctype == 2:
                row.append((px[0], px[1], px[2], 255))
            else:
                row.append((px[0], px[1], px[2], px[3]))
        rows.append(row)
    return rows


def rgb332_to_rgb(value: int) -> tuple[int, int, int]:
    r = (value >> 5) & 7
    g = (value >> 2) & 7
    b = value & 3
    return (r * 255 // 7, g * 255 // 7, b * 255 // 3)


def write_png(path: str | Path, rows: list[list[tuple[int, int, int]]], upscale: int = 1) -> Path:
    """Write an RGB PNG; ``upscale`` repeats pixels (nearest neighbour)."""
    height = len(rows) * upscale
    width = len(rows[0]) * upscale
    raw = bytearray()
    for row in rows:
        line = bytearray([0])
        for r, g, b in row:
            line += bytes((r, g, b)) * upscale
        raw += bytes(line) * upscale

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    png += chunk(b"IEND", b"")
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(png)
    return out


def write_rgb332_png(path: str | Path, image: list[list[int]], upscale: int = 4) -> Path:
    return write_png(path, [[rgb332_to_rgb(v) for v in row] for row in image], upscale)


def diff_image(a: list[list[int]], b: list[list[int]]) -> list[list[tuple[int, int, int]]]:
    """Mismatch map: grey where equal (dimmed), red where the pixels differ."""
    out = []
    for ra, rb in zip(a, b):
        row = []
        for va, vb in zip(ra, rb):
            if va == vb:
                r, g, bb = rgb332_to_rgb(va)
                row.append((r // 4, g // 4, bb // 4))
            else:
                row.append((255, 0, 0))
        out.append(row)
    return out
