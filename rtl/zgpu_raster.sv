// zgpu_raster: clear pass and per-pixel work (SPEC section 2 step 2, section 4 step 6).
//
// Clear: 76,800 cycles, one colour + depth word per cycle through the shared
// write register.
//
// Triangle: the iterator walks the bounding box row by row, one pixel per
// clock, and steps the three edge functions by exact integer adds. The pixel
// pipeline is fixed latency and never stalls:
//
//   s1   inside test, wq_i = w_i >> sh
//   s2   multiplier operand registers
//   s3-5 b_i product (35-bit, 3 registers)
//   s6   b_i = product >> 18
//   s7-8 b_i*z_i and b_i*c_i products (2 registers)
//   s9   partial sums;  s8 address goes to the depth read port
//   s10  z, colour clamp and RGB565 pack; depth word arrives here
//   out  compare z < depth, write register for both buffers
//
// The depth buffer stores the inverted depth (~z). The cleared value 0xFFFF is
// then stored as 0x0000, which is the block RAM power-up value, so no RAM
// initialisation is needed on the FPGA (Vivado ignores initial loops longer
// than 65,536 iterations). z < depth  <=>  z < ~stored.
//
// Sequential order: within one triangle every pixel address is distinct, so
// a read and a write never meet. A new triangle starts only when the iterator
// is done and no pixel of the previous triangle is left in s1..s10 or in the
// write register (full drain), so every write of triangle t lands before the
// first depth read of triangle t+1.
module zgpu_raster (
  input  logic               clk,
  input  logic               rstn,
  input  logic               clear_go,
  input  logic [15:0]        clear_color,
  input  logic               desc_valid,
  output logic               desc_take,
  input  logic [8:0]         d_x0,
  input  logic [8:0]         d_x1,
  input  logic [7:0]         d_y0,
  input  logic [7:0]         d_y1,
  input  logic [16:0]        d_addr0,
  input  logic signed [32:0] d_w   [3],
  input  logic signed [20:0] d_stx [3],
  input  logic signed [20:0] d_sty [3],
  input  logic [3:0]         d_sh,
  input  logic [34:0]        d_inv,
  input  logic [15:0]        d_z   [3],
  input  logic [7:0]         d_c   [9],
  output logic [16:0]        dep_raddr,
  input  logic [15:0]        dep_rdata,
  output logic               fb_we,
  output logic [16:0]        fb_waddr,
  output logic [15:0]        fb_wcol,
  output logic [15:0]        fb_wz,          // inverted depth ~z
  output logic               inc_written,
  output logic               idle
);
  localparam logic [16:0] LAST_PIXEL = 17'd76799;
  localparam logic [16:0] ROW_STRIDE = 17'd320;

  // ------------------------------------------------------------ state
  logic        clr_active;
  logic [16:0] clr_addr;

  logic        it_active;
  logic [8:0]  px, c_x0, c_x1;
  logic [7:0]  py, c_y1;
  logic [16:0] it_addr, row_addr;
  logic signed [32:0] w    [3];
  logic signed [32:0] wrow [3];
  logic signed [20:0] c_stx [3];
  logic signed [20:0] c_sty [3];
  logic [3:0]  c_sh;
  logic [34:0] c_inv;
  logic [15:0] c_z [3];
  logic [7:0]  c_c [9];

  logic [10:1] live;               // stage k holds an inside pixel
  logic        o_live;             // write register holds a pixel
  logic        pending;
  logic        start_tri;

  assign pending   = it_active || (live != 10'd0) || o_live || fb_we;
  assign start_tri = desc_valid && !clr_active && !pending;
  assign desc_take = start_tri;
  assign idle      = !clr_active && !desc_valid && !pending;

  // ------------------------------------------------------------ clear + iterator
  always_ff @(posedge clk) begin
    if (!rstn) begin
      clr_active <= 1'b0;
      clr_addr   <= '0;
      it_active  <= 1'b0;
    end else begin
      if (clear_go) begin
        clr_active <= 1'b1;
        clr_addr   <= '0;
      end else if (clr_active) begin
        clr_addr <= clr_addr + 17'd1;
        if (clr_addr == LAST_PIXEL) clr_active <= 1'b0;
      end

      if (start_tri) begin
        it_active <= 1'b1;
        px        <= d_x0;
        py        <= d_y0;
        c_x0      <= d_x0;
        c_x1      <= d_x1;
        c_y1      <= d_y1;
        it_addr   <= d_addr0;
        row_addr  <= d_addr0;
        for (int i = 0; i < 3; i++) begin
          w[i]     <= d_w[i];
          wrow[i]  <= d_w[i];
          c_stx[i] <= d_stx[i];
          c_sty[i] <= d_sty[i];
          c_z[i]   <= d_z[i];
        end
        for (int k = 0; k < 9; k++) c_c[k] <= d_c[k];
        c_sh  <= d_sh;
        c_inv <= d_inv;
      end else if (it_active) begin
        if (px == c_x1) begin
          if (py == c_y1) begin
            it_active <= 1'b0;
          end else begin
            px       <= c_x0;
            py       <= py + 8'd1;
            row_addr <= row_addr + ROW_STRIDE;
            it_addr  <= row_addr + ROW_STRIDE;
            for (int i = 0; i < 3; i++) begin
              wrow[i] <= wrow[i] + 33'(c_sty[i]);
              w[i]    <= wrow[i] + 33'(c_sty[i]);
            end
          end
        end else begin
          px      <= px + 9'd1;
          it_addr <= it_addr + 17'd1;
          for (int i = 0; i < 3; i++) w[i] <= w[i] + 33'(c_stx[i]);
        end
      end
    end
  end

  // ------------------------------------------------------------ pixel pipeline
  logic [16:0] sa [1:10];
  logic [31:0] wsh [3];
  logic [17:0] s1_wq [3];
  logic [17:0] s2_wq [3];
  logic [34:0] s2_inv;
  logic [34:0] s3_p [3];
  logic [34:0] s4_p [3];
  logic [34:0] s5_p [3];
  logic [16:0] s6_b [3];
  logic [32:0] s7_zp [3];
  logic [32:0] s8_zp [3];
  logic [24:0] s7_cp [9];
  logic [24:0] s8_cp [9];
  logic [33:0] s9_za;
  logic [32:0] s9_zb;
  logic [25:0] s9_ca [3];
  logic [24:0] s9_cb [3];
  logic [15:0] s10_z;
  logic [15:0] s10_col;

  /* verilator lint_off UNUSEDSIGNAL */
  logic [34:0] zsum;               // [15:0] dropped by >> 16
  /* verilator lint_on UNUSEDSIGNAL */
  logic [26:0] csum [3];
  logic [15:0] zc;
  logic [7:0]  cc [3];
  logic [15:0] dep_now;          // depth of the pixel in s10 (stored inverted)
  logic        zpass;

  always_comb begin
    // For an inside pixel w_i is in [0, A], A < 2^31, so bits [31:0] are exact,
    // and w_i >> sh <= A >> sh = A' < 2^18.
    for (int i = 0; i < 3; i++) wsh[i] = w[i][31:0] >> c_sh;
    // sum b_i <= 65536 for an inside pixel, so the sums fit easily; clamp anyway.
    zsum = 35'(s9_za) + 35'(s9_zb);
    zc   = (zsum[34:16] > 19'd65535) ? 16'hFFFF : zsum[31:16];
    for (int ch = 0; ch < 3; ch++) begin
      csum[ch] = 27'(s9_ca[ch]) + 27'(s9_cb[ch]);
      cc[ch]   = (csum[ch][26:16] > 11'd255) ? 8'hFF : csum[ch][23:16];
    end
  end

  assign dep_raddr = sa[8];
  assign dep_now   = ~dep_rdata;
  assign zpass     = (s10_z < dep_now);

  always_ff @(posedge clk) begin
    // s1
    sa[1] <= it_addr;
    for (int i = 0; i < 3; i++) s1_wq[i] <= wsh[i][17:0];
    // s2
    sa[2]  <= sa[1];
    s2_inv <= c_inv;
    for (int i = 0; i < 3; i++) s2_wq[i] <= s1_wq[i];
    // s3..s5: b_i * 2^18 + frac = wq_i * inv_a <= 2^34, exact in 35 bits
    sa[3] <= sa[2];
    sa[4] <= sa[3];
    sa[5] <= sa[4];
    for (int i = 0; i < 3; i++) begin
      s3_p[i] <= 35'(s2_wq[i]) * s2_inv;
      s4_p[i] <= s3_p[i];
      s5_p[i] <= s4_p[i];
    end
    // s6
    sa[6] <= sa[5];
    for (int i = 0; i < 3; i++) s6_b[i] <= s5_p[i][34:18];
    // s7, s8: b_i <= 65536 (17 bits); b*z < 2^33; b*c < 2^25
    sa[7] <= sa[6];
    sa[8] <= sa[7];
    for (int i = 0; i < 3; i++) begin
      s7_zp[i] <= 33'(s6_b[i]) * 33'(c_z[i]);
      s8_zp[i] <= s7_zp[i];
      for (int ch = 0; ch < 3; ch++) begin
        s7_cp[3*i+ch] <= 25'(s6_b[i]) * 25'(c_c[3*i+ch]);
        s8_cp[3*i+ch] <= s7_cp[3*i+ch];
      end
    end
    // s9
    sa[9] <= sa[8];
    s9_za <= 34'(s8_zp[0]) + 34'(s8_zp[1]);
    s9_zb <= s8_zp[2];
    for (int ch = 0; ch < 3; ch++) begin
      s9_ca[ch] <= 26'(s8_cp[ch]) + 26'(s8_cp[3+ch]);
      s9_cb[ch] <= s8_cp[6+ch];
    end
    // s10
    sa[10]  <= sa[9];
    s10_z   <= zc;
    s10_col <= {cc[0][7:3], cc[1][7:2], cc[2][7:3]};
  end

  // ------------------------------------------------------------ live bits, write register
  always_ff @(posedge clk) begin
    if (!rstn) begin
      live        <= '0;
      o_live      <= 1'b0;
      fb_we       <= 1'b0;
      fb_waddr    <= '0;
      fb_wcol     <= '0;
      fb_wz       <= '0;
      inc_written <= 1'b0;
    end else begin
      live[1]     <= it_active && !w[0][32] && !w[1][32] && !w[2][32];
      live[10:2]  <= live[9:1];
      o_live      <= live[10];
      if (clr_active) begin
        fb_we       <= 1'b1;
        fb_waddr    <= clr_addr;
        fb_wcol     <= clear_color;
        fb_wz       <= 16'h0000;       // ~0xFFFF
        inc_written <= 1'b0;
      end else begin
        fb_we       <= live[10] && zpass;
        fb_waddr    <= sa[10];
        fb_wcol     <= s10_col;
        fb_wz       <= ~s10_z;
        inc_written <= live[10] && zpass;
      end
    end
  end
endmodule
