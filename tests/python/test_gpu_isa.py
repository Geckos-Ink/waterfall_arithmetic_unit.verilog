import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "python"))

from waugen.gpu.isa import (  # noqa: E402
    GeometryProcessor,
    GpuAsmError,
    Instr,
    assemble,
    decode,
    fx_div,
    s32,
)


class FixedPointSemanticsTests(unittest.TestCase):
    def test_div_truncates_toward_zero_and_saturates(self) -> None:
        self.assertEqual(fx_div(1 << 16, 2 << 16), 1 << 15)
        self.assertEqual(fx_div(-7, 2), -((7 << 16) // 2))
        self.assertEqual(fx_div(7, -2), -((7 << 16) // 2))
        self.assertEqual(fx_div(5, 0), 0)
        self.assertEqual(fx_div(1 << 30, 1), (1 << 31) - 1)
        self.assertEqual(fx_div(-(1 << 30), 1), -(1 << 31))

    def test_s32_wraps(self) -> None:
        self.assertEqual(s32(0xFFFFFFFF), -1)
        self.assertEqual(s32(1 << 31), -(1 << 31))


class AssemblerTests(unittest.TestCase):
    def test_round_trip_every_form(self) -> None:
        image = assemble(
            [
                (
                    "t",
                    """
            .alias x r5
            .equ K = 3 + 4
            e:
              ADD r1, x, r2
              MUL r3, r1, r2, 16
              MAD r3, r1, r2, K
              ADDI r4, r1, -2048
              ANDI r4, r4, 2047
              SHRI r6, r4, 12
              SHLI r6, r4, K
              DIV r7, r1, r2
              OUT 24, r7
              CULL r7
              END
            """,
                )
            ]
        )
        self.assertEqual(image.entries, {"e": 0})
        for ins in image.instrs:
            self.assertEqual(decode(ins.encode()), ins)

    def test_usage_lists_only_what_programs_use(self) -> None:
        image = assemble([("t", "e:\n MUL r1, r2, r3, 4\n SHRI r1, r1, 9\n OUT 2, r1\n END\n")])
        usage = image.usage()
        self.assertEqual(usage["ops"], ["MUL", "SHRI", "OUT", "END"])
        self.assertEqual(usage["mul_shifts"], [4])
        self.assertEqual(usage["shri_amounts"], [9])
        self.assertEqual(usage["out_ports"], [2])

    def test_rejects_bad_operands(self) -> None:
        with self.assertRaises(GpuAsmError):
            assemble([("t", "ADDI r1, r2, 5000\n")])
        with self.assertRaises(GpuAsmError):
            assemble([("t", "ADD r1, r2\n")])
        with self.assertRaises(GpuAsmError):
            assemble([("t", "ADD r1, r2, q9\n")])
        with self.assertRaises(GpuAsmError):
            assemble([("t", "ADDI r1, r2, __import__\n")])


class GeometryProcessorTests(unittest.TestCase):
    def test_r0_reads_zero_and_mad_accumulates(self) -> None:
        image = assemble(
            [("t", "e:\n MUL r1, r2, r3, 0\n MAD r1, r2, r3, 0\n ADD r4, r0, r1\n OUT 0, r4\n END\n")]
        )
        gp = GeometryProcessor(image)
        gp.write_reg(0, 99)
        gp.write_reg(2, 6)
        gp.write_reg(3, 7)
        outs = []
        self.assertEqual(gp.run(0, lambda p, v: outs.append((p, v))), "end")
        self.assertEqual(outs, [(0, 84)])

    def test_cull_stops_on_non_positive(self) -> None:
        image = assemble([("t", "e:\n CULL r1\n OUT 0, r1\n END\n")])
        gp = GeometryProcessor(image)
        gp.write_reg(1, 0)
        self.assertEqual(gp.run(0, lambda p, v: None), "cull")
        gp.write_reg(1, 1)
        self.assertEqual(gp.run(0, lambda p, v: None), "end")

    def test_instr_encode_fields(self) -> None:
        word = Instr("OUT", a=17, imm=21).encode()
        self.assertEqual(word >> 26, 12)
        self.assertEqual((word >> 12) & 0x7F, 17)
        self.assertEqual(word & 0xFF, 21)


if __name__ == "__main__":
    unittest.main()
