# v0 · Scalar baseline: nested loops, every tap read from DDR

## 1. Change from the previous version

- What changed: first version. Plain nested loops `ofm_word → pixel → cout → ky → kx → cin`, interface pragmas only (`m_axi` on gmem0/1/2, `s_axilite` scalars). Added `loop_tripcount max=145800` on `ofm_word` so csynth reports a cycle count instead of `?`.
- Why: correctness baseline and the "before" point for the speedup table.
- Architecture doc row updated? [x] [01-architecture.md §6](../../docs/01-architecture.md) (V0 row)

## 2. Prediction (before building)

HLS flattens `ky`/`kx` into one pipelined loop `ky_kx` and fully unrolls `cin` (64 MACs per tap). First `make hls` (without tripcount): **Final II = 3, Depth = 84**, so `ky_kx` latency ≈ 9 × 3 + 83 = 110 cycles (csynth instance latency: 109).

| Loop / stage | Trip count | Expected II | Expected depth | Cycles |
|---|---:|---:|---:|---:|
| `ky_kx` (per output pixel × Cout) | 9 | 3 | 84 | ~110 |
| per (pixel, co) overhead: bias read + requant | 1 | – | TBD from csynth | TBD |
| `cout` × `pixel` × `ofm_word` | 32 × 2 × 145,800 = 9.33 M | – | – | ≥ 9.33 M × 110 ≈ **1.03 × 10⁹** |
| **Total predicted** | | | | **≥ 1.03 × 10⁹ (lower bound)** |

Predicted T_kernel ≥ 1.03e9 × 5 ns ≈ **5.1 s** → ≤ 10.75 GOP / 5.1 s ≈ **2.1 GOPS**.
The 84-cycle depth is mostly the AXI read latency HLS assumes. On the board, each `ifm`/`wts` read is a single beat, not a burst, so real DDR latency may push this higher. Refine the overhead row once the csynth report with tripcount is available.

Expected resources (rough): DSP ~64 (one unrolled 64-MAC tap) + requant multiplier, BRAM ~0 (no on-chip buffers).

## 3. Gate checklist ([02-test-plan.md §4](../../docs/02-test-plan.md))

```text
[x] T2 all cases pass on Mac          date: 2026-12-02  (15/15 + 11/11 mutants caught)
[x] T2 real_frame 540x540 on Mac      date: 2026-12-02
[ ] T3 make hls; II / depth recorded  date:   (first run done; re-run with tripcount)
[ ] T4 hw_emu TEST PASSED             date:   (required for v0 + final)
[ ] T5 board TEST PASSED on 540×540   date:
[ ] metrics.json filled
[ ] xclbin + util + timing rpts + hls.log + run.log saved here
[ ] pl_v0.cpp saved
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
| `ky_kx` | 3 | 84 | Baseline; no II target set. Find the II = 3 cause in `vitis_hls.log` (expected: the `acc` loop-carried dependency or two AXI reads per tap). V1 removes it |

## 5. Measured (T5)

| Metric | Value |
|---|---|
| T_kernel median (s) | |
| min / max (s) | |
| GOPS | |
| T_h2d / T_d2h (s) | |
| LUT / LUTAsMem / REG | |
| BRAM / URAM / DSP | |
| Freq (MHz) / WNS (ns) | |

## 6. Model vs. measured

- Measured cycles = T_kernel × 200 MHz = ______
- Model error = ______ %
- Explanation of the gap (burst stalls, missed II, fill/drain, host overhead, ...):

## 7. Lessons / surprises

-
