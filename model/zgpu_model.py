#!/usr/bin/env python3
"""zgpu bit-exact reference model.

Implements SPEC.md v1.0 sections 1 to 4 (register file, memories, one run,
vertex function, triangle function) and the scene runner of section 6.
It follows SPEC.md only and shares no code with rtl/.

Usage:
  python3 model/zgpu_model.py <scene_file> <out_prefix> [options]
      Runs one scene file. After each RUN n it writes <out_prefix>_<n>.fb and
      <out_prefix>_<n>.json ("cycles": null).
  python3 model/zgpu_model.py --all <scene_dir> <out_dir> [options] [--jobs N]
      Runs every *.scene in scene_dir; prefix is out_dir/<scene name>.
  python3 model/zgpu_model.py --selftest
      Runs the worked cases in model/selfcheck.py (quick part only).

Options:
  --check     debug assertions: w0 + w1 + w2 == A on every box pixel, and every
              integer bound that the numpy path relies on.
  --scalar    pure Python integer rasteriser (no numpy). Slow. For cross-checks.
  --lenient   allow use of state that the scene never wrote (reads as 0).
              Default is strict: such a scene is an error, because SPEC.md does
              not define reset values.
  --trace F   write a per-triangle trace (one JSON object per RUN) to file F.

Exactness: vertex math uses Python ints (unbounded). The per-pixel raster uses
numpy int64. Every vectorised step carries its bound in a comment; the bounds
are also asserted at run time with --check.
"""

import json
import os
import sys

import numpy as np

W = 320
H = 240
NPIX = W * H
ID_VALUE = 0x5A475055
MASK32 = 0xFFFFFFFF

# Register offsets (SPEC section 1).
REG_CTRL = 0x00000
REG_STATUS = 0x00004
REG_NUM_TRIS = 0x00008
REG_CLEAR = 0x0000C
REG_AMBIENT = 0x00010
REG_CYCLES = 0x00014
REG_STAT_DRAWN = 0x00018
REG_STAT_CULLED = 0x0001C
REG_STAT_REJECTED = 0x00020
REG_STAT_PIX_TESTED = 0x00024
REG_STAT_PIX_WRITTEN = 0x00028
REG_ID = 0x0002C
REG_NUM_VERTS = 0x00030
MVP_BASE = 0x00040      # 16 words
NMAT_BASE = 0x00080     # 9 words
LIGHT_BASE = 0x000A4    # 3 words
VMEM_BASE = 0x04000     # 4096 words (1024 vertices x 4)
VMEM_END = 0x08000
IMEM_BASE = 0x08000     # 2048 words
IMEM_END = 0x0A000
FB_BASE = 0x80000
FB_END = 0x100000

STAT_KEYS = ("tris_drawn", "tris_culled", "tris_rejected", "pix_tested", "pix_written")

# Lookup table for the .fb writer.
_HEX4 = None


def _hex4_table():
    global _HEX4
    if _HEX4 is None:
        _HEX4 = ["%04x" % i for i in range(65536)]
    return _HEX4


class ModelError(Exception):
    """A scene breaks a host rule of SPEC.md or uses undefined state."""


def sext16(v):
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


def sext32(v):
    v &= MASK32
    return v - 0x100000000 if v & 0x80000000 else v


def rgb565(r, g, b):
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)


# ---------------------------------------------------------------------------
# Section 3: vertex function. Pure Python ints, exact.
# ---------------------------------------------------------------------------

INVALID_REASONS = {
    "a": "clip coordinate outside [-2^31, 2^31-1]",
    "b": "cw < 4096",
    "c": "nx_ or ny_ outside [-2^20, 2^20-1]",
    "d": "nz_ outside [-65536, 65536]",
    "e": "sx or sy outside [-16384, 16383] (guard band)",
}


