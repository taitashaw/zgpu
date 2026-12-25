#!/usr/bin/env python3
"""Self-checks of the zgpu model.

Usage: python3 model/selfcheck.py [worked|expect|scalar|winding|demo|all] [--jobs N]

  worked   worked cases from SPEC.md (each number is derived in the comments)
  expect   run every scene in scenes/out with --check (w0 + w1 + w2 == A on every box pixel and
           every int64 bound asserted) into build/model_out, then check every EXPECT, EXPECT_PIX
           and EXPECT_FB_EQUAL line of the scene files against the output files
  scalar   run every directed and fuzz scene again with the pure Python rasteriser into
           build/model_scalar and compare with build/model_out (numpy path) bit for bit
  winding  for every demo frame, compare the model's cull decision per triangle with a float
           facing test (normal toward the eye); report mismatches (expected only at silhouettes)
  demo     render the demo frames (model output) to PNG under build/model_demo, plus a GIF
           and an MP4 (1280x960) of the 72 frames
"""

import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import zgpu_model as zm          # noqa: E402
import compare                   # noqa: E402

SCENES = os.path.join(ROOT, "scenes", "out")
OUT = os.path.join(ROOT, "build", "model_out")
OUT_SCALAR = os.path.join(ROOT, "build", "model_scalar")
DEMO_OUT = os.path.join(ROOT, "build", "model_demo")


def vw(x, y, z, nx, ny, nz, r, g, b):
    return [(x & 0xFFFF) | ((y & 0xFFFF) << 16), (z & 0xFFFF) | ((nx & 0xFFFF) << 16),
            (ny & 0xFFFF) | ((nz & 0xFFFF) << 16), (r << 16) | (g << 8) | b]


IDENT = [65536, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 65536, 0, 0, 0, 0, 65536]
NID = [16384, 0, 0, 0, 16384, 0, 0, 0, 16384]


def _gpu_with(verts, tris, ambient=256, clear=0, light=(0, 0, 16384)):
    g = zm.ZGPU(strict=True, check=True, trace=True)
    g.write(0x08, len(tris))
    g.write(0x30, len(verts))
    g.write(0x0C, clear)
    g.write(0x10, ambient)
    for k, v in enumerate(IDENT):
        g.write(0x40 + 4 * k, v & 0xFFFFFFFF)
    for k, v in enumerate(NID):
        g.write(0x80 + 4 * k, v & 0xFFFF)
    for k, v in enumerate(light):
        g.write(0xA4 + 4 * k, v & 0xFFFF)
    for i, words in enumerate(verts):
        for k, wd in enumerate(words):
            g.write(0x4000 + 16 * i + 4 * k, wd)
    for t, (a, b, c) in enumerate(tris):
        g.write(0x8000 + 4 * t, a | (b << 10) | (c << 20))
    return g


