#!/usr/bin/env python3
"""Write the reindeer scenes: one in the middle of the screen, one moved to the right.

Usage: python3 bugs/reindeer.py [OUT_DIR]      (default build/bugs/scenes)

The mesh is made of ellipsoids and tubes: 1,680 triangles, under the GPU's limits of 1,024
vertices and 2,048 triangles. The triangles are sent in a fixed random order.
"""
import math
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scenes"))
from gen_scenes import (Scene, icosphere, look_at, perspective, q_mvp, q_n, q_pos, q_vec14,
                        rgb565, rot_x, rot_y, rot_z)

BROWN, TAN, DARK, ANTLER = (168, 104, 56), (222, 170, 116), (110, 64, 34), (214, 186, 140)
P, N, C, T = [], [], [], []            # positions, normals, colours, triangles


def unit(v):
    return np.array(v, float) / np.linalg.norm(v)


def add(points, normals, colour, tris):
    base = len(P)
    P.extend(points)
    N.extend(normals)
    C.extend([colour] * len(points))
    T.extend((a + base, b + base, c + base) for a, b, c in tris)


def ellipsoid(centre, size, colour, level, turn=np.eye(3)):
    verts, _, tris = icosphere(1.0, level)
    size = np.array(size)
    add([turn @ (np.array(q) * size) + np.array(centre) for q in verts],
        [unit(turn @ (np.array(q) / size)) for q in verts], colour, tris)


def tube(a, b, r0, r1, colour, seg=7):
    a, b = np.array(a, float), np.array(b, float)
    axis = unit(b - a)
    u = unit(np.cross(axis, [0.3, 0.2, 1]))
    v = np.cross(axis, u)
    points, normals, tris = [], [], []
    for i in range(seg + 1):
        k = 2 * math.pi * i / seg
        q = u * math.cos(k) + v * math.sin(k)
        points += [a + q * r0, b + q * r1]
        normals += [q, q]
    for i in range(seg):
        tris += [(2 * i, 2 * i + 1, 2 * i + 2), (2 * i + 1, 2 * i + 3, 2 * i + 2)]
    add(points, normals, colour, tris)


def build():
    ellipsoid((0, 0.05, 0), (0.72, 0.86, 0.62), BROWN, 2)                   # head
    ellipsoid((0, -0.52, 0.42), (0.46, 0.40, 0.46), TAN, 2)                 # muzzle
    ellipsoid((0, -0.42, 0.90), (0.21, 0.19, 0.19), (255, 36, 36), 2)       # nose
    for s in (-1, 1):
        ellipsoid((s * 0.30, 0.20, 0.54), (0.13, 0.17, 0.09), (250, 250, 250), 1)   # eye
        ellipsoid((s * 0.29, 0.18, 0.62), (0.065, 0.09, 0.05), (18, 18, 24), 1)     # pupil
        ellipsoid((s * 0.90, 0.42, -0.05), (0.36, 0.15, 0.09), DARK, 1,             # ear
                  rot_z(s * 0.45)[:3, :3])
        tube((s * 0.30, 0.78, 0), (s * 0.62, 1.45, 0), .075, .06, ANTLER)
        tube((s * 0.62, 1.45, 0), (s * 0.55, 2.02, 0), .06, .03, ANTLER)
        tube((s * 0.48, 1.16, 0), (s * 0.98, 1.40, 0), .055, .028, ANTLER)
        tube((s * 0.62, 1.45, 0), (s * 1.05, 1.88, 0), .05, .028, ANTLER)
    tube((0, -0.95, -0.1), (0, -1.25, -0.1), .60, .70, (214, 28, 44), 24)   # scarf
    ellipsoid((0, -1.22, 0.52), (0.14, 0.14, 0.13), (255, 214, 70), 1)      # bell

    pos, nrm, tris = np.array(P), np.array(N), []
    for a, b, c in T:                                                       # wind every face outward
        g = np.cross(pos[b] - pos[a], pos[c] - pos[a])
        tris.append((a, b, c) if g @ (nrm[a] + nrm[b] + nrm[c]) < 0 else (a, c, b))
    np.random.default_rng(7).shuffle(tris)
    return pos, nrm, tris


def write(out, name, camera_x, mesh):
    pos, nrm, tris = mesh
    turn = rot_y(-0.32) @ rot_x(-0.06)
    view = look_at((camera_x, 0.42, 6.4), (camera_x, 0.36, 0)) @ turn
    s = Scene(name, "reindeer, camera x = %g" % camera_x)
    s.setup(len(tris), len(pos), clear=rgb565((10, 14, 34)), ambient=104,
            mvp=q_mvp(perspective(37.0, 4 / 3, 2.5, 11.0) @ view), nmat=q_n(view[:3, :3]),
            light=q_vec14(unit([-0.45, 0.55, 0.75])))
    for v in range(len(pos)):
        s.vert(v, q_pos(pos[v]), tuple(q_vec14(unit(nrm[v]))), C[v])
    for t, (a, b, c) in enumerate(tris):
        s.tri(t, a, b, c)
    s.run(1)
    s.save(out)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "build", "bugs", "scenes")
    os.makedirs(out, exist_ok=True)
    mesh = build()
    write(out, "reindeer", 0.0, mesh)
    write(out, "reindeer_right", -1.6, mesh)
    print("wrote reindeer and reindeer_right: %d vertices, %d triangles" % (len(P), len(T)))
