---
title: "INT8 Super-Resolution Convolution Accelerator on the AMD VCK5000"
subtitle: "ENGN 2911X Final Project: Proposal (self-designed track)"
author: "Ailisha Shukla, Brown ID: 140842768, Team: solo"
date: "November 2026"
---

# 1. Project scope and target application

**Problem.** Phones and browsers spend bandwidth downloading full-resolution images. If an image is sent at half resolution (4x fewer pixels) and upscaled on the device by a small neural network, the transfer shrinks, but the upscaling compute then has to run somewhere cheap. This project builds and characterizes the core compute engine of such an accelerator.

**Target application.** ESPCN x2 super-resolution [R1] on the luminance (Y) channel, quantized to INT8. The network has three convolution layers and a pixel-shuffle output:

| Layer | Operation | Shape (k x k, Cin to Cout) | Activation |
|---|---|---|---|
| L1 | conv | 5x5, 1 to 64 | ReLU |
| L2 | conv | 3x3, 64 to 32 | ReLU |
| L3 | conv | 3x3, 32 to 4 | none |
| PS | pixel shuffle | 4 channels to 1 channel at 2x resolution | none |

Two changes from the paper keep INT8 simple. ReLU replaces tanh, since it folds into the INT8 clamp, and only the Y channel is processed, with chroma upscaled by bicubic as is standard in SR work. The whole model has about 21K parameters, so every weight fits on chip.

**Scope (the deliverable).** An HLS kernel `conv3x3_l2` for layer L2 on the VCK5000 programmable logic (Vitis 2022.2, 200 MHz), plus a `host.cpp` that runs it over XRT. The kernel takes INT8 feature maps and weights and must match a quantized C++ golden model **bit for bit**. The host runs the full network (L1, L3 and pixel shuffle on the CPU), so performance is reported for both the kernel and the whole application. AI Engines, camera and display paths, and other boards are out of scope.

**Status at proposal time.** The FP32 model is trained on DIV2K [R13] (best checkpoint at 4,000 iterations: Set5 35.37 dB vs. 33.69 dB for bicubic), quantized to INT8, and cross-checked. The Python integer reference and the C++ golden model agree bit for bit (T1). A kernel test harness, a V0 kernel that passes it, and the XRT host program already exist.

# 2. Profiling the target application

## 2.1 Analytical workload (540x540 input to 1080x1080 output)

| Layer | MACs per pixel | MACs per frame | Share of MACs |
|---|---:|---:|---:|
| L1 5x5, 1 to 64 | 1,600 | 0.47 G | 7.6% |
| **L2 3x3, 64 to 32** | **18,432** | **5.37 G** | **87.0%** |
| L3 3x3, 32 to 4 | 1,152 | 0.34 G | 5.4% |
| Pixel shuffle | 0 (reindex only) | 0 | 0% |
| **Total** | 21,184 | **6.18 GMAC = 12.35 GOP** | 100% |

## 2.2 Measured CPU profile (manual timers)

Each layer of the C++ golden model was timed with `std::chrono` (`golden/profile_cpu.cpp`), single thread, `-O2`, median of 3 runs on a 540x540 frame, on an Apple M2 laptop. Outputs are bit-exact with the golden model.

Loop order matters a lot on a CPU. With the golden model's loop order (Cin innermost), L1 has only one input channel, so its inner loop does not vectorize and L1 looks like 61% of the time. A fair baseline therefore uses the faster of two loop orders per layer:

| Layer | Golden order (s) | Cout-innermost (s) | **Best (s)** | **Share of time** | GOP/s |
|---|---:|---:|---:|---:|---:|
| L1 | 1.190 | 0.087 | **0.087** | 10.1% | 10.7 |
| **L2** | 0.696 | 1.290 | **0.696** | **81.0%** | 15.5 |
| L3 | 0.075 | 0.488 | **0.075** | 8.8% | 8.9 |
| Pixel shuffle | 0.0003 | 0.0003 | 0.0003 | 0.0% | - |
| **Total** | 1.961 | 1.865 | **0.859** | 100% | |

# 3. Why accelerate L2

1. **It dominates.** L2 is 87% of the MACs and 81% of the measured CPU time.
2. **Amdahl's law.** Accelerating only L2 by a factor *s* gives an application speedup of 1 / (0.19 + 0.81 / *s*) using the measured time share, capped at about 5.3x (7.7x using the MAC share). That is a worthwhile gain from a single kernel, and L1 and L3 can reuse the same engine later as a stretch goal.
3. **It maps well to the PL.** A 3x3 conv with 64 input channels has high data reuse: each input pixel is used 9 x 32 times. In the HWC layout, one pixel's 64 INT8 channels fill exactly one 512-bit word, which matches the wide AXI ports from the labs. All 18.4K INT8 weights fit on chip.
4. **ESPCN avoids hard layers.** Its pixel-shuffle output is a pure reindex, unlike the transposed convolution in FSRCNN [R2], which is awkward in HLS.

# 4. Expected delivery and evaluation

**Planned versions.**

| Version | Change | Purpose |
|---|---|---|
| V0 | Straight nested loops reading DDR directly; interface pragmas only | Correctness baseline on hardware |
| V1 | Weights, bias and input tiles in on-chip buffers; `pipeline II=1`; unroll and partition over Cin and Cout; adder-tree reduction | Main compute speedup |
| V2 | Line-buffer streaming of the input (each pixel read once), 512-bit ports | Remove load stalls |
| V3 | `dataflow` with `hls::stream` stages (read, window, PE array, write) | Overlap memory and compute |
| V4 (stretch) | Same engine for L1 and L3, or a fused L1, L2, L3 pipeline | Raise the Amdahl cap |

