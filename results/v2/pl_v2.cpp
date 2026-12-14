// pl_v2.cpp - V2 for ESPCN layer L2 (3x3 conv, 64 -> 32, ReLU).
//
// Changes from V1 (docs/01-architecture.md section 6):
//   * Line buffer: the three IFM rows live in a circular 3-row buffer. Each
//     output row loads only the one new IFM row (y + 1), so every IFM word is
//     read from DDR exactly once (V1 read each row three times).
//   * PE array doubled: To = 32 output channels x Ti = 32 input channels =
//     1024 MACs per cycle. One output pixel takes 9 taps x (64 / 32) Cin
//     chunks = 18 cycles (V1: 36).
//
// Load -> compute -> store still run one after another for each row (V3
// overlaps them with dataflow).
#include "conv3x3_l2.h"
#include "quant.h"

namespace {
const int TI = 32;                       // Cin per cycle
const int CI_CHUNKS = CIN / TI;          // 2
const int STEPS = TAPS * CI_CHUNKS;      // 18 cycles per output pixel
const int CHUNK_BITS = 8 * TI;           // 256
typedef ap_int<CHUNK_BITS> chunk_t;      // 32 x int8
const int OFM_ROW_WORDS = MAX_W / PIX_PER_OFM_WORD;
}  // namespace

static void load_row(const block_t *ifm, block_t buf[KSIZE][MAX_W], int slot, int iy, int W) {
load_px:
    for (int x = 0; x < W; x++) {
#pragma HLS loop_tripcount min = 2 max = 540 avg = 540
#pragma HLS pipeline II = 1
        buf[slot][x] = ifm[iy * W + x];
    }
}

extern "C" void conv3x3_l2(const block_t *ifm, const block_t *wts, const block_t *bias, block_t *ofm, int H, int W,
                           int requant_mult, int requant_shift) {
#pragma HLS INTERFACE m_axi port = ifm bundle = gmem0 offset = slave depth = 291600
#pragma HLS INTERFACE m_axi port = wts bundle = gmem1 offset = slave depth = 288
#pragma HLS INTERFACE m_axi port = bias bundle = gmem1 offset = slave depth = 2
#pragma HLS INTERFACE m_axi port = ofm bundle = gmem2 offset = slave depth = 145800
#pragma HLS INTERFACE s_axilite port = H
#pragma HLS INTERFACE s_axilite port = W
#pragma HLS INTERFACE s_axilite port = requant_mult
#pragma HLS INTERFACE s_axilite port = requant_shift
#pragma HLS INTERFACE s_axilite port = return

    // Weight word (co*9 + t) holds all 64 Cin of tap t for output channel co.
    block_t wbuf[COUT][TAPS];
#pragma HLS array_partition variable = wbuf dim = 1 complete
    int32_t bbuf[COUT];
#pragma HLS array_partition variable = bbuf complete
    block_t lbuf[KSIZE][MAX_W];  // circular line buffer: IFM row iy lives in slot iy % 3
#pragma HLS array_partition variable = lbuf dim = 1 complete
    block_t obuf[OFM_ROW_WORDS];
    int32_t acc[COUT];
#pragma HLS array_partition variable = acc complete

load_wts:
    for (int i = 0; i < WTS_WORDS; i++) {
#pragma HLS pipeline II = 1
        wbuf[i / TAPS][i % TAPS] = wts[i];
    }
load_bias:
    for (int j = 0; j < BIAS_WORDS; j++) {
#pragma HLS pipeline II = 1
        const block_t bw = bias[j];
        for (int i = 0; i < 16; i++) {
#pragma HLS unroll
            bbuf[16 * j + i] = (ap_int<32>)bw(32 * i + 31, 32 * i);
        }
    }

    const int row_words = W / PIX_PER_OFM_WORD;

    // Prime the buffer with IFM row 0 (slot 0).
    load_row(ifm, lbuf, 0, 0, W);

    int ymod = 0;  // y % 3, kept incrementally (no divider)
row:
    for (int y = 0; y < H; y++) {
#pragma HLS loop_tripcount min = 1 max = 540 avg = 540
        // Slot of IFM row iy = y + ky - 1 is (y + ky + 2) % 3.
        int slot_of[KSIZE];
#pragma HLS array_partition variable = slot_of complete
        bool row_ok[KSIZE];
#pragma HLS array_partition variable = row_ok complete
        for (int ky = 0; ky < KSIZE; ky++) {
#pragma HLS unroll
            int s = ymod + ky + 2;
            if (s >= 3) s -= 3;
            if (s >= 3) s -= 3;
            slot_of[ky] = s;
            const int iy = y + ky - 1;
            row_ok[ky] = (iy >= 0 && iy < H);
        }

        // The only DDR read for this row: the new bottom row y + 1.
        if (y + 1 < H) load_row(ifm, lbuf, slot_of[2], y + 1, W);

        int x = 0;
        int s = 0;  // step within the pixel: tap * CI_CHUNKS + chunk
        block_t outw = 0;
    compute:
        for (int i = 0; i < W * STEPS; i++) {
#pragma HLS loop_tripcount min = 36 max = 9720 avg = 9720
#pragma HLS pipeline II = 1
            const int t = s / CI_CHUNKS;
            const int cc = s % CI_CHUNKS;
            const int ky = t / KSIZE;
            const int kx = t % KSIZE;
            const int ix = x + kx - 1;
            const bool in = row_ok[ky] && ix >= 0 && ix < W;
            const int ix_safe = in ? ix : 0;  // never form an out-of-range address

            const block_t xw = lbuf[slot_of[ky]][ix_safe];
            const chunk_t xc = in ? (chunk_t)xw(CHUNK_BITS * cc + CHUNK_BITS - 1, CHUNK_BITS * cc) : (chunk_t)0;
            const bool first = (s == 0);
            const bool last = (s == STEPS - 1);

        pe_cout:
            for (int co = 0; co < COUT; co++) {
#pragma HLS unroll
                const block_t ww = wbuf[co][t];
                const chunk_t wc = ww(CHUNK_BITS * cc + CHUNK_BITS - 1, CHUNK_BITS * cc);
                int32_t psum = 0;
            pe_cin:
                for (int ci = 0; ci < TI; ci++) {
#pragma HLS unroll
                    const ap_int<8> xv = xc(8 * ci + 7, 8 * ci);
                    const ap_int<8> wv = wc(8 * ci + 7, 8 * ci);
                    psum += (int32_t)xv * (int32_t)wv;
                }
                const int32_t a = (first ? bbuf[co] : acc[co]) + psum;
                acc[co] = a;
                if (last) {
                    const ap_int<8> o = quant::requantize_relu(a, requant_mult, requant_shift);
                    const int bit = 8 * (COUT * (x & 1) + co);
                    outw(bit + 7, bit) = o;
                }
            }

            if (last) {
                if (x & 1) obuf[x / PIX_PER_OFM_WORD] = outw;
                s = 0;
                x++;
            } else {
                s++;
            }
        }

    store_row:
        for (int q = 0; q < row_words; q++) {
#pragma HLS loop_tripcount min = 1 max = 270 avg = 270
#pragma HLS pipeline II = 1
            ofm[y * row_words + q] = obuf[q];
        }

        ymod = (ymod == 2) ? 0 : ymod + 1;
    }
}
