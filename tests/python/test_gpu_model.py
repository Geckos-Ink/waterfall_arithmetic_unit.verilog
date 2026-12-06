import hashlib
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "python"))

from waugen.gpu import build_program_image, load_gpu_config, load_gpu_config_obj  # noqa: E402
from waugen.gpu.config import GpuConfigError  # noqa: E402
from waugen.gpu.emit import emit_gpu_verilog  # noqa: E402
from waugen.gpu.image import write_rgb332_png  # noqa: E402
from waugen.gpu.model import GpuModel, deinterleave, quantize  # noqa: E402
from waugen.gpu.resources import estimate, fit_lanes  # noqa: E402
from waugen.gpu.scene import build_scene_commands, demo_scene, split_into_kicks  # noqa: E402

CONFIG = ROOT / "src" / "python" / "configs" / "wgpu_de0_nano.json"
CONFIG_1CORE = ROOT / "src" / "python" / "configs" / "wgpu_de0_nano_1core.json"


def _render(cfg, image, scene: str) -> GpuModel:
    model = GpuModel(cfg, image)
    model.execute(build_scene_commands(cfg, image, demo_scene(scene)))
    return model


class ConfigTests(unittest.TestCase):
    def test_board_config_loads(self) -> None:
        cfg = load_gpu_config(CONFIG)
        self.assertEqual((cfg.lanes, cfg.geometry_cores, cfg.depth), (32, 4, 512))

    def test_rejects_invalid_shapes(self) -> None:
        base = json.loads(CONFIG.read_text(encoding="utf-8"))
        for patch in (
            {"lanes": {"x": 6, "y": 4}},
            {"lanes": {"x": 2, "y": 4}},  # dither needs multiples of 4
            {"geometry": {"cores": 0}},
            {"programs": ["vs_lit"]},
            {"memory": {"cmd_words": 500, "vertex_slots": 64}},
        ):
            with self.subTest(patch=patch), self.assertRaises(GpuConfigError):
                load_gpu_config_obj({**base, **patch})


class ModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_gpu_config(CONFIG)
        cls.image = build_program_image(cls.cfg)

    def test_triangle_front_face_rasterizes(self) -> None:
        model = _render(self.cfg, self.image, "triangle")
        self.assertEqual(model.counters.tris_raster, 1)
        self.assertGreater(model.counters.pix_written, 3000)

    def test_closed_meshes_cull_back_faces(self) -> None:
        model = _render(self.cfg, self.image, "cube")
        self.assertEqual(model.counters.tris_in, 12)
        self.assertEqual(model.counters.tris_culled, 6)

    def test_depth_test_rejects_hidden_samples(self) -> None:
        model = _render(self.cfg, self.image, "showcase")
        self.assertLess(model.counters.pix_written, model.counters.pix_tested)

    def test_kick_splitting_is_transparent(self) -> None:
        words = build_scene_commands(self.cfg, self.image, demo_scene("torus"))
        kicks = split_into_kicks(words, self.cfg.cmd_words)
        self.assertGreater(len(kicks), 1)
        self.assertTrue(all(len(k) <= self.cfg.cmd_words for k in kicks))
        joined = GpuModel(self.cfg, self.image)
        for kick in kicks:
            joined.execute(kick)
        whole = _render(self.cfg, self.image, "torus")
        self.assertEqual(bytes(joined.color), bytes(whole.color))

    def test_geometry_core_count_does_not_change_pixels(self) -> None:
        one = load_gpu_config(CONFIG_1CORE)
        a = _render(self.cfg, self.image, "showcase")
        b = _render(one, build_program_image(one), "showcase")
        self.assertEqual(bytes(a.color), bytes(b.color))

    def test_resident_scene_matches_immediate(self) -> None:
        from waugen.gpu.scene import build_resident_scene

        immediate = _render(self.cfg, self.image, "showcase")
        resident = build_resident_scene(self.cfg, self.image, demo_scene("showcase"))
        model = GpuModel(self.cfg, self.image)
        model.execute(resident.upload)
        model.execute(resident.frame)
        self.assertEqual(bytes(model.color), bytes(immediate.color))
        self.assertEqual(model.counters, immediate.counters)
        self.assertLess(len(resident.frame), len(resident.upload) // 4)
        # STOREs fit one kick each, so the side-band bench can replay them
        self.assertTrue(all(len(k) <= self.cfg.cmd_words for k in split_into_kicks(resident.upload, self.cfg.cmd_words)))

    def test_nested_call_is_ignored(self) -> None:
        from waugen.gpu.model import CMD_CALL, CMD_STORE

        model = GpuModel(self.cfg, self.image)
        inner = [(CMD_CALL << 24) | 1, 0]  # a CALL stored in memory
        model.execute([(CMD_STORE << 24) | 2, 100, *inner, (CMD_CALL << 24) | 2, 100])
        self.assertEqual(model.store[100] >> 24, CMD_CALL)

    def test_showcase_golden_hash(self) -> None:
        # Pins the reference image the board and RTL are compared against.
        model = _render(self.cfg, self.image, "showcase")
        digest = hashlib.sha256(bytes(model.color)).hexdigest()
        self.assertEqual(digest, (ROOT / "tests" / "python" / "data" / "wgpu_showcase.sha256").read_text().strip())

    def test_deinterleave_inverts_readback_order(self) -> None:
        cfg = self.cfg
        stream = bytes(range(256)) * (cfg.width * cfg.height // 256)
        img = deinterleave(cfg, stream)
        # lane 1 of block 0 is pixel (1, 0); lane nx is pixel (0, 1)
        self.assertEqual(img[0][1], stream[1])
        self.assertEqual(img[1][0], stream[cfg.lanes_x])
        self.assertEqual(img[0][cfg.lanes_x], stream[cfg.lanes])

    def test_quantize_dither_saturates(self) -> None:
        self.assertEqual(quantize(255, 255, 255, 15, True), 0xFF)
        self.assertEqual(quantize(0, 0, 0, 0, True), 0x00)

    def test_png_writer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = write_rgb332_png(Path(tmp) / "x.png", [[0xE0, 0x1C], [0x03, 0xFF]], 2)
            self.assertTrue(out.read_bytes().startswith(b"\x89PNG"))


class EmitAndResourceTests(unittest.TestCase):
    def test_pruning_follows_features(self) -> None:
        cfg = load_gpu_config(CONFIG)
        flat = replace(cfg, features=replace(cfg.features, gouraud=False, depth_test=False))
        with tempfile.TemporaryDirectory() as tmp:
            emit_gpu_verilog(cfg, build_program_image(cfg), Path(tmp) / "full")
            emit_gpu_verilog(flat, build_program_image(flat), Path(tmp) / "flat")
            full_lane = (Path(tmp) / "full" / "wgpu_lane.v").read_text(encoding="utf-8")
            flat_lane = (Path(tmp) / "flat" / "wgpu_lane.v").read_text(encoding="utf-8")
            gp = (Path(tmp) / "full" / "wgpu_gp.v").read_text(encoding="utf-8")
            top = (Path(tmp) / "full" / "wgpu_top.v").read_text(encoding="utf-8")
            defs = (Path(tmp) / "full" / "wgpu_defs.vh").read_text(encoding="utf-8")
        self.assertIn("acc_r", full_lane)
        self.assertIn("zmem", full_lane)
        self.assertNotIn("acc_r", flat_lane)
        self.assertNotIn("zmem", flat_lane)
        # the GP only implements opcodes the programs use (no ANDI/NOP here)
        self.assertNotIn("OP_ANDI", gp)
        self.assertIn("OP_DIV", gp)
        self.assertEqual(top.count("wgpu_core #("), cfg.geometry_cores)
        self.assertIn("`define WGPU_LANES 32", defs)

    def test_estimate_fits_board_budget(self) -> None:
        cfg = load_gpu_config(CONFIG)
        est = estimate(cfg, build_program_image(cfg))
        self.assertTrue(est["fits"])
        self.assertLessEqual(est["m9k"]["total"], 66)
        rows = fit_lanes(cfg, build_program_image(cfg))
        self.assertTrue(rows[0]["fits"])


if __name__ == "__main__":
    unittest.main()
