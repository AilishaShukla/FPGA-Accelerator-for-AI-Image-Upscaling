# INT8 Super-Resolution CNN Accelerator on the AMD VCK5000

![C++17](https://img.shields.io/badge/C%2B%2B-17-00599C?logo=cplusplus&logoColor=white)
![Vitis HLS](https://img.shields.io/badge/Vitis%20HLS-2022.2-ED1C24?logo=amd&logoColor=white)
![AMD VCK5000](https://img.shields.io/badge/AMD-Versal%20VCK5000-ED1C24?logo=amd&logoColor=white)
![XRT](https://img.shields.io/badge/XRT-host%20runtime-555555)
![Python](https://img.shields.io/badge/Python-3.9-3776AB?logo=python&logoColor=white)
![PyTorch](https://img.shields.io/badge/PyTorch-INT8%20quantization-EE4C2C?logo=pytorch&logoColor=white)
![NumPy](https://img.shields.io/badge/NumPy-reference%20model-013243?logo=numpy&logoColor=white)
![Timing](https://img.shields.io/badge/timing-closed%20at%20200%20MHz-2E7D32)
![Tests](https://img.shields.io/badge/tests-11%2F11%20injected%20bugs%20caught-2E7D32)

A custom FPGA accelerator, written in C++ with Vitis HLS, for the heaviest layer of an image-upscaling neural network (ESPCN ×2). It runs on a real AMD/Xilinx VCK5000 data-center card, and its output matches a software reference **bit for bit**.

| **7,521×** faster than baseline | **120×** faster than a CPU core | **406.9 GOPS** at 200 MHz | **0 / 9.3 M** output errors | **±2 %** cycle-model accuracy |
|:---:|:---:|:---:|:---:|:---:|

All numbers were measured on the board: one 540×540 frame, the median of 10 runs, timing closed at 200 MHz.

![ESPCN x2 on the butterfly image: low-res input, bicubic, ESPCN INT8 with L2 on the FPGA, original](docs/figs/butterfly_compare.png)

*The network doubles an image's resolution. Panels left to right: low-res input, standard bicubic upscaling (27.44 dB), this project's INT8 network with its main layer running on the FPGA (29.60 dB), and the original. Higher dB means closer to the original.*

**What I did**

- **Profiled the application** on the target host and picked the layer to accelerate: one 3×3 convolution holds 87 % of the math and 85 % of the CPU time.
- **Quantized the network to INT8** (PyTorch, with cross-layer equalization), losing 0.48 dB of quality.
- **Designed the hardware** in four versions (V0 → V3): a 1,024-MAC parallel array, line buffers that read each pixel from DDR once, and a streaming dataflow pipeline that overlaps I/O with compute.
- **Predicted each version's speed** from the HLS schedule before every 30-minute build. All four predictions landed within 2 % of the measured time.
- **Built a test-first flow**: a bit-exact C++ golden model, a laptop testbench that catches 11 out of 11 injected bugs, hardware emulation, then on-board runs.

---

## Results

| Ver | What changed | Time (s) | GOPS | Speedup | DSP | LUT | BRAM | WNS (ns) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| V0 | Scalar baseline | 198.691 | 0.054 | 1× | 11 | 25,763 | 55 | +0.159 |
| V1 | On-chip weights, 32×16 MAC array, II = 1 | 0.058801 | 182.8 | 3,379× | 586 | 58,609 | 106 | +0.111 |
| V2 | 32×32 MAC array, line buffer, burst I/O | 0.029000 | 370.7 | 6,851× | 1,094 | 68,303 | 106 | +0.148 |
| **V3** | **`dataflow` streaming: read ‖ compute ‖ write** | **0.026418** | **406.9** | **7,521×** | **1,095** | **70,287** | **113.5** | **+0.123** |

All versions run at 200 MHz with positive slack. Resources come from the routed reports and include the platform shell. For the full table (LUTAsMem, REG, URAM, predicted vs. measured cycles), see [results/](results/) and the notes for each version.

![Roofline of L2 on the VCK5000 with measured V0-V3 and CPU points](docs/figs/roofline.png)

**Roofline.** The layer does 384 operations per byte of DDR traffic, far to the right of where the memory lines meet the roof, so it is **compute-bound**: the speedup has to come from more multipliers per cycle, not more bandwidth. Each version climbs that vertical line, and V3 reaches 99 % of what its 32×32 array can deliver (410 GOPS). The rest of the gap to the 787 GOPS device roof is the DSPs this design leaves unused.

<details>
<summary>How to read the roofline</summary>

The x-axis is arithmetic intensity: the operations done per byte moved to or from DDR. The y-axis is performance. The sloped lines are the memory limits: four DDR4 channels (102.4 GB/s) and one 512-bit kernel port at 200 MHz (12.8 GB/s). The flat line is the compute limit: 1,968 DSPs × 2 ops × 200 MHz = 787 GOPS. A kernel can never sit above either line. L2 reuses each input byte across 9 taps × 32 output channels, which puts it at 384 OP/B. V0 serializes the MACs (0.054 GOPS), V1 unrolls 512 MACs (183 GOPS), V2 doubles the array to 1,024 (371 GOPS), and V3 hides the remaining I/O behind compute (407 GOPS).
</details>

### Whole-application impact

| One 540×540 frame | CPU only | With FPGA |
|---|---:|---:|
| L1 conv 5×5 (CPU) | 368 ms | 368 ms |
| **L2 conv 3×3** | **3,163 ms** | **26 ms (FPGA, V3)** |
| L3 + pixel shuffle (CPU) | 204 ms | 204 ms |
| Host ↔ card transfer | – | 3 ms |
| **Total** | **3,735 ms** | **601 ms (6.2×)** |

L2 was 84.7 % of the CPU time, so accelerating it alone can give at most 6.5× (Amdahl's law), and V3 reaches 95 % of that. The remaining time is now in L1 and L3, so the next step is to move them onto the FPGA too. The FPGA column adds up stages that were each measured separately on the same host; it is not one fused end-to-end run.

---

## Running on real hardware

![Terminal output of host.exe for V0-V3 on the VCK5000](docs/figs/runs_v0_v3.png)

On-board runs of all four versions. Each one checks every output byte against the golden model and prints `TEST PASSED!`.

<details>
<summary>What each line means</summary>

`host.exe` loads the version's `.xclbin` onto the VCK5000, sends a real 540×540 frame, and runs the kernel: 1 warm-up run, then 10 timed runs (1 for V0).

- `mult` / `shift`: the requantization constants passed to the kernel.
- `t_kernel_median/min/max`: kernel time only, without transfers. `spread` is (max − min) / median.
- `t_h2d` / `t_d2h`: copying the 18.7 MB input to the card and the 9.3 MB output back.
- `gops`: 10.75 GOP per frame divided by the median time.
- `measured_cycles`: the median time × 200 MHz. The analytical model is checked against this number.
- `mismatches 0 / 9331200`: every one of the 540 × 540 × 32 output values matches the golden model.
</details>

![Routed Vivado device views of V0-V3, kernel in red](docs/figs/layouts_v0_v3.png)

The routed chip layout of each version, with the accelerator in **red**. It grows with the multiplier array: 11 DSPs in V0, 1,095 in V3 (56 % of the device).

<details>
<summary>What the colours and boxes are</summary>

This is the Vivado device view of the whole Versal VC1902 die after place and route.

- **`X#Y#` grid:** clock regions. The hatched band along the top is the AI Engine array, which this design does not use.
- **Purple outline (`pblock_dynamic_region`):** the reprogrammable region where the `.xclbin` is loaded. Everything outside it is the fixed VCK5000 platform. The yellow `ulp` box is the user-logic partition, and the dashed purple lines are connections that cross the region.
- **Cyan:** platform logic that connects the kernel to PCIe and DDR (DMA, AXI interconnect). It is the same in every build.
- **Orange:** hard blocks and I/O at the edges of the die.
- **Red:** the `conv3x3_l2` kernel. V3 looks almost the same as V2 because `dataflow` adds only FIFOs and control, not multipliers. The V3 capture was taken at a different zoom.
</details>

---

## How it works

```mermaid
flowchart LR
    IMG[540×540 Y plane] --> L1[L1 conv 5×5<br/>1→64 · CPU]
    L1 --> L2[L2 conv 3×3<br/>64→32 · <b>FPGA</b>]
    L2 --> L3[L3 conv 3×3<br/>32→4 · CPU]
    L3 --> PS[Pixel shuffle<br/>→ 1080×1080]
    style L2 fill:#fde68a,stroke:#b45309
```

| Layer | MACs / frame | MAC share | CPU time (Xeon Gold 6346, 1 thread) |
|---|---:|---:|---:|
| L1 5×5, 1→64 | 0.467 G | 7.6 % | 0.368 s |
| **L2 3×3, 64→32** | **5.375 G** | **87.0 %** | **3.163 s (84.7 %)** |
| L3 3×3, 32→4 + shuffle | 0.336 G | 5.4 % | 0.204 s |

**Kernel design (V3)**

- **Line-buffer streaming:** a 3-row line buffer and a 3×3 window, so each input pixel is read from DDR exactly once.
- **HWC layout on 512-bit AXI:** one bus word holds all 64 INT8 channels of a pixel, so no data is split across words.
- **32×32 INT8 MAC array** with an adder tree, pipelined at II = 1.
- **`dataflow` pipeline:** read, compute and write stages joined by `hls::stream` FIFOs, so I/O overlaps with compute.
- **One rounding contract:** the golden model and the kernel share `quant.h` (64-bit multiply, round-half-up shift, ReLU folded into the clamp), so the two cannot drift apart.

More detail: [architecture](docs/01-architecture.md) · [quantization](docs/06-model-and-quantization.md) · [decision log](docs/05-decisions.md).

<details>
<summary>Verification levels (each must pass before a 30-minute bitstream build)</summary>

| Level | Check | Status |
|---|---|---|
| T0 | INT8 model within 0.5 dB of FP32 and ≥ 1.0 dB above bicubic (Set5) | ✅ 34.89 dB (FP32 35.37, bicubic 33.69) |
| T1 | C++ golden model bit-exact with an independent Python integer reference | ✅ |
| T2 | Kernel C++ bit-exact with the golden model on 15 edge and random cases, in about 2 s on a laptop | ✅ V0–V3 |
| T3 | HLS schedule shows the intended II, depth and resources | ✅ V0–V3 |
| T4 | Hardware emulation | ✅ V1, V3 |
| T5 | On-board run, full 540×540 frame | ✅ V0–V3 |
| T6 | Upscaled image identical to the CPU-only pipeline | ✅ |

The testbench is itself tested. A kernel that writes zeros must fail, and `make t2-mutation` injects 11 realistic bugs (flipped kernel, off-by-one channel slice, missing padding, 16-bit accumulator, truncating instead of rounding, ...). Every one must be caught. Full plan: [docs/02-test-plan.md](docs/02-test-plan.md).
</details>

---

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| Hardware | ![AMD](https://img.shields.io/badge/-AMD%20Versal%20VCK5000-ED1C24?logo=amd&logoColor=white) | Data-center FPGA card with 1,968 DSPs, enough for a 1,024-MAC array |
| Kernel | ![C++](https://img.shields.io/badge/-C%2B%2B17-00599C?logo=cplusplus&logoColor=white) ![Vitis HLS](https://img.shields.io/badge/-Vitis%20HLS%202022.2-ED1C24?logo=amd&logoColor=white) | Hardware written as C++ with pragmas, so each version is a small, testable change |
| Build | ![Vivado](https://img.shields.io/badge/-Vivado%20%2F%20v%2B%2B-ED1C24?logo=amd&logoColor=white) ![Make](https://img.shields.io/badge/-Make-6D00CC?logo=gnu&logoColor=white) | One command per version, from HLS to a routed bitstream |
| Host | ![XRT](https://img.shields.io/badge/-XRT-555555) ![C++](https://img.shields.io/badge/-C%2B%2B-00599C?logo=cplusplus&logoColor=white) | Loads the bitstream, moves buffers over PCIe, times every run |
| Model | ![PyTorch](https://img.shields.io/badge/-PyTorch-EE4C2C?logo=pytorch&logoColor=white) | Trains ESPCN ×2 and quantizes it to INT8 |
| Reference | ![NumPy](https://img.shields.io/badge/-NumPy-013243?logo=numpy&logoColor=white) ![C++](https://img.shields.io/badge/-C%2B%2B-00599C?logo=cplusplus&logoColor=white) | Two independent bit-exact models that check each other and the FPGA |
| Testing | ![Python](https://img.shields.io/badge/-Python-3776AB?logo=python&logoColor=white) ![g++](https://img.shields.io/badge/-g%2B%2B%20testbench-00599C?logo=cplusplus&logoColor=white) | Laptop testbench plus a mutation test, before any 30-minute build |
| Report | ![LaTeX](https://img.shields.io/badge/-LaTeX-008080?logo=latex&logoColor=white) | Milestone reports with the roofline and per-version models |

---

## Run it yourself

```bash
pip install -r requirements.txt
make test                                  # golden model + kernel testbench + mutation test
make t2 KERNEL=kernel/src/pl_v3.cpp        # test one kernel version (~2 s)
python3 -m model.finish_pipeline           # FPGA L2 output -> upscaled butterfly + PSNR
```

Training, profiling, and the board build and run commands are in [docs/08-runbook.md](docs/08-runbook.md).

```text
kernel/     HLS kernels (src/pl_v0..v3.cpp), XRT host, Vitis Makefile
golden/     bit-exact C++ reference + shared quant.h + CPU profiler
model/      PyTorch training, INT8 quantization, weight export, test vectors
test/       laptop kernel testbench, HLS stubs, mutation test
results/    per version: bitstream, routed timing/utilization reports, HLS log, run log
docs/       specs: goals, architecture, test plan, metrics, decision log
reports/    proposal and milestone reports
```

**Future work:** move L1 and L3 onto the FPGA and fuse all three layers on chip (they now take 95 % of the frame time), and pack two INT8 MACs per DSP or use the AI Engines to raise the 787 GOPS ceiling.

---

Built as the final project for ENGN 2911X (FPGA acceleration) at Brown University.
