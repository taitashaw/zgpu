#!/usr/bin/env python3
"""Generate the zgpu test scenes (SPEC.md v1.0, section 6 format).

Writes into scenes/out/:
  t_*.scene        directed tests, one or more RUNs each
  f_000..f_029     seeded random fuzz scenes
  demo_f000..f071  the demo animation (72 frames, 5 degrees per frame)
and writes scenes/README.md (the scene list and the branch each one covers).

Usage: python3 scenes/gen_scenes.py [--only t|f|demo] [--outdir DIR]

Scene file conventions (chosen to be easy for any parser):
  - "W <offset> <data>": offset 5 lowercase hex digits, data 8 lowercase hex
    digits, no 0x prefix. "RUN <ctrl>": ctrl as 1 lowercase hex digit.
  - Comments are whole lines starting with "#". There are no blank lines and
    no trailing comments. LF line endings, final newline.
  - Lines "# EXPECT <run> key=value ..." , "# EXPECT_PIX <run> <px> <py> <hex>"
    and "# EXPECT_FB_EQUAL <runA> <runB>" are expectations derived from SPEC.md that
    model/selfcheck.py checks. They are comments, so a testbench ignores them.
  - Every scene file stands alone: every register used is written and the
    first RUN of each file clears (ctrl 1), because SPEC.md does not define
    reset values.

The expected counters in the EXPECT lines come from the reasoning written
next to each test below, not from running the model.
"""

import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "model"))

MASK32 = 0xFFFFFFFF
I32_MIN, I32_MAX = -(1 << 31), (1 << 31) - 1

# Colours (8-bit) and their RGB565 values.
RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)
GREY127 = (127, 127, 127)
C565 = {RED: 0xF800, GREEN: 0x07E0, BLUE: 0x001F, WHITE: 0xFFFF}

IDENT_MVP = [65536, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 65536]
IDENT_N = [16384, 0, 0, 0, 16384, 0, 0, 0, 16384]
L_Z = [0, 0, 16384]
N_Z = (0, 0, 16384)


def rgb565(c):
    r, g, b = c
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)


# ---------------------------------------------------------------------------
# Generator-side forward transform (SPEC 3.1, used only to place vertices).
# ---------------------------------------------------------------------------

def raw_screen(mvp, px, py, pz):
    """(clip, ndc, sx, sy, z16, reason). reason None means the vertex is valid."""
    p = (px, py, pz, 4096)
    clip = [(mvp[4 * r] * p[0] + mvp[4 * r + 1] * p[1] + mvp[4 * r + 2] * p[2]
             + mvp[4 * r + 3] * p[3]) >> 12 for r in range(4)]
    cx, cy, cz, cw = clip
    if cw <= 0:
        return clip, None, None, None, None, "b"
    inv_w = (1 << 40) // cw
    nx_, ny_, nz_ = (cx * inv_w) >> 24, (cy * inv_w) >> 24, (cz * inv_w) >> 24
    sx = ((nx_ + 65536) * 2560) >> 16
    sy = ((65536 - ny_) * 1920) >> 16
    z16 = min((nz_ + 65536) >> 1, 65535)
    reason = None
    if not all(I32_MIN <= c <= I32_MAX for c in clip):
        reason = "a"
    elif cw < 4096:
        reason = "b"
    elif not (-(1 << 20) <= nx_ < (1 << 20) and -(1 << 20) <= ny_ < (1 << 20)):
        reason = "c"
    elif not (-65536 <= nz_ <= 65536):
        reason = "d"
    elif not (-16384 <= sx <= 16383 and -16384 <= sy <= 16383):
        reason = "e"
    return clip, (nx_, ny_, nz_), sx, sy, z16, reason


def _solve1(f, target, lo=-32768, hi=32767):
    """Smallest v in [lo, hi] with f(v) on the target side; f monotonic."""
    inc = f(hi) >= f(lo)
    a, b = lo, hi
    while a < b:
        m = (a + b) // 2
        ok = f(m) >= target if inc else f(m) <= target
        if ok:
            b = m
        else:
            a = m + 1
    return a


def place(mvp, sx=None, sy=None, z16=None, base=(0, 0, 0), xvar=0, yvar=1, zvar=2, exact=True):
    """Find a Q4.12 position whose screen record hits the targets exactly."""
    pos = list(base)
    for _ in range(3):
        # raw_screen tuple: index 2 = sx, 3 = sy, 4 = z16
        for var, target, idx in ((xvar, sx, 2), (yvar, sy, 3), (zvar, z16, 4)):
            if target is None:
                continue
            pos[var] = _solve1(lambda v: _component(mvp, pos, var, v, idx), target)
    rec = raw_screen(mvp, *pos)
    if exact:
        got = (rec[2], rec[3], rec[4])
        want = (sx, sy, z16)
        for g_, w_ in zip(got, want):
            if w_ is not None and g_ != w_:
                raise AssertionError("place: wanted %s got %s at %s" % (want, got, pos))
    return tuple(pos)


def _component(mvp, pos, var, v, idx):
    q = list(pos)
    q[var] = v
    r = raw_screen(mvp, *q)
    val = r[idx]
    if val is None:
        return -10 ** 12
    return val


def pix(px, py):
    """Pixel corner in 1/16-pixel units."""
    return 16 * px, 16 * py


def ctr(px, py):
    """Pixel centre in 1/16-pixel units."""
    return 16 * px + 8, 16 * py + 8


def area(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


# ---------------------------------------------------------------------------
# Scene builder.
# ---------------------------------------------------------------------------

class Scene:
    def __init__(self, name, covers, detail=""):
        self.name = name
        self.covers = covers
        self.detail = detail
        self.lines = ["# zgpu scene %s" % name, "# covers: %s" % covers]
        for ln in detail.strip().splitlines():
            self.lines.append("# " + ln.strip())
        self.nruns = 0
        self.expects = []

    def c(self, text):
        for ln in text.strip().splitlines():
            self.lines.append("# " + ln.strip())

    def w(self, off, data):
        assert 0 <= off < 0x100000 and off % 4 == 0
        self.lines.append("W %05x %08x" % (off, data & MASK32))

    # registers
    def num_tris(self, n):
        assert 0 <= n <= 2048
        self.w(0x08, n)

    def num_verts(self, n):
        assert 0 <= n <= 1024
        self.w(0x30, n)

    def clear(self, c):
        self.w(0x0C, c)

    def ambient(self, a):
        assert 0 <= a <= 511
        self.w(0x10, a)

    def mvp(self, m):
        assert len(m) == 16
        for k, v in enumerate(m):
            assert I32_MIN <= v <= I32_MAX, v
            self.w(0x40 + 4 * k, v)

    def nmat(self, n, upper=0):
        assert len(n) == 9
        for k, v in enumerate(n):
            assert -32768 <= v <= 32767
            self.w(0x80 + 4 * k, (v & 0xFFFF) | (upper << 16))

    def light(self, l, upper=0):
        assert len(l) == 3
        for k, v in enumerate(l):
            assert -32768 <= v <= 32767
            self.w(0xA4 + 4 * k, (v & 0xFFFF) | (upper << 16))

    def setup(self, ntris, nverts, clear=0x0000, ambient=256, mvp=IDENT_MVP, nmat=IDENT_N,
              light=L_Z):
        self.num_tris(ntris)
        self.num_verts(nverts)
        self.clear(clear)
        self.ambient(ambient)
        self.mvp(mvp)
        self.nmat(nmat)
        self.light(light)

    def vert(self, v, pos, nrm=N_Z, col=WHITE, top=0):
        assert 0 <= v < 1024
        x, y, z = pos
        nx, ny, nz = nrm
        for q in (x, y, z, nx, ny, nz):
            assert -32768 <= q <= 32767, (v, pos, nrm)
        for q in col:
            assert 0 <= q <= 255
        base = 0x4000 + 16 * v
        self.w(base + 0, (x & 0xFFFF) | ((y & 0xFFFF) << 16))
        self.w(base + 4, (z & 0xFFFF) | ((nx & 0xFFFF) << 16))
        self.w(base + 8, (ny & 0xFFFF) | ((nz & 0xFFFF) << 16))
        self.w(base + 12, ((top & 0xFF) << 24) | (col[0] << 16) | (col[1] << 8) | col[2])

    def vert_raw(self, v, words):
        base = 0x4000 + 16 * v
        for k, wd in enumerate(words):
            self.w(base + 4 * k, wd)

    def tri(self, t, i0, i1, i2, top=0):
        assert 0 <= t < 2048 and all(0 <= i < 1024 for i in (i0, i1, i2))
        self.w(0x8000 + 4 * t, i0 | (i1 << 10) | (i2 << 20) | ((top & 3) << 30))

    # runs and expectations
    def run(self, ctrl=1, **exp):
        assert ctrl & 1
        if self.nruns == 0:
            assert not ctrl & 2, "first RUN of a file must clear"
        self.lines.append("RUN %x" % ctrl)
        n = self.nruns
        self.nruns += 1
        if exp:
            self.lines.append("# EXPECT %d %s" % (n, " ".join("%s=%d" % kv for kv in sorted(exp.items()))))
        return n

    def expect_pix(self, run, px, py, val):
        self.lines.append("# EXPECT_PIX %d %d %d %04x" % (run, px, py, val))

    def expect_fb_equal(self, a, b):
        self.lines.append("# EXPECT_FB_EQUAL %d %d" % (a, b))

    def text(self):
        return "\n".join(self.lines) + "\n"

    def save(self, outdir):
        with open(os.path.join(outdir, self.name + ".scene"), "w") as f:
            f.write(self.text())


def right_tri(s, mvp, v, t, a, b, L, z16=32768, col=WHITE, nrm=N_Z):
    """Right triangle with V0 at pixel corner (a, b), legs L pixels along +x and +y.
    A = (16L)^2 > 0. Inside pixels: u = px - a >= 0, v = py - b >= 0, u + v <= L - 1.
    Returns the next free vertex number."""
    corners = [pix(a, b), pix(a + L, b), pix(a, b + L)]
    for k, (sx, sy) in enumerate(corners):
        s.vert(v + k, place(mvp, sx, sy, z16), nrm, col)
    s.tri(t, v, v + 1, v + 2)
    return v + 3


def tri_at(s, mvp, v, t, pts, z16=32768, cols=(WHITE, WHITE, WHITE), nrm=N_Z, exact=True,
           check_front=True):
    """Triangle with given screen points (1/16 units). Returns next vertex number."""
    if check_front:
        assert area(*pts) > 0, ("not front facing", pts)
    for k, (sx, sy) in enumerate(pts):
        s.vert(v + k, place(mvp, sx, sy, z16, exact=exact), nrm, cols[k])
    s.tri(t, v, v + 1, v + 2)
    return v + 3


# ---------------------------------------------------------------------------
# Directed tests.
# ---------------------------------------------------------------------------

def t_worked_small():
    s = Scene("t_worked_small", "worked raster case (sh = 0, 10 inside pixels, barycentric colour and depth)",
              """V0 = (0,0), V1 = (64,0), V2 = (0,64) in 1/16-pixel units; z16 32768, 49152, 16384.
              A = 4096, sh = 0, inv_a = 2^22, b_i = 16 * w_i. Box 5x5 = 25. Inside: px + py <= 3 -> 10.
              Pixel (0,0): w = (3072, 512, 512), b = (49152, 8192, 8192), rgb (191,31,31) -> b8e3.
              Pixel (3,0): w = (0, 3584, 512) -> rgb (0,223,31) -> 06e3. Pixel (1,1): rgb (63,95,95) -> 3aeb.""")
    s.setup(1, 3, clear=0x0841)
    s.vert(0, place(IDENT_MVP, 0, 0, 32768), N_Z, RED)
    s.vert(1, place(IDENT_MVP, 64, 0, 49152), N_Z, GREEN)
    s.vert(2, place(IDENT_MVP, 0, 64, 16384), N_Z, BLUE)
    s.tri(0, 0, 1, 2)
    r = s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=0, pix_tested=25, pix_written=10)
    s.expect_pix(r, 0, 0, 0xB8E3)
    s.expect_pix(r, 3, 0, 0x06E3)
    s.expect_pix(r, 1, 1, 0x3AEB)
    s.expect_pix(r, 4, 0, 0x0841)
    s.expect_pix(r, 0, 4, 0x0841)
    return s


