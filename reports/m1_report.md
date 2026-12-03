---
title: "INT8 Super-Resolution Convolution Accelerator on the AMD VCK5000"
subtitle: "ENGN 2911X Final Project: Milestone 1 Report"
author: "Ailisha Shukla, Brown ID: 140842768, Team: solo"
date: "November 2026"
---

# 1. Target application

The target application is **ESPCN x2 single-image super-resolution** [R1], run on the luminance (Y) channel with **INT8 weights and activations**. A 540x540 Y frame goes in and a 1080x1080 frame comes out. Chroma is upscaled by bicubic, as is standard in SR evaluation.

The accelerated kernel is **layer L2**, the 3x3, 64 to 32 convolution with ReLU, implemented in Vitis HLS as `conv3x3_l2` on the VCK5000 programmable logic at 200 MHz. L1, L3 and the pixel shuffle run on the host CPU, so the whole application is analyzed, not only the kernel.

**Model and data.** The FP32 model is trained on DIV2K [R13] (800 images, 32x32 low-resolution patches, L1 loss, Adam). The checkpoint used is from iteration 4,000 and scores **35.37 dB on Set5**, against 33.69 dB for bicubic. Two changes from the original ESPCN keep INT8 simple: ReLU replaces tanh (it becomes part of the INT8 clamp), and only the Y channel is processed.

# 2. Model architecture, layer by layer

| # | Layer | Type | Input to output tensor (540x540 frame) | Parameters |
|---|---|---|---|---:|
| 1 | L1 | conv 5x5, 1 to 64, pad 2 | 540x540x1 to 540x540x64 | 1,600 W + 64 b |
| 2 | ReLU + requantize | non-conv (element-wise) | fused into L1's output stage | - |
| 3 | **L2** | **conv 3x3, 64 to 32, pad 1** | **540x540x64 to 540x540x32** | **18,432 W + 32 b** |
| 4 | ReLU + requantize | non-conv (element-wise) | fused into L2's output stage | - |
| 5 | L3 | conv 3x3, 32 to 4, pad 1 | 540x540x32 to 540x540x4 | 1,152 W + 4 b |
| 6 | Requantize | non-conv (element-wise) | fused into L3's output stage | - |
| 7 | Pixel shuffle x2 | non-conv (reindex) | 540x540x4 to 1080x1080x1 | - |
| | **Total** | | | **21,284** |

**Quantization contract.** Weights are symmetric per-tensor INT8; biases are INT32; activations are INT8 with zero-point 0. Each conv accumulates in INT32, then requantizes with a fixed-point multiplier and a rounding right shift (`(acc * mult + 2^(shift-1)) >> shift`, as in gemmlowp [R10]), and clamps to [0, 127] after ReLU or to [-128, 127] for L3. One shared header (`quant.h`) defines this rule for both the golden model and the kernel. The Python integer reference and the C++ golden model agree **bit for bit** on all test cases (gate T1). Feature maps use the HWC layout: the 64 INT8 channels of one L2 input pixel fill exactly one 512-bit word.

# 3. Kernel information and profiling

## 3.1 Workload per layer

Computed from the layer shapes for one 540x540 frame. The DDR byte counts assume each tensor crosses off-chip memory once when the layers run one after another.

| Layer | MACs | GOP | MAC share | DDR bytes in / out / weights | Arithmetic intensity |
|---|---:|---:|---:|---|---:|
| L1 conv5x5 1 to 64 + ReLU | 0.467 G | 0.93 | 7.6% | 0.29 MB / 18.66 MB / 1.9 KB | 49 OP/B |
| **L2 conv3x3 64 to 32 + ReLU** | **5.375 G** | **10.75** | **87.0%** | **18.66 MB / 9.33 MB / 18.6 KB** | **384 OP/B** |
| L3 conv3x3 32 to 4 | 0.336 G | 0.67 | 5.4% | 9.33 MB / 1.17 MB / 1.2 KB | 64 OP/B |
| Pixel shuffle | 0 | 0 | 0% | 1.17 MB / 1.17 MB / - | 0 |
| **Whole application** | **6.177 G** | **12.35** | 100% | **59.8 MB** | **207 OP/B** |

ReLU and requantization add no MACs and no DDR traffic because they are fused into each conv's output stage.

