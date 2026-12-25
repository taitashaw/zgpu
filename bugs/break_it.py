#!/usr/bin/env python3
"""Break the GPU nine ways, one line each, then see which tests notice.

Usage: python3 bugs/break_it.py          (run ./test.sh once first)

For each bug it copies rtl/ to build/bugs/<n>/, changes one line, builds it with Verilator,
draws the reindeer, draws it again moved to the right, and runs the 131 test scenes against
the Python model's answers in build/model_out. rtl/ itself is never changed.
Writes build/bugs/nine.png with the nine pictures. Last, it draws the Christmas card in bugs/card/
with bug 6: the full card, the reindeer without snow, and the same reindeer moved right.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "build" / "bugs"
EXPECTED = ROOT / "build" / "model_out"
COUNTERS = ("tris_drawn", "tris_culled", "tris_rejected", "pix_tested", "pix_written")

# what you see, file, the right line, the wrong line
BUGS = [
    ("colours overflow", "zgpu_vertex.sv",
     "lit[ch] <= (lc2[ch][30:22] > 9'd255) ? 8'd255 : lc2[ch][29:22];",
     "lit[ch] <= lc2[ch][28:21];"),
    ("plus became minus", "zgpu_vertex.sv",
     "ps1[r]  <= 50'(pm3[r][0]) + 50'(pm3[r][1]);",
     "ps1[r]  <= 50'(pm3[r][0]) - 50'(pm3[r][1]);"),
    ("depth cut short", "zgpu_raster.sv",
     "assign zpass     = (s10_z < dep_now);",
     "assign zpass     = (s10_z[11:0] < dep_now[11:0]);"),
    ("corner forgotten", "zgpu_setup.sv",
     "xmin    <= smin(smin(vx[0], vx[1]), vx[2]);",
     "xmin    <= smin(vx[0], vx[1]);"),
    ("twice too close", "zgpu_vertex.sv",
     "ps2[r]  <= 50'(pm3[r][2]) + (50'(M[r][3]) <<< 12);",
     "ps2[r]  <= 50'(pm3[r][2]) + (50'(M[r][3]) <<< 11);"),
    ("looks perfect", "zgpu_setup.sv",
     "baddr  <= 17'({by0[7:0], 8'd0}) + 17'({by0[7:0], 6'd0}) + 17'(bx0[8:0]);",
     "baddr  <= 17'({by0[7:0], 8'd0}) + 17'({by0[7:0], 6'd0}) + 17'(bx0[7:0]);"),
    ("wrong corner", "zgpu_setup.sv",
     "ry[0]  <= $signed({2'b00, by0, 4'b1000}) - 17'(vy[1]);",
     "ry[0]  <= $signed({2'b00, by0, 4'b1000}) - 17'(vy[0]);"),
    ("no depth check", "zgpu_raster.sv",
     "assign zpass     = (s10_z < dep_now);",
     "assign zpass     = 1'b1;"),
    ("light flipped", "zgpu_vertex.sv",
     "L[r] = $signed(light_flat[16*r +: 16]);",
     "L[r] = -$signed(light_flat[16*r +: 16]);"),
]


def build(n):
    """n = 0 is the working design, 1 to 9 are the bugs. Returns the simulator's path."""
    d = OUT / str(n)
    shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(ROOT / "rtl", d / "rtl")
    (d / "sim").mkdir()
    for f in ("Makefile", "tb_zgpu.cpp"):
        shutil.copy(ROOT / "sim" / f, d / "sim")
    if n:
        _, name, right, wrong = BUGS[n - 1]
        text = (d / "rtl" / name).read_text()
        if text.count(right) != 1:
            sys.exit("bug %d: the line to change was found %d times" % (n, text.count(right)))
        (d / "rtl" / name).write_text(text.replace(right, wrong))
    r = subprocess.run(["make", "-s", "-C", str(d / "sim")], capture_output=True, text=True)
    if r.returncode:
        sys.exit("bug %d did not build:\n%s" % (n, r.stderr[-800:]))
    (d / "out").mkdir()
    return d / "sim" / "obj_dir" / "Vzgpu_axi"