def t_worked_sh():
    s = Scene("t_worked_sh", "worked raster case with sh > 0 (A = 10^6, sh = 2, inv_a = 68719)",
              """V0 = (0,0), V1 = (1000,0), V2 = (0,1000). A = 1000000, len 20, sh = 2, A' = 250000.
              Pixel (0,0): w = (984000, 8000, 8000), b = (64486, 524, 524), r = 250, g = b = 2 -> f800.
              Box x 0..62, y 0..62 -> 3969. Inside: px + py <= 61 -> 1953.""")
    s.setup(1, 3, clear=0x0000)
    s.vert(0, place(IDENT_MVP, 0, 0, 32768), N_Z, RED)
    s.vert(1, place(IDENT_MVP, 1000, 0, 32768), N_Z, GREEN)
    s.vert(2, place(IDENT_MVP, 0, 1000, 32768), N_Z, BLUE)
    s.tri(0, 0, 1, 2)
    r = s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=0, pix_tested=3969, pix_written=1953)
    s.expect_pix(r, 0, 0, 0xF800)
    s.expect_pix(r, 62, 0, 0x0000)
    return s


BIG_TRI = [pix(40, 40), pix(280, 60), pix(100, 200)]


def t_tri_front():
    s = Scene("t_tri_front", "single front-facing triangle (A > 0), Gouraud colours",
              "Pixel corners (40,40), (280,60), (100,200). Box 241 x 161 = 38801.")
    s.setup(1, 3, clear=0x1082)
    tri_at(s, IDENT_MVP, 0, 0, BIG_TRI, 32768, (RED, GREEN, BLUE))
    r = s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=0, pix_tested=38801)
    s.expect_pix(r, 0, 0, 0x1082)
    s.expect_pix(r, 319, 239, 0x1082)
    return s


def t_tri_back():
    s = Scene("t_tri_back", "the same triangle back-facing (A < 0): culled",
              "Indices (0, 2, 1) of the t_tri_front vertices.")
    s.setup(1, 3, clear=0x1082)
    for k, (sx, sy) in enumerate(BIG_TRI):
        s.vert(k, place(IDENT_MVP, sx, sy, 32768), N_Z, (RED, GREEN, BLUE)[k])
    s.tri(0, 0, 2, 1)
    r = s.run(1, tris_drawn=0, tris_culled=1, tris_rejected=0, pix_tested=0, pix_written=0)
    s.expect_pix(r, 150, 100, 0x1082)
    return s


def t_tri_zero_area():
    s = Scene("t_tri_zero_area", "zero-area triangles (A = 0): culled",
              """T0: three distinct collinear vertices. T1: index repeated (0,0,1). T2: (0,0,0).""")
    s.setup(3, 3, clear=0x0000)
    for k, (sx, sy) in enumerate([pix(40, 40), pix(120, 80), pix(200, 120)]):
        s.vert(k, place(IDENT_MVP, sx, sy, 32768), N_Z, WHITE)
    assert area(pix(40, 40), pix(120, 80), pix(200, 120)) == 0
    s.tri(0, 0, 1, 2)
    s.tri(1, 0, 0, 1)
    s.tri(2, 0, 0, 0)
    s.run(1, tris_drawn=0, tris_culled=3, tris_rejected=0, pix_tested=0, pix_written=0)
    return s


def t_rej_w():
    # cw = pz + 4096 ; cx = px, cy = py ; cz = 0. At cw = 4096, nx_ = 16 * px (same as identity).
    m = [4096, 0, 0, 0, 0, 4096, 0, 0, 0, 0, 0, 0, 0, 0, 4096, 4096]
    s = Scene("t_rej_w", "check (b): w below 4096 rejected; w = 4096 and 4097 accepted",
              """MVP gives cw = pz + 4096. T0 control (cw 4096) drawn. T1 cw = 4095, T2 cw = 0,
              T3 cw = -4096: rejected. T4 has one vertex at cw = 4097: drawn.""")
    s.setup(5, 15, clear=0x0000, mvp=m)
    v = right_tri(s, m, 0, 0, 20, 20, 60, z16=None, col=GREEN)   # T0, pz = 0 -> cw = 4096
    # T1..T3: two normal vertices plus one with a bad w, laid out front-facing.
    for t, (pzbad, x) in enumerate([(-1, 110), (-4096, 190), (-8192, 250)], start=1):
        s.vert(v, place(m, *pix(x, 20)), N_Z, RED)
        s.vert(v + 1, place(m, *pix(x + 50, 20)), N_Z, RED)
        px_, py_, _ = place(m, *pix(x, 80))
        s.vert(v + 2, (px_, py_, pzbad), N_Z, RED)
        assert raw_screen(m, px_, py_, pzbad)[5] in ("b",)
        s.tri(t, v, v + 1, v + 2)
        v += 3
    # T4: one vertex at cw = 4097 (valid).
    s.vert(v, place(m, *pix(20, 140)), N_Z, BLUE)
    s.vert(v + 1, place(m, *pix(80, 140)), N_Z, BLUE)
    px_, py_, _ = place(m, *pix(20, 200))
    s.vert(v + 2, (px_, py_, 1), N_Z, BLUE)
    assert raw_screen(m, px_, py_, 1)[0][3] == 4097 and raw_screen(m, px_, py_, 1)[5] is None
    s.tri(4, v, v + 1, v + 2)
    s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=3)
    return s


def t_rej_guard():
    # nx_ = 16 px, ny_ = 32 py (M11 = 2.0), so both guard-band edges are reachable.
    m = [65536, 0, 0, 0, 0, 131072, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 65536]
    s = Scene("t_rej_guard", "check (e): guard band edges sx, sy = -16384 and 16383 accepted; one step outside rejected",
              """px -30310 -> sx -16384 (valid), px -30311 -> sx -16385 (invalid);
              px 22118 -> sx 16383, px 22119 -> 16384; py 19524 -> sy -16384, py 19525 -> -16385;
              py -15428 -> sy 16383, py -15429 -> 16384. Each extreme vertex is in its own triangle.""")
    ext = [((-30310, None), True), ((-30311, None), False), ((22118, None), True), ((22119, None), False),
           ((None, 19524), True), ((None, 19525), False), ((None, -15428), True), ((None, -15429), False)]
    s.setup(8, 24, clear=0x0000, ambient=256, mvp=m)
    v = 0
    for t, ((epx, epy), ok) in enumerate(ext):
        if epx is not None:
            _, epy_, _ = place(m, None, 1920)
            epos = (epx, epy_, 0)
            if epx < 0:      # far left apex: (E, top-right, bottom-right)
                others = [pix(200, 60), pix(200, 180)]
            else:            # far right apex: (E, bottom-left, top-left)
                others = [pix(120, 180), pix(120, 60)]
        else:
            epx_, _, _ = place(m, 2560, None)
            epos = (epx_, epy, 0)
            if epy > 0:      # far top apex: (E, bottom-right, bottom-left)
                others = [pix(220, 200), pix(100, 200)]
            else:            # far bottom apex: (E, top-left, top-right)
                others = [pix(100, 40), pix(220, 40)]
        rec = raw_screen(m, *epos)
        assert (rec[5] is None) == ok, (epos, rec)
        assert area((rec[2], rec[3]), *others) > 0
        s.vert(v, epos, N_Z, GREEN if ok else RED)
        s.vert(v + 1, place(m, *others[0]), N_Z, GREEN if ok else RED)
        s.vert(v + 2, place(m, *others[1]), N_Z, GREEN if ok else RED)
        s.tri(t, v, v + 1, v + 2)
        v += 3
    s.run(1, tris_drawn=4, tris_culled=0, tris_rejected=4)
    return s


