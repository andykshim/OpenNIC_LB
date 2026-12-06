// generic_reset_sim.sv — Icarus stand-in for the shell's generic_reset
// (the real one uses XPM CDC primitives). Same ports and parameters.
// rstn[i] = mod_rstn synchronized into clk[i] and held low RESET_DURATION
// cycles; mod_rst_done follows rstn[0]. Not a model of the real timing.
`timescale 1ns/1ps
module generic_reset #(
  parameter int NUM_INPUT_CLK    = 1,
  parameter int SAMPLE_CLK_INDEX = 0,
  parameter int RESET_DURATION   = 100
) (
  input                      mod_rstn,
  output                     mod_rst_done,
  input  [NUM_INPUT_CLK-1:0] clk,
  output [NUM_INPUT_CLK-1:0] rstn
);
  generate for (genvar i = 0; i < NUM_INPUT_CLK; i++) begin: g
    reg [1:0]  sync = 2'b00;
    reg [15:0] cnt  = 0;
    reg        r    = 1'b0;
    always @(posedge clk[i]) begin
      sync <= {sync[0], mod_rstn};
      if (!sync[1]) begin
        cnt <= 0;
        r   <= 1'b0;
      end else if (cnt < RESET_DURATION) begin
        cnt <= cnt + 1;
      end else begin
        r <= 1'b1;
      end
    end
    assign rstn[i] = r;
  end
  endgenerate
  assign mod_rst_done = rstn[0];
endmodule
