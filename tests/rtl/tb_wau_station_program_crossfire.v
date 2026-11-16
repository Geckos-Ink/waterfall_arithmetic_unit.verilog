`timescale 1ns/1ps

// Fast-path deadlock-freedom proof. Generated from
// src/python/configs/wau_station_program_crossfire_demo.json (2x2, lines,
// compiler.station_program enabled):
//
//   flow 20: mul x3 on core 0  -> fast-path hop -> add b on core 1
//   flow 21: mul x5 on core 1  -> fast-path hop -> add b on core 0
//   flow 22: mul x7 on core 2  -> add b on the SAME core 2
//
// Flows 20 and 21 are injected back to back, so their multiplies overlap: each
// finishes while its hop target is still busy with the other flow. Before the
// station gained its "never wait on a peer" rule, core 0 sat in ST_OUT waiting
// for core 1 while core 1 sat in ST_OUT waiting for core 0 -- a permanent
// circular wait that hung the live DE0-Nano on its very first CW trigger.
// Flow 22's two stages share one core; the compiler no longer gives a producer
// a self-hop (that core can never be idle while it offers the hop), and this
// flow proves the chain still completes through the coordinator.
//
// The test therefore requires all three correct results before a watchdog;
// against RTL without the re-route rule it times out.
module tb_wau_station_program_crossfire;
    reg clk;
    reg rst_n;

    reg host_in_valid;
    wire host_in_ready;
    reg [11:0] host_in_flow_id;
    reg signed [31:0] host_in_a;
    reg signed [31:0] host_in_b;

    wire host_out_valid;
    reg host_out_ready;
    wire [11:0] host_out_flow_id;
    wire signed [31:0] host_out_value;

    reg enable_auto_adapt;

    reg got_20;
    reg got_21;
    reg got_22;
    integer cyc;

    wau_top dut (
        .clk(clk),
        .rst_n(rst_n),
        .host_in_valid(host_in_valid),
        .host_in_ready(host_in_ready),
        .host_in_flow_id(host_in_flow_id),
        .host_in_a(host_in_a),
        .host_in_b(host_in_b),
        .host_out_valid(host_out_valid),
        .host_out_ready(host_out_ready),
        .host_out_flow_id(host_out_flow_id),
        .host_out_value(host_out_value),
        .enable_auto_adapt(enable_auto_adapt)
    );

    always #5 clk = ~clk;

    task automatic inject;
        input [11:0] flow_id;
        input signed [31:0] a;
        input signed [31:0] b;
        begin
            @(negedge clk);
            host_in_flow_id = flow_id;
            host_in_a = a;
            host_in_b = b;
            host_in_valid = 1'b1;
            @(posedge clk);
            while (!host_in_ready) @(posedge clk);
            @(negedge clk);
            host_in_valid = 1'b0;
        end
    endtask

    always @(posedge clk) begin
        if (rst_n && host_out_valid && host_out_ready) begin
            case (host_out_flow_id)
                12'd20: begin
                    if (host_out_value !== 32'sd13) begin
                        $display("FAIL: flow 20 expected 13 got %0d", host_out_value);
                        $fatal(1);
                    end
                    got_20 <= 1'b1;
                end
                12'd21: begin
                    if (host_out_value !== 32'sd32) begin
                        $display("FAIL: flow 21 expected 32 got %0d", host_out_value);
                        $fatal(1);
                    end
                    got_21 <= 1'b1;
                end
                12'd22: begin
                    if (host_out_value !== 32'sd17) begin
                        $display("FAIL: flow 22 expected 17 got %0d", host_out_value);
                        $fatal(1);
                    end
                    got_22 <= 1'b1;
                end
                default: begin
                    $display("FAIL: unexpected output flow %0d", host_out_flow_id);
                    $fatal(1);
                end
            endcase
        end
    end

    initial begin
        clk = 1'b0;
        rst_n = 1'b0;
        host_in_valid = 1'b0;
        host_in_flow_id = 12'd0;
        host_in_a = 32'sd0;
        host_in_b = 32'sd0;
        host_out_ready = 1'b1;
        enable_auto_adapt = 1'b0;
        got_20 = 1'b0;
        got_21 = 1'b0;
        got_22 = 1'b0;

        repeat (4) @(posedge clk);
        rst_n = 1'b1;
        repeat (2) @(posedge clk);

        // 20: 4*3 + 1 = 13    21: 6*5 + 2 = 32    22: 2*7 + 3 = 17
        inject(12'd20, 32'sd4, 32'sd1);
        inject(12'd21, 32'sd6, 32'sd2);
        inject(12'd22, 32'sd2, 32'sd3);

        cyc = 0;
        while (!(got_20 && got_21 && got_22) && cyc < 400) begin
            @(posedge clk);
            cyc = cyc + 1;
        end
        if (!(got_20 && got_21 && got_22)) begin
            $display("FAIL: fast-path deadlock (got20=%0d got21=%0d got22=%0d after %0d cycles)",
                     got_20, got_21, got_22, cyc);
            $fatal(1);
        end
        $display("PASS: tb_wau_station_program_crossfire (all flows done %0d cycles after injection)", cyc);
        $finish;
    end
endmodule