def vertex_function(words, M, N, L, ambient):
    """Return the post-transform record of one vertex.

    words: the 4 vertex words. M: 16 signed ints (Q16.16, row-major).
    N: 9 signed ints (Q2.14, row-major). L: 3 signed ints (Q2.14).
    ambient: the AMBIENT register value ([8:0]).

    Returns dict with keys valid, reason, sx, sy, z16, lr, lg, lb and the
    intermediate values (clip, ndc) for tracing.
    """
    w0, w1, w2, w3 = words
    px = sext16(w0)
    py = sext16(w0 >> 16)
    pz = sext16(w1)
    nx = sext16(w1 >> 16)
    ny = sext16(w2)
    nz = sext16(w2 >> 16)
    r = (w3 >> 16) & 0xFF
    g = (w3 >> 8) & 0xFF
    b = w3 & 0xFF

    # 3.1 Position
    p = (px, py, pz, 4096)
    clip = [(M[4 * k + 0] * p[0] + M[4 * k + 1] * p[1] + M[4 * k + 2] * p[2]
             + M[4 * k + 3] * p[3]) >> 12 for k in range(4)]
    cx, cy, cz, cw = clip
    rec = {"valid": False, "reason": None, "sx": 0, "sy": 0, "z16": 0,
           "clip": clip, "ndc": None}
    reason = None
    if not all(-(1 << 31) <= c <= (1 << 31) - 1 for c in clip):
        reason = "a"
    elif cw < 4096:
        reason = "b"
    else:
        inv_w = (1 << 40) // cw                  # cw > 0: plain floor division
        nx_ = (cx * inv_w) >> 24
        ny_ = (cy * inv_w) >> 24
        nz_ = (cz * inv_w) >> 24
        rec["ndc"] = (nx_, ny_, nz_)
        if not (-(1 << 20) <= nx_ <= (1 << 20) - 1 and -(1 << 20) <= ny_ <= (1 << 20) - 1):
            reason = "c"
        elif not (-65536 <= nz_ <= 65536):
            reason = "d"
        else:
            sx = ((nx_ + 65536) * 2560) >> 16
            sy = ((65536 - ny_) * 1920) >> 16
            z16 = min((nz_ + 65536) >> 1, 65535)
            if not (-16384 <= sx <= 16383 and -16384 <= sy <= 16383):
                reason = "e"
            else:
                rec["sx"] = sx
                rec["sy"] = sy
                rec["z16"] = z16
    rec["reason"] = reason
    rec["valid"] = reason is None

    # 3.2 Lighting (computed for every vertex)
    AMB = min(ambient, 256)
    n = (nx, ny, nz)
    np_ = [(N[3 * k + 0] * n[0] + N[3 * k + 1] * n[1] + N[3 * k + 2] * n[2]) >> 14
           for k in range(3)]
    dot = (np_[0] * L[0] + np_[1] * L[1] + np_[2] * L[2]) >> 14
    I = min(max(dot, 0), 16384)
    k = AMB * 16384 + (256 - AMB) * I            # 0 .. 2^22
    rec["lr"] = min(255, (r * k) >> 22)
    rec["lg"] = min(255, (g * k) >> 22)
    rec["lb"] = min(255, (b * k) >> 22)
    rec["light"] = (np_, dot, I, k)
    return rec


def edge(ax, ay, bx, by, px, py):
    """E(a, b, p) of SPEC 4.2."""
    return (bx - ax) * (py - ay) - (by - ay) * (px - ax)


# ---------------------------------------------------------------------------
# The GPU state and one run (sections 1, 2, 4).
# ---------------------------------------------------------------------------

