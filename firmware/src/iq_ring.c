/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * RESEARCH ONLY (IQTEST=1 builds): gap-free I/Q playback by cycling the three dump banks.
 *
 * The method (arm each bank at a computed CPU cycle, so that the hole between two banks has a constant length, and let the CPU
 * rewrite only banks the engine does not own) follows the stream mode of NoModem, components/common/esp_sdr/src/esp_sdr_tx.c
 * (github.com/jonathanmuller/NoModem, GPL-3.0-or-later; based on ESPARGOS esp-sdr). Written anew here in C for this firmware.
 *
 * The code lives in core 1's instruction bank (core 0's is full) and runs on core 0. The sine table is in the unused part of
 * the same bank, seen through its data-bus alias (0x4037D000 = 0x3FC8D000, between the vectors and the transmit kernel).
 */
#include <stdbool.h>
#include <stdint.h>

#include "control.h"
#include "iqtest.h"
#include "platform.h"
#include "transmit.h"

#define RING_CODE __attribute__((section(".core1_text"), noinline))
#define R(a) (*(volatile uint32_t *)(a))

#define RUN_BIT (1u << 31)
#define DONE_BIT (1u << 18)
#define BANK_ADDR(b) ((uint32_t *)(0x3FCB0000u + (uint32_t)(b) * 0x10000u))
#define LUT ((uint32_t *)0x3FC8D000u) /* 2048 words */
#define LUT_SHIFT 21
#define CYCLES_PER_SAMPLE 6u /* 240 MHz CPU, 40 Msps */

static struct {
    uint32_t seam, gap_q8, amp, refill, words, ms, cw_unit, inc, lut_amp;
    uint32_t cw[8], cw_n;
    uint32_t played, late, notdone, min_slack, max_fill;
} rg __attribute__((section(".data"))) = {.seam = 84, .gap_q8 = 14u << 8, .amp = 150, .refill = 1, .words = IQ_WORDS, .ms = 1000, .cw_unit = 146};

static inline uint32_t ccount(void)
{
    uint32_t c;
    __asm__ volatile("rsr.ccount %0" : "=a"(c));
    return c;
}

/* Cycle-exact wait: a zero-overhead loop of one nop takes one cycle per turn. */
static inline void wait_exact(uint32_t t)
{
    uint32_t w;
    __asm__ volatile("rsr.ccount %0\n\t"
                     "sub %0, %1, %0\n\t"
                     "loopgtz %0, 1f\n\t"
                     "_nop\n"
                     "1:"
                     : "=&a"(w)
                     : "a"(t));
}

/* cos/sin from a 16-bit table generator: a rotator in Q30, one step is 2 pi / 2048 */
RING_CODE static void build_lut(uint32_t amp)
{
    int64_t zr = (int64_t)amp << 20, zi = 0;
    for (unsigned k = 0; k < 2048; k++) {
        int32_t i = (int32_t)((zr + (1 << 19)) >> 20), q = (int32_t)((zi + (1 << 19)) >> 20);
        LUT[k] = ((uint32_t)i & 0x3FFu) | (((uint32_t)q & 0x3FFu) << 10);
        int64_t nr = (zr * 1073736771 - zi * 3294193) >> 30, ni = (zr * 3294193 + zi * 1073736771) >> 30;
        zr = nr;
        zi = ni;
    }
}

/* Fills `words` words (a multiple of 8) with a tone, two interleaved phase accumulators (the load-use delay of one overlaps the other). */
RING_CODE static void fill_tone(uint32_t *dst, uint32_t words, uint32_t phase, uint32_t inc, bool on)
{
    if (!on) {
        for (uint32_t w = 0; w < words; w += 4) {
            dst[w] = 0;
            dst[w + 1] = 0;
            dst[w + 2] = 0;
            dst[w + 3] = 0;
        }
    } else {
        const uint32_t *lut = LUT;
        /* half a table step ahead: tones that divide 40 MHz would otherwise sit on the edges of the table's steps */
        uint32_t pa = phase + (1u << (LUT_SHIFT - 1)), pb = pa + inc, inc2 = inc * 2u;
        for (uint32_t *end = dst + words; dst < end; dst += 8) {
            uint32_t a = lut[pa >> LUT_SHIFT], b = lut[pb >> LUT_SHIFT];
            dst[0] = a;
            dst[1] = b;
            pa += inc2;
            pb += inc2;
            a = lut[pa >> LUT_SHIFT];
            b = lut[pb >> LUT_SHIFT];
            dst[2] = a;
            dst[3] = b;
            pa += inc2;
            pb += inc2;
            a = lut[pa >> LUT_SHIFT];
            b = lut[pb >> LUT_SHIFT];
            dst[4] = a;
            dst[5] = b;
            pa += inc2;
            pb += inc2;
            a = lut[pa >> LUT_SHIFT];
            b = lut[pb >> LUT_SHIFT];
            dst[6] = a;
            dst[7] = b;
            pa += inc2;
            pb += inc2;
        }
    }
    __asm__ volatile("memw" ::: "memory");
}

