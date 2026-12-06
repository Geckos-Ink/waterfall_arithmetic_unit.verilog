# ROADMAP.md
Roadmap for evolving this repository from a WAU generator basis to a production-capable hardware/compiler stack.

## Status Snapshot (2026-04-11)
Completed baseline:
- Python WAU generator pipeline (`config -> compiler -> scheduler -> verilog_emit`).
- Basic expression compiler (`compile-expr`) for left-deep arithmetic chains.
- Constrained pseudo-C accumulator frontend (`compile-pseudoc`) for higher-level pipeline authoring.
- DAG/node-based flows with explicit 2D placement candidates and directives.
- Per-core capability constraints (operation and data-type aware placement).
- Program-level scheduling metadata (priority, replicas, load balance, async policies).
- Recurrence-aware scheduling support for in-device recursive cycles.
- Generated RTL for coordinator/core/station/ALU/top.
- Initial verification with Python unit tests + `iverilog` testbenches.

## Progress Update (2026-12-06, WGPU geometry cores on the WAU fabric)

- WGPU's geometry side is now a WAU grid: `geometry.line_size` x `cores / line_size` cores on two `wau_highway_mesh` planes (`lines` topology), emitted by the WAU renderers through the new public `verilog_emit.render_highway_fabric` (byte-identical to a WAU build; `test_gpu_fabric.py`). `wgpu_front` is the coordinator and reaches cores only through its hubs; `wgpu_core` is the station around `wgpu_gp`; end of job is a data-plane packet.
- In-order retirement moved into the coordinator: set-up results parked per core (one M9K), never refused, direct write to an idle raster, 26-clock copy otherwise. Any `line_size` is deadlock-free and pixel-identical (1x4, 2x2, 4x1 tested).
- Board (2 x 2, 20,103 LE, 66/66 M9K, +15.05 ns at 25 MHz): 41/41 frames bit-exact. Cost vs private wiring: +317 LE, +1 M9K, +0.6 % (carrot-man resident) to +2.2 % (showcase resident) frame cycles. Record: `benchmarks/de0_nano_wgpu_wau_fabric_benchmark.txt`.
- The pipelines viewer gained a WGPU mode (`--gpu-config`): a read-only watcher module next to `tb_wgpu_render` traces hub/core packets, jobs, retirement and pixel writes; the frames are drawn off-screen and the README GIF (`examples/wgpu_cube_wau_fabric.gif`) shows the cube scene. The replayed framebuffer is checked against the model before drawing.

Left to do for WGPU-on-WAU (not implemented):
15. Remove the per-job end-of-job beat (e.g. a `last` flag on the final OUT once the station can see END ahead) and let the coordinator take two packets per clock (vertex RAM and parked results are separate RAMs) -- together the measured 0.6-2.2 % overhead.
16. Surface the fabric's router hop/stall counters over WGPU MMIO (appended registers) so the viewer and board runs measure the highway like a WAU build.
17. Reuse more of the WAU core: the contract bus for set-up bursts, and a WAU-style tagged multi-job station so a core can accept its next job while its previous result is still parked.
18. M9K is 66/66: the parked-result slots could move into the vertex RAM's spare capacity or the SDRAM tier to free a block.
19. Viewer WGPU mode: per-hop packet positions from the router counters (once item 16 exists) instead of drawn travel time, and an interactive scrubber (the window currently only plays).

## Progress Update (2026-12-03, resident geometry in SDRAM)

- New commands `STORE` / `CALL` and a generic external-memory port on `wgpu_top` (256-word CALL prefetch FIFO, 4-word bursts); board-side `sdr_sdram_ctrl.v` drives the DE0-Nano's 32 MB SDRAM; `tests/rtl/sdram_model.v` checks the protocol in every RTL test. `build_resident_scene` stores each mesh once; `run_wgpu.py --resident`.
- Board (19,786 LE, 65/66 M9K, +15.5 ns at 25 MHz): 23/23 frames bit-exact. carrot-man frame 0.44 s -> 0.105 s (237 words per frame instead of 14,451); 16-frame spin bit-exact. Record: `benchmarks/de0_nano_wgpu_sdram_benchmark.txt`.
- Bring-up: the behavioural SDRAM drove CAS data one clock late, so the first board image read garbage; an MMIO MEMTUNE sweep found the right capture offset (= CL) and the model was corrected.

Left to do for the SDRAM path (not implemented):
10. Static timing for the SDRAM pins: they are false-pathed today (~5 ns read-capture margin estimated at 25 MHz, confirmed only by the board run). Needs a DRAM_CLK generated clock with real output/input delays, or a PLL-shifted SDRAM clock -- required before raising the GPU clock.
11. Self-calibrating read capture (write/read a known pattern at init and pick the offset) instead of a fixed RD_OFFSET + manual MEMTUNE.
12. Residency management on the host: the SDRAM contents are lost/unknown after power-up and a soft reset re-initialises the controller; the host currently re-uploads per scene and never checks what is stored. A checksum/readback command or generation counter would let it skip uploads safely.
13. The SDRAM as framebuffer / texture tier (larger resolutions, a texture unit) and burst writes for STORE; the M9K budget (65/66) is the hard limit for anything on-chip.
14. Framebuffer readback is now ~75 % of host frame time (0.08 s): read only the changed region, or add a display output so screenshots are optional.

## Progress Update (2026-12-03, streaming command ring)

- The WGPU command buffer is now a ring fed while the GPU runs: one kick per frame instead of one per 512 words. Gray-coded word counters cross TCK <-> GPU clock; every CMD_DATA scan returns `{written, consumed}` for flow control; overrun is a sticky error. TCL server: IR caching and `SHX` (scan in + captured out).
- Board (18,953 LE, timing met at 25 MHz): 13/13 frames bit-exact. carrot-man 31 kicks / 0.68 s -> 1 kick / 0.44 s per frame; showcase 0.22 -> 0.15 s. Record: `benchmarks/de0_nano_wgpu_ring_benchmark.txt`.
- Finding: the link is now bandwidth-bound (~1.3 Mbit/s; writes are queued by the driver, captured reads cost ~2 ms round trips), and GPU work is entirely hidden behind it. Further host-time gains need less data per frame, not fewer commands.

Next (not implemented):
8. Resident static geometry: an SDRAM controller and a `CALL`-style command that replays a stored command range, so per-frame traffic is only matrices/lighting (carrot-man would drop from 462 kbit to ~3 kbit per frame).
9. Compact vertex formats (8-bit normals, shared positions) to cut stream size until then.

## Progress Update (2026-12-03, later)

WGPU geometry-core speed-up and the first imported-asset scenario, both on silicon.

- Geometry cores are now a 3-stage pipeline with result forwarding (1 instruction/clock instead of 2) and a radix-16 divider (12 clocks per DIV instead of 48, `geometry.div_bits_per_clock`).
- The setup microcode emits all 25 raster parameters as one OUT burst at the end; before, each core held the in-order retirement token across its DIVs and the four cores serialised.
- Board: 18,726 LE (84 %), 64/66 M9K, +14.3 ns slack at 25 MHz. Showcase 176,990 -> 46,173 cycles (3.8x; 6.6x the 1-core bring-up), torus 3.7x; 21/21 frames bit-exact. Record: `benchmarks/de0_nano_wgpu_pipelined_benchmark.txt`.
- Asset import: dependency-free binary FBX reader (`waugen.gpu.fbx`), PNG reader, host-side texture baking with alpha-cutout-to-geometry, data-only scenarios (`--scene <dir>`). `demo/de0-nano/gpu/scenarios/carrot-man`: 2,088 triangles per frame, 16-frame spin bit-exact on the board.

Remaining from the earlier WGPU list: item 1 is done except relaxing the per-object SETREG barrier; items 2-5 are open. New:
6. A real texture unit (per-lane texel fetch from a small shared atlas) to replace host-side baking, and alpha test in the lanes.
7. A larger command buffer or an SDRAM-backed command stream: carrot-man needs 31 kicks of 512 words, and the per-kick JTAG round trips dominate host time (0.68 s per frame vs 8.9 ms of GPU work).

## Progress Update (2026-12-03)

WGPU: a generated 3D GPU, taken to silicon on the DE0-Nano the same day.

- New generator package `src/python/waugen/gpu/` (config, ISA + assembler, built-in vertex/setup programs, bit-exact model, scene/command builder, RTL emitter, resource model, iverilog harness) and CLI `gpu-generate`/`gpu-render`/`gpu-sim`/`gpu-fit`.
- Architecture: command processor → N fixed-point geometry cores (vertex shader: MVP, perspective divide, viewport, per-vertex Blinn-Phong; setup: culling, lane-aligned bbox, edge functions, plane gradients) → lockstep raster array of pixel lanes, each owning an interleaved colour/depth slice. Geometry-core ALU pruned to the opcodes, product shifts and shift amounts the programs use; lanes pruned by feature.
- Board: streaming vJTAG bridge (bulk command upload / framebuffer readback), generic `SHW`/`SHR` bulk scans in the shared TCL server, `demo/de0-nano/gpu/`.
- Measured: 1-core bring-up image 13,522 LE, 20/20 frames bit-exact; final 4 geometry cores + 32 lanes 17,625 LE / 64 M9K, timing met at 25 MHz (Fmax 41 MHz), 28/28 frames bit-exact, 1.72-1.96x faster than 1 core. Record: `benchmarks/de0_nano_wgpu_benchmark.txt`.
- Two RTL bugs found by the 4-core parity check and fixed before silicon: parameter writes racing the raster start pulse, and the END barrier passing in a core's done cycle.

