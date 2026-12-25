// zgpu_div: sequential restoring divider, one quotient bit per clock.
//
// quo = floor(num / den) for den > 0, exact for every NW-bit num and DW-bit den.
// start is a one-cycle pulse; busy is high in the NW cycles that follow and
// quo is valid once busy has fallen. Inputs are captured at start.
//
// Invariant: rem < den < 2^DW, so trial = 2*rem + bit < 2^(DW+1) fits DW+1 bits.
module zgpu_div #(
  parameter int NW = 41,
  parameter int DW = 31
) (
  input  logic          clk,
  input  logic          rstn,
  input  logic          start,
  input  logic [NW-1:0] num,
  input  logic [DW-1:0] den,
  output logic          busy,
  output logic [NW-1:0] quo
);
  localparam int CW = $clog2(NW + 1);

  logic [DW-1:0] rem;
  logic [DW-1:0] den_q;
  logic [CW-1:0] cnt;
  logic [DW:0]   trial;
  logic [DW:0]   diff;

  assign trial = {rem, quo[NW-1]};
  assign diff  = trial - {1'b0, den_q};

  always_ff @(posedge clk) begin
    if (!rstn) begin
      busy <= 1'b0;
      cnt  <= '0;
    end else if (start) begin
      busy <= 1'b1;
      cnt  <= CW'(NW);
    end else if (busy) begin
      cnt <= cnt - CW'(1);
      if (cnt == CW'(1)) busy <= 1'b0;
    end
  end

  always_ff @(posedge clk) begin
    if (start) begin
      rem   <= '0;
      quo   <= num;
      den_q <= den;
    end else if (busy) begin
      if (!diff[DW]) begin
        rem <= diff[DW-1:0];
        quo <= {quo[NW-2:0], 1'b1};
      end else begin
        rem <= trial[DW-1:0];
        quo <= {quo[NW-2:0], 1'b0};
      end
    end
  end
endmodule
