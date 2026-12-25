// zgpu_setup: triangle pass front end (SPEC section 4, steps 1 to 5).
//
// For t = 0 .. NUM_TRIS-1 in order: read the triangle word, read the three
// post-transform records, reject (any vertex invalid), compute the area A and
// cull (A <= 0), count the triangle as drawn, find sh and A' = A >> sh, run the
// restoring divider for inv_a = floor(2^34 / A'), compute the clamped bounding
// box, the box area and the three edge functions at the first box pixel. A
// triangle with a non-empty box is handed to the rasteriser through a one-entry
// descriptor register (desc_valid / desc_take), so setup of triangle t+1
// overlaps rasterisation of triangle t. Setup never touches the depth or
// colour buffer, so this overlap cannot change any result.
//
// Edge e uses (a, b) = (V1, V2), (V2, V0), (V0, V1) for e = 0, 1, 2:
//   w_e(P) = dx_e * (P.y - a.y) - dy_e * (P.x - a.x),  dx_e = b.x - a.x, dy_e = b.y - a.y
//   step in +x: -16*dy_e, step in +y: +16*dx_e.
module zgpu_setup (
  input  logic               clk,
  input  logic               rstn,
  input  logic               go,
  input  logic [11:0]        num_tris,       // 0..2048 (clamped by the core)
  output logic [10:0]        imem_raddr,
  /* verilator lint_off UNUSEDSIGNAL */
  input  logic [31:0]        imem_rdata,     // [31:30] unused by SPEC
  /* verilator lint_on UNUSEDSIGNAL */
  output logic [9:0]         ptv_raddr,
  /* verilator lint_off UNUSEDSIGNAL */
  input  logic [71:0]        ptv_rdata,      // [71] is padding to 72 bits
  /* verilator lint_on UNUSEDSIGNAL */
  output logic               inc_rej,
  output logic               inc_cull,
  output logic               inc_drawn,
  output logic               add_tested_v,
  output logic [16:0]        add_tested,
  output logic               desc_valid,
  input  logic               desc_take,
  output logic [8:0]         d_x0,
  output logic [8:0]         d_x1,
  output logic [7:0]         d_y0,
  output logic [7:0]         d_y1,
  output logic [16:0]        d_addr0,
  output logic signed [32:0] d_w   [3],
  output logic signed [20:0] d_stx [3],
  output logic signed [20:0] d_sty [3],
  output logic [3:0]         d_sh,
  output logic [34:0]        d_inv,
  output logic [15:0]        d_z   [3],
  output logic [7:0]         d_c   [9],      // index 3*vertex + channel (r, g, b)
  output logic               done_p
);
  localparam logic [3:0] AREA_WAIT = 4'd6;   // A is valid from pc = 5
  localparam logic [3:0] EDGE_WAIT = 4'd8;   // edge values valid from pc = 7

  typedef enum logic [3:0] {
    S_IDLE, S_IDX, S_VTX, S_CHK, S_AREA, S_NORM1, S_NORM2, S_DIV0, S_DIV1, S_HAND, S_NEXT
  } state_t;

  state_t      st;
  logic [11:0] t;
  logic [2:0]  cnt;
  logic [3:0]  pc;                // cycles since S_CHK (saturates at 15)
  logic [9:0]  vi [3];

  // post-transform records of V0, V1, V2
  logic               vval [3];
  logic signed [14:0] vx   [3];
  logic signed [14:0] vy   [3];
  logic        [15:0] vz   [3];
  logic        [7:0]  vc   [9];

  logic [1:0]  slot;              // record slot written in S_VTX (cnt - 2)
  assign slot       = cnt[1:0] - 2'd2;
  assign imem_raddr = t[10:0];
  assign ptv_raddr  = (cnt == 3'd0) ? vi[0] : (cnt == 3'd1) ? vi[1] : vi[2];

  // ------------------------------------------------------------ free-running datapath
  // Inputs are the V registers, which hold still from S_CHK to S_NEXT.
  // Differences of 15-bit signed values fit 16-bit signed.
  logic signed [15:0] q_d1, q_d2, q_d3, q_d4;
  logic signed [15:0] e_dx [3];
  logic signed [15:0] e_dy [3];
  logic signed [14:0] xmin, xmax, ymin, ymax;
  logic signed [31:0] am1a, am1b, am2a, am2b, am3a, am3b;   // |d*d| < 2^30
  logic signed [32:0] a_r;                                  // A, |A| < 2^31
  logic signed [14:0] xs0, xs1, ys0, ys1;
  logic signed [10:0] bx0, bx1, by0, by1;                   // in [-1024, 1023]
  logic               bempty;
  logic signed [16:0] ry [3];
  logic signed [16:0] rx [3];
  /* verilator lint_off UNUSEDSIGNAL */
  logic signed [10:0] bwt, bht;   // width/height are <= 320/240 when the box is used
  /* verilator lint_on UNUSEDSIGNAL */
  logic        [8:0]  bw;
  logic        [7:0]  bh;
  logic        [16:0] baddr;
  logic signed [32:0] em1a [3], em1b [3], em2a [3], em2b [3], em3a [3], em3b [3];
  logic signed [33:0] w_init [3];
  logic        [16:0] ar1, ar2, ar3, area_r;

  function automatic logic signed [14:0] smin(input logic signed [14:0] a, input logic signed [14:0] b);
    return (a < b) ? a : b;
  endfunction
  function automatic logic signed [14:0] smax(input logic signed [14:0] a, input logic signed [14:0] b);
    return (a > b) ? a : b;
  endfunction

  always_comb begin
    xs0 = xmin >>> 4;
    xs1 = xmax >>> 4;
    ys0 = ymin >>> 4;
    ys1 = ymax >>> 4;
    bwt = bx1 - bx0 + 11'sd1;
    bht = by1 - by0 + 11'sd1;
  end

  always_ff @(posedge clk) begin
    // stage 1
    q_d1    <= 16'(vx[1]) - 16'(vx[0]);     // V1.x - V0.x
    q_d2    <= 16'(vy[2]) - 16'(vy[0]);     // V2.y - V0.y
    q_d3    <= 16'(vy[1]) - 16'(vy[0]);     // V1.y - V0.y
    q_d4    <= 16'(vx[2]) - 16'(vx[0]);     // V2.x - V0.x
    e_dx[0] <= 16'(vx[2]) - 16'(vx[1]);
    e_dy[0] <= 16'(vy[2]) - 16'(vy[1]);
    e_dx[1] <= 16'(vx[0]) - 16'(vx[2]);
    e_dy[1] <= 16'(vy[0]) - 16'(vy[2]);
    e_dx[2] <= 16'(vx[1]) - 16'(vx[0]);
    e_dy[2] <= 16'(vy[1]) - 16'(vy[0]);
    xmin    <= smin(smin(vx[0], vx[1]), vx[2]);
    xmax    <= smax(smax(vx[0], vx[1]), vx[2]);
    ymin    <= smin(smin(vy[0], vy[1]), vy[2]);
    ymax    <= smax(smax(vy[0], vy[1]), vy[2]);
    // stage 2
    am1a <= 32'(q_d1) * 32'(q_d2);
    am1b <= 32'(q_d3) * 32'(q_d4);
    bx0  <= (xs0 < 15'sd0)   ? 11'sd0   : xs0[10:0];
    bx1  <= (xs1 > 15'sd319) ? 11'sd319 : xs1[10:0];
    by0  <= (ys0 < 15'sd0)   ? 11'sd0   : ys0[10:0];
    by1  <= (ys1 > 15'sd239) ? 11'sd239 : ys1[10:0];
    // stage 3
    am2a   <= am1a;
    am2b   <= am1b;
    bempty <= (bx0 > bx1) || (by0 > by1);
    // P0 = (16*x0 + 8, 16*y0 + 8); x0, y0 >= 0 here, so the concatenations are exact.
    ry[0]  <= $signed({2'b00, by0, 4'b1000}) - 17'(vy[1]);
    rx[0]  <= $signed({2'b00, bx0, 4'b1000}) - 17'(vx[1]);
    ry[1]  <= $signed({2'b00, by0, 4'b1000}) - 17'(vy[2]);
    rx[1]  <= $signed({2'b00, bx0, 4'b1000}) - 17'(vx[2]);
    ry[2]  <= $signed({2'b00, by0, 4'b1000}) - 17'(vy[0]);
    rx[2]  <= $signed({2'b00, bx0, 4'b1000}) - 17'(vx[0]);
    bw     <= bwt[8:0];
    bh     <= bht[7:0];
    baddr  <= 17'({by0[7:0], 8'd0}) + 17'({by0[7:0], 6'd0}) + 17'(bx0[8:0]);
    // stage 4
    am3a <= am2a;
    am3b <= am2b;
    for (int e = 0; e < 3; e++) begin
      em1a[e] <= 33'(e_dx[e]) * 33'(ry[e]);
      em1b[e] <= 33'(e_dy[e]) * 33'(rx[e]);
    end
    ar1 <= 17'(bw) * 17'(bh);
    // stage 5
    a_r <= 33'(am3a) - 33'(am3b);
    for (int e = 0; e < 3; e++) begin
      em2a[e] <= em1a[e];
      em2b[e] <= em1b[e];
    end
    ar2 <= ar1;
    // stage 6
    for (int e = 0; e < 3; e++) begin
      em3a[e] <= em2a[e];
      em3b[e] <= em2b[e];
    end
    ar3 <= ar2;
    // stage 7
    for (int e = 0; e < 3; e++) w_init[e] <= 34'(em3a[e]) - 34'(em3b[e]);
    area_r <= ar3;
  end

  // ------------------------------------------------------------ normaliser
  // A in [1, 2^31-1]. sh = max(0, len(A) - 18) = max(0, msb(A) - 17).
  logic [3:0]  sh_c, sh_r;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [30:0] ash;               // A >> sh < 2^18, upper bits are zero
  /* verilator lint_on UNUSEDSIGNAL */
  logic [17:0] ap_r;

  always_comb begin
    sh_c = 4'd0;
    for (int b = 18; b <= 30; b++)
      if (a_r[b]) sh_c = 4'(b - 17);
    ash = a_r[30:0] >> sh_r;
  end

  // ------------------------------------------------------------ divider
  logic        div_start;
  logic        div_busy;
  logic [34:0] div_quo;

  assign div_start = (st == S_DIV0);

  zgpu_div #(.NW(35), .DW(18)) u_div (
    .clk   (clk),
    .rstn  (rstn),
    .start (div_start),
    .num   (35'h4_0000_0000),         // 2^34
    .den   (ap_r),                    // A' in [1, 2^18 - 1]
    .busy  (div_busy),
    .quo   (div_quo)
  );

  // ------------------------------------------------------------ FSM
  always_ff @(posedge clk) begin
    if (!rstn) begin
      st           <= S_IDLE;
      t            <= '0;
      cnt          <= '0;
      pc           <= '0;
      desc_valid   <= 1'b0;
      inc_rej      <= 1'b0;
      inc_cull     <= 1'b0;
      inc_drawn    <= 1'b0;
      add_tested_v <= 1'b0;
      add_tested   <= '0;
      done_p       <= 1'b0;
    end else begin
      inc_rej      <= 1'b0;
      inc_cull     <= 1'b0;
      inc_drawn    <= 1'b0;
      add_tested_v <= 1'b0;
      done_p       <= 1'b0;
      if (pc != 4'hF) pc <= pc + 4'd1;
      if (desc_take) desc_valid <= 1'b0;

      case (st)
        S_IDLE: begin
          if (go) begin
            t   <= '0;
            cnt <= '0;
            if (num_tris == 12'd0) done_p <= 1'b1;
            else                   st     <= S_IDX;
          end
        end
        S_IDX: begin
          // address t presented from cnt 0; word valid in cnt 2
          if (cnt == 3'd2) begin
            vi[0] <= imem_rdata[9:0];
            vi[1] <= imem_rdata[19:10];
            vi[2] <= imem_rdata[29:20];
            cnt   <= '0;
            st    <= S_VTX;
          end else begin
            cnt <= cnt + 3'd1;
          end
        end
        S_VTX: begin
          // addresses i0, i1, i2 presented in cnt 0, 1, 2; records valid in cnt 2, 3, 4
          if (cnt >= 3'd2) begin
            vval[slot] <= ptv_rdata[70];
            vx  [slot] <= $signed(ptv_rdata[69:55]);
            vy  [slot] <= $signed(ptv_rdata[54:40]);
            vz  [slot] <= ptv_rdata[39:24];
            vc  [3*slot + 0] <= ptv_rdata[23:16];
            vc  [3*slot + 1] <= ptv_rdata[15:8];
            vc  [3*slot + 2] <= ptv_rdata[7:0];
          end
          if (cnt == 3'd4) begin
            cnt <= '0;
            pc  <= '0;
            st  <= S_CHK;
          end else begin
            cnt <= cnt + 3'd1;
          end
        end
        S_CHK: begin
          if (!(vval[0] && vval[1] && vval[2])) begin
            inc_rej <= 1'b1;
            st      <= S_NEXT;
          end else begin
            st <= S_AREA;
          end
        end
        S_AREA: begin
          if (pc == AREA_WAIT) begin
            if (a_r <= 33'sd0) begin
              inc_cull <= 1'b1;
              st       <= S_NEXT;
            end else begin
              inc_drawn <= 1'b1;
              st        <= S_NORM1;
            end
          end
        end
        S_NORM1: begin
          sh_r <= sh_c;
          st   <= S_NORM2;
        end
        S_NORM2: begin
          ap_r <= ash[17:0];
          st   <= S_DIV0;
        end
        S_DIV0: st <= S_DIV1;                 // div_start is high in this state
        S_DIV1: begin
          if (!div_busy && (pc >= EDGE_WAIT)) st <= S_HAND;
        end
        S_HAND: begin
          if (bempty) begin
            st <= S_NEXT;
          end else if (!desc_valid) begin
            desc_valid   <= 1'b1;
            add_tested_v <= 1'b1;
            add_tested   <= area_r;
            d_x0    <= bx0[8:0];
            d_x1    <= bx1[8:0];
            d_y0    <= by0[7:0];
            d_y1    <= by1[7:0];
            d_addr0 <= baddr;
            for (int e = 0; e < 3; e++) begin
              d_w[e]   <= w_init[e][32:0];
              d_stx[e] <= -(21'(e_dy[e]) <<< 4);
              d_sty[e] <=  (21'(e_dx[e]) <<< 4);
            end
            d_sh  <= sh_r;
            d_inv <= div_quo;
            for (int i = 0; i < 3; i++) d_z[i] <= vz[i];
            for (int k = 0; k < 9; k++) d_c[k] <= vc[k];
            st <= S_NEXT;
          end
        end
        S_NEXT: begin
          cnt <= '0;
          if (t == num_tris - 12'd1) begin
            done_p <= 1'b1;
            st     <= S_IDLE;
          end else begin
            t  <= t + 12'd1;
            st <= S_IDX;
          end
        end
        default: st <= S_IDLE;
      endcase
    end
  end
endmodule
