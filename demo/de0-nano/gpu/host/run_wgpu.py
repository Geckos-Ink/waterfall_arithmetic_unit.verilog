# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""Render scenes on the live DE0-Nano WGPU and capture framebuffer screenshots.

Flow per frame: build the command stream on the host -> kick once over MMIO
-> stream the whole frame into the GPU's command ring over vJTAG while it runs
(each data scan also returns the ring's {written, consumed} counts, which is
the flow control) -> wait for done (a watchdog expiry is a hard fault; a ring
overflow is a hard fault) -> stream the framebuffer back ->
de-interleave to PNG -> compare byte-for-byte with the bit-exact reference
model (``waugen.gpu.model``).

Requires the vJTAG TCL server (``scripts/server.ps1``) and a programmed board.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(REPO / "src" / "python"))
sys.path.insert(0, str(REPO / "demo" / "de0-nano" / "basic-example" / "host"))

from waugen.gpu import build_program_image, load_gpu_config  # noqa: E402
from waugen.gpu.image import diff_image, write_png, write_rgb332_png  # noqa: E402
from waugen.gpu.model import GpuModel, deinterleave  # noqa: E402
from waugen.gpu.scene import DEMO_SCENES, build_resident_scene, build_scene_commands, resolve_scene  # noqa: E402
from waujtag.client import TCLClient  # noqa: E402

IR_CMD_STAT, IR_CMD_DATA, IR_FB_ADDR, IR_FB_DATA = 5, 6, 7, 8
REG_CTRL, REG_STATUS, REG_RDCOUNT, REG_ID, REG_LANES, REG_SIZE, REG_FEATURE = 0, 1, 2, 3, 4, 5, 6
REG_STARVED = 0x15
COUNTER_REGS = {
    "cycles": 0x08,
    "gp_busy_cycles": 0x09,
    "raster_busy_cycles": 0x0A,
    "verts": 0x0B,
    "tris_in": 0x0C,
    "tris_culled": 0x0D,
    "tris_raster": 0x0E,
    "pix_tested": 0x0F,
    "pix_written": 0x10,
    "raster_positions": 0x11,
}
WGPU_ID = 0x57475055


class BoardError(RuntimeError):
    pass