def worked_cases(verbose=True):
    """Worked cases. Every expected number below is derived from SPEC.md, not from the model."""
    n = 0

    # Case 1: vertex function. MVP = identity, p = (2048, -1024, 0) = (0.5, -0.25, 0).
    #   clip = (32768, -16384, 0, 65536); inv_w = 2^40 / 65536 = 2^24; ndc = (32768, -16384, 0)
    #   sx = (98304 * 2560) >> 16 = 3840; sy = (81920 * 1920) >> 16 = 2400; z16 = 65536 >> 1 = 32768.
    #   Lighting: n = (0,0,16384), N = I, L = (0, 11585, 11585): n' = (0,0,16384), dot = 11585.
    #   AMB 64: k = 64*16384 + 192*11585 = 1048576 + 2224320 = 3272896.
    #   r = 200 -> 654579200 >> 22 = 156; g = 255 -> 834588480 >> 22 = 198; b = 10 -> 32728960 >> 22 = 7.
    rec = zm.vertex_function(vw(2048, -1024, 0, 0, 0, 16384, 200, 255, 10), IDENT, NID, [0, 11585, 11585], 64)
    assert rec["clip"] == [32768, -16384, 0, 65536], rec["clip"]
    assert rec["ndc"] == (32768, -16384, 0)
    assert rec["valid"] and (rec["sx"], rec["sy"], rec["z16"]) == (3840, 2400, 32768), rec
    assert (rec["lr"], rec["lg"], rec["lb"]) == (156, 198, 7), rec
    assert rec["light"][3] == 3272896
    n += 1
    # Case 1b: AMBIENT 300 acts as 256: k = 2^22 and lit = base colour for any normal.
    rec = zm.vertex_function(vw(0, 0, 0, 0, 0, -16384, 200, 255, 10), IDENT, NID, [0, 0, 16384], 300)
    assert (rec["lr"], rec["lg"], rec["lb"]) == (200, 255, 10)
    # AMBIENT 0, normal facing away: I = 0 -> black.
    rec = zm.vertex_function(vw(0, 0, 0, 0, 0, -16384, 200, 255, 10), IDENT, NID, [0, 0, 16384], 0)
    assert (rec["lr"], rec["lg"], rec["lb"]) == (0, 0, 0)
    n += 1
    # Case 1c: validity boundaries.
    #   w = 4095 (MVP row 3 = (0,0,4096,4096), pz = -1): cw = 4095 -> invalid (b).
    m = [4096, 0, 0, 0, 0, 4096, 0, 0, 0, 0, 0, 0, 0, 0, 4096, 4096]
    assert zm.vertex_function(vw(0, 0, -1, 0, 0, 0, 0, 0, 0), m, NID, [0, 0, 0], 0)["reason"] == "b"
    #   pz = 0: cw = 4096, inv_w = 2^28, px = 0 -> cx = 0 -> sx = 2560: valid.
    r0 = zm.vertex_function(vw(0, 0, 0, 0, 0, 0, 0, 0, 0), m, NID, [0, 0, 0], 0)
    assert r0["valid"] and r0["sx"] == 2560 and r0["sy"] == 1920
    #   Identity MVP, px = -30310: nx_ = -484960, sx = (-419424 * 2560) >> 16 = -16384 (valid);
    #   px = -30311: sx = (-419440 * 2560) >> 16 = -16385 (invalid, guard band).
    a = zm.vertex_function(vw(-30310, 0, 0, 0, 0, 0, 0, 0, 0), IDENT, NID, [0, 0, 0], 0)
    b = zm.vertex_function(vw(-30311, 0, 0, 0, 0, 0, 0, 0, 0), IDENT, NID, [0, 0, 0], 0)
    assert a["valid"] and a["sx"] == -16384 and b["reason"] == "e"
    #   cw = 2^31 - 1: inv_w = floor(2^40 / (2^31 - 1)) = 512.
    assert (1 << 40) // ((1 << 31) - 1) == 512
    n += 1

    # Case 2: small triangle, sh = 0. Vertex positions chosen for the identity MVP:
    #   px -4096 -> sx 0; px -3993 -> nx_ -63888 -> sx (1648*2560)>>16 = 64; py 4096 -> sy 0;
    #   py 3959 -> ny_ 63344 -> sy (2192*1920)>>16 = 64; pz 0 / 2048 / -2048 -> z16 32768 / 49152 / 16384.
    #   A = 64*64 = 4096, sh 0, inv_a = 2^22, b_i = 16 w_i. Box 5x5 = 25 pixels. Inside: px+py <= 3: 10.
    #   (0,0): w = (3072,512,512), b = (49152,8192,8192): z = 32768, rgb (191,31,31) -> 0xb8e3.
    #   (3,0): w = (0,3584,512), b = (0,57344,8192): z = 45056, rgb (0,223,31) -> 0x06e3.
    #   (1,1): w = (1024,1536,1536), b = (16384,24576,24576): z = 32768, rgb (63,95,95) -> 0x3aeb.
    g = _gpu_with([vw(-4096, 4096, 0, 0, 0, 16384, 255, 0, 0),
                   vw(-3993, 4096, 2048, 0, 0, 16384, 0, 255, 0),
                   vw(-4096, 3959, -2048, 0, 0, 16384, 0, 0, 255)], [(0, 1, 2)], clear=0x0841)
    st = g.run(1)
    recs = [(r["sx"], r["sy"], r["z16"]) for r in g.records]
    assert recs == [(0, 0, 32768), (64, 0, 49152), (0, 64, 16384)], recs
    tr = g.trace[0]
    assert (tr["A"], tr["sh"], tr["inv_a"], tr["box"]) == (4096, 0, 1 << 22, [0, 4, 0, 4]), tr
    assert st == {"tris_drawn": 1, "tris_culled": 0, "tris_rejected": 0, "pix_tested": 25, "pix_written": 10}, st
    for (px, py, col, z) in [(0, 0, 0xB8E3, 32768), (3, 0, 0x06E3, 45056), (1, 1, 0x3AEB, 32768),
                             (4, 0, 0x0841, 0xFFFF), (0, 4, 0x0841, 0xFFFF)]:
        assert int(g.colour[py * 320 + px]) == col, (px, py, hex(int(g.colour[py * 320 + px])))
        assert int(g.depth[py * 320 + px]) == z, (px, py, int(g.depth[py * 320 + px]))
    # The back-facing order (0,2,1) gives A = -4096: culled.
    g2 = _gpu_with([vw(-4096, 4096, 0, 0, 0, 16384, 255, 0, 0),
                    vw(-3993, 4096, 2048, 0, 0, 16384, 0, 255, 0),
                    vw(-4096, 3959, -2048, 0, 0, 16384, 0, 0, 255)], [(0, 2, 1)])
    assert g2.run(1)["tris_culled"] == 1 and g2.trace[0]["A"] == -4096
    n += 1

    # Case 3: sh > 0. V0 (0,0), V1 (1000,0), V2 (0,1000): px -2496 -> nx_ -39936 -> sx (25600*2560)>>16 = 1000;
    #   py 1962 -> ny_ 31392 -> sy (34144*1920)>>16 = 1000. A = 10^6, len 20, sh 2, A' = 250000,
    #   inv_a = floor(2^34 / 250000) = 68719.
    #   (0,0): w = (984000, 8000, 8000); b0 = (246000*68719)>>18 = 64486, b1 = b2 = (2000*68719)>>18 = 524.
    #   r = (64486*255)>>16 = 250, g = b = (524*255)>>16 = 2 -> 0xf800. z = (65534*32768)>>16 = 32767.
    #   Box x, y 0..62 -> 3969. Inside: px + py <= 61 -> 62*63/2 = 1953.
    g = _gpu_with([vw(-4096, 4096, 0, 0, 0, 16384, 255, 0, 0),
                   vw(-2496, 4096, 0, 0, 0, 16384, 0, 255, 0),
                   vw(-4096, 1962, 0, 0, 0, 16384, 0, 0, 255)], [(0, 1, 2)])
    st = g.run(1)
    assert [(r["sx"], r["sy"]) for r in g.records] == [(0, 0), (1000, 0), (0, 1000)]
    tr = g.trace[0]
    assert (tr["A"], tr["sh"], tr["inv_a"]) == (1000000, 2, 68719), tr
    assert st["pix_tested"] == 3969 and st["pix_written"] == 1953, st
    assert int(g.colour[0]) == 0xF800 and int(g.depth[0]) == 32767
    n += 1

    # Case 4: the same two triangles through the scalar rasteriser give the same pixels.
    for scalar in (False, True):
        g = _gpu_with([vw(-4096, 4096, 0, 0, 0, 16384, 255, 0, 0),
                       vw(-2496, 4096, 0, 0, 0, 16384, 0, 255, 0),
                       vw(-4096, 1962, 0, 0, 0, 16384, 0, 0, 255)], [(0, 1, 2)])
        g.scalar = scalar
        g.run(1)
        if not scalar:
            ref = g.colour.copy(), g.depth.copy()
        else:
            assert (g.colour == ref[0]).all() and (g.depth == ref[1]).all()
    n += 1
    if verbose:
        print("worked cases: %d groups passed" % n)
    return 0