## 3.2 Measured CPU time per layer

Each layer of the C++ golden model was timed with `std::chrono` (`golden/profile_cpu.cpp`), single thread, `-O2`, median of 3 runs, on an Apple M2 laptop. The baseline uses the faster of two loop orders for each layer, because the golden model's order (Cin innermost) does not vectorize L1, which has only one input channel, and would inflate L1's share to 61%.

| Layer | Time (s) | Share of time | GOP/s |
|---|---:|---:|---:|
| L1 | 0.0871 | 10.1% | 10.7 |
| **L2** | **0.6958** | **81.0%** | **15.5** |
| L3 | 0.0753 | 8.8% | 8.9 |
| Pixel shuffle | 0.0003 | 0.0% | - |
| **Total** | **0.8586** | 100% | 14.4 |

L2 is 87% of the MACs and 81% of the measured time. By Amdahl's law, accelerating L2 alone by a factor *s* gives an application speedup of 1 / (0.19 + 0.81 / *s*), capped at about 5.3x. The CPU baseline for the final application-level comparison (M3) will be re-measured on the VCK5000 host CPU (Intel Xeon Gold 6346), where `host.exe` runs.

## 3.3 Quantization quality

PSNR on the Y channel with a 2-pixel border crop (`model/eval_psnr.py`):

| Dataset | Bicubic | FP32 | INT8 | INT8 loss vs. FP32 |
|---|---:|---:|---:|---:|
| Set5 | 33.69 dB | 35.37 dB | **34.89 dB** | 0.48 dB |
| Set14 | 30.34 dB | 31.59 dB | **31.38 dB** | 0.21 dB |

