#!/usr/bin/env python3
"""Write the three Christmas card scenes that are kept in bugs/card/.

Usage: python3 bugs/card.py [OUT_DIR]      (default build/bugs/card)

  card       the reindeer in a Santa hat, with snow
  hat        the same without the snow
  hat_right  the same without the snow, moved to the right

Triangles that face away from the camera are left out to stay under the GPU's limits. The camera
moves for hat_right, so its list of triangles is slightly different from the one in hat.
"""
import math
import os
import sys

import numpy as np

import reindeer as deer
from gen_scenes import rot_x, rot_y

RED, WHITE, BROWN = (222, 30, 46), (250, 250, 252), (146, 90, 48)


def sweep(points, radii, colour, sides):
    """One smooth tube through several rings."""
    points = [np.array(p, float) for p in points]
    first = len(deer.P)
    for i, p in enumerate(points):
        along = deer.unit(points[min(i + 1, len(points) - 1)] - points[max(i - 1, 0)])
        u = deer.unit(np.cross(along, [0, 0, 1]))
        v = np.cross(along, u)
        for k in range(sides + 1):
            q = u * math.cos(2 * math.pi * k / sides) + v * math.sin(2 * math.pi * k / sides)
            deer.P.append(p + q * radii[i])
            deer.N.append(q)
            deer.C.append(colour)
    for i in range(len(points) - 1):
        for k in range(sides):
            m = first + i * (sides + 1) + k
            o = m + sides + 1
            deer.T.extend([(m, o, m + 1), (o, o + 1, m + 1)])


def hat_and_neck():
    sweep([(0.00, 0.64, 0.05), (0.01, 0.73, 0.05), (0.02, 0.82, 0.05)], [.53, .57, .51], WHITE, 16)
    sweep([(0.02, 0.80, 0.05), (0.05, 1.05, 0.05), (0.12, 1.27, 0.05), (0.25, 1.44, 0.05),
           (0.42, 1.52, 0.05), (0.60, 1.50, 0.05)], [.48, .37, .27, .18, .12, .07], RED, 14)
    deer.ellipsoid((0.70, 1.44, 0.07), (0.13, 0.13, 0.13), WHITE, 1)
    sweep([(0, -0.62, -0.06), (0, -0.86, -0.08), (0, -1.12, -0.10)], [.50, .50, .56], BROWN, 16)


def snow(flakes=70):
    """Two small triangles per flake, none in front of the reindeer."""
    r = np.random.default_rng(25)
    while flakes:
        x, y = r.uniform(-3.1, 3.1), r.uniform(-1.9, 2.55)
        if abs(x) < 1.25 and -1.45 < y < 2.2:
            continue
        s, z, b = r.uniform(.016, .034), -.9, len(deer.P)
        deer.P.extend([np.array([x - s, y, z]), np.array([x + s, y, z]),
                       np.array([x, y + s * 1.2, z]), np.array([x, y - s * 1.2, z])])
        deer.N.extend([np.array([-.45, .55, .75])] * 4)
        deer.C.extend([WHITE] * 4)
        deer.T.extend([(b, b + 1, b + 2), (b, b + 3, b + 1)])
        flakes -= 1


def write(out, name, camera_x, with_snow):
    for part in (deer.P, deer.N, deer.C, deer.T):
        part.clear()
    hat_and_neck()
    if with_snow:
        snow()
    pos, nrm, tris = deer.build()
    turn = (rot_y(-0.32) @ rot_x(-0.06))[:3, :3]
    eye = np.linalg.inv(turn) @ np.array([camera_x, 0.42, 6.4])
    # the mesh is wound inward, so a triangle faces the camera when this product is negative
    seen = [t for t in tris if np.cross(pos[t[1]] - pos[t[0]], pos[t[2]] - pos[t[0]])
            @ (eye - pos[t[0]]) < 1e-4]
    used = sorted({v for t in seen for v in t})
    new = {v: i for i, v in enumerate(used)}
    deer.C[:] = [deer.C[v] for v in used]
    deer.write(out, name, camera_x, (pos[used], nrm[used], [tuple(new[v] for v in t) for t in seen]))
    print("%-10s %4d vertices, %4d triangles" % (name, len(used), len(seen)))


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(deer.ROOT, "build", "bugs", "card")
    os.makedirs(out, exist_ok=True)
    write(out, "card", 0.0, True)
    write(out, "hat", 0.0, False)
    write(out, "hat_right", -1.6, False)
