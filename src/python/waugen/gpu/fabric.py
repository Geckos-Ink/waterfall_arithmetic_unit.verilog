# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""The WAU fabric under WGPU: geometry cores on WAU ``lines`` highways.

WGPU's geometry side *is* a WAU grid: ``geometry.cores`` cores laid out as
``line_size`` x ``fabric_lines`` (WAU ``grid.x`` x ``grid.y``), each line a
WAU highway whose west end opens onto its own hub of the command processor,
which plays the WAU coordinator. The routers and meshes are the very modules
:func:`waugen.verilog_emit.render_highway_fabric` emits for a WAU project;
this module only fixes the WGPU packet formats carried on them.

Two planes, as in WAU:

- **control** (coordinator -> core): register writes and starts,
  ``{start, we, entry[8:0], waddr[6:0], data[31:0]}``;
- **data** (core -> coordinator): shader OUT words and the end-of-job
  report, ``{src[7:0], done, port[4:0], data[31:0]}`` addressed to the
  reserved ``HUB_DST`` (all ones), so it leaves the line through its hub.
  A ``done`` packet carries ``data[0] = culled``.
"""

from __future__ import annotations

from ..config import DeviceSpec
from ..verilog_emit import HIGHWAY_FABRIC_FILES, render_highway_fabric
from .config import GpuConfig

CORE_ID_WIDTH = 8

# control-plane payload (LSB first)
CTRL_DATA_LSB = 0
CTRL_WADDR_LSB = 32
CTRL_ENTRY_LSB = 39
CTRL_WE_BIT = 48
CTRL_START_BIT = 49
CTRL_WIDTH = 50

# data-plane payload (LSB first)
DATA_DATA_LSB = 0
DATA_PORT_LSB = 32
DATA_DONE_BIT = 37
DATA_SRC_LSB = 38
DATA_WIDTH = 46

FABRIC_FILES = HIGHWAY_FABRIC_FILES


def fabric_device(config: GpuConfig) -> DeviceSpec:
    """The WAU device shape of the geometry fabric."""
    return DeviceSpec.from_obj(
        {
            "preset": config.device_preset,
            "grid": {"x": config.line_size, "y": config.fabric_lines, "z": 1},
            # Every line carries one injector per core and a single sink (its
            # hub), so there is nothing for a contract bus to arbitrate.
            "highway": {"topology": "lines", "contract_bus": False},
        }
    )


def render_fabric(config: GpuConfig) -> dict[str, str]:
    return render_highway_fabric(fabric_device(config), owner=f"WGPU project {config.project}")


def core_line(config: GpuConfig, core: int) -> int:
    """Highway line (= hub) of a geometry core; WAU core index = core."""
    return core // config.line_size
