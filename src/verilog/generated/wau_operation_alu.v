// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// See LICENSE at the repository root.

`timescale 1ns/1ps
`include "wau_defs.vh"

module wau_operation_alu #(
    parameter DATA_WIDTH = `WAU_DATA_WIDTH,
    parameter OPCODE_WIDTH = `WAU_OPCODE_WIDTH,
    parameter integer CORE_INDEX = -1
) (
    input wire clk,
    input wire rst_n,
    input wire in_valid,
    input wire [OPCODE_WIDTH-1:0] opcode,
    input wire signed [DATA_WIDTH-1:0] a,
    input wire signed [DATA_WIDTH-1:0] b,
    output reg out_valid,
    output wire signed [DATA_WIDTH-1:0] y
);
    // Single-cycle operations land in y_fast. Multi-cycle ones (non-pipelined,
    // declared latency > 1, e.g. `div`/`mod`) land in their own register,
    // y_multi: wau_core_station holds the operands frozen for the op's whole
    // declared latency and only consumes y when it expires, so the generated
    // wau_timing.sdc can give exactly the operand -> y_multi paths a matching
    // multicycle exception without relaxing any single-cycle path. The output
    // select is registered with the data, so `y` stays cycle-identical to the
    // former single result register.
    reg signed [DATA_WIDTH-1:0] result_comb;
    reg signed [DATA_WIDTH-1:0] result_multi_comb;
    reg signed [DATA_WIDTH-1:0] y_fast;
    reg signed [DATA_WIDTH-1:0] y_multi;
    reg y_is_multi;

    function is_multicycle_op;
        input [OPCODE_WIDTH-1:0] op;
        begin
            is_multicycle_op = 1'b0;
            case (op)
                `WAU_OPCODE_DIV: is_multicycle_op = 1'b1;
                default: is_multicycle_op = 1'b0;
            endcase
        end
    endfunction

    always @(*) begin
        result_comb = {DATA_WIDTH{1'b0}};
        case (opcode)
      `WAU_OPCODE_ADD: begin
          if ((CORE_INDEX < 0) || (CORE_INDEX == 0) || (CORE_INDEX == 3) || (CORE_INDEX == 4)) result_comb = a + b;
      end
      `WAU_OPCODE_SUB: begin
          if ((CORE_INDEX < 0) || (CORE_INDEX == 0) || (CORE_INDEX == 2) || (CORE_INDEX == 3) || (CORE_INDEX == 4)) result_comb = a - b;
      end
      `WAU_OPCODE_MUL: begin
          if ((CORE_INDEX < 0) || (CORE_INDEX == 1) || (CORE_INDEX == 3) || (CORE_INDEX == 4)) result_comb = a * b;
      end
      `WAU_OPCODE_MAX: begin
          if ((CORE_INDEX < 0) || (CORE_INDEX == 2) || (CORE_INDEX == 3) || (CORE_INDEX == 4) || (CORE_INDEX == 5)) result_comb = (a > b) ? a : b;
      end
            default: result_comb = {DATA_WIDTH{1'b0}};
        endcase
    end

    always @(*) begin
        result_multi_comb = {DATA_WIDTH{1'b0}};
        case (opcode)
      `WAU_OPCODE_DIV: begin
          if ((CORE_INDEX < 0) || (CORE_INDEX == 1) || (CORE_INDEX == 2) || (CORE_INDEX == 3) || (CORE_INDEX == 4)) result_multi_comb = (b != 0) ? (a / b) : $signed({DATA_WIDTH{1'b0}});
      end
            default: result_multi_comb = {DATA_WIDTH{1'b0}};
        endcase
    end

    assign y = y_is_multi ? y_multi : y_fast;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            out_valid <= 1'b0;
            y_fast <= {DATA_WIDTH{1'b0}};
            y_multi <= {DATA_WIDTH{1'b0}};
            y_is_multi <= 1'b0;
        end else begin
            out_valid <= in_valid;
            y_fast <= result_comb;
            y_multi <= result_multi_comb;
            y_is_multi <= is_multicycle_op(opcode);
        end
    end
endmodule