def draw(n, scene):
    """Run one scene. False if it hangs (120 s) or fails."""
    d = OUT / str(n)
    try:
        r = subprocess.run([str(d / "sim/obj_dir/Vzgpu_axi"), str(scene), str(d / "out" / scene.stem)],
                           capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return False
    return r.returncode == 0


def fb(path):
    return path.read_text().split()


def caught(job):
    """True if any pixel or counter of this scene differs from the model."""
    n, scene = job
    done = draw(n, scene)
    pattern = re.compile(re.escape(scene.stem) + r"_\d+\.fb$")
    for want in (p for p in EXPECTED.glob(scene.stem + "_*.fb") if pattern.match(p.name)):
        got = OUT / str(n) / "out" / want.name
        if not got.exists() or fb(got) != fb(want):
            return n, scene.stem, True
        a, b = (json.loads(p.with_suffix(".json").read_text()) for p in (want, got))
        if any(a[k] != b[k] for k in COUNTERS):
            return n, scene.stem, True
    return n, scene.stem, not done


def picture(path):
    v = np.array([int(x, 16) for x in fb(path)], np.uint16).reshape(240, 320)
    r, g, b = v >> 11, (v >> 5) & 63, v & 31
    return np.dstack((r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2)).astype(np.uint8)


def main():
    tests = sorted((ROOT / "scenes" / "out").glob("*.scene"))
    if not tests or not any(EXPECTED.glob("*.fb")):
        sys.exit("run ./test.sh first: it makes the test scenes and the model's answers")
    jobs = int(os.environ.get("JOBS", os.cpu_count() or 4))
    subprocess.run([sys.executable, str(ROOT / "bugs/reindeer.py"), str(OUT / "scenes")], check=True)
    deer = [OUT / "scenes" / (s + ".scene") for s in ("reindeer", "reindeer_right")]
    card = [ROOT / "bugs/card" / (s + ".scene") for s in ("card", "hat", "hat_right")]
    with ThreadPoolExecutor(max(1, jobs // 6)) as pool:
        list(pool.map(build, range(10)))
    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(lambda a: draw(*a), [(n, s) for n in range(10) for s in deer]))
        list(pool.map(lambda a: draw(*a), [(n, s) for n in (0, 6) for s in card]))
        results = list(pool.map(caught, [(n, s) for n in range(10) for s in tests]))

    def wrong(n, name):
        a, b = (fb(OUT / str(k) / "out" / (name + "_0.fb")) for k in (0, n))
        return sum(x != y for x, y in zip(a, b))

    small = sum(s.stem.startswith("t_") for s in tests)
    print("\n%-3s%-20s%16s%16s%18s%18s" % ("", "bug", "wrong pixels", "moved right",
                                           "small tests", "all tests"))
    for n in range(10):
        hit = [s for m, s, c in results if m == n and c]
        print("%-3s%-20s%16s%16s%18s%18s" % (
            n or "", BUGS[n - 1][0] if n else "working design",
            format(wrong(n, "reindeer"), ","), format(wrong(n, "reindeer_right"), ","),
            "%d of %d" % (sum(s.startswith("t_") for s in hit), small),
            "%d of %d" % (len(hit), len(tests))))
    print("\nChristmas card with bug 6, wrong pixels: full card %s, no snow %s, no snow and moved right %s"
          % tuple(format(wrong(6, s.stem), ",") for s in card))
    sheet = Image.new("RGB", (3 * 640 + 16, 3 * 480 + 16), (120, 130, 160))
    font = ImageFont.load_default(44)
    for k in range(9):
        tile = Image.fromarray(picture(OUT / str(k + 1) / "out" / "reindeer_0.fb"))
        tile = tile.resize((640, 480), Image.NEAREST)
        ImageDraw.Draw(tile).text((20, 12), str(k + 1), font=font, fill=(255, 196, 61))
        sheet.paste(tile, (k % 3 * 648, k // 3 * 488))
    sheet.save(OUT / "nine.png")
    print("\n'small tests' and 'all tests' count the scenes that caught the bug.")
    print("wrote", (OUT / "nine.png").relative_to(ROOT))


if __name__ == "__main__":
    main()
