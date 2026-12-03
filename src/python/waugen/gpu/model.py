# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""Bit-exact software model of the generated WGPU -- the correctness oracle.

It mirrors the RTL's arithmetic (widths, wrap-around, saturation, traversal
order and the per-lane dither constants), so a hardware framebuffer must
match :attr:`GpuModel.color` byte for byte. Timing is not modelled; only the
event counters that do not depend on timing are.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import GpuConfig
from .isa import GeometryProcessor, ProgramImage, s32, sext
from .shaders import REG_VIN, REG_VREC, VREC_FIELDS

# Command opcodes (word[31:24]).
CMD_END = 0x00
CMD_CLEAR = 0x01
CMD_SETREG = 0x02
CMD_VERTS = 0x03
CMD_TRIS = 0x04
CMD_SET_VS = 0x05
CMD_SET_SETUP = 0x06
CMD_STATE = 0x07
CMD_STORE = 0x08  # [op | count(24)] [word address] count words -> external memory
CMD_CALL = 0x09  # [op | count(24)] [word address] -> execute count stored words

# Lane accumulator formats.
EDGE_BITS = 30
DEPTH_BITS = 29
DEPTH_FRAC = 12
COLOR_BITS = 22
COLOR_FRAC = 12

PARAM_BX0, PARAM_BY0, PARAM_BX1, PARAM_BY1 = 21, 22, 23, 24
PARAM_COUNT = 25

BAYER4 = (
    (0, 8, 2, 10),
    (12, 4, 14, 6),
    (3, 11, 1, 9),
    (15, 7, 13, 5),
)

CLEAR_DEPTH = 0xFFFF


def command_length(words: list[int], index: int) -> int:
    """Length in words of the command starting at ``words[index]``."""
    word = words[index]
    op = (word >> 24) & 0xFF
    if op == CMD_SETREG:
        return 2
    if op == CMD_VERTS:
        return 1 + 3 * (word & 0xFFFF)
    if op == CMD_TRIS:
        return 1 + (word & 0xFFFF)
    if op == CMD_STORE:
        return 2 + (word & 0xFFFFFF)
    if op == CMD_CALL:
        return 2
    return 1


def lane_attributes(config: GpuConfig) -> list[tuple[int, int]]:
    """(attribute index, accumulator width) for every per-lane accumulator."""
    attrs = [(0, EDGE_BITS), (1, EDGE_BITS), (2, EDGE_BITS)]
    if config.features.depth_test:
        attrs.append((3, DEPTH_BITS))
    if config.features.gouraud:
        attrs += [(4, COLOR_BITS), (5, COLOR_BITS), (6, COLOR_BITS)]
    return attrs


def sat_color(value: int) -> int:
    """Saturate a COLOR_BITS accumulator to 0..255."""
    value &= (1 << COLOR_BITS) - 1
    if value >> (COLOR_BITS - 1):
        return 0
    if value >> (COLOR_FRAC + 8):
        return 255
    return (value >> COLOR_FRAC) & 0xFF


def depth16(value: int) -> int:
    value &= (1 << DEPTH_BITS) - 1
    if value >> (DEPTH_BITS - 1):
        return 0
    return (value >> DEPTH_FRAC) & 0xFFFF


def quantize(r: int, g: int, b: int, bayer: int, dither: bool) -> int:
    """RGB888 -> RGB332, optionally with the lane's ordered-dither offset."""
    if dither:
        r = min(7, (r + 2 * bayer) >> 5)
        g = min(7, (g + 2 * bayer) >> 5)
        b = min(3, (b + 4 * bayer) >> 6)
    else:
        r, g, b = r >> 5, g >> 5, b >> 6
    return (r << 5) | (g << 2) | b


@dataclass
class GpuCounters:
    verts: int = 0
    tris_in: int = 0
    tris_culled: int = 0
    tris_raster: int = 0
    pix_tested: int = 0
    pix_written: int = 0
    raster_positions: int = 0

    def as_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


