# v1 · On-chip weights + row tile, 32×16 PE array at II = 1

## 1. Change from the previous version

- What changed:
  - Weights (288 words) and bias (2 words) burst-loaded once into `wbuf[32][9]` (partitioned by Cout) and `bbuf[32]`.
  - Per output row: the 3 IFM rows it needs are burst-loaded into `rows[3][540]`; the output row is collected in `obuf[270]` and burst-written.
  - PE array To = 32 × Ti = 16 = **512 MACs/cycle** (D10). One pixel = 9 taps × 4 Cin chunks = 36 cycles.
  - The `compute` loop is flat over (x, tap, chunk) with `pipeline II=1`, so the pipeline fills once per row, not per pixel. Each Cout's 16 products go through an adder tree first, so the loop-carried dependency is a single add per Cout (fixes V0's II = 3).
- Why: V0 reads DDR for every tap and its tap loop runs at II = 3 with 64 MACs. V1 moves all operands on chip and raises MACs/cycle from ~21 to 512.
- Architecture doc row updated? [x] [01-architecture.md §6](../../docs/01-architecture.md) (V1 row already describes this)

## 2. Prediction (before building)

H = W = 540. Read latency per AXI burst assumed ~70 cycles (refine from the HLS depth of `load_px` / `store_row`).

| Loop / stage | Trip count | Expected II | Expected depth | Cycles |
|---|---:|---:|---:|---:|
| `load_wts` + `load_bias` (once) | 288 + 2 | 1 | ~70 | ~430 |
| `load_px` (per row, ×3 rows) | 540 | 1 | ~70 | 3 × 610 = 1,830 |
| `compute` (per row) | 540 × 36 = 19,440 | **1** | ~15 | 19,455 |
| `store_row` (per row) | 270 | 1 | ~70 | ~340 |
| per row total | | | | ~21,625 |
| **Total predicted** (× 540 rows) | | | | **≈ 11.7 M** |

Predicted T_kernel ≈ 11.7 M × 5 ns ≈ **58 ms** → 10.75 GOP / 0.058 s ≈ **184 GOPS**, about **88×** faster than the V0 prediction (≥ 5.1 s).
Compute is 90 % of the cycles. Load + store (≈ 10 %) are serialized with compute; V3 overlaps them.

Expected resources (rough): DSP ≈ 512 (MACs) + 64–128 (32 parallel 64-bit requant multiplies) ≈ 600–650 of 1,968. BRAM ≈ 48 (`rows`) + 8 (`obuf`) ≈ 56 BRAM36. `wbuf` (32 × 9 × 512 b) likely in LUTRAM/registers.

## 3. Gate checklist ([02-test-plan.md §4](../../docs/02-test-plan.md))

```text
[x] T2 all cases pass on Mac          date: 2026-12-02  (15/15 + real_frame 540x540)
[ ] T3 make hls; II / depth recorded  date:
[ ] T4 hw_emu TEST PASSED             date:   (random_small_1 and random_wide)
[ ] T5 board TEST PASSED on 540×540   date:
[ ] metrics.json filled
[ ] xclbin + util + timing rpts + hls.log + run.log saved here
[ ] pl_v1.cpp saved
```

## 4. HLS log (T3)

Pass condition: `compute` at **Final II = 1**. `load_wts`, `load_px`, `store_row` at II = 1. HLS finishes in under ~10 min.

```text

```

| Loop | Final II | Depth | Matches prediction? |
|---|---:|---:|---|
| `compute` | | | |
| `load_px` | | | |
| `store_row` | | | |
| `load_wts` | | | |

If `compute` misses II = 1: check the log for the dependency it names. Fallbacks, in order: (1) move the requant out of `compute` into a short per-pixel loop, (2) Ti = 8 (256 MACs/cycle, 72 cycles/pixel). Don't use `dependence ... false` on `acc`: the dependency is real, and hiding it gives wrong results on hardware.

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
- Explanation of the gap:

## 7. Lessons / surprises

-