class ZGPU:
    def __init__(self, strict=True, check=False, scalar=False, trace=False):
        self.strict = strict
        self.check = check
        self.scalar = scalar
        self.trace_on = trace
        self.num_tris = 0
        self.clear_color = 0
        self.ambient = 0
        self.num_verts = 0
        self.mvp = [0] * 16
        self.nmat = [0] * 9
        self.light = [0] * 3
        self.vmem = [0] * 4096
        self.imem = [0] * 2048
        self.colour = np.zeros(NPIX, dtype=np.int64)
        self.depth = np.zeros(NPIX, dtype=np.int64)
        self.stats = {k: 0 for k in STAT_KEYS}
        self.status = 0
        self.runs = 0
        # Tracking of written state (strict mode).
        self.reg_written = set()
        self.vmem_written = bytearray(4096)
        self.imem_written = bytearray(2048)
        self.fb_defined = False
        self.records = []
        self.trace = []

    # -- AXI write (section 1) --------------------------------------------
    def write(self, offset, data):
        if offset < 0 or offset >= 0x100000:
            raise ModelError("offset 0x%x outside the 1 MB window" % offset)
        if offset & 3:
            raise ModelError("offset 0x%x is not word aligned" % offset)
        if data < 0 or data > MASK32:
            raise ModelError("data 0x%x does not fit 32 bits" % data)
        if offset == REG_CTRL:
            if data & 1:
                raise ModelError("START written with W; scene files must use RUN")
            return                                   # CTRL write without START: no effect
        if offset == REG_NUM_TRIS:
            self.num_tris = data & 0xFFF
            self.reg_written.add("NUM_TRIS")
        elif offset == REG_CLEAR:
            self.clear_color = data & 0xFFFF
            self.reg_written.add("CLEAR_COLOR")
        elif offset == REG_AMBIENT:
            self.ambient = data & 0x1FF
            self.reg_written.add("AMBIENT")
        elif offset == REG_NUM_VERTS:
            self.num_verts = data & 0x7FF
            self.reg_written.add("NUM_VERTS")
        elif MVP_BASE <= offset < MVP_BASE + 64:
            k = (offset - MVP_BASE) >> 2
            self.mvp[k] = sext32(data)
            self.reg_written.add("MVP%d" % k)
        elif NMAT_BASE <= offset < NMAT_BASE + 36:
            k = (offset - NMAT_BASE) >> 2
            self.nmat[k] = sext16(data)
            self.reg_written.add("NMAT%d" % k)
        elif LIGHT_BASE <= offset < LIGHT_BASE + 12:
            k = (offset - LIGHT_BASE) >> 2
            self.light[k] = sext16(data)
            self.reg_written.add("LIGHT%d" % k)
        elif VMEM_BASE <= offset < VMEM_END:
            a = (offset - VMEM_BASE) >> 2
            self.vmem[a] = data
            self.vmem_written[a] = 1
        elif IMEM_BASE <= offset < IMEM_END:
            a = (offset - IMEM_BASE) >> 2
            self.imem[a] = data
            self.imem_written[a] = 1
        # Everything else (STATUS, CYCLES, STAT_*, ID, framebuffer, unmapped)
        # is read-only or unmapped: the write is ignored.

    # -- AXI read (for completeness; the scene runner does not need it) ---
    def read(self, offset):
        if offset == REG_STATUS:
            return self.status
        if offset == REG_NUM_TRIS:
            return self.num_tris
        if offset == REG_CLEAR:
            return self.clear_color
        if offset == REG_AMBIENT:
            return self.ambient
        if offset == REG_CYCLES:
            return 0
        if offset == REG_STAT_DRAWN:
            return self.stats["tris_drawn"]
        if offset == REG_STAT_CULLED:
            return self.stats["tris_culled"]
        if offset == REG_STAT_REJECTED:
            return self.stats["tris_rejected"]
        if offset == REG_STAT_PIX_TESTED:
            return self.stats["pix_tested"]
        if offset == REG_STAT_PIX_WRITTEN:
            return self.stats["pix_written"]
        if offset == REG_ID:
            return ID_VALUE
        if offset == REG_NUM_VERTS:
            return self.num_verts
        if MVP_BASE <= offset < MVP_BASE + 64:
            return self.mvp[(offset - MVP_BASE) >> 2] & MASK32
        if NMAT_BASE <= offset < NMAT_BASE + 36:
            return self.nmat[(offset - NMAT_BASE) >> 2] & MASK32
        if LIGHT_BASE <= offset < LIGHT_BASE + 12:
            return self.light[(offset - LIGHT_BASE) >> 2] & MASK32
        if FB_BASE <= offset < FB_BASE + 4 * NPIX:
            return int(self.colour[(offset - FB_BASE) >> 2])
        return 0

    # -- one run (section 2) ----------------------------------------------
    def _strict_checks(self, no_clear):
        need = ["NUM_TRIS", "NUM_VERTS", "AMBIENT"]
        need += ["MVP%d" % k for k in range(16)]
        need += ["NMAT%d" % k for k in range(9)]
        need += ["LIGHT%d" % k for k in range(3)]
        if not no_clear:
            need.append("CLEAR_COLOR")
        missing = [n for n in need if n not in self.reg_written]
        if missing:
            raise ModelError("RUN uses registers never written: " + ", ".join(missing))
        if no_clear and not self.fb_defined:
            raise ModelError("RUN with NO_CLEAR before any clearing RUN: framebuffer undefined")

    def run(self, ctrl):
        if not ctrl & 1:
            raise ModelError("RUN ctrl must have bit0 = 1")
        no_clear = (ctrl >> 1) & 1
        if self.strict:
            self._strict_checks(no_clear)
        if self.num_tris > 2048:
            raise ModelError("NUM_TRIS %d above 2048" % self.num_tris)
        if self.num_verts > 1024:
            raise ModelError("NUM_VERTS %d above 1024" % self.num_verts)

        # 1. counters
        self.status = 1
        self.stats = {k: 0 for k in STAT_KEYS}
        self.trace = []
        # 2. clear pass
        if not no_clear:
            self.colour[:] = self.clear_color
            self.depth[:] = 0xFFFF
            self.fb_defined = True
        # 3. vertex pass
        M, N, L, amb = self.mvp, self.nmat, self.light, self.ambient
        self.records = [vertex_function(self.vmem[4 * v:4 * v + 4], M, N, L, amb)
                        for v in range(self.num_verts)]
        # 4. triangle pass
        for t in range(self.num_tris):
            if self.strict and not self.imem_written[t]:
                raise ModelError("triangle %d: index word never written" % t)
            word = self.imem[t]
            idx = (word & 0x3FF, (word >> 10) & 0x3FF, (word >> 20) & 0x3FF)
            for i in idx:
                if i >= self.num_verts:
                    raise ModelError("triangle %d uses vertex %d >= NUM_VERTS %d"
                                     % (t, i, self.num_verts))
                if self.strict and not all(self.vmem_written[4 * i:4 * i + 4]):
                    raise ModelError("triangle %d uses vertex %d that was never fully written"
                                     % (t, i))
            self._triangle(t, idx)
        # 5. done
        self.status = 2
        self.runs += 1
        return dict(self.stats)

    # -- section 4 ----------------------------------------------------------
    def _triangle(self, t, idx):
        V0, V1, V2 = (self.records[i] for i in idx)
        tr = {"t": t, "idx": list(idx)} if self.trace_on else None
        # 4.1 rejection
        if not (V0["valid"] and V1["valid"] and V2["valid"]):
            self.stats["tris_rejected"] += 1
            if tr is not None:
                tr["status"] = "rejected"
                tr["reasons"] = [V["reason"] for V in (V0, V1, V2)]
                self.trace.append(tr)
            return
        x0, y0 = V0["sx"], V0["sy"]
        x1, y1 = V1["sx"], V1["sy"]
        x2, y2 = V2["sx"], V2["sy"]
        # 4.2 area and cull
        A = edge(x0, y0, x1, y1, x2, y2)
        if A <= 0:
            self.stats["tris_culled"] += 1
            if tr is not None:
                tr["status"] = "culled"
                tr["A"] = A
                self.trace.append(tr)
            return
        # 4.3
        self.stats["tris_drawn"] += 1
        # 4.4 normaliser
        sh = max(0, A.bit_length() - 18)
        Ap = A >> sh
        inv_a = (1 << 34) // Ap
        # 4.5 bounding box (arithmetic shifts)
        bx0 = max(0, min(x0, x1, x2) >> 4)
        bx1 = min(W - 1, max(x0, x1, x2) >> 4)
        by0 = max(0, min(y0, y1, y2) >> 4)
        by1 = min(H - 1, max(y0, y1, y2) >> 4)
        if tr is not None:
            tr.update({"status": "drawn", "A": A, "sh": sh, "inv_a": inv_a,
                       "box": [bx0, bx1, by0, by1]})
        if bx0 > bx1 or by0 > by1:
            if tr is not None:
                tr["written"] = 0
                self.trace.append(tr)
            return
        self.stats["pix_tested"] += (bx1 - bx0 + 1) * (by1 - by0 + 1)
        before = self.stats["pix_written"]
        if self.scalar:
            self._raster_scalar(V0, V1, V2, A, sh, inv_a, bx0, bx1, by0, by1)
        else:
            self._raster_numpy(V0, V1, V2, A, sh, inv_a, bx0, bx1, by0, by1)
        if tr is not None:
            tr["written"] = self.stats["pix_written"] - before
            self.trace.append(tr)

    def _raster_scalar(self, V0, V1, V2, A, sh, inv_a, bx0, bx1, by0, by1):
        x0, y0, x1, y1, x2, y2 = V0["sx"], V0["sy"], V1["sx"], V1["sy"], V2["sx"], V2["sy"]
        z0, z1, z2 = V0["z16"], V1["z16"], V2["z16"]
        cols = [(V0["lr"], V1["lr"], V2["lr"]), (V0["lg"], V1["lg"], V2["lg"]),
                (V0["lb"], V1["lb"], V2["lb"])]
        colour, depth, check = self.colour, self.depth, self.check
        written = 0
        for py in range(by0, by1 + 1):
            Py = 16 * py + 8
            for px in range(bx0, bx1 + 1):
                Px = 16 * px + 8
                w0 = edge(x1, y1, x2, y2, Px, Py)
                w1 = edge(x2, y2, x0, y0, Px, Py)
                w2 = edge(x0, y0, x1, y1, Px, Py)
                if check:
                    assert w0 + w1 + w2 == A, "w sum != A"
                if w0 < 0 or w1 < 0 or w2 < 0:
                    continue
                b0 = ((w0 >> sh) * inv_a) >> 18
                b1 = ((w1 >> sh) * inv_a) >> 18
                b2 = ((w2 >> sh) * inv_a) >> 18
                if check:
                    assert 0 <= b0 <= 65536 and 0 <= b1 <= 65536 and 0 <= b2 <= 65536
                z = min(max((b0 * z0 + b1 * z1 + b2 * z2) >> 16, 0), 65535)
                c = [min(max((b0 * c0 + b1 * c1 + b2 * c2) >> 16, 0), 255)
                     for (c0, c1, c2) in cols]
                i = py * W + px
                if z < depth[i]:
                    depth[i] = z
                    colour[i] = rgb565(c[0], c[1], c[2])
                    written += 1
        self.stats["pix_written"] += written

    def _raster_numpy(self, V0, V1, V2, A, sh, inv_a, bx0, bx1, by0, by1):
        # All vertex screen coordinates are in [-16384, 16383] (check (e)), so
        # every coordinate difference b - a is in [-32767, 32767].
        x0, y0, x1, y1, x2, y2 = V0["sx"], V0["sy"], V1["sx"], V1["sy"], V2["sx"], V2["sy"]
        pxs = np.arange(bx0, bx1 + 1, dtype=np.int64)            # [0, 319]
        pys = np.arange(by0, by1 + 1, dtype=np.int64)            # [0, 239]
        PX = pxs * 16 + 8                                        # [8, 5112]
        PY = (pys * 16 + 8)[:, None]                             # [8, 3832]
        # Edge functions. |b - a| <= 32767; |P - a| <= 5112 + 16384 = 21496.
        # Each product |.| <= 32767 * 21496 < 2^30, so |w| < 2^31. Fits int64.
        w0 = (x2 - x1) * (PY - y1) - (y2 - y1) * (PX - x1)
        w1 = (x0 - x2) * (PY - y2) - (y0 - y2) * (PX - x2)
        w2 = (x1 - x0) * (PY - y0) - (y1 - y0) * (PX - x0)
        if self.check:
            assert np.all(w0 + w1 + w2 == A), "w0 + w1 + w2 != A"
            for w in (w0, w1, w2):
                assert int(np.abs(w).max()) < (1 << 31)
        inside = (w0 >= 0) & (w1 >= 0) & (w2 >= 0)
        iy, ix = np.nonzero(inside)
        if iy.size == 0:
            return
        a0 = w0[iy, ix]
        a1 = w1[iy, ix]
        a2 = w2[iy, ix]
        # Inside pixels only: 0 <= w_i and w0 + w1 + w2 = A, so 0 <= w_i <= A.
        # Then (w_i >> sh) <= (A >> sh) = A' < 2^18 and inv_a = floor(2^34 / A'),
        # so (w_i >> sh) * inv_a <= A' * inv_a <= 2^34. Fits int64.
        s0 = (a0 >> sh) * inv_a
        s1 = (a1 >> sh) * inv_a
        s2 = (a2 >> sh) * inv_a
        if self.check:
            for s in (s0, s1, s2):
                assert int(s.min()) >= 0 and int(s.max()) <= (1 << 34)
        b0 = s0 >> 18                                            # [0, 65536]
        b1 = s1 >> 18
        b2 = s2 >> 18
        # b_i <= 65536, z16 <= 65535, colour <= 255: each sum < 3 * 2^32 < 2^34.
        z = (b0 * V0["z16"] + b1 * V1["z16"] + b2 * V2["z16"]) >> 16
        np.clip(z, 0, 65535, out=z)
        r = (b0 * V0["lr"] + b1 * V1["lr"] + b2 * V2["lr"]) >> 16
        g = (b0 * V0["lg"] + b1 * V1["lg"] + b2 * V2["lg"]) >> 16
        b = (b0 * V0["lb"] + b1 * V1["lb"] + b2 * V2["lb"]) >> 16
        np.clip(r, 0, 255, out=r)
        np.clip(g, 0, 255, out=g)
        np.clip(b, 0, 255, out=b)
        if self.check:
            assert int(b0.max()) <= 65536 and int(b1.max()) <= 65536 and int(b2.max()) <= 65536
        # Pixel indices inside one triangle are unique, so the depth test of
        # this triangle is independent per pixel and can be vectorised.
        idx = pys[iy] * W + pxs[ix]
        m = z < self.depth[idx]
        sel = idx[m]
        self.depth[sel] = z[m]
        self.colour[sel] = ((r[m] >> 3) << 11) | ((g[m] >> 2) << 5) | (b[m] >> 3)
        self.stats["pix_written"] += int(m.sum())

    # -- outputs (section 6) ------------------------------------------------
    def fb_text(self):
        tab = _hex4_table()
        return "\n".join([tab[v] for v in self.colour.tolist()]) + "\n"

    def stats_json(self):
        d = {k: self.stats[k] for k in STAT_KEYS}
        d["cycles"] = None
        return json.dumps(d) + "\n"