class WgpuBoard:
    def __init__(self, client: TCLClient, words_per_scan: int, bytes_per_scan: int, flow: str = "exchange") -> None:
        self.c = client
        self.words_per_scan = words_per_scan
        self.bytes_per_scan = bytes_per_scan
        self.flow = flow

    def check_identity(self, cfg) -> dict:
        ident = self.c.read32(REG_ID)
        if ident != WGPU_ID:
            raise BoardError(f"MMIO ID 0x{ident:08X} != WGPU (is the WGPU image programmed?)")
        lanes = self.c.read32(REG_LANES)
        size = self.c.read32(REG_SIZE)
        got = {"lanes_x": lanes & 0xFFFF, "lanes_y": lanes >> 16, "width": size & 0xFFFF, "height": size >> 16}
        want = {"lanes_x": cfg.lanes_x, "lanes_y": cfg.lanes_y, "width": cfg.width, "height": cfg.height}
        if got != want:
            raise BoardError(f"board image {got} does not match config {want}")
        return {**got, "features": self.c.read32(REG_FEATURE)}

    def ring_status(self) -> tuple[int, int]:
        value = self.c.shift_read(IR_CMD_STAT, 32)
        return value >> 16, value & 0xFFFF

    def stream_frame(self, words: list[int], ring_words: int, watchdog_s: float) -> dict:
        """Kick once, stream ``words`` (one frame, ending in END), wait for done."""
        self.c.write32(REG_CTRL, 1)
        written, consumed = self.ring_status()
        chunk_words = min(self.words_per_scan, ring_words // 2)
        status_scans = 1
        deadline = time.monotonic() + watchdog_s
        for start in range(0, len(words), chunk_words):
            chunk = words[start : start + chunk_words]
            while ((written + len(chunk) - consumed) & 0xFFFF) > ring_words:
                _, consumed = self.ring_status()
                status_scans += 1
                if time.monotonic() > deadline:
                    raise BoardError(f"watchdog: command ring not draining after {watchdog_s}s")
            value = 0
            for i, w in enumerate(chunk):
                value |= (w & 0xFFFFFFFF) << (32 * i)
            if self.flow == "exchange":
                # every data scan returns the {written, consumed} snapshot
                captured = self.c.shift_exchange(IR_CMD_DATA, 32 * len(chunk), value)
                if (captured >> 16) & 0xFFFF != written:
                    raise BoardError(f"bridge word count {(captured >> 16) & 0xFFFF} != host count {written}")
                consumed = captured & 0xFFFF
            else:
                # write-only data scan (no TDO read-back); the consumed count is
                # refreshed by a 32-bit status scan only when space is uncertain
                self.c.shift_write(IR_CMD_DATA, 32 * len(chunk), value)
            written = (written + len(chunk)) & 0xFFFF
        while True:
            status = self.c.read32(REG_STATUS)
            if status & 4:
                raise BoardError("command ring overflow (STATUS bit 2)")
            if status & 2 and not status & 1:
                break
            if time.monotonic() > deadline:
                raise BoardError(f"watchdog: GPU still busy after {watchdog_s}s (STATUS=0x{status:X})")
        return {
            "status_scans": status_scans,
            "data_scans": -(-len(words) // chunk_words),
            "cycles": self.c.read32(COUNTER_REGS["cycles"]),
            "starved_cycles": self.c.read32(REG_STARVED),
        }

    def counters(self) -> dict[str, int]:
        return {name: self.c.read32(addr) for name, addr in COUNTER_REGS.items()}

    def clear_counters(self) -> None:
        self.c.write32(REG_CTRL, 2)

    def readback(self, nbytes: int) -> bytes:
        self.c.shift_write(IR_FB_ADDR, 16, 0)
        out = bytearray()
        while len(out) < nbytes:
            n = min(self.bytes_per_scan, nbytes - len(out))
            value = self.c.shift_read(IR_FB_DATA, 8 * n)
            out += value.to_bytes(n, "little")
        return bytes(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", type=Path, default=REPO / "src/python/configs/wgpu_de0_nano.json")
    ap.add_argument(
        "--scene",
        action="append",
        help=f"repeatable; a demo scene {DEMO_SCENES} or a scenario.json / scenario directory; default: all demo scenes",
    )
    ap.add_argument("--frames", type=int, default=1, help="animation frames per scene")
    ap.add_argument("--out-dir", type=Path, default=REPO / ".build/wgpu_board")
    ap.add_argument("--report", type=Path, help="JSON report path")
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=2540)
    ap.add_argument("--words-per-scan", type=int, default=256, help="command words per data scan (<= ring/2)")
    ap.add_argument("--bytes-per-scan", type=int, default=16384, help="framebuffer bytes per readback scan")
    ap.add_argument(
        "--resident",
        action="store_true",
        help="store each scene's meshes once in the board SDRAM (STORE) and send only per-frame state + CALLs",
    )
    ap.add_argument(
        "--flow",
        choices=("poll", "exchange"),
        default="exchange",
        help="ring flow control: write-only data scans + status reads when needed (poll), "
        "or a captured snapshot on every data scan (exchange)",
    )
    ap.add_argument("--watchdog", type=float, default=10.0, help="seconds per kick before declaring a fault")
    ap.add_argument("--upscale", type=int, default=4)
    ap.add_argument("--gif", action="store_true", help="also assemble board frames into <scene>.gif (needs Pillow)")
    args = ap.parse_args()

    cfg = load_gpu_config(args.config)
    image = build_program_image(cfg)
    scenes = [resolve_scene(spec) for spec in (args.scene or list(DEMO_SCENES))]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    failures = 0
    with TCLClient(args.host, args.port, timeout=60.0) as client:
        board = WgpuBoard(client, args.words_per_scan, args.bytes_per_scan, args.flow)
        ident = board.check_identity(cfg)
        print(f"WGPU board: {ident}")
        for name, make_scene in scenes:
            upload_words: list[int] = []
            upload_s = 0.0
            if args.resident:
                upload_words = build_resident_scene(cfg, image, make_scene(0, args.frames)).upload
                tu = time.perf_counter()
                board.stream_frame(upload_words, cfg.cmd_words, args.watchdog)
                upload_s = time.perf_counter() - tu
                print(f"stored {name}: {len(upload_words)} words in external memory ({upload_s:.2f}s, once)")
            for frame in range(args.frames):
                if args.resident:
                    words = build_resident_scene(cfg, image, make_scene(frame, args.frames)).frame
                else:
                    words = build_scene_commands(cfg, image, make_scene(frame, args.frames))
                model = GpuModel(cfg, image)
                model.execute(upload_words)
                model.execute(words)
                board.clear_counters()
                t0 = time.perf_counter()
                stream = board.stream_frame(words, cfg.cmd_words, args.watchdog)
                render_s = time.perf_counter() - t0
                tr = time.perf_counter()
                fb = board.readback(cfg.width * cfg.height)
                readback_s = time.perf_counter() - tr
                total_s = time.perf_counter() - t0
                counters = board.counters()
                mismatches = sum(1 for a, b in zip(fb, model.color) if a != b)
                model_counters = model.counters.as_dict()
                counters_ok = all(counters[k] == v for k, v in model_counters.items())
                stem = f"{name}" if args.frames == 1 else f"{name}_{frame:02d}"
                board_img = deinterleave(cfg, fb)
                write_rgb332_png(args.out_dir / f"board_{stem}.png", board_img, args.upscale)
                write_rgb332_png(args.out_dir / f"ref_{stem}.png", model.framebuffer_rgb332(), args.upscale)
                if mismatches:
                    write_png(args.out_dir / f"diff_{stem}.png", diff_image(board_img, model.framebuffer_rgb332()), args.upscale)
                ok = mismatches == 0 and counters_ok
                failures += 0 if ok else 1
                row = {
                    "scene": name,
                    "frame": frame,
                    "words": len(words),
                    "resident": args.resident,
                    "upload_words": len(upload_words),
                    "upload_s": round(upload_s, 3),
                    "kicks": 1,
                    "data_scans": stream["data_scans"],
                    "status_scans": stream["status_scans"],
                    "frame_cycles": stream["cycles"],
                    "starved_cycles": stream["starved_cycles"],
                    "gpu_cycles": stream["cycles"] - stream["starved_cycles"],
                    "mismatched_bytes": mismatches,
                    "counters_match_model": counters_ok,
                    "counters": counters,
                    "render_s": round(render_s, 3),
                    "readback_s": round(readback_s, 3),
                    "total_s": round(total_s, 3),
                    "pass": ok,
                }
                results.append(row)
                print(
                    f"{'PASS' if ok else 'FAIL'} {stem}: 1 kick, {stream['data_scans']} data + "
                    f"{stream['status_scans']} status scans, GPU {row['gpu_cycles']} cycles "
                    f"(+{stream['starved_cycles']} waiting for JTAG), "
                    f"mismatched={mismatches}, counters_match={counters_ok}, stream+render={render_s:.2f}s, "
                    f"readback={readback_s:.2f}s, tris={counters['tris_raster']}/{counters['tris_in']}, "
                    f"pixels={counters['pix_written']}"
                )
    if args.gif and args.frames > 1:
        try:
            from PIL import Image
        except ImportError:
            print("Pillow not installed; skipping GIF")
        else:
            for name, _ in scenes:
                frames = [Image.open(args.out_dir / f"board_{name}_{f:02d}.png").convert("P") for f in range(args.frames)]
                gif = args.out_dir / f"board_{name}.gif"
                frames[0].save(gif, save_all=True, append_images=frames[1:], duration=120, loop=0)
                print(f"wrote {gif}")
    report = {
        "schema": "wgpu_board_run_v2",
        "flow_control": args.flow,
        "resident": args.resident,
        "board": ident,
        "config": args.config.as_posix() if not args.config.is_absolute() else args.config.relative_to(REPO).as_posix(),
        "results": results,
        "frames_passed": len(results) - failures,
        "frames_total": len(results),
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"{len(results) - failures}/{len(results)} frames bit-exact")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
