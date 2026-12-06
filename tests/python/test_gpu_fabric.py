"""WGPU's geometry cores sit on the WAU highway fabric, not on private wiring."""

import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "python"))

from waugen.compiler import compile_project  # noqa: E402
from waugen.config import load_config  # noqa: E402
from waugen.gpu import build_program_image, load_gpu_config  # noqa: E402
from waugen.gpu.config import GpuConfigError, load_gpu_config_obj  # noqa: E402
from waugen.gpu.emit import RTL_FILES, emit_gpu_verilog  # noqa: E402
from waugen.gpu.fabric import fabric_device  # noqa: E402
from waugen.scheduler import build_schedule  # noqa: E402
from waugen.verilog_emit import emit_verilog  # noqa: E402

GPU_CONFIG = ROOT / "src" / "python" / "configs" / "wgpu_de0_nano.json"
WAU_CONFIG = ROOT / "src" / "python" / "configs" / "wau_de0_nano_demo.json"
SHARED = ("wau_neighbor_forward.v", "wau_highway_contract.v", "wau_highway_router.v", "wau_highway_mesh.v")


class GpuFabricTests(unittest.TestCase):
    def test_fabric_modules_are_the_wau_modules(self) -> None:
        # Byte for byte what a WAU build (default `lines` topology) emits: one
        # set of renderers owns both, so the two designs cannot drift apart.
        cfg = load_gpu_config(GPU_CONFIG)
        wau = load_config(WAU_CONFIG)
        self.assertEqual(wau.device.highway.topology, "lines")
        project = compile_project(wau)
        with tempfile.TemporaryDirectory() as tmp:
            emit_verilog(project, build_schedule(project), Path(tmp) / "wau")
            emit_gpu_verilog(cfg, build_program_image(cfg), Path(tmp) / "gpu")
            for name in SHARED:
                with self.subTest(name=name):
                    self.assertEqual(
                        (Path(tmp) / "gpu" / name).read_bytes(),
                        (Path(tmp) / "wau" / name).read_bytes(),
                    )
                    self.assertIn(name, RTL_FILES)
            defs = (Path(tmp) / "gpu" / "wau_defs.vh").read_text(encoding="utf-8")
            top = (Path(tmp) / "gpu" / "wgpu_top.v").read_text(encoding="utf-8")
            front = (Path(tmp) / "gpu" / "wgpu_front.v").read_text(encoding="utf-8")
        self.assertIn("`define WAU_HIGHWAY_TOPOLOGY_LINES 1", defs)
        self.assertIn(f"`define WAU_GRID_X {cfg.line_size}", defs)
        self.assertIn(f"`define WAU_HIGHWAY_LINE_COUNT {cfg.fabric_lines}", defs)
        # two planes (control + data), one wgpu_core per geometry core
        self.assertEqual(top.count("wau_highway_mesh #("), 2)
        self.assertEqual(top.count("wgpu_core #("), cfg.geometry_cores)
        # the coordinator reaches cores only through its line hubs
        self.assertNotIn("gp_start", front)
        self.assertNotIn("gp_out_valid", front)
        self.assertIn("hub_ctl_valid", front)
        self.assertIn("hub_res_payload", front)

    def test_fabric_device_shape(self) -> None:
        cfg = load_gpu_config(GPU_CONFIG)
        dev = fabric_device(cfg)
        self.assertEqual((dev.grid_x, dev.grid_y, dev.grid_z), (cfg.line_size, cfg.fabric_lines, 1))
        self.assertEqual(dev.grid_x * dev.grid_y, cfg.geometry_cores)
        self.assertTrue(dev.highway.is_lines)
        self.assertFalse(dev.highway.contract_bus)
        one_line = fabric_device(replace(cfg, line_size=cfg.geometry_cores))
        self.assertEqual((one_line.grid_x, one_line.grid_y), (cfg.geometry_cores, 1))

    def test_line_size_must_divide_cores(self) -> None:
        base = {"framebuffer": {"width": 128, "height": 128}, "lanes": {"x": 8, "y": 4}}
        for bad in (0, 3):
            with self.subTest(line_size=bad), self.assertRaises(GpuConfigError):
                load_gpu_config_obj({**base, "geometry": {"cores": 4, "line_size": bad}})
        ok = load_gpu_config_obj({**base, "geometry": {"cores": 4, "line_size": 2}})
        self.assertEqual((ok.line_size, ok.fabric_lines), (2, 2))
        default = load_gpu_config_obj({**base, "geometry": {"cores": 4}})
        self.assertEqual((default.line_size, default.fabric_lines), (1, 4))


if __name__ == "__main__":
    unittest.main()