# ---------------------------------------------------------------------------

EXP_RE = re.compile(r"^# EXPECT (\d+) (.*)$")
PIX_RE = re.compile(r"^# EXPECT_PIX (\d+) (\d+) (\d+) ([0-9a-f]{4})$")
FBEQ_RE = re.compile(r"^# EXPECT_FB_EQUAL (\d+) (\d+)$")


def scene_expectations(path):
    exps, pixs, fbeq = [], [], []
    with open(path) as f:
        for line in f:
            line = line.rstrip("\n")
            m = EXP_RE.match(line)
            if m:
                kv = dict(t.split("=") for t in m.group(2).split())
                exps.append((int(m.group(1)), {k: int(v) for k, v in kv.items()}))
                continue
            m = PIX_RE.match(line)
            if m:
                pixs.append((int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4), 16)))
                continue
            m = FBEQ_RE.match(line)
            if m:
                fbeq.append((int(m.group(1)), int(m.group(2))))
    return exps, pixs, fbeq


def check_expectations(scene_dir=SCENES, out_dir=OUT, jobs=None, run=True):
    if run:
        os.makedirs(out_dir, exist_ok=True)
        errs = zm.run_all(scene_dir, out_dir, strict=True, check=True, jobs=jobs)
        if errs:
            print("model errors: %d" % errs)
            return 1
    names = sorted(n[:-6] for n in os.listdir(scene_dir) if n.endswith(".scene"))
    nexp = npix = nfb = 0
    bad = 0
    for name in names:
        exps, pixs, fbeq = scene_expectations(os.path.join(scene_dir, name + ".scene"))
        pre = os.path.join(out_dir, name)
        fbs = {}

        def fb(n):
            if n not in fbs:
                vals, err = compare.read_fb("%s_%d.fb" % (pre, n))
                assert err is None, err
                fbs[n] = vals
            return fbs[n]
        for n, kv in exps:
            with open("%s_%d.json" % (pre, n)) as f:
                got = json.load(f)
            assert got["cycles"] is None
            for k, v in kv.items():
                nexp += 1
                if got[k] != v:
                    bad += 1
                    print("FAIL %s run %d: %s = %d, expected %d" % (name, n, k, got[k], v))
        for n, px, py, val in pixs:
            npix += 1
            got = fb(n)[py * 320 + px]
            if got != val:
                bad += 1
                print("FAIL %s run %d pixel (%d,%d) = %04x, expected %04x" % (name, n, px, py, got, val))
        for a, b in fbeq:
            nfb += 1
            if fb(a) != fb(b):
                bad += 1
                diff = sum(1 for x, y in zip(fb(a), fb(b)) if x != y)
                print("FAIL %s: framebuffer of run %d differs from run %d in %d pixels" % (name, a, b, diff))
    print("expectations: %d counter checks, %d pixel checks, %d framebuffer-equal checks, %d failures"
          % (nexp, npix, nfb, bad))
    return 1 if bad else 0


