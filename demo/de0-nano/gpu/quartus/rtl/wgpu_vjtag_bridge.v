// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// See LICENSE at the repository root.
//
// vJTAG bridge for WGPU: the WAU MMIO protocol (IR 0x1-0x4, 0xF -- identical
// to wau_vjtag_bridge.v, so the same TCL server commands work) plus two bulk
// streaming channels that run entirely in the TCK domain:
//
//   IR=0x5  CMD_STAT  32-bit DR, read only: {words written, words consumed}
//   IR=0x6  CMD_DATA  N*32-bit DR; every 32 shifted bits become the next word
//                     of the GPU's command ring. The first 32 bits shifted out
//                     are the same {written, consumed} snapshot, so every data
//                     scan doubles as the host's flow-control read.
//   IR=0x7  FB_ADDR   16-bit DR; UDR sets the framebuffer-readback pointer
//   IR=0x8  FB_DATA   N*8-bit DR; shifts out framebuffer bytes in readback
//                     order (block_addr * lanes + lane), pointer increments
//
// A whole 128x128 frame is one or a few DR scans instead of 16384 MMIO round
// trips. The command RAM write port and the colour RAM read port are clocked
// by TCK. The word counter is free-running (never reset): the GPU syncs its
// read position to it after reset, and both counters cross clock domains as
// Gray codes inside wgpu_top. The host may stream commands while the GPU runs
// (it consumes them as they arrive); readback only while idle. Readback prefetch: during SDR the RAM address runs one byte
// ahead of the pointer, so the next byte is ready on the 8th shift edge.

