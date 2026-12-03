# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""Built-in WGPU geometry programs and the register ABI they share.

The register ABI is the contract between the host (which loads constants
with ``SETREG``), the command processor (which loads vertex inputs and the
three transformed vertex records) and the programs. Fixed-point formats:

* positions, matrices, light vectors: Q16.16
* vertex inputs: Q8.8 halves, widened to Q16.16 by the command processor
* colours: Q16.16 in 0..255 inside the vertex shader, Q.12 when output
* depth: unsigned 16-bit, carried as Q16.12 (``z16 << 12``)

Vertex record fields (``OUT`` ports of the vertex shader): 0 sx, 1 sy
(Q16.16 screen pixels), 2 depth, 3 r, 4 g, 5 b (Q.12), 6 valid (> 0 when the
vertex is in front of the near plane).

Raster parameter ports (``OUT`` ports of the setup program): attribute ``k``
in ``(e0, e1, e2, z, r, g, b)`` has its block-origin value on port ``k``,
per-pixel x step on ``7 + k`` and y step on ``14 + k``; ports 21..24 are the
block bounding box ``bx0, by0, bx1, by1``.
"""

from __future__ import annotations

# --- register ABI ------------------------------------------------------------
REG_ZERO = 0
REG_VIN = 1  # r1..r6: px py pz nx ny nz
REG_VREC = 8  # r8..r31: three 8-field vertex records
VREC_FIELDS = 8

ABI: dict[str, int] = {
    "px": 1, "py": 2, "pz": 3, "nx": 4, "ny": 5, "nz": 6,
    # MVP matrix, row-major m<row><col>
    **{f"m{r}{c}": 32 + r * 4 + c for r in range(4) for c in range(4)},
    # normal matrix (model-view rotation), row-major
    **{f"n{r}{c}": 48 + r * 3 + c for r in range(3) for c in range(3)},
    "lx": 57, "ly": 58, "lz": 59,
    "hx": 60, "hy": 61, "hz": 62,
    "amb": 63,
    "kdr": 64, "kdg": 65, "kdb": 66,
    "ksr": 67, "ksg": 68, "ksb": 69,
    "one": 70,
    "halfw": 71, "halfh": 72,
    "zk": 73, "wnear": 74, "c255": 75, "lim": 76,
    "wm1": 77, "hm1": 78, "zmax": 79,
}
TEMP_BASE = 80  # r80..r127 are program temporaries

# Fixed-point helpers shared with the scene builder.
Q16 = 1 << 16
DEPTH_K = 32767 << 12          # (z_ndc + 1) * DEPTH_K >> 16 == depth in Q16.12
DEPTH_MAX = (65535 << 12) - 1  # largest representable depth below the clear value
GUARD_SUBPIXELS = 8192         # vertices beyond +-512 px cull the triangle


def abi_constants(width: int, height: int) -> dict[int, int]:
    """Configuration-derived constant registers every frame needs."""
    return {
        ABI["one"]: Q16,
        ABI["halfw"]: (width * Q16) // 2,
        ABI["halfh"]: (height * Q16) // 2,
        ABI["zk"]: DEPTH_K,
        ABI["wnear"]: Q16 // 10,
        ABI["c255"]: 255 * Q16,
        ABI["lim"]: GUARD_SUBPIXELS,
        ABI["wm1"]: width - 1,
        ABI["hm1"]: height - 1,
        ABI["zmax"]: DEPTH_MAX,
    }


def _prelude() -> str:
    lines = [f".alias {name} r{idx}" for name, idx in ABI.items()]
    for k in range(3):
        for f, fname in enumerate(("x", "y", "z", "r", "g", "b", "w")):
            lines.append(f".alias v{k}{fname} r{REG_VREC + k * VREC_FIELDS + f}")
    temps = [
        "t0", "t1", "t2", "t3", "cx", "cy", "cz", "cw", "rw", "wx", "wy", "wz", "dif", "spc",
        "X0", "Y0", "X1", "Y1", "X2", "Y2", "dX1", "dY1", "dX2", "dY2", "area",
        "px0", "px1", "py0", "py1", "bx0", "bx1", "by0", "by1", "ox", "oy", "ofx", "ofy",
        "u1", "u2", "w1", "w2", "gx", "gy", "da1", "da2", "ea", "eb",
    ]
    for i, name in enumerate(temps):
        lines.append(f".alias {name} r{TEMP_BASE + i}")
    return "\n".join(lines) + "\n"


VS_LIT = """
; Vertex shader: MVP transform, perspective divide, viewport, and per-vertex
; Blinn-Phong lighting (ambient + diffuse + specular^16, directional light).
vs_lit:
  MUL t0, m00, px, 16
  MAD t0, m01, py, 16
  MAD t0, m02, pz, 16
  ADD cx, t0, m03
  MUL t0, m10, px, 16
  MAD t0, m11, py, 16
  MAD t0, m12, pz, 16
  ADD cy, t0, m13
  MUL t0, m20, px, 16
  MAD t0, m21, py, 16
  MAD t0, m22, pz, 16
  ADD cz, t0, m23
  MUL t0, m30, px, 16
  MAD t0, m31, py, 16
  MAD t0, m32, pz, 16
  ADD cw, t0, m33
  SUB t0, cw, wnear
  OUT 6, t0
  DIV rw, one, cw
  MUL t0, cx, rw, 16
  ADD t0, t0, one
  MUL t0, t0, halfw, 16
  OUT 0, t0
  MUL t0, cy, rw, 16
  SUB t0, one, t0
  MUL t0, t0, halfh, 16
  OUT 1, t0
  MUL t0, cz, rw, 16
  ADD t0, t0, one
  MUL t0, t0, zk, 16
  MAX t0, t0, r0
  MIN t0, t0, zmax
  OUT 2, t0
  MUL t0, n00, nx, 16
  MAD t0, n01, ny, 16
  MAD wx, n02, nz, 16
  MUL t0, n10, nx, 16
  MAD t0, n11, ny, 16
  MAD wy, n12, nz, 16
  MUL t0, n20, nx, 16
  MAD t0, n21, ny, 16
  MAD wz, n22, nz, 16
  MUL t0, wx, lx, 16
  MAD t0, wy, ly, 16
  MAD dif, wz, lz, 16
  MAX dif, dif, r0
  MUL t0, wx, hx, 16
  MAD t0, wy, hy, 16
  MAD spc, wz, hz, 16
  MAX spc, spc, r0
  MUL spc, spc, spc, 16
  MUL spc, spc, spc, 16
  MUL spc, spc, spc, 16
  MUL spc, spc, spc, 16
  ADD dif, dif, amb
  MUL t0, dif, kdr, 16
  MAD t0, spc, ksr, 16
  MIN t0, t0, c255
  SHRI t0, t0, 4
  OUT 3, t0
  MUL t0, dif, kdg, 16
  MAD t0, spc, ksg, 16
  MIN t0, t0, c255
  SHRI t0, t0, 4
  OUT 4, t0
  MUL t0, dif, kdb, 16
  MAD t0, spc, ksb, 16
  MIN t0, t0, c255
  SHRI t0, t0, 4
  OUT 5, t0
  END
