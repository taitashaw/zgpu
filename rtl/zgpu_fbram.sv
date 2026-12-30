// zgpu_fbram: one frame memory (colour or depth) in UltraRAM.
//
// Same ports and same read latency (2) as zgpu_ram, so nothing around it changes.
//
// An UltraRAM is always 4,096 words of 72 bits. A 16-bit pixel per word would
// waste most of it, so four pixels share one word: 76,800 pixels are 19,200
// words, which fits in five UltraRAMs. The low two address bits pick the pixel
// in the word: a byte write enable on the way in, a 4 to 1 choice on the way out.
//
// UltraRAM powers up as zero and cannot be given another start value. Both
// frame memories need zero, so nothing is lost.
module zgpu_fbram #(
  parameter int AW    = 17,
  parameter int DEPTH = 76800          // pixels, a multiple of 4
) (
  input  logic          clk,
  input  logic          we,
  input  logic [AW-1:0] waddr,
  input  logic [15:0]   wdata,
  input  logic [AW-1:0] raddr,
  output logic [15:0]   rdata
);
  localparam int WORDS = DEPTH / 4;

  (* ram_style = "ultra" *) logic [63:0] mem [0:WORDS-1];
  logic [63:0] rd1, rd2;
  logic [1:0]  sel1, sel2;
  logic [7:0]  be;

  assign be = we ? (8'b0000_0011 << {waddr[1:0], 1'b0}) : 8'b0;

  // synthesis translate_off
  initial for (int i = 0; i < WORDS; i++) mem[i] = '0;
  // synthesis translate_on

  always_ff @(posedge clk) begin
    for (int b = 0; b < 8; b++)
      if (be[b]) mem[waddr[AW-1:2]][8*b +: 8] <= wdata[8*(b%2) +: 8];
    rd1  <= mem[raddr[AW-1:2]];
    rd2  <= rd1;                       // the UltraRAM output register
    sel1 <= raddr[1:0];
    sel2 <= sel1;
  end

  assign rdata = rd2[16*sel2 +: 16];
endmodule
