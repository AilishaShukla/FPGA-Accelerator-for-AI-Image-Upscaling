# v0 · Scalar baseline: nested loops, every tap read from DDR

## 1. Change from the previous version

- What changed: first version. Plain nested loops `ofm_word → pixel → cout → ky → kx → cin`, interface pragmas only (`m_axi` on gmem0/1/2, `s_axilite` scalars). Added `loop_tripcount max=145800` on `ofm_word` so csynth reports a cycle count instead of `?`.
- Why: correctness baseline and the "before" point for the speedup table.
- Architecture doc row updated? [x] [01-architecture.md §6](../../docs/01-architecture.md) (V0 row)

## 2. Prediction (before building)

HLS flattens `ky`/`kx` into one pipelined loop `ky_kx` and fully unrolls `cin` (64 MACs per tap). From the csynth schedule (`results/profile/csynth_v0.rpt`, analyzed in the M1 report §4.4):

| Loop / stage | Trip count | II | Depth / iteration latency | Cycles |
|---|---:|---:|---:|---:|
| `ky_kx` (per pixel × Cout) | 9 | 3 | 84 | 9 × 3 + 84 − 1 = 109 |
| `pixel_cout` (merged; + bias read from DDR + requant) | 64 per output word | – | 190 | 64 × 190 = 12,160 |
| `ofm_word` | 145,800 | – | 12,163 | 1.77 G |
| **Total predicted** | | | | **≈ 1.77 × 10⁹** |

Predicted T_kernel ≈ 1.77e9 × 5 ns ≈ **8.9 s** → 10.75 GOP / 8.9 s ≈ **1.2 GOPS**.
About 85 % of the cycles are memory waits: the 84-cycle `ky_kx` depth is mostly DDR read latency, and the bias is re-read from DDR for every output value (81 cycles). On the board each read is a single beat, so real DDR latency may push this higher.

Expected resources (rough): DSP ~64 (one unrolled 64-MAC tap) + requant multiplier, BRAM ~0 (no on-chip buffers).

## 3. Gate checklist ([02-test-plan.md §4](../../docs/02-test-plan.md))

```text
[x] T2 all cases pass on Mac          date: 2026-12-02  (15/15 + 11/11 mutants caught; re-run after D22)
[x] T2 real_frame 540x540 on Mac      date: 2026-12-02
[x] T3 make hls; II / depth recorded  date: 2026-12-10  (D22 build: no loop pipelined; latencies in csynth.rpt)
[ ] T4 hw_emu TEST PASSED             date:   (D22 build not run in hw_emu: ~35 M cycles even on random_small_1; the pre-D22 build failed hw_emu 99/8192)
[x] T5 board TEST PASSED on 540×540   date: 2026-12-10  (0 / 9,331,200; random_small_1 0 / 8,192)
[x] metrics.json filled               date: 2026-12-10
[x] xclbin + util + timing rpts + hls.log + run.log saved here
[x] pl_v0.cpp saved
```

## 4. HLS log (T3)

First run (before tripcount), from `results/profile/hls_v0.log`:

```text
INFO: [v++ 200-1470] Pipelining result : Target II = NA, Final II = 3, Depth = 84, loop 'ky_kx'
INFO: [v++ 200-790] **** Loop Constraint Status: All loop constraints were NOT satisfied.
INFO: [v++ 200-789] **** Estimated Fmax: 411.00 MHz
```

| Loop | Final II | Depth | Matches prediction? |
|---|---:|---:|---|
| `ky_kx` | 3 | 84 | Baseline; no II target. HLS: `Unable to enforce a carried dependence constraint` on `acc` (`pl_v0.cpp`, the `+=`), the loop-carried MAC dependency. V1 removes it with an adder tree |

**D22 rebuild (2026-12-10):** the v++ HLS log (`hls.log`) has **no `Pipelining result` lines**: `pipeline off` on `ky`/`kx` also stopped HLS from auto-pipelining or unrolling the 64-iteration `cin` loop inside `kx`. The routed design has only **11 DSPs**, so the `cin` MACs run one after another. Estimated Fmax 411 MHz; all loop constraints satisfied.

## 5. Measured (T5)

D22 build, `real_frame` 540×540, 1 run + 1 warm-up (each run takes 199 s).

