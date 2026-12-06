# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# See LICENSE at the repository root.

"""WGPU RTL emission (text rendering only; no placement or scheduling).

Every structural decision is derived from the config and the assembled
program image: the geometry processor gets exactly the opcodes, multiply
shift amounts and shift-immediate amounts the programs use; pixel lanes get
exactly the accumulators the enabled features need, with their dither
threshold and init enables folded into per-lane constants.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

try:
    from veribuilder import VerilogHeader, VerilogProject
except ModuleNotFoundError as exc:
    if exc.name != "veribuilder":
        raise
    _VERIBUILDER_SRC = Path(__file__).resolve().parents[4] / "thirds" / "veribuilder" / "src"
    if _VERIBUILDER_SRC.exists():
        sys.path.insert(0, str(_VERIBUILDER_SRC))
    from veribuilder import VerilogHeader, VerilogProject

from .config import GpuConfig
from .fabric import (
    CORE_ID_WIDTH,
    CTRL_DATA_LSB,
    CTRL_ENTRY_LSB,
    CTRL_START_BIT,
    CTRL_WADDR_LSB,
    CTRL_WE_BIT,
    CTRL_WIDTH,
    DATA_DATA_LSB,
    DATA_DONE_BIT,
    DATA_PORT_LSB,
    DATA_SRC_LSB,
    DATA_WIDTH,
    FABRIC_FILES,
    render_fabric,
)
from .isa import OPCODES, PROG_WORDS, ProgramImage
from .model import (
    BAYER4,
    COLOR_BITS,
    COLOR_FRAC,
    DEPTH_BITS,
    DEPTH_FRAC,
    EDGE_BITS,
    PARAM_BX0,
    PARAM_BX1,
    PARAM_BY0,
    PARAM_BY1,
    lane_attributes,
)
from .resources import estimate
from .shaders import ABI

_SPDX_IDENTIFIER = "PolyForm-Noncommercial-1.0.0"
_LICENSE_REF_TEXT = "See LICENSE at the repository root."

_ATTR_NAMES = {0: "e0", 1: "e1", 2: "e2", 3: "z", 4: "r", 5: "g", 6: "b"}


def _fill(template: str, **values: object) -> str:
    out = template
    for key, value in values.items():
        out = out.replace(f"@@{key}@@", str(value))
    if "@@" in out:
        start = out.index("@@")
        raise KeyError(f"unfilled template field near {out[start:start + 40]!r}")
    return out


# =============================================================================
# wgpu_defs.vh
# =============================================================================
def _render_defs(cfg: GpuConfig, image: ProgramImage) -> str:
    f = cfg.features
    lines = [
        "// WGPU generated configuration macros (single owner: gpu/emit.py).",
        "`ifndef WGPU_DEFS_VH",
        "`define WGPU_DEFS_VH",
        f"`define WGPU_WIDTH {cfg.width}",
        f"`define WGPU_HEIGHT {cfg.height}",
        f"`define WGPU_LANES_X {cfg.lanes_x}",
        f"`define WGPU_LANES_Y {cfg.lanes_y}",
        f"`define WGPU_LANES {cfg.lanes}",
        f"`define WGPU_LANE_BITS {cfg.lane_bits}",
        f"`define WGPU_BLOCK_ADDR_BITS {cfg.block_addr_bits}",
        f"`define WGPU_FB_PTR_BITS {cfg.block_addr_bits + cfg.lane_bits}",
        f"`define WGPU_CMD_WORDS {cfg.cmd_words}",
        f"`define WGPU_CMD_ADDR_BITS {cfg.cmd_addr_bits}",
        f"`define WGPU_VERTEX_SLOTS {cfg.vertex_slots}",
        f"`define WGPU_EXTERNAL_WORDS {cfg.external_words}",
        f"`define WGPU_HAS_EXTERNAL_MEMORY {int(cfg.external_words > 0)}",
        *(["`define WGPU_EXTERNAL_MEMORY"] if cfg.external_words else []),
        f"`define WGPU_PROG_WORDS {PROG_WORDS}",
        f"`define WGPU_FEATURE_DEPTH {int(f.depth_test)}",
        f"`define WGPU_FEATURE_GOURAUD {int(f.gouraud)}",
        f"`define WGPU_FEATURE_DITHER {int(f.dither)}",
        f"`define WGPU_ID 32'h57475055",
    ]
    for name, addr in sorted(image.entries.items(), key=lambda kv: kv[1]):
        lines.append(f"`define WGPU_ENTRY_{name.upper()} {addr}")
    lines.append("`endif")
    return "\n".join(lines) + "\n"


# =============================================================================
# wgpu_ram_be.v -- dual-clock simple dual-port RAM, two byte lanes
# =============================================================================
_RAM_BE = """`timescale 1ns/1ps

// Dual-clock simple dual-port RAM with two byte enables (one byte per pixel
// lane). Write port: rasterizer clock. Read port: readback clock (JTAG TCK on
// the board). Registered read address, unregistered output.
module wgpu_ram_be #(
    parameter integer AW = 9
) (
    input  wire          wclk,
    input  wire          we,
    input  wire [1:0]    be,
    input  wire [AW-1:0] waddr,
    input  wire [15:0]   wdata,
    input  wire          rclk,
    input  wire [AW-1:0] raddr,
    output wire [15:0]   q
);
`ifdef WGPU_ALTSYNCRAM
    altsyncram #(
        .operation_mode("DUAL_PORT"),
        .width_a(16), .widthad_a(AW), .numwords_a(1 << AW),
        .width_b(16), .widthad_b(AW), .numwords_b(1 << AW),
        .width_byteena_a(2), .byte_size(8),
        .address_reg_b("CLOCK1"),
        .outdata_reg_b("UNREGISTERED"),
        .clock_enable_input_a("BYPASS"),
        .clock_enable_input_b("BYPASS"),
        .clock_enable_output_b("BYPASS"),
        .read_during_write_mode_mixed_ports("DONT_CARE"),
        .power_up_uninitialized("FALSE"),
        .ram_block_type("M9K"),
        .intended_device_family("Cyclone IV E"),
        .lpm_type("altsyncram")
    ) ram_u (
        .clock0(wclk),
        .wren_a(we),
        .byteena_a(be),
        .address_a(waddr),
        .data_a(wdata),
        .clock1(rclk),
        .address_b(raddr),
        .q_b(q),
        .aclr0(1'b0), .aclr1(1'b0),
        .addressstall_a(1'b0), .addressstall_b(1'b0),
        .byteena_b(1'b1),
        .clocken0(1'b1), .clocken1(1'b1), .clocken2(1'b1), .clocken3(1'b1),
        .data_b({16{1'b1}}),
        .eccstatus(),
        .q_a(),
        .rden_a(1'b1),
        .rden_b(1'b1),
        .wren_b(1'b0)
    );
`else
    reg [15:0] mem [0:(1 << AW) - 1];
    reg [15:0] q_r;
    integer i;
    initial begin
        for (i = 0; i < (1 << AW); i = i + 1) mem[i] = 16'd0;
    end
    always @(posedge wclk) begin
        if (we && be[0]) mem[waddr][7:0] <= wdata[7:0];
        if (we && be[1]) mem[waddr][15:8] <= wdata[15:8];
    end
    always @(posedge rclk) q_r <= mem[raddr];
    assign q = q_r;
`endif
endmodule
"""


# =============================================================================
# wgpu_gp.v -- geometry processor
# =============================================================================
_GP = """`timescale 1ns/1ps
`include "wgpu_defs.vh"

// Geometry core: runs the vertex shader and the triangle-setup program from
// one ROM. Three-stage pipeline, one instruction per clock:
//   F  ROM samples the fetch address
//   D  instruction valid; both register-file copies are read
//   E  execute + write back; the result is also kept in a forwarding
//      register so the very next instruction (read in the same clock as this
//      write) sees it.
// E stalls the pipeline for DIV (radix-2^@@DIVB@@ divider, @@DIVCYC@@ clocks) and
// for an OUT the receiver is not ready for; a stalled D re-reads E's
// operands, so nothing is lost. END/CULL flush the two younger stages.
// Only the opcodes / shift amounts the generated programs use exist:
// @@USAGE@@
module wgpu_gp (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        start,
    input  wire [8:0]  entry,
    output wire        busy,
    output reg         done_pulse,
    output reg         culled,
    input  wire        ext_we,
    input  wire [6:0]  ext_waddr,
    input  wire [31:0] ext_wdata,
    output wire        out_valid,
    output wire [7:0]  out_port,
    output wire [31:0] out_data,
    input  wire        out_ready
);
@@OPCODES@@
    reg              running;
    reg [@@PCW1@@:0] pc;
    reg [@@PCW1@@:0] last_addr;
    reg [31:0]       instr_q;
    reg              d_valid;
    reg [31:0]       ir;
    reg              e_valid;
    reg [31:0]       acc;
    wire             stall;

    // Program ROM (@@ROM_WORDS@@ words in use). While stalled the ROM re-reads
    // the address it already holds, so the D-stage instruction is kept.
    wire [@@PCW1@@:0] rom_addr = stall ? last_addr : pc;
    always @(posedge clk) begin
        last_addr <= rom_addr;
        case (rom_addr)
@@ROM@@
            default: instr_q <= 32'h00000000;
        endcase
    end

    wire [5:0]  op  = ir[31:26];
    wire [6:0]  fd  = ir[25:19];
    wire [6:0]  fa  = ir[18:12];
    wire [6:0]  fb  = ir[11:5];
    wire [4:0]  fsh = ir[4:0];
    wire [11:0] imm = ir[11:0];

    // Register file: two copies so both operands are read in one clock.
    wire [6:0] rf_ra = stall ? fa : instr_q[18:12];
    wire [6:0] rf_rb = stall ? fb : instr_q[11:5];
    reg [31:0] rfa [0:127];
    reg [31:0] rfb [0:127];
    reg [31:0] qa;
    reg [31:0] qb;
    reg        rf_we;
    reg [6:0]  rf_wa;
    reg [31:0] rf_wd;
    integer ri;
    initial begin
        for (ri = 0; ri < 128; ri = ri + 1) begin
            rfa[ri] = 32'd0;
            rfb[ri] = 32'd0;
        end
    end
    always @(posedge clk) begin
        if (rf_we) begin
            rfa[rf_wa] <= rf_wd;
            rfb[rf_wa] <= rf_wd;
        end
        qa <= rfa[rf_ra];
        qb <= rfb[rf_rb];
    end

    // Forwarding of the previous E-stage write.
    reg        fwd_valid;
    reg [6:0]  fwd_reg;
    reg [31:0] fwd_val;
    wire [31:0] va = (fa == 7'd0) ? 32'd0 : ((fwd_valid && fwd_reg == fa) ? fwd_val : qa);
    wire [31:0] vb = (fb == 7'd0) ? 32'd0 : ((fwd_valid && fwd_reg == fb) ? fwd_val : qb);
@@MUL_BLOCK@@
@@DIV_DECL@@
    reg [31:0] res;
    reg        res_we;
    always @(*) begin
        res = 32'd0;
        res_we = 1'b0;
        case (op)
@@ALU_CASES@@
            default: ;
        endcase
    end

    wire e_out = e_valid && (op == OP_OUT);
    assign stall = (e_out && !out_ready)@@DIV_STALL@@;
    wire commit = e_valid && !stall;
    wire w_en = commit && @@WRITE_EN@@;
    wire [31:0] w_data = @@WRITE_DATA@@;
    wire finish = commit && ((op == OP_END) || ((op == OP_CULL) && ($signed(va) <= 0)));

    always @(*) begin
        rf_we = w_en;
        rf_wa = fd;
        rf_wd = w_data;
        if (!running) begin
            rf_we = ext_we;
            rf_wa = ext_waddr;
            rf_wd = ext_wdata;
        end
    end

    assign busy = running;
    assign out_valid = e_out;
    assign out_port = imm[7:0];
    assign out_data = va;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            running <= 1'b0;
            pc <= @@PCW@@'d0;
            d_valid <= 1'b0;
            e_valid <= 1'b0;
            ir <= 32'd0;
            acc <= 32'd0;
            fwd_valid <= 1'b0;
            fwd_reg <= 7'd0;
            fwd_val <= 32'd0;
            done_pulse <= 1'b0;
            culled <= 1'b0;@@DIV_RESET@@
        end else begin
            done_pulse <= 1'b0;
            if (!running) begin
                if (start) begin
                    running <= 1'b1;
                    pc <= entry[@@PCW1@@:0];
                    d_valid <= 1'b0;
                    e_valid <= 1'b0;
                    fwd_valid <= 1'b0;
                end
            end else begin
                if (commit) begin
                    fwd_valid <= w_en;
                    fwd_reg <= fd;
                    fwd_val <= w_data;@@ACC_UPDATE@@
                end
                if (finish) begin
                    running <= 1'b0;
                    done_pulse <= 1'b1;
                    culled <= (op == OP_CULL);
                    d_valid <= 1'b0;
                    e_valid <= 1'b0;
                end else if (!stall) begin
                    ir <= instr_q;
                    e_valid <= d_valid;
                    d_valid <= 1'b1;
                    pc <= pc + @@PCW@@'d1;
                end@@DIV_SEQ@@
            end
        end
    end
endmodule
"""


def _div_blocks(bits: int) -> dict[str, str]:
    """Radix-2**bits restoring divider for DIV: trunc((a << 16) / b), saturated."""
    cycles = 48 // bits
    steps = []
    prev_rem = "drem"
    for k in range(bits):
        steps.append(
            f"    wire [32:0] dsh{k} = {{{prev_rem}[31:0], dq[{47 - k}]}};\n"
            f"    wire [33:0] dsub{k} = {{1'b0, dsh{k}}} - {{2'b00, dvs}};\n"
            f"    wire dqb{k} = ~dsub{k}[33];\n"
            f"    wire [32:0] drm{k} = dqb{k} ? dsub{k}[32:0] : dsh{k};"
        )
        prev_rem = f"drm{k}"
    qbits = ", ".join(f"dqb{k}" for k in range(bits))
    decl = f"""
    // Sequential restoring divider, {bits} quotient bit(s) per clock.
    reg [47:0] dq;
    reg [32:0] drem;
    reg [31:0] dvs;
    reg        dneg;
    reg        dzero;
    reg [5:0]  dcnt;
    reg        div_busy;
    reg        div_done;
{chr(10).join(steps)}
    wire [31:0] abs_a = va[31] ? (~va + 32'd1) : va;
    wire [31:0] abs_b = vb[31] ? (~vb + 32'd1) : vb;
    wire q_ovf_pos = |dq[47:31];
    wire q_ovf_neg = (|dq[47:32]) | (dq[31] & (|dq[30:0]));
    wire [31:0] div_res = dzero ? 32'd0 :
        (dneg ? (q_ovf_neg ? 32'h80000000 : (~dq[31:0] + 32'd1))
              : (q_ovf_pos ? 32'h7FFFFFFF : dq[31:0]));
    wire e_div = e_valid && (op == OP_DIV);"""
    seq = f"""
                // DIV occupies E: load, iterate, then commit with div_done.
                if (e_div && !div_busy && !div_done) begin
                    dq <= {{abs_a, 16'd0}};
                    drem <= 33'd0;
                    dvs <= abs_b;
                    dneg <= va[31] ^ vb[31];
                    dzero <= (vb == 32'd0);
                    dcnt <= 6'd{cycles - 1};
                    div_busy <= 1'b1;
                end else if (div_busy) begin
                    dq <= {{dq[{47 - bits}:0], {qbits}}};
                    drem <= {prev_rem};
                    if (dcnt == 6'd0) begin
                        div_busy <= 1'b0;
                        div_done <= 1'b1;
                    end else begin
                        dcnt <= dcnt - 6'd1;
                    end
                end else if (commit && div_done) begin
                    div_done <= 1'b0;
                end"""
    reset = """
            dq <= 48'd0;
            drem <= 33'd0;
            dvs <= 32'd0;
            dneg <= 1'b0;
            dzero <= 1'b0;
            dcnt <= 6'd0;
            div_busy <= 1'b0;
            div_done <= 1'b0;"""
    return {"decl": decl, "seq": seq, "reset": reset, "cycles": str(cycles)}


def _shr_expr(k: int) -> str:
    return "va" if k == 0 else f"{{{{{k}{{va[31]}}}}, va[31:{k}]}}"


def _shl_expr(k: int) -> str:
    return "va" if k == 0 else f"{{va[{31 - k}:0], {k}'d0}}"


def _render_gp(cfg: GpuConfig, image: ProgramImage) -> str:
    usage = image.usage()
    ops = usage["ops"]
    for required in ("OUT", "END", "CULL"):
        if required not in ops:
            ops = ops + [required]
    opcode_lines = "\n".join(f"    localparam [5:0] OP_{name} = 6'd{OPCODES[name]};" for name in ops)
    pcw = max(8, (len(image.instrs) - 1).bit_length())
    rom_lines = "\n".join(
        f"            {pcw}'d{addr}: instr_q <= 32'h{word:08X};" for addr, word in enumerate(image.words())
    )
    cases: list[str] = []

    def case(name: str, body: str) -> None:
        if name in ops:
            cases.append(f"            OP_{name}: begin {body} res_we = 1'b1; end")

    case("ADD", "res = va + vb;")
    case("SUB", "res = va - vb;")
    case("MIN", "res = ($signed(va) < $signed(vb)) ? va : vb;")
    case("MAX", "res = ($signed(va) < $signed(vb)) ? vb : va;")
    case("ADDI", "res = va + {{20{imm[11]}}, imm};")
    case("ANDI", "res = va & {{20{imm[11]}}, imm};")
    case("MUL", "res = mres;")
    case("MAD", "res = acc + mres;")
    if "SHRI" in ops:
        arms = " ".join(f"5'd{k}: res = {_shr_expr(k)};" for k in usage["shri_amounts"])
        cases.append(f"            OP_SHRI: begin case (imm[4:0]) {arms} default: res = va; endcase res_we = 1'b1; end")
    if "SHLI" in ops:
        arms = " ".join(f"5'd{k}: res = {_shl_expr(k)};" for k in usage["shli_amounts"])
        cases.append(f"            OP_SHLI: begin case (imm[4:0]) {arms} default: res = va; endcase res_we = 1'b1; end")
    has_mul = "MUL" in ops or "MAD" in ops
    mul_block = ""
    if has_mul:
        arms = "\n".join(f"            5'd{k}: mres = prod[{k + 31}:{k}];" for k in usage["mul_shifts"])
        mul_block = f"""
    // 32x32 signed multiply; only the product shifts the programs use.
    wire signed [63:0] prod = $signed(va) * $signed(vb);
    reg [31:0] mres;
    always @(*) begin
        case (fsh)
{arms}
            default: mres = prod[31:0];
        endcase
    end"""
    has_div = "DIV" in ops
    div = _div_blocks(cfg.div_bits) if has_div else {"decl": "", "seq": "", "reset": "", "cycles": "0"}
    if "MUL" in ops and "MAD" in ops:
        acc_update = "\n                    if (op == OP_MUL || op == OP_MAD) acc <= res;"
    elif "MUL" in ops:
        acc_update = "\n                    if (op == OP_MUL) acc <= res;"
    else:
        acc_update = ""
    usage_text = (
        f"ops={','.join(ops)}; mul_shifts={usage['mul_shifts']}; "
        f"shri={usage['shri_amounts']}; shli={usage['shli_amounts']}"
    )
    return _fill(
        _GP,
        USAGE=usage_text,
        DIVB=cfg.div_bits,
        DIVCYC=div["cycles"],
        PCW=pcw,
        PCW1=pcw - 1,
        OPCODES=opcode_lines,
        ROM_WORDS=len(image.instrs),
        ROM=rom_lines,
        MUL_BLOCK=mul_block,
        DIV_DECL=div["decl"],
        ALU_CASES="\n".join(cases),
        DIV_STALL=" || (e_div && !div_done)" if has_div else "",
        WRITE_EN="(res_we || (op == OP_DIV))" if has_div else "res_we",
        WRITE_DATA="(op == OP_DIV) ? div_res : res" if has_div else "res",
        DIV_RESET=div["reset"],
        ACC_UPDATE=acc_update,
        DIV_SEQ=div["seq"],
    )


def _render_front(cfg: GpuConfig, image: ProgramImage) -> str:
    """Command processor for ``cfg.geometry_cores`` geometry processors."""
    n = cfg.geometry_cores
    gw = max(1, (n - 1).bit_length())
    caw = cfg.cmd_addr_bits
    vsb = cfg.vslot_bits
    vs = [name for name in cfg.programs if name.startswith("vs_")][0]
    cntw = max(1, n.bit_length())
    ext = cfg.external_words > 0
    lc = cfg.fabric_lines
    lsz = cfg.line_size
    IDW = CORE_ID_WIDTH
    cw = max(1, (n - 1).bit_length())  # core id bits used inside the coordinator
    lw = max(1, (lc - 1).bit_length())
    nxt = lambda r: f"(({r} == {gw}'d{n - 1}) ? {gw}'d0 : {r} + {gw}'d1)"  # noqa: E731
    L: list[str] = []
    a = L.append
    a("`timescale 1ns/1ps")
    a('`include "wgpu_defs.vh"')
    a("")
    a(f"// Command processor = the WAU coordinator of {n} geometry core(s) laid out")
    a(f"// as {cfg.line_size} x {lc} on WAU `lines` highways (one hub per line). It")
    a("// knows the cores only through packets: control packets (register writes,")
    a("// starts) go out through each line's hub, shader OUT words and end-of-job")
    a("// reports come back over the data plane. Vertices and triangles are")
    a("// dispatched round-robin to idle cores; set-up results are parked per core")
    a("// and retire strictly in submission order through a token, so the raster")
    a("// array sees exactly the sequential order and results stay bit-exact.")
    a("// Barriers only where data depends on it: TRIS waits for running vertex")
    a("// shaders, SETREG for idle cores, CLEAR/STATE/END for every triangle.")
    a("module wgpu_front (")
    a("    input  wire            clk,")
    a("    input  wire            rst_n,")
    a("    input  wire            cmd_wr_clk,")
    a("    input  wire            cmd_wr_en,")
    a("    input  wire [15:0]     cmd_wr_index,")
    a("    input  wire [31:0]     cmd_wr_data,")
    a("    input  wire [15:0]     cmd_wr_count,")
    a("    output wire [15:0]     cmd_rd_count,")
    a("    input  wire            kick,")
    a("    input  wire            clear_overflow,")
    a("    output wire            busy,")
    a("    output wire            starved,")
    a("    output reg             overflow,")
    a("    output wire [15:0]     rd_count,")
    a("    output wire [15:0]     wr_count,")
    a("    // WAU coordinator hubs, one per highway line: control plane out ...")
    a(f"    output reg  [{lc - 1}:0] hub_ctl_valid,")
    a(f"    input  wire [{lc - 1}:0] hub_ctl_ready,")
    a(f"    output reg  [{lc * IDW - 1}:0] hub_ctl_dst,")
    a(f"    output reg  [{lc * CTRL_WIDTH - 1}:0] hub_ctl_payload,")
    a("    // ... and data plane in")
    a(f"    input  wire [{lc - 1}:0] hub_res_valid,")
    a(f"    output wire [{lc - 1}:0] hub_res_ready,")
    a(f"    input  wire [{lc * DATA_WIDTH - 1}:0] hub_res_payload,")
    a("    output wire            param_we,")
    a("    output wire [4:0]      param_idx,")
    a("    output wire [31:0]     param_data,")
    a("    output reg             ras_start,")
    a("    output reg             ras_clear,")
    a("    output reg  [7:0]      clear_color,")
    a("    output reg             ztest,")
    a("    output reg             zwrite,")
    a("    input  wire            ras_busy,")
    if ext:
        a("    output wire            mem_rd_req,")
        a("    output wire [22:0]     mem_rd_addr,")
        a("    input  wire            mem_rd_ack,")
        a("    input  wire            mem_rvalid,")
        a("    input  wire [31:0]     mem_rdata,")
        a("    output wire            mem_wr_req,")
        a("    output wire [22:0]     mem_wr_addr,")
        a("    output wire [31:0]     mem_wr_data,")
        a("    input  wire            mem_wr_ack,")
    a(f"    output wire [{cntw - 1}:0] ev_vert_n,")
    a("    output reg             ev_tri,")
    a("    output reg             ev_cull,")
    a("    output reg             ev_rast")
    a(");")
    a(f"    localparam integer CAW = {caw};")
    a(f"    localparam integer VSB = {vsb};")
    a("    localparam integer VAW = VSB + 3;")
    a("    localparam [3:0] F_IDLE = 4'd0, F_RD = 4'd1, F_DEC = 4'd2, F_SETREG = 4'd3,")
    a("                     F_VWAIT = 4'd4, F_VH = 4'd5, F_VNEXT = 4'd6, F_TIDX = 4'd7,")
    a("                     F_TWAIT = 4'd8, F_TCOPY = 4'd9, F_TNEXT = 4'd10, F_CLR = 4'd11, F_END = 4'd12,")
    a("                     F_XADDR = 4'd13, F_SDATA = 4'd14;")
    a("    localparam [7:0] C_END = 8'h00, C_CLEAR = 8'h01, C_SETREG = 8'h02, C_VERTS = 8'h03,")
    a("                     C_TRIS = 8'h04, C_SET_VS = 8'h05, C_SET_SETUP = 8'h06, C_STATE = 8'h07,")
    a("                     C_STORE = 8'h08, C_CALL = 8'h09;")
    a("")
    a("    // ---- command ring (dual clock) ----")
    a("    // The host link writes word number cmd_wr_index at cmd_wr_index mod size and")
    a("    // publishes how many words it has written (cmd_wr_count). Both counters are")
    a("    // free-running 16-bit and cross clock domains as Gray codes (they only ever")
    a("    // step by one), so the command processor can consume words while the host is")
    a("    // still streaming them: one kick per frame, stalling only when starved.")
    a("    reg [31:0] cmd_mem [0:(1 << CAW) - 1];")
    a("    reg [31:0] ring_q;")
    a("    reg [15:0] rd;")
    a("    wire [CAW-1:0] pc = rd[CAW-1:0];")
    a("    integer ci;")
    a("    initial begin")
    a("        for (ci = 0; ci < (1 << CAW); ci = ci + 1) cmd_mem[ci] = 32'd0;")
    a("    end")
    a("    always @(posedge cmd_wr_clk) begin")
    a("        if (cmd_wr_en) cmd_mem[cmd_wr_index[CAW-1:0]] <= cmd_wr_data;")
    a("    end")
    a("    always @(posedge clk) ring_q <= cmd_mem[pc];")
    a("    function [15:0] gray2bin(input [15:0] g);")
    a("        integer gb;")
    a("        begin")
    a("            gray2bin[15] = g[15];")
    a("            for (gb = 14; gb >= 0; gb = gb - 1) gray2bin[gb] = gray2bin[gb + 1] ^ g[gb];")
    a("        end")
    a("    endfunction")
    a("    reg [15:0] wgray_tck = 16'd0;")
    a("    reg [15:0] wgray_s1, wgray_s2;")
    a("    reg [15:0] rgray;")
    a("    reg [15:0] rgray_t1 = 16'd0;")
    a("    reg [15:0] rgray_t2 = 16'd0;")
    a("    always @(posedge cmd_wr_clk) begin")
    a("        wgray_tck <= cmd_wr_count ^ (cmd_wr_count >> 1);")
    a("        rgray_t1 <= rgray;")
    a("        rgray_t2 <= rgray_t1;")
    a("    end")
    a("    assign cmd_rd_count = gray2bin(rgray_t2);")
    a("    wire [15:0] wsync = gray2bin(wgray_s2);")
    a("    wire ring_avail = (wsync != rd);")
    a("    assign rd_count = rd;")
    a("    assign wr_count = wsync;")
    a("    reg synced;")
    a("    reg [1:0] sync_cnt;")
    if ext:
        a("")
        a("    // ---- external command memory: CALL prefetch FIFO, STORE writes ----")
        a("    // A CALL switches the word source to this FIFO, which a burst reader fills")
        a("    // from the memory port 4 words at a time; the source returns to the ring")
        a("    // when the called range is consumed. STORE words go out one at a time.")
        a("    reg        src_call;")
        a("    reg [23:0] call_left;")
        a("    reg [31:0] fifo_mem [0:255];")
        a("    reg [31:0] fifo_q;")
        a("    reg [8:0]  fifo_wp, fifo_rp;")
        a("    reg [22:0] rd_block;")
        a("    reg [1:0]  skip;")
        a("    reg [23:0] fetch_left;")
        a("    reg        rreq, rbusy;")
        a("    reg [1:0]  beats;")
        a("    reg        wr_pend;")
        a("    reg [22:0] wr_addr_r, xaddr;")
        a("    reg [31:0] wr_data_r;")
        a("    reg [23:0] xcount;")
        a("    reg        xstore;")
        a("    wire [8:0] fifo_level = fifo_wp - fifo_rp;")
        a("    wire fifo_avail = (fifo_level != 9'd0);")
        a("    wire push = mem_rvalid && (skip == 2'd0) && (fetch_left != 24'd0);")
        a("    always @(posedge clk) begin")
        a("        if (push) fifo_mem[fifo_wp[7:0]] <= mem_rdata;")
        a("        fifo_q <= fifo_mem[fifo_rp[7:0]];")
        a("    end")
        a("    assign mem_rd_req = rreq;")
        a("    assign mem_rd_addr = rd_block;")
        a("    assign mem_wr_req = wr_pend;")
        a("    assign mem_wr_addr = wr_addr_r;")
        a("    assign mem_wr_data = wr_data_r;")
        a("    wire reader_idle = ~rreq & ~rbusy & (fetch_left == 24'd0);")
        a("    wire [31:0] cmd_q = src_call ? fifo_q : ring_q;")
        a("    wire avail = src_call ? fifo_avail : ring_avail;")
        a("    task adv;")
        a("        begin")
        a("            if (src_call) begin")
        a("                fifo_rp <= fifo_rp + 9'd1;")
        a("                call_left <= call_left - 24'd1;")
        a("                if (call_left == 24'd1) src_call <= 1'b0;")
        a("            end else begin")
        a("                rd <= rd + 16'd1;")
        a("            end")
        a("        end")
        a("    endtask")
    else:
        a("    wire [31:0] cmd_q = ring_q;")
        a("    wire avail = ring_avail;")
        a("    task adv;")
        a("        begin")
        a("            rd <= rd + 16'd1;")
        a("        end")
        a("    endtask")
    a("")
    a("    // ---- per-core dispatch state (coordinator slots) ----")
    a("    // gbusy: a start was sent and its end-of-job report not yet received.")
    a(f"    reg [{n - 1}:0] gbusy;")
    a(f"    reg [{n - 1}:0] mode_vs;")
    a(f"    reg [{n - 1}:0] finished;")
    a(f"    reg [{n - 1}:0] culled_f;")
    a(f"    reg [{gw - 1}:0] token;")
    a(f"    reg [{gw - 1}:0] vs_ptr;")
    a(f"    reg [{gw - 1}:0] tri_ptr;")
    a(f"    reg [VSB-1:0] vslot [0:{n - 1}];")
    a(f"    wire [{n - 1}:0] engaged = gbusy;")
    a("    wire vs_running = |(engaged & mode_vs);")
    a("    wire any_engaged = |engaged;")
    a("    wire all_retired = ~any_engaged & ~(|finished);")
    a("")
    a("    // ---- data plane: one hub per line, one packet accepted per clock ----")
    a("    // Round-robin over the line hubs, like the WAU coordinator collecting")
    a("    // results. Nothing is refused for ordering reasons, so a line never")
    a("    // stalls behind a core whose triangle is not yet due.")
    if lc > 1:
        a(f"    reg [{lw - 1}:0] hub_rr;")
        a(f"    reg [{lw - 1}:0] hub_sel;")
        a("    reg hub_any;")
        a("    integer hi;")
        a("    always @(*) begin")
        a("        hub_any = 1'b0;")
        a(f"        hub_sel = hub_rr;")
        a(f"        for (hi = {lc - 1}; hi >= 0; hi = hi - 1) begin")
        a(f"            if (hub_res_valid[(hub_rr + hi) % {lc}]) begin")
        a("                hub_any = 1'b1;")
        a(f"                hub_sel = (hub_rr + hi) % {lc};")
        a("            end")
        a("        end")
        a("    end")
        a(f"    assign hub_res_ready = hub_any ? ({lc}'d1 << hub_sel) : {lc}'d0;")
        a(f"    wire [{DATA_WIDTH - 1}:0] rpkt = hub_res_payload[hub_sel * {DATA_WIDTH} +: {DATA_WIDTH}];")
    else:
        a("    wire hub_any = hub_res_valid[0];")
        a("    assign hub_res_ready = 1'b1;")
        a(f"    wire [{DATA_WIDTH - 1}:0] rpkt = hub_res_payload;")
    a(f"    wire [{cw - 1}:0] r_src = rpkt[{DATA_SRC_LSB + cw - 1}:{DATA_SRC_LSB}];")
    a(f"    wire       r_done = rpkt[{DATA_DONE_BIT}];")
    a(f"    wire [4:0] r_port = rpkt[{DATA_PORT_LSB + 4}:{DATA_PORT_LSB}];")
    a(f"    wire [31:0] r_data = rpkt[{DATA_DATA_LSB + 31}:{DATA_DATA_LSB}];")
    a("    wire r_word = hub_any & ~r_done;")
    a("    wire r_end = hub_any & r_done;")
    a("    wire r_vs = mode_vs[r_src];")
    a("")
    a("    // ---- vertex RAM: vertex-shader OUT words, triangle copies ----")
    a("    reg [VSB-1:0] tidx0, tidx1, tidx2;")
    a("    reg [4:0] cc;")
    a("    reg [31:0] vram [0:(1 << VAW) - 1];")
    a("    reg [31:0] vram_q;")
    a("    reg [VSB-1:0] copy_slot;")
    a("    always @(*) begin")
    a("        case (cc[4:3])")
    a("            2'd0: copy_slot = tidx0;")
    a("            2'd1: copy_slot = tidx1;")
    a("            default: copy_slot = tidx2;")
    a("        endcase")
    a("    end")
    a("    wire [VAW-1:0] vram_ra = {copy_slot, cc[2:0]};")
    a("    wire vram_we = r_word & r_vs & (r_port < 5'd8);")
    a("    wire [VAW-1:0] vram_wa = {vslot[r_src], r_port[2:0]};")
    a("    integer vi;")
    a("    initial begin")
    a("        for (vi = 0; vi < (1 << VAW); vi = vi + 1) vram[vi] = 32'd0;")
    a("    end")
    a("    always @(posedge clk) begin")
    a("        if (vram_we) vram[vram_wa] <= r_data;")
    a("        vram_q <= vram[vram_ra];")
    a("    end")
    a("")
    a("    // ---- set-up results: parked per core, copied out in token order ----")
    a("    // A core's 25 raster parameters land in its own 32-word slot as they")
    a("    // arrive; when its triangle is due and the raster is idle they are")
    a("    // copied into the raster (one word per clock) and the raster started.")
    a("    // The slot is reused only after that copy: `finished` stays set until it")
    a("    // ends, and a core is not given a new triangle while it is finished.")
    a(f"    reg [31:0] pbuf [0:{32 * n - 1}];")
    a("    reg [31:0] pbuf_q;")
    a("    reg        rt_copy;")
    a("    reg [4:0]  rt_idx;")
    a("    wire pbuf_we = r_word & ~r_vs & (r_port < 5'd25);")
    a("    integer pi;")
    a("    initial begin")
    a(f"        for (pi = 0; pi < {32 * n}; pi = pi + 1) pbuf[pi] = 32'd0;")
    a("    end")
    a("    always @(posedge clk) begin")
    a("        if (pbuf_we) pbuf[{r_src, r_port}] <= r_data;")
    a("        pbuf_q <= pbuf[{token, rt_idx}];")
    a("    end")
    a("    // Words from the token holder that arrive while the raster is idle also")
    a("    // go straight into the raster; when all 25 did, no copy is needed and")
    a("    // the triangle retires at once (the common case: geometry-bound).")
    a("    reg [24:0] dmask;")
    a("    wire direct = pbuf_we & (r_src == token) & ~rt_copy & ~ras_busy & ~ras_start;")
    a("    wire copy_we = rt_copy & (rt_idx != 5'd0);")
    a("    assign param_we = copy_we | direct;")
    a("    assign param_idx = copy_we ? (rt_idx - 5'd1) : r_port;")
    a("    assign param_data = copy_we ? pbuf_q : r_data;")
    a(f"    assign ev_vert_n = {{{{{max(0, cntw - 1)}{{1'b0}}}}, r_end & r_vs}};" if cntw > 1 else "    assign ev_vert_n = r_end & r_vs;")
    a("")
    a("    // ---- control plane: one packet per line per clock ----")
    a("    // send(core, we, start, waddr, data): addressed to the core's WAU index,")
    a("    // injected at its line's hub; the line routes it to the core.")
    a("    task send;")
    a(f"        input [{gw - 1}:0] k;")
    a("        input we;")
    a("        input go;")
    a("        input [6:0] waddr;")
    a("        input [8:0] ent;")
    a("        input [31:0] data;")
    a("        begin")
    a("            case (k)")
    for k in range(n):
        line = k // lsz
        a(f"                {gw}'d{k}: begin hub_ctl_valid[{line}] <= 1'b1; "
          f"hub_ctl_dst[{line * IDW} +: {IDW}] <= {IDW}'d{k}; "
          f"hub_ctl_payload[{line * CTRL_WIDTH} +: {CTRL_WIDTH}] <= {{go, we, ent, waddr, data}}; end")
    a("                default: ;")
    a("            endcase")
    a("        end")
    a("    endtask")
    a("    // Each line's control plane has one injector (its hub) and sinks that")
    a("    // always accept, so a control packet is never refused; the sequencer")
    a("    // relies on that. Checked in simulation.")
    a("    // synthesis translate_off")
    a("    always @(posedge clk) begin")
    a("        if (rst_n && |(hub_ctl_valid & ~hub_ctl_ready)) begin")
    a('            $display("FATAL: wgpu_front control packet refused by the highway");')
    a("            $fatal(1);")
    a("        end")
    a("    end")
    a("    // synthesis translate_on")
    a("")
    a("    // ---- sequencer ----")
    a("    reg [3:0] st;")
    a("    reg [3:0] ret;")
    a("    reg [6:0] rsel;")
    a("    reg [7:0] vbase;")
    a("    reg [15:0] vcount;")
    a("    reg [15:0] vk;")
    a("    reg [2:0] h;")
    a("    reg [7:0] tbase;")
    a("    reg [15:0] tcount;")
    a("    reg [15:0] tk;")
    a("    reg [8:0] vs_entry;")
    a("    reg [8:0] setup_entry;")
    a(f"    reg [{max(1, (lsz - 1).bit_length())}:0] sx;  // SETREG: core position along every line")
    a("    wire [15:0] half = h[0] ? cmd_q[31:16] : cmd_q[15:0];")
    a("    wire [7:0] slot_sum = vbase + vk[7:0];")
    a("    wire [7:0] t0_sum = tbase + cmd_q[7:0];")
    a("    wire [7:0] t1_sum = tbase + cmd_q[15:8];")
    a("    wire [7:0] t2_sum = tbase + cmd_q[23:16];")
    if ext:
        a("    wire barrier_full = all_retired & ~ras_busy & ~ras_start & ~wr_pend;")
    else:
        a("    wire barrier_full = all_retired & ~ras_busy & ~ras_start;")
    a("    assign busy = (st != F_IDLE) | ~synced;")
    a("    assign starved = (st == F_RD) & ~avail;")
    a("    integer gi;")
    a("")
    a("    always @(posedge clk or negedge rst_n) begin")
    a("        if (!rst_n) begin")
    a("            st <= F_IDLE; ret <= F_DEC; rd <= 16'd0;")
    a("            wgray_s1 <= 16'd0; wgray_s2 <= 16'd0; rgray <= 16'd0;")
    a("            synced <= 1'b0; sync_cnt <= 2'd0; overflow <= 1'b0;")
    if ext:
        a("            src_call <= 1'b0; call_left <= 24'd0; fifo_wp <= 9'd0; fifo_rp <= 9'd0;")
        a("            rd_block <= 23'd0; skip <= 2'd0; fetch_left <= 24'd0; rreq <= 1'b0; rbusy <= 1'b0;")
        a("            beats <= 2'd0; wr_pend <= 1'b0; wr_addr_r <= 23'd0; wr_data_r <= 32'd0;")
        a("            xaddr <= 23'd0; xcount <= 24'd0; xstore <= 1'b0;")
    a(f"            hub_ctl_valid <= {lc}'d0; hub_ctl_dst <= {lc * IDW}'d0; hub_ctl_payload <= {lc * CTRL_WIDTH}'d0;")
    a(f"            gbusy <= {n}'d0; rt_copy <= 1'b0; rt_idx <= 5'd0; dmask <= 25'd0; sx <= {max(1, (lsz - 1).bit_length())}'d0;")
    if lc > 1:
        a(f"            hub_rr <= {lw}'d0;")
    a("            ras_start <= 1'b0; ras_clear <= 1'b0; clear_color <= 8'd0;")
    a("            ztest <= 1'b1; zwrite <= 1'b1;")
    a("            ev_tri <= 1'b0; ev_cull <= 1'b0; ev_rast <= 1'b0;")
    a(f"            mode_vs <= {n}'d0; finished <= {n}'d0; culled_f <= {n}'d0;")
    a(f"            token <= {gw}'d0; vs_ptr <= {gw}'d0; tri_ptr <= {gw}'d0;")
    a(f"            for (gi = 0; gi < {n}; gi = gi + 1) vslot[gi] <= {{VSB{{1'b0}}}};")
    a("            tidx0 <= {VSB{1'b0}}; tidx1 <= {VSB{1'b0}}; tidx2 <= {VSB{1'b0}};")
    a("            cc <= 5'd0; rsel <= 7'd0; vbase <= 8'd0; vcount <= 16'd0; vk <= 16'd0; h <= 3'd0;")
    a("            tbase <= 8'd0; tcount <= 16'd0; tk <= 16'd0;")
    a(f"            vs_entry <= 9'd{image.entries[vs]};")
    a(f"            setup_entry <= 9'd{image.entries['setup']};")
    a("        end else begin")
    a(f"            hub_ctl_valid <= {lc}'d0;")
    a("            ras_start <= 1'b0;")
    a("            ras_clear <= 1'b0;")
    a("            ev_tri <= 1'b0;")
    a("            ev_cull <= 1'b0;")
    a("            ev_rast <= 1'b0;")
    a("            wgray_s1 <= wgray_tck;")
    a("            wgray_s2 <= wgray_s1;")
    a("            rgray <= rd ^ (rd >> 1);")
    a(f"            if (synced && ((wsync - rd) > 16'd{cfg.cmd_words})) overflow <= 1'b1;")
    a("            else if (clear_overflow) overflow <= 1'b0;")
    if ext:
        a("            // burst reader: one 4-word request in flight while the FIFO has room")
        a("            if (!rreq && !rbusy && fetch_left != 24'd0 && fifo_level <= 9'd252) rreq <= 1'b1;")
        a("            if (rreq && mem_rd_ack) begin")
        a("                rreq <= 1'b0;")
        a("                rbusy <= 1'b1;")
        a("                beats <= 2'd0;")
        a("            end")
        a("            if (mem_rvalid) begin")
        a("                beats <= beats + 2'd1;")
        a("                if (skip != 2'd0) skip <= skip - 2'd1;")
        a("                else if (fetch_left != 24'd0) begin")
        a("                    fifo_wp <= fifo_wp + 9'd1;")
        a("                    fetch_left <= fetch_left - 24'd1;")
        a("                end")
        a("                if (beats == 2'd3) begin")
        a("                    rbusy <= 1'b0;")
        a("                    rd_block <= rd_block + 23'd4;")
        a("                end")
        a("            end")
        a("            if (wr_pend && mem_wr_ack) wr_pend <= 1'b0;")
    a("            // end-of-job reports (data plane)")
    if lc > 1:
        a(f"            if (hub_any) hub_rr <= (hub_sel == {lw}'d{lc - 1}) ? {lw}'d0 : hub_sel + {lw}'d1;")
    a("            if (r_end) begin")
    a("                gbusy[r_src] <= 1'b0;")
    a("                if (!r_vs) begin")
    a("                    finished[r_src] <= 1'b1;")
    a("                    culled_f[r_src] <= r_data[0];")
    a("                end")
    a("            end")
    a("            // in-order retirement: culled ones just pass the token; drawn ones")
    a("            // copy their parked parameters into the idle raster, then start it")
    a("            if (direct) dmask[r_port] <= 1'b1;")
    a("            if (rt_copy) begin")
    a("                rt_idx <= rt_idx + 5'd1;")
    a("                if (rt_idx == 5'd25) begin")
    a("                    rt_copy <= 1'b0;")
    a("                    rt_idx <= 5'd0;")
    a("                    ev_tri <= 1'b1;")
    a("                    ev_rast <= 1'b1;")
    a("                    ras_start <= 1'b1;")
    a("                    finished[token] <= 1'b0;")
    a("                    dmask <= 25'd0;")
    a(f"                    token <= {nxt('token')};")
    a("                end")
    a("            end else if (finished[token]) begin")
    a("                if (culled_f[token]) begin")
    a("                    ev_tri <= 1'b1;")
    a("                    ev_cull <= 1'b1;")
    a("                    finished[token] <= 1'b0;")
    a("                    dmask <= 25'd0;")
    a(f"                    token <= {nxt('token')};")
    a("                end else if (!ras_busy && !ras_start) begin")
    a("                    if (&dmask) begin")
    a("                        ev_tri <= 1'b1;")
    a("                        ev_rast <= 1'b1;")
    a("                        ras_start <= 1'b1;")
    a("                        finished[token] <= 1'b0;")
    a("                        dmask <= 25'd0;")
    a(f"                        token <= {nxt('token')};")
    a("                    end else begin")
    a("                        rt_copy <= 1'b1;")
    a("                        rt_idx <= 5'd0;")
    a("                    end")
    a("                end")
    a("            end")
    a("            case (st)")
    a("                F_IDLE: begin")
    a("                    if (!synced) begin")
    a("                        // after reset, adopt the link's word count (nothing pending)")
    a("                        rd <= wsync;")
    a("                        sync_cnt <= sync_cnt + 2'd1;")
    a("                        if (sync_cnt == 2'd3) synced <= 1'b1;")
    a("                    end else if (kick) begin")
    a("                        st <= F_RD;")
    a("                        ret <= F_DEC;")
    a("                    end")
    a("                end")
    a("                F_RD: if (avail) st <= ret;")
    a("                F_DEC: begin")
    a("                    case (cmd_q[31:24])")
    a("                        C_CLEAR: begin")
    a("                            clear_color <= cmd_q[7:0];")
    a("                            adv;")
    a("                            st <= F_CLR;")
    a("                        end")
    a("                        C_SETREG: if (!any_engaged) begin")
    a("                            rsel <= cmd_q[6:0];")
    a("                            adv;")
    a("                            st <= F_RD;")
    a("                            ret <= F_SETREG;")
    a("                        end")
    a("                        C_VERTS: begin")
    a("                            vbase <= cmd_q[23:16];")
    a("                            vcount <= cmd_q[15:0];")
    a("                            vk <= 16'd0;")
    a("                            adv;")
    a("                            st <= F_RD;")
    a("                            ret <= (cmd_q[15:0] == 16'd0) ? F_DEC : F_VWAIT;")
    a("                        end")
    a("                        C_TRIS: if (!vs_running) begin")
    a("                            tbase <= cmd_q[23:16];")
    a("                            tcount <= cmd_q[15:0];")
    a("                            tk <= 16'd0;")
    a("                            adv;")
    a("                            st <= F_RD;")
    a("                            ret <= (cmd_q[15:0] == 16'd0) ? F_DEC : F_TIDX;")
    a("                        end")
    a("                        C_SET_VS: begin")
    a("                            vs_entry <= cmd_q[8:0];")
    a("                            adv;")
    a("                            st <= F_RD;")
    a("                            ret <= F_DEC;")
    a("                        end")
    a("                        C_SET_SETUP: begin")
    a("                            setup_entry <= cmd_q[8:0];")
    a("                            adv;")
    a("                            st <= F_RD;")
    a("                            ret <= F_DEC;")
    a("                        end")
    if ext:
        a("                        C_STORE, C_CALL: begin")
        a("                            xcount <= cmd_q[23:0];")
        a("                            xstore <= (cmd_q[31:24] == C_STORE);")
        a("                            adv;")
        a("                            st <= F_RD;")
        a("                            ret <= F_XADDR;")
        a("                        end")
    a("                        C_STATE: if (barrier_full) begin")
    a("                            ztest <= cmd_q[0];")
    a("                            zwrite <= cmd_q[1];")
    a("                            adv;")
    a("                            st <= F_RD;")
    a("                            ret <= F_DEC;")
    a("                        end")
    a("                        default: begin")
    a("                            adv;  // consume the END")
    a("                            st <= F_END;")
    a("                        end")
    a("                    endcase")
    a("                end")
    a("                F_SETREG: begin")
    a("                    // broadcast: one packet to the core at position sx of every")
    a("                    // line per clock -- the lines run in parallel")
    a(f"                    case (sx)")
    for x in range(lsz):
        cores = ", ".join(str(l * lsz + x) for l in range(lc))
        a(f"                        {max(1, (lsz - 1).bit_length()) + 1}'d{x}: begin  // cores {cores}")
        for l in range(lc):
            a(f"                            send({gw}'d{l * lsz + x}, 1'b1, 1'b0, rsel, 9'd0, cmd_q);")
        a("                        end")
    a("                        default: ;")
    a("                    endcase")
    sxw = max(1, (lsz - 1).bit_length()) + 1
    a(f"                    if (sx == {sxw}'d{lsz - 1}) begin")
    a(f"                        sx <= {sxw}'d0;")
    a("                        adv;")
    a("                        st <= F_RD;")
    a("                        ret <= F_DEC;")
    a("                    end else begin")
    a(f"                        sx <= sx + {sxw}'d1;")
    a("                    end")
    a("                end")
    a("                F_VWAIT: if (!engaged[vs_ptr]) begin")
    a("                    h <= 3'd0;")
    a("                    st <= F_VH;")
    a("                end")
    a("                F_VH: begin")
    a("                    // the last input word and the start travel as one packet")
    a("                    send(vs_ptr, 1'b1, h == 3'd5, 7'd1 + {4'd0, h}, vs_entry, {{8{half[15]}}, half, 8'd0});")
    a("                    h <= h + 3'd1;")
    a("                    if (h[0]) begin")
    a("                        adv;")
    a("                        if (h == 3'd5) begin")
    a("                            gbusy[vs_ptr] <= 1'b1;")
    a("                            mode_vs[vs_ptr] <= 1'b1;")
    a("                            vslot[vs_ptr] <= slot_sum[VSB-1:0];")
    a("                            st <= F_VNEXT;")
    a("                        end else begin")
    a("                            st <= F_RD;")
    a("                            ret <= F_VH;")
    a("                        end")
    a("                    end")
    a("                end")
    a("                F_VNEXT: begin")
    a(f"                    vs_ptr <= {nxt('vs_ptr')};")
    a("                    vk <= vk + 16'd1;")
    a("                    st <= F_RD;")
    a("                    ret <= (vk + 16'd1 == vcount) ? F_DEC : F_VWAIT;")
    a("                end")
    a("                F_TIDX: begin")
    a("                    tidx0 <= t0_sum[VSB-1:0];")
    a("                    tidx1 <= t1_sum[VSB-1:0];")
    a("                    tidx2 <= t2_sum[VSB-1:0];")
    a("                    adv;")
    a("                    st <= F_TWAIT;")
    a("                end")
    a("                F_TWAIT: if (!engaged[tri_ptr] && !finished[tri_ptr]) begin")
    a("                    cc <= 5'd0;")
    a("                    st <= F_TCOPY;")
    a("                end")
    a("                F_TCOPY: begin")
    a("                    if (cc != 5'd0) send(tri_ptr, 1'b1, cc == 5'd24, 7'd7 + {2'd0, cc}, setup_entry, vram_q);")
    a("                    if (cc == 5'd24) begin")
    a("                        gbusy[tri_ptr] <= 1'b1;")
    a("                        mode_vs[tri_ptr] <= 1'b0;")
    a("                        st <= F_TNEXT;")
    a("                    end")
    a("                    cc <= cc + 5'd1;")
    a("                end")
    a("                F_TNEXT: begin")
    a(f"                    tri_ptr <= {nxt('tri_ptr')};")
    a("                    tk <= tk + 16'd1;")
    a("                    st <= F_RD;")
    a("                    ret <= (tk + 16'd1 == tcount) ? F_DEC : F_TIDX;")
    a("                end")
    a("                F_CLR: if (barrier_full) begin")
    a("                    ras_clear <= 1'b1;")
    a("                    st <= F_RD;")
    a("                    ret <= F_DEC;")
    a("                end")
    if ext:
        a("                F_XADDR: begin")
        a("                    if (xstore) begin")
        a("                        xaddr <= cmd_q[22:0];")
        a("                        adv;")
        a("                        st <= F_RD;")
        a("                        ret <= (xcount == 24'd0) ? F_DEC : F_SDATA;")
        a("                    end else if (xcount == 24'd0 || src_call) begin")
        a("                        adv;  // empty or nested CALL: ignored")
        a("                        st <= F_RD;")
        a("                        ret <= F_DEC;")
        a("                    end else if (!wr_pend && reader_idle) begin")
        a("                        // stores land before the range is read back")
        a("                        adv;")
        a("                        rd_block <= {cmd_q[22:2], 2'b00};")
        a("                        skip <= cmd_q[1:0];")
        a("                        fetch_left <= xcount;")
        a("                        fifo_rp <= fifo_wp;")
        a("                        src_call <= 1'b1;")
        a("                        call_left <= xcount;")
        a("                        st <= F_RD;")
        a("                        ret <= F_DEC;")
        a("                    end")
        a("                end")
        a("                F_SDATA: if (!wr_pend) begin")
        a("                    wr_pend <= 1'b1;")
        a("                    wr_addr_r <= xaddr;")
        a("                    wr_data_r <= cmd_q;")
        a("                    xaddr <= xaddr + 23'd1;")
        a("                    xcount <= xcount - 24'd1;")
        a("                    adv;")
        a("                    st <= F_RD;")
        a("                    ret <= (xcount == 24'd1) ? F_DEC : F_SDATA;")
        a("                end")
    a("                F_END: if (barrier_full && !ras_clear) st <= F_IDLE;")
    a("                default: st <= F_IDLE;")
    a("            endcase")
    a("        end")
    a("    end")
    a("endmodule")
    return "\n".join(L) + "\n"


# =============================================================================
# wgpu_core.v -- a geometry core as a WAU core: station + processor
# =============================================================================
def _render_core() -> str:
    return f"""`timescale 1ns/1ps
`include "wgpu_defs.vh"

// One geometry core seen as a WAU core: the station side takes control
// packets off its router's local port (register writes, start) and turns
// the processor's OUT words and its end of job into data-plane packets for
// the coordinator hub (dst = HUB_DST, all ones). The processor never waits
// on anything but its own local port, exactly like wau_core_station.
module wgpu_core #(
    parameter CORE_INDEX = 0
) (
    input  wire        clk,
    input  wire        rst_n,
    // control plane (router local out)
    input  wire        ctl_valid,
    output wire        ctl_ready,
    input  wire [{CTRL_WIDTH - 1}:0] ctl_payload,
    // data plane (router local in)
    output wire        res_valid,
    input  wire        res_ready,
    output wire [{CORE_ID_WIDTH - 1}:0] res_dst,
    output wire [{DATA_WIDTH - 1}:0] res_payload,
    output wire        busy
);
    wire start = ctl_valid & ctl_payload[{CTRL_START_BIT}];
    wire ext_we = ctl_valid & ctl_payload[{CTRL_WE_BIT}];
    wire done_pulse, culled, out_valid;
    wire [7:0] out_port;
    wire [31:0] out_data;
    reg done_pend;

    // The coordinator only writes a core it knows to be idle, so a control
    // packet is always taken on arrival.
    assign ctl_ready = 1'b1;

    wgpu_gp gp_u (
        .clk(clk), .rst_n(rst_n),
        .start(start), .entry(ctl_payload[{CTRL_ENTRY_LSB + 8}:{CTRL_ENTRY_LSB}]),
        .busy(busy), .done_pulse(done_pulse), .culled(culled),
        .ext_we(ext_we), .ext_waddr(ctl_payload[{CTRL_WADDR_LSB + 6}:{CTRL_WADDR_LSB}]),
        .ext_wdata(ctl_payload[{CTRL_DATA_LSB + 31}:{CTRL_DATA_LSB}]),
        .out_valid(out_valid), .out_port(out_port), .out_data(out_data),
        .out_ready(res_ready)
    );

    // OUT words and the end-of-job report never overlap: END follows the
    // last OUT, which has already been accepted when it executes.
    wire done_now = done_pulse | done_pend;
    assign res_valid = out_valid | done_now;
    assign res_dst = {{{CORE_ID_WIDTH}{{1'b1}}}};
    assign res_payload = out_valid
        ? {{CORE_INDEX[{CORE_ID_WIDTH - 1}:0], 1'b0, out_port[4:0], out_data}}
        : {{CORE_INDEX[{CORE_ID_WIDTH - 1}:0], 1'b1, 5'd0, 31'd0, culled}};

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) done_pend <= 1'b0;
        else if (done_pulse && !res_ready) done_pend <= 1'b1;
        else if (done_pend && res_ready && !out_valid) done_pend <= 1'b0;
    end
endmodule
"""


# =============================================================================
# wgpu_lane.v -- one pixel lane
# =============================================================================
def _render_lane(cfg: GpuConfig) -> str:
    f = cfg.features
    attrs = lane_attributes(cfg)
    aw = cfg.block_addr_bits
    ports = []
    for k, width in attrs:
        ports.append(f"    input  wire [{width - 1}:0] bus_{_ATTR_NAMES[k]},")
    if not f.gouraud:
        ports.append("    input  wire [7:0]  flat_r,")
        ports.append("    input  wire [7:0]  flat_g,")
        ports.append("    input  wire [7:0]  flat_b,")
    regs = "\n".join(f"    reg [{w - 1}:0] acc_{_ATTR_NAMES[k]};" for k, w in attrs)
    clr = "\n".join(f"            acc_{_ATTR_NAMES[k]} <= {w}'d0;" for k, w in attrs)
    add = "\n".join(
        f"            acc_{_ATTR_NAMES[k]} <= acc_{_ATTR_NAMES[k]} + bus_{_ATTR_NAMES[k]};" for k, w in attrs
    )
    e = EDGE_BITS - 1
    body = [
        f"    wire in_tri = ~acc_e0[{e}] & ~acc_e1[{e}] & ~acc_e2[{e}];",
    ]
    if f.gouraud:
        top = COLOR_BITS - 1
        for ch in "rgb":
            body.append(
                f"    wire [7:0] c8_{ch} = acc_{ch}[{top}] ? 8'd0 : (acc_{ch}[{COLOR_FRAC + 8}] ? 8'hFF : "
                f"acc_{ch}[{COLOR_FRAC + 7}:{COLOR_FRAC}]);"
            )
    else:
        for ch in "rgb":
            body.append(f"    wire [7:0] c8_{ch} = flat_{ch};")
    if f.dither:
        body += [
            "    wire [8:0] dr = {1'b0, c8_r} + (9'd2 * DITHER);",
            "    wire [8:0] dg = {1'b0, c8_g} + (9'd2 * DITHER);",
            "    wire [8:0] db = {1'b0, c8_b} + (9'd4 * DITHER);",
            "    wire [2:0] q_r = dr[8] ? 3'd7 : dr[7:5];",
            "    wire [2:0] q_g = dg[8] ? 3'd7 : dg[7:5];",
            "    wire [1:0] q_b = db[8] ? 2'd3 : db[7:6];",
        ]
    else:
        body += [
            "    wire [2:0] q_r = c8_r[7:5];",
            "    wire [2:0] q_g = c8_g[7:5];",
            "    wire [1:0] q_b = c8_b[7:6];",
        ]
    body.append("    wire [7:0] color = {q_r, q_g, q_b};")
    zt = DEPTH_BITS - 1
    if f.depth_test:
        body.append(
            f"    wire [15:0] z16 = acc_z[{zt}] ? 16'd0 : acc_z[{DEPTH_FRAC + 15}:{DEPTH_FRAC}];"
        )
    s1 = [
        "    reg s1_in;",
        "    reg [7:0] s1_c;",
        "    always @(posedge clk) begin",
        "        s1_in <= s0_valid & in_tri;",
        "        s1_c <= color;",
    ]
    if f.depth_test:
        s1.insert(2, "    reg [15:0] s1_z;")
        s1.append("        s1_z <= z16;")
    s1.append("    end")
    if f.depth_test:
        zmem = f"""
    // This lane's slice of the depth buffer (one word per block).
    reg [15:0] zmem [0:{cfg.depth - 1}];
    reg [15:0] zq;
    integer zi;
    initial begin
        for (zi = 0; zi < {cfg.depth}; zi = zi + 1) zmem[zi] = 16'hFFFF;
    end
    always @(posedge clk) zq <= zmem[s0_addr];
    wire pass = ~ztest | (s1_z < zq);
    assign hit = s1_in & pass;
    wire z_we = s1_clear | (hit & zwrite);
    wire [15:0] z_wd = s1_clear ? 16'hFFFF : s1_z;
    always @(posedge clk) begin
        if (z_we) zmem[s1_addr] <= z_wd;
    end"""
    else:
        zmem = "\n    assign hit = s1_in;"
    return f"""`timescale 1ns/1ps
`include "wgpu_defs.vh"

// One pixel lane. All lanes step in lockstep on broadcast increments; a lane
// only owns accumulators ({', '.join(_ATTR_NAMES[k] for k, _ in attrs)}),
// the inside/depth test and its slice of the depth buffer. LANE_I/LANE_J
// select its init enables; DITHER is its folded 4x4 Bayer threshold.
module wgpu_lane #(
    parameter integer LANE_I = 0,
    parameter integer LANE_J = 0,
    parameter integer DITHER = 0
) (
    input  wire        clk,
    input  wire        clr,
    input  wire        en_all,
    input  wire [{cfg.lanes_x - 1}:0] xmask,
    input  wire [{cfg.lanes_y - 1}:0] ymask,
{chr(10).join(ports)}
    input  wire        s0_valid,
    input  wire [{aw - 1}:0] s0_addr,
    input  wire [{aw - 1}:0] s1_addr,
    input  wire        s1_clear,
    input  wire [7:0]  clear_color,
    input  wire        ztest,
    input  wire        zwrite,
    output wire        c_we,
    output wire [7:0]  c_wdata,
    output wire        tested,
    output wire        hit
);
    wire en = en_all | xmask[LANE_I] | ymask[LANE_J];
{regs}
    always @(posedge clk) begin
        if (clr) begin
{clr}
        end else if (en) begin
{add}
        end
    end
{chr(10).join(body)}
{chr(10).join(s1)}
{zmem}
    assign tested = s1_in;
    assign c_we = s1_clear | hit;
    assign c_wdata = s1_clear ? clear_color : s1_c;
endmodule
"""


# =============================================================================
# wgpu_raster.v -- lockstep sequencer + lane array + colour buffer + readback
# =============================================================================
def _popcount_expr(signal: str, count: int, width: int) -> str:
    return " + ".join(f"{{{{{width - 1}{{1'b0}}}}, {signal}[{i}]}}" for i in range(count))


def _render_raster(cfg: GpuConfig) -> str:
    f = cfg.features
    attrs = lane_attributes(cfg)
    aw = cfg.block_addr_bits
    lw = cfg.lane_bits
    bxb, byb = cfg.bx_bits, cfg.by_bits
    n = cfg.lanes
    nx, ny = cfg.lanes_x, cfg.lanes_y
    cw = max(1, n.bit_length())
    lines: list[str] = []
    a = lines.append
    a("`timescale 1ns/1ps")
    a('`include "wgpu_defs.vh"')
    a("")
    a(f"// Raster array: {n} lanes ({nx}x{ny}) stepping in lockstep over the")
    a("// triangle's lane-aligned block bounding box in serpentine order. Every")
    a("// increment is computed once here and broadcast; lanes only add.")
    a("module wgpu_raster (")
    a("    input  wire        clk,")
    a("    input  wire        rst_n,")
    a("    input  wire        param_we,")
    a("    input  wire [4:0]  param_idx,")
    a("    input  wire [31:0] param_data,")
    a("    input  wire        start,")
    a("    input  wire        clear_start,")
    a("    input  wire [7:0]  clear_color,")
    a("    input  wire        ztest,")
    a("    input  wire        zwrite,")
    a("    output wire        busy,")
    a("    output wire        trav_active,")
    a(f"    output wire [{cw - 1}:0] tested_count,")
    a(f"    output wire [{cw - 1}:0] hit_count,")
    a("    input  wire        rb_clk,")
    a(f"    input  wire [{aw + lw - 1}:0] rb_addr,")
    a("    output reg  [7:0]  rb_data")
    a(");")
    a("    localparam [2:0] R_IDLE = 3'd0, R_CLR = 3'd1, R_LOAD = 3'd2, R_XI = 3'd3,")
    a("                     R_YJ = 3'd4, R_TRAV = 3'd5, R_DRAIN = 3'd6, R_CLEAR = 3'd7;")
    a("    localparam [2:0] B_ORG = 3'd0, B_DX = 3'd1, B_DY = 3'd2, B_DXN = 3'd3, B_NDXN = 3'd4, B_DYN = 3'd5;")
    a("")
    a("    // ---- parameters written by the setup program's OUT ports ----------")
    for k, w in attrs:
        nm = _ATTR_NAMES[k]
        a(f"    reg [{w - 1}:0] org_{nm}, dx_{nm}, dy_{nm};")
    if not f.gouraud:
        a(f"    reg [{COLOR_BITS - 1}:0] org_r, org_g, org_b;")
    a(f"    reg [{bxb - 1}:0] bx0, bx1;")
    a(f"    reg [{byb - 1}:0] by0, by1;")
    a("    always @(posedge clk or negedge rst_n) begin")
    a("        if (!rst_n) begin")
    for k, w in attrs:
        nm = _ATTR_NAMES[k]
        a(f"            org_{nm} <= {w}'d0; dx_{nm} <= {w}'d0; dy_{nm} <= {w}'d0;")
    if not f.gouraud:
        a(f"            org_r <= {COLOR_BITS}'d0; org_g <= {COLOR_BITS}'d0; org_b <= {COLOR_BITS}'d0;")
    a(f"            bx0 <= {bxb}'d0; bx1 <= {bxb}'d0; by0 <= {byb}'d0; by1 <= {byb}'d0;")
    a("        end else if (param_we) begin")
    a("            case (param_idx)")
    for k, w in attrs:
        nm = _ATTR_NAMES[k]
        a(f"                5'd{k}: org_{nm} <= param_data[{w - 1}:0];")
        a(f"                5'd{7 + k}: dx_{nm} <= param_data[{w - 1}:0];")
        a(f"                5'd{14 + k}: dy_{nm} <= param_data[{w - 1}:0];")
    if not f.gouraud:
        for k, ch in ((4, "r"), (5, "g"), (6, "b")):
            a(f"                5'd{k}: org_{ch} <= param_data[{COLOR_BITS - 1}:0];")
    a(f"                5'd{PARAM_BX0}: bx0 <= param_data[{bxb - 1}:0];")
    a(f"                5'd{PARAM_BY0}: by0 <= param_data[{byb - 1}:0];")
    a(f"                5'd{PARAM_BX1}: bx1 <= param_data[{bxb - 1}:0];")
    a(f"                5'd{PARAM_BY1}: by1 <= param_data[{byb - 1}:0];")
    a("                default: ;")
    a("            endcase")
    a("        end")
    a("    end")
    a("")
    a("    // ---- sequencer ------------------------------------------------------")
    a("    reg [2:0] st;")
    a("    reg [5:0] k;")
    a(f"    reg [{bxb - 1}:0] bx;")
    a(f"    reg [{byb - 1}:0] by;")
    a("    reg dir;")
    a(f"    reg [{aw - 1}:0] caddr;")
    a("    reg dcnt;")
    a("    wire row_end = dir ? (bx == bx1) : (bx == bx0);")
    a("    wire last = row_end & (by == by1);")
    a("    wire l_clr = (st == R_CLR);")
    a("    wire en_all = (st == R_LOAD) | ((st == R_TRAV) & ~last);")
    a("    reg [2:0] bsel;")
    a("    always @(*) begin")
    a("        case (st)")
    a("            R_LOAD: bsel = B_ORG;")
    a("            R_XI: bsel = B_DX;")
    a("            R_YJ: bsel = B_DY;")
    a("            default: bsel = row_end ? B_DYN : (dir ? B_DXN : B_NDXN);")
    a("        endcase")
    a("    end")
    a(f"    wire [{nx - 1}:0] xmask;")
    a(f"    wire [{ny - 1}:0] ymask;")
    for i in range(nx):
        a(f"    assign xmask[{i}] = (st == R_XI) && (k <= 6'd{i});")
    for j in range(ny):
        a(f"    assign ymask[{j}] = (st == R_YJ) && (k <= 6'd{j});")
    a("    wire s0_valid = (st == R_TRAV);")
    a(f"    wire [{aw - 1}:0] s0_addr = {{by, bx}};")
    a(f"    reg [{aw - 1}:0] s1_addr;")
    a("    reg s1_clear;")
    a("    assign busy = (st != R_IDLE);")
    a("    assign trav_active = s0_valid;")
    after_load = "R_XI" if nx > 1 else ("R_YJ" if ny > 1 else "R_TRAV")
    after_xi = "R_YJ" if ny > 1 else "R_TRAV"
    a("    always @(posedge clk or negedge rst_n) begin")
    a("        if (!rst_n) begin")
    a(f"            st <= R_IDLE; k <= 6'd0; bx <= {bxb}'d0; by <= {byb}'d0; dir <= 1'b1;")
    a(f"            caddr <= {aw}'d0; dcnt <= 1'b0; s1_addr <= {aw}'d0; s1_clear <= 1'b0;")
    a("        end else begin")
    a("            s1_addr <= (st == R_CLEAR) ? caddr : s0_addr;")
    a("            s1_clear <= (st == R_CLEAR);")
    a("            case (st)")
    a("                R_IDLE: begin")
    a("                    if (start) begin")
    a("                        st <= R_CLR; bx <= bx0; by <= by0; dir <= 1'b1;")
    a("                    end else if (clear_start) begin")
    a(f"                        st <= R_CLEAR; caddr <= {aw}'d0;")
    a("                    end")
    a("                end")
    a("                R_CLR: st <= R_LOAD;")
    a(f"                R_LOAD: begin st <= {after_load}; k <= 6'd1; end")
    a(f"                R_XI: if (k == 6'd{nx - 1}) begin st <= {after_xi}; k <= 6'd1; end else k <= k + 6'd1;")
    a(f"                R_YJ: if (k == 6'd{ny - 1}) st <= R_TRAV; else k <= k + 6'd1;")
    a("                R_TRAV: begin")
    a("                    if (last) begin st <= R_DRAIN; dcnt <= 1'b0; end")
    a(f"                    else if (row_end) begin by <= by + {byb}'d1; dir <= ~dir; end")
    a(f"                    else bx <= dir ? bx + {bxb}'d1 : bx - {bxb}'d1;")
    a("                end")
    a("                R_DRAIN: if (dcnt) st <= R_IDLE; else dcnt <= 1'b1;")
    a(f"                R_CLEAR: if (caddr == {aw}'d{cfg.depth - 1}) begin st <= R_DRAIN; dcnt <= 1'b0; end")
    a(f"                         else caddr <= caddr + {aw}'d1;")
    a("                default: st <= R_IDLE;")
    a("            endcase")
    a("        end")
    a("    end")
    a("")
    a("    // ---- broadcast increment buses (computed once for all lanes) -------")
    for k, w in attrs:
        nm = _ATTR_NAMES[k]
        a(f"    wire [{w - 1}:0] dxn_{nm} = dx_{nm} << {cfg.log2_nx};")
        a(f"    wire [{w - 1}:0] dyn_{nm} = dy_{nm} << {cfg.log2_ny};")
        a(f"    reg  [{w - 1}:0] bus_{nm};")
        a("    always @(*) begin")
        a("        case (bsel)")
        a(f"            B_ORG: bus_{nm} = org_{nm};")
        a(f"            B_DX: bus_{nm} = dx_{nm};")
        a(f"            B_DY: bus_{nm} = dy_{nm};")
        a(f"            B_DXN: bus_{nm} = dxn_{nm};")
        a(f"            B_NDXN: bus_{nm} = -dxn_{nm};")
        a(f"            default: bus_{nm} = dyn_{nm};")
        a("        endcase")
        a("    end")
    if not f.gouraud:
        top = COLOR_BITS - 1
        for ch in "rgb":
            a(
                f"    wire [7:0] flat_{ch} = org_{ch}[{top}] ? 8'd0 : (org_{ch}[{COLOR_FRAC + 8}] ? 8'hFF : "
                f"org_{ch}[{COLOR_FRAC + 7}:{COLOR_FRAC}]);"
            )
    a("")
    a("    // ---- lanes ------------------------------------------------------------")
    a(f"    wire [{n - 1}:0] c_we;")
    a(f"    wire [{8 * n - 1}:0] c_wdata;")
    a(f"    wire [{n - 1}:0] tested;")
    a(f"    wire [{n - 1}:0] hit;")
    for lane in range(n):
        i, j = lane % nx, lane // nx
        dither = BAYER4[j & 3][i & 3] if f.dither else 0
        conns = [
            ".clk(clk)", ".clr(l_clr)", ".en_all(en_all)", ".xmask(xmask)", ".ymask(ymask)",
        ]
        conns += [f".bus_{_ATTR_NAMES[k]}(bus_{_ATTR_NAMES[k]})" for k, _ in attrs]
        if not f.gouraud:
            conns += [".flat_r(flat_r)", ".flat_g(flat_g)", ".flat_b(flat_b)"]
        conns += [
            ".s0_valid(s0_valid)", ".s0_addr(s0_addr)", ".s1_addr(s1_addr)", ".s1_clear(s1_clear)",
            ".clear_color(clear_color)", ".ztest(ztest)", ".zwrite(zwrite)",
            f".c_we(c_we[{lane}])", f".c_wdata(c_wdata[{8 * lane + 7}:{8 * lane}])",
            f".tested(tested[{lane}])", f".hit(hit[{lane}])",
        ]
        a(f"    wgpu_lane #(.LANE_I({i}), .LANE_J({j}), .DITHER({dither})) lane_{lane} (")
        a("        " + ",\n        ".join(conns))
        a("    );")
    a("")
    a(f"    assign tested_count = {_popcount_expr('tested', n, cw)};")
    a(f"    assign hit_count = {_popcount_expr('hit', n, cw)};")
    a("")
    a("    // ---- colour buffer: one RAM per lane pair, byte enable per lane ----")
    a(f"    wire [{aw - 1}:0] rb_block = rb_addr[{aw + lw - 1}:{lw}];")
    a(f"    reg  [{lw - 1}:0] rb_lane_q;")
    a(f"    always @(posedge rb_clk) rb_lane_q <= rb_addr[{lw - 1}:0];")
    pairs = n // 2
    a(f"    wire [{16 * pairs - 1}:0] pair_q;")
    for p in range(pairs):
        a(f"    wgpu_ram_be #(.AW({aw})) cram_{p} (")
        a(f"        .wclk(clk), .we(c_we[{2 * p}] | c_we[{2 * p + 1}]), .be({{c_we[{2 * p + 1}], c_we[{2 * p}]}}),")
        a(f"        .waddr(s1_addr), .wdata(c_wdata[{16 * p + 15}:{16 * p}]),")
        a(f"        .rclk(rb_clk), .raddr(rb_block), .q(pair_q[{16 * p + 15}:{16 * p}])")
        a("    );")
    a("    always @(*) begin")
    a("        case (rb_lane_q)")
    for lane in range(n):
        a(f"            {lw}'d{lane}: rb_data = pair_q[{8 * lane + 7}:{8 * lane}];")
    a("            default: rb_data = 8'd0;")
    a("        endcase")
    a("    end")
    a("endmodule")
    return "\n".join(lines) + "\n"


# =============================================================================
# wgpu_top.v -- MMIO register file, counters, instances
# =============================================================================
_TOP = """`timescale 1ns/1ps
`include "wgpu_defs.vh"

// WGPU top: MMIO register file + event counters around the command
// processor, geometry processor and raster array. Bulk traffic (command
// stream, framebuffer readback) uses the separate side-band ports, clocked
// by the host link (JTAG TCK on the board). The command buffer is a ring: a
// kick runs until the next END, consuming words as the link delivers them.
//
// MMIO map (word addresses):
//   0x00 CTRL    W  bit0 kick (ignored while busy), bit1 clear counters,
//                   bit2 clear the overflow flag
//   0x01 STATUS  R  bit0 busy, bit1 done (sticky until next kick),
//                   bit2 overflow (host wrote more than the ring holds; sticky)
//   0x02 RDCOUNT R  command words consumed (free-running, 16 bit)
//   0x03 ID      R  0x57475055 ("WGPU")
//   0x04 LANES   R  {lanes_y[15:0], lanes_x[15:0]}
//   0x05 SIZE    R  {height[15:0], width[15:0]}
//   0x06 FEATURE R  bit0 depth, bit1 gouraud, bit2 dither
//   0x07 CMDWRDS R  command-buffer words
//   0x08 CYCLES  R  clocks from the last kick to idle (includes STARVED)
//   0x09 GPBUSY  R  clocks with at least one geometry core busy
//   0x0A RSBUSY  R  raster-array busy clocks
//   0x0B VERTS   R  vertices shaded
//   0x0C TRIS    R  triangles set up
//   0x0D CULLED  R  triangles culled by the setup program
//   0x0E RASTER  R  triangles rasterized
//   0x0F PIXTEST R  lane samples inside a triangle
//   0x10 PIXWR   R  samples that passed the depth test and were written
//   0x11 STEPS   R  lockstep traversal positions
//   0x12 VERSION R  emitter/ABI version
//   0x13 GPCORES R  number of geometry cores
//   0x14 WRCOUNT R  command words written by the host link (synchronised)
//   0x15 STARVED R  clocks since the last kick spent waiting for command words
//   0x16 MEMRD   R  words read from external command memory (CALL)
//   0x17 MEMWR   R  words written to external command memory (STORE)
//   0x18 EXTWRDS R  external command-memory size in words (0 = none)
//   0x19 MEMTUNE RW memory-controller tuning nibble (board-defined; 0 = default)
//   0x1A MEMLAST R  last word read from external command memory
module wgpu_top (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        mmio_read,
    input  wire        mmio_write,
    input  wire [7:0]  mmio_address,
    input  wire [31:0] mmio_writedata,
    output reg  [31:0] mmio_readdata,
    output reg         mmio_readdatavalid,
    input  wire        cmd_wr_clk,
    input  wire        cmd_wr_en,
    input  wire [15:0] cmd_wr_index,
    input  wire [31:0] cmd_wr_data,
    input  wire [15:0] cmd_wr_count,
    output wire [15:0] cmd_rd_count,
    input  wire        rb_clk,
    input  wire [@@FBP1@@:0] rb_addr,
    output wire [7:0]  rb_data,
@@MEM_PORTS@@
    output wire        status_busy,
    output wire        status_done
);
    reg kick;
    reg done_sticky;
    reg clear_counters;
    reg clear_overflow;
    wire front_starved, front_overflow;
    wire [15:0] front_rd_count, front_wr_count;
    reg [31:0] c_starved;
    reg [31:0] c_memrd, c_memwr;
@@MEM_REGS@@
    reg [31:0] c_cycles, c_gp, c_rs, c_verts, c_tris, c_cull, c_rast, c_pixt, c_pixw, c_steps;

    wire front_busy;
    wire [@@N1@@:0] gp_busy;
@@FABRIC_WIRES@@
    wire [@@VW1@@:0] ev_vert_n;
    wire param_we;
    wire [4:0] param_idx;
    wire [31:0] param_data;
    wire ras_start, ras_clear, ras_busy, ztest, zwrite, trav_active;
    wire [7:0] clear_color;
    wire [@@CW1@@:0] tested_count, hit_count;
    wire ev_tri, ev_cull, ev_rast;

    wgpu_front front_u (
        .clk(clk), .rst_n(rst_n),
        .cmd_wr_clk(cmd_wr_clk), .cmd_wr_en(cmd_wr_en), .cmd_wr_index(cmd_wr_index), .cmd_wr_data(cmd_wr_data),
        .cmd_wr_count(cmd_wr_count), .cmd_rd_count(cmd_rd_count),
        .kick(kick), .clear_overflow(clear_overflow), .busy(front_busy), .starved(front_starved),
        .overflow(front_overflow), .rd_count(front_rd_count), .wr_count(front_wr_count),
        .hub_ctl_valid(hub_ctl_valid), .hub_ctl_ready(hub_ctl_ready), .hub_ctl_dst(hub_ctl_dst), .hub_ctl_payload(hub_ctl_payload),
        .hub_res_valid(hub_res_valid), .hub_res_ready(hub_res_ready), .hub_res_payload(hub_res_payload),
        .param_we(param_we), .param_idx(param_idx), .param_data(param_data),
        .ras_start(ras_start), .ras_clear(ras_clear), .clear_color(clear_color),
        .ztest(ztest), .zwrite(zwrite), .ras_busy(ras_busy),
@@MEM_CONN@@        .ev_vert_n(ev_vert_n), .ev_tri(ev_tri), .ev_cull(ev_cull), .ev_rast(ev_rast)
    );

@@GP_INSTANCES@@

    wgpu_raster raster_u (
        .clk(clk), .rst_n(rst_n),
        .param_we(param_we), .param_idx(param_idx), .param_data(param_data),
        .start(ras_start), .clear_start(ras_clear), .clear_color(clear_color),
        .ztest(ztest), .zwrite(zwrite), .busy(ras_busy), .trav_active(trav_active),
        .tested_count(tested_count), .hit_count(hit_count),
        .rb_clk(rb_clk), .rb_addr(rb_addr), .rb_data(rb_data)
    );

    assign status_busy = front_busy;
    assign status_done = done_sticky;

    reg busy_d;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            kick <= 1'b0;
            clear_overflow <= 1'b0;
            c_starved <= 32'd0;
            c_memrd <= 32'd0;
            c_memwr <= 32'd0;@@MEM_RESET@@
            done_sticky <= 1'b0;
            clear_counters <= 1'b0;
            busy_d <= 1'b0;
            mmio_readdata <= 32'd0;
            mmio_readdatavalid <= 1'b0;
            c_cycles <= 32'd0; c_gp <= 32'd0; c_rs <= 32'd0; c_verts <= 32'd0; c_tris <= 32'd0;
            c_cull <= 32'd0; c_rast <= 32'd0; c_pixt <= 32'd0; c_pixw <= 32'd0; c_steps <= 32'd0;
        end else begin
            kick <= 1'b0;
            clear_counters <= 1'b0;
            clear_overflow <= 1'b0;
            busy_d <= front_busy;
            if (mmio_write) begin
                case (mmio_address)
                    8'h00: begin
                        if (mmio_writedata[0] && !front_busy) begin
                            kick <= 1'b1;
                            done_sticky <= 1'b0;
                        end
                        clear_counters <= mmio_writedata[1];
                        clear_overflow <= mmio_writedata[2];
                    end@@MEM_WRITES@@
                    default: ;
                endcase
            end
            if (busy_d && !front_busy) done_sticky <= 1'b1;
            if (clear_counters) begin
                c_cycles <= 32'd0; c_gp <= 32'd0; c_rs <= 32'd0; c_verts <= 32'd0; c_tris <= 32'd0;
                c_cull <= 32'd0; c_rast <= 32'd0; c_pixt <= 32'd0; c_pixw <= 32'd0; c_steps <= 32'd0;
                c_starved <= 32'd0;
                c_memrd <= 32'd0;
                c_memwr <= 32'd0;
            end else begin@@MEM_COUNT@@
                if (kick) c_starved <= 32'd0;
                else if (front_starved) c_starved <= c_starved + 32'd1;
                if (kick) c_cycles <= 32'd0;
                else if (front_busy) c_cycles <= c_cycles + 32'd1;
                if (|gp_busy) c_gp <= c_gp + 32'd1;
                if (ras_busy) c_rs <= c_rs + 32'd1;
                c_verts <= c_verts + {{@@VWPAD@@{1'b0}}, ev_vert_n};
                if (ev_tri) c_tris <= c_tris + 32'd1;
                if (ev_cull) c_cull <= c_cull + 32'd1;
                if (ev_rast) c_rast <= c_rast + 32'd1;
                c_pixt <= c_pixt + {{@@CWPAD@@{1'b0}}, tested_count};
                c_pixw <= c_pixw + {{@@CWPAD@@{1'b0}}, hit_count};
                if (trav_active) c_steps <= c_steps + 32'd1;
            end
            mmio_readdatavalid <= mmio_read;
            if (mmio_read) begin
                case (mmio_address)
                    8'h01: mmio_readdata <= {29'd0, front_overflow, done_sticky, front_busy};
                    8'h02: mmio_readdata <= {16'd0, front_rd_count};
                    8'h03: mmio_readdata <= `WGPU_ID;
                    8'h04: mmio_readdata <= {16'd@@NY@@, 16'd@@NX@@};
                    8'h05: mmio_readdata <= {16'd@@H@@, 16'd@@W@@};
                    8'h06: mmio_readdata <= 32'd@@FEAT@@;
                    8'h07: mmio_readdata <= 32'd@@CMDW@@;
                    8'h08: mmio_readdata <= c_cycles;
                    8'h09: mmio_readdata <= c_gp;
                    8'h0A: mmio_readdata <= c_rs;
                    8'h0B: mmio_readdata <= c_verts;
                    8'h0C: mmio_readdata <= c_tris;
                    8'h0D: mmio_readdata <= c_cull;
                    8'h0E: mmio_readdata <= c_rast;
                    8'h0F: mmio_readdata <= c_pixt;
                    8'h10: mmio_readdata <= c_pixw;
                    8'h11: mmio_readdata <= c_steps;
                    8'h12: mmio_readdata <= 32'd3;
                    8'h13: mmio_readdata <= 32'd@@N@@;
                    8'h14: mmio_readdata <= {16'd0, front_wr_count};
                    8'h15: mmio_readdata <= c_starved;
                    8'h16: mmio_readdata <= c_memrd;
                    8'h17: mmio_readdata <= c_memwr;
                    8'h18: mmio_readdata <= 32'd@@EXTW@@;@@MEM_READS@@
                    default: mmio_readdata <= 32'd0;
                endcase
            end
        end
    end
endmodule
"""


def _render_top(cfg: GpuConfig) -> str:
    cw = max(1, cfg.lanes.bit_length())
    f = cfg.features
    n = cfg.geometry_cores
    vw = max(1, n.bit_length())
    lc = cfg.fabric_lines
    idw = CORE_ID_WIDTH
    fabric_wires = f"""    // ---- WAU fabric: {n} geometry core(s) as a {cfg.line_size} x {lc} WAU grid ----
    // Two wau_highway_mesh planes in the `lines` topology, as in a WAU build:
    // control (coordinator hubs -> cores) and data (cores -> coordinator hubs).
    wire [{lc - 1}:0] hub_ctl_valid, hub_ctl_ready, hub_res_valid, hub_res_ready;
    wire [{lc * idw - 1}:0] hub_ctl_dst, hub_res_dst;
    wire [{lc * CTRL_WIDTH - 1}:0] hub_ctl_payload;
    wire [{lc * DATA_WIDTH - 1}:0] hub_res_payload;
    wire [{n - 1}:0] ctl_valid, ctl_ready, res_valid, res_ready;
    wire [{n * idw - 1}:0] ctl_dst, res_dst;
    wire [{n * CTRL_WIDTH - 1}:0] ctl_payload;
    wire [{n * DATA_WIDTH - 1}:0] res_payload;"""
    all_lines = f"{lc}'h{(1 << lc) - 1:x}"
    all_cores = f"{n}'h{(1 << n) - 1:x}"
    planes = {
        "ctl": (
            CTRL_WIDTH,
            f""".local_in_valid({n}'d0), .local_in_ready(), .local_in_dst({n * idw}'d0), .local_in_payload({n * CTRL_WIDTH}'d0),
        .local_out_valid(ctl_valid), .local_out_ready(ctl_ready), .local_out_dst(ctl_dst), .local_out_payload(ctl_payload),
        .hub_in_valid(hub_ctl_valid), .hub_in_ready(hub_ctl_ready), .hub_in_dst(hub_ctl_dst), .hub_in_payload(hub_ctl_payload),
        .hub_out_valid(), .hub_out_ready({all_lines}), .hub_out_dst(), .hub_out_payload(),""",
        ),
        "res": (
            DATA_WIDTH,
            f""".local_in_valid(res_valid), .local_in_ready(res_ready), .local_in_dst(res_dst), .local_in_payload(res_payload),
        .local_out_valid(), .local_out_ready({all_cores}), .local_out_dst(), .local_out_payload(),
        .hub_in_valid({lc}'d0), .hub_in_ready(), .hub_in_dst({lc * idw}'d0), .hub_in_payload({lc * DATA_WIDTH}'d0),
        .hub_out_valid(hub_res_valid), .hub_out_ready(hub_res_ready), .hub_out_dst(hub_res_dst), .hub_out_payload(hub_res_payload),""",
        ),
    }
    inst = []
    for plane, (width, ports) in planes.items():
        inst.append(f"""    wau_highway_mesh #(
        .GRID_X({cfg.line_size}), .GRID_Y({lc}), .GRID_Z(1), .CORE_COUNT({n}),
        .CORE_ID_WIDTH({idw}), .PAYLOAD_WIDTH({width}), .CONTRACT_BUS_ENABLE(0)
    ) {plane}_mesh_u (
        .clk(clk), .rst_n(rst_n),
        {ports}
        .contract_req({n}'d0), .contract_word({n * 18}'d0), .contract_call(), .contract_slot(),
        .contract_grant_valid(), .contract_grant_core(), .contract_grant_mode(), .contract_grant_remaining(),
        .contract_grant_count(), .contract_hold_cycles(), .contract_defer_count(),
        .router_hop_count(), .router_stall_count(), .router_local_delivered_count(), .router_forward_count()
    );""")
    for k in range(n):
        inst.append(
            f"""    wgpu_core #(.CORE_INDEX({k})) core_{k} (
        .clk(clk), .rst_n(rst_n),
        .ctl_valid(ctl_valid[{k}]), .ctl_ready(ctl_ready[{k}]),
        .ctl_payload(ctl_payload[{k * CTRL_WIDTH} +: {CTRL_WIDTH}]),
        .res_valid(res_valid[{k}]), .res_ready(res_ready[{k}]),
        .res_dst(res_dst[{k * idw} +: {idw}]), .res_payload(res_payload[{k * DATA_WIDTH} +: {DATA_WIDTH}]),
        .busy(gp_busy[{k}])
    );"""
        )
    ext = cfg.external_words > 0
    mem_ports = ""
    mem_conn = ""
    mem_count = ""
    if ext:
        mem_ports = """    // external command memory (word addressed; 4-word read bursts)
    output wire        mem_rd_req,
    output wire [22:0] mem_rd_addr,
    input  wire        mem_rd_ack,
    input  wire        mem_rvalid,
    input  wire [31:0] mem_rdata,
    output wire        mem_wr_req,
    output wire [22:0] mem_wr_addr,
    output wire [31:0] mem_wr_data,
    input  wire        mem_wr_ack,
    output reg  [3:0]  mem_tune,         // MMIO 0x19, implementation-defined (0 = default)"""
        mem_conn = """        .mem_rd_req(mem_rd_req), .mem_rd_addr(mem_rd_addr), .mem_rd_ack(mem_rd_ack),
        .mem_rvalid(mem_rvalid), .mem_rdata(mem_rdata),
        .mem_wr_req(mem_wr_req), .mem_wr_addr(mem_wr_addr), .mem_wr_data(mem_wr_data), .mem_wr_ack(mem_wr_ack),
"""
        mem_count = """
                if (mem_rvalid) begin
                    c_memrd <= c_memrd + 32'd1;
                    mem_last <= mem_rdata;
                end
                if (mem_wr_req && mem_wr_ack) c_memwr <= c_memwr + 32'd1;"""
    mem_regs = "    reg [31:0] mem_last;" if ext else ""
    mem_reads = (
        "\n                    8'h19: mmio_readdata <= {28'd0, mem_tune};"
        "\n                    8'h1A: mmio_readdata <= mem_last;"
        if ext
        else ""
    )
    mem_writes = "\n                    8'h19: mem_tune <= mmio_writedata[3:0];" if ext else ""
    mem_reset = "\n            mem_tune <= 4'd0;\n            mem_last <= 32'd0;" if ext else ""
    return _fill(
        _TOP,
        MEM_REGS=mem_regs,
        MEM_READS=mem_reads,
        MEM_WRITES=mem_writes,
        MEM_RESET=mem_reset,
        MEM_PORTS=mem_ports,
        MEM_CONN=mem_conn,
        MEM_COUNT=mem_count,
        EXTW=cfg.external_words,
        N=n,
        N1=n - 1,
        N8=8 * n - 1,
        N32=32 * n - 1,
        VW1=vw - 1,
        VWPAD=32 - vw,
        GP_INSTANCES="\n".join(inst),
        FABRIC_WIRES=fabric_wires,
        CAW1=cfg.cmd_addr_bits - 1,
        CAW=cfg.cmd_addr_bits,
        CAWPAD=32 - cfg.cmd_addr_bits,
        FBP1=cfg.block_addr_bits + cfg.lane_bits - 1,
        CW1=cw - 1,
        CWPAD=32 - cw,
        NX=cfg.lanes_x,
        NY=cfg.lanes_y,
        W=cfg.width,
        H=cfg.height,
        FEAT=int(f.depth_test) | (int(f.gouraud) << 1) | (int(f.dither) << 2),
        CMDW=cfg.cmd_words,
    )


# =============================================================================
# reports
# =============================================================================
def render_program_report(cfg: GpuConfig, image: ProgramImage) -> str:
    report = {
        "schema": "wgpu_program_v1",
        "project": cfg.project,
        "framebuffer": {"width": cfg.width, "height": cfg.height, "format": "rgb332"},
        "lanes": {"x": cfg.lanes_x, "y": cfg.lanes_y, "total": cfg.lanes},
        "features": {
            "depth_test": cfg.features.depth_test,
            "gouraud": cfg.features.gouraud,
            "dither": cfg.features.dither,
        },
        "memory": {
            "cmd_words": cfg.cmd_words,
            "vertex_slots": cfg.vertex_slots,
            "lane_words": cfg.depth,
        },
        "programs": list(cfg.programs),
        "entries": image.entries,
        "datapath_usage": image.usage(),
        "register_abi": ABI,
        "resources_estimate": estimate(cfg, image),
        "readback_order": "byte index = block_addr * lanes + lane; lane = j * lanes_x + i",
    }
    return json.dumps(report, indent=2, sort_keys=True) + "\n"


def emit_gpu_verilog(cfg: GpuConfig, image: ProgramImage, out_dir: str | Path) -> list[Path]:
    project = VerilogProject(header=VerilogHeader.spdx(_SPDX_IDENTIFIER, _LICENSE_REF_TEXT))
    project.add_verilog("wgpu_defs.vh", _render_defs(cfg, image))
    project.add_verilog("wgpu_ram_be.v", _RAM_BE)
    # The WAU highway fabric the geometry cores sit on: the same renderers,
    # hence the same modules, a WAU build emits for this grid shape.
    for name, text in render_fabric(cfg).items():
        project.add_verilog(name, text)
    project.add_verilog("wgpu_gp.v", _render_gp(cfg, image))
    project.add_verilog("wgpu_core.v", _render_core())
    project.add_verilog("wgpu_front.v", _render_front(cfg, image))
    project.add_verilog("wgpu_lane.v", _render_lane(cfg))
    project.add_verilog("wgpu_raster.v", _render_raster(cfg))
    project.add_verilog("wgpu_top.v", _render_top(cfg))
    project.add_file("wgpu_program.json", render_program_report(cfg, image))
    project.add_file("wgpu_rom.hex", "".join(f"{w:08X}\n" for w in image.words()))
    return project.emit(out_dir)


RTL_FILES = (
    *(name for name in FABRIC_FILES if name.endswith(".v")),
    "wgpu_ram_be.v",
    "wgpu_gp.v",
    "wgpu_core.v",
    "wgpu_front.v",
    "wgpu_lane.v",
    "wgpu_raster.v",
    "wgpu_top.v",
)
