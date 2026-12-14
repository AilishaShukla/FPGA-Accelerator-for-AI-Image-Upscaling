// pl_v1.cpp - V1 for ESPCN layer L2 (3x3 conv, 64 -> 32, ReLU).
//
// Changes from V0 (docs/01-architecture.md section 6):
//   * Weights and bias are burst-loaded once into on-chip buffers.
//   * Per output row, the three IFM rows it needs are burst-loaded into an
//     on-chip row tile; the output row is collected on chip and burst-written.
//   * PE array: To = 32 output channels x Ti = 16 input channels = 512 MACs per
//     cycle. One output pixel takes 9 taps x (64 / 16) Cin chunks = 36 cycles.
//   * The compute loop runs over (x, tap, chunk) as one flat loop at II = 1, so
//     the pipeline fills once per row, not once per pixel. Each Cout keeps its
//     own accumulator; the 16 products of a chunk are summed by an adder tree
//     before the single loop-carried add, so the recurrence is one add.
//
// Load -> compute -> store still run one after another for each row (V2 adds
// line buffers so each IFM row is read once; V3 overlaps the stages).
#include "conv3x3_l2.h"
#include "quant.h"

namespace {
const int TI = 16;                       // Cin per cycle
const int CI_CHUNKS = CIN / TI;          // 4
const int STEPS = TAPS * CI_CHUNKS;      // 36 cycles per output pixel
const int CHUNK_BITS = 8 * TI;           // 128
typedef ap_int<CHUNK_BITS> chunk_t;      // 16 x int8
const int OFM_ROW_WORDS = MAX_W / PIX_PER_OFM_WORD;
}  // namespace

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
    // One bank per Cout so all 32 can be read in the same cycle.
    block_t wbuf[COUT][TAPS];
#pragma HLS array_partition variable = wbuf dim = 1 complete
    int32_t bbuf[COUT];
#pragma HLS array_partition variable = bbuf complete
    block_t rows[KSIZE][MAX_W];  // IFM rows y-1, y, y+1
#pragma HLS array_partition variable = rows dim = 1 complete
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

row:
    for (int y = 0; y < H; y++) {
#pragma HLS loop_tripcount min = 1 max = 540 avg = 540
        bool row_ok[KSIZE];
#pragma HLS array_partition variable = row_ok complete

    load_rows:
        for (int r = 0; r < KSIZE; r++) {
            const int iy = y + r - 1;
            row_ok[r] = (iy >= 0 && iy < H);
            if (row_ok[r]) {
            load_px:
                for (int x = 0; x < W; x++) {
#pragma HLS loop_tripcount min = 2 max = 540 avg = 540
#pragma HLS pipeline II = 1
                    rows[r][x] = ifm[iy * W + x];
                }
            }
        }

        int x = 0;
        int s = 0;  // step within the pixel: tap * CI_CHUNKS + chunk
        block_t outw = 0;
    compute:
        for (int i = 0; i < W * STEPS; i++) {
#pragma HLS loop_tripcount min = 72 max = 19440 avg = 19440
#pragma HLS pipeline II = 1
            const int t = s / CI_CHUNKS;
            const int cc = s % CI_CHUNKS;
            const int ky = t / KSIZE;
            const int kx = t % KSIZE;
            const int ix = x + kx - 1;
            const bool in = row_ok[ky] && ix >= 0 && ix < W;
            const int ix_safe = in ? ix : 0;  // never form an out-of-range address

            const block_t xw = rows[ky][ix_safe];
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
    }
}