**How to evaluate the project.**

| Criterion | Measurement | Pass condition |
|---|---|---|
| Correctness | Kernel output vs. C++ INT8 golden model, on seeded test vectors and the full 540x540 frame | Bit-exact (0 mismatches); host prints `TEST PASSED!` |
| Image quality | PSNR on Set5 and Set14 (Y, 2-pixel border crop): bicubic vs. FP32 vs. INT8 | INT8 within 0.5 dB of FP32 and at least 1.0 dB above bicubic |
| Kernel performance | XRT host timer around the kernel; GOPS = 2 x MACs / time | Each version faster than the previous; final version near the target of about 205 GOPS (about 52 ms per frame) for a 512 MAC/cycle array |
| Explainability | Analytical cycle model per version from the HLS schedule (iterations x II + depth - 1) | Within about 20% of on-board time |
| Implementation | Routed utilization and timing reports | 200 MHz, WNS of 0 or more |
| Application | End-to-end frame time, CPU-only vs. CPU + FPGA (including transfers) | Speedup and fps reported against the Amdahl bound |

Correctness is tested before hardware. A laptop harness compiles each kernel version as plain C++ and compares it with the golden model on 15 seeded cases (impulses, borders, odd sizes, minimum frame, rounding, saturation, random weights). A mutation test injects 11 known bugs into V0 and checks that the harness catches every one.

# 5. Timeline

| Milestone | Due | Expected results |
|---|---|---|
| Proposal | [FILL IN] | Scope, target application, CPU profile, kernel choice, evaluation plan (this document) |
| M1 | [FILL IN] | Layer-by-layer kernel information, roofline on the VCK5000, quantization quality, V0 HLS schedule |
| M2 | [FILL IN] | V1 and V2 (V3 if time allows) passing the local harness and **hardware emulation**; HLS II and depth analysis per version |
| M3 | [FILL IN] | Bitstreams and on-board runs for every version, layouts, results table, analytical vs. measured model, application-level analysis, submission zip |

# 6. Background, related work and tools

**Related work.** Efficient SR networks such as FSRCNN [R2] and ESPCN [R1] do most of their computation at low resolution, and ESPCN's sub-pixel (pixel-shuffle) output avoids the transposed convolutions that complicate FPGA mapping [R7]. INT8 integer-only inference [R10] has been shown to preserve SR quality on mobile accelerators [R3, R5]. Prior FPGA SR accelerators use line-buffered streaming so that no full frame is stored in DRAM [R6, R7], reaching FHD to 4K at 60 fps with custom lightweight networks [R6]. This project follows the roofline-guided loop-unrolling method of Zhang et al. [R18] to size a 3x3 convolution engine for the dominant ESPCN layer on the VCK5000. It can be compared with an HLS FSRCNN implementation [O4] and a Vitis AI DPU deployment on the same board [O5].

**Tools.** PyTorch (training, quantization), NumPy (integer reference), C++17 (golden model and profiling), Vitis and Vitis HLS 2022.2, XRT, Vivado (layouts). Datasets: DIV2K [R13] for training, Set5 [R15] and Set14 [R16] for evaluation.

# Supplement: references

- **[R1]** W. Shi et al., "Real-Time Single Image and Video Super-Resolution Using an Efficient Sub-Pixel Convolutional Neural Network," CVPR 2016. arXiv:1609.05158
- **[R2]** C. Dong, C. C. Loy, X. Tang, "Accelerating the Super-Resolution Convolutional Neural Network," ECCV 2016. arXiv:1608.00367
- **[R3]** G. Berger et al., "QuickSRNet: Plain Single-Image Super-Resolution Architecture for Faster Inference on Mobile Platforms," 2023. arXiv:2303.04336
- **[R5]** A. Ignatov et al., "Real-Time Quantized Image Super-Resolution on Mobile NPUs, Mobile AI 2021 Challenge: Report," CVPRW 2021. arXiv:2105.07825
- **[R6]** Y. Kim, J.-S. Choi, M. Kim, "A Real-Time Convolutional Neural Network for Super-Resolution on FPGA With Applications to 4K UHD 60 fps Video Services," IEEE TCSVT 29(8), 2019.
- **[R7]** J.-W. Chang, K.-W. Kang, S.-J. Kang, "An Energy-Efficient FPGA-based Deconvolutional Neural Networks Accelerator for Single Image Super-Resolution," IEEE TCSVT 2018. arXiv:1801.05997
- **[R10]** B. Jacob et al., "Quantization and Training of Neural Networks for Efficient Integer-Arithmetic-Only Inference," CVPR 2018. arXiv:1712.05877
- **[R13]** E. Agustsson, R. Timofte, "NTIRE 2017 Challenge on Single Image Super-Resolution: Dataset and Study," CVPRW 2017.
- **[R15]** M. Bevilacqua et al., "Low-Complexity Single-Image Super-Resolution based on Nonnegative Neighbor Embedding," BMVC 2012.
- **[R16]** R. Zeyde, M. Elad, M. Protter, "On Single Image Scale-Up Using Sparse-Representations," Curves and Surfaces 2010.
- **[R18]** C. Zhang et al., "Optimizing FPGA-based Accelerator Design for Deep Convolutional Neural Networks," FPGA 2015.
- **[O4]** AMIQ Consulting, "How to accelerate an image upscaling CNN on FPGA using HLS," 2021. github.com/amiq-consulting/image-upscaling-CNN
- **[O5]** "Deploying super-resolution algorithms on VCK5000," Hackster.io. hackster.io/freya-wang/deploying-super-resolution-algorithms-on-vck5000-be9c49
