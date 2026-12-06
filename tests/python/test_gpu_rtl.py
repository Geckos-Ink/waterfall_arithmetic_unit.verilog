"""Generated WGPU RTL vs the bit-exact model, in Icarus Verilog."""

import sys
from dataclasses import replace
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "python"))

from waugen.gpu import build_program_image, load_gpu_config  # noqa: E402
from waugen.gpu.scene import build_resident_scene, build_scene_commands, demo_scene  # noqa: E402
from waugen.gpu.sim import iverilog_available, simulate  # noqa: E402

CONFIGS = {
    "4core": ROOT / "src" / "python" / "configs" / "wgpu_de0_nano.json",
    "1core": ROOT / "src" / "python" / "configs" / "wgpu_de0_nano_1core.json",
}


@unittest.skipUnless(iverilog_available(), "iverilog/vvp not installed")
class GpuRtlParityTests(unittest.TestCase):
    def _check(self, config_key: str, scene: str, *, through_jtag: bool = False) -> None:
        self._check_config(load_gpu_config(CONFIGS[config_key]), config_key, scene, through_jtag=through_jtag)

    def _check_config(self, cfg, config_key: str, scene: str, *, through_jtag: bool = False) -> None:
        image = build_program_image(cfg)
        words = build_scene_commands(cfg, image, demo_scene(scene))
        with tempfile.TemporaryDirectory() as tmp:
            result = simulate(cfg, image, words, tmp, through_jtag=through_jtag)
        self.assertEqual(result.mismatches, 0, f"{config_key}/{scene}: framebuffer differs from model")
        for name, value in result.model.counters.as_dict().items():
            if name in result.counters:
                self.assertEqual(result.counters[name], value, f"{config_key}/{scene}: counter {name}")

    def test_cube_four_geometry_cores(self) -> None:
        self._check("4core", "cube")

    def test_cube_single_geometry_core(self) -> None:
        self._check("1core", "cube")

    def test_fabric_layout_does_not_change_pixels(self) -> None:
        # The same four cores as one WAU highway line of 4 and as 4 lines of 1:
        # routing and hub arbitration change timing only.
        base = load_gpu_config(CONFIGS["4core"])
        for line_size in (1, 4):
            with self.subTest(line_size=line_size):
                self._check_config(replace(base, line_size=line_size), f"line_size={line_size}", "cube")

    def test_triangle_through_board_bridge(self) -> None:
        # Bridge + vJTAG scan model: kick, streamed commands, status and
        # readback all go over the same virtual-JTAG protocol the host uses.
        self._check("4core", "triangle", through_jtag=True)

    def test_resident_geometry_through_sdram(self) -> None:
        # Meshes STOREd once into the SDRAM (board controller + protocol-checked
        # SDRAM model), then two frames that only CALL them.
        cfg = load_gpu_config(CONFIGS["4core"])
        self.assertTrue(cfg.external_words)
        image = build_program_image(cfg)
        first = build_resident_scene(cfg, image, demo_scene("showcase", 0, 4))
        later = build_resident_scene(cfg, image, demo_scene("showcase", 1, 4))
        with tempfile.TemporaryDirectory() as tmp:
            result = simulate(cfg, image, first.upload + first.frame + later.frame, tmp)
        self.assertEqual(result.mismatches, 0)
        for name, value in result.model.counters.as_dict().items():
            self.assertEqual(result.counters[name], value, name)

    def test_command_ring_backpressure(self) -> None:
        # A 64-word ring, a link 50x faster than the GPU and full-ring chunks:
        # the host must wait on the consumed count, and nothing may overflow.
        cfg = replace(load_gpu_config(CONFIGS["4core"]), cmd_words=64)
        image = build_program_image(cfg)
        words = build_scene_commands(cfg, image, demo_scene("cube"))
        self.assertGreater(len(words), 2 * cfg.cmd_words)
        with tempfile.TemporaryDirectory() as tmp:
            result = simulate(
                cfg, image, words, tmp, through_jtag=True, plusargs=("+tck_half=1", f"+scan_words={cfg.cmd_words}")
            )
        self.assertEqual(result.mismatches, 0)
        self.assertGreater(result.counters["status_scans"], 0, "flow control never engaged")


if __name__ == "__main__":
    unittest.main()