`timescale 1ns/1ps

module wgpu_vjtag_bridge #(
    parameter integer ADDR_WIDTH = 8,
    parameter integer DATA_WIDTH = 32,
    parameter integer CMD_AW = 10,
    parameter integer FB_PW = 14
) (
    input  wire                   clk,
    input  wire                   rst_n,
    output reg                    mmio_read,
    output reg                    mmio_write,
    output reg  [ADDR_WIDTH-1:0]  mmio_address,
    output reg  [DATA_WIDTH-1:0]  mmio_writedata,
    input  wire [DATA_WIDTH-1:0]  mmio_readdata,
    input  wire                   mmio_readdatavalid,
    output reg                    soft_reset_pulse,
    input  wire [DATA_WIDTH-1:0]  obs_aux_word,
    output wire                   jtag_busy,
    // TCK-domain side-band ports
    output wire                   tck_out,
    output reg                    cmd_wr_en,
    output reg  [15:0]            cmd_wr_index,
    output reg  [31:0]            cmd_wr_data,
    output wire [15:0]            cmd_wr_count,
    input  wire [15:0]            cmd_rd_count,
    output wire [FB_PW-1:0]       fb_rd_addr,
    input  wire [7:0]             fb_rd_data
);
    localparam [3:0] IR_BYPASS    = 4'h0;
    localparam [3:0] IR_WRITE     = 4'h1;
    localparam [3:0] IR_READ_ADDR = 4'h2;
    localparam [3:0] IR_READ_DATA = 4'h3;
    localparam [3:0] IR_OBS       = 4'h4;
    localparam [3:0] IR_CMD_STAT  = 4'h5;
    localparam [3:0] IR_CMD_DATA  = 4'h6;
    localparam [3:0] IR_FB_ADDR   = 4'h7;
    localparam [3:0] IR_FB_DATA   = 4'h8;
    localparam [3:0] IR_RESET     = 4'hF;
    localparam integer WRITE_DR_WIDTH = ADDR_WIDTH + DATA_WIDTH;

    wire tck;
    wire tdi;
    wire [3:0] ir_in;
    wire v_cdr, v_sdr, v_udr;
    wire v_cir_unused, v_e1dr_unused, v_e2dr_unused, v_pdr_unused, v_uir_unused;
    reg  tdo;

    vJTAG vjtag_u (
        .tck                (tck),
        .tdi                (tdi),
        .tdo                (tdo),
        .ir_in              (ir_in),
        .ir_out             (4'b0000),
        .virtual_state_cdr  (v_cdr),
        .virtual_state_cir  (v_cir_unused),
        .virtual_state_e1dr (v_e1dr_unused),
        .virtual_state_e2dr (v_e2dr_unused),
        .virtual_state_pdr  (v_pdr_unused),
        .virtual_state_sdr  (v_sdr),
        .virtual_state_udr  (v_udr),
        .virtual_state_uir  (v_uir_unused)
    );
    assign tck_out = tck;

    // ------------------------------------------------------------------
    // MMIO channel (unchanged protocol)
    // ------------------------------------------------------------------
    reg [WRITE_DR_WIDTH-1:0] dr_write;
    reg [ADDR_WIDTH-1:0]     dr_readaddr;
    reg [DATA_WIDTH-1:0]     dr_readdata;
    reg [DATA_WIDTH-1:0]     dr_obs;
    reg                      dr_bypass;
    reg [DATA_WIDTH-1:0] readdata_latched_clk;
    reg [DATA_WIDTH-1:0] readdata_cross1;
    reg [DATA_WIDTH-1:0] readdata_cross2;
    reg [DATA_WIDTH-1:0] obs_cross1;
    reg [DATA_WIDTH-1:0] obs_cross2;

    // Streaming channels
    reg [15:0]      dr_fb_addr;
    reg [31:0]      dr_cmd_stat;
    reg [31:0]      cmd_sr;
    reg [4:0]       cmd_bit;
    reg [15:0]      wcount = 16'd0;
    assign cmd_wr_count = wcount;
    reg [7:0]       fb_sr;
    reg [2:0]       fb_bit;
    reg [FB_PW-1:0] fb_ptr;

    wire fb_streaming = v_sdr && (ir_in == IR_FB_DATA);
    assign fb_rd_addr = fb_streaming ? (fb_ptr + 1'b1) : fb_ptr;

    always @(posedge tck) begin
        readdata_cross1 <= readdata_latched_clk;
        readdata_cross2 <= readdata_cross1;
        obs_cross1      <= obs_aux_word;
        obs_cross2      <= obs_cross1;
    end

    always @(posedge tck) begin
        cmd_wr_en <= 1'b0;
        if (v_cdr) begin
            case (ir_in)
                IR_READ_DATA: dr_readdata <= readdata_cross2;
                IR_OBS:       dr_obs      <= obs_cross2;
                IR_CMD_STAT:  dr_cmd_stat <= {wcount, cmd_rd_count};
                IR_CMD_DATA: begin
                    cmd_bit <= 5'd0;
                    cmd_sr  <= {wcount, cmd_rd_count};
                end
                IR_FB_DATA: begin
                    fb_sr  <= fb_rd_data;
                    fb_bit <= 3'd0;
                end
                default: ;
            endcase
        end else if (v_sdr) begin
            case (ir_in)
                IR_WRITE:     dr_write    <= {tdi, dr_write[WRITE_DR_WIDTH-1:1]};
                IR_READ_ADDR: dr_readaddr <= {tdi, dr_readaddr[ADDR_WIDTH-1:1]};
                IR_READ_DATA: dr_readdata <= {tdi, dr_readdata[DATA_WIDTH-1:1]};
                IR_OBS:       dr_obs      <= {tdi, dr_obs[DATA_WIDTH-1:1]};
                IR_CMD_STAT:  dr_cmd_stat <= {tdi, dr_cmd_stat[31:1]};
                IR_FB_ADDR:   dr_fb_addr  <= {tdi, dr_fb_addr[15:1]};
                IR_CMD_DATA: begin
                    cmd_sr  <= {tdi, cmd_sr[31:1]};
                    cmd_bit <= cmd_bit + 5'd1;
                    if (cmd_bit == 5'd31) begin
                        cmd_wr_en    <= 1'b1;
                        cmd_wr_index <= wcount;
                        cmd_wr_data  <= {tdi, cmd_sr[31:1]};
                        wcount       <= wcount + 16'd1;
                    end
                end
                IR_FB_DATA: begin
                    fb_bit <= fb_bit + 3'd1;
                    if (fb_bit == 3'd7) begin
                        fb_sr  <= fb_rd_data;
                        fb_ptr <= fb_ptr + 1'b1;
                    end else begin
                        fb_sr <= {1'b0, fb_sr[7:1]};
                    end
                end
                default:      dr_bypass   <= tdi;
            endcase
        end else if (v_udr) begin
            case (ir_in)
                IR_FB_ADDR:  fb_ptr  <= dr_fb_addr[FB_PW-1:0];
                default: ;
            endcase
        end
    end

    always @(*) begin
        case (ir_in)
            IR_WRITE:     tdo = dr_write[0];
            IR_READ_ADDR: tdo = dr_readaddr[0];
            IR_READ_DATA: tdo = dr_readdata[0];
            IR_OBS:       tdo = dr_obs[0];
            IR_CMD_STAT:  tdo = dr_cmd_stat[0];
            IR_CMD_DATA:  tdo = cmd_sr[0];
            IR_FB_ADDR:   tdo = dr_fb_addr[0];
            IR_FB_DATA:   tdo = fb_sr[0];
            default:      tdo = dr_bypass;
        endcase
    end

    // UDR strobe -> system clock (MMIO / reset commands only)
    reg        udr_toggle_tck = 1'b0;  // explicit power-up value (FPGA regs power up 0)
    reg [3:0]  udr_ir_tck = 4'd0;
    always @(posedge tck) begin
        if (v_udr) begin
            udr_toggle_tck <= ~udr_toggle_tck;
            udr_ir_tck     <= ir_in;
        end
    end

    reg [2:0] udr_sync;
    reg [3:0] udr_ir_sync;
    reg [WRITE_DR_WIDTH-1:0] dr_write_sync;
    reg [ADDR_WIDTH-1:0]     dr_readaddr_sync;
    reg                      udr_edge_d;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            udr_sync         <= 3'd0;
            udr_ir_sync      <= 4'd0;
            dr_write_sync    <= {WRITE_DR_WIDTH{1'b0}};
            dr_readaddr_sync <= {ADDR_WIDTH{1'b0}};
            udr_edge_d       <= 1'b0;
        end else begin
            udr_sync   <= {udr_sync[1:0], udr_toggle_tck};
            udr_edge_d <= udr_sync[2] ^ udr_sync[1];
            if (udr_sync[2] ^ udr_sync[1]) begin
                udr_ir_sync      <= udr_ir_tck;
                dr_write_sync    <= dr_write;
                dr_readaddr_sync <= dr_readaddr;
            end
        end
    end

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            mmio_read            <= 1'b0;
            mmio_write           <= 1'b0;
            mmio_address         <= {ADDR_WIDTH{1'b0}};
            mmio_writedata       <= {DATA_WIDTH{1'b0}};
            readdata_latched_clk <= {DATA_WIDTH{1'b0}};
            soft_reset_pulse     <= 1'b0;
        end else begin
            mmio_read        <= 1'b0;
            mmio_write       <= 1'b0;
            soft_reset_pulse <= 1'b0;
            if (mmio_readdatavalid)
                readdata_latched_clk <= mmio_readdata;
            if (udr_edge_d) begin
                case (udr_ir_sync)
                    IR_WRITE: begin
                        mmio_address   <= dr_write_sync[WRITE_DR_WIDTH-1 -: ADDR_WIDTH];
                        mmio_writedata <= dr_write_sync[DATA_WIDTH-1:0];
                        mmio_write     <= 1'b1;
                    end
                    IR_READ_ADDR: begin
                        mmio_address <= dr_readaddr_sync;
                        mmio_read    <= 1'b1;
                    end
                    IR_RESET: soft_reset_pulse <= 1'b1;
                    default: ;
                endcase
            end
        end
    end

    assign jtag_busy = (ir_in != IR_BYPASS);
endmodule
