# zgpu: a small 3D GPU for the AMD ZCU104 (specification v1.0, 3 Nov 2026)

zgpu takes a list of 3D vertices and triangles plus one 4x4 matrix, and draws a lit, depth-tested
320 x 240 picture. It runs a fixed-function pipeline: vertex transform and lighting, perspective
divide, viewport, back-face culling, edge-function rasterisation, depth test, Gouraud shading.
The host (the ZCU104's Arm cores, or a testbench) writes the scene over AXI4-Lite, starts the GPU
and reads the framebuffer back over the same port.

The hardware (`rtl/`) and the Python model (`model/`) both follow this page and share no code.
**Every arithmetic step below is exact integer arithmetic**, so the two must agree on every pixel
and every counter.

## 0. Conventions

- All values are integers. "Q a.b" names a signed fixed-point reading: the integer v means v / 2^b.
- `>>` on a signed value is an arithmetic right shift (rounds toward minus infinity, as Python `>>`).
- `floor(a / b)` with a > 0 and b > 0 is plain unsigned integer division.
- `clamp(v, lo, hi)` = min(max(v, lo), hi).
- Intermediate results keep full precision unless a step says otherwise. Any width the RTL picks
  must give the same result as unbounded integers for every input the rules below allow.
- Screen: W = 320, H = 240. Pixel (px, py), px in [0, 319], py in [0, 239], row-major index
  py * 320 + px. Origin top left, y grows downward.

## 1. Memory map (AXI4-Lite, byte addresses, 32-bit words, 1 MB window)

| Offset | Name | Access | Meaning |
|---|---|---|---|
| 0x00000 | CTRL | W | bit0 START (write 1 to start; self-clearing). bit1 NO_CLEAR (1: skip the clear pass). |
| 0x00004 | STATUS | R | bit0 BUSY. bit1 DONE (set when a run ends; cleared by the next START). |
| 0x00008 | NUM_TRIS | RW | Number of triangles, 0 to 2048. |
| 0x0000C | CLEAR_COLOR | RW | [15:0] RGB565 clear colour. |
| 0x00010 | AMBIENT | RW | [8:0] ambient level, 0 to 256. Values above 256 act as 256. |
| 0x00014 | CYCLES | R | Clock cycles of the last run (implementation defined; not checked by the model). |
| 0x00018 | STAT_TRIS_DRAWN | R | Triangles that passed the area test in the last run. |
| 0x0001C | STAT_TRIS_CULLED | R | Triangles dropped by the area test (A <= 0). |
| 0x00020 | STAT_TRIS_REJECTED | R | Triangles dropped because a vertex was invalid. |
| 0x00024 | STAT_PIX_TESTED | R | Pixels visited (bounding-box pixels of drawn triangles). |
| 0x00028 | STAT_PIX_WRITTEN | R | Pixels that passed the depth test and were written. |
| 0x0002C | ID | R | Constant 0x5A475055 ("ZGPU"). |
| 0x00030 | NUM_VERTS | RW | Number of vertices, 0 to 1024. |
| 0x00040 + 4k | MVP[k], k = 0..15 | RW | Model-view-projection matrix, row-major: MVP[4r + c] = M[r][c]. Q16.16, signed 32-bit. |
| 0x00080 + 4k | NMAT[k], k = 0..8 | RW | Normal matrix, row-major: NMAT[3r + c] = N[r][c]. [15:0] signed, Q2.14. |
| 0x000A4 + 4k | LIGHT[k], k = 0..2 | RW | Light direction L (unit vector toward the light, view space). [15:0] signed, Q2.14. |
| 0x04000 to 0x07FFF | VERTEX memory | W | 1024 vertices x 4 words. Word address (offset - 0x4000) / 4. |
| 0x08000 to 0x09FFF | INDEX memory | W | 2048 triangle words. |
| 0x80000 to 0xFFFFF | FRAMEBUFFER | R | Pixel i at offset 0x80000 + 4i, i = py * 320 + px (i < 76,800). Data [15:0] = RGB565, [31:16] = 0. |

- Registers marked RW keep the written value. The model and tests never read RW registers back.
- The RTL may store only the bits the spec uses; for NMAT and LIGHT the value used is the
  sign-extended [15:0]; for NUM_TRIS [11:0], NUM_VERTS [10:0], AMBIENT [8:0], CLEAR_COLOR [15:0].
- Reads of unmapped offsets return 0. Writes to unmapped or read-only offsets are ignored.
  Every response is OKAY. Byte strobes are ignored (the host writes full words).
- The host writes registers and memories only while BUSY = 0. Framebuffer reads are valid only
  while BUSY = 0.

### Vertex record (4 words, vertex v at word 4v)

| Word | Bits | Field |
|---|---|---|
| 0 | [15:0] / [31:16] | x / y, Q4.12 signed |
| 1 | [15:0] / [31:16] | z, Q4.12 signed / nx, Q2.14 signed |
| 2 | [15:0] / [31:16] | ny / nz, Q2.14 signed |
| 3 | [23:16] [15:8] [7:0] | base colour r, g, b (unsigned 8-bit). [31:24] unused. |

### Triangle word (triangle t at index word t)

[9:0] i0, [19:10] i1, [29:20] i2 (vertex numbers). [31:30] unused. Indices are taken as written;
the host keeps them below NUM_VERTS.

## 2. One run

Writing CTRL with bit0 = 1 while BUSY = 0 starts a run:

1. STATUS.DONE := 0, STATUS.BUSY := 1. All five STAT counters := 0.
2. **Clear pass** (only if NO_CLEAR = 0): every colour pixel := CLEAR_COLOR, every depth := 0xFFFF.
3. **Vertex pass**: compute the post-transform record of vertices 0 .. NUM_VERTS-1 (section 3).
4. **Triangle pass**: for t = 0 .. NUM_TRIS-1 in order, process triangle t (section 4). Results
   must equal fully sequential processing: every write of triangle t is visible to the depth
   tests of triangle t+1.
5. STATUS.BUSY := 0, STATUS.DONE := 1. CYCLES holds the run length.

Writing CTRL while BUSY = 1 is ignored.

## 3. Vertex function

Inputs: px, py, pz (sign-extended 16-bit), nx, ny, nz (sign-extended 16-bit), r, g, b; registers
M, N, L, AMBIENT. Let AMB = min(AMBIENT, 256).

### 3.1 Position

    p = [px, py, pz, 4096]
    for r in 0..3:  clip[r] = (M[r][0]*p[0] + M[r][1]*p[1] + M[r][2]*p[2] + M[r][3]*p[3]) >> 12
    cx, cy, cz, cw = clip[0], clip[1], clip[2], clip[3]          # Q16.16

Validity checks, in this order; the first that fails makes the vertex INVALID:

    (a) every one of cx, cy, cz, cw is in [-2^31, 2^31 - 1]
    (b) cw >= 4096                                   # w at least 1/16 (near limit)

Then:

    inv_w = floor(2^40 / cw)                         # cw in [4096, 2^31 - 1], so inv_w <= 2^28
    nx_ = (cx * inv_w) >> 24                         # NDC, Q16.16
    ny_ = (cy * inv_w) >> 24
    nz_ = (cz * inv_w) >> 24

    (c) nx_ and ny_ are each in [-2^20, 2^20 - 1]
    (d) nz_ is in [-65536, 65536]

    sx = ((nx_ + 65536) * 2560) >> 16                # screen x, 1/16-pixel units
    sy = ((65536 - ny_) * 1920) >> 16                # screen y, 1/16-pixel units, y down
    z16 = min((nz_ + 65536) >> 1, 65535)             # depth, 0 = near, 65535 = far

    (e) sx and sy are each in [-16384, 16383]         # guard band, +-1024 pixels

### 3.2 Lighting (computed for every vertex, valid or not; only valid ones are used)

    n'[r] = (N[r][0]*nx + N[r][1]*ny + N[r][2]*nz) >> 14      for r in 0..2
    dot   = (n'[0]*L[0] + n'[1]*L[1] + n'[2]*L[2]) >> 14
    I     = clamp(dot, 0, 16384)
    k     = AMB*16384 + (256 - AMB)*I                            # 0 .. 2^22
    lit_c = min(255, (c * k) >> 22)        for c in (r, g, b)  -> lr, lg, lb

Post-transform record: valid flag, sx, sy, z16, lr, lg, lb.

## 4. Triangle function

Fetch the triangle word, then records V0, V1, V2 of vertices i0, i1, i2.

1. If any of V0, V1, V2 is INVALID: STAT_TRIS_REJECTED += 1, stop.
2. Edge function of points a, b evaluated at point p (all in 1/16-pixel units):

       E(a, b, p) = (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x)

   Area: A = E(V0, V1, V2). If A <= 0: STAT_TRIS_CULLED += 1, stop. (A > 0 is front facing:
   the triangle appears clockwise to the viewer, in NDC with y up and on the displayed image.
   Example: NDC (0,0), (0.5,0), (0,0.5) is counter-clockwise and gives A = -1228800, so it is culled.)
3. STAT_TRIS_DRAWN += 1.
4. Normaliser: let len(A) be the bit length of A (A > 0; len(1) = 1).

       sh      = max(0, len(A) - 18)
       A'      = A >> sh                              # A' < 2^18
       inv_a   = floor(2^34 / A')

5. Bounding box (pixel units, arithmetic shifts):

       x0 = max(0,   min(V0.sx, V1.sx, V2.sx) >> 4)
       x1 = min(319, max(V0.sx, V1.sx, V2.sx) >> 4)
       y0 = max(0,   min(V0.sy, V1.sy, V2.sy) >> 4)
       y1 = min(239, max(V0.sy, V1.sy, V2.sy) >> 4)

   If x0 > x1 or y0 > y1 the box is empty. Otherwise STAT_PIX_TESTED += (x1-x0+1)*(y1-y0+1).
6. For every pixel (px, py) in the box, in any order, with centre P = (16*px + 8, 16*py + 8):

       w0 = E(V1, V2, P);  w1 = E(V2, V0, P);  w2 = E(V0, V1, P)
       inside if w0 >= 0 and w1 >= 0 and w2 >= 0           (w0 + w1 + w2 == A always)

   For an inside pixel:

       b_i = ((w_i >> sh) * inv_a) >> 18        for i = 0, 1, 2     # each in 0 .. 65536
       z   = clamp((b0*V0.z16 + b1*V1.z16 + b2*V2.z16) >> 16, 0, 65535)
       c   = clamp((b0*V0.lc  + b1*V1.lc  + b2*V2.lc ) >> 16, 0, 255)   for lc in lr, lg, lb
       if z < depth[px, py]:                                        # strictly less
           depth[px, py] := z
           colour[px, py] := (r >> 3) << 11 | (g >> 2) << 5 | (b >> 3)   # RGB565
           STAT_PIX_WRITTEN += 1

## 5. Hardware interface

Top module for the Vivado block design: **`zgpu_axi`** in a plain Verilog-2001 file `rtl/zgpu_axi.v`
(Vivado module references cannot use a SystemVerilog file as the top). Inner modules may be
SystemVerilog. Ports:

    input  wire        aclk,
    input  wire        aresetn,          // active-low, synchronous to aclk
    input  wire [19:0] s_axi_awaddr,  input wire [2:0] s_axi_awprot, input wire s_axi_awvalid, output wire s_axi_awready,
    input  wire [31:0] s_axi_wdata,   input wire [3:0] s_axi_wstrb,  input wire s_axi_wvalid,  output wire s_axi_wready,
    output wire [1:0]  s_axi_bresp,   output wire s_axi_bvalid,      input wire s_axi_bready,
    input  wire [19:0] s_axi_araddr,  input wire [2:0] s_axi_arprot, input wire s_axi_arvalid, output wire s_axi_arready,
    output wire [31:0] s_axi_rdata,   output wire [1:0] s_axi_rresp, output wire s_axi_rvalid, input wire s_axi_rready,
    output wire        irq               // = STATUS.DONE

AXI4-Lite rules: AW and W may arrive in either order or together; one write and one read in flight
at most; hold BVALID/RVALID until accepted. Target clock: 150 MHz on xczu7ev-ffvc1156-2-e.

## 6. Scene files (shared by the RTL testbench and the model)

Plain text, one command per line, `#` starts a comment:

    W <offset_hex> <data_hex>     AXI write of one 32-bit word
    RUN <ctrl_hex>                write CTRL = ctrl (bit0 must be 1), then wait for STATUS.DONE

A scene must write every register and memory word that it uses before the first RUN, and the first
RUN must clear (ctrl 1). The RTL resets its registers to 0, but the model stops with an error if a
scene relies on that.

After each RUN, a runner writes two outputs, numbered from 0 per scene file:

- `<prefix>_<n>.fb`: 76,800 lines, one per pixel in index order, 4 lowercase hex digits (RGB565).
- `<prefix>_<n>.json`: {"tris_drawn": .., "tris_culled": .., "tris_rejected": .., "pix_tested": ..,
  "pix_written": .., "cycles": ..} (the model writes "cycles": null).

The RTL runner reads the framebuffer and the counters through the AXI port, like the host would.