def t_rej_clip_a():
    s = Scene("t_rej_clip_a", "check (a): clip coordinates outside 32 bits rejected, including values that wrap to valid ones",
              """Run 0: cw = 2^31-1 for all vertices; cz = -2^31 accepted (drawn), cz = -2^31-1 rejected.
              Run 1: cx = 2^32+20000 and -2^32-20000 (wrap to on-screen values if truncated): rejected.
              Run 2: the same for cy. Run 3: cz = 2^32+8000 and -2^32-8000. Run 4: cw = 2^32+458736
              (wraps to w = 7) and cw = 2^31 exactly: rejected. Each run also draws one control triangle.""")
    BIG = 0x7FFF0000            # 32767.0 in Q16.16; BIG * 8192 / 4096 = 2^32 - 131072
    # Run 0
    m0 = [1 << 28, 0, 0, 0, 0, 1 << 28, 0, 0, 0, 0, 4096, -(1 << 31) + 1000, 0, 0, 0, I32_MAX]
    s.setup(2, 6, clear=0x0000, mvp=m0)
    a = place(m0, *pix(40, 40), base=(0, 0, 0))
    b = place(m0, *pix(120, 40), base=(0, 0, 0))
    e = place(m0, *pix(40, 120), base=(0, 0, -1000))
    assert raw_screen(m0, *e)[0][2] == -(1 << 31) and raw_screen(m0, *e)[5] is None
    assert raw_screen(m0, *a)[4] == 0
    s.vert(0, a, N_Z, GREEN)
    s.vert(1, b, N_Z, GREEN)
    s.vert(2, e, N_Z, GREEN)
    s.tri(0, 0, 1, 2)
    a2 = place(m0, *pix(180, 40), base=(0, 0, 0))
    b2 = place(m0, *pix(260, 40), base=(0, 0, 0))
    e2 = place(m0, *pix(180, 120), base=(0, 0, 0))
    e2 = (e2[0], e2[1], -1001)
    assert raw_screen(m0, *e2)[0][2] == -(1 << 31) - 1 and raw_screen(m0, *e2)[5] == "a"
    s.vert(3, a2, N_Z, RED)
    s.vert(4, b2, N_Z, RED)
    s.vert(5, e2, N_Z, RED)
    s.tri(1, 3, 4, 5)
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=1)

    def control(m, v, t, xvar, yvar, base):
        for k, (sx, sy) in enumerate([pix(20, 180), pix(60, 180), pix(20, 220)]):
            s.vert(v + k, place(m, sx, sy, None, base=base, xvar=xvar, yvar=yvar), N_Z, GREEN)
        s.tri(t, v, v + 1, v + 2)

    # Run 1: cx = 16 px + 524272 py ; cy = 16 pz ; cz = 0 ; cw = 65536.
    m1 = [65536, BIG, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 0, 0, 0, 0, 65536]
    s.c("run 1: x wrap")
    s.mvp(m1)
    s.num_tris(3)
    s.num_verts(9)
    control(m1, 0, 0, 0, 2, (0, 0, 0))
    wxp = (9442, 8192, place(m1, None, 1920, base=(0, 0, 0), yvar=2)[2])
    wxm = (-9442, -8192, wxp[2])
    assert raw_screen(m1, *wxp)[0][0] == (1 << 32) + 20000 and raw_screen(m1, *wxp)[5] == "a"
    assert raw_screen(m1, *wxm)[0][0] == -(1 << 32) - 20000 and raw_screen(m1, *wxm)[5] == "a"
    # If truncated to 32 bits: wxp at sx 3341 (x 208), wxm at sx 1778 (x 111); both front facing.
    s.vert(3, wxp, N_Z, RED)
    s.vert(4, place(m1, *pix(300, 60), base=(0, 0, 0), yvar=2), N_Z, RED)
    s.vert(5, place(m1, *pix(300, 180), base=(0, 0, 0), yvar=2), N_Z, RED)
    assert area((3341, 1920), pix(300, 60), pix(300, 180)) > 0
    s.tri(1, 3, 4, 5)
    s.vert(6, wxm, N_Z, RED)
    s.vert(7, place(m1, *pix(20, 180), base=(0, 0, 0), yvar=2), N_Z, RED)
    s.vert(8, place(m1, *pix(20, 60), base=(0, 0, 0), yvar=2), N_Z, RED)
    assert area((1778, 1920), pix(20, 180), pix(20, 60)) > 0
    s.tri(2, 6, 7, 8)
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=2)

    # Run 2: cx = 16 pz ; cy = 524272 px + 16 py ; cz = 0 ; cw = 65536.
    m2 = [0, 0, 65536, 0, BIG, 65536, 0, 0, 0, 0, 0, 0, 0, 0, 0, 65536]
    s.c("run 2: y wrap")
    s.mvp(m2)
    control(m2, 0, 0, 2, 1, (0, 0, 0))
    pz160 = place(m2, 2560, None, base=(0, 0, 0), xvar=2)[2]
    wyp = (8192, 9442, pz160)
    wym = (-8192, -9442, pz160)
    assert raw_screen(m2, *wyp)[0][1] == (1 << 32) + 20000 and raw_screen(m2, *wyp)[5] == "a"
    assert raw_screen(m2, *wym)[0][1] == -(1 << 32) - 20000 and raw_screen(m2, *wym)[5] == "a"
    # Truncated: wyp at sy 1334 (row 83), wym at sy 2505 (row 156).
    s.vert(3, wyp, N_Z, RED)
    s.vert(4, place(m2, *pix(220, 220), base=(0, 0, 0), xvar=2), N_Z, RED)
    s.vert(5, place(m2, *pix(100, 220), base=(0, 0, 0), xvar=2), N_Z, RED)
    assert area((2560, 1334), pix(220, 220), pix(100, 220)) > 0
    s.tri(1, 3, 4, 5)
    s.vert(6, wym, N_Z, RED)
    s.vert(7, place(m2, *pix(100, 10), base=(0, 0, 0), xvar=2), N_Z, RED)
    s.vert(8, place(m2, *pix(220, 10), base=(0, 0, 0), xvar=2), N_Z, RED)
    assert area((2560, 2505), pix(100, 10), pix(220, 10)) > 0
    s.tri(2, 6, 7, 8)
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=2)

    # Run 3: cx = 16 px ; cy = 16 py ; cz = 16 px + 524272 pz ; cw = 65536.
    m3 = [65536, 0, 0, 0, 0, 65536, 0, 0, 65536, 0, BIG, 0, 0, 0, 0, 65536]
    s.c("run 3: z wrap")
    s.mvp(m3)
    control(m3, 0, 0, 0, 1, (0, 0, 0))
    wzp = (8692, 0, 8192)
    wzm = (-8692, 0, -8192)
    assert raw_screen(m3, *wzp)[0][2] == (1 << 32) + 8000 and raw_screen(m3, *wzp)[5] == "a"
    assert raw_screen(m3, *wzm)[0][2] == -(1 << 32) - 8000 and raw_screen(m3, *wzm)[5] == "a"
    s.vert(3, wzp, N_Z, RED)
    s.vert(4, place(m3, *pix(200, 180)), N_Z, RED)
    s.vert(5, place(m3, *pix(200, 60)), N_Z, RED)
    assert area((raw_screen(m3, *wzp)[2], 1920), pix(200, 180), pix(200, 60)) > 0
    s.tri(1, 3, 4, 5)
    s.vert(6, wzm, N_Z, RED)
    s.vert(7, place(m3, *pix(100, 60)), N_Z, RED)
    s.vert(8, place(m3, *pix(100, 180)), N_Z, RED)
    assert area((raw_screen(m3, *wzm)[2], 1920), pix(100, 60), pix(100, 180)) > 0
    s.tri(2, 6, 7, 8)
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=2)

    # Run 4: cx = 16 px ; cy = 16 py ; cz = 0 ; cw = 524272 pz + 65536.
    m4 = [65536, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 0, 0, 0, 0, BIG, 65536]
    s.c("run 4: w wrap and w = 2^31")
    s.mvp(m4)
    control(m4, 0, 0, 0, 1, (0, 0, 0))
    ww1 = (-28000, 0, 8193)
    ww2 = (0, 0, 4096)
    assert raw_screen(m4, *ww1)[0][3] == (1 << 32) + 458736 and raw_screen(m4, *ww1)[5] == "a"
    assert raw_screen(m4, *ww2)[0][3] == (1 << 31) and raw_screen(m4, *ww2)[5] == "a"
    s.vert(3, ww1, N_Z, RED)
    s.vert(4, place(m4, *pix(150, 60)), N_Z, RED)
    s.vert(5, place(m4, *pix(150, 180)), N_Z, RED)
    s.tri(1, 3, 4, 5)
    s.vert(6, ww2, N_Z, RED)
    s.vert(7, place(m4, *pix(250, 200)), N_Z, RED)
    s.vert(8, place(m4, *pix(70, 200)), N_Z, RED)
    s.tri(2, 6, 7, 8)
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=2)
    return s


def t_rej_ndc_c():
    BIG = 0x7FFF0000
    # cx = 16 px + 524272 py ; cy = 16 pz ; cz = 0 ; cw = 4096 -> inv_w = 2^28,
    # nx_ = 256 px + 8388352 py ; ny_ = 256 pz.
    m = [65536, BIG, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 0, 0, 0, 0, 4096]
    s = Scene("t_rej_ndc_c", "check (c): nx_ or ny_ outside [-2^20, 2^20-1] rejected, including values that wrap to valid ones",
              """cw = 4096 so nx_ = 256 px + 8388352 py. Wrap vertices: nx_ = 2^21+5120, 2^22+5120, 2^23+5120,
              2^24+5120, 2^32+5120, -2^21+5120, ny_ = 2^21+5120; boundary nx_ = 2^20 (fails c) and
              nx_ = 2^20-256 (passes c, fails e). All 9 rejected; one control triangle drawn.
              Any vertex that fails (c) also fails (e), so (c) is only visible through wrap values.""")
    cases = [((8212, 0, 0), (1 << 21) + 5120, "x"), ((16404, 0, 0), (1 << 22) + 5120, "x"),
             ((21, 1, 0), (1 << 23) + 5120, "x"), ((22, 2, 0), (1 << 24) + 5120, "x"),
             ((532, 512, 0), (1 << 32) + 5120, "x"), ((-8172, 0, 0), -(1 << 21) + 5120, "x"),
             ((0, 0, 8212), (1 << 21) + 5120, "y"), ((4096, 0, 0), 1 << 20, "x"),
             ((4095, 0, 0), (1 << 20) - 256, "x")]
    s.setup(1 + len(cases), 3 + 3 * len(cases), clear=0x0000, mvp=m)
    for k, (sx, sy) in enumerate([pix(20, 180), pix(60, 180), pix(20, 220)]):
        s.vert(k, place(m, sx, sy, None, xvar=0, yvar=2, exact=False), N_Z, GREEN)
    s.tri(0, 0, 1, 2)
    v = 3
    for t, (pos, want, axis) in enumerate(cases, start=1):
        rec = raw_screen(m, *pos)
        got = rec[1][0] if axis == "x" else rec[1][1]
        assert got == want, (pos, got, want)
        assert rec[5] in ("c", "e"), rec
        if want == (1 << 20) - 256:
            assert rec[5] == "e"
        elif want != (1 << 20) - 256:
            assert rec[5] == "c", rec
        s.vert(v, pos, N_Z, RED)
        if axis == "x":      # truncated position near (172, 120): (E, top-right, bottom-right)
            o1, o2 = pix(300, 40), pix(300, 200)
        else:                # truncated position near (160, 110): (E, bottom-right, bottom-left)
            o1, o2 = pix(220, 200), pix(100, 200)
        s.vert(v + 1, place(m, *o1, None, xvar=0, yvar=2, exact=False), N_Z, RED)
        s.vert(v + 2, place(m, *o2, None, xvar=0, yvar=2, exact=False), N_Z, RED)
        s.tri(t, v, v + 1, v + 2)
        v += 3
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=len(cases))
    return s


