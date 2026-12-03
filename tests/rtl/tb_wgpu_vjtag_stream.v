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
//   +cmd=<file> +fb=<file> as tb_wgpu_render.v; +scan_words/+scan_bytes chunk
//   sizes (default 64 / 256) exercise pointer continuity across scans.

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
    wire [`WGPU_CMD_ADDR_BITS-1:0] cmd_wr_addr;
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
        .tck_out(tck), .cmd_wr_en(cmd_wr_en), .cmd_wr_addr(cmd_wr_addr), .cmd_wr_data(cmd_wr_data),
        .fb_rd_addr(fb_rd_addr), .fb_rd_data(fb_rd_data)
    );

    wgpu_top gpu_u (
        .clk(clk), .rst_n(rst_n),
        .mmio_read(mmio_read), .mmio_write(mmio_write), .mmio_address(mmio_address),
        .mmio_writedata(mmio_writedata), .mmio_readdata(mmio_readdata),
        .mmio_readdatavalid(mmio_readdatavalid),
        .cmd_wr_clk(tck), .cmd_wr_en(cmd_wr_en), .cmd_wr_addr(cmd_wr_addr), .cmd_wr_data(cmd_wr_data),
        .rb_clk(tck), .rb_addr(fb_rd_addr), .rb_data(fb_rd_data),
        .status_busy(status_busy), .status_done(status_done)
    );

    // ---- virtual JTAG scan driver (TCK period 100 ns, asynchronous to clk) ----
    task tck_pulse;
        begin
            #50 bridge_u.vjtag_u.tck = 1'b1;
            #50 bridge_u.vjtag_u.tck = 1'b0;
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
                #50;
                scan_out[b] = bridge_u.tdo;
                bridge_u.vjtag_u.tck = 1'b1;
                #50 bridge_u.vjtag_u.tck = 1'b0;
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
    reg [31:0] word, st, v;
    reg [31:0] words [0:16383];
    reg [16383:0] payload;
    reg [1023:0] cmd_file, fb_file;

    initial begin
        if (!$value$plusargs("cmd=%s", cmd_file)) begin $display("FAIL: +cmd missing"); $fatal(1); end
        if (!$value$plusargs("fb=%s", fb_file)) begin $display("FAIL: +fb missing"); $fatal(1); end
        if (!$value$plusargs("scan_words=%d", scan_words)) scan_words = 64;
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
            ir_select(4'h5);
            dr_scan(16, 16384'd0);
            for (base = 0; base < nwords; base = base + scan_words) begin
                chunk = (nwords - base < scan_words) ? (nwords - base) : scan_words;
                payload = 16384'd0;
                for (i = 0; i < chunk; i = i + 1) payload[32 * i +: 32] = words[base + i];
                ir_select(4'h6);
                dr_scan(32 * chunk, payload);
            end
            ir_select(4'h0);
            mmio_write_j(8'h02, 32'd0);
            mmio_write_j(8'h00, 32'd1);
            st = 32'd0;
            polls = 0;
            while (st[1] !== 1'b1) begin
                mmio_read_j(8'h01, st);
                polls = polls + 1;
                if (polls > 20000) begin $display("FAIL: kick %0d never finished", kk); $fatal(1); end
            end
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