The first per-tensor INT8 version lost **1.16 dB** on Set5. An ablation that quantized one part at a time showed that 0.93 dB came from the weights. One L2 output channel has weights up to 1.27 while the median channel reaches only 0.26, so a single per-tensor scale left most channels with about 25 of the 255 levels. **Cross-layer equalization** [R28] fixes this. It rescales each L2 output channel by 1/*s* and the matching L3 input channel by *s* (and likewise for L1 and L2), which leaves the FP32 output unchanged because ReLU passes positive scales through. That reduced the loss to 0.48 dB with **no change to the kernel interface**. The remaining loss is spread over the 7-bit input, weights, activations and output, about 0.1 dB each. INT8 stays 1.2 dB above bicubic on Set5.

# 4. Roofline analysis on the VCK5000

## 4.1 Platform parameters

| Parameter | Value | Source |
|---|---|---|
| Device | Versal AI Core `xcvc1902` | `platforminfo` on the course platform |
| Kernel clock | 200 MHz | course Makefile |
| DSP engines | 1,968 | Versal AI Core data sheet DS950 [R21] |
| **Compute roof** | 1,968 DSP x 1 INT8 MAC x 2 ops x 200 MHz = **787 GOPS** | (no DSP packing assumed) |
| **Memory roof, DDR** | 4 channels x DDR4-3200 x 8 B = **102.4 GB/s** | `platforminfo`: four channels of DDR4-3200 [R22] |
| Memory roof, one kernel port | 512 bit x 200 MHz = **12.8 GB/s** | one `m_axi` port per bundle |
| Ridge points | 787 / 102.4 = **7.7 OP/B** (DDR); 787 / 12.8 = **61 OP/B** (one port) | |

## 4.2 Roofline

![Roofline for ESPCN x2 L2 on the VCK5000. Dotted lines mark the arithmetic intensity of each layer and of the whole application. The V0 point is an HLS schedule estimate, not an on-board measurement.](figs/roofline.png){width=100%}

## 4.3 What the roofline shows

1. **L2 is compute-bound.** At 384 OP/B it sits far to the right of both ridge points, so the attainable performance is the 787 GOPS compute roof even with a single 512-bit port. Speedup has to come from more MACs per cycle and from reaching II = 1, not from more memory bandwidth. Wide ports still matter so that loads do not stall the compute pipeline.
2. **The whole application (207 OP/B) is also compute-bound**, even when every intermediate goes through DDR. Fusing layers would cut traffic further, but it is not needed for bandwidth.
3. **L1 (49 OP/B) and L3 (64 OP/B) are near the single-port ridge.** If they are moved to the FPGA later (stretch goal), L1 on one 512-bit port would be memory-bound and would need multiple ports or fusion with L2.
4. **Planned target.** A 32 x 16 = 512 MAC/cycle array gives 512 x 2 x 200 MHz = **205 GOPS**, or about **52 ms per frame** (26% of the compute roof, using about a quarter of the DSPs). That is 13x faster than the CPU's 15.5 GOPS for L2.

## 4.4 Early result: V0 HLS schedule

V0 (`pl_v0.cpp`) is a plain nested loop that reads every input and weight word directly from DDR, with interface pragmas only. `make hls` finished in 1.5 minutes with an estimated Fmax of 411 MHz. Applying the guideline's estimate (iterations x II + depth - 1) to the HLS schedule report:

| Loop | Iteration latency | Trip count | Notes |
|---|---:|---:|---|
| `ky_kx` (pipelined, 64 Cin MACs unrolled per tap) | 109 cycles | 1 per (pixel, Cout) | 9 taps x II 3 + depth 84 - 1 |
| `pixel_cout` (merged) | 190 cycles | 64 per output word | 109 + 81 for the bias read from DDR and requantize |
| `ofm_word` | 12,163 cycles | 145,800 | 2 pixels per 512-bit output word |
| **Total** | | | **1.77 G cycles = 8.9 s per frame, about 1.2 GOPS** |

The V0 point sits about 650x below the compute roof, for two identified reasons:

- **Memory latency, not bandwidth.** The `ky_kx` pipeline runs only 9 iterations but has a depth of 84 cycles, mostly DDR read latency, and the bias is re-read from DDR for every output value (81 cycles). About 85% of V0's cycles are spent waiting for memory.
- **The reduction dependency.** HLS reports `Unable to enforce a carried dependence constraint` between the adds on `acc` (`pl_v0.cpp:51`), so the tap loop reaches only II = 3. This is the loop-carried MAC dependency described in the guideline.

V1 addresses both. Weights and bias are loaded on chip once, and each tap's 64 products are summed by an adder tree into a partial sum before the single accumulation, which allows II = 1.

# 5. Progress against the timeline

| Item | Status |
|---|---|
| FP32 model trained; INT8 quantization with cross-layer equalization; T0 quality gate | Done |
| C++ golden model + shared `quant.h`; bit-exact with the Python reference (T1) | Done |
| Layer-by-layer profile (Apple M2) and roofline | Done (this report) |
| Kernel test harness: 15 seeded cases; self-test (a zero-output kernel must fail); mutation test (11 injected bugs, all caught) | Done |
| V0 kernel passing the harness; V0 HLS schedule analyzed | Done |
| XRT host program and per-version build flow | Done |
| **Next (M2):** V0 hardware emulation; V1 (on-chip buffers, adder tree, II = 1); V2 (line buffer); hardware emulation for each | Planned |
| **M3:** bitstreams, on-board runs, application-level analysis on the VCK5000 host | Planned |

# References

- **[R1]** W. Shi et al., "Real-Time Single Image and Video Super-Resolution Using an Efficient Sub-Pixel Convolutional Neural Network," CVPR 2016. arXiv:1609.05158
- **[R10]** B. Jacob et al., "Quantization and Training of Neural Networks for Efficient Integer-Arithmetic-Only Inference," CVPR 2018. arXiv:1712.05877
- **[R13]** E. Agustsson, R. Timofte, "NTIRE 2017 Challenge on Single Image Super-Resolution: Dataset and Study," CVPRW 2017.
- **[R17]** S. Williams, A. Waterman, D. Patterson, "Roofline: An Insightful Visual Performance Model for Multicore Architectures," CACM 52(4), 2009.
- **[R21]** AMD, *Versal AI Core Series Data Sheet: Overview* (DS950).
- **[R22]** AMD, *VCK5000 Versal Development Card* product brief; `platforminfo` output for the course Vitis platform (gen4x8 QDMA 2022.2).
- **[R28]** M. Nagel, M. van Baalen, T. Blankevoort, M. Welling, "Data-Free Quantization Through Weight Equalization and Bias Correction," ICCV 2019. arXiv:1906.04721