Next steps for WGPU (not implemented):
1. Raise geometry throughput: 1 instruction/clock geometry cores (bypassed pipeline), radix-4 divider, and relax the per-object SETREG barrier (double-buffered constant banks) -- the lane array is busy only 3-5 % of a frame.
2. Free M9K to scale further: pack two lanes' depth per block (read-modify-write, the read port is already there), share one ROM between two cores via the M9K's second port; then 64 lanes or 5-6 geometry cores.
3. Near-plane clipping in the setup path (currently culled), top-left fill rule, perspective-correct interpolation and a small per-lane texture tile.
4. 50 MHz GPU clock (registered lane outputs; the current Fmax is 41 MHz) and the SDRAM as a framebuffer/texture tier.
5. Live display output (VGA/LCD on the GPIO header) in addition to JTAG screenshots.

## Progress Update (2026-11-17)
Implemented this cycle (board-closing slice, verified on the live DE0-Nano):

- **The router combinational loop is gone.** Quartus had reported 103-node
  loops through `wau_highway_router`: arbitration let any input structurally
  pick any output, including turns `route_dir` never takes (U-turns; Y->X and
  Z->X/Y under `matrix`), which closed neighbouring routers' valid/ready nets
  into a ring. A per-topology turn-legality mask (`_HIGHWAY_TURN_RULES`) removes
  exactly those dead paths. Simulation timing is cycle-identical, and every
  board image built this cycle (`lines` and `matrix`) reports zero loops.
- **25 MHz WAU clock, timing-closed.** With the loop gone TimeQuest analyses the
  mesh properly: 2x2 `mesh_stress.cw` images close setup and hold at every
  corner at `CLOCK_50/2` (worst setup +9.8 to +14.2 ns), 8x the earlier /16
  profile. New `-ClockDivLog2` board-build switch drives the RTL macro and the
  SDC's `WAU_CLK` from one value. Board record:
  `benchmarks/de0_nano_lines_fabric_benchmark.txt`.