def scalar_check(names=None, jobs=None):
    import multiprocessing as mp
    os.makedirs(OUT_SCALAR, exist_ok=True)
    if names is None:
        names = sorted(n[:-6] for n in os.listdir(SCENES) if n.endswith(".scene") and not n.startswith("demo"))
    names += [] if any(n.startswith("demo") for n in names) else ["demo_f000", "demo_f037"]
    work = [(os.path.join(SCENES, n + ".scene"), os.path.join(OUT_SCALAR, n), True, True, True) for n in names]
    jobs = jobs or max(1, min(len(work), (os.cpu_count() or 2) - 4))
    errs = 0
    with mp.Pool(jobs) as pool:
        for path, res, err in pool.imap_unordered(zm._run_one, work):
            if err:
                errs += 1
                print("ERROR", path, err)
    fails = 0
    for n in names:
        ok, summ = compare.compare_prefixes(os.path.join(OUT, n), os.path.join(OUT_SCALAR, n), verbose=False)
        if not ok:
            fails += 1
            print("FAIL scalar vs numpy %s: %s" % (n, summ))
    print("scalar cross-check: %d scenes, %d failures, %d errors" % (len(names), fails, errs))
    return 1 if (fails or errs) else 0


def winding_check():
    """Float facing test against the model's cull decision for the demo frames."""
    import numpy as np
    sys.path.insert(0, os.path.join(ROOT, "scenes"))
    import gen_scenes as gs
    pos, nrm, cols, tris = gs.demo_geometry()
    total_mis = 0
    worst = 0.0
    for f in range(gs.DEMO_FRAMES):
        _, mv = gs.demo_matrices(f)
        path = os.path.join(SCENES, "demo_f%03d.scene" % f)
        g = zm.ZGPU(strict=True, trace=True)
        for _ln, cmd, args in zm.parse_scene(path):
            if cmd == "W":
                g.write(*args)
            else:
                st = g.run(args[0])
        assert st["tris_rejected"] == 0
        pe = (mv[:3, :3] @ pos.T).T + mv[:3, 3]           # eye space
        ne = (mv[:3, :3] @ nrm.T).T
        mis = 0
        for tr in g.trace:
            a, b, c = tr["idx"]
            cen = (pe[a] + pe[b] + pe[c]) / 3
            n_avg = ne[a] + ne[b] + ne[c]
            n_avg /= np.linalg.norm(n_avg)
            to_eye = -cen / np.linalg.norm(cen)
            facing = float(np.dot(n_avg, to_eye))
            drawn = tr["status"] == "drawn"
            if drawn != (facing > 0):
                mis += 1
                worst = max(worst, abs(facing))
        total_mis += mis
        if f in (0, 18, 36, 54):
            print("demo frame %d: drawn %d culled %d rejected %d, written %d; facing mismatches %d"
                  % (f, st["tris_drawn"], st["tris_culled"], st["tris_rejected"], st["pix_written"], mis))
    print("winding: %d mismatches over %d frames, worst |cos| at a mismatch %.3f (silhouette triangles)"
          % (total_mis, gs.DEMO_FRAMES, worst))
    return 0 if worst < 0.2 else 1


