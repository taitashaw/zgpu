// tb_zgpu.cpp: Verilator testbench and scene-file runner for zgpu_axi (SPEC section 6).
//
// The testbench acts only as an AXI4-Lite host: it writes words, writes CTRL,
// polls STATUS until DONE, then reads the five STAT registers, CYCLES and all
// 76,800 framebuffer words through the AXI read channel.
//
// Usage: Vzgpu_axi <scene_file> <out_prefix> [--trace <file.fst>] [--trace-fb] [--axi-stagger]
//   writes <out_prefix>_<n>.fb and <out_prefix>_<n>.json for the n-th RUN.
//   --trace needs the trace build (make TRACE=1). By default the trace pauses
//   during the framebuffer read-back; --trace-fb keeps it on.
//   --axi-stagger varies the host timing: AW before W, W before AW, late BREADY
//   and late RREADY, in rotation (SPEC: AW and W may come in either order).
#include <verilated.h>
#include "Vzgpu_axi.h"
#if VM_TRACE
#include <verilated_fst_c.h>
#endif

#include <cerrno>
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

namespace {

constexpr uint32_t A_CTRL = 0x00000;
constexpr uint32_t A_STATUS = 0x00004;
constexpr uint32_t A_CYCLES = 0x00014;
constexpr uint32_t A_DRAWN = 0x00018;
constexpr uint32_t A_CULLED = 0x0001C;
constexpr uint32_t A_REJECTED = 0x00020;
constexpr uint32_t A_TESTED = 0x00024;
constexpr uint32_t A_WRITTEN = 0x00028;
constexpr uint32_t A_ID = 0x0002C;
constexpr uint32_t A_FB = 0x80000;
constexpr int NPIX = 320 * 240;
constexpr uint64_t RUN_LIMIT = 2000000000ULL;  // cycles per RUN before giving up
constexpr uint64_t HALF_PS = 3333;             // half period in ps (about 150 MHz)

Vzgpu_axi* top = nullptr;
bool stagger = false;
unsigned stagger_n = 0;
uint64_t cyc = 0;
uint64_t sim_ps = 0;
#if VM_TRACE
VerilatedFstC* tfp = nullptr;
bool trace_on = false;
#endif

void dump() {
#if VM_TRACE
  if (tfp && trace_on) tfp->dump(sim_ps);
#endif
}

// Low phase: inputs set by the host settle, combinational outputs update.
void eval_low() {
  top->aclk = 0;
  top->eval();
  dump();
  sim_ps += HALF_PS;
}

// Rising edge.
void eval_high() {
  top->aclk = 1;
  top->eval();
  dump();
  sim_ps += HALF_PS;
  ++cyc;
}

void idle_cycles(int n) {
  for (int i = 0; i < n; ++i) {
    eval_low();
    eval_high();
  }
}

[[noreturn]] void fatal(const char* msg) {
  std::fprintf(stderr, "tb_zgpu: FATAL: %s (cycle %" PRIu64 ")\n", msg, cyc);
#if VM_TRACE
  if (tfp) tfp->close();
#endif
  std::exit(2);
}

void axi_write(uint32_t addr, uint32_t data) {
  // stagger mode m: 0 together, 1 AW first (W 2 cycles later), 2 W first (AW 3 later),
  // 3 together with BREADY raised 2 cycles after BVALID
  const unsigned m = stagger ? (stagger_n++ % 4) : 0;
  const int aw_delay = (m == 2) ? 3 : 0;
  const int w_delay = (m == 1) ? 2 : 0;
  int b_wait = (m == 3) ? 2 : 0;
  top->s_axi_awaddr = addr & 0xFFFFF;
  top->s_axi_awprot = 0;
  top->s_axi_awvalid = 0;
  top->s_axi_wdata = data;
  top->s_axi_wstrb = 0xF;
  top->s_axi_wvalid = 0;
  top->s_axi_bready = (b_wait == 0);
  bool b_done = false, aw_sent = false, w_sent = false;
  for (int guard = 0; !b_done; ++guard) {
    if (guard > 1000) fatal("AXI write timed out");
    if (!aw_sent && guard >= aw_delay) top->s_axi_awvalid = 1;
    if (!w_sent && guard >= w_delay) top->s_axi_wvalid = 1;
    if (top->s_axi_bvalid && !top->s_axi_bready && b_wait-- <= 0) top->s_axi_bready = 1;
    eval_low();
    const bool aw_hs = top->s_axi_awvalid && top->s_axi_awready;
    const bool w_hs = top->s_axi_wvalid && top->s_axi_wready;
    const bool b_hs = top->s_axi_bvalid && top->s_axi_bready;
    if (b_hs && top->s_axi_bresp != 0) fatal("BRESP not OKAY");
    eval_high();
    if (aw_hs) { top->s_axi_awvalid = 0; aw_sent = true; }
    if (w_hs) { top->s_axi_wvalid = 0; w_sent = true; }
    if (b_hs) b_done = true;
  }
  top->s_axi_bready = 0;
}

uint32_t axi_read(uint32_t addr) {
  // stagger: every other read raises RREADY 1 to 3 cycles after RVALID
  int r_wait = 0;
  if (stagger) {
    const unsigned k = stagger_n++;
    r_wait = static_cast<int>((k % 2) * (1 + (k / 2) % 3));
  }
  top->s_axi_araddr = addr & 0xFFFFF;
  top->s_axi_arprot = 0;
  top->s_axi_arvalid = 1;
  top->s_axi_rready = (r_wait == 0);
  uint32_t data = 0;
  bool r_done = false;
  for (int guard = 0; !r_done; ++guard) {
    if (guard > 1000) fatal("AXI read timed out");
    if (top->s_axi_rvalid && !top->s_axi_rready && r_wait-- <= 0) top->s_axi_rready = 1;
    eval_low();
    const bool ar_hs = top->s_axi_arvalid && top->s_axi_arready;
    const bool r_hs = top->s_axi_rvalid && top->s_axi_rready;
    if (r_hs) {
      if (top->s_axi_rresp != 0) fatal("RRESP not OKAY");
      data = top->s_axi_rdata;
    }
    eval_high();
    if (ar_hs) top->s_axi_arvalid = 0;
    if (r_hs) r_done = true;
  }
  top->s_axi_rready = 0;
  return data;
}

bool parse_hex(const std::string& tok, uint32_t& out) {
  if (tok.empty()) return false;
  errno = 0;
  char* end = nullptr;
  const unsigned long long v = std::strtoull(tok.c_str(), &end, 16);
  if (errno != 0 || end == tok.c_str() || *end != '\0' || v > 0xFFFFFFFFULL) return false;
  out = static_cast<uint32_t>(v);
  return true;
}

void write_outputs(const std::string& prefix, int n, const std::vector<uint32_t>& fb,
                   const uint32_t st[6]) {
  const std::string base = prefix + "_" + std::to_string(n);
  FILE* f = std::fopen((base + ".fb").c_str(), "w");
  if (!f) fatal("cannot open .fb output");
  for (int i = 0; i < NPIX; ++i) std::fprintf(f, "%04x\n", fb[i] & 0xFFFF);
  std::fclose(f);
  FILE* j = std::fopen((base + ".json").c_str(), "w");
  if (!j) fatal("cannot open .json output");
  std::fprintf(j,
               "{\"tris_drawn\": %u, \"tris_culled\": %u, \"tris_rejected\": %u, "
               "\"pix_tested\": %u, \"pix_written\": %u, \"cycles\": %u}\n",
               st[0], st[1], st[2], st[3], st[4], st[5]);
  std::fclose(j);
}

}  // namespace