def t_rej_ndc_d():
    s = Scene("t_rej_ndc_d", "check (d): nz_ boundaries -65536 and 65536 accepted, one step outside rejected; wrap values rejected",
              """Run 0: cz = pz + 40000: control drawn; vertex cz 65536 (z16 65535) drawn; cz 65537 rejected.
              Run 1: cz = pz - 40000: control drawn; cz -65536 (z16 0) drawn; cz -65537 rejected.
              Run 2: cz = 16 px + 524272 pz: nz_ = 2^18+1008, 2^20+1008, 2^24+1008, -2^18+1008 rejected.""")
    m0 = [65536, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 4096, 40000, 0, 0, 0, 65536]
    s.setup(3, 9, clear=0x0000, mvp=m0)
    v = right_tri(s, m0, 0, 0, 20, 20, 60, z16=None, col=GREEN)
    for k, (sx, sy) in enumerate([pix(120, 20), pix(180, 20), pix(120, 80)]):
        s.vert(v + k, place(m0, sx, sy, None, base=(0, 0, 25536 if k == 2 else 0)), N_Z, GREEN)
    assert raw_screen(m0, 0, 0, 25536)[1][2] == 65536 and raw_screen(m0, 0, 0, 25536)[4] == 65535
    s.tri(1, v, v + 1, v + 2)
    v += 3
    for k, (sx, sy) in enumerate([pix(220, 20), pix(280, 20), pix(220, 80)]):
        s.vert(v + k, place(m0, sx, sy, None, base=(0, 0, 25537 if k == 2 else 0)), N_Z, RED)
    assert raw_screen(m0, 0, 0, 25537)[5] == "d"
    s.tri(2, v, v + 1, v + 2)
    s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=1)

    m1 = [65536, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 4096, -40000, 0, 0, 0, 65536]
    s.c("run 1: near boundary")
    s.mvp(m1)
    v = right_tri(s, m1, 0, 0, 20, 20, 60, z16=None, col=GREEN)
    for k, (sx, sy) in enumerate([pix(120, 20), pix(180, 20), pix(120, 80)]):
        s.vert(v + k, place(m1, sx, sy, None, base=(0, 0, -25536 if k == 2 else 0)), N_Z, GREEN)
    assert raw_screen(m1, 0, 0, -25536)[1][2] == -65536 and raw_screen(m1, 0, 0, -25536)[4] == 0
    s.tri(1, v, v + 1, v + 2)
    v += 3
    for k, (sx, sy) in enumerate([pix(220, 20), pix(280, 20), pix(220, 80)]):
        s.vert(v + k, place(m1, sx, sy, None, base=(0, 0, -25537 if k == 2 else 0)), N_Z, RED)
    assert raw_screen(m1, 0, 0, -25537)[5] == "d"
    s.tri(2, v, v + 1, v + 2)
    s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=1)

    BIG = 0x7FFF0000
    m2 = [65536, 0, 0, 0, 0, 65536, 0, 0, 65536, 0, BIG, 0, 0, 0, 0, 65536]
    s.c("run 2: depth wrap values")
    s.mvp(m2)
    cases = [(16447, 0, (1 << 18) + 1008), (65, 2, (1 << 20) + 1008), (95, 32, (1 << 24) + 1008),
             (-16321, 0, -(1 << 18) + 1008)]
    s.num_tris(1 + len(cases))
    s.num_verts(3 + 3 * len(cases))
    v = right_tri(s, m2, 0, 0, 20, 160, 60, z16=None, col=GREEN)
    for t, (epx, epz, want) in enumerate(cases, start=1):
        epy = place(m2, None, 1920)[1]
        rec = raw_screen(m2, epx, epy, epz)
        assert rec[1][2] == want and rec[5] == "d", rec
        esx = rec[2]
        if esx > 4000:
            o = [pix(120, 180), pix(120, 60)]
        elif esx < 0:
            o = [pix(200, 60), pix(200, 180)]
        else:
            o = [pix(250, 40), pix(250, 200)]
        assert area((esx, 1920), *o) > 0
        s.vert(v, (epx, epy, epz), N_Z, RED)
        s.vert(v + 1, place(m2, *o[0]), N_Z, RED)
        s.vert(v + 2, place(m2, *o[1]), N_Z, RED)
        s.tri(t, v, v + 1, v + 2)
        v += 3
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=len(cases))
    return s


def t_reject_priority():
    s = Scene("t_reject_priority", "rejection is tested before the area test",
              """T0: back-facing layout with one invalid vertex. T1: (i, i, i) with i invalid.
              T2: (a, a, i) zero area with i invalid. All three count as rejected, none as culled.""")
    s.setup(3, 3, clear=0x0000)
    s.vert(0, place(IDENT_MVP, *pix(100, 100)), N_Z, WHITE)
    s.vert(1, place(IDENT_MVP, *pix(100, 160)), N_Z, WHITE)
    bad = (-30311, place(IDENT_MVP, None, 1600)[1], 0)
    assert raw_screen(IDENT_MVP, *bad)[5] == "e"
    s.vert(2, bad, N_Z, WHITE)
    # (0, 2, 1): with the raw screen position of vertex 2 this layout has A < 0.
    assert area(pix(100, 100), raw_screen(IDENT_MVP, *bad)[2:4], pix(100, 160)) < 0
    s.tri(0, 0, 2, 1)
    s.tri(1, 2, 2, 2)
    s.tri(2, 0, 0, 2)
    s.run(1, tris_drawn=0, tris_culled=0, tris_rejected=3, pix_tested=0, pix_written=0)
    return s


def t_depth_order():
    s = Scene("t_depth_order", "depth test, both draw orders: the nearer triangle wins",
              """Right triangles, legs 64 px at pixel corners: A = 2^20, sum of b = 65536 exactly, so z
              equals z16 and colour equals the base colour. 2080 inside pixels each.
              Run 0: near red (z16 16384) then far blue (49152), same footprint: written 2080.
              Run 1: far then near: written 4160. Run 2: blue shifted 32 px right, near first:
              2080 + (2080 - 528 overlap) = 3632. Run 3: far first: 4160.""")
    s.setup(2, 12, clear=0x0000)
    right_tri(s, IDENT_MVP, 0, 0, 100, 80, 64, z16=16384, col=RED)      # near red
    right_tri(s, IDENT_MVP, 3, 1, 100, 80, 64, z16=49152, col=BLUE)     # far blue same place
    r = s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=0, pix_tested=8450, pix_written=2080)
    s.expect_pix(r, 101, 81, C565[RED])
    s.tri(0, 3, 4, 5)
    s.tri(1, 0, 1, 2)
    r = s.run(1, tris_drawn=2, pix_tested=8450, pix_written=4160)
    s.expect_pix(r, 101, 81, C565[RED])
    right_tri(s, IDENT_MVP, 6, 0, 100, 80, 64, z16=16384, col=RED)
    right_tri(s, IDENT_MVP, 9, 1, 132, 80, 64, z16=49152, col=BLUE)
    r = s.run(1, tris_drawn=2, pix_tested=8450, pix_written=3632)
    s.expect_pix(r, 140, 82, C565[RED])
    s.expect_pix(r, 190, 82, C565[BLUE])
    s.tri(0, 9, 10, 11)
    s.tri(1, 6, 7, 8)
    r = s.run(1, tris_drawn=2, pix_tested=8450, pix_written=4160)
    s.expect_pix(r, 140, 82, C565[RED])
    s.expect_pix(r, 190, 82, C565[BLUE])
    return s


def t_depth_equal():
    s = Scene("t_depth_equal", "equal depth: the second triangle must not win (strict less-than)",
              """Run 0: identical footprint and z16 32768, red then blue: written 2080, stays red.
              Run 1: z16 = 0 (near plane), red at x 100 then blue at x 132: written 2080 + 1552 = 3632.
              Run 2: the same with blue first.""")
    s.setup(2, 12, clear=0x0000)
    right_tri(s, IDENT_MVP, 0, 0, 100, 80, 64, z16=32768, col=RED)
    right_tri(s, IDENT_MVP, 3, 1, 100, 80, 64, z16=32768, col=BLUE)
    r = s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=0, pix_tested=8450, pix_written=2080)
    s.expect_pix(r, 110, 90, C565[RED])
    right_tri(s, IDENT_MVP, 6, 0, 100, 80, 64, z16=0, col=RED)
    right_tri(s, IDENT_MVP, 9, 1, 132, 80, 64, z16=0, col=BLUE)
    r = s.run(1, tris_drawn=2, pix_tested=8450, pix_written=3632)
    s.expect_pix(r, 140, 82, C565[RED])
    s.expect_pix(r, 190, 82, C565[BLUE])
    s.tri(0, 9, 10, 11)
    s.tri(1, 6, 7, 8)
    r = s.run(1, tris_drawn=2, pix_tested=8450, pix_written=3632)
    s.expect_pix(r, 140, 82, C565[BLUE])
    s.expect_pix(r, 110, 82, C565[RED])
    return s


def t_shared_edge():
    s = Scene("t_shared_edge", "shared edge through pixel centres: both triangles cover the edge pixels",
              """Square with corners at pixel centres (100,60) to (164,124), split on the diagonal.
              Each half has 2145 inside pixels; the 65 diagonal pixels are inside both. A = 2^20, sums exact.
              Run 0: equal depth, red then blue: written 4225, diagonal red.
              Run 1: blue nearer: written 4290, diagonal blue. Run 2: equal depth, blue first: 4225, diagonal blue.""")
    c00, c10, c11, c01 = ctr(100, 60), ctr(164, 60), ctr(164, 124), ctr(100, 124)
    s.setup(2, 9, clear=0x0000)
    tri_at(s, IDENT_MVP, 0, 0, [c00, c10, c11], 32768, (RED,) * 3)
    tri_at(s, IDENT_MVP, 3, 1, [c00, c11, c01], 32768, (BLUE,) * 3)
    r = s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=0, pix_tested=8450, pix_written=4225)
    s.expect_pix(r, 110, 70, C565[RED])
    s.expect_pix(r, 130, 100, C565[BLUE])
    s.expect_pix(r, 150, 70, C565[RED])
    tri_at(s, IDENT_MVP, 6, 1, [c00, c11, c01], 16384, (BLUE,) * 3)
    r = s.run(1, tris_drawn=2, pix_tested=8450, pix_written=4290)
    s.expect_pix(r, 110, 70, C565[BLUE])
    s.tri(0, 3, 4, 5)
    s.tri(1, 0, 1, 2)
    r = s.run(1, tris_drawn=2, pix_tested=8450, pix_written=4225)
    s.expect_pix(r, 110, 70, C565[BLUE])
    s.expect_pix(r, 150, 70, C565[RED])
    return s


def t_large_tri():
    mg = [65536, 0, 0, 0, 0, 131072, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 65536]
    s = Scene("t_large_tri", "large triangles (sh > 0 up to 12), the sh = 0/1 boundary, and A = 1",
              """Run 0: pixel corners (-100,-100), (1000,-100), (-100,900): covers the screen; A = 281600000, sh 11.
              Run 1: the full guard band half (16383,-16384), (16383,16383), (-16384,16383): A = 32767^2, sh 12.
              Run 2: A = 511*513 = 2^18-1 (sh 0, 512 inside, box 32x33) and A = 512*512 = 2^18 (sh 1, 528 inside,
              box 33x33). Run 3: A = 1 with V0 on a pixel centre: one pixel, b0 = 65536, colour of V0.""")
    s.setup(1, 3, clear=0x0000)
    tri_at(s, IDENT_MVP, 0, 0, [pix(-100, -100), pix(1000, -100), pix(-100, 900)], 32768, (RED, GREEN, BLUE))
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=0, pix_tested=76800, pix_written=76800)
    s.c("run 1: guard band triangle")
    s.mvp(mg)
    tri_at(s, mg, 0, 0, [(16383, -16384), (16383, 16383), (-16384, 16383)], 32768, (RED, GREEN, BLUE))
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=0, pix_tested=76800, pix_written=76800)
    s.c("run 2: sh boundary")
    s.mvp(IDENT_MVP)
    s.num_tris(2)
    s.num_verts(6)
    sa, ta = 320, 320
    tri_at(s, IDENT_MVP, 0, 0, [(sa, ta), (sa + 511, ta), (sa, ta + 513)], 32768, (RED,) * 3)
    sb, tb = 1600, 320
    tri_at(s, IDENT_MVP, 3, 1, [(sb, tb), (sb + 512, tb), (sb, tb + 512)], 32768, (GREEN,) * 3)
    s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=0, pix_tested=1056 + 1089, pix_written=512 + 528)
    s.c("run 3: A = 1")
    s.num_tris(1)
    s.num_verts(3)
    c0 = ctr(200, 150)
    tri_at(s, IDENT_MVP, 0, 0, [c0, (c0[0] + 1, c0[1]), (c0[0], c0[1] + 1)], 32768, (GREEN, RED, BLUE))
    r = s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=0, pix_tested=1, pix_written=1)
    s.expect_pix(r, 200, 150, C565[GREEN])
    return s


