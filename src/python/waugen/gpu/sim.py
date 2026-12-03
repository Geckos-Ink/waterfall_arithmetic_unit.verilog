# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""Run a WGPU command stream through the generated RTL in Icarus Verilog.

The testbench (``tests/rtl/tb_wgpu_render.v``) drives the same side-band
ports the board bridge uses; the dumped framebuffer is compared byte for byte
with :class:`~waugen.gpu.model.GpuModel`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import subprocess

from .config import GpuConfig
from .emit import RTL_FILES, emit_gpu_verilog
from .isa import ProgramImage
from .model import GpuModel
from .scene import split_into_kicks

REPO_ROOT = Path(__file__).resolve().parents[4]
TESTBENCH = REPO_ROOT / "tests" / "rtl" / "tb_wgpu_render.v"
JTAG_TESTBENCH = REPO_ROOT / "tests" / "rtl" / "tb_wgpu_vjtag_stream.v"
BOARD_BRIDGE = REPO_ROOT / "demo" / "de0-nano" / "gpu" / "quartus" / "rtl" / "wgpu_vjtag_bridge.v"
SDRAM_CTRL = REPO_ROOT / "demo" / "de0-nano" / "gpu" / "quartus" / "rtl" / "sdr_sdram_ctrl.v"
SDRAM_MODEL = REPO_ROOT / "tests" / "rtl" / "sdram_model.v"


@dataclass
class SimResult:
    framebuffer: bytes
    counters: dict[str, int]
    kick_cycles: list[int]
    model: GpuModel

    @property
    def mismatches(self) -> int:
        return sum(1 for a, b in zip(self.framebuffer, self.model.color) if a != b)


def iverilog_available() -> bool:
    return shutil.which("iverilog") is not None and shutil.which("vvp") is not None


def simulate(
    config: GpuConfig,
    image: ProgramImage,
    words: list[int],
    work_dir: str | Path,
    *,
    timeout_cycles: int = 4_000_000,
    through_jtag: bool = False,
    plusargs: tuple[str, ...] = (),
) -> SimResult:
    """``through_jtag`` runs the board bridge + a vJTAG scan model instead."""
    work = Path(work_dir)
    rtl = work / "rtl"
    emit_gpu_verilog(config, image, rtl)
    # The side-band bench writes a kick then starts it, so kicks must fit the
    # ring; the board bench streams a whole frame as one kick while it runs.
    kicks = split_into_kicks(words, 16384 if through_jtag else config.cmd_words)
    lines = [str(len(kicks))]
    for kick in kicks:
        lines.append(str(len(kick)))
        lines += [f"{w & 0xFFFFFFFF:08x}" for w in kick]
    cmd_file = work / "cmd.txt"
    fb_file = work / "fb.hex"
    cmd_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    top = "tb_wgpu_vjtag_stream" if through_jtag else "tb_wgpu_render"
    vvp = work / f"{top}.vvp"
    sources = [str(rtl / name) for name in RTL_FILES]
    if config.external_words:
        sources += [str(SDRAM_CTRL), str(SDRAM_MODEL)]
    sources += [str(BOARD_BRIDGE), str(JTAG_TESTBENCH)] if through_jtag else [str(TESTBENCH)]
    comp = subprocess.run(
        ["iverilog", "-g2005-sv", "-I", str(rtl), "-s", top, "-o", str(vvp), *sources],
        capture_output=True,
        text=True,
    )
    if comp.returncode != 0:
        raise RuntimeError(f"iverilog failed:\n{comp.stdout}\n{comp.stderr}")
    proc = subprocess.run(
        ["vvp", "-n", str(vvp), f"+cmd={cmd_file.as_posix()}", f"+fb={fb_file.as_posix()}", f"+timeout={timeout_cycles}", *plusargs],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0 or f"PASS: {top}" not in proc.stdout:
        raise RuntimeError(f"RTL simulation failed:\n{proc.stdout}\n{proc.stderr}")
    counters = {m.group(1): int(m.group(2)) for m in re.finditer(r"WGPU_COUNTER (\w+)=(\d+)", proc.stdout)}
    cycles = [int(m.group(1)) for m in re.finditer(r"WGPU_KICK \d+ words=\d+ cycles=(\d+)", proc.stdout)]
    status_scans = [int(m.group(1)) for m in re.finditer(r"WGPU_STREAM \d+ words=\d+ status_scans=(\d+)", proc.stdout)]
    counters["status_scans"] = sum(status_scans)
    fb = bytes(int(line, 16) for line in fb_file.read_text(encoding="utf-8").split())
    model = GpuModel(config, image)
    model.execute(words)
    return SimResult(framebuffer=fb, counters=counters, kick_cycles=cycles, model=model)
