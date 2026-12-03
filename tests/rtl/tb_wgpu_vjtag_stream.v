// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// See LICENSE at the repository root.
//
// Board-equivalent WGPU test: the hand-written DE0-Nano bridge
// (demo/de0-nano/gpu/quartus/rtl/wgpu_vjtag_bridge.v) in front of the
// generated wgpu_top, with a simulation-only vJTAG model that replays the
// virtual-JTAG scan sequences quartus_stp issues. Every command word goes in
// through IR_CMD_DATA scans, every kick/status/counter goes through the MMIO
// IRs, and the framebuffer comes back through IR_FB_DATA scans -- exactly the
// host protocol of run_wgpu.py.
//
//   +cmd=<file> +fb=<file> as tb_wgpu_render.v (a kick may be longer than the
//   command ring: it is streamed while the GPU consumes it); +scan_words
//   (default ring/2) and +scan_bytes (default 256) set the scan sizes.

`timescale 1ns/1ps
`include "wgpu_defs.vh"

// Simulation stand-in for the sld_virtual_jtag wrapper.
module vJTAG (
    output reg        tck,
    output reg        tdi,
    input  wire       tdo,
    output reg [3:0]  ir_in,
    input  wire [3:0] ir_out,
    output reg        virtual_state_cdr,
    output reg        virtual_state_cir,
    output reg        virtual_state_e1dr,
    output reg        virtual_state_e2dr,
    output reg        virtual_state_pdr,
    output reg        virtual_state_sdr,
    output reg        virtual_state_udr,
    output reg        virtual_state_uir
);
    initial begin
        tck = 1'b0; tdi = 1'b0; ir_in = 4'd0;
        virtual_state_cdr = 1'b0; virtual_state_cir = 1'b0; virtual_state_e1dr = 1'b0;
        virtual_state_e2dr = 1'b0; virtual_state_pdr = 1'b0; virtual_state_sdr = 1'b0;
        virtual_state_udr = 1'b0; virtual_state_uir = 1'b0;
    end
endmodule

module tb_wgpu_vjtag_stream;
    reg clk = 1'b0;
    always #20 clk = ~clk;
    reg rst_n = 1'b0;

    wire mmio_read, mmio_write, mmio_readdatavalid, jtag_busy, soft_reset;
    wire [7:0] mmio_address;
    wire [31:0] mmio_writedata, mmio_readdata;
    wire tck;
    wire cmd_wr_en;
    wire [15:0] cmd_wr_index, cmd_wr_count, cmd_rd_count;
    wire [31:0] cmd_wr_data;
    wire [`WGPU_FB_PTR_BITS-1:0] fb_rd_addr;
    wire [7:0] fb_rd_data;
    wire status_busy, status_done;

    wgpu_vjtag_bridge #(
        .CMD_AW(`WGPU_CMD_ADDR_BITS),
        .FB_PW(`WGPU_FB_PTR_BITS)
    ) bridge_u (
        .clk(clk), .rst_n(rst_n),
        .mmio_read(mmio_read), .mmio_write(mmio_write), .mmio_address(mmio_address),
        .mmio_writedata(mmio_writedata), .mmio_readdata(mmio_readdata),
        .mmio_readdatavalid(mmio_readdatavalid),
        .soft_reset_pulse(soft_reset), .obs_aux_word(32'h0000C0DE), .jtag_busy(jtag_busy),
        .tck_out(tck), .cmd_wr_en(cmd_wr_en), .cmd_wr_index(cmd_wr_index), .cmd_wr_data(cmd_wr_data),
        .cmd_wr_count(cmd_wr_count), .cmd_rd_count(cmd_rd_count),
        .fb_rd_addr(fb_rd_addr), .fb_rd_data(fb_rd_data)
    );


`ifdef WGPU_EXTERNAL_MEMORY
    // External command memory: the board's SDR SDRAM controller in front of a
    // behavioural SDRAM (protocol-checked), clocked by the inverted GPU clock.
    wire        mem_rd_req, mem_rd_ack, mem_rvalid, mem_wr_req, mem_wr_ack, sd_init_done;
    wire [22:0] mem_rd_addr, mem_wr_addr;
    wire [31:0] mem_rdata, mem_wr_data;
    wire [3:0]  mem_tune;
    wire        sd_cke, sd_cs_n, sd_ras_n, sd_cas_n, sd_we_n, sd_dq_oe;
    wire [1:0]  sd_ba, sd_dqm;
    wire [12:0] sd_addr;
    wire [15:0] sd_dq_out;
    wire [15:0] sd_dq = sd_dq_oe ? sd_dq_out : 16'hzzzz;
    sdr_sdram_ctrl #(.INIT_CYCLES(200)) sdram_ctrl_u (
        .clk(clk), .rst_n(rst_n), .rd_offset_sel(mem_tune),
        .rd_req(mem_rd_req), .rd_addr(mem_rd_addr), .rd_ack(mem_rd_ack),
        .rvalid(mem_rvalid), .rdata(mem_rdata),
        .wr_req(mem_wr_req), .wr_addr(mem_wr_addr), .wr_data(mem_wr_data), .wr_ack(mem_wr_ack),
        .init_done(sd_init_done),
        .sd_cke(sd_cke), .sd_cs_n(sd_cs_n), .sd_ras_n(sd_ras_n), .sd_cas_n(sd_cas_n), .sd_we_n(sd_we_n),
        .sd_ba(sd_ba), .sd_addr(sd_addr), .sd_dqm(sd_dqm),
        .sd_dq_out(sd_dq_out), .sd_dq_oe(sd_dq_oe), .sd_dq_in(sd_dq)
    );
    sdram_model sdram_u (
        .clk(~clk), .cke(sd_cke), .cs_n(sd_cs_n), .ras_n(sd_ras_n), .cas_n(sd_cas_n), .we_n(sd_we_n),
        .ba(sd_ba), .addr(sd_addr), .dqm(sd_dqm), .dq(sd_dq)
    );
