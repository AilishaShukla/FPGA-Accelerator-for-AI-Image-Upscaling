"""M1 workload table and roofline for ESPCN x2 on the VCK5000.

    python3 -m model.roofline                      # writes the files below
    python3 -m model.roofline --frame 540 540 --out reports/figs

Outputs:
    <out>/roofline.png             compute + memory roofs with L2 points
    results/profile/layer_table.md per-layer shapes, ops, bytes, intensity, CPU time

Every workload number is derived from the layer shapes (docs/06 section 1).
Measured points are parsed from results/profile/*: the CPU profiles
(golden/profile_cpu.cpp) and the V0 HLS schedule (csynth_v0.rpt). The V0 point
is an HLS *estimate*, not an on-board measurement, and is labelled as such.
"""
from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILE = ROOT / "results" / "profile"

# ---- Platform (docs/07-references.md) ----
F_CLK_HZ = 200e6                 # course Makefile kernel clock
DSP = 1968                       # VC1902 DSP engines [R21]
OPS_PER_DSP_CYCLE = 2            # 1 INT8 MAC = 2 ops; no DSP packing
DDR_GBS = 4 * 3200e6 * 8 / 1e9   # 4 x DDR4-3200, 64-bit channels = 102.4 GB/s [R22, platforminfo]
PORT_GBS = 512 / 8 * F_CLK_HZ / 1e9  # one 512-bit AXI port at 200 MHz = 12.8 GB/s

# ---- Planned design (fpga_ai_super_resolution_coprocessor_architecture.md section 6) ----
TARGET_MACS_PER_CYCLE = 32 * 16  # To x Ti


@dataclass
class Layer:
    name: str
    k: int      # kernel size (0 = no conv)
    cin: int
    cout: int
    relu: bool

    def macs(self, h: int, w: int) -> int:
        return h * w * self.k * self.k * self.cin * self.cout

    def bytes_moved(self, h: int, w: int) -> dict[str, int]:
        """INT8 activations/weights, INT32 bias; each tensor crosses DDR once."""
        if self.k == 0:  # pixel shuffle: read 4 channels, write the 2x frame
            return {"in": h * w * self.cin, "out": h * w * self.cin, "w": 0}
        return {"in": h * w * self.cin, "out": h * w * self.cout,
                "w": self.k * self.k * self.cin * self.cout + 4 * self.cout}


LAYERS = [
    Layer("L1 conv5x5 1->64 + ReLU", 5, 1, 64, True),
    Layer("L2 conv3x3 64->32 + ReLU", 3, 64, 32, True),
    Layer("L3 conv3x3 32->4", 3, 32, 4, False),
    Layer("pixel shuffle x2", 0, 4, 4, False),
]
PROFILE_ROWS = ["L1", "L2", "L3", "pixel shuffle"]  # row prefixes in profile_cpu output


def parse_cpu_profile(path: Path) -> tuple[str, dict[str, tuple[float, float]]] | None:
    """Return (machine, {row: (seconds, GOP/s)}) from the 'best per layer' block."""
    if not path.exists():
        return None
    text = path.read_text()
    m = re.search(r"# Machine: ([^,]+)", text)
    machine = m.group(1).strip() if m else path.stem
    block = text.split("[best per layer", 1)
    if len(block) < 2:
        return None
    rows = {}
    for line in block[1].splitlines():
        for key in PROFILE_ROWS + ["total"]:
            if line.startswith(key):
                nums = re.findall(r"[-+]?\d+\.\d+", line)
                if key == "total":
                    rows[key] = (float(nums[0]), 0.0)
                elif len(nums) >= 3:
                    rows[key] = (float(nums[0]), float(nums[2]))
    return machine, rows