# ---------------------------------------------------------------------------
# Scene runner (section 6).
# ---------------------------------------------------------------------------

def parse_scene(path):
    """Yield (lineno, cmd, args) for each command line of a scene file."""
    with open(path, "r") as f:
        for lineno, raw in enumerate(f, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            tok = line.split()
            if tok[0] == "W" and len(tok) == 3:
                yield lineno, "W", (int(tok[1], 16), int(tok[2], 16))
            elif tok[0] == "RUN" and len(tok) == 2:
                yield lineno, "RUN", (int(tok[1], 16),)
            else:
                raise ModelError("%s:%d: cannot parse %r" % (path, lineno, raw.rstrip("\n")))


def run_scene(path, out_prefix, strict=True, check=False, scalar=False, trace_path=None,
              write_outputs=True):
    """Run one scene file. Returns the list of per-run stats dicts."""
    gpu = ZGPU(strict=strict, check=check, scalar=scalar, trace=trace_path is not None)
    results = []
    traces = []
    n = 0
    for lineno, cmd, args in parse_scene(path):
        try:
            if cmd == "W":
                gpu.write(args[0], args[1])
            else:
                st = gpu.run(args[0])
                results.append(st)
                if write_outputs:
                    with open("%s_%d.fb" % (out_prefix, n), "w") as f:
                        f.write(gpu.fb_text())
                    with open("%s_%d.json" % (out_prefix, n), "w") as f:
                        f.write(gpu.stats_json())
                if trace_path is not None:
                    traces.append({"run": n, "stats": st, "triangles": gpu.trace})
                n += 1
        except ModelError as e:
            raise ModelError("%s:%d: %s" % (path, lineno, e))
    if trace_path is not None:
        with open(trace_path, "w") as f:
            for tr in traces:
                f.write(json.dumps(tr) + "\n")
    return results


def _run_one(job):
    path, prefix, strict, check, scalar = job
    try:
        res = run_scene(path, prefix, strict=strict, check=check, scalar=scalar)
        return path, res, None
    except Exception as e:                        # report, do not hide
        return path, None, "%s: %s" % (type(e).__name__, e)


def run_all(scene_dir, out_dir, strict=True, check=False, scalar=False, jobs=None):
    import multiprocessing as mp
    os.makedirs(out_dir, exist_ok=True)
    names = sorted(n for n in os.listdir(scene_dir) if n.endswith(".scene"))
    work = [(os.path.join(scene_dir, n), os.path.join(out_dir, n[:-6]), strict, check, scalar)
            for n in names]
    jobs = jobs or min(len(work), max(1, (os.cpu_count() or 2) - 4)) or 1
    errors = 0
    with mp.Pool(jobs) as pool:
        for path, res, err in pool.imap(_run_one, work):
            name = os.path.basename(path)[:-6]
            if err:
                errors += 1
                print("ERROR %s %s" % (name, err))
            else:
                print("%-28s runs=%d %s" % (name, len(res), " | ".join(
                    "d%d c%d r%d t%d w%d" % tuple(s[k] for k in STAT_KEYS) for s in res)))
    return errors


def main(argv):
    opts = {"strict": True, "check": False, "scalar": False}
    trace = None
    jobs = None
    args = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--check":
            opts["check"] = True
        elif a == "--scalar":
            opts["scalar"] = True
        elif a == "--lenient":
            opts["strict"] = False
        elif a == "--trace":
            i += 1
            trace = argv[i]
        elif a == "--jobs":
            i += 1
            jobs = int(argv[i])
        else:
            args.append(a)
        i += 1
    if args and args[0] == "--selftest":
        here = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, here)
        import selfcheck
        return selfcheck.worked_cases(verbose=True)
    if args and args[0] == "--all":
        if len(args) != 3:
            print(__doc__)
            return 2
        return 1 if run_all(args[1], args[2], jobs=jobs, **opts) else 0
    if len(args) != 2:
        print(__doc__)
        return 2
    d = os.path.dirname(args[1])
    if d:
        os.makedirs(d, exist_ok=True)
    try:
        res = run_scene(args[0], args[1], trace_path=trace, **opts)
    except ModelError as e:
        print("zgpu_model: error: %s" % e, file=sys.stderr)
        return 1
    for n, st in enumerate(res):
        print("run %d: %s" % (n, json.dumps(st)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
