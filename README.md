# zgpu: a small 3D GPU for an FPGA

zgpu takes a list of 3D vertices and triangles plus one 4x4 matrix, and draws a lit picture with
correct depth, 320 x 240 pixels. It is a fixed pipeline in SystemVerilog, about 1,400 lines of code
without comments, for the AMD ZCU104 board. No processor core inside, no vendor IP in the GPU itself.

![Two rings and a ball drawn by zgpu, in simulation](docs/demo.gif)

**Status: it works in simulation and it builds for the FPGA. It has not run on the board yet.**

## Try it

Everything in this section is simulation. You do not need Vivado or an FPGA board. You need Linux and
these free tools:

- [Verilator](https://verilator.org) 5: turns the SystemVerilog into a fast simulator program
- a C++17 compiler and make: build that program
- Python 3 with NumPy (the maths) and Pillow 10.1 or newer (saves the pictures)

```bash
git clone https://github.com/taitashaw/zgpu && cd zgpu
./test.sh                 # 131 test scenes, 183 pictures, two bus timings, against the Python model
python3 bugs/break_it.py  # break the GPU nine ways and see which tests notice
```

`test.sh` prints `TOTAL 131 scenes: 131 pass, 0 fail` twice, once for each bus timing. Both commands
take under a minute on a 24-thread laptop and write about 1 GB to `build/`. Tested with Verilator
5.020 and Python 3.12 on Ubuntu 24.04.

After `./test.sh`, draw one scene and look at it:

```bash
sim/run_scene.sh scenes/out/demo_f000.scene build/one
python3 model/fb2png.py build/one_0.fb build/one.png --scale 3
```

## Nine ways to break it

`bugs/break_it.py` makes nine copies of the design, changes one line in each, and draws the same
reindeer with all of them.

![The same reindeer drawn by nine broken copies](docs/nine.png)

Left to right, top to bottom, these are bugs 1 to 9. The small tests are the 29 short `t_`
scenes, each aimed at one feature. They are part of the 131. The other 102 are 30 random scenes with
fixed seeds and the 72 frames of the demo above ([list](scenes/README.md)). The exact line that each
bug changes is at the top of [bugs/break_it.py](bugs/break_it.py).

| | Bug | Wrong pixels (of 76,800) | Wrong pixels, reindeer moved right | Small tests that caught it | All tests that caught it |
|---|---|---|---|---|---|
| 1 | colours overflow | 10,201 | 10,565 | 11 of 29 | 113 of 131 |
| 2 | plus became minus | 12,818 | 13,334 | 26 of 29 | 128 of 131 |
| 3 | depth cut short | 606 | 869 | 16 of 29 | 116 of 131 |
| 4 | corner forgotten | 1,500 | 1,555 | 2 of 29 | 104 of 131 |
| 5 | twice too close | 31,764 | 28,935 | 26 of 29 | 128 of 131 |
| **6** | **looks perfect** | **0** | **8,348** | **2 of 29** | **60 of 131** |
| 7 | wrong corner | 9,511 | 9,680 | 9 of 29 | 111 of 131 |
| 8 | no depth check | 1,389 | 1,378 | 9 of 29 | 111 of 131 |
| 9 | light flipped | 10,139 | 10,522 | 6 of 29 | 101 of 131 |

Number 6 draws a perfect reindeer and is still broken. The screen is 320 pixels wide, which needs
9 bits. The broken line in `rtl/zgpu_setup.sv` keeps 8:

```diff
- baddr  <= 17'({by0[7:0], 8'd0}) + 17'({by0[7:0], 6'd0}) + 17'(bx0[8:0]);
+ baddr  <= 17'({by0[7:0], 8'd0}) + 17'({by0[7:0], 6'd0}) + 17'(bx0[7:0]);
```

Any triangle that starts past column 255 lands on the left side of the screen. The reindeer ends at
column 229, so the missing bit is always zero. Move it right and 8,348 pixels go wrong:

![The same reindeer moved right, split in two by bug 6](docs/bug6.png)

### The Christmas card

![A reindeer in a Santa hat, in the snow, drawn by zgpu in simulation](docs/card.png)

Draw it yourself after `./test.sh`:

```bash
sim/run_scene.sh bugs/card/card.scene build/card
python3 model/fb2png.py build/card_0.fb build/card.png --scale 3
```

`bugs/card/` holds three scenes made by [bugs/card.py](bugs/card.py): a similar reindeer in a Santa hat.
With bug 6, `break_it.py` prints these wrong pixels for them:

| Scene | What it shows | Wrong pixels |
|---|---|---|
| `card.scene` | the full card, with snow | 208, all from snowflakes on the right |
| `hat.scene` | no snow | 0 |
| `hat_right.scene` | no snow, reindeer moved right | 10,388 |

`make -C sim lint` runs Verilator's code checker with all warnings on, except "unused bits" at 12 marked
places. It reports nothing for the working design and nothing for bug 6. With those 12 switched back
on, both give the same 14 warnings.

### Can you hide a bug from all 131?

Change one line in `rtl/` so that some picture comes out wrong but `./test.sh` still passes. Change an
operator, number, width or signal that is already there. No added special cases. Then prove it with a
scene of your own ([file format](SPEC.md#6-scene-files-shared-by-the-rtl-testbench-and-the-model)):

```bash
python3 model/zgpu_model.py my.scene build/model   # the right picture
sim/run_scene.sh my.scene build/broken             # your broken GPU
python3 model/compare.py build/model build/broken  # shows the pixels that differ
```

Please open an issue with the line and the scene.

## How it works

![Block diagram: the host writes vertices and triangles over AXI4-Lite, three stages turn them into pixels, and the host reads the picture back](docs/architecture.png)

The host loads a scene and starts the GPU. The vertex stage moves, lights and projects every vertex.
Setup takes the triangles one at a time, drops the ones facing away and finds the box around each.
The raster stage walks that box one pixel per clock and keeps a pixel only if it is inside the
triangle and nearer than what is already there. While one triangle is drawn, setup prepares the next.

| File in `rtl/` | Job |
|---|---|
| `zgpu_axi.v` | top level |
| `zgpu_axil.sv` | AXI4-Lite port: registers, vertex and triangle memory, picture read-back |
| `zgpu_core.sv` | run control, the five memories, counters |
| `zgpu_vertex.sv` | moves and lights each vertex, then the perspective divide |
| `zgpu_setup.sv` | drops back-facing, zero-area or invalid triangles, finds the box around each one, sets up its edges |
| `zgpu_raster.sv` | walks the box one pixel per clock: inside test, depth test, smooth colour |
| `zgpu_div.sv`, `zgpu_ram.sv` | divider and block RAM |
| `zgpu_fbram.sv` | the picture and its depth, in UltraRAM, four pixels to a word |

[SPEC.md](SPEC.md) defines every step in exact whole-number arithmetic. The hardware (`rtl/`) and the
Python model (`model/`) are two separate implementations of that page, so they must agree on
every pixel and on all five triangle and pixel counters, not only look alike.

What if both are wrong in the same way? After `./test.sh`, `python3 model/selfcheck.py expect` checks
the model against 218 counters and 69 pixels worked out from SPEC.md without the model, and checks that no demo triangle is
rejected. It prints 290 counter checks: these 218 plus one for each of the 72 demo frames.

**Speed:** in simulation the demo pictures take 161,340 to 188,369 clocks each. At 150 MHz that is
about 800 to 930 pictures a second for the drawing alone. With loading the scene and reading the
picture back over the bus, the test bench needs 560,000 to 590,000 clocks a picture, or
roughly 260 a second. A real Arm core that reads one word at a time will probably be slower. That is
not measured yet.

**Limits:** 1,024 vertices and 2,048 triangles per picture, one light, 16-bit colour, no textures.
Colour is blended in screen space, not corrected for perspective. A triangle is dropped whole, not
cut, if any corner is nearer than the near plane, beyond the far plane, or more than about 1,024
pixels from the screen's top left corner.

## FPGA build

```bash
VIVADO=/path/to/vivado boards/zcu104/build.sh   # Vivado 2025.2 with the ZCU104 board files
```

![The chip before and after: 82 block RAMs in yellow become 8, with 10 UltraRAMs in blue](docs/uram.png)

Part xczu7ev, whole design including the bus connection to the Arm cores:

| Version | Timing at 150 MHz | LUTs | Flip-flops | Block RAM | UltraRAM | DSPs |
|---|---|---|---|---|---|---|
| first | met, 1.739 ns to spare (setup), 0.005 ns (hold) | 4,680 | 5,728 | 82 | 0 | 78 |
| now | met, 2.425 ns to spare (setup), 0.003 ns (hold) | 3,626 | 5,621 | 8 | 10 | 78 |

The first version kept the picture and its depth in block RAM: 74 of the 82. Now they sit in UltraRAM.
One UltraRAM is 4,096 words of 72 bits, so four 16-bit pixels share a word and each memory takes five.
The read delay is the same, so every picture and every clock count is the same too.
Most of the drop in LUTs is Vivado choosing differently in a new run, not the memory: built on its own,
the GPU goes from 3,164 to 3,037.

Still to do:

- Run it on the board. There is no Arm-side software yet.
- The interrupt stays high until the next picture starts, so software has to mask it. The test
  bench does not check the interrupt, or reading the settings registers back, yet.
- No display output. The picture is read back over the bus.

## Licence

Apache 2.0, see [LICENSE](LICENSE).
