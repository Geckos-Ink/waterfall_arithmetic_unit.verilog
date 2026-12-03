// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// See LICENSE at the repository root.
//
// Generic WGPU render testbench. Plays a sequence of command-buffer kicks
// through the same side-band ports the board's JTAG bridge drives (command
// upload and framebuffer readback on an asynchronous "tck" clock, control over
// MMIO), then dumps the framebuffer in readback order and the MMIO counters.
//
// The command buffer is a ring: words are written by index and published by
// count; a kick consumes until END.
//
//   +cmd=<file>   kick list: "<nkicks>" then per kick "<nwords>" + hex words
//   +fb=<file>    output: one hex byte per line, readback order
//   +timeout=<n>  per-kick clock budget (default 2_000_000)

`timescale 1ns/1ps
`include "wgpu_defs.vh"

module tb_wgpu_render;
    reg clk = 1'b0;
    reg tck = 1'b0;
    always #20 clk = ~clk;  // 25 MHz GPU clock, as on the board
    always #7  tck = ~tck;  // unrelated host-link clock

    reg rst_n = 1'b0;
    reg mmio_read = 1'b0;
    reg mmio_write = 1'b0;
    reg [7:0] mmio_address = 8'd0;
    reg [31:0] mmio_writedata = 32'd0;
    wire [31:0] mmio_readdata;
    wire mmio_readdatavalid;
    reg cmd_wr_en = 1'b0;
    reg [15:0] cmd_wr_index = 16'd0;
    reg [15:0] cmd_wr_count = 16'd0;
    wire [15:0] cmd_rd_count;
    reg [31:0] cmd_wr_data = 32'd0;
    reg [`WGPU_FB_PTR_BITS-1:0] rb_addr = 0;
    wire [7:0] rb_data;
    wire status_busy, status_done;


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

    wgpu_top dut (
        `WGPU_TB_MEM_CONN
        .clk(clk), .rst_n(rst_n),
        .mmio_read(mmio_read), .mmio_write(mmio_write), .mmio_address(mmio_address),
        .mmio_writedata(mmio_writedata), .mmio_readdata(mmio_readdata),
        .mmio_readdatavalid(mmio_readdatavalid),
        .cmd_wr_clk(tck), .cmd_wr_en(cmd_wr_en), .cmd_wr_index(cmd_wr_index), .cmd_wr_data(cmd_wr_data),
        .cmd_wr_count(cmd_wr_count), .cmd_rd_count(cmd_rd_count),
        .rb_clk(tck), .rb_addr(rb_addr), .rb_data(rb_data),
        .status_busy(status_busy), .status_done(status_done)
    );

    task mmio_wr(input [7:0] a, input [31:0] d);
        begin
            @(posedge clk); #1;
            mmio_write = 1'b1; mmio_address = a; mmio_writedata = d;
            @(posedge clk); #1;
            mmio_write = 1'b0;
        end
    endtask

    task mmio_rd(input [7:0] a, output [31:0] d);
        begin
            @(posedge clk); #1;
            mmio_read = 1'b1; mmio_address = a;
            @(posedge clk); #1;
            mmio_read = 1'b0;
            if (!mmio_readdatavalid) begin
                $display("FAIL: mmio_readdatavalid missing");
                $fatal(1);
            end
            d = mmio_readdata;
        end
    endtask

    integer fd, fo, nkicks, nwords, kk, ww, rc, timeout, waited, idx, total_px;
    reg [31:0] word, st, id, v;
    reg [1023:0] cmd_file, fb_file;

    initial begin
        if (!$value$plusargs("cmd=%s", cmd_file)) begin $display("FAIL: +cmd missing"); $fatal(1); end
        if (!$value$plusargs("fb=%s", fb_file)) begin $display("FAIL: +fb missing"); $fatal(1); end
        if (!$value$plusargs("timeout=%d", timeout)) timeout = 2000000;
        repeat (4) @(posedge clk);
        rst_n = 1'b1;
        repeat (4) @(posedge clk);
        mmio_rd(8'h03, id);
        if (id !== 32'h57475055) begin $display("FAIL: bad WGPU id %h", id); $fatal(1); end

        fd = $fopen(cmd_file, "r");
        if (fd == 0) begin $display("FAIL: cannot open cmd file"); $fatal(1); end
        rc = $fscanf(fd, "%d\n", nkicks);
        for (kk = 0; kk < nkicks; kk = kk + 1) begin
            rc = $fscanf(fd, "%d\n", nwords);
            for (ww = 0; ww < nwords; ww = ww + 1) begin
                rc = $fscanf(fd, "%h\n", word);
                @(posedge tck); #1;
                // the link writes word number cmd_wr_count, then publishes the
                // new count (as the board bridge does, one TCK later)
                cmd_wr_en = 1'b1; cmd_wr_index = cmd_wr_count; cmd_wr_data = word;
                @(posedge tck); #1;
                cmd_wr_en = 1'b0;
                cmd_wr_count = cmd_wr_count + 16'd1;
            end
            mmio_wr(8'h00, 32'd1);
            waited = 0;
            st = 32'd0;
            while (st[1] !== 1'b1) begin
                mmio_rd(8'h01, st);
                waited = waited + 2;
                if (waited > timeout) begin
                    $display("FAIL: kick %0d timed out after %0d clocks", kk, waited);
                    $fatal(1);
                end
            end
            if (st[2]) begin $display("FAIL: command ring overflow"); $fatal(1); end
            mmio_rd(8'h08, v);
            $display("WGPU_KICK %0d words=%0d cycles=%0d", kk, nwords, v);
            mmio_rd(8'h02, v);
            if (v[15:0] !== cmd_wr_count) begin
                $display("FAIL: consumed %0d of %0d command words", v[15:0], cmd_wr_count);
                $fatal(1);
            end
        end
        $fclose(fd);

        mmio_rd(8'h0B, v); $display("WGPU_COUNTER verts=%0d", v);
        mmio_rd(8'h0C, v); $display("WGPU_COUNTER tris_in=%0d", v);
        mmio_rd(8'h0D, v); $display("WGPU_COUNTER tris_culled=%0d", v);
        mmio_rd(8'h0E, v); $display("WGPU_COUNTER tris_raster=%0d", v);
        mmio_rd(8'h0F, v); $display("WGPU_COUNTER pix_tested=%0d", v);
        mmio_rd(8'h10, v); $display("WGPU_COUNTER pix_written=%0d", v);
        mmio_rd(8'h11, v); $display("WGPU_COUNTER raster_positions=%0d", v);
        mmio_rd(8'h09, v); $display("WGPU_COUNTER gp_busy_cycles=%0d", v);
        mmio_rd(8'h0A, v); $display("WGPU_COUNTER raster_busy_cycles=%0d", v);

        fo = $fopen(fb_file, "w");
        total_px = `WGPU_WIDTH * `WGPU_HEIGHT;
        for (idx = 0; idx < total_px; idx = idx + 1) begin
            @(posedge tck); #1;
            rb_addr = idx;
            @(posedge tck); #1;
            $fwrite(fo, "%02h\n", rb_data);
        end
        $fclose(fo);
        $display("PASS: tb_wgpu_render");
        $finish;
    end
endmodule