def t_subpixel():
    s = Scene("t_subpixel", "sub-pixel triangles and empty boxes",
              """T0 inside pixel (50,50), misses its centre: tested 1, written 0. T1 covers the centre of
              (60,50): tested 1, written 1. T2 spans pixels (70..71, 50..51), no centre: tested 4.
              T3 above-left of the screen, T4 right of it, T5 below it: empty boxes, tested 0 (still drawn).""")
    s.setup(6, 18, clear=0x0000)
    tris = [
        [(801, 801), (805, 801), (801, 805)],
        [(966, 806), (972, 806), (966, 812)],
        [(1134, 814), (1138, 814), (1134, 818)],
        [(-79, -79), (-75, -79), (-79, -75)],
        [(16 * 330 + 1, 16 * 100 + 1), (16 * 330 + 9, 16 * 100 + 1), (16 * 330 + 1, 16 * 100 + 9)],
        [(16 * 100 + 1, 16 * 250 + 1), (16 * 100 + 9, 16 * 250 + 1), (16 * 100 + 1, 16 * 250 + 9)],
    ]
    v = 0
    for t, pts in enumerate(tris):
        v = tri_at(s, IDENT_MVP, v, t, pts, 32768, (WHITE,) * 3)
    r = s.run(1, tris_drawn=6, tris_culled=0, tris_rejected=0, pix_tested=6, pix_written=1)
    s.expect_pix(r, 60, 50, C565[WHITE])
    s.expect_pix(r, 50, 50, 0x0000)
    return s


def t_clamp():
    s = Scene("t_clamp", "bounding boxes clamped at all four screen edges and a corner",
              """Right triangles at pixel corners: (-20,100) L60 -> box 41x61, 820 inside on screen;
              (300,20) L60 -> 20x61, 1010; (150,-30) L60 -> 61x31, 465; (150,200) L60 -> 61x40, 1620;
              (300,220) L100 -> 20x20, 400. Totals: tested 8452, written 4315.""")
    s.setup(5, 15, clear=0x0000)
    v = 0
    for t, (a, b, L, col) in enumerate([(-20, 100, 60, RED), (300, 20, 60, GREEN), (150, -30, 60, BLUE),
                                        (150, 200, 60, WHITE), (300, 220, 100, RED)]):
        v = right_tri(s, IDENT_MVP, v, t, a, b, L, col=col)
    r = s.run(1, tris_drawn=5, tris_culled=0, tris_rejected=0, pix_tested=8452, pix_written=4315)
    s.expect_pix(r, 0, 100, C565[RED])
    s.expect_pix(r, 319, 20, C565[GREEN])
    s.expect_pix(r, 150, 0, C565[BLUE])
    s.expect_pix(r, 150, 239, C565[WHITE])
    s.expect_pix(r, 319, 239, C565[RED])
    return s


def _lit_quad_scene(s, tris):
    """tris: list of (a, b, normal, colour) right triangles L=64 at pixel corners."""
    v = 0
    for t, (a, b, n, col) in enumerate(tris):
        v = right_tri(s, IDENT_MVP, v, t, a, b, 64, col=col, nrm=n)


def t_ambient():
    s = Scene("t_ambient", "lighting: AMBIENT 256, 300, 511 (act as 256), 0 and 64; I clamps to 0 and to 16384",
              """N = identity, L = (0,0,16384). TA n=(0,0,16384) I=16384; TB n=(0,0,-16384) I=0;
              TC n=(0,14189,8192) I=8192; TD colour 127, n=(0,0,32767): dot 32767 clamps to 16384.
              AMB 256: white, white, white, 7bef. AMB 0: ffff, 0000, 7bef, 7bef. AMB 64: ffff, 39e7, 9cf3, 7bef.
              Run 5: L = (0,0,-16384), AMB 64: 39e7, ffff, 39e7, 18e3.""")
    pts = [(10, 10), (90, 10), (170, 10), (250, 10)]
    tris = [(pts[0][0], pts[0][1], (0, 0, 16384), WHITE), (pts[1][0], pts[1][1], (0, 0, -16384), WHITE),
            (pts[2][0], pts[2][1], (0, 14189, 8192), WHITE), (pts[3][0], pts[3][1], (0, 0, 32767), GREY127)]
    s.setup(4, 12, clear=0x0000, ambient=256)
    _lit_quad_scene(s, tris)

    def px_expect(r, vals):
        for (a, b), val in zip(pts, vals):
            s.expect_pix(r, a + 5, b + 5, val)
    r0 = s.run(1, tris_drawn=4, tris_culled=0, tris_rejected=0, pix_written=4 * 2080)
    px_expect(r0, [0xFFFF, 0xFFFF, 0xFFFF, 0x7BEF])
    s.ambient(300)
    r1 = s.run(1, tris_drawn=4, pix_written=4 * 2080)
    s.expect_fb_equal(r1, r0)
    s.ambient(511)
    r2 = s.run(1, tris_drawn=4, pix_written=4 * 2080)
    s.expect_fb_equal(r2, r0)
    s.ambient(0)
    r3 = s.run(1, tris_drawn=4, pix_written=4 * 2080)
    px_expect(r3, [0xFFFF, 0x0000, 0x7BEF, 0x7BEF])
    s.ambient(64)
    r4 = s.run(1, tris_drawn=4, pix_written=4 * 2080)
    px_expect(r4, [0xFFFF, 0x39E7, 0x9CF3, 0x7BEF])
    s.light([0, 0, -16384])
    r5 = s.run(1, tris_drawn=4, pix_written=4 * 2080)
    px_expect(r5, [0x39E7, 0xFFFF, 0x39E7, 0x18E3])
    return s


def t_light_nmat():
    nm = [0, 16384, 0, -16384, 0, 0, 0, 0, 16384]      # n' = (ny, -nx, nz)
    s = Scene("t_light_nmat", "normal matrix row-major order and the full 3-term dot product",
              """N rows (0,1,0), (-1,0,0), (0,0,1); L = (9459,-9459,9459); AMBIENT 0, white.
              TA n=(1,0,0): n'=(0,-1,0), dot 9459 -> 147 -> 9492. TB n=(0,0,1): 9492. TC n=(0,1,0): n'=(1,0,0): 9492.
              TD n=(-1,0,0): dot -9459 -> 0000. TE n=(0.5,0.5,0.5): n'=(.5,-.5,.5), dot 14188 -> 220 -> defb.
              A transposed N gives 0000 for TA and TC.""")
    s.setup(5, 15, clear=0x0841, ambient=0, nmat=nm, light=[9459, -9459, 9459])
    pts = [(10, 10), (90, 10), (170, 10), (250, 10), (10, 120)]
    ns = [(16384, 0, 0), (0, 0, 16384), (0, 16384, 0), (-16384, 0, 0), (8192, 8192, 8192)]
    _lit_quad_scene(s, [(a, b, n, WHITE) for (a, b), n in zip(pts, ns)])
    r = s.run(1, tris_drawn=5, tris_culled=0, tris_rejected=0, pix_written=5 * 2080)
    for (a, b), val in zip(pts, [0x9492, 0x9492, 0x9492, 0x0000, 0xDEFB]):
        s.expect_pix(r, a + 5, b + 5, val)
    return s


def t_light_extreme():
    s = Scene("t_light_extreme", "lighting with extreme inputs: NMAT, normal and LIGHT at -32768 / 32767",
              """n' = 3 * 2^30 >> 14 = 196608 per row. Run 0: L = 32767 each: dot = 1179612 -> I 16384 -> 127 -> 7bef.
              Run 1: L = -32768 each: dot = -1179648 -> I 0 -> AMBIENT 0 -> 0000.""")
    s.setup(1, 3, clear=0x0841, ambient=0, nmat=[-32768] * 9, light=[32767] * 3)
    right_tri(s, IDENT_MVP, 0, 0, 100, 80, 64, col=GREY127, nrm=(-32768, -32768, -32768))
    r = s.run(1, tris_drawn=1, pix_written=2080)
    s.expect_pix(r, 105, 85, 0x7BEF)
    s.light([-32768] * 3)
    r = s.run(1, tris_drawn=1, pix_written=2080)
    s.expect_pix(r, 105, 85, 0x0000)
    return s


def t_no_clear():
    s = Scene("t_no_clear", "NO_CLEAR (ctrl 0x3): colour and depth persist across RUNs",
              """Run 0 (ctrl 1): clear 0010, near red at x 100. Then CLEAR_COLOR := 07e0 and triangle 0 := far blue at x 132.
              Run 1 (ctrl 3): background stays 0010, red stays, blue only outside the overlap: written 2080 - 528 = 1552.
              Run 2 (ctrl 3): same blue again: equal depth everywhere, written 0, framebuffer equals run 1.
              Run 3 (ctrl 1): clear to 07e0, blue drawn fully: 2080.""")
    s.setup(1, 6, clear=0x0010)
    right_tri(s, IDENT_MVP, 0, 0, 100, 80, 64, z16=16384, col=RED)
    r = s.run(1, tris_drawn=1, pix_written=2080)
    s.expect_pix(r, 5, 5, 0x0010)
    s.clear(0x07E0)
    right_tri(s, IDENT_MVP, 3, 0, 132, 80, 64, z16=49152, col=BLUE)
    r1 = s.run(3, tris_drawn=1, tris_culled=0, tris_rejected=0, pix_tested=4225, pix_written=1552)
    s.expect_pix(r1, 5, 5, 0x0010)
    s.expect_pix(r1, 140, 82, C565[RED])
    s.expect_pix(r1, 190, 82, C565[BLUE])
    r2 = s.run(3, tris_drawn=1, pix_tested=4225, pix_written=0)
    s.expect_fb_equal(r2, r1)
    r3 = s.run(1, tris_drawn=1, pix_written=2080)
    s.expect_pix(r3, 5, 5, 0x07E0)
    s.expect_pix(r3, 140, 82, C565[BLUE])
    return s


def t_num_tris_0():
    s = Scene("t_num_tris_0", "NUM_TRIS = 0: clear only; with NO_CLEAR nothing changes",
              """Run 0: NUM_TRIS 0, clear 1234: all pixels 1234, all counters 0. Run 1: one triangle.
              Run 2: NUM_TRIS 0, ctrl 3: framebuffer equals run 1, counters 0. Run 3: NUM_TRIS 0, clear abcd.""")
    s.setup(0, 3, clear=0x1234)
    zero = dict(tris_drawn=0, tris_culled=0, tris_rejected=0, pix_tested=0, pix_written=0)
    r = s.run(1, **zero)
    s.expect_pix(r, 0, 0, 0x1234)
    s.expect_pix(r, 319, 239, 0x1234)
    s.num_tris(1)
    right_tri(s, IDENT_MVP, 0, 0, 100, 80, 64, col=GREEN)
    r1 = s.run(1, tris_drawn=1, pix_written=2080)
    s.num_tris(0)
    r2 = s.run(3, **zero)
    s.expect_fb_equal(r2, r1)
    s.clear(0xABCD)
    r3 = s.run(1, **zero)
    s.expect_pix(r3, 160, 120, 0xABCD)
    return s