int main(int argc, char** argv) {
  Verilated::commandArgs(argc, argv);
  std::string scene_path, prefix, trace_path;
  bool trace_fb = false;
  std::vector<std::string> pos;
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    if (a == "--trace" && i + 1 < argc) {
      trace_path = argv[++i];
    } else if (a == "--trace-fb") {
      trace_fb = true;
    } else if (a == "--axi-stagger") {
      stagger = true;
    } else if (!a.empty() && a[0] == '+') {
      // Verilator runtime option, already handled by commandArgs
    } else {
      pos.push_back(a);
    }
  }
  if (pos.size() != 2) {
    std::fprintf(stderr, "usage: %s <scene_file> <out_prefix> [--trace f.fst] [--trace-fb]\n",
                 argv[0]);
    return 1;
  }
  scene_path = pos[0];
  prefix = pos[1];

  top = new Vzgpu_axi;
#if VM_TRACE
  if (!trace_path.empty()) {
    Verilated::traceEverOn(true);
    tfp = new VerilatedFstC;
    top->trace(tfp, 99);
    tfp->open(trace_path.c_str());
    trace_on = true;
  }
#else
  if (!trace_path.empty()) {
    std::fprintf(stderr, "tb_zgpu: built without trace support; use the trace build\n");
    return 1;
  }
