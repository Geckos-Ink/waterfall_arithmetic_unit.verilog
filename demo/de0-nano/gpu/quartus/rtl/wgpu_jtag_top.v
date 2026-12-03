// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// See LICENSE at the repository root.
//
// DE0-Nano board top for WGPU: CLOCK_50 divider, reset, vJTAG bridge with
// streaming channels, and the generated wgpu_top. Board-specific wiring lives
// here and nowhere else.
//
// LEDs: [0] GPU busy  [1] done (sticky)  [2] JTAG IR selected  [3] heartbeat
//       [7:4] low bits of the MMIO write count (host activity)

`timescale 1ns/1ps
`include "wgpu_defs.vh"

`ifndef WGPU_BOARD_CLOCK_DIVIDE_LOG2
`define WGPU_BOARD_CLOCK_DIVIDE_LOG2 1
`endif

module wgpu_jtag_top (
    input  wire        CLOCK_50,
    input  wire [1:0]  KEY,
    input  wire [3:0]  SW,
    output wire [7:0]  LED,
    output wire [12:0] DRAM_ADDR,
    output wire [1:0]  DRAM_BA,
    output wire        DRAM_CAS_N,
    output wire        DRAM_CKE,
    output wire        DRAM_CLK,
    output wire        DRAM_CS_N,
    inout  wire [15:0] DRAM_DQ,
    output wire [1:0]  DRAM_DQM,
    output wire        DRAM_RAS_N,
    output wire        DRAM_WE_N,
    output wire        EPCS_ASDO,
    input  wire        EPCS_DATA0,
    output wire        EPCS_DCLK,
    output wire        EPCS_NCSO,
    inout  wire        I2C_SCLK,
    inout  wire        I2C_SDAT,
    output wire        G_SENSOR_CS_N,
    input  wire        G_SENSOR_INT,
    output wire        ADC_CS_N,
    output wire        ADC_SADDR,
    output wire        ADC_SCLK,
    input  wire        ADC_SDAT
);
    // GPU clock = CLOCK_50 / 2**LOG2 (default 1 -> 25 MHz).
    reg [7:0] clock_divider = 8'd0;
    always @(posedge CLOCK_50) clock_divider <= clock_divider + 8'd1;
    wire gpu_clk = clock_divider[`WGPU_BOARD_CLOCK_DIVIDE_LOG2-1];

    reg [3:0] rst_stretch = 4'd0;
    reg       rst_n_reg = 1'b0;
    always @(posedge gpu_clk) begin
        if (!KEY[0]) begin
            rst_stretch <= 4'd0;
            rst_n_reg   <= 1'b0;
        end else if (rst_stretch != 4'hF) begin
            rst_stretch <= rst_stretch + 4'd1;
            rst_n_reg   <= 1'b0;
        end else begin
            rst_n_reg   <= 1'b1;
        end
    end

    wire bridge_soft_reset;
    wire gpu_rst_n = rst_n_reg & ~bridge_soft_reset;
    wire mmio_read, mmio_write, mmio_readdatavalid, jtag_busy;
    wire [7:0] mmio_address;
    wire [31:0] mmio_writedata, mmio_readdata;
    wire tck;
    wire cmd_wr_en;
    wire [15:0] cmd_wr_index, cmd_wr_count, cmd_rd_count;
    wire [31:0] cmd_wr_data;
    wire [`WGPU_FB_PTR_BITS-1:0] fb_rd_addr;
    wire [7:0] fb_rd_data;
    wire status_busy, status_done;

    wire [31:0] obs_aux_word = {SW, KEY, 2'b00, jtag_busy, status_done, status_busy, 5'd0, 16'hC0DE};

    wgpu_vjtag_bridge #(
        .ADDR_WIDTH(8),
        .DATA_WIDTH(32),
        .CMD_AW(`WGPU_CMD_ADDR_BITS),
        .FB_PW(`WGPU_FB_PTR_BITS)
    ) bridge_u (
        .clk(gpu_clk),
        .rst_n(rst_n_reg),
        .mmio_read(mmio_read),
        .mmio_write(mmio_write),
        .mmio_address(mmio_address),
        .mmio_writedata(mmio_writedata),
        .mmio_readdata(mmio_readdata),
        .mmio_readdatavalid(mmio_readdatavalid),
        .soft_reset_pulse(bridge_soft_reset),
        .obs_aux_word(obs_aux_word),
        .jtag_busy(jtag_busy),
        .tck_out(tck),
        .cmd_wr_en(cmd_wr_en),
        .cmd_wr_index(cmd_wr_index),
        .cmd_wr_data(cmd_wr_data),
        .cmd_wr_count(cmd_wr_count),
        .cmd_rd_count(cmd_rd_count),
        .fb_rd_addr(fb_rd_addr),
        .fb_rd_data(fb_rd_data)
    );

`ifdef WGPU_EXTERNAL_MEMORY
    // External command memory on the on-board 32 MB SDRAM. DRAM_CLK is the
    // inverted GPU clock: commands leave on the rising edge and the SDRAM
    // samples them half a period later.
    wire        mem_rd_req, mem_rd_ack, mem_rvalid, mem_wr_req, mem_wr_ack, sdram_ready;
    wire [22:0] mem_rd_addr, mem_wr_addr;
    wire [31:0] mem_rdata, mem_wr_data;
    wire [15:0] sd_dq_out;
    wire        sd_dq_oe;
    wire [3:0]  mem_tune;
    sdr_sdram_ctrl sdram_u (
        .clk(gpu_clk), .rst_n(gpu_rst_n), .rd_offset_sel(mem_tune),
        .rd_req(mem_rd_req), .rd_addr(mem_rd_addr), .rd_ack(mem_rd_ack),
        .rvalid(mem_rvalid), .rdata(mem_rdata),
        .wr_req(mem_wr_req), .wr_addr(mem_wr_addr), .wr_data(mem_wr_data), .wr_ack(mem_wr_ack),
        .init_done(sdram_ready),
        .sd_cke(DRAM_CKE), .sd_cs_n(DRAM_CS_N), .sd_ras_n(DRAM_RAS_N), .sd_cas_n(DRAM_CAS_N),
        .sd_we_n(DRAM_WE_N), .sd_ba(DRAM_BA), .sd_addr(DRAM_ADDR), .sd_dqm(DRAM_DQM),
        .sd_dq_out(sd_dq_out), .sd_dq_oe(sd_dq_oe), .sd_dq_in(DRAM_DQ)
    );
    assign DRAM_DQ  = sd_dq_oe ? sd_dq_out : 16'hzzzz;
    assign DRAM_CLK = ~gpu_clk;
`endif

    wgpu_top gpu_u (
`ifdef WGPU_EXTERNAL_MEMORY
        .mem_rd_req(mem_rd_req), .mem_rd_addr(mem_rd_addr), .mem_rd_ack(mem_rd_ack),
        .mem_rvalid(mem_rvalid), .mem_rdata(mem_rdata),
        .mem_wr_req(mem_wr_req), .mem_wr_addr(mem_wr_addr), .mem_wr_data(mem_wr_data), .mem_wr_ack(mem_wr_ack),
        .mem_tune(mem_tune),
`endif
        .clk(gpu_clk),
        .rst_n(gpu_rst_n),
        .mmio_read(mmio_read),
        .mmio_write(mmio_write),
        .mmio_address(mmio_address),
        .mmio_writedata(mmio_writedata),
        .mmio_readdata(mmio_readdata),
        .mmio_readdatavalid(mmio_readdatavalid),
        .cmd_wr_clk(tck),
        .cmd_wr_en(cmd_wr_en),
        .cmd_wr_index(cmd_wr_index),
        .cmd_wr_data(cmd_wr_data),
        .cmd_wr_count(cmd_wr_count),
        .cmd_rd_count(cmd_rd_count),
        .rb_clk(tck),
        .rb_addr(fb_rd_addr),
        .rb_data(fb_rd_data),
        .status_busy(status_busy),
        .status_done(status_done)
    );

    reg [23:0] heartbeat = 24'd0;
    reg [3:0]  writes = 4'd0;
    always @(posedge gpu_clk) begin
        heartbeat <= heartbeat + 24'd1;
        if (mmio_write) writes <= writes + 4'd1;
    end

    assign LED = {writes, heartbeat[23], jtag_busy, status_done, status_busy};

`ifndef WGPU_EXTERNAL_MEMORY
    assign DRAM_ADDR  = 13'd0;
    assign DRAM_BA    = 2'd0;
    assign DRAM_CAS_N = 1'b1;
    assign DRAM_CKE   = 1'b0;
    assign DRAM_CLK   = 1'b0;
    assign DRAM_CS_N  = 1'b1;
    assign DRAM_DQ    = 16'hzzzz;
    assign DRAM_DQM   = 2'b11;
    assign DRAM_RAS_N = 1'b1;
    assign DRAM_WE_N  = 1'b1;
`endif
    assign EPCS_ASDO = 1'b0;
    assign EPCS_DCLK = 1'b0;
    assign EPCS_NCSO = 1'b1;
    assign I2C_SCLK = 1'bz;
    assign I2C_SDAT = 1'bz;
    assign G_SENSOR_CS_N = 1'b1;
    assign ADC_CS_N = 1'b1;
    assign ADC_SADDR = 1'b0;
    assign ADC_SCLK = 1'b0;
endmodule