def t_ignored_writes():
    s = Scene("t_ignored_writes", "writes to read-only and unmapped offsets and to the framebuffer are ignored",
              """Run 0: reference scene. Then garbage to STATUS, CYCLES, STAT_*, ID, unmapped register gaps,
              gaps between memories, possible alias offsets, and the framebuffer. Run 1 must equal run 0.
              Run 2 (ctrl 3, NUM_TRIS 0) after more framebuffer writes must equal run 1.""")
    s.setup(2, 6, clear=0x0841)
    right_tri(s, IDENT_MVP, 0, 0, 100, 80, 64, z16=16384, col=RED)
    right_tri(s, IDENT_MVP, 3, 1, 132, 80, 64, z16=49152, col=BLUE)
    r0 = s.run(1, tris_drawn=2, pix_written=3632)
    # Read-only registers.
    for off in (0x04, 0x14, 0x18, 0x1C, 0x20, 0x24, 0x28, 0x2C):
        s.w(off, 0xFFFFFFFF)
    # Unmapped gaps in the register block and beyond.
    for off in (0x34, 0x38, 0x3C, 0xB0, 0xB4, 0xFC, 0x200, 0x3FFC, 0xA000, 0xA004, 0xBFFC, 0x7FFFC):
        s.w(off, 0xFFFFFFFF)
    # Offsets that alias useful words under a partial address decode. Data kept harmless for CTRL aliases.
    for off in (0x100, 0x1000, 0x10000, 0x40000):
        s.w(off, 0x00000002)
    for off, data in ((0x108, 0), (0x10008, 0), (0x130, 0), (0x140, 0x7FFFFFFF), (0x10040, 0x7FFFFFFF),
                      (0xC000, 0x7FFF7FFF), (0xC00C, 0), (0x14000, 0x7FFF7FFF), (0x18000, 0),
                      (0x48000, 0), (0xE000, 0)):
        s.w(off, data)
    for off in (0x80000, 0x80004, 0x80000 + 4 * 76799, 0x80000 + 4 * 76800, 0xFFFFC):
        s.w(off, 0xFFFFFFFF)
    r1 = s.run(1, tris_drawn=2, pix_written=3632)
    s.expect_fb_equal(r1, r0)
    for i in range(0, 76800, 997):
        s.w(0x80000 + 4 * i, 0x0000FFFF)
    s.num_tris(0)
    r2 = s.run(3, tris_drawn=0, pix_tested=0, pix_written=0)
    s.expect_fb_equal(r2, r1)
    return s


def t_fields():
    s = Scene("t_fields", "unused and upper bits are ignored: vertex word 3 [31:24], triangle [31:30], NMAT/LIGHT/CLEAR_COLOR upper halves",
              """Run 0: clean words. Run 1: the same scene with garbage in every unused or upper bit. Equal framebuffers.""")
    nm = [16384, 0, 0, 0, 11585, -11585, 0, 11585, 11585]
    lt = [-6000, 9000, 11000]
    s.setup(2, 6, clear=0x2104, ambient=40, nmat=nm, light=lt)
    pts0 = [pix(30, 30), pix(200, 50), pix(60, 200)]
    pts1 = [pix(150, 100), pix(300, 120), pix(180, 230)]
    nrms = [(-6000, 8000, 12000), (9000, -3000, 13000), (0, 16000, 2000)]
    cols = [(250, 80, 20), (30, 200, 90), (60, 70, 240)]

    def body(top_v, top_t):
        for k, (sx, sy) in enumerate(pts0):
            s.vert(k, place(IDENT_MVP, sx, sy, 24576), nrms[k], cols[k], top=top_v)
        for k, (sx, sy) in enumerate(pts1):
            s.vert(3 + k, place(IDENT_MVP, sx, sy, 40960), nrms[(k + 1) % 3], cols[(k + 2) % 3], top=top_v)
        s.tri(0, 0, 1, 2, top=top_t)
        s.tri(1, 3, 4, 5, top=top_t)
    body(0, 0)
    r0 = s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=0)
    s.nmat(nm, upper=0xDEAD)
    s.light(lt, upper=0xBEEF)
    s.w(0x0C, 0xA5A50000 | 0x2104)
    body(0xFF, 3)
    r1 = s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=0)
    s.expect_fb_equal(r1, r0)
    return s


def t_num_verts_small():
    s = Scene("t_num_verts_small", "only vertices below NUM_VERTS are processed; garbage above is never used",
              "NUM_VERTS 3; vertices 3..1023 hold garbage (many invalid). One triangle (0,1,2) drawn.")
    s.setup(1, 3, clear=0x0000)
    rng = np.random.default_rng(7)
    for v in range(3, 1024):
        s.vert_raw(v, [int(x) for x in rng.integers(0, 1 << 32, size=4, dtype=np.uint64)])
    tri_at(s, IDENT_MVP, 0, 0, BIG_TRI, 32768, (RED, GREEN, BLUE))
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=0, pix_tested=38801)
    return s


def t_mvp_extreme():
    mx = [-(1 << 31), 0, 0, 0, 0, I32_MAX, 0, 0, 0, 0, -(1 << 31), 0, 0, 0, 0, I32_MAX]
    mh = [2048, 0, 0, 0, 0, 2048, 0, 0, 0, 0, 2048, 0, 0, 0, 0, 65536]
    s = Scene("t_mvp_extreme", "extreme MVP entries (-2^31, 2^31-1) and extreme Q4.12 positions (-32768, 32767)",
              """Run 0: M00 = M22 = -2^31, M11 = M33 = 2^31-1 (x mirrored, so windings are chosen in screen space).
              Run 1: MVP = diag(1/32, 1/32, 1/32, 1): vertices at -32768 and 32767 on every axis, all valid.""")
    s.setup(2, 6, clear=0x0000, mvp=mx)
    v = tri_at(s, mx, 0, 0, [pix(20, 20), pix(150, 40), pix(40, 200)], None, (RED, GREEN, BLUE), exact=False)
    for k, (sx, sy) in enumerate([pix(170, 30), pix(300, 60), pix(200, 220)]):
        s.vert(v + k, place(mx, sx, sy, None, base=(0, 0, (-2000, 0, 2000)[k]), exact=False), N_Z, (BLUE, RED, GREEN)[k])
    s.tri(1, v, v + 1, v + 2)
    s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=0)
    s.mvp(mh)
    s.num_tris(1)
    s.num_verts(3)
    ext = [(-32768, 32767, -32768), (32767, 32767, 32767), (-32768, -32768, 0)]
    for k, p in enumerate(ext):
        assert raw_screen(mh, *p)[5] is None
        s.vert(k, p, N_Z, (RED, GREEN, BLUE)[k])
    pts = [raw_screen(mh, *p)[2:4] for p in ext]
    assert area(*pts) > 0, pts
    s.tri(0, 0, 1, 2)
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=0)
    return s


def t_far_plane():
    m = [65536, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 4096, 40000, 0, 0, 0, 65536]
    s = Scene("t_far_plane", "far plane: z = 65535 never passes the cleared depth 0xFFFF",
              """cz = pz + 40000. T0 nz_ = 65536 (z16 65535 via the min): written 0. T1 nz_ = 65532 (z16 65534):
              written 2080. T2 nz_ = 65535 (z16 65535): written 0. Sums of b are exact (A = 2^20).""")
    s.setup(3, 9, clear=0x0000, mvp=m)
    v = 0
    for t, (a, pz, col) in enumerate([(20, 25536, RED), (120, 25532, GREEN), (220, 25535, BLUE)]):
        for k, (sx, sy) in enumerate([pix(a, 80), pix(a + 64, 80), pix(a, 144)]):
            s.vert(v + k, place(m, sx, sy, None, base=(0, 0, pz)), N_Z, col)
        s.tri(t, v, v + 1, v + 2)
        v += 3
    assert raw_screen(m, 0, 0, 25536)[4] == 65535 and raw_screen(m, 0, 0, 25532)[4] == 65534
    assert raw_screen(m, 0, 0, 25535)[4] == 65535
    r = s.run(1, tris_drawn=3, tris_culled=0, tris_rejected=0, pix_tested=3 * 4225, pix_written=2080)
    s.expect_pix(r, 25, 85, 0x0000)
    s.expect_pix(r, 125, 85, C565[GREEN])
    return s


def t_state_runs():
    s = Scene("t_state_runs", "state is kept across RUNs: registers and memories rewritten in part between runs",
              """Run 0: two triangles. Run 1: vertex 1 moved and recoloured. Run 2: MVP translated (x + 0.25 NDC).
              Run 3: NUM_TRIS 1 (only triangle 0).""")
    s.setup(2, 6, clear=0x0000, ambient=128)
    tri_at(s, IDENT_MVP, 0, 0, BIG_TRI, 30000, (RED, GREEN, BLUE))
    right_tri(s, IDENT_MVP, 3, 1, 180, 120, 80, z16=20000, col=WHITE)
    s.run(1, tris_drawn=2, tris_culled=0, tris_rejected=0)
    s.vert(1, place(IDENT_MVP, *pix(300, 30), 30000), N_Z, (255, 255, 0))
    s.run(1, tris_drawn=2)
    m = list(IDENT_MVP)
    m[3] = 16384
    s.mvp(m)
    s.run(1, tris_drawn=2)
    s.num_tris(1)
    s.run(1, tris_drawn=1, tris_culled=0, tris_rejected=0)
    return s


# ---------------------------------------------------------------------------
# Matrix helpers (float, quantised when written).
# ---------------------------------------------------------------------------

def rot_x(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0, 0], [0, c, -s, 0], [0, s, c, 0], [0, 0, 0, 1]], dtype=float)


def rot_y(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s, 0], [0, 1, 0, 0], [-s, 0, c, 0], [0, 0, 0, 1]], dtype=float)


def rot_z(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], dtype=float)


def translate(x, y, z):
    m = np.eye(4)
    m[:3, 3] = (x, y, z)
    return m


def scale(sx, sy, sz):
    return np.diag([sx, sy, sz, 1.0])


def perspective(fovy_deg, aspect, near, far):
    f = 1.0 / math.tan(math.radians(fovy_deg) / 2)
    return np.array([[f / aspect, 0, 0, 0], [0, f, 0, 0],
                     [0, 0, (far + near) / (near - far), 2 * far * near / (near - far)],
                     [0, 0, -1, 0]], dtype=float)


def ortho(l, r, b, t, n, f):
    return np.array([[2 / (r - l), 0, 0, -(r + l) / (r - l)], [0, 2 / (t - b), 0, -(t + b) / (t - b)],
                     [0, 0, -2 / (f - n), -(f + n) / (f - n)], [0, 0, 0, 1]], dtype=float)


def look_at(eye, target, up=(0, 1, 0)):
    eye, target, up = (np.asarray(v, dtype=float) for v in (eye, target, up))
    f = target - eye
    f /= np.linalg.norm(f)
    s_ = np.cross(f, up)
    s_ /= np.linalg.norm(s_)
    u = np.cross(s_, f)
    m = np.eye(4)
    m[0, :3], m[1, :3], m[2, :3] = s_, u, -f
    m[:3, 3] = -m[:3, :3] @ eye
    return m


def q(v, frac, lo, hi):
    return int(min(max(int(round(v * (1 << frac))), lo), hi))


def q_mvp(m):
    return [q(m[r, c], 16, I32_MIN, I32_MAX) for r in range(4) for c in range(4)]


def q_n(m3):
    return [q(m3[r, c], 14, -32768, 32767) for r in range(3) for c in range(3)]


def q_vec14(v):
    return [q(x, 14, -32768, 32767) for x in v]


def q_pos(p):
    return tuple(q(x, 12, -32768, 32767) for x in p)


def random_rotation(rng):
    qv = rng.normal(size=4)
    qv /= np.linalg.norm(qv)
    a, b, c, d = qv
    r = np.array([[a * a + b * b - c * c - d * d, 2 * (b * c - a * d), 2 * (b * d + a * c)],
                  [2 * (b * c + a * d), a * a - b * b + c * c - d * d, 2 * (c * d - a * b)],
                  [2 * (b * d - a * c), 2 * (c * d + a * b), a * a - b * b - c * c + d * d]])
    m = np.eye(4)
    m[:3, :3] = r
    return m


