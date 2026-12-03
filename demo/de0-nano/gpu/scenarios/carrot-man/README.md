# Scenario: carrot-man

A real third-party asset rendered by the WGPU on the DE0-Nano. It's a binary
FBX character with a 256x256 palette-atlas texture whose foliage and
sunglasses are alpha-cutout cards.

| Captured from the board | 16-frame spin, board capture |
|---|---|
| ![carrot-man](../../../../../assets/wgpu/board_carrot_man.png) | ![spin](../../../../../assets/wgpu/board_carrot_man.gif) |

## What the scenario exercises

- **Import path:** the scenario runs the binary FBX 7.4 reader
  (`waugen.gpu.fbx`), applies the FBX model transform (posed rotation, scale
  100), and normalises the mesh to `fit_height`.
- **Texture baking without a texture unit:** each opaque face takes the
  majority palette colour of its texture footprint and is drawn as one lit
  material.
- **Alpha cutout as geometry:** triangles whose footprint has transparent
  texels are subdivided on a 12x12 barycentric grid. Only the opaque cells
  are emitted, double-sided, each with its own texel colour. Leaves and
  sunglasses become real triangles.
- **Load:** 2,088 triangles and 3,755 vertex-shader runs per frame, split into
  31 command-buffer kicks, plus a ground plane.

## Files

| Path | Role |
|---|---|
| `scenario.json` | mesh/texture paths, framing, lighting, spin, ground |
| `assets/source/carrot_man.fbx` | imported mesh, unmodified |
| `assets/textures/carrot_man_uv.png` | imported texture, unmodified |

The asset was imported as delivered (`carrot-man.zip`, no licence file
included). Confirm its licence before redistributing this directory.

## Run it

Reference image from the bit-exact model:

```bash
PYTHONPATH=src/python python3 -m waugen gpu-render --config src/python/configs/wgpu_de0_nano.json --scene demo/de0-nano/gpu/scenarios/carrot-man --out .build/carrot_ref.png
```

Generated RTL in Icarus Verilog, compared with the model byte for byte:

```bash
PYTHONPATH=src/python python3 -m waugen gpu-sim --config src/python/configs/wgpu_de0_nano.json --scene demo/de0-nano/gpu/scenarios/carrot-man --out .build/carrot_rtl.png
```

On the board (after `build.ps1`, `program.ps1` and `server.ps1` in
`demo/de0-nano/gpu/scripts`):

```bash
python demo/de0-nano/gpu/host/run_wgpu.py --scene demo/de0-nano/gpu/scenarios/carrot-man --frames 16 --gif
```

## Measured (2026-12-03, 4 pipelined geometry cores, 25 MHz)

These are the last-recorded results; rerunning the board flow may change them.

- 16/16 spin frames bit-exact against the model, with every counter equal.
- About 221,800 GPU cycles per frame, or 8.9 ms of GPU work. Each frame is
  1,012 rasterized and 1,076 back-face-culled triangles, about 8,400 pixels
  written.
- Host round trip was about 0.68 s per frame with 31 JTAG kicks. With the
  streaming command ring it is 1 kick and about 0.44 s per frame (0.36 s
  streaming the 14,451 command words, 0.08 s readback), 8/8 frames bit-exact
  ([`de0_nano_wgpu_ring_benchmark.txt`](../../../../../benchmarks/de0_nano_wgpu_ring_benchmark.txt)).
- With `--resident` the mesh (13,613 words) is stored once in the board SDRAM
  and each frame sends 237 words: about 0.105 s per frame, 16/16 bit-exact
  ([`de0_nano_wgpu_sdram_benchmark.txt`](../../../../../benchmarks/de0_nano_wgpu_sdram_benchmark.txt)).

Records: [`benchmarks/de0_nano_wgpu_carrot_man_spin.json`](../../../../../benchmarks/de0_nano_wgpu_carrot_man_spin.json),
[`benchmarks/de0_nano_wgpu_pipelined_benchmark.txt`](../../../../../benchmarks/de0_nano_wgpu_pipelined_benchmark.txt).

To add another scenario, copy this directory and edit `scenario.json`. Any
binary FBX with 8-bit PNG textures works, and `--scene <dir>` accepts it
everywhere.