@dataclass
class GpuModel:
    config: GpuConfig
    image: ProgramImage
    counters: GpuCounters = field(default_factory=GpuCounters)

    def __post_init__(self) -> None:
        cfg = self.config
        self.gp = GeometryProcessor(self.image)
        self.vram = [0] * (cfg.vertex_slots * VREC_FIELDS)
        self.params = [0] * PARAM_COUNT
        n = cfg.depth * cfg.lanes
        self.color = bytearray(n)
        self.zbuf = [CLEAR_DEPTH] * n
        vs = [name for name in cfg.programs if name.startswith("vs_")][0]
        self.vs_entry = self.image.entries[vs]
        self.setup_entry = self.image.entries["setup"]
        self.ztest = True
        self.zwrite = True
        self._attrs = lane_attributes(cfg)
        self.store: dict[int, int] = {}  # external command memory (word address -> word)

    # --- command processor ------------------------------------------------
    def execute(self, words: list[int], _in_call: bool = False) -> None:
        """Run a command stream; intermediate ENDs are kick boundaries only.

        ``STORE`` copies words to the external command memory; ``CALL`` runs a
        stored range in place (a ``CALL`` inside a called range is ignored).
        """
        cfg = self.config
        vmask = cfg.vertex_slots - 1
        i = 0
        while i < len(words):
            word = words[i]
            op = (word >> 24) & 0xFF
            if op == CMD_CLEAR:
                self.clear(word & 0xFF)
            elif op == CMD_SETREG:
                reg = word & 0x7F
                self.gp.write_reg(reg, words[i + 1])
            elif op == CMD_SET_VS:
                self.vs_entry = word & 0x1FF
            elif op == CMD_SET_SETUP:
                self.setup_entry = word & 0x1FF
            elif op == CMD_STATE:
                self.ztest = bool(word & 1)
                self.zwrite = bool(word & 2)
            elif op in (CMD_STORE, CMD_CALL) and cfg.external_words:
                count = word & 0xFFFFFF
                addr = words[i + 1] & (cfg.external_words - 1)
                if op == CMD_STORE:
                    for k in range(count):
                        self.store[(addr + k) & (cfg.external_words - 1)] = words[i + 2 + k] & 0xFFFFFFFF
                elif not _in_call:
                    called = [self.store.get((addr + k) & (cfg.external_words - 1), 0) for k in range(count)]
                    self.execute(called, _in_call=True)
            elif op == CMD_VERTS:
                base = (word >> 16) & 0xFF
                count = word & 0xFFFF
                for k in range(count):
                    payload = words[i + 1 + 3 * k : i + 4 + 3 * k]
                    for h in range(6):
                        half = (payload[h // 2] >> (16 * (h & 1))) & 0xFFFF
                        self.gp.write_reg(REG_VIN + h, sext(half, 16) << 8)
                    slot = (base + k) & vmask

                    def out(port: int, value: int, slot: int = slot) -> None:
                        if port < VREC_FIELDS:
                            self.vram[slot * VREC_FIELDS + port] = s32(value)

                    self.gp.run(self.vs_entry, out)
                    self.counters.verts += 1
            elif op == CMD_TRIS:
                base = (word >> 16) & 0xFF
                count = word & 0xFFFF
                for k in range(count):
                    idx = words[i + 1 + k]
                    slots = [((base + ((idx >> (8 * v)) & 0xFF)) & 0xFF) & vmask for v in range(3)]
                    for v, slot in enumerate(slots):
                        for f in range(VREC_FIELDS):
                            self.gp.write_reg(REG_VREC + v * VREC_FIELDS + f, self.vram[slot * VREC_FIELDS + f])

                    def out(port: int, value: int) -> None:
                        if port < PARAM_COUNT:
                            self.params[port] = s32(value)

                    self.counters.tris_in += 1
                    if self.gp.run(self.setup_entry, out) == "cull":
                        self.counters.tris_culled += 1
                    else:
                        self.counters.tris_raster += 1
                        self.rasterize()
            # END / unknown opcodes only stop a kick; the stream continues.
            i += command_length(words, i)

    # --- raster -------------------------------------------------------------
    def clear(self, color: int) -> None:
        for k in range(len(self.color)):
            self.color[k] = color & 0xFF
            self.zbuf[k] = CLEAR_DEPTH

    def rasterize(self) -> None:
        cfg = self.config
        p = self.params
        nx, ny, n = cfg.lanes_x, cfg.lanes_y, cfg.lanes
        bw, bh = cfg.blocks_x, cfg.blocks_y
        feats = cfg.features
        # per-lane initial values and the broadcast steps, all modulo width
        init = []  # [lane][attr]
        steps = []  # (DXN, NDXN, DYN) per attr
        for k, width in self._attrs:
            mask = (1 << width) - 1
            org, dx, dy = p[k] & mask, p[7 + k] & mask, p[14 + k] & mask
            dxn = (dx << cfg.log2_nx) & mask
            steps.append((dxn, (-dxn) & mask, (dy << cfg.log2_ny) & mask, mask))
        for lane in range(n):
            i, j = lane % nx, lane // nx
            row = []
            for k, width in self._attrs:
                mask = (1 << width) - 1
                row.append((p[k] + i * p[7 + k] + j * p[14 + k]) & mask)
            init.append(row)
        flat_rgb = None
        if not feats.gouraud:
            flat_rgb = tuple(sat_color(p[k]) for k in (4, 5, 6))
        names = [k for k, _ in self._attrs]
        zi = names.index(3) if feats.depth_test else None
        ci = [names.index(k) for k in (4, 5, 6)] if feats.gouraud else None

        bx0, by0 = p[PARAM_BX0] & (bw - 1), p[PARAM_BY0] & (bh - 1)
        bx1, by1 = p[PARAM_BX1] & (bw - 1), p[PARAM_BY1] & (bh - 1)
        bx, by, forward = bx0, by0, True
        off = [0] * len(self._attrs)
        edge_sign = 1 << (EDGE_BITS - 1)
        while True:
            self.counters.raster_positions += 1
            addr = by * bw + bx
            for lane in range(n):
                vals = [(init[lane][a] + off[a]) & steps[a][3] for a in range(len(off))]
                if vals[0] & edge_sign or vals[1] & edge_sign or vals[2] & edge_sign:
                    continue
                i, j = lane % nx, lane // nx
                self.counters.pix_tested += 1
                slot = addr * n + lane
                z16 = depth16(vals[zi]) if zi is not None else 0
                if feats.depth_test and self.ztest and not z16 < self.zbuf[slot]:
                    continue
                self.counters.pix_written += 1
                rgb = flat_rgb if ci is None else tuple(sat_color(vals[c]) for c in ci)
                self.color[slot] = quantize(*rgb, BAYER4[j & 3][i & 3], feats.dither)
                if feats.depth_test and self.zwrite:
                    self.zbuf[slot] = z16
            row_end = bx == (bx1 if forward else bx0)
            if row_end and by == by1:
                break
            if row_end:
                off = [(o + s[2]) & s[3] for o, s in zip(off, steps)]
                by = (by + 1) & (bh - 1)
                forward = not forward
            else:
                off = [(o + (s[0] if forward else s[1])) & s[3] for o, s in zip(off, steps)]
                bx = (bx + (1 if forward else -1)) & (bw - 1)

    # --- views -----------------------------------------------------------------
    def framebuffer_rgb332(self) -> list[list[int]]:
        """Row-major ``[y][x]`` RGB332 image de-interleaved from lane order."""
        return deinterleave(self.config, self.color)


def deinterleave(config: GpuConfig, stream: bytes | bytearray | list[int]) -> list[list[int]]:
    """Convert readback order (``addr * lanes + lane``) into ``[y][x]``."""
    nx, ny, n, bw = config.lanes_x, config.lanes_y, config.lanes, config.blocks_x
    img = [[0] * config.width for _ in range(config.height)]
    for idx, value in enumerate(stream):
        addr, lane = divmod(idx, n)
        by, bx = divmod(addr, bw)
        img[by * ny + lane // nx][bx * nx + lane % nx] = value
    return img
