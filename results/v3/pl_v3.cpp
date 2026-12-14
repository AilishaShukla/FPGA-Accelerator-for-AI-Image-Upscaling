// pl_v3.cpp - V3 for ESPCN layer L2 (3x3 conv, 64 -> 32, ReLU).
//
// Changes from V2 (docs/01-architecture.md section 6, decision D21):
//   * Dataflow: three stages run at the same time, joined by streams:
//       read_ifm  : one DDR burst stream of all H*W IFM words
//       compute   : V2's 32x32 PE array (18 cycles per pixel)
//       write_ofm : one DDR burst stream of all H*W/2 OFM words
//   * The line buffer is filled from the stream INSIDE the compute loop:
//     step 1 of pixel x stores column x+1 of row y+1 (pixel 0 also stores
//     column 0 at step 0). Pixel x first reads column x+1 of row y+1 at step
//     16, so the word is always there in time. V2's separate 540-cycle row
//     load and 270-cycle row store are gone; I/O overlaps with compute.
//
// Stream counts (must match or the kernel hangs on the board):
//   ifm_s: read_ifm writes H*W, compute reads W (row 0) + (H-1)*W = H*W
//   ofm_s: compute writes W/2 per row = H*W/2, write_ofm reads H*W/2
#include "conv3x3_l2.h"
#include "hls_stream.h"
#include "quant.h"

namespace {
const int TI = 32;                       // Cin per cycle
const int CI_CHUNKS = CIN / TI;          // 2
const int STEPS = TAPS * CI_CHUNKS;      // 18 cycles per output pixel
const int CHUNK_BITS = 8 * TI;           // 256
typedef ap_int<CHUNK_BITS> chunk_t;      // 32 x int8
}  // namespace

static void read_ifm(const block_t *ifm, hls::stream<block_t> &ifm_s, int H, int W) {
    const int n = H * W;
read_ifm:
    for (int i = 0; i < n; i++) {
#pragma HLS loop_tripcount min = 4 max = 291600 avg = 291600
#pragma HLS pipeline II = 1
        ifm_s.write(ifm[i]);
    }
}

static void write_ofm(hls::stream<block_t> &ofm_s, block_t *ofm, int H, int W) {
    const int n = H * (W / PIX_PER_OFM_WORD);
write_ofm:
    for (int i = 0; i < n; i++) {
#pragma HLS loop_tripcount min = 2 max = 145800 avg = 145800
#pragma HLS pipeline II = 1
        ofm[i] = ofm_s.read();
    }
}

static void compute(hls::stream<block_t> &ifm_s, hls::stream<block_t> &ofm_s, const block_t *wts,
                    const block_t *bias, int H, int W, int requant_mult, int requant_shift) {
    // Weight word (co*9 + t) holds all 64 Cin of tap t for output channel co.
    block_t wbuf[COUT][TAPS];
#pragma HLS array_partition variable = wbuf dim = 1 complete
    int32_t bbuf[COUT];
#pragma HLS array_partition variable = bbuf complete
    block_t lbuf[KSIZE][MAX_W];  // circular line buffer: IFM row iy lives in slot iy % 3
#pragma HLS array_partition variable = lbuf dim = 1 complete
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

    // Prime the buffer with IFM row 0 (slot 0).
prime_row0:
    for (int x = 0; x < W; x++) {
#pragma HLS loop_tripcount min = 2 max = 540 avg = 540
#pragma HLS pipeline II = 1
        lbuf[0][x] = ifm_s.read();
    }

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
        const bool more = (y + 1 < H);  // is there a row y + 1 to stream in?
        const int nslot = slot_of[2];   // its slot (held row y - 2, no longer needed)

        int x = 0;
        int s = 0;  // step within the pixel: tap * CI_CHUNKS + chunk
        block_t outw = 0;
    compute:
        for (int i = 0; i < W * STEPS; i++) {
#pragma HLS loop_tripcount min = 36 max = 9720 avg = 9720
#pragma HLS pipeline II = 1
            // The earliest read of a fetched word is 14 iterations later
            // (column 0: stored at pixel 0 step 0, read at step 14).
#pragma HLS dependence variable = lbuf type = inter direction = RAW dependent = true distance = 14
            // Fetch one word of row y + 1: column 0 at (x 0, step 0), column x + 1 at step 1.
            const bool fetch = more && ((s == 0 && x == 0) || (s == 1 && x + 1 < W));
            const int fcol = (s == 0) ? 0 : x + 1;
            if (fetch) lbuf[nslot][fcol] = ifm_s.read();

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
                if (x & 1) ofm_s.write(outw);  // 2 pixels per OFM word
                s = 0;
                x++;
            } else {
                s++;
            }
        }

        ymod = (ymod == 2) ? 0 : ymod + 1;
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

#pragma HLS dataflow
    hls::stream<block_t> ifm_s("ifm_s");
    hls::stream<block_t> ofm_s("ofm_s");
#pragma HLS stream variable = ifm_s depth = 64
#pragma HLS stream variable = ofm_s depth = 64

    read_ifm(ifm, ifm_s, H, W);
    compute(ifm_s, ofm_s, wts, bias, H, W, requant_mult, requant_shift);
    write_ofm(ofm_s, ofm, H, W);
}
