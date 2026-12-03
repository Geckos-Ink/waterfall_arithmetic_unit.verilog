// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// See LICENSE at the repository root.
//
// Minimal SDR SDRAM controller for a x16 part (DE0-Nano: IS42S16160B,
// 4 banks x 8192 rows x 512 columns = 32 MB), serving WGPU's word-addressed
// external command memory port.
//
//   read : 4 consecutive 32-bit words per request (address 4-word aligned):
//          ACTIVATE, READ burst-8 with auto-precharge, 4 rvalid pulses.
//   write: one 32-bit word per request: ACTIVATE, two single-location WRITEs
//          (low half, high half with auto-precharge).
//   refresh every REFRESH_CYCLES clocks; init = wait, PRECHARGE ALL,
//   8 x AUTO REFRESH, LOAD MODE (BL8, sequential, CL, single-location write).
//
// Clocking: commands leave registers on the rising edge of clk and the board
// drives the SDRAM clock with ~clk, so the SDRAM samples them half a cycle
// later. With CAS latency CL the SDRAM drives beat 0 tAC after its edge CL-1
// clocks after the READ; our rising edge half a period later captures it into
// dq_in_r, so beat 0 is visible RD_OFFSET = CL clocks after the READ cycle.
// (Board bring-up swept the offset over MMIO MEMTUNE: only CL captures all
// words; CL+1 reads the next beat.) Intended for
// slow clocks (the 25 MHz WGPU clock); every wait below is >= the datasheet
// minimum at <= 50 MHz. rd_offset_sel overrides the capture offset at run
// time (board bring-up: the real pad/clock-out delays decide the edge).
//
// Word address w (23 bits) -> half address {w, 1'b0}:
//   bank = w[22:21], row = w[20:8], column = {w[7:0], half}.

