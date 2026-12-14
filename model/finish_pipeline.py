"""Finish the ESPCN pipeline from a saved L2 feature map and write the upscaled image.

    python -m model.finish_pipeline                       # real_frame (butterfly, Set5)
    python -m model.finish_pipeline --l2 fpga_l2_out.bin  # use a board output instead

Takes the L2 output (540x540x32 int8, HWC) that the FPGA kernel produces, runs
L3 + pixel shuffle with the integer reference (model/quant_ref.py), dequantizes
with s_out, and crops the region that holds the source image. The board's L2
output is bit-identical to test/vectors/real_frame/l2_out.bin (0 / 9,331,200
mismatches, results/v3/run.log), so the default input gives the board's image.

Checks: (1) recomputing L1 -> L2 from the source image reproduces the saved
L2 bytes, (2) the image from the saved L2 equals the full INT8 golden run.
Numpy + pillow only; no torch.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from model.quant_ref import LINEAR, RELU, QLayer, pixel_shuffle2, run_layer

ROOT = Path(__file__).resolve().parents[1]
FRAME = 540
BORDER = 2  # PSNR border crop, docs/03-metrics.md


# Same as model/data.py, copied so this script does not need torch.
def rgb_to_y(rgb: np.ndarray) -> np.ndarray:
    r, g, b = (rgb[..., i].astype(np.float64) for i in range(3))
    return ((16.0 + (65.481 * r + 128.553 * g + 24.966 * b) / 255.0) / 255.0).astype(np.float32)


def bicubic(y: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    img = Image.fromarray(y.astype(np.float32))
    return np.asarray(img.resize((size[1], size[0]), Image.BICUBIC), dtype=np.float32)


def lr_hr_pair(path: Path) -> tuple[np.ndarray, np.ndarray]:
    hr = rgb_to_y(np.asarray(Image.open(path).convert("RGB")))
    h, w = (hr.shape[0] // 2) * 2, (hr.shape[1] // 2) * 2
    hr = hr[:h, :w]
    return np.clip(bicubic(hr, (h // 2, w // 2)), 0.0, 1.0), hr


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    a = a[BORDER:-BORDER, BORDER:-BORDER].astype(np.float64)
    b = b[BORDER:-BORDER, BORDER:-BORDER].astype(np.float64)
    return float(10 * np.log10(1.0 / np.mean((a - b) ** 2)))


def load_model(d: Path) -> tuple[QLayer, QLayer, QLayer, float]:
    def rd(name, dtype, shape):
        return np.fromfile(d / name, dtype=dtype).reshape(shape)

    qp = np.fromfile(d / "qparams.bin", dtype="<i4")
    l1 = QLayer(rd("l1_w.bin", "<i1", (64, 5, 5, 1)), rd("l1_b.bin", "<i4", (64,)), int(qp[0]), int(qp[1]), RELU)
    l2 = QLayer(rd("l2_w.bin", "<i1", (32, 3, 3, 64)), rd("l2_b.bin", "<i4", (32,)), int(qp[2]), int(qp[3]), RELU)
    l3 = QLayer(rd("l3_w.bin", "<i1", (4, 3, 3, 32)), rd("l3_b.bin", "<i4", (4,)), int(qp[4]), int(qp[5]), LINEAR)
    scales = dict(line.split() for line in (d / "scales.txt").read_text().splitlines())
    return l1, l2, l3, float(scales["s_out"])


def to_png(y: np.ndarray, path: Path) -> None:
    Image.fromarray(np.rint(np.clip(y, 0, 1) * 255).astype(np.uint8)).save(path)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--l2", type=Path, default=ROOT / "test/vectors/real_frame/l2_out.bin")
    ap.add_argument("--image", type=Path, default=ROOT / "data/set5/Set5_HR/butterfly.png")
    ap.add_argument("--model", type=Path, default=ROOT / "build/model")
    ap.add_argument("--out", type=Path, default=ROOT / "build/upscale")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    l1, l2, l3, s_out = load_model(args.model)
    lr, hr = lr_hr_pair(args.image)
    h, w = lr.shape
    S_IN = 1.0 / 127.0

    # The L2 feature map: from the file (= board output), never recomputed for the image.
    l2_out = np.fromfile(args.l2, dtype=np.int8).reshape(FRAME, FRAME, 32)
    y_full = pixel_shuffle2(run_layer(l2_out, l3)).astype(np.float64) * s_out
    sr = np.clip(y_full[: 2 * h, : 2 * w], 0, 1)  # region that holds the image

    # Check 1: the saved L2 map is what L1 -> L2 gives on this image (zero-padded to 540x540).
    frame = np.zeros((FRAME, FRAME), np.float32)
    frame[:h, :w] = lr
    x_q = np.clip(np.rint(frame / S_IN), 0, 127).astype(np.int8)
    l2_ref = run_layer(run_layer(x_q[:, :, None], l1), l2)
    ok1 = np.array_equal(l2_ref, l2_out)
    print(f"check 1  saved L2 == L1->L2 recomputed from {args.image.name}: "
          f"{'yes' if ok1 else 'NO'} ({int((l2_ref != l2_out).sum())} / {l2_out.size} differ)")

    # Check 2: image from the saved L2 == full golden INT8 run on the padded frame.
    y_ref = pixel_shuffle2(run_layer(l2_ref, l3)).astype(np.float64) * s_out
    ok2 = np.array_equal(y_ref, y_full)
    print(f"check 2  image from saved L2 == full INT8 golden run: {'yes' if ok2 else 'NO'}")

    # Comparison: same model run natively on the h x w image (no 540 padding).
    x_n = np.clip(np.rint(lr / S_IN), 0, 127).astype(np.int8)
    native = np.clip(pixel_shuffle2(run_layer(run_layer(run_layer(x_n[:, :, None], l1), l2), l3)) * s_out, 0, 1)
    bic = np.clip(bicubic(lr, hr.shape), 0, 1)
    n_diff = int((np.rint(native * 255) != np.rint(sr * 255)).sum())

    print(f"\nPSNR vs HR (Y, {BORDER}-px border crop), {2 * h}x{2 * w}:")
    print(f"  bicubic                       {psnr(bic, hr):6.2f} dB")
    print(f"  ESPCN INT8, L2 from board map {psnr(sr, hr):6.2f} dB")
    print(f"  ESPCN INT8, native {h}x{w}     {psnr(native, hr):6.2f} dB  "
          f"({n_diff} px differ from padded run, near the right/bottom edge)")

    stem = args.image.stem
    to_png(lr, args.out / f"{stem}_lr.png")
    to_png(bic, args.out / f"{stem}_bicubic.png")
    to_png(sr, args.out / f"{stem}_espcn_int8.png")
    to_png(hr, args.out / f"{stem}_hr.png")
    to_png(np.clip(y_full, 0, 1), args.out / f"{stem}_full_1080.png")
    print(f"\nwrote {args.out}/{stem}_{{lr,bicubic,espcn_int8,hr,full_1080}}.png")
    return 0 if ok1 and ok2 else 1


if __name__ == "__main__":
    sys.exit(main())
