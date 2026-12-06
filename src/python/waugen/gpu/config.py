# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""WGPU configuration: schema parsing and validation only."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path

from .shaders import BUILTIN_PROGRAMS


class GpuConfigError(ValueError):
    """Raised for invalid WGPU configuration."""


def _log2(value: int, what: str) -> int:
    if value < 1 or value & (value - 1):
        raise GpuConfigError(f"{what} must be a power of two, got {value}")
    return value.bit_length() - 1


@dataclass(frozen=True)
class GpuFeatures:
    depth_test: bool = True
    gouraud: bool = True
    dither: bool = True


@dataclass(frozen=True)
class GpuConfig:
    project: str
    width: int
    height: int
    lanes_x: int
    lanes_y: int
    features: GpuFeatures
    cmd_words: int
    vertex_slots: int
    programs: tuple[str, ...]
    geometry_cores: int = 1
    # Geometry cores per WAU highway line (the fabric's grid.x); the cores sit
    # on geometry_cores // line_size independent `lines` highways.
    line_size: int = 1
    external_words: int = 0  # 0 = no external command memory (no STORE/CALL)
    div_bits: int = 4
    logic_budget: int = 20000
    m9k_budget: int = 66
    device_preset: str = "intel_de0_nano"
    extra: dict = field(default_factory=dict, compare=False)

    # --- derived geometry -------------------------------------------------
    @property
    def lanes(self) -> int:
        return self.lanes_x * self.lanes_y

    @property
    def log2_nx(self) -> int:
        return self.lanes_x.bit_length() - 1

    @property
    def log2_ny(self) -> int:
        return self.lanes_y.bit_length() - 1

    @property
    def blocks_x(self) -> int:
        return self.width // self.lanes_x

    @property
    def blocks_y(self) -> int:
        return self.height // self.lanes_y

    @property
    def depth(self) -> int:
        """Words per lane memory (one word per block)."""
        return self.blocks_x * self.blocks_y

    @property
    def block_addr_bits(self) -> int:
        return (self.depth - 1).bit_length()

    @property
    def bx_bits(self) -> int:
        return max(1, (self.blocks_x - 1).bit_length())

    @property
    def by_bits(self) -> int:
        return max(1, (self.blocks_y - 1).bit_length())

    @property
    def lane_bits(self) -> int:
        return (self.lanes - 1).bit_length()

    @property
    def cmd_addr_bits(self) -> int:
        return (self.cmd_words - 1).bit_length()

    @property
    def vslot_bits(self) -> int:
        return (self.vertex_slots - 1).bit_length()

    @property
    def fabric_lines(self) -> int:
        """Independent WAU highway lines (the fabric's grid.y)."""
        return self.geometry_cores // self.line_size

    def symbols(self) -> dict[str, int]:
        return {
            "LOG2NX": self.log2_nx,
            "LOG2NY": self.log2_ny,
            "WIDTH": self.width,
            "HEIGHT": self.height,
        }


def load_gpu_config_obj(payload: dict) -> GpuConfig:
    try:
        fb = payload["framebuffer"]
        lanes = payload["lanes"]
    except KeyError as exc:
        raise GpuConfigError(f"missing required section {exc}") from exc
    width = int(fb.get("width", 128))
    height = int(fb.get("height", 128))
    nx = int(lanes.get("x", 8))
    ny = int(lanes.get("y", 4))
    _log2(nx, "lanes.x")
    _log2(ny, "lanes.y")
    _log2(width, "framebuffer.width")
    _log2(height, "framebuffer.height")
    if nx * ny < 2:
        raise GpuConfigError("at least two pixel lanes are required")
    if width % nx or height % ny:
        raise GpuConfigError("framebuffer must be a whole number of lane blocks")
    if not 16 <= width <= 512 or not 16 <= height <= 512:
        raise GpuConfigError("framebuffer sides must be in [16, 512]")
    feats = payload.get("features", {})
    features = GpuFeatures(
        depth_test=bool(feats.get("depth_test", True)),
        gouraud=bool(feats.get("gouraud", True)),
        dither=bool(feats.get("dither", True)),
    )
    if features.dither and (nx % 4 != 0 or ny % 4 != 0):
        raise GpuConfigError(
            "ordered dithering needs lanes.x and lanes.y to be multiples of 4 "
            "(each lane's 4x4 Bayer threshold is folded into a per-lane constant)"
        )
    mem = payload.get("memory", {})
    cmd_words = int(mem.get("cmd_words", 1024))
    vslots = int(mem.get("vertex_slots", 128))
    ext_words = int(mem.get("external_words", 0))
    if ext_words:
        _log2(ext_words, "memory.external_words")
        if not 1024 <= ext_words <= 1 << 23:
            raise GpuConfigError("memory.external_words must be 0 or a power of two in [1024, 2**23]")
    _log2(cmd_words, "memory.cmd_words")
    _log2(vslots, "memory.vertex_slots")
    if not 64 <= cmd_words <= 16384:
        raise GpuConfigError("memory.cmd_words must be in [64, 16384]")
    if not 8 <= vslots <= 256:
        raise GpuConfigError("memory.vertex_slots must be in [8, 256]")
    programs = tuple(payload.get("programs", ["vs_lit", "setup"]))
    for name in programs:
        if name not in BUILTIN_PROGRAMS:
            raise GpuConfigError(f"unknown program {name!r}; built-ins: {BUILTIN_PROGRAMS}")
    if "setup" not in programs:
        raise GpuConfigError("programs must include 'setup'")
    if not any(p.startswith("vs_") for p in programs):
        raise GpuConfigError("programs must include at least one vertex shader (vs_*)")
    geometry = payload.get("geometry", {})
    gcores = int(geometry.get("cores", 1))
    if not 1 <= gcores <= 8:
        raise GpuConfigError("geometry.cores must be in [1, 8]")
    line_size = int(geometry.get("line_size", 1))
    if line_size < 1 or gcores % line_size:
        raise GpuConfigError("geometry.line_size must be >= 1 and divide geometry.cores")
    div_bits = int(geometry.get("div_bits_per_clock", 4))
    if div_bits not in (1, 2, 3, 4, 6):
        raise GpuConfigError("geometry.div_bits_per_clock must divide 48 and be <= 6 (1, 2, 3, 4 or 6)")
    if vslots < 32:
        raise GpuConfigError("memory.vertex_slots must be >= 32 (one VERTS command carries up to 32 vertices)")
    device = payload.get("device", {})
    return GpuConfig(
        project=str(payload.get("project", "wgpu")),
        width=width,
        height=height,
        lanes_x=nx,
        lanes_y=ny,
        features=features,
        cmd_words=cmd_words,
        vertex_slots=vslots,
        external_words=ext_words,
        programs=programs,
        geometry_cores=gcores,
        line_size=line_size,
        div_bits=div_bits,
        logic_budget=int(device.get("logic_budget", 20000)),
        m9k_budget=int(device.get("m9k_budget", 66)),
        device_preset=str(device.get("preset", "intel_de0_nano")),
    )


def load_gpu_config(path: str | Path) -> GpuConfig:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return load_gpu_config_obj(payload)
