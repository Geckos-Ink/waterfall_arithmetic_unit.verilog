# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""WGPU: a generated, lane-parallel 3D rasterizer built on WAU principles.

Pipeline: host command stream -> command processor -> programmable geometry
processor (vertex shader + triangle setup microcode, ALU pruned to the ops the
programs use) -> lockstep SIMD raster array whose lanes each own an
interleaved slice of the colour and depth buffers.
"""

from .config import GpuConfig, GpuConfigError, load_gpu_config, load_gpu_config_obj
from .isa import ProgramImage, assemble
from .model import GpuModel
from .shaders import program_sources


def build_program_image(config: GpuConfig) -> ProgramImage:
    """Assemble the configured programs with the config's symbols."""
    return assemble(
        program_sources(
            list(config.programs),
            depth=config.features.depth_test,
            gouraud=config.features.gouraud,
        ),
        config.symbols(),
    )


__all__ = [
    "GpuConfig",
    "GpuConfigError",
    "GpuModel",
    "ProgramImage",
    "assemble",
    "build_program_image",
    "load_gpu_config",
    "load_gpu_config_obj",
]
