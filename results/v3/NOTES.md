# v3 · Dataflow: read → compute → write, I/O overlapped with compute

## 1. Change from the previous version

- What changed:
  - **Dataflow:** three stages run at the same time, joined by `hls::stream<block_t>` (depth 64): `read_ifm` (one burst of all H·W IFM words), `compute` (V2's 32×32 PE array, 18 cycles/pixel), `write_ofm` (one burst of all H·W/2 OFM words).
  - **Line buffer filled inside the compute loop:** step 1 of pixel x stores column x + 1 of row y + 1 (pixel 0 also stores column 0 at step 0). The earliest read of a stored word is 14 iterations later, declared with `dependence ... RAW distance = 14`.
  - V2's per-row `load_px` (540 cycles + ≈ 88 burst cost) and `store_row` (270 + ≈ 88) are gone.
- Why: V2 measured 10,741 cycles/row, and ≈ 985 of them (9 %) are serialized row I/O. See D21.
- Architecture doc row updated? [x] [01-architecture.md §6](../../docs/01-architecture.md)
- Stream counts: `ifm_s` H·W written / W + (H − 1)·W = H·W read; `ofm_s` H·W/2 written / H·W/2 read.

## 2. Prediction (before building)

| Loop / stage | Trip count | Expected II | Expected depth | Cycles |
|---|---:|---:|---:|---:|
| `load_wts` + `load_bias` (once, before the stream is read) | 288 + 2 | 1 | ~100 (burst) | ~400 |
| `prime_row0` (once) | 540 | 1 | ~100 (first `read_ifm` burst) | ~640 |
| `compute` (per row, I/O hidden) | 540 × 18 = 9,720 | **1** | ~40 | 9,760 |
| `read_ifm` / `write_ofm` | 291,600 / 145,800 | 1 | – | overlapped |
| final `write_ofm` drain | | | ~100 | ~100 |
| **Total predicted** | 540 × 9,760 + ~1,140 | | | **≈ 5.27 M** |

Predicted T_kernel ≈ 5.27 M × 5 ns ≈ **26.4 ms** → 10.75 GOP / 0.0264 s ≈ **408 GOPS**, **≈ 1.10×** faster than V2 (29.0 ms measured).
Compute is ≈ 99.8 % of the cycles; this is the compute bound of the 32×32 array (540 × 540 × 18 = 5.25 M cycles).

Expected resources: DSP ≈ V2 (1,094). BRAM ≈ V2 minus `obuf`, plus two 64-deep 512-bit FIFOs. Timing risk is low (same PE array as V2, WNS +0.148).
Risks: (1) HLS ignores the `dependence` pragma and raises `compute` to II > 1 (check T3); (2) a count mismatch hangs the board (T2 checks the counts; T4 hw_emu confirms).

## 3. Gate checklist ([02-test-plan.md §4](../../docs/02-test-plan.md))

```text
[x] T2 all cases pass on Mac          date: 2026-12-10  (15/15 + real_frame 540x540, no stream count mismatch)
[x] T3 make hls; II / depth recorded  date: 2026-12-10  (compute II 1, depth 38; HLS 4 m 38 s)
[x] T4 hw_emu TEST PASSED             date: 2026-12-11  (random_small_1, 0 / 8,192; hw_emu_small.log)
[x] T5 board TEST PASSED on 540×540   date: 2026-12-11  (0 / 9,331,200)
[x] metrics.json filled               date: 2026-12-11
[x] xclbin + util + timing rpts + hls.log + run.log saved here
[x] pl_v3.cpp saved
```

## 4. HLS log (T3)

Pass condition: `compute` at **Final II = 1**; `read_ifm`, `write_ofm`, `prime_row0`, `load_wts` at II = 1; dataflow recognized (no "non-canonical" warning).

```text
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 3, loop 'read_ifm'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 3, loop 'load_wts'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 3, loop 'load_bias'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 2, loop 'prime_row0'
INFO: [v++ 200-1470] Pipelining result : Target II = 0, Final II = 1, Depth = 6, function 'requantize_relu'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 38, loop 'compute'
INFO: [v++ 200-1470] Pipelining result : Target II = 1, Final II = 1, Depth = 3, loop 'write_ofm'
INFO: [v++ 200-790] **** Loop Constraint Status: All loop constraints were satisfied.
```

All loops at II = 1, no dataflow or "non-canonical" warnings. The `dependence lbuf inter RAW distance=14` pragma was accepted: `compute` keeps II = 1 although it writes the line buffer it reads. Depth 38 (V2: 37). Estimated Fmax 22.24 MHz, the same meaningless estimate as V1/V2 (all close at 200 MHz after routing).

## 5. Measured (T5)

| Metric | Value |
|---|---|
| T_kernel median (s) | 0.026418 (10 runs + 1 warm-up, spread 0.0 %) |
| min / max (s) | 0.026415 / 0.026425 |
| GOPS | 406.9 |
| T_h2d / T_d2h (s) | 0.001944 / 0.000850 |
| LUT / LUTAsMem / REG | 70,287 / 19,674 / 91,189 |
| BRAM / URAM / DSP | 113.5 / 0 / 1,095 |
| Freq (MHz) / WNS (ns) | 200 / +0.123 (TNS 0, WHS +0.011) |

Sources: `run.log`, `impl_1_full_util_routed.rpt`, `impl_1_..._timing_summary_routed.rpt` (routed, whole design incl. platform shell).

## 6. Model vs. measured

- Measured cycles = T_kernel × 200 MHz = **5,283,560** (9,784 per row)
- Model with the HLS depth: 540 rows × (9,720 + 38 − 1) + ≈ 1,140 one-time (weights, bias, row 0 prime, final drain) = **5,269,920** → model error **−0.26 %**.
- Explanation of the gap: ≈ 27 cycles per row (13.6 k total) the model does not count. The compute loop is re-entered for each row, so the pipeline fills and drains 540 times (the model has that), plus a few cycles of stream handshake between rows and the occasional `read_ifm` stall when DDR is slower than the 1-word-per-18-cycles the compute loop consumes. I/O is otherwise fully hidden: 99.7 % of the cycles are the compute bound 540 × 540 × 18 = 5.249 M.

## 7. Lessons / surprises

- Prediction (26.4 ms, 408 GOPS, 1.10×) matched within 0.3 %: measured 26.418 ms, 406.9 GOPS, **1.098× over V2**. Removing the serialized per-row load/store (≈ 10 % of V2) was exactly what dataflow could recover; the rest is the compute bound of the 32×32 array.
- Overall: **7,521× over V0**, **119.7× over the VCK host CPU** for L2 (3.163 s single thread).
- Resources barely moved from V2 (DSP 1,094 → 1,095, BRAM 106 → 113.5 for the two stream FIFOs and the line buffer). Timing still closes with WNS +0.123.
- Next step would be a larger PE array (DSPs are at 56 %) or overlapping consecutive frames; I/O is no longer the limit.
