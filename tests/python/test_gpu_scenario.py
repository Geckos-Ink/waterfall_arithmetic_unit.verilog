"""Asset import (binary FBX + PNG texture) and the carrot-man scenario."""

import hashlib
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "python"))

from waugen.gpu import GpuModel, build_program_image, load_gpu_config  # noqa: E402
from waugen.gpu.fbx import FbxError, load_fbx_meshes, parse_fbx  # noqa: E402
from waugen.gpu.image import read_png, write_png  # noqa: E402
from waugen.gpu.scene import build_scene_commands, load_scenario, resolve_scene  # noqa: E402

SCENARIO = ROOT / "demo" / "de0-nano" / "gpu" / "scenarios" / "carrot-man"
CONFIG = ROOT / "src" / "python" / "configs" / "wgpu_de0_nano.json"


class FbxImportTests(unittest.TestCase):
    def test_carrot_man_mesh(self) -> None:
        meshes = load_fbx_meshes(SCENARIO / "assets" / "source" / "carrot_man.fbx")
        self.assertEqual(len(meshes), 1)
        mesh = meshes[0]
        self.assertEqual(len(mesh.positions), 328)
        self.assertEqual(len(mesh.polygons), 332)
        corners = sum(len(p) for p in mesh.polygons)
        self.assertEqual(len(mesh.corner_normals), corners)
        self.assertEqual(len(mesh.corner_uvs), corners)
        self.assertEqual(mesh.scaling[0], 100.0)

    def test_rejects_non_fbx_and_truncated_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "x.fbx"
            bad.write_bytes(b"; FBX 7.4.0 project file\n")
            with self.assertRaises(FbxError):
                parse_fbx(bad)
            # valid header, then a node whose end offset points past the file
            bad.write_bytes(b"Kaydara FBX Binary  \x00\x1a\x00" + struct.pack("<I", 7400) + struct.pack("<IIIB", 999, 0, 0, 1) + b"X")
            with self.assertRaises(FbxError):
                parse_fbx(bad)


class PngReadTests(unittest.TestCase):
    def test_round_trip_and_alpha(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = write_png(Path(tmp) / "a.png", [[(1, 2, 3), (250, 128, 0)], [(9, 9, 9), (0, 0, 255)]])
            self.assertEqual(read_png(path), [[(1, 2, 3, 255), (250, 128, 0, 255)], [(9, 9, 9, 255), (0, 0, 255, 255)]])
            # RGBA, filter type 4 (Paeth) on the second row
            raw = b"\x00" + bytes([10, 20, 30, 0, 40, 50, 60, 255]) + b"\x04" + bytes(8)
            ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0)

            def chunk(tag: bytes, body: bytes) -> bytes:
                return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

            rgba = Path(tmp) / "b.png"
            rgba.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
            rows = read_png(rgba)
            self.assertEqual(rows[0], [(10, 20, 30, 0), (40, 50, 60, 255)])
            self.assertEqual(rows[1], rows[0])

    def test_texture_has_cutout_alpha(self) -> None:
        tex = read_png(SCENARIO / "assets" / "textures" / "carrot_man_uv.png")
        alphas = {px[3] for row in tex for px in row}
        self.assertIn(0, alphas)
        self.assertIn(255, alphas)


class CarrotManScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.scenario = load_scenario(str(SCENARIO / "scenario.json"))

    def test_palette_groups_and_cutout_geometry(self) -> None:
        groups = self.scenario.groups
        colors = {c for _, c in groups}
        self.assertIn((232.0, 138.0, 54.0), colors)  # carrot body swatch
        self.assertIn((61.0, 111.0, 67.0), colors)  # leaf cutout texel colour
        tris = sum(len(m.triangles) for m, _ in groups)
        # 608 source triangles; cutout cards become many small double-sided cells
        self.assertGreater(tris, 608)
        for mesh, _ in groups:
            for a, b, c in mesh.triangles:
                self.assertTrue(max(a, b, c) < len(mesh.positions))

    def test_scenario_resolves_by_directory(self) -> None:
        name, make = resolve_scene(str(SCENARIO))
        self.assertEqual(name, "carrot-man")
        self.assertEqual(len(make().objects), len(self.scenario.groups) + 1)  # + ground

    def test_golden_reference_image(self) -> None:
        cfg = load_gpu_config(CONFIG)
        image = build_program_image(cfg)
        model = GpuModel(cfg, image)
        model.execute(build_scene_commands(cfg, image, self.scenario.scene()))
        self.assertEqual(model.counters.tris_in, 2088)
        digest = hashlib.sha256(bytes(model.color)).hexdigest()
        expected = (ROOT / "tests" / "python" / "data" / "wgpu_carrot_man.sha256").read_text().strip()
        self.assertEqual(digest, expected)


if __name__ == "__main__":
    unittest.main()
