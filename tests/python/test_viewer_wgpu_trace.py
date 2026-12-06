# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""Tests for the pipelines viewer's WGPU mode (Qt-free parts).

WGPU mode traces the generated GPU -- geometry cores on the WAU ``lines``
highway fabric -- by adding a watcher module next to the repository's own
``tb_wgpu_render`` testbench. These tests pin the tracer text, the trace
parser and the framebuffer replay unconditionally, and, when iverilog is
present, that the traced pixel writes rebuild exactly the model's framebuffer
and that every job and every data packet is accounted for on the fabric.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
VIEWER_ROOT = REPO_ROOT / "tools" / "wau-pipelines-viewer"
sys.path.insert(0, str(VIEWER_ROOT))
sys.path.insert(0, str(REPO_ROOT / "src" / "python"))

from wau_viewer.gpu_trace import (  # noqa: E402
    FramebufferReplay,
    parse_gpu_trace,
    render_tracer,
    replayed_framebuffer,
    rgb332_to_rgb,
    run_gpu_trace,
)

WGPU_CONFIG = REPO_ROOT / "src" / "python" / "configs" / "wgpu_de0_nano.json"

_SYNTHETIC = """# wau-pipelines-viewer wgpu trace v1
META cores=4 lines=2 lanes=32
T 10 gp=0 eng=0 tok=0 rb=0 cmd=3
W 0
W 1
T 11 gp=5 eng=5 tok=2 rb=1 cmd=4
K 2 71
R 3 1 0
H 1 3 1
X
U
P 17 80000001 ff0000000000000000000000000000000000000000000000000000000000001c
"""


class TracerTextTests(unittest.TestCase):
    def test_one_tap_per_core_and_hub_with_absolute_bit_selects(self) -> None:
        text = render_tracer(core_count=4, line_count=2, lanes=32)
        for core in range(4):
            self.assertIn(f'"K {core} %0d\\n"', text)
            self.assertIn(f'"R {core} %0d %0d\\n"', text)
            self.assertIn(f"dut.ctl_valid[{core}]", text)
        for line in range(2):
            self.assertIn(f"dut.hub_res_valid[{line}]", text)
        # core 3's start bit and line 1's hub source field, as absolute indices
        self.assertIn("dut.ctl_payload[199]", text)
        self.assertIn("dut.hub_res_payload[91:84]", text)
        # iverilog rejects `bus[a +: w][h:l]` index chains
        self.assertNotIn("+:", text)
        # it only watches: never drives the testbench
        self.assertNotIn("force", text)
        self.assertNotRegex(text, r"(?m)^\s*tb_wgpu_render\.\S+\s*<?=")


class ParserTests(unittest.TestCase):
    def test_parses_state_and_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.log"
            path.write_text(_SYNTHETIC, encoding="utf-8")
            trace = parse_gpu_trace(path)
        self.assertEqual((trace.cores, trace.lines, trace.lanes, trace.line_size), (4, 2, 32, 2))
        first, second = trace.cycles
        self.assertEqual(first.reg_writes, [0, 1])
        self.assertEqual(second.gp_busy, 5)
        self.assertEqual(second.token, 2)
        self.assertTrue(second.raster_busy)
        self.assertEqual(second.starts, [(2, 71)])
        self.assertEqual(second.core_out, [(3, 1, 0)])
        self.assertEqual(second.hub_in, [(1, 3, 1)])
        self.assertEqual((second.retired, second.culled), (1, 1))
        addr, mask, data = second.pixels[0]
        self.assertEqual((addr, mask), (17, 0x80000001))
        self.assertEqual(data & 0xFF, 0x1C)
        self.assertEqual(data >> (8 * 31), 0xFF)


class ReplayTests(unittest.TestCase):
    def test_replay_matches_the_model_deinterleave(self) -> None:
        from waugen.gpu.config import load_gpu_config
        from waugen.gpu.model import deinterleave

        cfg = load_gpu_config(WGPU_CONFIG)
        replay = FramebufferReplay(cfg.width, cfg.height, cfg.lanes_x, cfg.lanes_y)
        stream = [0] * (cfg.width * cfg.height)
        writes = []
        for addr in (0, 5, cfg.blocks_x + 3, (cfg.width * cfg.height) // cfg.lanes - 1):
            data = 0
            for lane in range(cfg.lanes):
                value = (addr * 7 + lane * 13) & 0xFF
                data |= value << (8 * lane)
                stream[addr * cfg.lanes + lane] = value
            writes.append((addr, (1 << cfg.lanes) - 1, data))
        replay.apply(writes)
        self.assertEqual(replay.pixels, deinterleave(cfg, stream))

    def test_lane_mask_leaves_other_pixels(self) -> None:
        replay = FramebufferReplay(16, 8, 4, 2)
        replay.apply([(0, 0b1, 0xAAAA)])
        self.assertEqual(replay.pixels[0][0], 0xAA)
        self.assertEqual(replay.pixels[0][1], 0)

    def test_rgb332_expansion(self) -> None:
        self.assertEqual(rgb332_to_rgb(0xFF), (255, 255, 255))
        self.assertEqual(rgb332_to_rgb(0xE0), (255, 0, 0))
        self.assertEqual(rgb332_to_rgb(0x03), (0, 0, 255))


@unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "iverilog not installed")
class RtlTraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.gpu = run_gpu_trace(WGPU_CONFIG, "cube", Path(cls._tmp.name))

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_traced_pixels_rebuild_the_model_framebuffer(self) -> None:
        self.assertEqual(replayed_framebuffer(self.gpu), self.gpu.model_rgb332)

    def test_every_job_ends_with_one_done_packet_at_its_lines_hub(self) -> None:
        trace = self.gpu.trace
        starts = [0] * trace.cores
        dones = [0] * trace.cores
        for cyc in trace.cycles:
            for core, _entry in cyc.starts:
                starts[core] += 1
            for line, src, done in cyc.hub_in:
                self.assertEqual(src // trace.line_size, line, "a packet left by another line's hub")
                dones[src] += done
        self.assertEqual(starts, dones)
        self.assertTrue(all(starts), "every geometry core should get work on the cube")

    def test_data_plane_is_lossless_and_triangles_all_retire(self) -> None:
        cycles = self.gpu.trace.cycles
        self.assertEqual(sum(len(c.core_out) for c in cycles), sum(len(c.hub_in) for c in cycles))
        # the cube submits 12 triangles; every one retires (6 rasterized, 6 culled)
        self.assertEqual(sum(c.retired for c in cycles), 12)
        self.assertEqual(sum(c.culled for c in cycles), 6)

    def test_jobs_use_the_programs_entry_points(self) -> None:
        names = {self.gpu.entry_names[e] for c in self.gpu.trace.cycles for _, e in c.starts}
        self.assertEqual(names, {"vs_lit", "setup"})


if __name__ == "__main__":
    unittest.main()
