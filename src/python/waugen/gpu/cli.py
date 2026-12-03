# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""``waugen gpu-*`` subcommands (registered by :mod:`waugen.cli`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import build_program_image, load_gpu_config
from .emit import emit_gpu_verilog
from .image import diff_image, write_png, write_rgb332_png
from .model import GpuModel, deinterleave
from .resources import estimate, fit_lanes
from .scene import DEMO_SCENES, build_scene_commands, resolve_scene, split_into_kicks

GPU_COMMANDS = ("gpu-generate", "gpu-render", "gpu-sim", "gpu-fit")


def add_gpu_subcommands(sub) -> None:
    g = sub.add_parser("gpu-generate", help="emit WGPU (3D rasterizer) RTL from a GPU config")
    g.add_argument("--config", type=Path, required=True)
    g.add_argument("--out", type=Path, required=True)

    r = sub.add_parser("gpu-render", help="render a demo scene with the bit-exact WGPU reference model")
    r.add_argument("--config", type=Path, required=True)
    r.add_argument("--scene", default="showcase", help=f"demo scene {DEMO_SCENES} or a scenario.json / scenario directory")
    r.add_argument("--frame", type=int, default=0)
    r.add_argument("--frames", type=int, default=1)
    r.add_argument("--out", type=Path, required=True, help="PNG path")
    r.add_argument("--upscale", type=int, default=4)
    r.add_argument("--dump-commands", type=Path, help="write the kick list (text) used by tb_wgpu_render")

    s = sub.add_parser("gpu-sim", help="run a demo scene through the generated RTL in iverilog and compare")
    s.add_argument("--config", type=Path, required=True)
    s.add_argument("--scene", default="cube", help=f"demo scene {DEMO_SCENES} or a scenario.json / scenario directory")
    s.add_argument("--work", type=Path, default=Path(".build/wgpu_sim"))
    s.add_argument("--out", type=Path, help="PNG of the RTL framebuffer")

    f = sub.add_parser("gpu-fit", help="estimate LE/M9K for every lane grid and rank what fits")
    f.add_argument("--config", type=Path, required=True)
    f.add_argument("--json", action="store_true")
    f.add_argument("--top", type=int, default=12)


def run_gpu_command(args: argparse.Namespace) -> int:
    cfg = load_gpu_config(args.config)
    image = build_program_image(cfg)
    if args.command == "gpu-generate":
        written = emit_gpu_verilog(cfg, image, args.out)
        est = estimate(cfg, image)
        print(f"emitted {len(written)} files to {args.out.as_posix()}")
        print(
            f"geometry_cores={cfg.geometry_cores} lanes={cfg.lanes} ({cfg.lanes_x}x{cfg.lanes_y}) fb={cfg.width}x{cfg.height} "
            f"rom_words={len(image.instrs)} ops={','.join(image.usage()['ops'])}"
        )
        print(f"estimate: ~{est['logic_elements']['total']} LE, {est['m9k']['total']} M9K ({est['model']})")
        return 0
    if args.command == "gpu-render":
        words = build_scene_commands(cfg, image, resolve_scene(args.scene)[1](args.frame, args.frames))
        model = GpuModel(cfg, image)
        model.execute(words)
        write_rgb332_png(args.out, model.framebuffer_rgb332(), args.upscale)
        if args.dump_commands:
            kicks = split_into_kicks(words, cfg.cmd_words)
            lines = [str(len(kicks))]
            for kick in kicks:
                lines.append(str(len(kick)))
                lines += [f"{w:08x}" for w in kick]
            args.dump_commands.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(json.dumps({"scene": args.scene, "words": len(words), "counters": model.counters.as_dict()}))
        return 0
    if args.command == "gpu-sim":
        from .sim import simulate

        words = build_scene_commands(cfg, image, resolve_scene(args.scene)[1]())
        result = simulate(cfg, image, words, args.work)
        rtl_img = deinterleave(cfg, result.framebuffer)
        if args.out:
            write_rgb332_png(args.out, rtl_img, 4)
            if result.mismatches:
                write_png(args.out.with_suffix(".diff.png"), diff_image(rtl_img, result.model.framebuffer_rgb332()), 4)
        counters_ok = all(result.counters.get(k) == v for k, v in result.model.counters.as_dict().items())
        print(
            json.dumps(
                {
                    "scene": args.scene,
                    "mismatched_bytes": result.mismatches,
                    "counters_match": counters_ok,
                    "kick_cycles": result.kick_cycles,
                    "counters": result.counters,
                }
            )
        )
        return 0 if result.mismatches == 0 and counters_ok else 1
    if args.command == "gpu-fit":
        rows = fit_lanes(cfg, image)
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            print(f"{'gcores':>6} {'lanes':>6} {'grid':>6} {'~LE':>7} {'M9K':>5}  fits(<= {cfg.logic_budget} LE, {cfg.m9k_budget} M9K)")
            for row in rows[: args.top]:
                grid = f"{row['lanes_x']}x{row['lanes_y']}"
                print(
                    f"{row['geometry_cores']:>6} {row['lanes']:>6} {grid:>6} {row['le']:>7} {row['m9k']:>5}  "
                    f"{'yes' if row['fits'] else 'no'}"
                )
        return 0
    raise AssertionError(args.command)