| Metric | Value |
|---|---|
| T_kernel median (s) | 198.690760 (1 run + 1 warm-up) |
| min / max (s) | 198.690760 / 198.690760 |
| GOPS | 0.054 |
| T_h2d / T_d2h (s) | 0.001954 / 0.000851 |
| LUT / LUTAsMem / REG | 25,763 / 3,052 / 39,405 |
| BRAM / URAM / DSP | 55 / 0 / 11 |
| Freq (MHz) / WNS (ns) | 200 / +0.159 (TNS 0, WHS +0.015) |

`random_small_1` (16×16): 0.174488 s, 34,897,535 cycles, 0 / 8,192 mismatches.
Sources: `run.log`, `run_small.log`, `impl_1_full_util_routed.rpt`, `impl_1_..._timing_summary_routed.rpt` (routed, whole design incl. platform shell).

## 6. Model vs. measured

- Measured cycles = T_kernel × 200 MHz = **39,738,151,912** → **4,259 cycles per output value** (9,331,200 outputs). The small frame gives 34,897,535 / 8,192 = 4,260, so the cost per output does not depend on frame size: no bursts and no reuse, every output pays the same fixed sequence.
- Model (from `csynth.rpt`, D22 build; no loop is pipelined, so each level = trip × iteration latency + small overhead):

| Loop | Trip | Iteration latency | Loop latency | Where the cycles go |
|---|---:|---:|---:|---|
| `cin` | 64 | 6 | 384 | one unpipelined 8-bit MAC per 6 cycles |
| `kx` | 3 | 462 | 1,386 | 384 MACs + 78: IFM read (gmem0) and weight read (gmem1) from DDR |
| `ky` | 3 | 1,389 | 4,167 | 3 × 462 + 3 loop overhead |
| `cout` | 32 | 4,247 | 135,904 | 4,167 + 80: bias read from DDR + requant |
| `pixel` | 2 | 135,941 | 271,882 | |
| `ofm_word` | 145,800 | 271,885 | **39,640,833,000** | + OFM write |

- Predicted 39.641 G cycles = **198.20 s** vs. measured 39.738 G = 198.69 s: model error **−0.24 %**. Per output 4,248 predicted vs. 4,259 measured: the ≈ 10 extra cycles (4,258.6 − 4,248.2) are board DDR latency beyond what HLS assumes for the 19 single-beat reads.
- 81 % of the cycles are the serialized `cin` MACs (9 × 384 = 3,456 of 4,248 per output); 18 % are DDR round trips (9 × 78 + 80 = 782); the rest is loop overhead.
- Versus the first (pipelined, wrong) build: 4,259 vs. 193 cycles per output, 22× slower. Correctness cost the auto-pipelining and the `cin` unroll.

## 7. Lessons / surprises

- **First hw build (2026-12-10) FAILED on the board:** `random_small_1` 243 / 8192 mismatches (e.g. (0,1,3) fpga 11 golden 12; (0,7,3) fpga 16 golden 8), t_kernel 7.983 ms, 1,596,567 cycles (≈ 195 cycles per pixel per Cout). `real_frame` (3 runs + warm-up): **35,056 / 9,331,200 mismatches** (all ±1–2), t_kernel median 9.010843 s, 1,802,168,573 cycles (prediction ≈ 1.77 G, +1.8 %), 1.193 GOPS. hw_emu failed too (99 / 8192, different channels), so it is a real RTL-vs-C mismatch, not an emulator artifact.
- Cause (most likely): HLS auto-flattened `ky`/`kx` into `ky_kx` and pipelined it (II 3, depth 84) around a **conditional** m_axi read (`continue` on padding taps). `diag_mismatch.py` on the board output: only 97 / 243 wrong values fit a single dropped/doubled tap or a dropped bias; 146 fit none; edge columns x = 0 and 15 have **no** errors; errors cluster on co 3, 11, 19, 27, 21, 29. So `continue` alone does not explain it. Fix D22: `pipeline off` on `ky`/`kx` **and** read-then-mask padding. T2 15/15 and mutation 11/11 pass. The cycle prediction in §2 is for the first (pipelined) build; the new one comes from the rebuilt HLS log.
- **D22 build PASSED on the board (2026-12-10):** 0 mismatches on both vectors, but 198.7 s per frame (22× slower than the wrong build). `pipeline off` on the outer tap loops also serialized the inner `cin` loop (11 DSPs). A version that keeps the fix but still pipelines `cin` (`pipeline II=1` on `cin`, or `unroll` on `cin` only) would be about 20× faster; not rebuilt, since V0 is only the baseline. Speedups: V1 3,379×, V2 6,851× over this V0.
