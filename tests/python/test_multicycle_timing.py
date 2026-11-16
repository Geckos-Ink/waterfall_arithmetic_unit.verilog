"""Multi-cycle operation timing contract.

`wau_core_station` freezes an op's operands for its whole declared latency and
only then consumes the ALU result (previously it sampled the value one clock
after dispatch, which latched a combinational `div` too early on hardware).
Multi-cycle ops therefore get their own ALU result register (`y_multi`) and the
generator emits `wau_timing.sdc` with a matching multicycle exception that
covers exactly those paths.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from waugen.compiler import compile_project
from waugen.config import load_config, load_config_obj
from waugen.scheduler import build_schedule
from waugen.verilog_emit import _render_timing_sdc, emit_verilog

_DEMO = Path("src/python/configs/wau_station_program_demo.json")


def _project(mutate=None):
    payload = json.loads(_DEMO.read_text(encoding="utf-8"))
    if mutate is not None:
        mutate(payload)
    return compile_project(load_config_obj(payload))


class TimingSdcTests(unittest.TestCase):
    def test_div_config_gets_multicycle_exception_from_min_latency(self) -> None:
        sdc = _render_timing_sdc(_project())
        self.assertIn("Multi-cycle ops: div; smallest declared latency 8.", sdc)
        self.assertIn("set_multicycle_path -setup -end 7", sdc)
        self.assertIn("set_multicycle_path -hold -end 6", sdc)
        self.assertIn("*y_multi[*]", sdc)

    def test_override_lowering_latency_tightens_exception(self) -> None:
        def mutate(payload):
            ops = payload["operations"]
            ops.setdefault("overrides", {})["div"] = {"latency": 4, "pipelined": False}

        sdc = _render_timing_sdc(_project(mutate))
        self.assertIn("set_multicycle_path -setup -end 3", sdc)

    def test_no_multicycle_ops_means_no_exception(self) -> None:
        project = compile_project(load_config(Path("src/python/configs/wau_3d_demo.json")))
        self.assertFalse(
            any((not op.pipelined) and op.latency > 1 for op in project.config.operations)
        )
        sdc = _render_timing_sdc(project)
        self.assertNotIn("set_multicycle_path", sdc)


class AluSplitTests(unittest.TestCase):
    def test_multicycle_ops_write_only_y_multi(self) -> None:
        project = _project()
        with tempfile.TemporaryDirectory() as td:
            emit_verilog(project, build_schedule(project), Path(td))
            alu = (Path(td) / "wau_operation_alu.v").read_text(encoding="utf-8")
            station = (Path(td) / "wau_core_station.v").read_text(encoding="utf-8")
            self.assertTrue((Path(td) / "wau_timing.sdc").exists())
        self.assertIn("`WAU_OPCODE_DIV: is_multicycle_op = 1'b1;", alu)
        self.assertIn("result_multi_comb = (b != 0) ? (a / b)", alu)
        self.assertNotIn("result_comb = (b != 0) ? (a / b)", alu)
        # The station must take the settled ALU output at completion, never a
        # value captured one clock after dispatch.
        self.assertNotIn("result_latched_value", station)
        self.assertIn("out_value <= alu_out_value;", station)


if __name__ == "__main__":
    unittest.main()


class NegativeImmediateTests(unittest.TestCase):
    """A negative stage immediate must render as legal Verilog (`-32'sd37`,
    not `32'sd-37`, which Quartus rejects as a syntax error)."""

    def test_negative_immediate_literal_is_legal(self) -> None:
        from waugen.verilog_emit import _render_coordinator

        def mutate(payload):
            payload["flows"][0]["stages"][1]["immediate_b"] = -37

        coordinator = _render_coordinator(_project(mutate))
        self.assertIn("= -32'sd37;", coordinator)
        self.assertNotIn("'sd-", coordinator)