`define WGPU_TB_MEM_CONN .mem_rd_req(mem_rd_req), .mem_rd_addr(mem_rd_addr), .mem_rd_ack(mem_rd_ack), \
        .mem_rvalid(mem_rvalid), .mem_rdata(mem_rdata), .mem_wr_req(mem_wr_req), .mem_wr_addr(mem_wr_addr), \
        .mem_wr_data(mem_wr_data), .mem_wr_ack(mem_wr_ack), .mem_tune(mem_tune),
`else
`define WGPU_TB_MEM_CONN
`endif

    wgpu_top gpu_u (
        `WGPU_TB_MEM_CONN
        .clk(clk), .rst_n(rst_n),
        .mmio_read(mmio_read), .mmio_write(mmio_write), .mmio_address(mmio_address),
        .mmio_writedata(mmio_writedata), .mmio_readdata(mmio_readdata),
        .mmio_readdatavalid(mmio_readdatavalid),
        .cmd_wr_clk(tck), .cmd_wr_en(cmd_wr_en), .cmd_wr_index(cmd_wr_index), .cmd_wr_data(cmd_wr_data),
        .cmd_wr_count(cmd_wr_count), .cmd_rd_count(cmd_rd_count),
        .rb_clk(tck), .rb_addr(fb_rd_addr), .rb_data(fb_rd_data),
        .status_busy(status_busy), .status_done(status_done)
    );

    // ---- virtual JTAG scan driver (TCK period 100 ns, asynchronous to clk) ----
    integer tck_half = 50;  // +tck_half=<ns>: small values make the link outrun the GPU
    task tck_pulse;
        begin
            #(tck_half) bridge_u.vjtag_u.tck = 1'b1;
            #(tck_half) bridge_u.vjtag_u.tck = 1'b0;
        end
    endtask

    task ir_select(input [3:0] ir);
        begin
            bridge_u.vjtag_u.ir_in = ir;
            tck_pulse; tck_pulse;
        end
    endtask

    // One DR scan: Capture-DR, nbits x Shift-DR (LSB first), Exit1-DR,
    // Update-DR, then a few Run-Test/Idle clocks.
    reg [16383:0] scan_out;
    task dr_scan(input integer nbits, input [16383:0] value);
        integer b;
        begin
            bridge_u.vjtag_u.virtual_state_cdr = 1'b1;
            tck_pulse;
            bridge_u.vjtag_u.virtual_state_cdr = 1'b0;
            bridge_u.vjtag_u.virtual_state_sdr = 1'b1;
            for (b = 0; b < nbits; b = b + 1) begin
                bridge_u.vjtag_u.tdi = value[b];
                #(tck_half);
                scan_out[b] = bridge_u.tdo;
                bridge_u.vjtag_u.tck = 1'b1;
                #(tck_half) bridge_u.vjtag_u.tck = 1'b0;
            end
            bridge_u.vjtag_u.virtual_state_sdr = 1'b0;
            tck_pulse;  // Exit1-DR
            bridge_u.vjtag_u.virtual_state_udr = 1'b1;
            tck_pulse;  // Update-DR
            bridge_u.vjtag_u.virtual_state_udr = 1'b0;
            tck_pulse; tck_pulse;
        end
    endtask

    task mmio_write_j(input [7:0] a, input [31:0] d);
        begin
            ir_select(4'h1);
            dr_scan(40, {16344'd0, a, d});
            ir_select(4'h0);
            repeat (8) @(posedge clk);
        end
    endtask

    task mmio_read_j(input [7:0] a, output [31:0] d);
        begin
            ir_select(4'h2);
            dr_scan(8, {16376'd0, a});
            repeat (12) @(posedge clk);
            ir_select(4'h3);
            dr_scan(32, 16384'd0);
            ir_select(4'h0);
            d = scan_out[31:0];
        end
    endtask

    integer fd, fo, nkicks, nwords, kk, ww, rc, scan_words, scan_bytes, chunk, base, i, polls, idx, total;
    integer ring, stat_scans;
    reg [15:0] wpos, rpos;
    reg [31:0] word, st, v;
    reg [31:0] words [0:16383];
    reg [16383:0] payload;
    reg [1023:0] cmd_file, fb_file;

    initial begin
        if (!$value$plusargs("cmd=%s", cmd_file)) begin $display("FAIL: +cmd missing"); $fatal(1); end
        if (!$value$plusargs("fb=%s", fb_file)) begin $display("FAIL: +fb missing"); $fatal(1); end
        ring = `WGPU_CMD_WORDS;
        if ($value$plusargs("tck_half=%d", tck_half)) $display("tck_half=%0d ns", tck_half);
        if (!$value$plusargs("scan_words=%d", scan_words)) scan_words = ring / 2;
        if (!$value$plusargs("scan_bytes=%d", scan_bytes)) scan_bytes = 256;
        repeat (4) @(posedge clk);
        rst_n = 1'b1;
        repeat (8) @(posedge clk);
        mmio_read_j(8'h03, v);
        if (v !== 32'h57475055) begin $display("FAIL: ID over JTAG = %h", v); $fatal(1); end

        fd = $fopen(cmd_file, "r");
        rc = $fscanf(fd, "%d\n", nkicks);
        for (kk = 0; kk < nkicks; kk = kk + 1) begin
            rc = $fscanf(fd, "%d\n", nwords);
            for (ww = 0; ww < nwords; ww = ww + 1) rc = $fscanf(fd, "%h\n", words[ww]);
            // Host streaming protocol (same as run_wgpu.py): kick first, then
            // stream; each data scan also returns {written, consumed}.
            mmio_write_j(8'h00, 32'd1);
            ir_select(4'h5);
            dr_scan(32, 16384'd0);
            wpos = scan_out[31:16];
            rpos = scan_out[15:0];
            stat_scans = 0;
            for (base = 0; base < nwords; base = base + scan_words) begin
                chunk = (nwords - base < scan_words) ? (nwords - base) : scan_words;
                while ((wpos + chunk - rpos) > ring) begin
                    ir_select(4'h5);
                    dr_scan(32, 16384'd0);
                    rpos = scan_out[15:0];
                    stat_scans = stat_scans + 1;
                    if (stat_scans > 100000) begin $display("FAIL: ring never drained"); $fatal(1); end
                end
                payload = 16384'd0;
                for (i = 0; i < chunk; i = i + 1) payload[32 * i +: 32] = words[base + i];
                ir_select(4'h6);
                dr_scan(32 * chunk, payload);
                if (scan_out[31:16] !== wpos) begin
                    $display("FAIL: bridge word count %0d, host expected %0d", scan_out[31:16], wpos);
                    $fatal(1);
                end
                rpos = scan_out[15:0];
                wpos = wpos + chunk;
            end
            ir_select(4'h0);
            st = 32'd0;
            polls = 0;
            while (st[1] !== 1'b1) begin
                mmio_read_j(8'h01, st);
                polls = polls + 1;
                if (polls > 20000) begin $display("FAIL: kick %0d never finished", kk); $fatal(1); end
            end
            if (st[2]) begin $display("FAIL: command ring overflow"); $fatal(1); end
            mmio_read_j(8'h02, v);
            if (v[15:0] !== wpos) begin $display("FAIL: consumed %0d, written %0d", v[15:0], wpos); $fatal(1); end
            $display("WGPU_STREAM %0d words=%0d status_scans=%0d", kk, nwords, stat_scans);
            mmio_read_j(8'h08, v);
            $display("WGPU_KICK %0d words=%0d cycles=%0d", kk, nwords, v);
        end
        $fclose(fd);
        mmio_read_j(8'h0E, v); $display("WGPU_COUNTER tris_raster=%0d", v);
        mmio_read_j(8'h10, v); $display("WGPU_COUNTER pix_written=%0d", v);

        total = `WGPU_WIDTH * `WGPU_HEIGHT;
        fo = $fopen(fb_file, "w");
        ir_select(4'h7);
        dr_scan(16, 16384'd0);
        for (base = 0; base < total; base = base + scan_bytes) begin
            chunk = (total - base < scan_bytes) ? (total - base) : scan_bytes;
            ir_select(4'h8);
            dr_scan(8 * chunk, 16384'd0);
            for (i = 0; i < chunk; i = i + 1) $fwrite(fo, "%02h\n", scan_out[8 * i +: 8]);
        end
        ir_select(4'h0);
        $fclose(fo);
        $display("PASS: tb_wgpu_vjtag_stream");
        $finish;
    end
endmodule