`timescale 1ns/1ps

module sdr_sdram_ctrl #(
    parameter integer INIT_CYCLES = 5000,   // >= 100 us of stable clock
    parameter integer REFRESH_CYCLES = 180, // < 7.8 us (8192 rows / 64 ms)
    parameter integer CL = 2,
    parameter integer RD_OFFSET = 2         // = CL; verified on the DE0-Nano (MMIO MEMTUNE sweep)
) (
    input  wire        clk,
    input  wire        rst_n,
    input  wire [3:0]  rd_offset_sel,  // 0 = RD_OFFSET, else capture offset override
    input  wire        rd_req,
    input  wire [22:0] rd_addr,
    output reg         rd_ack,
    output reg         rvalid,
    output reg  [31:0] rdata,
    input  wire        wr_req,
    input  wire [22:0] wr_addr,
    input  wire [31:0] wr_data,
    output reg         wr_ack,
    output reg         init_done,
    output reg         sd_cke,
    output reg         sd_cs_n,
    output reg         sd_ras_n,
    output reg         sd_cas_n,
    output reg         sd_we_n,
    output reg  [1:0]  sd_ba,
    output reg  [12:0] sd_addr,
    output wire [1:0]  sd_dqm,
    output reg  [15:0] sd_dq_out,
    output reg         sd_dq_oe,
    input  wire [15:0] sd_dq_in
);
    localparam [3:0] C_NOP = 4'b0111, C_ACT = 4'b0011, C_READ = 4'b0101, C_WRITE = 4'b0100,
                     C_PRE = 4'b0010, C_REF = 4'b0001, C_MRS = 4'b0000;
    localparam [3:0] S_INIT = 4'd0, S_PRE = 4'd1, S_IREF = 4'd2, S_MRS = 4'd3, S_IDLE = 4'd4,
                     S_WAIT = 4'd5, S_RD_CMD = 4'd6, S_RD_DATA = 4'd7, S_WR_LO = 4'd8,
                     S_WR_HI = 4'd9;
    // LOAD MODE: A9 = single-location write, A6:4 = CL, A3 = sequential, A2:0 = BL8
    localparam [12:0] MODE = 13'd512 + CL * 16 + 3;
    localparam [15:0] INIT_N = INIT_CYCLES;
    localparam [8:0]  REF_N = REFRESH_CYCLES;
    wire [15:0] RD_N = (rd_offset_sel == 4'd0) ? RD_OFFSET : {12'd0, rd_offset_sel};

    assign sd_dqm = 2'b00;

    reg [3:0]  st, next_st;
    reg [15:0] cnt;
    reg [3:0]  ref_left;
    reg [8:0]  ref_cnt;
    reg [1:0]  ba;
    reg [12:0] row;
    reg [7:0]  colw;
    reg [31:0] wdata;
    reg [15:0] dq_in_r;
    reg [15:0] lo_half;

    task cmd(input [3:0] c);
        begin
            {sd_cs_n, sd_ras_n, sd_cas_n, sd_we_n} <= c;
        end
    endtask

    always @(posedge clk) dq_in_r <= sd_dq_in;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            st <= S_INIT;
            next_st <= S_IDLE;
            cnt <= 16'd0;
            ref_left <= 4'd0;
            ref_cnt <= 9'd0;
            init_done <= 1'b0;
            rd_ack <= 1'b0;
            wr_ack <= 1'b0;
            rvalid <= 1'b0;
            rdata <= 32'd0;
            sd_cke <= 1'b1;
            {sd_cs_n, sd_ras_n, sd_cas_n, sd_we_n} <= C_NOP;
            sd_ba <= 2'd0;
            sd_addr <= 13'd0;
            sd_dq_out <= 16'd0;
            sd_dq_oe <= 1'b0;
            ba <= 2'd0;
            row <= 13'd0;
            colw <= 8'd0;
            wdata <= 32'd0;
            lo_half <= 16'd0;
        end else begin
            rd_ack <= 1'b0;
            wr_ack <= 1'b0;
            rvalid <= 1'b0;
            cmd(C_NOP);
            sd_dq_oe <= 1'b0;
            if (init_done && ref_cnt != 9'h1FF) ref_cnt <= ref_cnt + 9'd1;
            case (st)
                S_INIT: begin
                    cnt <= cnt + 16'd1;
                    if (cnt == INIT_N) st <= S_PRE;
                end
                S_PRE: begin
                    cmd(C_PRE);
                    sd_addr <= 13'd1 << 10;  // all banks
                    ref_left <= 4'd8;
                    cnt <= 16'd2;
                    next_st <= S_IREF;
                    st <= S_WAIT;
                end
                S_IREF: begin
                    cmd(C_REF);
                    ref_left <= ref_left - 4'd1;
                    cnt <= 16'd4;
                    next_st <= (ref_left == 4'd1) ? S_MRS : S_IREF;
                    st <= S_WAIT;
                end
                S_MRS: begin
                    cmd(C_MRS);
                    sd_ba <= 2'd0;
                    sd_addr <= MODE;
                    cnt <= 16'd3;
                    next_st <= S_IDLE;
                    st <= S_WAIT;
                end
                S_WAIT: begin
                    if (cnt <= 16'd1) begin
                        st <= next_st;
                        if (next_st == S_IDLE) init_done <= 1'b1;
                    end else begin
                        cnt <= cnt - 16'd1;
                    end
                end
                S_IDLE: begin
                    if (ref_cnt >= REF_N) begin
                        cmd(C_REF);
                        ref_cnt <= 9'd0;
                        cnt <= 16'd4;
                        next_st <= S_IDLE;
                        st <= S_WAIT;
                    end else if (rd_req) begin
                        cmd(C_ACT);
                        sd_ba <= rd_addr[22:21];
                        sd_addr <= rd_addr[20:8];
                        ba <= rd_addr[22:21];
                        colw <= {rd_addr[7:2], 2'b00};
                        rd_ack <= 1'b1;
                        cnt <= 16'd1;
                        next_st <= S_RD_CMD;
                        st <= S_WAIT;
                    end else if (wr_req) begin
                        cmd(C_ACT);
                        sd_ba <= wr_addr[22:21];
                        sd_addr <= wr_addr[20:8];
                        ba <= wr_addr[22:21];
                        colw <= wr_addr[7:0];
                        wdata <= wr_data;
                        wr_ack <= 1'b1;
                        cnt <= 16'd1;
                        next_st <= S_WR_LO;
                        st <= S_WAIT;
                    end
                end
                S_RD_CMD: begin
                    cmd(C_READ);
                    sd_ba <= ba;
                    sd_addr <= {2'b00, 1'b1, 1'b0, colw, 1'b0};  // A10 = auto-precharge
                    cnt <= 16'd0;
                    st <= S_RD_DATA;
                end
                S_RD_DATA: begin
                    // cnt counts clocks since the READ was on the pins
                    cnt <= cnt + 16'd1;
                    if (cnt >= RD_N && cnt < RD_N + 16'd8) begin
                        if (((cnt - RD_N) & 16'd1) == 16'd0) begin
                            lo_half <= dq_in_r;
                        end else begin
                            rdata <= {dq_in_r, lo_half};
                            rvalid <= 1'b1;
                        end
                    end
                    if (cnt == RD_N + 16'd7) begin
                        cnt <= 16'd2;  // tRP after the auto-precharge
                        next_st <= S_IDLE;
                        st <= S_WAIT;
                    end
                end
                S_WR_LO: begin
                    cmd(C_WRITE);
                    sd_ba <= ba;
                    sd_addr <= {2'b00, 1'b0, 1'b0, colw, 1'b0};
                    sd_dq_out <= wdata[15:0];
                    sd_dq_oe <= 1'b1;
                    st <= S_WR_HI;
                end
                S_WR_HI: begin
                    cmd(C_WRITE);
                    sd_ba <= ba;
                    sd_addr <= {2'b00, 1'b1, 1'b0, colw, 1'b1};  // auto-precharge
                    sd_dq_out <= wdata[31:16];
                    sd_dq_oe <= 1'b1;
                    cnt <= 16'd3;  // tWR + tRP
                    next_st <= S_IDLE;
                    st <= S_WAIT;
                end
                default: st <= S_IDLE;
            endcase
        end
    end
endmodule