# ---------------------------------------------------------------------------
# Meshes. Triangles are wound so that front faces give A > 0:
# the geometric normal cross(v1 - v0, v2 - v0) points INTO the mesh, i.e. the
# triangle is clockwise seen from outside.
# ---------------------------------------------------------------------------

def orient(pos, nrm, tris):
    out = []
    for a, b, c in tris:
        fn = np.cross(pos[b] - pos[a], pos[c] - pos[a])
        vn = nrm[a] + nrm[b] + nrm[c]
        out.append((a, c, b) if np.dot(fn, vn) > 0 else (a, b, c))
    return out


def torus_mesh(R, r, nu, nv):
    pos, nrm = [], []
    for i in range(nu):
        u = 2 * math.pi * i / nu
        for j in range(nv):
            v = 2 * math.pi * j / nv
            cu, su, cv, sv = math.cos(u), math.sin(u), math.cos(v), math.sin(v)
            pos.append(((R + r * cv) * cu, (R + r * cv) * su, r * sv))
            nrm.append((cv * cu, cv * su, sv))
    tris = []
    for i in range(nu):
        for j in range(nv):
            a = i * nv + j
            b = ((i + 1) % nu) * nv + j
            c = ((i + 1) % nu) * nv + (j + 1) % nv
            d = i * nv + (j + 1) % nv
            tris += [(a, b, c), (a, c, d)]
    pos, nrm = np.array(pos), np.array(nrm)
    return pos, nrm, orient(pos, nrm, tris)


