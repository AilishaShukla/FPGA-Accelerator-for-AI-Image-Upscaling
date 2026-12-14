# v2 · Line buffer + 32×32 PE array (1024 MACs/cycle)

## 1. Change from the previous version

- What changed:
  - **Line buffer:** `lbuf[3][540]` is a circular buffer; IFM row `iy` lives in slot `iy % 3`. Each output row loads only the new bottom row `y + 1`, so every IFM word is read from DDR once (V1 read each row 3 times: 1,620 beats per output row → 540).
  - **PE array:** To = 32 × Ti = 32 = **1024 MACs/cycle**. One pixel = 9 taps × 2 Cin chunks = **18 cycles** (V1: 36).
  - Load → compute → store are still serialized per row (no dataflow).
- Why: in V1, compute is 90 % of the cycles. V1 uses 586 / 1968 DSPs, so doubling Ti fits. The line buffer removes 2/3 of the IFM reads. See D20.
- Architecture doc row updated? [x] [01-architecture.md §6](../../docs/01-architecture.md)

## 2. Prediction (before building)

Calibrated on V1's measured 21,778 cycles/row: V1's model has 19,477 compute cycles per row, so its 4 bursts per row (3 loads + 1 store, 1,890 beats) cost ≈ 2,300 cycles, i.e. ≈ 100 cycles of fixed overhead per burst.

| Loop / stage | Trip count | Expected II | Expected depth | Cycles |
|---|---:|---:|---:|---:|
| `load_wts` + `load_bias` + prime row 0 (once) | 288 + 2 + 540 | 1 | ~100 per burst | ~1,100 |
| `load_px` (per row, 1 row) | 540 | 1 | ~100 | 640 |
| `compute` (per row) | 540 × 18 = 9,720 | **1** | ~40 | 9,760 |
| `store_row` (per row) | 270 | 1 | ~100 | 370 |
| per row total | | | | ~10,770 |
| **Total predicted** (× 540 rows) | | | | **≈ 5.82 M** |

Predicted T_kernel ≈ 5.82 M × 5 ns ≈ **29.1 ms** → 10.75 GOP / 0.0291 s ≈ **369 GOPS**, **≈ 2.0×** faster than V1 (58.8 ms measured).
Compute is 91 % of the cycles. I/O (≈ 9 %) is still serialized; overlapping it with dataflow (V3) would give at most ≈ 26 ms.

Expected resources: DSP ≈ 1024 + ~74 (requant) ≈ 1,100 of 1,968 (56 %). BRAM about the same as V1 (`lbuf` 3 × 540 × 512 b; `obuf`). Timing risk: V1 closed with WNS +0.111 ns. The adder tree is one level deeper; HLS should pipeline it (watch the `compute` depth).

## 3. Gate checklist ([02-test-plan.md §4](../../docs/02-test-plan.md))

```text
[x] T2 all cases pass on Mac          date: 2026-12-08  (15/15 + real_frame 540x540)
[x] T3 make hls; II / depth recorded  date: 2026-12-08
[ ] T4 hw_emu TEST PASSED             date:   (optional for v2; final version)
[x] T5 board TEST PASSED on 540×540   date: 2026-12-10  (0 / 9,331,200 mismatches)
[x] metrics.json filled
[x] xclbin + util + timing rpts + hls.log + run.log saved here
[x] pl_v2.cpp saved
```

## 4. HLS log (T3)

Pass condition: `compute` at **Final II = 1**; `load_px`, `store_row`, `load_wts` at II = 1.

```text
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 3, loop 'load_wts'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 3, loop 'load_bias'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 3, loop 'load_px'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 3, loop 'load_px'
INFO: [v++ 200-1470] Pipelining result : Target II = 0, Final II = 1, Depth = 6, function 'requantize_relu'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 37, loop 'compute'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 3, loop 'store_row'
```

`load_px` appears twice because `load_row` is inlined at both call sites (prime row 0, and the per-row load of row y + 1).

| Loop | Final II | Depth | Matches prediction? |
|---|---:|---:|---|
| `compute` | 1 | 37 | Yes (predicted II 1, depth ~40). Same depth as V1: the extra adder-tree level did not lengthen the pipeline |
| `load_px` | 1 | 3 | Yes. The HLS depth excludes DDR latency; the ~100-cycle per-burst cost comes from V1's board calibration |
| `store_row` | 1 | 3 | Yes |
| `load_wts` | 1 | 3 | Yes |

Per-row model with HLS depths: 9,720 + 36 (compute) + 540 + ~100 (load) + 270 + ~100 (store) ≈ 10,766 cycles → 540 rows ≈ **5.81 M cycles ≈ 29.1 ms**.

## 5. Measured (T5)

| Metric | Value |
|---|---|
| T_kernel median (s) | 0.029000 (10 runs + 1 warm-up, spread 0.0 %) |
| min / max (s) | 0.028994 / 0.029007 |
| GOPS | 370.7 |
| T_h2d / T_d2h (s) | 0.001934 / 0.000805 |
| LUT / LUTAsMem / REG | 68,303 / 19,580 / 90,701 |
| BRAM / URAM / DSP | 106 / 0 / 1,094 (55.6 %) |
| Freq (MHz) / WNS (ns) | 200 / +0.148 (TNS 0, WHS +0.010), routed, build 2026-12-09 |

Sources: `run.log`, `impl_1_full_util_routed.rpt`, `impl_1_..._timing_summary_routed.rpt` (routed, whole design incl. platform shell).

## 6. Model vs. measured

- Measured cycles = T_kernel × 200 MHz = 5,800,065 (10,741 per row)
- Model error = model 5,813,640 (10,766 per row × 540, 29.07 ms) vs. measured 5,800,065: **+0.2 %**
- Explanation of the gap: the model uses V1's ≈ 100 cycles of fixed cost per burst. V2 measures ≈ 88 per burst (10,741 − 9,756 compute − 540 load − 270 store = 175 cycles over 2 bursts). Compute is 9,756 / 10,741 = **91 %** of each row, as predicted. Speedup over V1: 58.801 / 29.000 = **2.03×**.

## 7. Lessons / surprises

- The model from V1's board calibration predicted V2 within 0.2 %, before the build.
- Doubling Ti (16 → 32) added 508 DSPs (586 → 1,094, close to the ≈ 1,100 predicted) and only ≈ 10 k LUTs. BRAM stayed at 106: the 3-row line buffer is the same size as V1's 3-row tile.
- Timing got slightly better (WNS +0.111 → +0.148 ns) even with the deeper adder tree; the `compute` depth stayed at 37.
- The remaining 9 % is serialized I/O, so dataflow (V3) can only reach ≈ 26 ms (≤ 10 %).