/* The station identification: the first cw_n units are keyed by the pattern, afterwards the tone is on. */
RING_CODE static bool keyed_on(uint32_t slot)
{
    uint32_t unit = slot / rg.cw_unit;
    return unit >= rg.cw_n || ((rg.cw[unit >> 5] >> (unit & 31)) & 1u);
}

RING_CODE static void ring_run(void)
{
    const uint32_t words = rg.words, inc = rg.inc;
    const uint32_t slot_cycles = words * CYCLES_PER_SAMPLE + rg.seam;
    /* phase advance from the start of one bank to the start of the next: its samples plus the hole */
    const uint32_t adv = words * inc + (uint32_t)(((uint64_t)inc * rg.gap_q8) >> 8);
    const uint32_t slots = rg.ms * 1000u / (slot_cycles / 240u);
    const uint32_t base = (words - 1u) & 0x3FFFu; /* rate bit 15 clear: 40 Msps */

    if (rg.lut_amp != rg.amp + 1u) {
        build_lut(rg.amp);
        rg.lut_amp = rg.amp + 1u;
    }
    for (unsigned b = 0; b < 3; b++)
        fill_tone(BANK_ADDR(b), words, b * adv, inc, keyed_on(b));
    rg.played = rg.late = rg.notdone = rg.max_fill = 0;
    rg.min_slack = 0x7FFFFFFFu;

    uint32_t t = ccount() + 4800u;
    for (uint32_t k = 0; k < slots; k++) {
        const uint32_t b = k % 3u;
        int32_t slack = (int32_t)(t - ccount());
        if (slack < 0) {
            rg.late++;
            t = ccount() + 200u;
        } else if ((uint32_t)slack < rg.min_slack) {
            rg.min_slack = (uint32_t)slack;
        }
        wait_exact(t);
        if (k && !(R(IQ_DAC_REG) & DONE_BIT))
            rg.notdone++;
        R(IQ_BANK_SELECT_REG) = 1u << b;
        R(IQ_DAC_REG) = base;
        R(IQ_DAC_REG) = base | RUN_BIT;
        rg.played++;
        t += slot_cycles;
        if (rg.refill && k) { /* the bank that just finished plays again two slots from now */
            uint32_t c = ccount();
            fill_tone(BANK_ADDR((k + 2u) % 3u), words, (k + 2u) * adv, inc, keyed_on(k + 2u));
            c = ccount() - c;
            if (c > rg.max_fill)
                rg.max_fill = c;
        }
    }
    wait_exact(t);
    R(IQ_DAC_REG) = 0;
}

/* Does the CPU write correctly into bank w while the engine plays bank p? Returns the number of wrong words. */
RING_CODE static uint32_t write_check(unsigned p, unsigned w, uint32_t seed)
{
    uint32_t *dst = BANK_ADDR(w);
    const uint32_t base = (IQ_WORDS - 1u) & 0x3FFFu;
    R(IQ_BANK_SELECT_REG) = 1u << p;
    R(IQ_DAC_REG) = base;
    R(IQ_DAC_REG) = base | RUN_BIT;
    for (uint32_t n = 0; n < IQ_WORDS; n++) {
        ((volatile uint32_t *)dst)[n] = (n + seed) * 2654435761u >> 12;
        if (R(IQ_DAC_REG) & DONE_BIT) { /* keep the engine busy for the whole write */
            R(IQ_DAC_REG) = base;
            R(IQ_DAC_REG) = base | RUN_BIT;
        }
    }
    while (!(R(IQ_DAC_REG) & DONE_BIT))
        ;
    R(IQ_DAC_REG) = 0;
    uint32_t bad = 0;
    for (uint32_t n = 0; n < IQ_WORDS; n++)
        bad += ((volatile uint32_t *)dst)[n] != (n + seed) * 2654435761u >> 12;
    return bad;
}

/* ---- I/Q from the host ------------------------------------------------------------------------------------------------------------- */

static struct {
    uint32_t head, tail, stage, staged, last_rx, underruns;
    uint32_t pos, step;              /* position between the two samples (Q32) and its advance per computed value */
    int32_t i0, q0, i1, q1;
    bool ended;
} st __attribute__((section(".data")));