def render_demo():
    import fb2png
    os.makedirs(DEMO_OUT, exist_ok=True)
    frames = []
    for f in range(72):
        src = os.path.join(OUT, "demo_f%03d_0.fb" % f)
        dst = os.path.join(DEMO_OUT, "demo_f%03d.png" % f)
        fb2png.fb_to_png(src, dst, 1)
        frames.append(src)
    for f in (0, 9, 18, 27, 36, 54):
        fb2png.fb_to_png(os.path.join(OUT, "demo_f%03d_0.fb" % f), os.path.join(DEMO_OUT, "demo_f%03d_x3.png" % f), 3)
    outs = fb2png.make_anim(os.path.join(DEMO_OUT, "demo_model"), frames, size=(1280, 960), fps=24)
    print("demo: 72 PNGs and %s in %s" % (", ".join(os.path.basename(o) for o in outs), DEMO_OUT))
    return 0


def main(argv):
    jobs = None
    if "--jobs" in argv:
        k = argv.index("--jobs")
        jobs = int(argv[k + 1])
        argv = argv[:k] + argv[k + 2:]
    what = argv[0] if argv else "all"
    rc = 0
    if what in ("worked", "all"):
        rc |= worked_cases()
    if what in ("expect", "all"):
        rc |= check_expectations(jobs=jobs)
    if what in ("scalar", "all"):
        rc |= scalar_check(jobs=jobs)
    if what in ("winding", "all"):
        rc |= winding_check()
    if what in ("demo", "all"):
        rc |= render_demo()
    print("selfcheck %s: %s" % (what, "PASS" if rc == 0 else "FAIL"))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
