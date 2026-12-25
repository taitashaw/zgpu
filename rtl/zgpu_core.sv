// zgpu_core: run controller, memories, statistic counters.
//
// A run (SPEC section 2):
//   start   -> STATUS.DONE := 0, BUSY := 1, counters := 0
//   clear   -> raster clears colour and depth (unless NO_CLEAR); runs in
//              parallel with the vertex pass (they touch different memories)
//   vertex  -> post-transform records of vertices 0 .. NUM_VERTS-1
//   triangle-> setup walks triangles in order; raster draws each one only
//              after the clear has finished and the previous triangle drained
//   end     -> BUSY := 0, DONE := 1 once setup is done and raster is idle
module zgpu_core (
  input  logic         clk,
  input  logic         rstn,
  input  logic         start_p,
  input  logic         start_no_clear,
  output logic         busy,
  output logic         done,
  input  logic [11:0]  num_tris,
  input  logic [10:0]  num_verts,
  input  logic [15:0]  clear_color,
  input  logic [8:0]   ambient,
  input  logic [511:0] mvp_flat,
  input  logic [143:0] nmat_flat,
  input  logic [47:0]  light_flat,
  input  logic         vmem_we,
  input  logic [11:0]  vmem_waddr,
  input  logic [31:0]  vmem_wdata,
  input  logic         imem_we,
  input  logic [10:0]  imem_waddr,
  input  logic [31:0]  imem_wdata,
  input  logic [16:0]  fb_raddr,
  output logic [15:0]  fb_rdata,
  output logic [31:0]  cycles,
  output logic [31:0]  st_drawn,
  output logic [31:0]  st_culled,
  output logic [31:0]  st_rejected,
  output logic [31:0]  st_tested,
  output logic [31:0]  st_written
);
  // Out-of-range counts (not allowed by SPEC) are clamped to the memory sizes.
  logic [10:0] nv_eff;
  logic [11:0] nt_eff;
  assign nv_eff = (num_verts > 11'd1024) ? 11'd1024 : num_verts;
  assign nt_eff = (num_tris  > 12'd2048) ? 12'd2048 : num_tris;

  // ------------------------------------------------------------ memories
  logic [11:0] vtx_raddr;
  logic [31:0] vtx_rdata;
  logic [10:0] idx_raddr;
  logic [31:0] idx_rdata;
  logic        ptv_we;
  logic [9:0]  ptv_waddr, ptv_raddr;
  logic [71:0] ptv_wdata, ptv_rdata;
  logic        fb_we;
  logic [16:0] fb_waddr;
  logic [15:0] fb_wcol, fb_wz;
  logic [16:0] dep_raddr;
  logic [15:0] dep_rdata;

  zgpu_ram #(.AW(12), .DW(32), .DEPTH(4096)) u_vmem (
    .clk(clk), .we(vmem_we), .waddr(vmem_waddr), .wdata(vmem_wdata),
    .raddr(vtx_raddr), .rdata(vtx_rdata));

  zgpu_ram #(.AW(11), .DW(32), .DEPTH(2048)) u_imem (
    .clk(clk), .we(imem_we), .waddr(imem_waddr), .wdata(imem_wdata),
    .raddr(idx_raddr), .rdata(idx_rdata));

  zgpu_ram #(.AW(10), .DW(72), .DEPTH(1024)) u_ptv (
    .clk(clk), .we(ptv_we), .waddr(ptv_waddr), .wdata(ptv_wdata),
    .raddr(ptv_raddr), .rdata(ptv_rdata));

  // Both frame memories power up as zero, the block RAM default: colour 0x0000,
  // depth stored inverted so zero means 0xFFFF (as if cleared with colour 0).
  zgpu_ram #(.AW(17), .DW(16), .DEPTH(76800), .INIT(16'h0000)) u_cbuf (
    .clk(clk), .we(fb_we), .waddr(fb_waddr), .wdata(fb_wcol),
    .raddr(fb_raddr), .rdata(fb_rdata));

  zgpu_ram #(.AW(17), .DW(16), .DEPTH(76800), .INIT(16'h0000)) u_dbuf (
    .clk(clk), .we(fb_we), .waddr(fb_waddr), .wdata(fb_wz),
    .raddr(dep_raddr), .rdata(dep_rdata));

  // ------------------------------------------------------------ units
  logic vert_go, vert_done_p;
  logic setup_go, setup_done_p;
  logic clear_go;
  logic inc_rej, inc_cull, inc_drawn, add_tested_v, inc_written;
  logic [16:0] add_tested;
  logic raster_idle;

  logic               desc_valid, desc_take;
  logic [8:0]         d_x0, d_x1;
  logic [7:0]         d_y0, d_y1;
  logic [16:0]        d_addr0;
  logic signed [32:0] d_w   [3];
  logic signed [20:0] d_stx [3];
  logic signed [20:0] d_sty [3];
  logic [3:0]         d_sh;
  logic [34:0]        d_inv;
  logic [15:0]        d_z   [3];
  logic [7:0]         d_c   [9];

  zgpu_vertex u_vertex (
    .clk(clk), .rstn(rstn), .go(vert_go), .num_verts(nv_eff),
    .mvp_flat(mvp_flat), .nmat_flat(nmat_flat), .light_flat(light_flat), .ambient(ambient),
    .vmem_raddr(vtx_raddr), .vmem_rdata(vtx_rdata),
    .ptv_we(ptv_we), .ptv_waddr(ptv_waddr), .ptv_wdata(ptv_wdata),
    .done_p(vert_done_p));

  zgpu_setup u_setup (
    .clk(clk), .rstn(rstn), .go(setup_go), .num_tris(nt_eff),
    .imem_raddr(idx_raddr), .imem_rdata(idx_rdata),
    .ptv_raddr(ptv_raddr), .ptv_rdata(ptv_rdata),
    .inc_rej(inc_rej), .inc_cull(inc_cull), .inc_drawn(inc_drawn),
    .add_tested_v(add_tested_v), .add_tested(add_tested),
    .desc_valid(desc_valid), .desc_take(desc_take),
    .d_x0(d_x0), .d_x1(d_x1), .d_y0(d_y0), .d_y1(d_y1), .d_addr0(d_addr0),
    .d_w(d_w), .d_stx(d_stx), .d_sty(d_sty), .d_sh(d_sh), .d_inv(d_inv),
    .d_z(d_z), .d_c(d_c),
    .done_p(setup_done_p));

  zgpu_raster u_raster (
    .clk(clk), .rstn(rstn), .clear_go(clear_go), .clear_color(clear_color),
    .desc_valid(desc_valid), .desc_take(desc_take),
    .d_x0(d_x0), .d_x1(d_x1), .d_y0(d_y0), .d_y1(d_y1), .d_addr0(d_addr0),
    .d_w(d_w), .d_stx(d_stx), .d_sty(d_sty), .d_sh(d_sh), .d_inv(d_inv),
    .d_z(d_z), .d_c(d_c),
    .dep_raddr(dep_raddr), .dep_rdata(dep_rdata),
    .fb_we(fb_we), .fb_waddr(fb_waddr), .fb_wcol(fb_wcol), .fb_wz(fb_wz),
    .inc_written(inc_written), .idle(raster_idle));

  // ------------------------------------------------------------ run control
  typedef enum logic [1:0] {C_IDLE, C_VERT, C_TRI, C_DRAIN} cstate_t;
  cstate_t cst;

  always_ff @(posedge clk) begin
    if (!rstn) begin
      cst      <= C_IDLE;
      busy     <= 1'b0;
      done     <= 1'b0;
      vert_go  <= 1'b0;
      setup_go <= 1'b0;
      clear_go <= 1'b0;
      cycles   <= '0;
    end else begin
      vert_go  <= 1'b0;
      setup_go <= 1'b0;
      clear_go <= 1'b0;
      if (busy) cycles <= cycles + 32'd1;
      case (cst)
        C_IDLE: begin
          if (start_p) begin
            busy     <= 1'b1;
            done     <= 1'b0;
            cycles   <= '0;
            vert_go  <= 1'b1;
            clear_go <= !start_no_clear;
            cst      <= C_VERT;
          end
        end
        C_VERT: begin
          if (vert_done_p) begin
            setup_go <= 1'b1;
            cst      <= C_TRI;
          end
        end
        C_TRI: begin
          if (setup_done_p) cst <= C_DRAIN;
        end
        C_DRAIN: begin
          // clear_go was issued in C_IDLE, so clr_active is already visible here
          if (raster_idle) begin
            busy <= 1'b0;
            done <= 1'b1;
            cst  <= C_IDLE;
          end
        end
        default: cst <= C_IDLE;
      endcase
    end
  end

  // ------------------------------------------------------------ statistics
  always_ff @(posedge clk) begin
    if (!rstn) begin
      st_drawn    <= '0;
      st_culled   <= '0;
      st_rejected <= '0;
      st_tested   <= '0;
      st_written  <= '0;
    end else if (start_p && (cst == C_IDLE)) begin
      st_drawn    <= '0;
      st_culled   <= '0;
      st_rejected <= '0;
      st_tested   <= '0;
      st_written  <= '0;
    end else begin
      if (inc_drawn)    st_drawn    <= st_drawn    + 32'd1;
      if (inc_cull)     st_culled   <= st_culled   + 32'd1;
      if (inc_rej)      st_rejected <= st_rejected + 32'd1;
      if (add_tested_v) st_tested   <= st_tested   + 32'(add_tested);
      if (inc_written)  st_written  <= st_written  + 32'd1;
    end
  end
endmodule
