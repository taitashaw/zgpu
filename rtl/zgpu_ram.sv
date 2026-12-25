// zgpu_ram: simple dual-port RAM (one write port, one read port, one clock).
//
// Read timing: raddr is sampled at a rising edge E0; the word is in rdata
// after the next edge, E1. So rdata is valid in the second cycle after the cycle
// that presented raddr ("read latency 2"). The second register is the BRAM
// output register (DOB_REG), so the block RAM runs fully registered.
//
// INIT gives every word a power-up value (block RAM INIT attributes on the
// FPGA, an initial loop in simulation).
module zgpu_ram #(
  parameter int            AW    = 10,
  parameter int            DW    = 32,
  parameter int            DEPTH = 1024,
  parameter logic [DW-1:0] INIT  = '0
) (
  input  logic          clk,
  input  logic          we,
  input  logic [AW-1:0] waddr,
  input  logic [DW-1:0] wdata,
  input  logic [AW-1:0] raddr,
  output logic [DW-1:0] rdata
);
  (* ram_style = "block" *) logic [DW-1:0] mem [0:DEPTH-1];
  logic [DW-1:0] rd1;

  initial begin
    for (int i = 0; i < DEPTH; i++) mem[i] = INIT;
  end

  always_ff @(posedge clk) begin
    if (we) mem[waddr] <= wdata;
    rd1   <= mem[raddr];
    rdata <= rd1;
  end
endmodule
