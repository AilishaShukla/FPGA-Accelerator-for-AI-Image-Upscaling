"""Explain the mismatches between an FPGA L2 output and the golden output.

usage: python3 diag_mismatch.py <vector_dir> <fpga_l2_out.bin>

Plain Python (no numpy); meant for small frames such as random_small_1.
For every wrong value it tests simple hypotheses (one tap dropped, one tap
counted twice, bias dropped) and prints where the wrong values sit
(rows, columns, channels, byte offsets), so the cause can be told apart:
scattered + "tap dropped" -> pipeline/RTL; one contiguous byte range -> memory.
"""
import struct
import sys
from collections import Counter

CIN, COUT, K = 64, 32, 3


def rd(path, fmt):
    data = open(path, "rb").read()
    return list(struct.unpack(f"<{len(data) // struct.calcsize(fmt)}{fmt}", data))


def requant(acc, mult, shift):
    v = (acc * mult + (1 << (shift - 1))) >> shift
    return max(0, min(127, v))


def main():
    vdir, got_path = sys.argv[1], sys.argv[2]
    h, w = map(int, open(f"{vdir}/shape.txt").read().split())
    x = rd(f"{vdir}/l1_out.bin", "b")
    wt = rd(f"{vdir}/l2_w.bin", "b")
    b = rd(f"{vdir}/l2_b.bin", "i")
    qp = rd(f"{vdir}/qparams.bin", "i")
    mult, shift = qp[2], qp[3]
    gold = rd(f"{vdir}/l2_out.bin", "b")
    got = rd(got_path, "b")
    assert len(got) == len(gold) == h * w * COUT, (len(got), len(gold))

    def taps(y, xx, co):
        out = []
        for ky in range(K):
            for kx in range(K):
                iy, ix = y + ky - 1, xx + kx - 1
                if not (0 <= iy < h and 0 <= ix < w):
                    out.append(0)
                    continue
                xo = (iy * w + ix) * CIN
                wo = (co * 9 + ky * 3 + kx) * CIN
                out.append(sum(x[xo + c] * wt[wo + c] for c in range(CIN)))
        return out

    bad = [i for i in range(len(gold)) if got[i] != gold[i]]
    print(f"frame {h}x{w}: {len(bad)} / {len(gold)} values wrong")
    if not bad:
        return
    hyp = Counter()
    rows, cols, chans, words = Counter(), Counter(), Counter(), Counter()
    for i in bad:
        p, co = divmod(i, COUT)
        y, xx = divmod(p, w)
        rows[y] += 1
        cols[xx] += 1
        chans[co] += 1
        words[i // 64] += 1
        t = taps(y, xx, co)
        acc = b[co] + sum(t)
        assert requant(acc, mult, shift) == gold[i], "golden file disagrees with this script"
        found = []
        for k in range(9):
            if t[k] and requant(acc - t[k], mult, shift) == got[i]:
                found.append(f"tap{k} dropped")
            if t[k] and requant(acc + t[k], mult, shift) == got[i]:
                found.append(f"tap{k} doubled")
        if requant(acc - b[co], mult, shift) == got[i]:
            found.append("bias dropped")
        hyp[" | ".join(found) if found else "none of the simple hypotheses"] += 1

    print("\nwrong values per output row y:", dict(sorted(rows.items())))
    print("wrong values per column x:    ", dict(sorted(cols.items())))
    print("wrong values per channel co:  ", dict(sorted(chans.items())))
    print(f"byte offsets {bad[0]}..{bad[-1]} of {len(gold)}; "
          f"{len(words)} of {len(gold) // 64} output words touched")
    print("\nhypotheses that reproduce the wrong value:")
    for k, n in hyp.most_common(15):
        print(f"  {n:4d}  {k}")
    print("\nfirst 15 wrong values (y, x, co, fpga, golden):")
    for i in bad[:15]:
        p, co = divmod(i, COUT)
        print(f"  ({p // w:2d}, {p % w:2d}, {co:2d})  {got[i]:4d} {gold[i]:4d}")


if __name__ == "__main__":
    main()
