// zgpu_vertex: vertex pass (SPEC section 3).
//
// One vertex at a time. For vertex v the FSM reads its 4 words, lets the
// free-running position and lighting pipelines settle, checks (a) and (b),
// runs the restoring divider for inv_w = floor(2^40 / cw), lets the NDC and
// viewport pipeline settle, then writes the post-transform record.
//
// The pipelines below take their operands from registers that stay constant
// while one vertex is in work, so waiting a fixed count longer than the
// pipeline depth gives exact results. Every width is chosen so that it holds
// the unbounded result for every input SPEC allows.
//
// Record layout (72 bits):
//   [70] valid, [69:55] sx, [54:40] sy, [39:24] z16, [23:16] lr, [15:8] lg, [7:0] lb
module zgpu_vertex (
  input  logic         clk,
  input  logic         rstn,
  input  logic         go,
  input  logic [10:0]  num_verts,     // 0..1024 (clamped by the core)
  input  logic [511:0] mvp_flat,      // MVP[k] at [32k+31:32k]
  input  logic [143:0] nmat_flat,     // NMAT[k] at [16k+15:16k]
  input  logic [47:0]  light_flat,    // LIGHT[k] at [16k+15:16k]
  input  logic [8:0]   ambient,
  output logic [11:0]  vmem_raddr,
  input  logic [31:0]  vmem_rdata,
  output logic         ptv_we,
  output logic [9:0]   ptv_waddr,
  output logic [71:0]  ptv_wdata,
  output logic         done_p
);
  // Wait counts. Each is larger than the matching pipeline depth.
  localparam logic [3:0] POS_WAIT = 4'd9;   // position pipeline depth 6
  localparam logic [3:0] NDC_WAIT = 4'd11;  // NDC pipeline depth 8
  // Lighting depth is 17; a valid vertex gives it more than 9 + 41 + 11 cycles.

  // ---------------------------------------------------------------- config
  logic signed [31:0] M [4][4];
  logic signed [15:0] N [3][3];
  logic signed [15:0] L [3];
  logic        [8:0]  amb;
  logic        [8:0]  amb_inv;       // 256 - AMB in [0, 256]

  always_comb begin
    for (int r = 0; r < 4; r++)
      for (int c = 0; c < 4; c++)
        M[r][c] = $signed(mvp_flat[32*(4*r+c) +: 32]);
    for (int r = 0; r < 3; r++)
      for (int c = 0; c < 3; c++)
        N[r][c] = $signed(nmat_flat[16*(3*r+c) +: 16]);
    for (int r = 0; r < 3; r++)
      L[r] = $signed(light_flat[16*r +: 16]);
    amb     = (ambient > 9'd256) ? 9'd256 : ambient;
    amb_inv = 9'd256 - amb;
  end

  // ---------------------------------------------------------------- FSM regs
  typedef enum logic [2:0] {S_IDLE, S_FETCH, S_POS, S_DIV0, S_DIV1, S_NDC, S_WR} state_t;
  state_t      st;
  logic [10:0] v;
  logic [3:0]  cnt;
  logic [31:0] vw [4];
  logic        ab_ok;                 // checks (a) and (b) passed

  assign vmem_raddr = {v[9:0], cnt[1:0]};

  // ---------------------------------------------------------------- fields
  logic signed [15:0] p_in [3];
  logic signed [15:0] n_in [3];
  logic        [7:0]  c_in [3];
  assign p_in[0] = $signed(vw[0][15:0]);
  assign p_in[1] = $signed(vw[0][31:16]);
  assign p_in[2] = $signed(vw[1][15:0]);
  assign n_in[0] = $signed(vw[1][31:16]);
  assign n_in[1] = $signed(vw[2][15:0]);
  assign n_in[2] = $signed(vw[2][31:16]);
  assign c_in[0] = vw[3][23:16];
  assign c_in[1] = vw[3][15:8];
  assign c_in[2] = vw[3][7:0];

  // ---------------------------------------------------------------- 3.1 position
  // clip[r] = (sum_c M[r][c]*p[c] + M[r][3]*4096) >> 12
  // |M*p| <= 2^31 * 2^15 = 2^46 -> 48-bit signed products.
  // |sum| <= 3*2^46 + 2^43 < 2^48 -> 50-bit signed sum (2 guard bits).
  logic signed [15:0] pp  [3];
  logic signed [31:0] pmm [4][3];
  logic signed [47:0] pm1 [4][3];
  logic signed [47:0] pm2 [4][3];
  logic signed [47:0] pm3 [4][3];
  logic signed [49:0] ps1 [4];
  logic signed [49:0] ps2 [4];
  logic signed [49:0] pacc [4];
  logic signed [37:0] clip [4];      // pacc >>> 12

  always_ff @(posedge clk) begin
    for (int c = 0; c < 3; c++) pp[c] <= p_in[c];
    for (int r = 0; r < 4; r++) begin
      for (int c = 0; c < 3; c++) begin
        pmm[r][c] <= M[r][c];
        pm1[r][c] <= 48'(pmm[r][c]) * 48'(pp[c]);
        pm2[r][c] <= pm1[r][c];
        pm3[r][c] <= pm2[r][c];
      end
      ps1[r]  <= 50'(pm3[r][0]) + 50'(pm3[r][1]);
      ps2[r]  <= 50'(pm3[r][2]) + (50'(M[r][3]) <<< 12);
      pacc[r] <= ps1[r] + ps2[r];
    end
  end

  always_comb begin
    for (int r = 0; r < 4; r++) clip[r] = pacc[r][49:12];
  end

  // check (a): clip in [-2^31, 2^31-1]  <=> clip[37:31] all equal
  // check (b): cw >= 4096
  logic chk_a, chk_b;
  always_comb begin
    chk_a = 1'b1;
    for (int r = 0; r < 4; r++)
      if (!((clip[r][37:31] == 7'h00) || (clip[r][37:31] == 7'h7F))) chk_a = 1'b0;
    chk_b = (clip[3] >= 38'sd4096);
  end

  // ---------------------------------------------------------------- 3.2 lighting
  // n'[r] = (sum_c N[r][c]*n[c]) >> 14 : 16x16 products (32 bits), sum 34 bits,
  //          n' in [-196602, 196608] fits 20-bit signed.
  // dot    = (sum_r n'[r]*L[r]) >> 14  : 20x16 products (36 bits), |sum| < 9*2^31
  //          fits 38 bits, dot fits 24 bits.
  logic signed [15:0] ln   [3];
  logic signed [31:0] lm1  [3][3];
  logic signed [31:0] lm2  [3][3];
  logic signed [31:0] lm3  [3][3];
  logic signed [33:0] lsum [3];
  logic signed [19:0] nprm [3];
  logic signed [19:0] ldop [3];
  logic signed [35:0] ldm1 [3];
  logic signed [35:0] ldm2 [3];
  logic signed [35:0] ldm3 [3];
  /* verilator lint_off UNUSEDSIGNAL */
  logic signed [37:0] ldsum;         // [13:0] dropped by >> 14
  /* verilator lint_on UNUSEDSIGNAL */
  logic signed [23:0] dot;
  logic        [14:0] li;            // I = clamp(dot, 0, 16384)
  logic        [22:0] lk1, lk2;      // (256-AMB)*I <= 2^22
  logic        [22:0] lk;            // k <= 2^22
  logic        [30:0] lc1 [3];
  logic        [30:0] lc2 [3];
  logic        [7:0]  lit [3];

  always_comb begin
    for (int r = 0; r < 3; r++) nprm[r] = lsum[r][33:14];
    dot = ldsum[37:14];
  end

  always_ff @(posedge clk) begin
    for (int c = 0; c < 3; c++) ln[c] <= n_in[c];
    for (int r = 0; r < 3; r++) begin
      for (int c = 0; c < 3; c++) begin
        lm1[r][c] <= 32'(N[r][c]) * 32'(ln[c]);
        lm2[r][c] <= lm1[r][c];
        lm3[r][c] <= lm2[r][c];
      end
      lsum[r] <= 34'(lm3[r][0]) + 34'(lm3[r][1]) + 34'(lm3[r][2]);
      ldop[r] <= nprm[r];
      ldm1[r] <= 36'(ldop[r]) * 36'(L[r]);
      ldm2[r] <= ldm1[r];
      ldm3[r] <= ldm2[r];
    end
    ldsum <= 38'(ldm3[0]) + 38'(ldm3[1]) + 38'(ldm3[2]);
    if (dot < 24'sd0)            li <= 15'd0;
    else if (dot > 24'sd16384)   li <= 15'd16384;
    else                         li <= dot[14:0];
    lk1 <= 23'(amb_inv) * 23'(li);
    lk2 <= lk1;
    lk  <= lk2 + {amb[8:0], 14'd0};
    for (int ch = 0; ch < 3; ch++) begin
      lc1[ch] <= 31'(c_in[ch]) * 31'(lk);
      lc2[ch] <= lc1[ch];
      lit[ch] <= (lc2[ch][30:22] > 9'd255) ? 8'd255 : lc2[ch][29:22];
    end
  end

  // ---------------------------------------------------------------- divider
  logic        div_start;
  logic        div_busy;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [40:0] div_quo;              // inv_w <= 2^28, so [40:29] are zero
  logic signed [31:0] cxr, cyr, czr, cwr;   // cwr[31] is 0 after check (b)
  /* verilator lint_on UNUSEDSIGNAL */

  assign div_start = (st == S_DIV0);

  zgpu_div #(.NW(41), .DW(31)) u_div (
    .clk   (clk),
    .rstn  (rstn),
    .start (div_start),
    .num   (41'h100_0000_0000),       // 2^40
    .den   (cwr[30:0]),               // cw in [4096, 2^31-1]
    .busy  (div_busy),
    .quo   (div_quo)
  );

  // ---------------------------------------------------------------- NDC, viewport
  // nx_ = (cx * inv_w) >> 24 : 32-bit signed x 29-bit unsigned (inv_w <= 2^28),
  //       |product| <= 2^59 -> 62-bit signed product, nd 38 bits.
  logic signed [29:0] ninv;
  logic signed [31:0] nc   [3];
  logic signed [61:0] nm1  [3];
  logic signed [61:0] nm2  [3];
  logic signed [61:0] nm3  [3];
  logic signed [61:0] nm4  [3];
  logic signed [37:0] nd   [3];
  logic               n_chk_c, n_chk_d;
  logic signed [23:0] tsx, tsy;
  /* verilator lint_off UNUSEDSIGNAL */
  logic signed [18:0] tz;            // [0] dropped by >> 1
  /* verilator lint_on UNUSEDSIGNAL */
  logic               n_chk_cd;
  /* verilator lint_off UNUSEDSIGNAL */
  logic signed [35:0] psx, psy;      // [15:0] dropped by >> 16
  /* verilator lint_on UNUSEDSIGNAL */
  logic signed [17:0] pz;
  logic signed [19:0] sx_w, sy_w;
  logic signed [14:0] f_sx, f_sy;
  logic        [15:0] f_z;
  logic               f_valid;

  always_comb begin
    for (int i = 0; i < 3; i++) nd[i] = nm4[i][61:24];
    sx_w = psx[35:16];
    sy_w = psy[35:16];
  end

  always_ff @(posedge clk) begin
    ninv  <= $signed({1'b0, div_quo[28:0]});
    nc[0] <= cxr;
    nc[1] <= cyr;
    nc[2] <= czr;
    for (int i = 0; i < 3; i++) begin
      nm1[i] <= 62'(nc[i]) * 62'(ninv);
      nm2[i] <= nm1[i];
      nm3[i] <= nm2[i];
      nm4[i] <= nm3[i];
    end
    // (c) nx_, ny_ in [-2^20, 2^20-1]   (d) nz_ in [-65536, 65536]
    n_chk_c <= ((nd[0][37:20] == 18'h00000) || (nd[0][37:20] == 18'h3FFFF)) &&
               ((nd[1][37:20] == 18'h00000) || (nd[1][37:20] == 18'h3FFFF));
    n_chk_d <= (nd[2] >= -38'sd65536) && (nd[2] <= 38'sd65536);
    // With (c), nx_ fits 22-bit signed; with (d), nz_ fits 18-bit signed.
    tsx <= 24'($signed(nd[0][21:0])) + 24'sd65536;
    tsy <= 24'sd65536 - 24'($signed(nd[1][21:0]));
    tz  <= 19'($signed(nd[2][17:0])) + 19'sd65536;
    // *2560 = <<11 + <<9 ; *1920 = <<11 - <<7 ; |t*2560| < 2^32
    psx <= (36'(tsx) <<< 11) + (36'(tsx) <<< 9);
    psy <= (36'(tsy) <<< 11) - (36'(tsy) <<< 7);
    pz  <= tz[18:1];
    n_chk_cd <= n_chk_c && n_chk_d;
    // (e) sx, sy in [-16384, 16383]
    f_valid <= n_chk_cd &&
               ((sx_w[19:14] == 6'h00) || (sx_w[19:14] == 6'h3F)) &&
               ((sy_w[19:14] == 6'h00) || (sy_w[19:14] == 6'h3F));
    f_sx    <= sx_w[14:0];
    f_sy    <= sy_w[14:0];
    f_z     <= (pz > 18'sd65535) ? 16'hFFFF : pz[15:0];
  end

  // ---------------------------------------------------------------- FSM
  always_ff @(posedge clk) begin
    if (!rstn) begin
      st        <= S_IDLE;
      v         <= '0;
      cnt       <= '0;
      ab_ok     <= 1'b0;
      done_p    <= 1'b0;
      ptv_we    <= 1'b0;
      ptv_waddr <= '0;
      ptv_wdata <= '0;
    end else begin
      done_p <= 1'b0;
      ptv_we <= 1'b0;
      case (st)
        S_IDLE: begin
          if (go) begin
            v   <= '0;
            cnt <= '0;
            if (num_verts == 11'd0) done_p <= 1'b1;
            else                    st     <= S_FETCH;
          end
        end
        S_FETCH: begin
          // address {v, cnt} presented in cnt 0..3, word arrives in cnt 2..5
          if (cnt >= 4'd2) vw[cnt[1:0] - 2'd2] <= vmem_rdata;
          if (cnt == 4'd5) begin
            cnt <= '0;
            st  <= S_POS;
          end else begin
            cnt <= cnt + 4'd1;
          end
        end
        S_POS: begin
          if (cnt == POS_WAIT) begin
            cxr   <= clip[0][31:0];
            cyr   <= clip[1][31:0];
            czr   <= clip[2][31:0];
            cwr   <= clip[3][31:0];
            ab_ok <= chk_a && chk_b;
            cnt   <= '0;
            st    <= (chk_a && chk_b) ? S_DIV0 : S_WR;
          end else begin
            cnt <= cnt + 4'd1;
          end
        end
        S_DIV0: st <= S_DIV1;               // div_start is high in this state
        S_DIV1: begin
          if (!div_busy) begin
            cnt <= '0;
            st  <= S_NDC;
          end
        end
        S_NDC: begin
          if (cnt == NDC_WAIT) st  <= S_WR;
          else                 cnt <= cnt + 4'd1;
        end
        S_WR: begin
          ptv_we    <= 1'b1;
          ptv_waddr <= v[9:0];
          ptv_wdata <= {1'b0, (ab_ok && f_valid), f_sx, f_sy, f_z, lit[0], lit[1], lit[2]};
          cnt       <= '0;
          if (v + 11'd1 == num_verts) begin
            done_p <= 1'b1;
            st     <= S_IDLE;
          end else begin
            v  <= v + 11'd1;
            st <= S_FETCH;
          end
        end
        default: st <= S_IDLE;
      endcase
    end
  end
endmodule