/* Takes what the host has sent into the ring (at most one USB packet per call). The host keeps the fill level. */
RING_CODE static void pull(void)
{
    volatile uint32_t *ring = (volatile uint32_t *)IQ_RING_BASE;
    int c;
    for (unsigned budget = 64; budget && (c = serial_read()) >= 0; budget--) {
        st.stage |= (uint32_t)c << (8 * st.staged);
        st.last_rx = ccount();
        if (++st.staged == 4) {
            uint32_t next = (st.head + 1) % IQ_RING_RECORDS;
            if (next != st.tail) {
                ring[st.head] = st.stage;
                st.head = next;
            }
            st.stage = 0;
            st.staged = 0;
        }
    }
}

static inline void next_sample(void)
{
    st.i0 = st.i1;
    st.q0 = st.q1;
    st.i1 = st.q1 = 0;
    if (st.ended)
        return;
    if (st.tail == st.head) {
        st.underruns++;
        return;
    }
    uint32_t r = ((volatile uint32_t *)IQ_RING_BASE)[st.tail];
    st.tail = (st.tail + 1) % IQ_RING_RECORDS;
    if (r == IQ_END_RECORD) {
        st.ended = true;
        return;
    }
    st.i1 = (int16_t)(r & 0xFFFFu);
    st.q1 = (int16_t)(r >> 16);
}

static inline void advance(uint32_t by)
{
    uint32_t p = st.pos + by;
    if (p < st.pos)
        next_sample();
    st.pos = p;
}

/* One bank from the host's samples: linear interpolation, IQ_HOLD words per value. USB is served every 512 words. */
RING_CODE static void fill_stream(uint32_t *dst, uint32_t words)
{
    for (uint32_t done = 0; done < words; done += 512) {
        for (uint32_t *end = dst + 512; dst < end; dst += IQ_HOLD) {
            int32_t f = (int32_t)(st.pos >> 17); /* 0 .. 32767 */
            int32_t i = (st.i0 + (((st.i1 - st.i0) * f) >> 15) + 32) >> 6;
            int32_t q = (st.q0 + (((st.q1 - st.q0) * f) >> 15) + 32) >> 6;
            uint32_t w = ((uint32_t)i & 0x3FFu) | (((uint32_t)q & 0x3FFu) << 10);
            dst[0] = w;
            dst[1] = w;
            dst[2] = w;
            dst[3] = w;
            dst[4] = w;
            dst[5] = w;
            dst[6] = w;
            dst[7] = w;
            advance(st.step);
        }
        pull();
    }
    __asm__ volatile("memw" ::: "memory");
}

RING_CODE static void status_frame(unsigned seq, uint32_t late, unsigned flags)
{
    uint32_t fill = (st.head + IQ_RING_RECORDS - st.tail) % IQ_RING_RECORDS;
    uint8_t f[TX_STATUS_BYTES] = {TX_STATUS_MAGIC, (uint8_t)seq, (uint8_t)fill, (uint8_t)(fill >> 8),
                                  (uint8_t)(st.underruns > 255 ? 255 : st.underruns), (uint8_t)(late > 255 ? 255 : late), (uint8_t)flags, 0};
    f[7] = (uint8_t)(0x100 - (f[0] + f[1] + f[2] + f[3] + f[4] + f[5] + f[6]));
    serial_try_write(f, sizeof(f));
}

