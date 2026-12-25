// zgpu_axil: AXI4-Lite slave and register file (SPEC sections 1 and 5).
//
// Write channel: AW and W are accepted in either order or together; once both
// are held the write is done and BVALID is raised and held until BREADY. No
// new AW or W is accepted while a response is pending (one write in flight).
// Read channel: one read in flight; the data is returned 3 cycles after the
// AR handshake (the framebuffer RAM has read latency 2) and RVALID is held
// until RREADY. Every response is OKAY. Byte strobes and prot are ignored.
//
// Writes while BUSY (or while a START is being taken) are ignored; SPEC says
// the host never does this, and it keeps a run's inputs stable.
module zgpu_axil (
  input  logic         clk,
  input  logic         rstn,
  input  logic [19:0]  awaddr,
  input  logic         awvalid,
  output logic         awready,
  input  logic [31:0]  wdata,
  input  logic         wvalid,
  output logic         wready,
  output logic [1:0]   bresp,
  output logic         bvalid,
  input  logic         bready,
  input  logic [19:0]  araddr,
  input  logic         arvalid,
  output logic         arready,
  output logic [31:0]  rdata,
  output logic [1:0]   rresp,
  output logic         rvalid,
  input  logic         rready,
  output logic         start_p,
  output logic         start_no_clear,
  input  logic         busy,
  input  logic         done,
  output logic [11:0]  num_tris,
  output logic [10:0]  num_verts,
  output logic [15:0]  clear_color,
  output logic [8:0]   ambient,
  output logic [511:0] mvp_flat,
  output logic [143:0] nmat_flat,
  output logic [47:0]  light_flat,
  output logic         vmem_we,
  output logic [11:0]  vmem_waddr,
  output logic [31:0]  vmem_wdata,
  output logic         imem_we,
  output logic [10:0]  imem_waddr,
  output logic [31:0]  imem_wdata,
  output logic [16:0]  fb_raddr,
  input  logic [15:0]  fb_rdata,
  input  logic [31:0]  cycles,
  input  logic [31:0]  st_drawn,
  input  logic [31:0]  st_culled,
  input  logic [31:0]  st_rejected,
  input  logic [31:0]  st_tested,
  input  logic [31:0]  st_written
);
  localparam logic [31:0] ID_VALUE = 32'h5A47_5055;   // "ZGPU"

  // word indices inside the register page (byte offset / 4)
  localparam logic [5:0] R_CTRL   = 6'd0;
  localparam logic [5:0] R_STATUS = 6'd1;
  localparam logic [5:0] R_NTRIS  = 6'd2;
  localparam logic [5:0] R_CLEAR  = 6'd3;
  localparam logic [5:0] R_AMB    = 6'd4;
  localparam logic [5:0] R_CYC    = 6'd5;
  localparam logic [5:0] R_DRAWN  = 6'd6;
  localparam logic [5:0] R_CULLED = 6'd7;
  localparam logic [5:0] R_REJ    = 6'd8;
  localparam logic [5:0] R_TESTED = 6'd9;
  localparam logic [5:0] R_WRIT   = 6'd10;
  localparam logic [5:0] R_ID     = 6'd11;
  localparam logic [5:0] R_NVERTS = 6'd12;
  localparam int         R_MVP0   = 16;   // 0x40
  localparam int         R_NMAT0  = 32;   // 0x80
  localparam int         R_LIGHT0 = 41;   // 0xA4

  // ------------------------------------------------------------ write channel
  logic        aw_got, w_got;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [19:0] aw_addr_q;          // [1:0] byte offset: SPEC uses word addresses
  /* verilator lint_on UNUSEDSIGNAL */
  logic [31:0] w_data_q;
  logic        do_wr;
  logic        locked;
  logic        wr_is_reg, wr_is_vtx, wr_is_idx;
  logic [5:0]  wr_word;

  assign awready   = !aw_got && !bvalid;
  assign wready    = !w_got  && !bvalid;
  assign bresp     = 2'b00;
  assign do_wr     = aw_got && w_got && !bvalid;
  assign locked    = busy || start_p;
  assign wr_is_reg = (aw_addr_q[19:8]  == 12'h000);
  assign wr_is_vtx = (aw_addr_q[19:14] == 6'b000001);    // 0x04000 .. 0x07FFF
  assign wr_is_idx = (aw_addr_q[19:13] == 7'b0000100);   // 0x08000 .. 0x09FFF
  assign wr_word   = aw_addr_q[7:2];

  always_ff @(posedge clk) begin
    if (!rstn) begin
      aw_got         <= 1'b0;
      w_got          <= 1'b0;
      bvalid         <= 1'b0;
      aw_addr_q      <= '0;
      w_data_q       <= '0;
      start_p        <= 1'b0;
      start_no_clear <= 1'b0;
      num_tris       <= '0;
      num_verts      <= '0;
      clear_color    <= '0;
      ambient        <= '0;
      mvp_flat       <= '0;
      nmat_flat      <= '0;
      light_flat     <= '0;
      vmem_we        <= 1'b0;
      vmem_waddr     <= '0;
      vmem_wdata     <= '0;
      imem_we        <= 1'b0;
      imem_waddr     <= '0;
      imem_wdata     <= '0;
    end else begin
      start_p <= 1'b0;
      vmem_we <= 1'b0;
      imem_we <= 1'b0;

      if (awvalid && awready) begin
        aw_got    <= 1'b1;
        aw_addr_q <= awaddr;
      end
      if (wvalid && wready) begin
        w_got    <= 1'b1;
        w_data_q <= wdata;
      end
      if (bvalid && bready) bvalid <= 1'b0;

      if (do_wr) begin
        aw_got <= 1'b0;
        w_got  <= 1'b0;
        bvalid <= 1'b1;
        if (!locked) begin
          if (wr_is_reg) begin
            case (wr_word)
              R_CTRL: begin
                if (w_data_q[0]) begin
                  start_p        <= 1'b1;
                  start_no_clear <= w_data_q[1];
                end
              end
              R_NTRIS:  num_tris    <= w_data_q[11:0];
              R_CLEAR:  clear_color <= w_data_q[15:0];
              R_AMB:    ambient     <= w_data_q[8:0];
              R_NVERTS: num_verts   <= w_data_q[10:0];
              default: ;
            endcase
            for (int k = 0; k < 16; k++)
              if (wr_word == 6'(R_MVP0 + k))   mvp_flat[32*k +: 32]   <= w_data_q;
            for (int k = 0; k < 9; k++)
              if (wr_word == 6'(R_NMAT0 + k))  nmat_flat[16*k +: 16]  <= w_data_q[15:0];
            for (int k = 0; k < 3; k++)
              if (wr_word == 6'(R_LIGHT0 + k)) light_flat[16*k +: 16] <= w_data_q[15:0];
          end
          if (wr_is_vtx) begin
            vmem_we    <= 1'b1;
            vmem_waddr <= aw_addr_q[13:2];
            vmem_wdata <= w_data_q;
          end
          if (wr_is_idx) begin
            imem_we    <= 1'b1;
            imem_waddr <= aw_addr_q[12:2];
            imem_wdata <= w_data_q;
          end
        end
      end
    end
  end

  // ------------------------------------------------------------ read channel
  logic        ar_busy;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [19:0] ar_addr_q;          // [1:0] byte offset: SPEC uses word addresses
  /* verilator lint_on UNUSEDSIGNAL */
  logic [1:0]  rd_cnt;
  logic        rd_is_reg, rd_is_fb;
  logic [5:0]  rd_word;
  logic [31:0] reg_rdata;

  assign arready   = !ar_busy && !rvalid;
  assign rresp     = 2'b00;
  assign fb_raddr  = ar_addr_q[18:2];
  assign rd_is_reg = (ar_addr_q[19:8] == 12'h000);
  assign rd_is_fb  = ar_addr_q[19] && (ar_addr_q[18:2] < 17'd76800);
  assign rd_word   = ar_addr_q[7:2];

  always_comb begin
    reg_rdata = 32'h0;
    if (rd_is_reg) begin
      case (rd_word)
        R_STATUS: reg_rdata = {30'h0, done, busy};
        R_NTRIS:  reg_rdata = {20'h0, num_tris};
        R_CLEAR:  reg_rdata = {16'h0, clear_color};
        R_AMB:    reg_rdata = {23'h0, ambient};
        R_CYC:    reg_rdata = cycles;
        R_DRAWN:  reg_rdata = st_drawn;
        R_CULLED: reg_rdata = st_culled;
        R_REJ:    reg_rdata = st_rejected;
        R_TESTED: reg_rdata = st_tested;
        R_WRIT:   reg_rdata = st_written;
        R_ID:     reg_rdata = ID_VALUE;
        R_NVERTS: reg_rdata = {21'h0, num_verts};
        default:  reg_rdata = 32'h0;
      endcase
      for (int k = 0; k < 16; k++)
        if (rd_word == 6'(R_MVP0 + k))   reg_rdata = mvp_flat[32*k +: 32];
      for (int k = 0; k < 9; k++)
        if (rd_word == 6'(R_NMAT0 + k))  reg_rdata = {{16{nmat_flat[16*k+15]}}, nmat_flat[16*k +: 16]};
      for (int k = 0; k < 3; k++)
        if (rd_word == 6'(R_LIGHT0 + k)) reg_rdata = {{16{light_flat[16*k+15]}}, light_flat[16*k +: 16]};
    end
  end

  always_ff @(posedge clk) begin
    if (!rstn) begin
      ar_busy   <= 1'b0;
      ar_addr_q <= '0;
      rd_cnt    <= '0;
      rvalid    <= 1'b0;
      rdata     <= '0;
    end else begin
      if (arvalid && arready) begin
        ar_busy   <= 1'b1;
        ar_addr_q <= araddr;
        rd_cnt    <= '0;
      end else if (ar_busy) begin
        // fb_raddr is presented in rd_cnt 0, fb_rdata is valid in rd_cnt 2
        rd_cnt <= rd_cnt + 2'd1;
        if (rd_cnt == 2'd2) begin
          ar_busy <= 1'b0;
          rvalid  <= 1'b1;
          rdata   <= rd_is_fb ? {16'h0, fb_rdata} : reg_rdata;
        end
      end
      if (rvalid && rready) rvalid <= 1'b0;
    end
  end
endmodule