#endif
  (void)trace_fb;

  // reset (synchronous, active low)
  top->aresetn = 0;
  top->s_axi_awvalid = 0;
  top->s_axi_wvalid = 0;
  top->s_axi_bready = 0;
  top->s_axi_arvalid = 0;
  top->s_axi_rready = 0;
  idle_cycles(16);
  top->aresetn = 1;
  idle_cycles(4);

  const uint32_t id = axi_read(A_ID);
  std::printf("ID 0x%08x\n", id);
  if (id != 0x5A475055u) fatal("wrong ID register, expected 0x5A475055");

  std::ifstream in(scene_path);
  if (!in) {
    std::fprintf(stderr, "tb_zgpu: cannot open scene %s\n", scene_path.c_str());
    return 1;
  }
  std::string line;
  int lineno = 0;
  int run_no = 0;
  std::vector<uint32_t> fb(NPIX);
  while (std::getline(in, line)) {
    ++lineno;
    const size_t hash = line.find('#');
    if (hash != std::string::npos) line.resize(hash);
    std::istringstream ss(line);
    std::vector<std::string> tok;
    std::string t;
    while (ss >> t) tok.push_back(t);
    if (tok.empty()) continue;
    if (tok[0] == "W" && tok.size() == 3) {
      uint32_t off = 0, data = 0;
      if (!parse_hex(tok[1], off) || !parse_hex(tok[2], data)) {
        std::fprintf(stderr, "tb_zgpu: %s:%d: bad W line\n", scene_path.c_str(), lineno);
        return 1;
      }
      axi_write(off, data);
    } else if (tok[0] == "RUN" && tok.size() == 2) {
      uint32_t ctrl = 0;
      if (!parse_hex(tok[1], ctrl) || (ctrl & 1u) == 0) {
        std::fprintf(stderr, "tb_zgpu: %s:%d: bad RUN line (bit0 must be 1)\n",
                     scene_path.c_str(), lineno);
        return 1;
      }
      const uint64_t c0 = cyc;
      axi_write(A_CTRL, ctrl);
      uint32_t status = 0;
      do {
        status = axi_read(A_STATUS);
        if (cyc - c0 > RUN_LIMIT) fatal("RUN did not finish");
      } while ((status & 2u) == 0);
      if (status & 1u) fatal("STATUS has DONE and BUSY together");
      uint32_t st[6];
      st[0] = axi_read(A_DRAWN);
      st[1] = axi_read(A_CULLED);
      st[2] = axi_read(A_REJECTED);
      st[3] = axi_read(A_TESTED);
      st[4] = axi_read(A_WRITTEN);
      st[5] = axi_read(A_CYCLES);
#if VM_TRACE
      const bool was_on = trace_on;
      if (!trace_fb) trace_on = false;
#endif
      for (int i = 0; i < NPIX; ++i) fb[i] = axi_read(A_FB + 4u * static_cast<uint32_t>(i));
#if VM_TRACE
      trace_on = was_on;
#endif
      for (int i = 0; i < NPIX; ++i)
        if (fb[i] >> 16) fatal("framebuffer word has non-zero [31:16]");
      write_outputs(prefix, run_no, fb, st);
      std::printf("RUN %d ctrl=0x%x drawn=%u culled=%u rejected=%u tested=%u written=%u cycles=%u\n",
                  run_no, ctrl, st[0], st[1], st[2], st[3], st[4], st[5]);
      ++run_no;
    } else {
      std::fprintf(stderr, "tb_zgpu: %s:%d: unknown command '%s'\n", scene_path.c_str(), lineno,
                   tok[0].c_str());
      return 1;
    }
  }
  idle_cycles(4);
  top->final();
#if VM_TRACE
  if (tfp) {
    tfp->close();
    delete tfp;
  }
#endif
  delete top;
  std::printf("done %d run(s), %" PRIu64 " cycles simulated\n", run_no, cyc);
  return 0;
}