/* The whole transmission; returns the summary (reason << 24 | underruns << 16 | late). */
RING_CODE uint32_t iq_stream_run(void)
{
    const uint32_t words = IQ_WORDS, slot_cycles = words * CYCLES_PER_SAMPLE + rg.seam, base = (words - 1u) & 0x3FFFu;
    const uint32_t gap = rg.seam / CYCLES_PER_SAMPLE;
    unsigned seq = 0, reason = TX_END_REQUESTED;
    uint32_t late = 0;

    st.head = st.tail = st.stage = st.staged = st.underruns = st.pos = 0;
    st.i0 = st.q0 = st.i1 = st.q1 = 0;
    st.ended = false;
    st.step = (uint32_t)(((uint64_t)IQ_HOST_RATE * IQ_HOLD << 32) / 40000000u);
    const uint32_t gap_step = (uint32_t)(((uint64_t)IQ_HOST_RATE * gap << 32) / 40000000u);

    uint32_t status_due = ccount(), started = ccount();
    st.last_rx = started;
    for (;;) {
        pull();
        uint32_t fill = (st.head + IQ_RING_RECORDS - st.tail) % IQ_RING_RECORDS;
        if (fill >= IQ_PREFILL || (fill && ((volatile uint32_t *)IQ_RING_BASE)[(st.head + IQ_RING_RECORDS - 1) % IQ_RING_RECORDS] == IQ_END_RECORD))
            break;
        if (ccount() - started > 3u * 240000000u)
            return (uint32_t)TX_END_WATCHDOG << 24;
        if ((int32_t)(ccount() - status_due) >= 0) {
            status_frame(seq++, late, 0);
            status_due += 5000u * 240u;
        }
    }
    next_sample();
    for (unsigned b = 0; b < 3; b++) {
        fill_stream(BANK_ADDR(b), words);
        advance(gap_step); /* the host time also runs in the hole between two banks */
    }

    uint32_t t = ccount() + 4800u, last_slot = 0xFFFFFFFFu;
    for (uint32_t k = 0; k <= last_slot; k++) {
        const uint32_t b = k % 3u;
        if ((int32_t)(t - ccount()) < 0) {
            late++;
            t = ccount() + 200u;
        }
        while ((int32_t)(t - ccount()) > 4000)
            pull();
        wait_exact(t);
        R(IQ_BANK_SELECT_REG) = 1u << b;
        R(IQ_DAC_REG) = base;
        R(IQ_DAC_REG) = base | RUN_BIT;
        t += slot_cycles;
        if (k) {
            fill_stream(BANK_ADDR((k + 2u) % 3u), words);
            advance(gap_step);
        }
        if (st.ended && last_slot == 0xFFFFFFFFu)
            last_slot = k + 2u; /* what is in the banks has still to be played */
        if (!st.ended && ccount() - st.last_rx > 120000000u) { /* 500 ms without data */
            reason = TX_END_WATCHDOG;
            break;
        }
        if (k >= 1500000u) { /* about 600 s */
            reason = TX_END_LIMIT;
            break;
        }
        if (!(k & 15u))
            status_frame(seq++, late, TX_STATUS_CARRIER);
    }
    wait_exact(t);
    R(IQ_DAC_REG) = 0;
    return (uint32_t)reason << 24 | (st.underruns > 255 ? 255u : st.underruns) << 16 | (late > 0xFFFF ? 0xFFFF : late);
}

RING_CODE unsigned iq_ring_op(unsigned op, uint32_t arg, uint32_t *value)
{
    switch (op) {
    case IQ_OP_RSET: {
        uint32_t index = arg >> 24, v = arg & 0xFFFFFFu;
        if (index == IQ_RSET_SEAM && v >= 24 && v <= 24000)
            rg.seam = v;
        else if (index == IQ_RSET_GAP_Q8 && v <= (4000u << 8))
            rg.gap_q8 = v;
        else if (index == IQ_RSET_AMP && v <= 500)
            rg.amp = v;
        else if (index == IQ_RSET_REFILL && v <= 1)
            rg.refill = v;
        else if (index == IQ_RSET_WORDS && v >= 1024 && v <= IQ_WORDS && !(v & 7u))
            rg.words = v;
        else if (index == IQ_RSET_MS && v >= 1 && v <= 65000)
            rg.ms = v;
        else if (index == IQ_RSET_CW_UNIT && v >= 1)
            rg.cw_unit = v;
        else if (index == IQ_RSET_CW_CLEAR)
            rg.cw_n = 0;
        else
            return CTL_BAD_ARGUMENT;
        return CTL_OK;
    }
    case IQ_OP_RINC:
        rg.inc = arg;
        return CTL_OK;
    case IQ_OP_CWBITS:
        if (rg.cw_n >= 8u * 32u)
            return CTL_BAD_ARGUMENT;
        rg.cw[rg.cw_n >> 5] = arg;
        rg.cw_n += 32;
        return CTL_OK;
    case IQ_OP_RING:
        ring_run();
        *value = rg.played;
        return CTL_OK;
    case IQ_OP_RSTAT:
        *value = arg == 0 ? rg.played : arg == 1 ? rg.late : arg == 2 ? rg.notdone : arg == 3 ? rg.min_slack : rg.max_fill;
        return CTL_OK;
    case IQ_OP_CHECK: {
        unsigned p = arg & 3u, w = (arg >> 4) & 3u;
        if (p > 2 || w > 2)
            return CTL_BAD_ARGUMENT;
        *value = write_check(p, w, arg >> 8);
        return CTL_OK;
    }
    default:
        return CTL_UNKNOWN_OP;
    }
}