- **Signed `div`/`mod` work on silicon** (closes the "combinational divide
  latched too early" bug). Three defects: the station sampled the ALU one clock
  after dispatch (now: when the declared latency expires); the library's
  unsigned zero arm made Verilog divide *unsigned* (wrong for every negative
  operand, in iverilog too); `cw_reference` floored instead of truncating.
  Multi-cycle ops now write their own `y_multi` register and the generator
  emits `wau_timing.sdc` with a matching multicycle exception (TimeQuest: setup
  end 7, +151.7 ns on the divider path). A probe flow passed 1032/1032
  mixed-sign cases on the board.
- **Fast-path deadlock found on silicon and fixed.** The first board run of the
  per-core fast-path table hung on its first trigger: CW lowering put
  consecutive stages on one core (a self-hop), and two cores can also hop into
  each other while both are busy. Stations now re-address an unaccepted hop to
  the coordinator after one cycle, and the table never targets the producer;
  `tb_wau_station_program_crossfire.v` times out without the rule. The rebuilt
  image passes 1032/1032 + 520/520 MNIST.
- **First `lines` board calibration (2x2, identical knobs):** `lines` 9,084 LEs
  vs `matrix` 7,517 (+20.8%) and ~3.2 ns less slack, but 32% fewer router hops.
  The earlier "materially cheaper" claim is withdrawn for this size.
- **Board flow caught up with the generator:** `wau_highway_contract.v` was
  missing from the Quartus project (nothing generated since 2026-07-27 could
  synthesize), the contract counters are now wired to MMIO `0x18`-`0x1A`, and
  `-Topology`/`-StationProgram`/`-KeepBaseFlows`/`-Label` let one script build
  every variant. Compiles use Quartus Lite 25.1 (the Standard evaluation has
  expired).
- **Smaller items:** `@wau station_program=on|off` and
  `station_program_table_bits` pragmas (+ `compile-cw` flags); `fit-config`'s
  automatic `max_in_flight` ceiling now counts program replicas
  (`_workload_concurrency`); negative immediates render as legal Verilog
  (`-32'sd37`, previously `32'sd-37`); generator file I/O is UTF-8/LF on every
  host (cp1252 had corrupted emitted comments on Windows); `arch-search`
  reports use POSIX paths so the pinned v1 hash also holds on Windows; the
  `wau_top` hub nets are declared before use (Icarus 13 rejected the old order).
- **Benchmark log refreshed honestly.** With CI's pinned knobs the example
  benchmark measures `exec_latency_cycles_avg=68.50`, makespan 84 -- identical
  on the 2026-08-01 commit that introduced it (full-replica scheduling), so not
  a regression of this cycle; the tracked log still showed the pre-2026-08-01
  68.00 / 42.

Follow-ups this opens:

- **Line-aware placement for the fast path.** On `mesh_stress.cw` 2x2, 29 of
  30 table entries cross highway lines, so under `lines` the board shows no
  speedup (router counters match the disabled image). Place consecutive stages
  on one line when `station_program` is enabled, and stop allocating table
  capacity to cross-line-only hops.
- **Registered/elastic router links** to go from 25 MHz to 50 MHz and to keep
  timing closed on longer lines (the unregistered critical path grows with line
  length; 2x4 and larger have not been re-timed).
- **Calibrate `lines` vs `matrix` on larger and non-power-of-two grids**, where
  the matrix router's per-port `LPM_DIVIDE` should dominate.
- **Measure fast-path speedup on silicon.** The JTAG round trip (~16 ms per
  trigger) hides cycle-level gains; a cycle counter in MMIO or a burst loader
  is needed to see them.
- Software-reference parity for `sub`/`min`/bitwise/shift on hardware goldens.

## Progress Update (2026-08-01)
Implemented this cycle (tagged pipeline occupancy + truthful scheduling):

- **Concurrent same-flow transactions are now implemented.** The coordinator
  slot index travels as an 8-bit internal transaction tag through control-plane
  dispatch, `wau_core_station`, direct fast-path handoffs, the data plane, and
  result matching. `host_in_ready` is therefore capacity-based instead of
  rejecting a flow id already in flight. Completed slots are reordered by
  acceptance sequence before reaching the host, so the host/MMIO ABI remains unchanged;
  `tb_wau_coordinator_multiissue.v` injects two different inputs for flow 1
  before either retires, plus flow 2, and observes three simultaneously busy
  cores with all three results correct.
- **Program concurrency no longer deletes work.** The scheduler now expands all
  `replicas × flows`; `max_parallel_flows` adds deterministic ordering-only
  edges between waves. Those edges do not pollute data-dependency hop metrics.
  Ready-node selection considers the earliest cycle an executable core can
  actually start, and schedule placement is restricted to the compiled
  primary/fallback pair the RTL can dispatch to. `prefer_balance` compilation
  deterministically promotes the least-loaded alternative to fallback.
- **The paradoxical headline demo was replaced by a measured 4x4 pipeline
  fixture.** `tools/wau-pipelines-viewer/examples/wau_4x4_pipeline_demo.json`
  uses four pinned row pipelines, direct core-to-core fast paths, 32 total
  program instances, and a 16-transaction window. Its real iverilog trace
  retires 32/32 inputs in 81 cycles, dispatches exactly eight operations on
  every one of the 16 cores, reaches eight busy cores concurrently, and records
  zero router stalls. The remaining gap from the offline plan's 16-operation
  peak stays visible as an honest station/highway cadence bottleneck.
- **Bottleneck reporting now quantifies whole-fabric use:** active cores,
  peak/average busy cores, and aggregate fabric utilization are derived from
  the RTL trace and shown beside the existing per-core ratios and stall data.

Still open:

- A nonlinear DAG is linearized for runtime execution; independent branch
  fan-out/join within one transaction remains a separate architecture feature.
  The new tags improve pipeline throughput across input transactions, not
  intra-transaction fan-out.
- `fit-config` still derives its automatic `max_in_flight` sweep ceiling from
  the number of declared flow ids. Teach its workload model to infer repeated
  same-flow stream depth from program replicas or an explicit throughput target;
  until then, use `--max-in-flight` when fitting a one-flow streaming workload.

## Progress Update (2026-07-28)
Implemented this cycle (per-core fast-path table slice):

- **Per-core static fast-path dispatch table** (`compiler.station_program`,
  default `enabled=false`, `table_bits` default `5` → 32 entries/core). Closes
  the gap the README's own demo recordings showed: previously every single
  stage of every flow, without exception, round-tripped `wau_coordinator` —
  dispatch, cross the mesh, execute, cross back, get matched, dispatch the
  next stage — one packet leaving the coordinator per clock, system-wide, no
  matter how many cores sat idle in the meantime. When enabled, a core
  finishing a non-final stage looks up its own local table (derived at
  generate time from the already-compiled placement,
  `compiler.build_fast_path_tables` — built from `CompiledProject`, never
  from `SchedulePlan`, since the runtime dispatch path only ever chooses
  between a stage's `primary_core`/`fallback_core`) and, on a hit, hands its
  result **directly to the next stage's core** over the data plane's local
  port, never touching the coordinator for that hop.
- **The "concurrence ID"** (`FastPathHop.concurrence_id`) is the deterministic
  per-core ordinal `build_fast_path_tables` assigns to each distinct
  `(flow_id, stage_index)` pair a core produces — it bounds and reports the
  `2**table_bits` capacity (published in `wau_program.json`'s new
  `station_program` section); the RTL lookup itself is a
  `case ((flow_id, stage_id))`-keyed function (`_core_fast_path_lookup_function`,
  same idiom as the existing `_stage_case_entries`), not a literal indexed ROM.
- **Always safe, even at capacity or across topology boundaries.** A
  `(flow_id, stage_index)` pair that does not fit a core's table is recorded
  in `overflowed_keys` and simply keeps using the legacy coordinator path —
  no correctness risk, just no speedup. The same outcome covers a fast-path
  hop whose destination sits on a different highway line under the default
  `lines` topology (there is no hub-to-hub bridge, only hub-to-coordinator):
  it is safely absorbed by a **deliberately relaxed** coordinator result
  match (`result_pkt_stage_id >= slot_stage[ri]`, dropping the `src_core`
  conjunct — a strict superset of the old exact match, byte-identical
  whenever the table is empty) and the next stage is re-dispatched normally.
  Under `chain`/`matrix`, `_fast_path_excluded_destinations` unconditionally
  excludes the one core index the coordinator shares a physical port with,
  so a fast-path packet can never be misrouted there in the first place.
- **`device.enable_runtime_auto_adapt`** now actually reaches the generated
  RTL — previously validated by `config.py` but never read by
  `verilog_emit.py` — driving `wau_coordinator`'s `enable_auto_adapt` *reset*
  value (`WAU_DEFAULT_AUTO_ADAPT`), and its default flipped to `false`
  ("disable in-circuit schedulers unless strictly needed"). Still
  live-toggleable over MMIO CTRL bit 1 exactly as before; every tracked
  config that relied on the old always-on behavior sets the key explicitly,
  so no recorded benchmark/board number is affected.
- **Viewer support**: the trace format (`tb_generator.py`, mirroring
  `_render_top`'s widened data-plane payload exactly) now carries
  `ddeliv_fastpath`/`ddeliv_next_stage`/`ddeliv_next_op`, parsed by
  `trace_parser.py` and rendered by `graph_view.py` as a visually distinct
  amber "fast-path hop" packet track (reusing the highway-call color) instead
  of the plain "result over data mesh" one. New demo GIF
  (`wau_fast_path_demo.gif`); the two existing README GIFs were re-recorded
  to confirm no visual regression from the trace-format widening.
- **Fixed, in passing**: `wau_viewer --headless` used without `--record`
  (e.g. with only `--dump-trace`) silently fell through to the interactive
  Qt path and opened a real, blocking window — the opposite of what
  `--headless` promises. It now always short-circuits before any
  `QApplication`/`app.exec()`, and the legitimate `--headless --record` path
  forces Qt's `offscreen` platform plugin rather than relying on a
  `show()`-then-`hide()` trick that does not reliably hide the window on
  every platform/Qt version. See the pitfall entry for the failure mode this
  closes.

Verification: the full existing RTL/Python suite (`tests/python`,
`./scripts/run_iverilog_tests.sh` across `lines`/`chain`/`matrix`,
`scripts/run_randomized_stress.py --count 25`,
`./scripts/run_cw_example_benchmark.sh`) passes unchanged with the feature at
its default (`enabled=false`) — including byte-identical `tb_wau_top_demo`
timing and an unchanged CW benchmark scoreboard/latency/makespan. Three new
tracked configs (`wau_station_program_demo.json`,
`wau_station_program_demo_disabled.json`,
`wau_station_program_overflow_demo.json`) and three new dedicated
testbenches prove the feature itself: `tb_wau_core_fast_path_overlap.v`
(measured 15 vs. 17 cycles for two independent 3-stage flows, plus a
cross-line hop that resolves correctly with no speedup),
`tb_wau_station_program_degenerate.v` (disabled reproduces the legacy timing
exactly), and `tb_wau_station_program_overflow.v` (a capacity-overflowed flow
still resolves correctly).

Follow-ups this opens:

- `build_fast_path_tables` does not yet avoid allocating table capacity to a
  hop whose destination is on a different highway line under `lines` —
  harmless (see above) but wasteful, since that entry can never actually
  deliver a speedup. A line-aware capacity check would free that slot for a
  hop that can.
- Sweep `station_program.{enabled,table_bits}` as a new `fit-config`/
  `arch_search.py` `CandidateKnobs` dimension, following the
  `max_in_flight=None` pattern so `arch-search`'s frozen byte-identity is
  untouched.
- A `@wau` pragma in `cw_compiler.py` to toggle the fast path per-kernel from
  a `.cw` source directly, rather than only via the JSON config.
- True multi-consumer DAG fan-out — one result feeding two independent
  downstream branches at the value level, rather than the strict
  single-accumulator chain the whole coordinator/fast-path model assumes
  today — is a materially larger, separate undertaking (it would touch the
  accumulator execution model, `cw_reference.py`, and every DAG-consuming
  test) and was explicitly kept out of scope for this cycle.
- No DE0-Nano board run yet exercises the fast-path table; treat its
  measured speedup as simulator-only until a board benchmark confirms it
  under real timing.

## Progress Update (2026-07-27)
Implemented this cycle (highway fabric slice):

- **Single-dimension highway is now the default** (`device.highway.topology`,
  default `linear`). Each layer's cores form one 1-D highway walked in
  core-index order — the last core of a row is the previous hop of the first
  core of the next row — so `wau_highway_router` keeps `LOCAL`/`PREV`/`NEXT`
  (plus `UP`/`DOWN` for layered grids): 5 ports instead of 7, and `N-1` links
  per layer instead of `2N - GRID_X - GRID_Y`. Routing collapses to comparing
  the destination index against the router's own, which removes the
  `dst_core % GRID_X` / `dst_core / GRID_X` arithmetic entirely — and with it
  the per-port `LPM_DIVIDE` that made a non-power-of-two `GRID_X` blow the LE
  budget. The full mesh remains available as `topology: "matrix"` for kernels
  that need the cross-section, with
  `src/python/configs/wau_matrix_highway_demo.json` tracked and the whole
  fabric testbench suite re-run against it by `run_iverilog_tests.sh`.
- **Highway contracting bus** (`wau_highway_contract.v`,
  `device.highway.contract_bus`, default on). One core slot is offered per
  clock; on its own slot a core answers with either a bare request bit
  (`pong`) or an 18-bit contract word `{repeats, words, mode}` stating **how**
  (`pong`/`burst`/`stream`/`reserve`), **how much** and **how many times** it
  intends to transmit. While a contract is in force the highway admits only its
  holder, so a contracted transfer neither interleaves with other cores' traffic
  nor re-arbitrates for its slot per beat. It is deliberately **non-blocking
  when idle** (an uncontended highway admits everyone, adding no latency) and
  bounded twice — by beat count and by `contract_lease_cycles` — with immediate
  release of a quiet holder, so it can never wedge the fabric.
- **Both contract drivers wired**: the real-time one (`data_contract_req` =
  `core_result_valid`) and the programmed one — a per-core contract word
  derived from the offline `SchedulePlan` (`words` = longest single-flow run on
  that core, `repeats` = distinct flows placed on it) and emitted into
  `wau_top`. This is the first path by which the offline schedule reaches the
  generated RTL directly.
- **Viewer highway scheme**: the graph view now draws the topology actually
  emitted (chain or mesh) plus a contract-bus rail with one numbered tick per
  core slot, a stub tapping each core onto it, and a sliding offered-slot
  marker. The stub answers "when does a core call a highway" — dim, dashed
  while requesting, amber on the cycle it calls from its own slot, solid red
  while it holds the highway under contract. All of it is parsed from new
  `HWY` / `hwy_req` / `hwy_call` / `hwy_hold` trace records, never inferred.
- **Observability**: `obs_total_contract_grant_count` / `_hold_cycles` /
  `_defer_count` on `wau_top`, readable at the additive MMIO addresses
  `0x18`–`0x1A`. The published register map is otherwise untouched.

Verification: both benchmark gates hold `scoreboard_pass_ratio == 1.0` with
**unchanged per-case exec latencies and makespan** versus the previous
`matrix`-fabric reference (`example-program.cw` 58–70 cycles, makespan 42;
`mesh_stress.cw` unchanged), and the full RTL suite passes against both
topologies.

Follow-ups this opens:

- Board-calibrate the linear topology's area saving through Quartus — the LE
  reduction is currently argued from port/link counts and verified only in
  `iverilog`. Until then it must not be reported as measured.
- Demonstrate the contract bus under genuine highway contention; on the current
  demo kernels the highway is rarely contended, so the exclusivity path is
  exercised by `tb_wau_highway_contract.v` rather than by the benchmark gate.
  A contention-shaped stress kernel would make its effect measurable.
- Make the transfer-hop model topology-aware. `_coord_distance` and the
  `dependency_edges_v1` metric still use Manhattan distance, which is the true
  hop count only on a `matrix` highway. Blocked on `arch-search`'s byte-frozen
  output, which ranks on that metric — needs a versioned successor metric
  (`dependency_edges_v2`) rather than an in-place change.
- Consider giving the coordinator a contract of its own if the control plane
  ever gains a second injector.

## Progress Update (2026-07-16)
Implemented this cycle (pipelines-viewer simulator + visualization slice):
- **Ad-hoc circuit preparation inside the viewer** (`wau_viewer/prepare.py`):
  `--config <config.json>` or `--cw <kernel.cw>` now compiles the program and
  emits fresh RTL through subprocess calls to the real
  `waugen compile-cw`/`waugen generate` chain (never re-implementing lowering),
  then simulates that exact circuit with iverilog. Default `.cw` base config is
  the demo-independent `wau_cw_fit_base.json`; artifacts land in git-ignored
  `.build/viewer/<name>/`. The simulator also discovers extra generated
  `wau_*.v` modules dynamically (board wrappers/MMIO glue excluded) so future
  emitted module variants simulate without a viewer manifest update.
- **Stress stimulus for concurrency** (`--stress N --stress-seed S`):
  seeded random operand packets with round-robin-interleaved flow ids —
  consecutive packets always target different flows, which is what lets the
  multi-issue coordinator keep several flows in flight so mesh-level
  concurrency is actually exercised and visible.
- **Phased slow-motion animation** (closes the 2026-06-01 viewer follow-ups
  "per-router hop-by-hop path animation" and "overlaying the operation applied
  at each transform"): each cycle renders as dispatch → execute → result
  phases; operand/result packets travel hop-by-hop along the same
  dimension-order (X-first) route as the generated `wau_highway_router`
  (mirrored by `model.manhattan_route`, unit-tested against neighbor steps),
  the applied operation flashes on the core (`mul(62, #3)`), results pop where
  they land, host outputs drop toward a host lane, and concurrent packets ride
  offset parallel lanes. Playback is paced in seconds-per-cycle (0.2–4 s) by a
  deterministic `advance(t)` progress clock, so slowing down stretches the
  motion instead of freezing frames, and headless recordings replay the exact
  same frames as live playback.
- **Concurrency HUD** in-scene (busy cores, packets in flight, peak parallel
  ops, mesh hops/stalls) so recordings/GIFs show how efficiently a program
  uses the fabric.
- **GIF export** with ffmpeg-palette or pure-Pillow fallback; the README demo
  GIF was regenerated from a `--config examples/wau_3x3_demo.json --stress 6`
  run (56 traced cycles, 21 data-plane deliveries animated).
- New Qt-free coverage in `tests/python/test_viewer_sim_prep.py` (route
  reconstruction, stress-stimulus determinism/interleaving, RTL source
  discovery, end-to-end config→RTL preparation).
- Still open: per-router queue/backpressure occupancy visualization, 3D
  (`grid.z`) layer rendering in the viewer, and GUI rendering remains
  unverified in CI (no PySide6 in the headless environment).

## Progress Update (2026-07-13)
Implemented this cycle:
- Added a fit-only `profiled` operation distribution that derives the exact
  operation set scheduled onto every core. Generated RTL now passes `CORE_INDEX`
  through core/station/ALU and constant-gates opcode implementations, allowing
  Quartus to remove unused per-core arithmetic components. `--candidate-id`
  emits any evaluated candidate for controlled physical sweeps; legacy
  `arch-search` output remains unchanged.
- Rebuilt the formerly failing `CWs/example-program.cw` 2x4 image with Quartus
  Lite 25.1: 21,478/22,320 LEs (96%), 12/132 multiplier elements, positive
  constrained-clock setup slack, and 1032/1032 live cases at 95.4 ops/s with
  zero stalls. The runner now aborts on the first watchdog expiry and labels it
  `circuit_hang`; timeouts are never benchmark throughput.
- Added a conservative /16 WAU/JTAG clock profile (3.125 MHz) while the mesh has
  long combinational ready paths. Quartus still reports a combinational router
  loop; registered/elastic links are the next circuit fix and are required
  before restoring a faster clock.
- Simulator fit for `mesh_stress.cw` recommends a profiled 2x3 architecture
  (43-cycle makespan); RTL simulation passed 8/8. Its Quartus fit was stopped
  after an unusually long active placement search, so it is not claimed as a
  board result.
- The DE0-Nano's 32 MB external SDRAM remains inactive, not an implemented
  cache. Future work is an SDRAM controller plus measured cache hierarchy;
  current station caches are 1..32 register entries.

## Progress Update (2026-07-11)
Implemented this cycle:
- **`fit-config` co-sweeps `coordinator.max_in_flight`** (2026-07-07 follow-up
  "co-sweep `coordinator.max_in_flight` inside `fit-config`, currently fixed by
  the compiled flow"). The fit finder now varies the coordinator in-flight depth
  as a fourth candidate axis alongside grid shape / op distribution / memory
  split. Every in-flight slot costs LUTs in `wau_resource_model_v1`, but the
  depth only buys makespan when independent flows overlap, so the swept depths
  are workload-bounded (`_fit_max_in_flight_values`): a **single-flow** workload
  collapses to depth `1` (cycle-identical there, so higher depths would only
  burn LUTs), while multi-flow workloads try `1`, powers of two, the base value,
  and the flow-count ceiling (clamped to the `[1,16]` schema range). Because the
  ranker's LUT tiebreaker follows makespan/hops, it keeps the cheapest depth
  that doesn't cost makespan — e.g. on the 4-flow `wau_example_pogram_compiled`
  workload the `mif1` variants outrank the equal-makespan `mif2`/`mif4` variants
  by ~2% fewer estimated LUTs. `--max-in-flight 1,2,4` forces the set; the swept
  depths are reported as `max_in_flight_swept` and encoded per candidate as a
  `_mif<N>` id suffix (round-tripped by `emit_fit_config`).
  - Kept **additive**: `CandidateKnobs.max_in_flight` defaults to `None`
    (leaves `coordinator.max_in_flight` untouched, no `_mif` suffix, no knobs
    key), so `arch-search` reports stay byte-identical — verified against the
    pre-change output and guarded by
    `tests/python/test_arch_search.py::ArchSearchReportTests.test_arch_search_never_sweeps_max_in_flight`.
    On `mesh_stress.cw` the efficient recommendation is unchanged (`2x2`, the
    empirically validated board ceiling) and the candidate count is identical
    (single flow ⇒ one depth).
  - New coverage: `FitMaxInFlightSweepTests` (depth bounds, reported swept set,
    lower-depth-never-costs-more-LUTs monotonicity, explicit override, emit
    round-trip) plus two CLI tests (`--max-in-flight` override + invalid-value
    rejection). Full Python suite: 112 tests pass (was 104).

## Progress Update (2026-07-07)
Implemented this cycle (DE0-NANO real-board testing support):
- **Grid-scaling fit search** (`waugen fit-config` + `waugen.arch_search.run_fit_search`):
  addresses the 2026-07-03 follow-up "widen the disposition axis beyond
  same-core-count reshapes (scaled grids bounded by device capacity)". Unlike
  `arch-search` (which reshapes a *fixed* core count), the fit finder sweeps
  every grid shape from `1x1` up to a device budget (`--max-grid`, default
  `2x4` — the empirical DE0-NANO CW ceiling), compiles+schedules each through
  the real `compile_project -> build_schedule` simulator, filters to the ones
  that fit (`fits_device`, `--lut-budget`, `--max-utilization`), and recommends
  both a **best-performance** config and an **efficient/knee** config (fewest
  cores within `--tolerance` of the best makespan) so users synthesize only as
  many cores as the workload needs. On `mesh_stress.cw` it recommends a `2x2`
  efficient grid, matching the empirically validated board ceiling. Emits a
  ready-to-build config and the exact `build_cw_stress.ps1` command. Additive:
  `run_arch_search` is unchanged and byte-identical. Convenience entry point:
  `scripts/find_best_wau_config.py`.
- **Ad-hoc hardware-stress kernel** `CWs/stress/mesh_stress.cw`: a lean but
  genuine Conv2D+bias+residual+ReLU kernel purpose-built to saturate the mesh
  on small grids (8 lanes, recurrence hint pinned to its 32 cap, all
  data-movement paths active, throughput-optimized pragmas). Lowers to a
  47-node flow (vs the compiler-oriented `example-program.cw`'s 17 at lane 2)
  and executes at `exec_latency_cycles_avg=179.25` with
  `scoreboard_pass_ratio=1.0`. It is now the default kernel for the board
  CW-stress workflow (`build_cw_stress.ps1`) and has its own tracked simulator
  benchmark via `scripts/run_cw_stress_benchmark.sh`
  (`benchmarks/mesh_stress_benchmark.txt`). `example-program.cw` remains the
  compiler-oriented reference and keeps the CI-gated
  `benchmarks/example_pogram_benchmark.txt` (still `68.00`, scoreboard 1.0).
- **Live DE0-NANO bring-up of the stress kernel**: `mesh_stress.cw` was
  synthesized and run on the board at 2x2 (`10,268 / 22,320` LEs, 46%), passing
  `1032/1032` random and `520/520` real-MNIST triggers bit-exact against
  `waugen.cw_reference`, at ~1.7x the example image's per-case mesh traffic
  (~120 vs ~70 hops/case) and zero stalls. Report:
  `benchmarks/de0_nano_mesh_stress_benchmark.txt`. Two fixes were required:
  (1) Quartus Prime **Standard 25.1**'s 30-day evaluation is still expired
  (`Error 292037`), so synthesis used the free **Lite 23.1** fallback; and
  (2) `build_cw_stress.ps1` / `program.ps1` / `server.ps1` aborted under
  `$ErrorActionPreference=Stop` on Quartus 25.1's benign `TBBmalloc` startup
  stderr — the native Quartus calls now relax the preference and check the real
  exit code, so a licensed 25.1 can run the flow. CLOCK_50 setup timing still
  does not close (empirical room-temperature validation); registered/elastic
  mesh timing cuts remain the next hardware-closing slice.
- **Real dataset for data-exchange testing**: `scripts/fetch_dataset.py`
  (+ `.ps1`) downloads MNIST on demand from the CVDF mirror into a git-ignored
  `datasets/` directory (skip-if-present, magic-number/count verified). The
  DE0-NANO CW stress runner (`run_cw_stress_benchmark.py`) gained an optional
  `--mnist-images` operand source so live board runs can stream real,
  spatially-correlated pixel operands instead of only random data; correctness
  is still checked against `waugen.cw_reference`.
- **`.cw` consolidation**: every real `.cw` program moved under a top-level
  `CWs/` folder (`CWs/example-program.cw`, `CWs/basic_arithmetic.cw`,
  `CWs/samples/{nn,types}/*.cw`, `CWs/stress/mesh_stress.cw`); tests, docs,
  scripts, and the demo updated. Historical board reports and dated ROADMAP
  entries keep their original paths as run-time records.
- Follow-ups: co-sweep `lane_parallelism` inside `fit-config` (still fixed by
  the compiled flow — `coordinator.max_in_flight` co-sweep landed 2026-07-11,
  see below); calibrate the fit resource model against real DE0-NANO synthesis
  so the LUT budget maps to measured LEs; feed board-measured stress-kernel
  scores back into the ranking.

## Progress Update (2026-07-06)
Implemented this cycle:
- First 3D waterfall-generator slice: `device.grid.z` is now a validated
  optional dimension (default `1`), and all `Coord` fields accept optional
  `z` (default `0`). Compiler placement, capability constraints, CW/basic
  lowering entry points, scheduler core indexing, schedule JSON, program JSON,
  and `dependency_edges_v1` transfer-hop metrics now use
  `z * grid_x * grid_y + y * grid_x + x` indexing and 3D Manhattan distance.
- Generated RTL now emits `WAU_GRID_Z`, creates layered top-level core
  instances, and extends `wau_highway_router`/`wau_highway_mesh` with vertical
  `up/down` valid/ready links between layers. Existing 2D configs stay
  byte-compatible in behavior with `grid.z=1`.
- Architecture search now preserves total core count across `(x,y,z)` factor
  triples and carries `grid_z` through candidate IDs, resource/DRAM estimates,
  placement stripping, and capability specialization.
- Added `src/python/configs/wau_3d_demo.json`, Python coverage in
  `tests/python/test_3d_grid.py`, and RTL vertical-routing coverage in
  `tests/rtl/tb_wau_highway_mesh_3d.v` wired into
  `scripts/run_iverilog_tests.sh`. The 3D path is currently simulator-verified
  with Icarus Verilog; DE0-NANO board calibration for layered designs remains
  future work.
- Added a first tracked real-data DE0-NANO board benchmark for the classic 2D
  WAU. The demo config now includes flow 4, `iris_morphology_score`, a 10-stage
  fixed-point morphology program over the UCI Iris dataset copy at
  `demo/de0-nano/basic-example/host/data/iris_sepal_petal_tenths.csv`, plus a
  dedicated host runner `run_iris_stats_benchmark.py` / `run_iris_stats.ps1`
  that validates every board output against a host-side reference mirroring the
  staged flow exactly and records per-label distributions plus observability
  deltas.
- Built and programmed the regenerated DE0-NANO 2D board flow with Quartus
  23.1std at `C:\intelFPGA_lite\23.1std` on 2026-07-06 because the newer local
  Quartus Standard 25.1 install at `C:\altera_standard\25.1std` could not
  compile after its evaluation expired. The hardware build fit at
  9,616 / 22,320 logic elements and 24 / 132 9-bit multipliers, then passed
  two live 150-row board runs at 150/150 each (`300/300` aggregate) with
  79.3-80.7 ops/s end-to-end JTAG throughput and stable observability
  (`5,700` hops, `0` stalls, `2,700` forwards, `3,000` local deliveries per
  run). The tracked report lives in
  `benchmarks/de0_nano_iris_stats_benchmark.txt`.
- Added a second tracked DE0-NANO board benchmark for the repository's
  `docs/example-program.cw` kernel, using the classic 2D WAU and a new
  board-specific `build_cw_stress.ps1` / `run_cw_stress.ps1` workflow that
  compiles the heavier CW flow into the board wrapper, validates every result
  against `waugen.cw_reference`, and records the real hardware ceiling. On
  2026-07-06 the largest working image was `2x2`, which fit at
  `10,372 / 22,320` logic elements and passed `1032/1032` live cases
  (`8` golden + `1024` seeded random) at `88.3` ops/s with `72,240` mesh hops.
  Larger grids established the current board limit for this workload:
  `2x4` fit at `22,166 / 22,320` logic elements (99%) but timed out all
  `8/8` golden cases on hardware, while `4x4` and `2x5` failed fit outright.
  The tracked report lives in `benchmarks/de0_nano_cw_stress_benchmark.txt`.
- TimeQuest still does not close `CLOCK_50` for that 23.1 bitstream
  (setup slack `-29.585 ns` slow 0 C, `-11.578 ns` fast 0 C), so the current
  board result is empirical room-temperature validation rather than signoff.
  The next hardware-closing slice remains registered/elastic mesh timing cuts
  or a slower board-clock profile so real-data benchmarking and timing closure
  converge onto the same artifact.

## Progress Update (2026-07-03)
Implemented this cycle:
- Near-Term Target 5 first slice (architecture-search report): new
  `waugen arch-search` CLI + `waugen.arch_search` module producing a ranked,
  machine-readable synthesis-candidate report for a workload config across
  the four required axes: core disposition (initially all 2D grid factor-pair
  reshapes at the base core count; extended to 3D factor triples on
  2026-07-06), operation distribution (uniform vs heavy-op
  specialization onto a column/half-grid via `compiler.core_capabilities`),
  on-chip memory split (`local_heavy`/`balanced`/`shared_heavy` local/global
  RAM depth + station-cache sizing), and external-DRAM reliance
  (`dram_offload` split with estimated DRAM traffic).
  - Performance numbers are real: every candidate is compiled and scheduled
    through `compile_project -> build_schedule` (placement pins stripped so
    architectures re-derive placement and compare apples-to-apples);
    makespan, `dependency_edges_v1` transfer hops, and fallback ratio come
    from the actual scheduler.
  - Area/BRAM/DSP figures use the versioned `wau_resource_model_v1`
    estimator (per-core ALU op-mix costs, station cache, two router planes,
    multi-issue coordinator, MMIO glue) checked against new datasheet-level
    capacity metadata (`logic_cells`/`bram_kbits`/`dsp_blocks`) added to the
    device presets; DRAM traffic uses `dram_model_v1`; ranking is
    `arch_search_rank_v1` (feasible, makespan, hops, DRAM bytes, peak
    utilization, LUTs). Reports are deterministic byte-for-byte.
  - On the tuned CW workload (`wau_example_pogram_compiled.json`) the search
    reports a 3x4 grid with heavy ops specialized onto one column matching
    the 42-cycle makespan at fewer dependency hops (130) and ~26% lower
    estimated LUTs than the uniform baseline shape.
  - `config.load_config_obj` now loads validated configs from in-memory
    payloads (same semantics as `load_config`) so the search avoids file
    round-trips; `tests/python/test_arch_search.py` covers determinism,
    ranking-key ordering, placement stripping/entry clamping, capability
    restriction shape, memory-split estimate relations, and the CLI path.
  - Follow-ups: calibrate the resource model against real synthesis results
    per device preset, feed board-measured scores back into the ranking, and
    widen the disposition axis beyond same-core-count reshapes (scaled grids
    bounded by device capacity).

## Progress Update (2026-07-01)
Implemented this cycle:
- DevX/library split slice: introduced `thirds/veribuilder` as a standalone-ready
  Python package for dynamic Verilog project construction. The library owns
  generated file manifests, feature-gated project variants, lightweight
  `{{ parameter }}` rendering, Verilog headers, and deterministic file emission.
  `waugen.verilog_emit` now delegates artifact assembly to this package while
  keeping WAU-specific RTL rendering in the WAU generator.

Future work:
- Promote `thirds/veribuilder` into its own repository/package release once the
  API has covered at least one more non-WAU generator use case. Keep WAU using
  the vendored path or an installed package during the transition.

## Progress Update (2026-05-18)
Implemented this cycle:
- Phase 1 slice: explicit highway routing RTL (`wau_highway_router`, `wau_neighbor_forward`, `wau_highway_mesh`) integrated into generated top-level.
- Phase 1 slice: coordinator migrated to packetized dispatch/result channels over separated control/data planes.
- Phase 5 slice: station cache upgraded from single-entry signature to multi-entry tag/value cache with hit-based reuse.
- Phase 3 slice: added dedicated RTL mesh forwarding/backpressure test and randomized multi-flow scheduler stress test + report script.
- Phase 4 slice: added generated DE0-NANO board wrapper (`wau_de0_nano_top.v`) with clock/reset/IO integration scaffold.
- CW benchmark workflow slice: `run_cw_example_benchmark.sh` now executes compile/validate/generate/RTL execution checks and writes persistent latest reference log.
- CW autotuning slice: benchmark script supports tuning sweeps (`TUNE_MODE=1`) and persists best-run + full sweep summary.
- CW benchmark stability slice: benchmark script supports repeated multi-run mode (`MULTI_RUNS=<N>`) with median/p95 latency statistics and persisted summary log.
- CW regression-gate slice: benchmark script supports regression-check mode (`REGRESSION_CHECK=1`) with configurable latency/makespan/wall-time thresholds.
- CW benchmark observability slice: benchmark logs now emit placement-quality metrics (fallback ratio, per-flow fallback ratio, estimated transfer hops, critical-path tail).
- CW benchmark CI sidecar slice: latest/best/history machine-readable JSON sidecars are persisted for trend analysis.
- CW compiler slice: `.cw` integer constant parsing now accepts typed declarations such as `int32 K = 3;`, keeping the example kernel parser/compiler path coherent with the documented syntax.
- CW syntax slice: `.cw` pragma support for lane tuning (`// @wau lane_parallelism=<N>`), with CLI override precedence.
- CW syntax slice: added structured pragma parsing with deterministic line-located diagnostics; new pragmas `@wau max_in_flight=<N>` and `@wau preferred_dtype=<name>` are now supported with CLI override precedence and parser test coverage.
- CW syntax slice: added structured tuning/placement pragmas `@wau placement_policy=<locality|balance>`, `@wau lowering_profile=<reference|latency_optimized|throughput_optimized>`, `@wau program_priority=<N>`, and `@wau program_load_balance=<least_busy|round_robin>`.
- CW lowering slice: lane parallelism is now capped by declared workers/output-channel block/device capacity, and lowering profiles now emit materially different locality/balance candidate sets instead of only changing lane count.
- CW benchmark observability slice: benchmark logs now emit stress-latency percentiles (`p50`, `p95`) plus bottleneck summaries (`busiest_core`, core issue hotspots, node latency hotspots, dependency hotspots).
- CW autotune slice: default tuning moved from a fixed exhaustive 3-knob sweep to a staged coordinate search across topology, program policy, and scheduler policy knobs to keep search cost bounded while widening the architecture space explored.
- CW benchmark tuning update: staged autotune on 2026-05-17 UTC selected `lane=2`, `placement=balance`, `profile=throughput_optimized`, `priority=4`, `replicas=2`, `max_parallel=1`, `max_in_flight=2`, `load_balance=least_busy`, `scheduler_policy=weighted_fair`, reaching `exec_latency_cycles_avg=68.00`, `exec_latency_cycles_p95=70.00`, `makespan=42`, `fallback_ratio=0.2899`, `estimated_transfer_hops_total=54`.
- CW stability update: a 5-run stability pass on 2026-05-17 UTC held `exec_latency_cycles_median=68.00` and `exec_latency_cycles_p95=68.00` with all 5 runs passing.

## Progress Update (2026-05-22)
Implemented this cycle:
- Track B slice: CW lowering is now capability-aware. `merge_cw_into_config` reads
  `compiler.core_capabilities` from the base config and prunes candidate cores whose
  op/dtype capability set excludes the lowered node's op or dtype, scanning further
  in the grid only when the natural sequence has no compatible core. `cw_hints` now
  reports `capability_filter_active` and `capability_restricted_cores` so autotune
  reports can attribute placement decisions to capability constraints.
- Track E slice: CW execution testbench now validates output values, not timing
  shape alone. The benchmark script computes per-case expected outputs through a
  new `waugen.cw_reference` software model (one pass over the flow's linear stages,
  mirroring the coordinator state machine) and embeds them in the SV testbench so
  `host_out_value !== expected` triggers `$fatal`. Run logs and JSON sidecars now
  carry `expected_value`, `scoreboard_total`, `scoreboard_matches`, and
  `scoreboard_pass_ratio` for CI consumption.
- Re-validated the autotuned config (`lane=2`, `placement=balance`,
  `profile=throughput_optimized`, `priority=4`, `replicas=2`, `max_parallel=1`,
  `max_in_flight=2`, `load_balance=least_busy`, `scheduler_policy=weighted_fair`)
  on 2026-05-22 UTC: `exec_latency_cycles_avg=68.00`, makespan=42, scoreboard
  pass ratio=1.0 over 8 deterministic cases. A 3-run multi-run pass held
  `exec_latency_cycles_median=68.00` / `exec_latency_cycles_p95=68.00`.
- Phase 4 / Track D slice: introduced `wau_host_mmio`, a 32-bit memory-mapped
  control/status register file (CTRL/STATUS/FLOW_ID/IN_A/IN_B/TRIGGER/OUT_FLOW/
  OUT_VAL/HOPS/STALLS/FORWARDS/DELIVRD/CACHE_H/CACHE_L). The DE0-NANO board
  wrapper now goes through MMIO and exposes an `ext_mmio_*` bus, while still
  driving demo packets from KEY[1]/SW[3:0] via an on-chip sequencer. A new
  `tb_wau_host_mmio` testbench covers the register map, scoreboard counters,
  and output-pending semantics.
- Phase 5 slice (station cache): added `compiler.station_cache.{entries,
  replacement_policy}` config knobs (defaults `entries=4`, `policy=fifo`).
  `wau_core_station` now supports a 32-entry-max configurable cache with a
  selectable LRU policy that updates `cache_age` on hit/refill, in addition
  to the existing FIFO round-robin. New `WAU_STATION_CACHE_ENTRIES`/
  `WAU_STATION_CACHE_POLICY_*` macros flow through `wau_defs.vh`.
- Phase 1+3 slice (observability counters): `wau_highway_router` emits
  `hop_count`, `stall_count`, `local_delivered_count`, and `forward_count`
  per node, the mesh aggregates per-router buses, and `wau_top` exposes
  `obs_total_*` totals across both control and data planes plus per-core
  cache hit/lookup counts. Counters are wired into `wau_host_mmio` so host
  software can poll them between benchmark runs.
- Track C / D slice (program tuning + stress): new
  `tests/python/test_program_stress.py` sweeps a 96-cell matrix of
  priority/replicas/max_parallel/load_balance/scheduler_policy combinations,
  plus targeted checks for strict_priority ordering, round-robin coverage,
  station-cache policy switching, and replica monotonicity. The randomized
  stress script also randomises `compiler.station_cache.{entries,
  replacement_policy}` and reports `fallback_instruction_ratio`.
- DevX slice: added `.github/workflows/ci.yml` running python tests +
  randomized stress + iverilog tests + autotuned CW benchmark on every push
  and PR, uploading benchmark logs, scoreboard JSON, randomized-stress JSON,
  and generated RTL as workflow artifacts (30-day retention).

## Progress Update (2026-06-14)
Implemented this cycle:
- Track C slice: aligned the scheduler locality target and benchmark transfer-hop
  metric. Runtime nodes now retain true data-dependency edges separately from
  ordering-only constraints; locality scoring ignores serialization edges, and
  `wau_schedule.json` exports stable runtime-node/dependency keys plus
  dependency-edge Manhattan hop total, edge count, average, and unresolved-edge
  count. The CW benchmark consumes those scheduler metrics directly instead of
  reconstructing a stage-order adjacency proxy. A branched-DAG regression test
  proves the reported value follows fan-in dependencies rather than issue order.
- The metric is explicitly versioned as `dependency_edges_v1`. The prior tuned
  benchmark's value of 54 was produced by the retired stage-adjacency proxy;
  deterministic regeneration of that same 42-cycle/69-instruction config
  reports 104 hops across 105 dependency edges with the new definition.
- Scheduler determinism hardening: replica ties now include explicit
  `program_replica` and runtime-node-key tiebreakers. This removes cross-process
  placement drift caused by Python hash/set iteration order; a subprocess test
  compares complete schedules across multiple `PYTHONHASHSEED` values.
- On `wau_2d_multiprogram_demo`, `locality_bias=1.0` now reduces
  `dependency_edges_v1` from 29 to 23 hops at the same 8-cycle makespan.
- Track D/E replay slice: `run_cw_example_benchmark.sh` now accepts
  `REPLAY_MODE=best|stage-winners|best-and-stage-winners|worst`. A tested
  `waugen.benchmark_replay` parser builds deterministic plans from the saved
  autotune summary, excludes failed candidates, converts saved `auto` knobs
  back to omitted overrides, and replays each candidate in isolated config/build
  paths. The persisted replay report compares expected/current latency,
  makespan, fallback ratio, and hops while labeling old versus current hop
  metric versions.

## Progress Update (2026-06-17)
Implemented this cycle:
- Track A slice: added a documented `.cw` language contract
  (`docs/cw-language.md`) covering lexical rules, top-level declarations, class
  members, statements, expressions, magic methods, WAU pragmas, and the narrower
  RTL-lowering template accepted by `compile-cw`.
- Track A tooling slice: added `waugen cw-lint`, a fast front-end validation
  command that parses `.cw` through `cw_lang`, validates `// @wau` pragma syntax
  and values, and can optionally enforce current `compile-cw` template
  compatibility with `--compile-template`. This gives host-side `.cw` programs
  and RTL-lowered kernels separate preflight paths without wiring `cw_lang.py`
  into RTL lowering.

## Progress Update (2026-06-01)
Implemented this cycle:
- Track A/B slice (real `.cw` front-end with class magic methods): added
  `src/python/waugen/cw_lang.py` — a from-scratch lexer → AST → recursive-descent
  parser → host-side tree-walking interpreter for the `.cw` language, independent
  of the regex/template RTL-lowering path in `cw_compiler.py`. It parses the full
  surface used by the repo's sample programs (verified: `example-program.cw`, the
  three `docs/samples/nn/*.cw`, and `basic_arithmetic.cw` all parse), including
  `class`/`space`, `alias`, `DRAM`, multi-dim arrays, C-style casts, and
  scientific-notation literals.
  - Headline feature: **classes with magic methods** executed at compile time —
    `__init__`, operator overloading (`__add__`/`__sub__`/`__mul__`/`__div__`/
    `__mod__`/`__eq__`/`__ne__`/`__lt__`/`__gt__`/`__le__`/`__ge__`/`__neg__`),
    conversion hooks (`__to_int__`, `__to_float__`, generic `__convert__`), and
    `__str__`. `Interpreter.convert(value, dtype)` is the toolchain hook for
    dynamic type-format conversion ("behaviour that shouldn't run on the WAU").
  - New `cw-eval` CLI subcommand runs `main()` or evaluates `--convert EXPR DTYPE`
    through the class magic methods; new sample `docs/samples/types/fixed_point.cw`
    (a Q8.8 fixed-point type) demonstrates it; `tests/python/test_cw_lang.py`
    covers lexer, parser (all repo samples), interpreter semantics (C integer
    division/÷0, arrays/`.count`, control flow), and the magic-method/conversion
    paths.
  - Follow-ups: connect `cw_lang` conversion magic methods to the lowering path so
    `compile-cw` can use user-defined type promotions during dtype selection;
    optionally execute small `.cw` kernels end-to-end as an additional reference
    oracle alongside `cw_reference.py`.
- Phase 1 / Phase 5 slice (multi-issue coordinator — parallel cores now used at
  runtime): redesigned the generated `wau_coordinator.v` from a strictly serial
  single-`accumulator` state machine (`ST_IDLE → ST_DISPATCH → ST_WAIT_RESULT`,
  one outstanding dispatch) into an N-slot multi-issue coordinator. It now keeps
  up to `coordinator.max_in_flight` **distinct** flows executing concurrently
  across the mesh: a dispatch arbiter issues one packet per cycle (preferring a
  slot whose chosen core is free), while many slots can be awaiting results at
  once, so independent flows overlap on different cores.
  - New `coordinator.max_in_flight` config knob (int `[1,16]`, default `4`)
    flows into a `WAU_COORD_MAX_IN_FLIGHT` macro and the coordinator's
    `MAX_IN_FLIGHT` localparam. `1` reproduces the legacy serial coordinator.
  - Correctness/timing preserved: per-flow semantics are the same linear
    accumulator chain, so a single in-flight flow is **cycle-identical** to the
    old design. `tb_wau_top_demo` finishes at the same time, the CW exec
    scoreboard still passes 1.0 with identical per-case latencies, and the
    unknown-flow-id drop behaviour is retained.
  - Result matching is by `flow_id + stage + src_core`; `host_in_ready` blocks a
    second copy of an already-in-flight flow id, keeping matching unambiguous
    **without** widening the dispatch/result packet format with a tag (no mesh/
    station/core interface change). Widening to a dispatch tag (to allow
    concurrent same-flow-id replicas) is a follow-up.
  - New directed RTL test `tests/rtl/tb_wau_coordinator_multiissue.v` injects two
    independent flows and asserts ≥2 cores are busy in the same cycle (observed:
    2), proving the mesh is used at runtime; new
    `tests/python/test_coordinator_config.py` guards the schema + emission.
- Diagnosis recorded: the emitted `wau_schedule.hex/json` are still artifacts
  only — no RTL consumes them. The multi-issue coordinator re-derives concurrency
  at runtime from in-flight slots rather than replaying the compiled schedule;
  feeding the compiled schedule (per-stage core assignments / ordering) into the
  coordinator is a larger follow-up.

## Progress Update (2026-05-31)
Implemented this cycle:
- Track C / Phase 5 slice (routing efficiency): added a routing-aware,
  locality-weighted core selection path to the scheduler. New
  `scheduler.locality_bias` knob (float `>= 0`, default `0.0`) turns the
  Manhattan distance between a node's data-producing dependency cores and each
  candidate core into a tiebreaker in `_select_core`. The earliest-free cycle
  stays the primary selection key, so locality never trades away
  latency/makespan; it only shrinks data movement among cores that become free
  at the same time. `build_schedule` now tracks the placed core per runtime
  node (`placed_core`) so dependency locations are known at selection time.
  - At introduction, default `0.0` reproduced the then-observed tuned baseline.
    The 2026-06-14 determinism hardening later canonicalized replica ties that
    had previously varied with Python hash order; makespan remains 42.
  - Enabling it cuts the estimated transfer-hop proxy on a contended workload
    (`wau_2d_multiprogram_demo`: 27 -> 22 hops, ~18.5%) at identical makespan.
  - New `tests/python/test_scheduler_locality.py` covers default-off baseline
    equivalence, no-makespan-inflation + hop reduction when enabled, determinism
    for a fixed bias, and rejection of negative bias.
- Historical note: benchmark logs produced before 2026-06-14 used a stage-order
  adjacency proxy. This was replaced by the versioned `dependency_edges_v1`
  metric so the report and scheduler locality target now agree.

## CW Compiler and Benchmark Next Steps (2026-05-18+)
Goal: move from reference-level CW lowering to deeper, reproducible, performance-oriented compilation and execution validation.

### Essential Goal: Closed-Loop Verilog + Real-Hardware Benchmarking
Scope:
- Make real-time benchmarking an essential workflow, not a developer-only manual tuning activity.
- Add a Verilog-native benchmark/control harness that can continuously inject workloads, capture latency/throughput/utilization counters, and apply updated schedules/programs without requiring full developer-driven restart/rebuild loops between each trial.
- Add an FPGA board execution path with ad hoc runtime remapping so the tuner can retarget program/core placement decisions on real hardware, measure the result immediately, and iterate automatically.
- Add closed-loop tuning for runtime program decisions:
  - flow/core mapping,
  - operation distribution across cores,
  - runtime parallelism / in-flight depth,
  - scheduler/load-balance policy,
  - adaptive/predictive reroute or locality heuristics,
  - local station/cache and in-circuit memory usage vs shared on-chip memory vs external DRAM traffic.
- Add closed-loop architecture exploration for synthesis-time WAU variants targeted at programmable FPGA users:
  - core-grid shape and physical disposition,
  - operation specialization/distribution across the fabric,
  - amount of lightweight vs predictive/adaptive control logic inside the design,
  - BRAM/LUTRAM/register usage per core vs shared memory pools,
  - external DRAM dependence,
  - highway/router path bandwidth and buffering depth,
  - area/fmax/power/performance tradeoffs across device presets.
- Ensure the same benchmark description can drive:
  - RTL simulation,
  - board-level execution on real FPGA hardware,
  - architecture search / synthesis candidate ranking.

Acceptance:
- A developer can launch a benchmark/tuning session that automatically replays workloads, updates mapping/program parameters, and reports ranked improvements without manual trial-and-error between each attempt.
- Real-hardware benchmark runs expose machine-readable counters and score deltas comparable to the Verilog/simulation path.
- Runtime tuning can improve an already loaded design without requiring full FPGA reflashing for each small mapping/schedule change.
- Architecture search produces a ranked synthesis report for FPGA deployments covering performance, resource use, and bandwidth/memory tradeoffs, so users can choose or synthesize the best WAU architecture for their workload.

### Track A: CW Syntax and Grammar Maturity
Scope:
- Formalize a minimal `.cw` grammar contract (token/statement rules) beyond regex-symbol presence checks. (supported: `cw_lang.py` is a real lexer + recursive-descent parser producing an AST, covering the full surface of the repo's sample `.cw` programs; `docs/cw-language.md` records the written grammar/pragma/template contract; `cw-lint` validates syntax/pragmas and optionally the current `compile-cw` template. Wiring the AST into RTL lowering remains intentionally out of scope under the current ownership boundary.)
- Add structured pragmas for compilation intent:
  - `@wau lane_parallelism=<N>` (already supported),
  - `@wau max_in_flight=<N>` (supported),
  - `@wau preferred_dtype=<name>` (supported),
  - `@wau placement_policy=<locality|balance>` (supported),
  - `@wau lowering_profile=<reference|latency_optimized|throughput_optimized>` (supported),
  - `@wau program_priority=<N>` (supported),
  - `@wau program_load_balance=<least_busy|round_robin>` (supported).
- Add parse diagnostics with line-aware errors and suggestion text. (partially supported: `cw_lang` and pragma/template lint failures include deterministic 1-based line locations where the failing construct is known; suggestion-style recovery remains open.)

Acceptance:
- Invalid syntax/pragma inputs produce deterministic, line-located errors. (supported for parser and pragma lint paths)
- New parser tests cover valid/invalid pragmas and backward compatibility with current `example-program.cw`. (supported, including `cw-lint --compile-template`)

### Track B: Deeper CW-to-Flow Lowering
Scope:
- Extend lowering from coarse node templates to phase-aware kernel decomposition:
  - explicit load/compute/store groups,
  - lane fan-out/fan-in nodes with configurable reduction strategy,
  - data-movement vs arithmetic op tagging in `cw_hints`.
- Introduce optional lowering profiles (`reference`, `latency_optimized`, `throughput_optimized`). (supported)
- Add compile-time sanity checks for inferred parallelism vs grid capacity to avoid pathological over-subscription. (supported for worker/COUT/device-capacity caps; still open for capability-aware preflight)
- Add capability-aware candidate pruning during CW lowering so invalid candidate sets are avoided before `validate`. (supported)

Acceptance:
- Lowered graphs remain valid for `validate`/`generate` across at least two device presets.
- `cw_hints` include profile, lane source (pragma/CLI/default), and effective lowering decisions.
- No regressions in existing CW and RTL tests.

### Track C: Scheduler and Placement for CW Workloads
Scope:
- Add CW-aware cost heuristics:
  - lane locality weighting (supported: `scheduler.locality_bias` adds
    hop-distance-to-data-dependency weighting as a core-selection tiebreaker,
    and `estimated_transfer_hops_total` is computed from the same true
    dependency edges),
  - fallback penalty minimization,
  - memory-path pressure balancing.
- Tune recurrent-node handling to reduce schedule inflation under multiprogram contention.
- Export additional schedule metrics for CW flows:
  - per-flow fallback ratio,
  - estimated transfer-hop count,
  - critical path by node id,
  - busiest-core/core-hotspot summaries.

Acceptance:
- New metrics are emitted in benchmark logs.
- Measurable cycle/makespan reduction on `example-program.cw` relative to baseline profile.

### Track D: Benchmarking and Performance Quality Gates
Scope:
- Extend benchmark output with reproducibility metadata:
  - selected tuning profile,
  - compile knobs used,
  - benchmark ranking score.
- Add a shared benchmark descriptor/runtime so the same workload can be executed in:
  - Verilog simulation,
  - closed-loop board benchmarking,
  - synthesis-time architecture search.
- Add multi-run statistics mode (`N` repeated runs, median/p95 latency) for stability checks. (supported)
- Add optional guardrail thresholds:
  - fail benchmark if `exec_latency_cycles_avg` regresses over configurable baseline. (supported)
- Persist and compare historical bests in a machine-readable sidecar (JSON) for CI trend checks. (supported)
- Add a low-noise autotune replay mode that can rerun only the saved winning candidate and stage winners from `example_pogram_tuning_latest.txt`. (supported)
- Add persistent hardware-run history and score sidecars so simulator vs real-board vs synthesized-architecture results can be compared over time.

Acceptance:
- `run_cw_example_benchmark.sh` can run in:
  - single-run reference mode,
  - multi-run stability mode,
  - autotune mode,
  - saved-candidate replay mode,
  - regression-check mode.
- CI-ready output is available for parsing pass/fail and score deltas.
- Real-board benchmark output is normalized enough to compare directly against simulation/reference runs.

### Track E: Execution Correctness Depth
Scope:
- Add CW-specific software reference model for smoke vector validation against RTL output values. (supported via `waugen.cw_reference`; benchmark TB now `$fatal`s on value mismatch and `scoreboard_pass_ratio` is emitted to logs and sidecars)
- Expand execution testbench vectors (signed/zero/mixed stress, boundary values, recurrent stress). (partially supported: wider deterministic stress vector set now in benchmark TB)
- Add deterministic replay command for best/worst tuning runs from summary files. (supported)

Acceptance:
- CW execution checks validate both timing and value correctness (not timing only).
- Failing vectors include replay parameters and seed in logs.

### Near-Term Targets
1. Keep best-known `exec_latency_cycles_avg` at or below `68.00` while preserving pass status for all RTL tests and multirun stability. (held at 68.00 on 2026-06-14 with scoreboard pass ratio 1.0, 3-run stability median/p95=68.00, and saved best/stage-winner replay passing 3/3)
2. Add capability-aware CW candidate generation so known-invalid topology combinations fail earlier and less often during autotune. (supported)
3. Add a CW software reference/value scoreboard so benchmark execution checks cover correctness, not timing shape alone. (supported)
4. Stand up a first closed-loop FPGA benchmark path that can re-run workloads and remap programs on real hardware without full restart between each tuning attempt. (first board benchmark path now supported for fixed demo flows over vJTAG, including the tracked Iris real-data workload; still open: live remap/program update without rebuild/restart)
5. Stand up a first architecture-search report that ranks at least core disposition, operation distribution, on-chip memory split, and external-DRAM usage for synthesis candidates. (first slice supported 2026-07-03 via `waugen arch-search`: deterministic ranked report over all four axes with real compile/schedule metrics plus versioned resource/DRAM estimate models; synthesis-tool calibration and board-measured scoring still open)

## Guiding Priorities
1. Keep generator, compiler, scheduler, and emitted RTL behavior consistent.
2. Improve correctness and observability before aggressive optimization.
3. Treat closed-loop measurement on Verilog and real FPGA hardware as essential for performance work; do not rely only on manual developer trial-and-error.
4. Preserve device portability (board wrappers stay separate from core WAU logic).

## Phase 1 (Required): Architecture Hardening
Goal: move from a coordinator-mediated basis to a real WAU interconnect model.

Scope:
- Implement explicit horizontal/vertical highway/router modules.
- Add neighbor-to-neighbor packet transfer protocol (valid/ready + backpressure).
- Separate control-plane messages (programming, interrupts/opcodes) from data-plane packets.

Acceptance:
- At least one generated config emits highway modules and compiles with `iverilog`.
- End-to-end test proves packet progression core -> neighbor/highway -> core.
- No regressions in existing demo tests.

## Phase 2 (Required): Compiler and Scheduler Maturity
Goal: compile real arithmetic DAGs while minimizing data bouncing.

Scope:
- Extend `basic_compiler.py` from left-deep chains to general DAG expressions.
- Add flow partitioning and placement heuristics (core affinity, locality, congestion).
- Add cost model in scheduler for latency, utilization, and transfer hops.
- Emit richer schedule metadata for runtime debugging and replay.

Acceptance:
- Compiler supports multi-branch expressions and common sub-expression reuse.
- Scheduler metrics are exported (makespan, utilization %, transfer count).
- New regression vectors verify deterministic output across multiple seeds/configs.

## Phase 3 (Required): Verification Infrastructure
Goal: raise confidence for hardware and toolchain changes.

Scope:
- Add directed and randomized tests for coordinator, station, and routing logic.
- Add scoreboard-based end-to-end checks comparing RTL vs software reference model.
- Add CI workflow for Python tests + `iverilog` simulations.

Acceptance:
- CI runs on every push/PR and blocks failing checks.
- Coverage-oriented test matrix across at least 3 device presets.
- Reproducible failing seeds are printed and replayable.

## Phase 4 (Required): Device Integration and Runtime Interface
Goal: make WAU usable by external host software.

Scope:
- Define stable host/Coordinator interface (inject, retrieve, status, interrupts).
- Provide board wrappers (starting with DE0-NANO) and memory-mapped control registers. (supported: `wau_host_mmio` + DE0-NANO wrapper now goes through it)
- Add runtime protocol docs and example host driver stubs.
- Add runtime benchmark/control hooks so host software can update program/schedule mappings and collect live performance counters during board execution. (partially supported: obs_total_hop/stall/forward/delivered + cache hit/lookup counters exposed via MMIO; live mapping update still TBD)

Acceptance:
- Board-specific top integrates generated WAU module cleanly.
- Host can load flow program + schedule and execute sample workloads.
- Host can run iterative benchmark/tuning sessions without manual restart-heavy workflows for each mapping attempt.
- Documentation includes register map, timing expectations, and benchmark/control protocol expectations.

## Phase 5 (Possible): Performance and Efficiency Optimization
Goal: improve throughput, power behavior, and scalability.

Possible work:
- Multi-entry station input/result caching and reuse policy. (supported: configurable entries + FIFO/LRU policy via `compiler.station_cache`)
- Deeper pipelining for expensive operations (`mul/div/mod`).
- Flow batching and multi-packet in-flight orchestration. (partially supported:
  `wau_coordinator` now keeps `coordinator.max_in_flight` distinct flows in
  flight concurrently; still open: concurrent same-flow-id replicas via a
  dispatch tag, and intra-flow DAG-branch concurrency for non-linear flows.)
- Adaptive reroute policy beyond primary/fallback (N candidates).
- Viewer/observability follow-up (updated 2026-07-16): the pipelines viewer
  traces **per-core data-plane deliveries** (`ddeliv=...`: a result packet
  arriving at a core over the data mesh, with src core + value + flow/stage),
  closing the "no data-in-motion trace" gap, and `graph_view` renders animated
  rounded-square `DataPacketItem`s. The 2026-07-16 slice added **hop-by-hop
  path animation through intermediate routers** (dimension-order route
  mirrored from `wau_highway_router`), **operation overlays at each
  transform**, phased slow-motion playback, a concurrency HUD, stress
  stimulus, and in-viewer ad-hoc circuit preparation (`--config`/`--cw`).
  `tests/python/test_viewer_data_trace.py` and `test_viewer_sim_prep.py` cover
  the Qt-free layers. Still open: per-router queue/backpressure occupancy
  visualization, 3D layer rendering; GUI rendering is currently unverified in
  CI (no PySide6 in the headless environment).
- Quantitative area/timing analysis scripts per device preset.
- Automatic design-space exploration for FPGA synthesis candidates:
  - core disposition / grid reshaping, (first slice supported: `arch-search` 2D/3D factor reshapes)
  - operation specialization balance, (first slice supported: `arch-search` heavy-op column/half-grid capability variants)
  - predictive/adaptive logic budget,
  - BRAM/LUTRAM/shared-memory partitioning, (first slice supported: `arch-search` memory splits over local/global RAM depth + station-cache sizing)
  - external DRAM reliance, (first slice supported: `arch-search` `dram_offload` split with `dram_model_v1` traffic estimate)
  - highway path bandwidth/buffering tradeoffs.

Success indicators:
- Better throughput and/or lower cycle count on benchmark flows.
- Bounded impact on LUT/FF/BRAM usage for target devices.
- Ranked architecture candidates can be selected based on measured board/runtime behavior plus synthesis metrics, not ad hoc manual guessing.

## Phase 6 (Possible): Ecosystem and Developer UX
Goal: make the project easier to use and extend.

Possible work:
- Config schema versioning and migration tool.
- YAML/TOML frontend for configs with JSON export.
- Visual flow graph export (Graphviz/Draw.io generation).
- Plugin-style operation packs and device packs.
- Prebuilt benchmark suite and result dashboard.

## Cross-Cutting Technical Debt
- Keep generated files reproducible and avoid manual RTL drift.
- Improve error messages in CLI/compiler for invalid flows/expressions.
- Add strict typing and linting gate for Python source.
- Keep AGENTS/README/ROADMAP aligned when architecture evolves.

## Suggested Milestone Order
1. Phase 1 + Phase 3 (minimum reliability and architecture shape).
2. Phase 2 (compiler/scheduler power-up with robust tests).
3. Phase 4 (real host/device usability).
4. Phase 5 and 6 as optimization/productivity tracks.

## Reference todos
- Supporting 3D layering is important not only for chips that effectively
  support three dimensions of circuits, but may be useful on classic 2D
  circuits for creating fast lanes for major path combinations, even if the
  synthesized circuit is more condensed and harder to inspect. First slice is
  implemented: `grid.z`, 3D placement/indexing/schedule metrics, generated
  vertical mesh links, and `iverilog` tests. Remaining work: synthesize and
  calibrate layered candidates on real FPGA boards, then feed measured timing
  and resource data back into `arch-search`.

### 2026-07-28 — Per-line highways become the default fabric

`device.highway.topology` now defaults to **`lines`**: one *independent* highway
per line of cores (`grid.y * grid.z` of them), each a three-port `PREV`/`NEXT`
run reaching the coordinator through its own hub. Rows no longer share wires,
back-pressure or arbitration, so they carry traffic in parallel; the contracting
bus is instantiated per line for the same reason.

The previous single index-order chain is preserved as the opt-in `chain`
topology, and `matrix` is unchanged. CI elaborates the fabric suite against all
three.

Planned follow-ups, none of them done:

- **Measure the parallelism.** `tb_wau_highway_lines` proves the lines are
  structurally independent (wedging one hub leaves the others running), but no
  benchmark yet quantifies the throughput difference against `chain`.
- **Board-calibrate the area.** The three-port router's LE saving is argued from
  port/link counts and verified only in `iverilog`; it has not been through
  Quartus.
- **Teach the scheduler the topology.** `_coord_distance` and the
  `dependency_edges_v1` metric still model Manhattan distance, which matches
  none of the three topologies exactly. `arch-search` output is byte-frozen and
  ranks on that metric, so correcting it needs a versioned metric bump.
- **Core-to-core traffic.** Per-line hubs cost no reachability only because all
  traffic is currently coordinator↔core. Introducing direct core-to-core
  transfers would need a real inter-line path.