def parse_v0_cycles(path: Path, h: int, w: int) -> int | None:
    """Total V0 cycles = ofm_word trips x ofm_word iteration latency (csynth.rpt)."""
    if not path.exists():
        return None
    m = re.search(r"\|- ofm_word\s*\|[^|]*\|[^|]*\|\s*(\d+)\|", path.read_text())
    if not m:
        return None
    pix_per_word = 2  # 32 output channels x 8 bit = 256 bit; 2 pixels per 512-bit word
    return (h * w // pix_per_word) * int(m.group(1))


def layer_table(h: int, w: int, cpus: list[tuple[str, dict]]) -> str:
    total_macs = sum(l.macs(h, w) for l in LAYERS)
    head = ["Layer", "MACs", "GOP", "MAC %", "DDR bytes (in/out/w)", "OP/B"]
    head += [f"{name} time (s)" for name, _ in cpus] + [f"{name} share" for name, _ in cpus]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    tot_bytes = 0
    for layer, key in zip(LAYERS, PROFILE_ROWS):
        b = layer.bytes_moved(h, w)
        nb = sum(b.values())
        tot_bytes += nb
        macs = layer.macs(h, w)
        ai = f"{2 * macs / nb:.0f}" if macs else "0"
        row = [layer.name, f"{macs / 1e9:.3f} G", f"{2 * macs / 1e9:.2f}",
               f"{100 * macs / total_macs:.1f}",
               f"{b['in'] / 1e6:.2f} / {b['out'] / 1e6:.2f} / {b['w'] / 1e3:.1f} K", ai]
        row += [f"{rows[key][0]:.4f}" if key in rows else "–" for _, rows in cpus]
        row += [f"{100 * rows[key][0] / rows['total'][0]:.1f} %" if key in rows else "–" for _, rows in cpus]
        lines.append("| " + " | ".join(row) + " |")
    row = ["**Total (layer by layer)**", f"{total_macs / 1e9:.3f} G", f"{2 * total_macs / 1e9:.2f}", "100",
           f"{tot_bytes / 1e6:.1f} MB", f"{2 * total_macs / tot_bytes:.0f}"]
    row += [f"{rows['total'][0]:.4f}" if "total" in rows else "–" for _, rows in cpus]
    row += ["100 %" for _ in cpus]
    lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    lines.append("ReLU is fused into the requantize clamp of L1 and L2, so it has no separate pass or DDR traffic. "
                 "CPU times are the faster of two loop orders per layer (D13), single thread, median of the runs "
                 "named in each profile file.")
    return "\n".join(lines)


def plot(h: int, w: int, cpus, v0_cycles: int | None, out: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    ink, ink2, muted, grid, surface = "#0b0b0b", "#52514e", "#8a8984", "#e4e3df", "#fcfcfb"
    blue, orange = "#2a78d6", "#eb6834"   # categorical slots 1, 2 (validated)

    peak = DSP * OPS_PER_DSP_CYCLE * F_CLK_HZ / 1e9
    l2 = LAYERS[1]
    l2_ops = 2 * l2.macs(h, w)
    l2_ai = l2_ops / sum(l2.bytes_moved(h, w).values())

    fig, ax = plt.subplots(figsize=(7.5, 5.0), dpi=200)
    fig.patch.set_facecolor(surface)
    ax.set_facecolor(surface)
    x = np.logspace(0, 4, 400)
    ax.plot(x, np.minimum(peak, DDR_GBS * x), color=ink, lw=2, solid_capstyle="round")
    ax.plot(x, np.minimum(peak, PORT_GBS * x), color=ink2, lw=2, ls=(0, (4, 3)))
    ax.text(9, peak * 1.15, f"DSP compute roof  {peak:.0f} GOPS  ({DSP} DSP × 2 ops × 200 MHz)",
            color=ink, fontsize=8)
    ax.text(1.5, DDR_GBS * 1.5 * 0.42, f"DDR4 ×4  {DDR_GBS:.1f} GB/s", color=ink, fontsize=8, rotation=33)
    ax.text(1.6, PORT_GBS * 1.6 * 0.55, f"one 512-bit port  {PORT_GBS:.1f} GB/s", color=ink2, fontsize=8,
            rotation=33)

    # arithmetic intensity of each conv layer and the whole app (vertical guides)
    total_bytes = sum(sum(l.bytes_moved(h, w).values()) for l in LAYERS)
    app_ai = 2 * sum(l.macs(h, w) for l in LAYERS) / total_bytes
    guides = [("L1", 2 * LAYERS[0].macs(h, w) / sum(LAYERS[0].bytes_moved(h, w).values())),
              ("L3", 2 * LAYERS[2].macs(h, w) / sum(LAYERS[2].bytes_moved(h, w).values())),
              ("app", app_ai), ("L2", l2_ai)]
    for name, ai in guides:
        ax.axvline(ai, color=muted, lw=1, ls=":", zorder=0)
        left = name == "L1"
        y = 0.62 if name == "app" else 0.36  # stagger so neighbouring labels don't collide
        ax.text(ai / 1.05 if left else ai * 1.05, y, f"{name}\n{ai:.0f} OP/B", color=ink2, fontsize=7,
                va="bottom", ha="right" if left else "left")

    # L2 points
    for i, (name, rows) in enumerate(cpus):
        if "L2" in rows:
            gops = rows["L2"][1]
            ax.plot(l2_ai, gops, "o", ms=8, color=blue, mec=surface, mew=2, zorder=3,
                    label="CPU, measured (1 thread)" if i == 0 else None)
            ax.annotate(f"CPU {name}: {gops:.1f}", (l2_ai, gops), xytext=(-8, 6 - 14 * i),
                        textcoords="offset points", ha="right", fontsize=7.5, color=ink)
    if v0_cycles:
        t = v0_cycles / F_CLK_HZ
        gops = l2_ops / t / 1e9
        ax.plot(l2_ai, gops, "s", ms=8, color=orange, mec=surface, mew=2, zorder=3,
                label="FPGA V0, HLS estimate")
        ax.annotate(f"V0 (HLS est.): {gops:.2f} GOPS, {t:.1f} s", (l2_ai, gops), xytext=(8, -3),
                    textcoords="offset points", fontsize=7.5, color=ink)
    tgt = TARGET_MACS_PER_CYCLE * 2 * F_CLK_HZ / 1e9
    ax.plot(l2_ai, tgt, "D", ms=8, mfc=surface, mec=orange, mew=2, zorder=3,
            label=f"FPGA target, {TARGET_MACS_PER_CYCLE} MAC/cycle (planned)")
    ax.annotate(f"target: {tgt:.0f} GOPS, {l2_ops / tgt / 1e9 * 1e3:.0f} ms", (l2_ai, tgt), xytext=(8, -3),
                textcoords="offset points", fontsize=7.5, color=ink)

    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlim(1, 1e4)
    ax.set_ylim(0.3, 3000)
    ax.set_xlabel("Arithmetic intensity (INT8 ops per DDR byte)", color=ink2, fontsize=9)
    ax.set_ylabel("Performance (GOPS)", color=ink2, fontsize=9)
    ax.set_title(f"Roofline: ESPCN ×2 L2 on the VCK5000 ({h}×{w} frame, 200 MHz)", color=ink, fontsize=10,
                 loc="left")
    ax.grid(True, which="major", color=grid, lw=0.8)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(muted)
    ax.tick_params(colors=ink2, labelsize=8)
    ax.legend(loc="lower left", bbox_to_anchor=(0.0, 0.08), fontsize=7.5, frameon=False, labelcolor=ink)
    fig.tight_layout()
    out.mkdir(parents=True, exist_ok=True)
    fig.savefig(out / "roofline.png", facecolor=surface)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--frame", type=int, nargs=2, default=[540, 540], metavar=("H", "W"))
    ap.add_argument("--out", type=Path, default=ROOT / "reports" / "figs")
    args = ap.parse_args()
    h, w = args.frame

    cpus = []
    for f, short in (("cpu_vck_host.txt", "Xeon 6346"), ("cpu_m2.txt", "Apple M2")):
        parsed = parse_cpu_profile(PROFILE / f)
        if parsed and parsed[1]:
            cpus.append((short, parsed[1]))
        else:
            print(f"note: {f} missing or has no 'best per layer' block; skipped")
    v0 = parse_v0_cycles(PROFILE / "csynth_v0.rpt", h, w)

    table = layer_table(h, w, cpus)
    (PROFILE / "layer_table.md").write_text(table + "\n")
    print(table)
    if v0:
        print(f"\nV0 HLS estimate: {v0:,} cycles = {v0 / F_CLK_HZ:.2f} s")
    plot(h, w, cpus, v0, args.out)
    print(f"\nwrote {PROFILE / 'layer_table.md'} and {args.out / 'roofline.png'}")


if __name__ == "__main__":
    main()
