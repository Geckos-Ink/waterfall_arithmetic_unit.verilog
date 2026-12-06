# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""LE / M9K estimates for WGPU configurations and the lane-count fit search.

The logic model is versioned and was calibrated against Quartus fits of the
generated design (see ``benchmarks/de0_nano_wgpu_*``); it is an estimate, not
a synthesis result. M9K counts follow the Cyclone IV block geometry exactly.
"""

from __future__ import annotations

from dataclasses import replace
import math

from .config import GpuConfig
from .isa import ProgramImage
from .model import COLOR_BITS, DEPTH_BITS, EDGE_BITS

RESOURCE_MODEL_VERSION = "wgpu_resource_model_v4"

# (depth, width) shapes of one Cyclone IV M9K block.
_M9K_SHAPES = ((8192, 1), (4096, 2), (2048, 4), (1024, 9), (512, 18), (256, 36))


def m9k_blocks(depth: int, width: int) -> int:
    return min(math.ceil(depth / d) * math.ceil(width / w) for d, w in _M9K_SHAPES)


def lane_accumulator_bits(config: GpuConfig) -> int:
    bits = 3 * EDGE_BITS
    if config.features.depth_test:
        bits += DEPTH_BITS
    if config.features.gouraud:
        bits += 3 * COLOR_BITS
    return bits


def estimate(config: GpuConfig, image: ProgramImage) -> dict:
    usage = image.usage()
    acc = lane_accumulator_bits(config)
    feats = config.features
    lane = acc + 12  # accumulators + inside test / enables
    if feats.depth_test:
        lane += 16 + 17  # depth compare + S1 depth register
    lane += 8 + 1 + (30 if feats.gouraud else 0) + (18 if feats.dither else 6)
    lanes_le = lane * config.lanes
    central_raster = 3 * acc + 3 * acc + 4 * 8 + 6 * config.lanes + 120
    gp = 420
    ops = set(usage["ops"])
    if ops & {"MUL", "MAD"}:
        gp += 90 + 32 * len(usage["mul_shifts"])
    if "DIV" in ops:
        gp += 230 + 60 * (config.div_bits - 1)  # one extra subtract/mux stage per quotient bit
    gp += 150  # three-stage pipeline: forwarding muxes, stall/flush control
    gp += 32 * (len(usage["shri_amounts"]) + len(usage["shli_amounts"])) // 2
    gp += 40 * len(ops & {"ADD", "SUB", "MIN", "MAX", "ADDI", "ANDI"})
    cores = config.geometry_cores
    lines = config.fabric_lines
    front = 520 + 90 * cores + 48 * (lines - 1)  # coordinator: dispatch, hub round-robin, retirement copy
    # WAU highway fabric: the data plane muxes a packet per forwarding router
    # (the router counters are unused and pruned); the control plane has one
    # injector, so it reduces to decode and valid steering.
    fabric = 60 * (config.line_size - 1) * lines + 12 * cores
    top = 720  # MMIO + ten 32-bit event counters
    bridge = 420  # vJTAG bridge with streaming IRs + readback mux (board top)
    total = lanes_le + central_raster + gp * cores + front + fabric + top + bridge

    depth_words = config.depth
    m9k = {
        "color": (config.lanes // 2) * m9k_blocks(depth_words, 16),
        "depth": config.lanes * m9k_blocks(depth_words, 16) if feats.depth_test else 0,
        "cmd": m9k_blocks(config.cmd_words, 32),
        "vertex": m9k_blocks(config.vertex_slots * 8, 32),
        "program": cores * m9k_blocks(1 << max(8, (len(image.instrs) - 1).bit_length()), 32),
        "regfile": cores * 2 * m9k_blocks(128, 32),
        "setup_params": m9k_blocks(32 * cores, 32),  # parked set-up results, one slot per core
    }
    return {
        "model": RESOURCE_MODEL_VERSION,
        "logic_elements": {
            "lanes": lanes_le,
            "per_lane": lane,
            "raster_central": central_raster,
            "geometry_processor": gp,
            "geometry_cores": cores,
            "command_processor": front,
            "wau_fabric": fabric,
            "top_mmio": top,
            "bridge": bridge,
            "total": total,
        },
        "m9k": {**m9k, "total": sum(m9k.values())},
        "multipliers_18x18": (4 * cores) if ops & {"MUL", "MAD"} else 0,
        "fits": total <= config.logic_budget and sum(m9k.values()) <= config.m9k_budget,
    }


def fit_lanes(config: GpuConfig, image: ProgramImage) -> list[dict]:
    """Evaluate every power-of-two lane grid that tiles the framebuffer."""
    rows = []
    for lx in (1, 2, 4, 8, 16, 32):
        for ly in (1, 2, 4, 8, 16):
            if lx * ly < 2 or config.width % lx or config.height % ly:
                continue
            if config.features.dither and (lx % 4 or ly % 4):
                continue
            for cores in range(1, 9):
                cand = replace(
                    config, lanes_x=lx, lanes_y=ly, geometry_cores=cores, line_size=math.gcd(config.line_size, cores)
                )
                est = estimate(cand, image)
                rows.append(
                    {
                        "lanes_x": lx,
                        "lanes_y": ly,
                        "lanes": lx * ly,
                        "geometry_cores": cores,
                        "le": est["logic_elements"]["total"],
                        "m9k": est["m9k"]["total"],
                        "fits": est["fits"],
                    }
                )
    # Most cores first: lanes and geometry cores both count; geometry cores are
    # the throughput bottleneck of the current pipeline, so rank them first.
    rows.sort(key=lambda r: (not r["fits"], -r["geometry_cores"], -r["lanes"], r["le"]))
    return rows
