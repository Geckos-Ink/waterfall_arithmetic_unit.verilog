// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// See LICENSE at the repository root.
//
// Behavioural x16 SDR SDRAM for simulation (IS42S16160B-like: 4 banks,
// 8192 rows, 512 columns). Implements LOAD MODE (burst length, CAS latency,
// single-location write), ACTIVATE, READ/WRITE with or without
// auto-precharge, PRECHARGE (one/all) and AUTO REFRESH, and $fatal()s on the
// protocol errors a controller can make: commands before LOAD MODE, ACTIVATE
// on an open bank, READ/WRITE to a closed bank, REFRESH with an open bank.
// Only the low 9 row bits are stored (2 MB), plenty for the tests.
// Read timing as on a real part: with CAS latency CL, beat 0 is driven tAC
// (5 ns) after the edge CL-1 clocks after the READ, so it can be sampled on
// edge READ+CL. (An earlier revision drove it one clock late; the DE0-Nano
// board run caught the mismatch.)

`timescale 1ns/1ps

module sdram_model (
    input  wire        clk,
    input  wire        cke,
    input  wire        cs_n,
    input  wire        ras_n,
    input  wire        cas_n,
    input  wire        we_n,
    input  wire [1:0]  ba,
    input  wire [12:0] addr,
    input  wire [1:0]  dqm,
    inout  wire [15:0] dq
);
    reg [15:0] mem [0:(1 << 20) - 1];
    reg [12:0] open_row [0:3];
    reg [3:0]  open_bank = 4'd0;
    reg        moded = 1'b0;
    integer    bl = 1;
    integer    cl = 2;
    reg        single_write = 1'b0;

    reg [15:0] dq_r = 16'd0;
    reg        dq_oe = 1'b0;
    assign dq = dq_oe ? dq_r : 16'hzzzz;

    integer rd_wait = 0;
    integer rd_left = 0;
    integer rd_k = 0;
    reg [1:0]  rd_ba;
    reg [12:0] rd_row;
    reg [8:0]  rd_col;
    reg        rd_ap;
    integer i;

    initial begin
        for (i = 0; i < (1 << 20); i = i + 1) mem[i] = 16'hDEAD;
    end

    function [19:0] idx(input [1:0] b, input [12:0] r, input [8:0] c);
        idx = {b, r[8:0], c};
    endfunction

    wire [3:0] c = {cs_n, ras_n, cas_n, we_n};

    always @(posedge clk) begin
        // ---- read data pipeline ----
        if (rd_left > 0 && rd_wait == 0) begin
            dq_r <= #5 mem[idx(rd_ba, rd_row, {rd_col[8:3], rd_col[2:0] + rd_k[2:0]})];
            dq_oe <= #5 1'b1;
            rd_k = rd_k + 1;
            rd_left = rd_left - 1;
            if (rd_left == 0 && rd_ap) open_bank[rd_ba] <= 1'b0;
        end else begin
            dq_oe <= #5 1'b0;
            if (rd_wait > 0) rd_wait = rd_wait - 1;
        end
        // ---- commands ----
        if (cke && !cs_n) begin
            case (c)
                4'b0000: begin  // LOAD MODE
                    if (open_bank != 4'd0) begin $display("SDRAM FAIL: MRS with open bank"); $fatal(1); end
                    bl = 1 << addr[2:0];
                    cl = addr[6:4];
                    single_write = addr[9];
                    moded = 1'b1;
                end
                4'b0011: begin  // ACTIVATE
                    if (!moded) begin $display("SDRAM FAIL: ACT before LOAD MODE"); $fatal(1); end
                    if (open_bank[ba]) begin $display("SDRAM FAIL: ACT on open bank %0d", ba); $fatal(1); end
                    open_bank[ba] <= 1'b1;
                    open_row[ba] <= addr;
                end
                4'b0101: begin  // READ
                    if (!open_bank[ba]) begin $display("SDRAM FAIL: READ on closed bank %0d", ba); $fatal(1); end
                    if (rd_left > 0) begin $display("SDRAM FAIL: READ during burst"); $fatal(1); end
                    rd_ba = ba;
                    rd_row = open_row[ba];
                    rd_col = addr[8:0];
                    rd_ap = addr[10];
                    rd_k = 0;
                    rd_left = bl;
                    rd_wait = cl - 2;
                end
                4'b0100: begin  // WRITE
                    if (!open_bank[ba]) begin $display("SDRAM FAIL: WRITE on closed bank %0d", ba); $fatal(1); end
                    if (!single_write && bl != 1) begin $display("SDRAM FAIL: burst writes not modelled"); $fatal(1); end
                    if (dqm == 2'b00) mem[idx(ba, open_row[ba], addr[8:0])] <= dq;
                    if (addr[10]) open_bank[ba] <= 1'b0;
                end
                4'b0010: begin  // PRECHARGE
                    if (addr[10]) open_bank <= 4'd0;
                    else open_bank[ba] <= 1'b0;
                end
                4'b0001: begin  // AUTO REFRESH
                    if (open_bank != 4'd0) begin $display("SDRAM FAIL: REFRESH with open bank"); $fatal(1); end
                end
                default: ;
            endcase
        end
    end
endmodule
