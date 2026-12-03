# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""Dependency-free image output for WGPU framebuffers (PNG, RGB332 decode)."""

from __future__ import annotations

from pathlib import Path
import struct
import zlib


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
