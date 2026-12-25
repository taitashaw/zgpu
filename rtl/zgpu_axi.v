// zgpu_axi: top module of the zgpu fixed-function 3D pipeline (SPEC v1.0).
// Plain Verilog-2001 so that a Vivado block design can use it as a module
// reference. The AXI4-Lite slave and the core are SystemVerilog modules.
`timescale 1ns / 1ps
`default_nettype none
module zgpu_axi (
    (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 aclk CLK" *)
    (* X_INTERFACE_PARAMETER = "ASSOCIATED_BUSIF s_axi, ASSOCIATED_RESET aresetn" *)
    input  wire        aclk,
    (* X_INTERFACE_INFO = "xilinx.com:signal:reset:1.0 aresetn RST" *)
    (* X_INTERFACE_PARAMETER = "POLARITY ACTIVE_LOW" *)
    input  wire        aresetn,          // active-low, synchronous to aclk
    input  wire [19:0] s_axi_awaddr,
    input  wire [2:0]  s_axi_awprot,
    input  wire        s_axi_awvalid,
    output wire        s_axi_awready,
    input  wire [31:0] s_axi_wdata,
    input  wire [3:0]  s_axi_wstrb,
    input  wire        s_axi_wvalid,
    output wire        s_axi_wready,
    output wire [1:0]  s_axi_bresp,
    output wire        s_axi_bvalid,
    input  wire        s_axi_bready,
    input  wire [19:0] s_axi_araddr,
    input  wire [2:0]  s_axi_arprot,
    input  wire        s_axi_arvalid,
    output wire        s_axi_arready,
    output wire [31:0] s_axi_rdata,
    output wire [1:0]  s_axi_rresp,
    output wire        s_axi_rvalid,
    input  wire        s_axi_rready,
    (* X_INTERFACE_INFO = "xilinx.com:signal:interrupt:1.0 irq INTERRUPT" *)
    (* X_INTERFACE_PARAMETER = "SENSITIVITY LEVEL_HIGH" *)
    output wire        irq               // = STATUS.DONE
);
  // SPEC: prot and byte strobes are ignored (the host writes full words).
  /* verilator lint_off UNUSEDSIGNAL */
  wire [2:0] unused_prot  = s_axi_awprot | s_axi_arprot;
  wire [3:0] unused_wstrb = s_axi_wstrb;
  /* verilator lint_on UNUSEDSIGNAL */

  wire         start_p;
  wire         start_no_clear;
  wire         busy;
  wire         done;
  wire [11:0]  num_tris;
  wire [10:0]  num_verts;
  wire [15:0]  clear_color;
  wire [8:0]   ambient;
  wire [511:0] mvp_flat;
  wire [143:0] nmat_flat;
  wire [47:0]  light_flat;
  wire         vmem_we;
  wire [11:0]  vmem_waddr;
  wire [31:0]  vmem_wdata;
  wire         imem_we;
  wire [10:0]  imem_waddr;
  wire [31:0]  imem_wdata;
  wire [16:0]  fb_raddr;
  wire [15:0]  fb_rdata;
  wire [31:0]  cycles;
  wire [31:0]  st_drawn;
  wire [31:0]  st_culled;
  wire [31:0]  st_rejected;
  wire [31:0]  st_tested;
  wire [31:0]  st_written;

  assign irq = done;

  zgpu_axil u_axil (
    .clk            (aclk),
    .rstn           (aresetn),
    .awaddr         (s_axi_awaddr),
    .awvalid        (s_axi_awvalid),
    .awready        (s_axi_awready),
    .wdata          (s_axi_wdata),
    .wvalid         (s_axi_wvalid),
    .wready         (s_axi_wready),
    .bresp          (s_axi_bresp),
    .bvalid         (s_axi_bvalid),
    .bready         (s_axi_bready),
    .araddr         (s_axi_araddr),
    .arvalid        (s_axi_arvalid),
    .arready        (s_axi_arready),
    .rdata          (s_axi_rdata),
    .rresp          (s_axi_rresp),
    .rvalid         (s_axi_rvalid),
    .rready         (s_axi_rready),
    .start_p        (start_p),
    .start_no_clear (start_no_clear),
    .busy           (busy),
    .done           (done),
    .num_tris       (num_tris),
    .num_verts      (num_verts),
    .clear_color    (clear_color),
    .ambient        (ambient),
    .mvp_flat       (mvp_flat),
    .nmat_flat      (nmat_flat),
    .light_flat     (light_flat),
    .vmem_we        (vmem_we),
    .vmem_waddr     (vmem_waddr),
    .vmem_wdata     (vmem_wdata),
    .imem_we        (imem_we),
    .imem_waddr     (imem_waddr),
    .imem_wdata     (imem_wdata),
    .fb_raddr       (fb_raddr),
    .fb_rdata       (fb_rdata),
    .cycles         (cycles),
    .st_drawn       (st_drawn),
    .st_culled      (st_culled),
    .st_rejected    (st_rejected),
    .st_tested      (st_tested),
    .st_written     (st_written)
  );

  zgpu_core u_core (
    .clk            (aclk),
    .rstn           (aresetn),
    .start_p        (start_p),
    .start_no_clear (start_no_clear),
    .busy           (busy),
    .done           (done),
    .num_tris       (num_tris),
    .num_verts      (num_verts),
    .clear_color    (clear_color),
    .ambient        (ambient),
    .mvp_flat       (mvp_flat),
    .nmat_flat      (nmat_flat),
    .light_flat     (light_flat),
    .vmem_we        (vmem_we),
    .vmem_waddr     (vmem_waddr),
    .vmem_wdata     (vmem_wdata),
    .imem_we        (imem_we),
    .imem_waddr     (imem_waddr),
    .imem_wdata     (imem_wdata),
    .fb_raddr       (fb_raddr),
    .fb_rdata       (fb_rdata),
    .cycles         (cycles),
    .st_drawn       (st_drawn),
    .st_culled      (st_culled),
    .st_rejected    (st_rejected),
    .st_tested      (st_tested),
    .st_written     (st_written)
  );
endmodule
`default_nettype wire