"""

VS_UNLIT = """
; Vertex shader without lighting: transform + material colour (kd) only.
vs_unlit:
  MUL t0, m00, px, 16
  MAD t0, m01, py, 16
  MAD t0, m02, pz, 16
  ADD cx, t0, m03
  MUL t0, m10, px, 16
  MAD t0, m11, py, 16
  MAD t0, m12, pz, 16
  ADD cy, t0, m13
  MUL t0, m20, px, 16
  MAD t0, m21, py, 16
  MAD t0, m22, pz, 16
  ADD cz, t0, m23
  MUL t0, m30, px, 16
  MAD t0, m31, py, 16
  MAD t0, m32, pz, 16
  ADD cw, t0, m33
  SUB t0, cw, wnear
  OUT 6, t0
  DIV rw, one, cw
  MUL t0, cx, rw, 16
  ADD t0, t0, one
  MUL t0, t0, halfw, 16
  OUT 0, t0
  MUL t0, cy, rw, 16
  SUB t0, one, t0
  MUL t0, t0, halfh, 16
  OUT 1, t0
  MUL t0, cz, rw, 16
  ADD t0, t0, one
  MUL t0, t0, zk, 16
  MAX t0, t0, r0
  MIN t0, t0, zmax
  OUT 2, t0
  SHRI t0, kdr, 4
  OUT 3, t0
  SHRI t0, kdg, 4
  OUT 4, t0
  SHRI t0, kdb, 4
  OUT 5, t0
  END
"""


# Staging registers for the setup program's 21 interpolant outputs. All
# results are computed first and emitted as one OUT burst at the end: only the
# core holding the in-order retirement token may write raster parameters, so
# OUTs spread through the program would serialise the geometry cores. These
# registers are dead during setup: vertex-shader inputs r1-r7, the unused
# eighth field of each copied vertex record (r15, r23, r31) and the
# vertex-shader-only temporaries t3, cx..spc (r83-r93).
_STAGE_REGS = (1, 2, 3, 4, 5, 6, 7, 15, 23, 31, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93)


def _stage(k: int, which: str) -> str:
    """Staging register of attribute k; ``which`` is 'o' (origin), 'x' or 'y'."""
    return f"r{_STAGE_REGS[k * 3 + 'oxy'.index(which)]}"


def _edge(k: int, i: int, j: int) -> str:
    """Edge function of the edge from vertex i to vertex j (inside >= 0)."""
    return f"""
  SUB ea, Y{j}, Y{i}
  SUB eb, X{i}, X{j}
  SUB t0, ox, X{i}
  SUB t1, oy, Y{i}
  MUL t2, ea, t0, 0
  MAD {_stage(k, 'o')}, eb, t1, 0
  SHLI {_stage(k, 'x')}, ea, 4
  SHLI {_stage(k, 'y')}, eb, 4"""


def _attr(k: int, field: str) -> str:
    """Plane-equation gradients of one interpolated attribute."""
    return f"""
  SUB da1, v1{field}, v0{field}
  SUB da2, v2{field}, v0{field}
  MUL {_stage(k, 'x')}, da1, u1, 20
  MAD {_stage(k, 'x')}, da2, u2, 20
  MUL {_stage(k, 'y')}, da1, w1, 20
  MAD {_stage(k, 'y')}, da2, w2, 20
  MUL t0, {_stage(k, 'x')}, ofx, 4
  MAD t0, {_stage(k, 'y')}, ofy, 4
  ADD {_stage(k, 'o')}, t0, v0{field}"""


def _out_burst(ks: list[int]) -> str:
    lines = []
    for k in ks:
        lines += [f"  OUT {k}, {_stage(k, 'o')}", f"  OUT {7 + k}, {_stage(k, 'x')}", f"  OUT {14 + k}, {_stage(k, 'y')}"]
    return "".join("\n" + line for line in lines)



def setup_source(*, depth: bool, gouraud: bool) -> str:
    """Triangle setup: culling, bbox, edge functions, attribute gradients."""
    attrs = []
    burst = [0, 1, 2]
    if depth:
        attrs.append(_attr(3, "z"))
        burst.append(3)
    if gouraud:
        attrs += [_attr(4, "r"), _attr(5, "g"), _attr(6, "b")]
        burst += [4, 5, 6]
    out_burst = _out_burst(burst)
    if not gouraud:
        # Flat shading: lanes ignore the colour gradients; the provoking
        # vertex colour is the block-origin value.
        out_burst += "".join(f"\n  OUT {k}, v0{f}" for k, f in ((4, "r"), (5, "g"), (6, "b")))
    return (
        """
