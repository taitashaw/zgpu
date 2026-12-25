#!/usr/bin/env python3
"""Convert zgpu .fb framebuffers to PNG, and frame lists to GIF and MP4.

Usage:
  fb2png.py <in.fb> <out.png> [--scale N]
      RGB565 expanded to RGB888 by bit replication; optional integer upscale
      (nearest neighbour).
  fb2png.py --anim <out_base> <frame> [<frame> ...] [options]
      Frames are .fb or .png files, used in natural sort order of their names.
      Writes <out_base>.mp4 and <out_base>.gif unless --no-mp4 / --no-gif.
      --size 1280x960   MP4 size (default). 4x nearest neighbour upscale.
      --size 1080x1080  3x nearest neighbour upscale (960x720) centred on a
                        1080x1080 canvas filled with the pad colour.
      --pad RRGGBB      pad colour for 1080x1080 (default: pixel (0,0) of frame 0).
      --fps N           frame rate (default 24).
      --gif-scale N     GIF upscale factor (default 2).
      --crf N           x264 quality (default 12; lower is better).
MP4: H.264 (libx264), yuv420p, +faststart. GIF: ffmpeg palettegen/paletteuse
(no dither); Pillow fallback when ffmpeg is missing.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

W, H = 320, 240


def read_fb_array(path):
    """Return a (240, 320) uint16 array of RGB565 values."""
    with open(path, "r") as f:
        toks = f.read().split()
    if len(toks) != W * H:
        raise ValueError("%s: %d values, expected %d" % (path, len(toks), W * H))
    return np.array([int(t, 16) for t in toks], dtype=np.uint16).reshape(H, W)


def rgb565_to_rgb888(a):
    """Bit replication: r8 = r5<<3 | r5>>2, g8 = g6<<2 | g6>>4, b8 = b5<<3 | b5>>2."""
    a = a.astype(np.uint32)
    r5 = (a >> 11) & 0x1F
    g6 = (a >> 5) & 0x3F
    b5 = a & 0x1F
    r = (r5 << 3) | (r5 >> 2)
    g = (g6 << 2) | (g6 >> 4)
    b = (b5 << 3) | (b5 >> 2)
    return np.stack([r, g, b], axis=-1).astype(np.uint8)


def upscale(img, n):
    if n == 1:
        return img
    return np.repeat(np.repeat(img, n, axis=0), n, axis=1)


def load_rgb(path):
    if path.endswith(".fb"):
        return rgb565_to_rgb888(read_fb_array(path))
    return np.array(Image.open(path).convert("RGB"))


def fb_to_png(src, dst, scale=1):
    img = upscale(load_rgb(src), scale)
    d = os.path.dirname(dst)
    if d:
        os.makedirs(d, exist_ok=True)
    Image.fromarray(img).save(dst)
    return dst


def natural_key(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def frame_for_size(img, size, pad):
    """Upscale one native frame to the MP4 size."""
    if size == (1280, 960):
        return upscale(img, 4)
    if size == (1080, 1080):
        big = upscale(img, 3)                                  # 960 x 720
        canvas = np.empty((1080, 1080, 3), dtype=np.uint8)
        canvas[:, :] = pad
        canvas[180:900, 60:1020] = big
        return canvas
    raise ValueError("size must be 1280x960 or 1080x1080")


def make_anim(out_base, frames, size=(1280, 960), fps=24, pad=None, gif=True, mp4=True,
              gif_scale=2, crf=12):
    frames = sorted(frames, key=natural_key)
    if not frames:
        raise ValueError("no frames")
    imgs = [load_rgb(p) for p in frames]
    for p, im in zip(frames, imgs):
        if im.shape != (H, W, 3):
            raise ValueError("%s: frame is %s, expected 320x240" % (p, im.shape))
    if pad is None:
        pad = imgs[0][0, 0].copy()
    d = os.path.dirname(out_base)
    if d:
        os.makedirs(d, exist_ok=True)
    ff = shutil.which("ffmpeg")
    # Temporary upscaled frames live next to the output and are removed at the end.
    tmp = tempfile.mkdtemp(prefix=".zgpu_anim_", dir=d or ".")
    outs = []
    try:
        if mp4:
            if not ff:
                raise RuntimeError("ffmpeg not found: cannot write MP4")
            for i, im in enumerate(imgs):
                Image.fromarray(frame_for_size(im, size, pad)).save(os.path.join(tmp, "m_%04d.png" % i))
            mp4_path = out_base + ".mp4"
            cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-framerate", str(fps),
                   "-i", os.path.join(tmp, "m_%04d.png"), "-c:v", "libx264", "-preset", "slow",
                   "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(fps),
                   "-movflags", "+faststart", mp4_path]
            subprocess.run(cmd, check=True)
            outs.append(mp4_path)
        if gif:
            gif_path = out_base + ".gif"
            if ff:
                for i, im in enumerate(imgs):
                    Image.fromarray(upscale(im, gif_scale)).save(os.path.join(tmp, "g_%04d.png" % i))
                vf = ("split[a][b];[a]palettegen=max_colors=256:stats_mode=full[p];"
                      "[b][p]paletteuse=dither=none")
                cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-framerate", str(fps),
                       "-i", os.path.join(tmp, "g_%04d.png"), "-filter_complex", vf,
                       "-loop", "0", gif_path]
                subprocess.run(cmd, check=True)
            else:
                pil = [Image.fromarray(upscale(im, gif_scale)).quantize(colors=256) for im in imgs]
                pil[0].save(gif_path, save_all=True, append_images=pil[1:],
                            duration=int(round(1000.0 / fps)), loop=0)
            outs.append(gif_path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return outs


def main(argv):
    if argv and argv[0] == "--anim":
        if len(argv) < 3:
            print(__doc__)
            return 2
        out_base = argv[1]
        size = (1280, 960)
        fps = 24
        pad = None
        gif = mp4 = True
        gif_scale = 2
        crf = 12
        frames = []
        i = 2
        while i < len(argv):
            a = argv[i]
            if a == "--size":
                i += 1
                w, h = argv[i].lower().split("x")
                size = (int(w), int(h))
            elif a == "--fps":
                i += 1
                fps = int(argv[i])
            elif a == "--pad":
                i += 1
                v = int(argv[i], 16)
                pad = np.array([(v >> 16) & 255, (v >> 8) & 255, v & 255], dtype=np.uint8)
            elif a == "--no-gif":
                gif = False
            elif a == "--no-mp4":
                mp4 = False
            elif a == "--gif-scale":
                i += 1
                gif_scale = int(argv[i])
            elif a == "--crf":
                i += 1
                crf = int(argv[i])
            else:
                frames.append(a)
            i += 1
        for p in make_anim(out_base, frames, size=size, fps=fps, pad=pad, gif=gif, mp4=mp4,
                           gif_scale=gif_scale, crf=crf):
            print(p)
        return 0
    scale = 1
    rest = []
    i = 0
    while i < len(argv):
        if argv[i] == "--scale":
            i += 1
            scale = int(argv[i])
        else:
            rest.append(argv[i])
        i += 1
    if len(rest) != 2:
        print(__doc__)
        return 2
    print(fb_to_png(rest[0], rest[1], scale))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