def icosphere(radius, subdiv):
    t = (1 + 5 ** 0.5) / 2
    verts = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t), (0, -1, -t), (0, 1, -t),
             (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]
    verts = [np.array(v, dtype=float) / np.linalg.norm(v) for v in verts]
    faces = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4), (11, 10, 2),
             (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9), (4, 9, 5),
             (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    for _ in range(subdiv):
        cache = {}

        def mid(i, j):
            key = (min(i, j), max(i, j))
            if key not in cache:
                m = verts[i] + verts[j]
                verts.append(m / np.linalg.norm(m))
                cache[key] = len(verts) - 1
            return cache[key]
        nf = []
        for a, b, c in faces:
            ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
            nf += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        faces = nf
    nrm = np.array(verts)
    pos = nrm * radius
    return pos, nrm, orient(pos, nrm, faces)


# ---------------------------------------------------------------------------
# t_max_sizes: 1024 vertices and 2048 triangles.
# ---------------------------------------------------------------------------

def t_max_sizes():
    s = Scene("t_max_sizes", "maximum sizes: NUM_VERTS 1024, NUM_TRIS 2048, vertex 1023 used",
              """32 x 32 vertex grid (a gentle wave seen from its front): 1922 front triangles.
              Triangles 1922..1984 repeat triangles 0..62 (drawn again, equal depth, no writes).
              Triangles 1985..2047 are triangles 100..162 reversed (culled).
              Expected: drawn 1985, culled 63, rejected 0.""")
    n = 32
    pos, nrm, cols = [], [], []
    for j in range(n):
        for i in range(n):
            x = -1.5 + 3.0 * i / (n - 1)
            y = -1.1 + 2.2 * j / (n - 1)
            z = 0.15 * math.sin(2.2 * x) * math.cos(2.0 * y)
            dzdx = 0.15 * 2.2 * math.cos(2.2 * x) * math.cos(2.0 * y)
            dzdy = -0.15 * 2.0 * math.sin(2.2 * x) * math.sin(2.0 * y)
            nv = np.array([-dzdx, -dzdy, 1.0])
            nv /= np.linalg.norm(nv)
            pos.append((x, y, z))
            nrm.append(nv)
            cols.append((int(60 + 190 * i / (n - 1)), int(80 + 150 * j / (n - 1)), int(230 - 160 * i / (n - 1))))
    pos, nrm = np.array(pos), np.array(nrm)
    tris = []
    for j in range(n - 1):
        for i in range(n - 1):
            a, b, c, d = j * n + i, j * n + i + 1, (j + 1) * n + i + 1, (j + 1) * n + i
            tris += [(a, b, c), (a, c, d)]
    tris = orient(pos, nrm, tris)
    assert len(tris) == 1922
    tris = tris + tris[0:63] + [(a, c, b) for (a, b, c) in tris[100:163]]
    assert len(tris) == 2048
    P = perspective(50, 4 / 3, 1.0, 10.0)
    V = look_at((0.3, -2.2, 3.6), (0, 0, 0))
    MV = V
    mvp = q_mvp(P @ MV)
    s.setup(2048, 1024, clear=0x0841, ambient=80, mvp=mvp, nmat=q_n(MV[:3, :3]),
            light=q_vec14(np.array([-0.3, 0.5, 0.81]) / np.linalg.norm([-0.3, 0.5, 0.81])))
    for v in range(1024):
        s.vert(v, q_pos(pos[v]), tuple(q_vec14(nrm[v])), cols[v])
    for t, (a, b, c) in enumerate(tris):
        s.tri(t, a, b, c)
    assert max(max(t) for t in tris) == 1023
    s.run(1, tris_drawn=1985, tris_culled=63, tris_rejected=0)
    return s


DIRECTED = [t_worked_small, t_worked_sh, t_tri_front, t_tri_back, t_tri_zero_area, t_rej_w, t_rej_guard,
            t_rej_clip_a, t_rej_ndc_c, t_rej_ndc_d, t_reject_priority, t_depth_order, t_depth_equal,
            t_shared_edge, t_large_tri, t_subpixel, t_clamp, t_ambient, t_light_nmat, t_light_extreme,
            t_no_clear, t_num_tris_0, t_ignored_writes, t_fields, t_num_verts_small, t_mvp_extreme,
            t_far_plane, t_state_runs, t_max_sizes]


# ---------------------------------------------------------------------------
# Fuzz scenes.
# ---------------------------------------------------------------------------

PIX_BUDGET = 3_000_000      # pix_tested per RUN, to keep RTL simulation time sane


def _fuzz_camera(rng, kind):
    """Random camera. The depth range is tied to the eye distance so most of the cloud is
    inside it; 'tight' cameras cut through the cloud on purpose (check (d) and (b) failures)."""
    sc = rng.uniform(0.4, 1.6)
    model = random_rotation(rng) @ scale(sc, sc, sc)
    tight = rng.random() < 0.25
    if kind == "persp":
        fov = rng.uniform(25, 100)
        aspect = rng.uniform(0.8, 1.8)
        dist = rng.uniform(2.0, 7.0)
        if tight:
            near = dist * rng.uniform(0.4, 0.9)
            far = dist * rng.uniform(1.0, 1.5)
        else:
            near = dist * rng.uniform(0.05, 0.4)
            far = dist * rng.uniform(1.6, 4.0)
        d = rng.normal(size=3)
        d /= np.linalg.norm(d)
        eye = d * dist
        up = np.array([0, 1, 0]) if abs(d[1]) < 0.95 else np.array([1, 0, 0])
        view = look_at(eye, (0, 0, 0), up)
        proj = perspective(fov, aspect, near, far)
    else:
        hx, hy = rng.uniform(0.5, 3.5), rng.uniform(0.4, 3.0)
        view = random_rotation(rng)
        ox, oy = rng.uniform(-0.5, 0.5, size=2)
        zr = rng.uniform(0.6, 1.5) if tight else rng.uniform(2.5, 5.0)
        proj = ortho(-hx + ox, hx + ox, -hy + oy, hy + oy, -zr, zr)
    mv = view @ model
    m = proj @ mv
    mode = rng.choice(["plain", "large", "tiny", "raw"], p=[0.6, 0.22, 0.1, 0.08])
    if mode == "large":
        m = m * (2.0 ** rng.uniform(2, 12))
    elif mode == "tiny":
        m = m * (2.0 ** -rng.uniform(1, 5))
    mvp = q_mvp(m)
    if mode == "raw":
        for _ in range(int(rng.integers(1, 3))):
            k = int(rng.integers(0, 16))
            mag = int(2 ** rng.uniform(0, 31))
            mvp[k] = max(I32_MIN, min(I32_MAX, mag if rng.random() < 0.5 else -mag))
    if rng.random() < 0.7:
        nm = q_n(mv[:3, :3] / np.cbrt(abs(np.linalg.det(mv[:3, :3]))))
    else:
        nm = [int(x) for x in rng.integers(-32768, 32768, size=9)]
    return mvp, nm, mode


def _fuzz_light(rng):
    if rng.random() < 0.75:
        v = rng.normal(size=3)
        v /= np.linalg.norm(v)
        if rng.random() < 0.5:
            v[2] = abs(v[2])
        return q_vec14(v)
    return [int(x) for x in rng.integers(-32768, 32768, size=3)]


def _fuzz_ambient(rng):
    r = rng.random()
    if r < 0.1:
        return 0
    if r < 0.2:
        return 256
    if r < 0.3:
        return int(rng.integers(257, 512))
    return int(rng.integers(0, 257))


def build_fuzz(i, rng):
    s = Scene("f_%03d" % i, "random fuzz scene (seeded)")
    kind = "persp" if rng.random() < 0.65 else "ortho"
    nv = int(rng.choice([int(rng.integers(3, 64)), int(rng.integers(64, 600)), 1024], p=[0.2, 0.5, 0.3]))
    ncl = int(rng.integers(1, 14))
    centres = rng.uniform(-1.4, 1.4, size=(ncl, 3))
    radii = np.exp(rng.uniform(math.log(0.004), math.log(0.7), size=ncl))
    p_wild = rng.choice([0.0, 0.02, 0.1, 0.3], p=[0.3, 0.3, 0.25, 0.15])
    members = [[] for _ in range(ncl)]
    vwords = []
    for v in range(nv):
        k = int(rng.integers(0, ncl))
        members[k].append(v)
        if rng.random() < p_wild:
            words = [int(x) for x in rng.integers(0, 1 << 32, size=4, dtype=np.uint64)]
        else:
            p = centres[k] + radii[k] * rng.normal(size=3)
            x, y, z = q_pos(p)
            if rng.random() < 0.8:
                n = rng.normal(size=3)
                n /= np.linalg.norm(n)
                nx, ny, nz = q_vec14(n)
            else:
                nx, ny, nz = (int(t) for t in rng.integers(-32768, 32768, size=3))
            r, g, b = (int(t) for t in rng.integers(0, 256, size=3))
            top = int(rng.integers(0, 256))
            words = [(x & 0xFFFF) | ((y & 0xFFFF) << 16), (z & 0xFFFF) | ((nx & 0xFFFF) << 16),
                     (ny & 0xFFFF) | ((nz & 0xFFFF) << 16), (top << 24) | (r << 16) | (g << 8) | b]
        vwords.append(words)
    members = [m for m in members if m]

    def rand_tri():
        u = rng.random()
        if u < 0.03:
            a = int(rng.integers(0, nv))
            return (a, a, int(rng.integers(0, nv)))
        if u < 0.12:
            return tuple(int(t) for t in rng.integers(0, nv, size=3))
        mem = members[int(rng.integers(0, len(members)))]
        return tuple(int(mem[int(t)]) for t in rng.integers(0, len(mem), size=3))

    u = rng.random()
    nt = int(rng.integers(0, 11)) if u < 0.08 else (int(rng.integers(10, 600)) if u < 0.7 else int(rng.integers(600, 2049)))
    tris = [rand_tri() for _ in range(nt)]
    mvp, nm, mode = _fuzz_camera(rng, kind)
    s.c("camera %s, MVP mode %s, %d vertices (%d clusters, wild fraction %.2f), %d triangles"
        % (kind, mode, nv, len(members), p_wild, nt))
    s.setup(nt, nv, clear=int(rng.integers(0, 65536)), ambient=_fuzz_ambient(rng), mvp=mvp, nmat=nm,
            light=_fuzz_light(rng))
    for v, words in enumerate(vwords):
        s.vert_raw(v, words)
    for t, (a, b, c) in enumerate(tris):
        s.tri(t, a, b, c, top=int(rng.integers(0, 4)))
    s.run(1)
    nruns = int(rng.choice([1, 2, 3], p=[0.5, 0.3, 0.2]))
    written_tris = nt
    for _ in range(1, nruns):
        ctrl = 3 if rng.random() < 0.5 else 1
        change = rng.choice(["camera", "light", "verts", "tris"])
        s.c("next run: ctrl %d, change %s" % (ctrl, change))
        if change == "camera":
            mvp, nm, mode = _fuzz_camera(rng, kind)
            s.mvp(mvp)
            s.nmat(nm)
        elif change == "light":
            s.light(_fuzz_light(rng))
            s.ambient(_fuzz_ambient(rng))
            if ctrl == 1:
                s.clear(int(rng.integers(0, 65536)))
        elif change == "verts":
            for _k in range(int(rng.integers(1, max(2, nv // 4)))):
                v = int(rng.integers(0, nv))
                w = list(vwords[v])
                w[0] = (w[0] + int(rng.integers(-400, 400))) & MASK32
                w[3] = int(rng.integers(0, 1 << 32))
                vwords[v] = w
                s.vert_raw(v, w)
        else:
            extra = int(rng.integers(0, 2049 - written_tris)) if written_tris < 2048 else 0
            for t in range(written_tris, written_tris + extra):
                a, b, c = rand_tri()
                s.tri(t, a, b, c, top=int(rng.integers(0, 4)))
            written_tris += extra
            s.num_tris(int(rng.integers(0, written_tris + 1)))
        s.run(ctrl)
    return s


def simulate(scene):
    import zgpu_model as zm
    gpu = zm.ZGPU(strict=True)
    out = []
    for raw in scene.lines:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        tok = line.split()
        if tok[0] == "W":
            gpu.write(int(tok[1], 16), int(tok[2], 16))
        else:
            out.append(gpu.run(int(tok[1], 16)))
    return out


def gen_fuzz(i):
    rng = np.random.default_rng(0x5A47 * 1000 + i)
    for attempt in range(40):
        s = build_fuzz(i, rng)
        st = simulate(s)
        # Keep RTL simulation time bounded, and make every scene draw something
        # (directed tests already cover the all-rejected cases).
        lively = st[0]["tris_drawn"] > 0 and sum(x["pix_written"] for x in st) > 0
        if max(x["pix_tested"] for x in st) <= PIX_BUDGET and lively:
            s.covers = ("random fuzz: %d run(s); %s" % (len(st), "; ".join(
                "d%d c%d r%d t%d w%d" % (x["tris_drawn"], x["tris_culled"], x["tris_rejected"],
                                         x["pix_tested"], x["pix_written"]) for x in st)))
            s.lines[1] = "# covers: " + s.covers
            return s
    raise RuntimeError("fuzz %d: could not meet the pixel budget" % i)


# ---------------------------------------------------------------------------
# Demo animation.
# ---------------------------------------------------------------------------

DEMO_FRAMES = 72


def demo_geometry():
    """Two interlocked tori and an orbiting icosphere, in one model space."""
    meshes = []
    pa, na, ta = torus_mesh(1.0, 0.30, 28, 12)              # torus A in the XY plane
    pa = pa + np.array([-0.5, 0, 0])
    meshes.append((pa, na, ta, (255, 128, 24)))              # orange
    pb, nb, tb = torus_mesh(1.0, 0.30, 28, 12)               # torus B in the XZ plane
    rx = rot_x(math.pi / 2)[:3, :3]
    pb = pb @ rx.T + np.array([0.5, 0, 0])
    nb = nb @ rx.T
    meshes.append((pb, nb, tb, (24, 196, 255)))              # cyan
    ps, ns, ts = icosphere(0.40, 2)
    ps = ps + np.array([0.0, 0.0, 2.0])
    meshes.append((ps, ns, ts, (236, 48, 160)))              # magenta
    pos, nrm, cols, tris = [], [], [], []
    for p, n, t, col in meshes:
        base = len(pos)
        pos += list(p)
        nrm += list(n)
        cols += [col] * len(p)
        tris += [(a + base, b + base, c + base) for (a, b, c) in t]
    return np.array(pos), np.array(nrm), cols, tris


DEMO_CAM = dict(fovy=31.0, near=3.0, far=11.0, eye=(0.0, 2.1, 6.6), target=(0.0, -0.05, 0.0))
DEMO_LIGHT = np.array([-0.45, 0.70, 0.55])
DEMO_AMBIENT = 80
DEMO_CLEAR = rgb565((12, 14, 30))


def demo_matrices(f):
    theta = math.radians(5.0 * f)
    model = rot_y(theta) @ rot_z(math.radians(18)) @ rot_x(math.radians(-12))
    view = look_at(DEMO_CAM["eye"], DEMO_CAM["target"])
    proj = perspective(DEMO_CAM["fovy"], 4 / 3, DEMO_CAM["near"], DEMO_CAM["far"])
    mv = view @ model
    return proj @ mv, mv


def gen_demo(f, geom):
    pos, nrm, cols, tris = geom
    assert len(pos) <= 1024 and len(tris) <= 2048
    m, mv = demo_matrices(f)
    s = Scene("demo_f%03d" % f, "demo animation frame %d of %d (rotation %d degrees)" % (f, DEMO_FRAMES, 5 * f),
              """Two interlocked tori and an orbiting icosphere, perspective camera, one light.
              Stands alone: every register and memory word used is written, then RUN 1.""")
    light = DEMO_LIGHT / np.linalg.norm(DEMO_LIGHT)
    s.setup(len(tris), len(pos), clear=DEMO_CLEAR, ambient=DEMO_AMBIENT, mvp=q_mvp(m),
            nmat=q_n(mv[:3, :3]), light=q_vec14(light))
    for v in range(len(pos)):
        s.vert(v, q_pos(pos[v]), tuple(q_vec14(nrm[v])), cols[v])
    for t, (a, b, c) in enumerate(tris):
        s.tri(t, a, b, c)
    s.run(1, tris_rejected=0)
    return s


# ---------------------------------------------------------------------------
# README and main.
# ---------------------------------------------------------------------------

README_HEAD = """# zgpu test scenes

Generated by `scenes/gen_scenes.py` into `scenes/out/` (the folder is not kept in git).
Run `python3 scenes/gen_scenes.py` to make them again. The output is deterministic.

## File format

Each file follows SPEC.md section 6. The generator keeps to a narrow form so any parser works:

- `W <offset> <data>`: offset as 5 lowercase hex digits, data as 8 lowercase hex digits, no `0x`.
- `RUN <ctrl>`: ctrl as one hex digit (1 or 3).
- Comments are whole lines that start with `#`. There are no blank lines and no trailing comments.
- Lines `# EXPECT`, `# EXPECT_PIX` and `# EXPECT_FB_EQUAL` are expectations derived from SPEC.md. They are
  comments, so a testbench ignores them. `model/selfcheck.py` checks the model against them.
- Every file stands alone. Each register that a run uses is written in the file, and the first RUN
  clears (ctrl 1). SPEC.md does not define reset values, so no scene depends on them.

## Directed tests

| Scene | Runs | What it covers |
|---|---|---|
"""


def write_readme(path, directed, fuzz, demo_info):
    lines = [README_HEAD.rstrip("\n")]
    for s in directed:
        lines.append("| `%s` | %d | %s |" % (s.name, s.nruns, s.covers))
    lines.append("")
    lines.append("Details for each directed test (the reasoning behind its EXPECT lines) are in the comment")
    lines.append("header of its scene file.")
    lines.append("")
    lines.append("## Fuzz scenes")
    lines.append("")
    lines.append("`f_000` to `f_029`, seeded (seed 0x5A47 * 1000 + n). Random valid and invalid vertices,")
    lines.append("perspective and orthographic matrices (some scaled up to large entries, some scaled down,")
    lines.append("some with raw random 32-bit entries), random normals, lights, colours, ambient (0 to 511) and")
    lines.append("clear colour, both windings, repeated indices, random unused bits, and 1 to 3 runs with")
    lines.append("random NO_CLEAR. Each run is kept under %d tested pixels. Counters per run" % PIX_BUDGET)
    lines.append("(d drawn, c culled, r rejected, t tested, w written):")
    lines.append("")
    lines.append("| Scene | Runs and counters |")
    lines.append("|---|---|")
    for s in fuzz:
        lines.append("| `%s` | %s |" % (s.name, s.covers.replace("random fuzz: ", "")))
    lines.append("")
    lines.append("## Demo animation")
    lines.append("")
    lines.append(demo_info)
    lines.append("")
    with open(path, "w") as f:
        f.write("\n".join(lines))


def main(argv):
    outdir = os.path.join(HERE, "out")
    only = None
    i = 0
    while i < len(argv):
        if argv[i] == "--only":
            i += 1
            only = argv[i]
        elif argv[i] == "--outdir":
            i += 1
            outdir = argv[i]
        i += 1
    os.makedirs(outdir, exist_ok=True)
    directed, fuzz = [], []
    if only in (None, "t"):
        for fn in DIRECTED:
            s = fn()
            s.save(outdir)
            directed.append(s)
            print("wrote %s (%d runs)" % (s.name, s.nruns))
    if only in (None, "f"):
        for k in range(30):
            s = gen_fuzz(k)
            s.save(outdir)
            fuzz.append(s)
            print("wrote %s: %s" % (s.name, s.covers))
    geom = demo_geometry()
    demo_info = ("`demo_f000` to `demo_f%03d`: %d frames, one full turn at 5 degrees per frame. Two interlocked "
                 "tori (orange and cyan, 28 x 12 segments each) and an orbiting icosphere (magenta, 2 "
                 "subdivisions): %d vertices, %d triangles per frame. Perspective camera (fov %.0f degrees, near "
                 "%.1f, far %.1f), light toward upper left front in view space, AMBIENT %d, clear colour %04x. "
                 "Closed meshes are wound so front faces have A > 0. Every frame file stands alone."
                 % (DEMO_FRAMES - 1, DEMO_FRAMES, len(geom[0]), len(geom[3]), DEMO_CAM["fovy"],
                    DEMO_CAM["near"], DEMO_CAM["far"], DEMO_AMBIENT, DEMO_CLEAR))
    if only in (None, "demo"):
        for f in range(DEMO_FRAMES):
            gen_demo(f, geom).save(outdir)
        print("wrote %d demo frames" % DEMO_FRAMES)
    if only is None:
        write_readme(os.path.join(HERE, "README.md"), directed, fuzz, demo_info)
        print("wrote scenes/README.md")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