; Triangle setup: near/guard-band/back-face culling, screen bbox aligned to
; the lane grid, three edge functions and the attribute plane gradients.
setup:
  CULL v0w
  CULL v1w
  CULL v2w
  SHRI X0, v0x, 12
  SHRI Y0, v0y, 12
  SHRI X1, v1x, 12
  SHRI Y1, v1y, 12
  SHRI X2, v2x, 12
  SHRI Y2, v2y, 12"""
        + """
  MIN px0, X1, X2
  MIN px0, px0, X0
  MAX px1, X1, X2
  MAX px1, px1, X0
  MIN py0, Y1, Y2
  MIN py0, py0, Y0
  MAX py1, Y1, Y2
  MAX py1, py1, Y0
  MAX t0, px1, py1
  SUB t0, lim, t0
  CULL t0
  MIN t0, px0, py0
  ADD t0, t0, lim
  CULL t0
  SUB dX1, X1, X0
  SUB dY1, Y1, Y0
  SUB dX2, X2, X0
  SUB dY2, Y2, Y0
  MUL t0, dX2, dY1, 0
  SUB t1, r0, dX1
  MAD area, t1, dY2, 0
  CULL area
  ADDI t0, px0, 7
  SHRI t0, t0, 4
  MAX px0, t0, r0
  ADDI t0, px1, -8
  SHRI t0, t0, 4
  MIN px1, t0, wm1
  SUB t0, px1, px0
  ADDI t0, t0, 1
  CULL t0
  ADDI t0, py0, 7
  SHRI t0, t0, 4
  MAX py0, t0, r0
  ADDI t0, py1, -8
  SHRI t0, t0, 4
  MIN py1, t0, hm1
  SUB t0, py1, py0
  ADDI t0, t0, 1
  CULL t0
  SHRI bx0, px0, LOG2NX
  SHRI bx1, px1, LOG2NX
  SHRI by0, py0, LOG2NY
  SHRI by1, py1, LOG2NY
  SHLI ox, bx0, LOG2NX + 4
  ADDI ox, ox, 8
  SHLI oy, by0, LOG2NY + 4
  ADDI oy, oy, 8
  SUB ofx, ox, X0
  SUB ofy, oy, Y0"""
        + _edge(0, 0, 1)
        + _edge(1, 1, 2)
        + _edge(2, 2, 0)
        + ("""
  SHLI t0, dY2, 8
  SUB t0, r0, t0
  DIV u1, t0, area
  SHLI t0, dY1, 8
  DIV u2, t0, area
  SHLI t0, dX2, 8
  DIV w1, t0, area
  SHLI t0, dX1, 8
  SUB t0, r0, t0
  DIV w2, t0, area""" if gouraud or depth else "")
        + "".join(attrs)
        + out_burst
        + """
  OUT 21, bx0
  OUT 22, by0
  OUT 23, bx1
  OUT 24, by1
  END
"""
    )


BUILTIN_PROGRAMS = ("vs_lit", "vs_unlit", "setup")


def program_sources(names: list[str], *, depth: bool, gouraud: bool) -> list[tuple[str, str]]:
    """Sources for the requested programs, prelude first."""
    out = [("abi", _prelude())]
    for name in names:
        if name == "vs_lit":
            out.append((name, VS_LIT))
        elif name == "vs_unlit":
            out.append((name, VS_UNLIT))
        elif name == "setup":
            out.append((name, setup_source(depth=depth, gouraud=gouraud)))
        else:
            raise ValueError(f"unknown built-in WGPU program {name!r}; known: {BUILTIN_PROGRAMS}")
    return out
