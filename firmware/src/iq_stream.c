/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Transmit with amplitude: I/Q from the host through the chip's playback engine (protocol/transmit.h, TX_OP_IQ_BEGIN).
 *
 * The engine plays one bank of 16384 words (409.6 us at 40 Msps). The CPU may write any bank the engine does not own, so three banks
 * form a ring: the engine is started on the next one at an exact CPU cycle while the one it has just left is refilled. Between two
 * banks there is a hole of constant length. The method follows the stream mode of NoModem by Jonathan Muller
 * (github.com/jonathanmuller/NoModem, components/common/esp_sdr/src/esp_sdr_tx.c, GPL-3.0-or-later; based on ESPARGOS esp-sdr,
 * github.com/ESPARGOS/esp-sdr). Written anew for this firmware.
 *
 * The host's samples wait in a second ring in capture bank 3, below the ROM's data; the engine is never given that bank (granting it
 * hangs the chip). The code runs on core 0 from core 1's instruction bank, because core 0's is full.
 */
#include <stdbool.h>
#include <stdint.h>

#include "iq_stream.h"
#include "platform.h"
#include "transmit.h"

#define IQ_CODE __attribute__((section(".core1_text"), noinline))

#define DAC_REG (*(volatile uint32_t *)0x60033D64u)         /* word count - 1, bit 15: 80 Msps, bit 31: run */
#define BANK_SELECT_REG (*(volatile uint32_t *)0x600C101Cu) /* one bit per bank the engine owns: 1, 2, 4 */
#define RUN_BIT (1u << 31)
#define BANK(b) ((uint32_t *)(0x3FCB0000u + (uint32_t)(b) * 0x10000u))
#define RING ((volatile uint32_t *)0x3FCE0000u)
#define BANK_WORDS 16384u
#define CYCLES_PER_WORD 6u /* 240 MHz CPU, 40 Msps */
#define SEAM_CYCLES 84u    /* from the last word of a bank to the first of the next: 14 words' time */
#define HOLD 8u            /* a new I/Q value every HOLD words (5 MHz) */
#define SLOT_CYCLES (BANK_WORDS * CYCLES_PER_WORD + SEAM_CYCLES)

static struct {
    uint32_t head, tail, stage, staged, last_rx, underruns;
    uint32_t pos;                 /* position between the two samples (Q32) */
    int32_t i0, q0, i1, q1;       /* the samples around it, DAC units * 64 */
    uint32_t seq;
    bool ended;
} st;

/* Takes what the host has sent into the ring (at most one USB packet per call). The host keeps the fill level. */
IQ_CODE static void pull(void)
{
    int c;
    for (unsigned budget = 64; budget && (c = serial_read()) >= 0; budget--) {
        st.stage |= (uint32_t)c << (8 * st.staged);
        st.last_rx = cpu_cycles();
        if (++st.staged == TX_RECORD_BYTES) {
            uint32_t next = (st.head + 1) % TX_IQ_RING_RECORDS;
            if (next != st.tail) {
                RING[st.head] = st.stage;
                st.head = next;
            }
            st.stage = 0;
            st.staged = 0;
        }
    }
}

static inline uint32_t fill_level(void) { return (st.head + TX_IQ_RING_RECORDS - st.tail) % TX_IQ_RING_RECORDS; }

IQ_CODE static void status_frame(uint32_t late, unsigned flags)
{
    uint32_t fill = fill_level();
    uint8_t f[TX_STATUS_BYTES] = {TX_STATUS_MAGIC, (uint8_t)st.seq++, (uint8_t)fill, (uint8_t)(fill >> 8),
                                  (uint8_t)(st.underruns > 255 ? 255 : st.underruns), (uint8_t)(late > 255 ? 255 : late), (uint8_t)flags, 0};
    f[7] = (uint8_t)(0x100 - (f[0] + f[1] + f[2] + f[3] + f[4] + f[5] + f[6]));
    serial_try_write(f, sizeof(f));
}

IQ_CODE bool iq_stream_prefill(void)
{
    st.head = st.tail = st.stage = st.staged = st.underruns = st.pos = st.seq = 0;
    st.i0 = st.q0 = st.i1 = st.q1 = 0;
    st.ended = false;
    uint32_t started = cpu_cycles(), status_due = started;
    st.last_rx = started;
    for (;;) {
        pull();
        uint32_t fill = fill_level();
        if (fill >= TX_IQ_PREFILL || (fill && RING[(st.head + TX_IQ_RING_RECORDS - 1) % TX_IQ_RING_RECORDS] == TX_IQ_END_RECORD))
            return true; /* or a short clip that is complete */
        if (cpu_cycles() - started > 3u * 240000000u)
            return false;
        if ((int32_t)(cpu_cycles() - status_due) >= 0) {
            status_frame(0, 0);
            status_due += 5000u * 240u;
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
    uint32_t r = RING[st.tail];
    st.tail = (st.tail + 1) % TX_IQ_RING_RECORDS;
    if (r == TX_IQ_END_RECORD) {
        st.ended = true;
        return;
    }
    st.i1 = (int16_t)(r & 0xFFFFu);
    st.q1 = (int16_t)(r >> 16);
}

/* Moves the position by `by` (Q32 of a host sample), taking the next sample when it passes one. */
static inline void advance(uint32_t by)
{
    uint32_t p = st.pos + by;
    if (p < st.pos)
        next_sample();
    st.pos = p;
}

#define STEP(words) ((uint32_t)(((uint64_t)TX_IQ_RATE * (words) << 32) / 40000000u))

/* One bank from the host's samples: linear interpolation. USB is served every 512 words. The host's time also runs in the hole that
 * follows the bank. */
IQ_CODE static void fill_bank(uint32_t *dst)
{
    for (uint32_t done = 0; done < BANK_WORDS; done += 512) {
        for (uint32_t *end = dst + 512; dst < end; dst += HOLD) {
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
            advance(STEP(HOLD));
        }
        pull();
    }
    advance(STEP(SEAM_CYCLES / CYCLES_PER_WORD));
    __asm__ volatile("memw" ::: "memory");
}

/* Returns at CPU cycle t: a zero-overhead loop of one nop takes one cycle per turn. */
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

IQ_CODE uint32_t iq_stream_play(uint32_t limit_s)
{
    const uint32_t base = BANK_WORDS - 1u; /* bit 15 clear: 40 Msps */
    const uint32_t limit_banks = (uint32_t)((uint64_t)limit_s * 240000000u / SLOT_CYCLES);
    unsigned reason = TX_END_REQUESTED;
    uint32_t late = 0, last_bank = 0xFFFFFFFFu;

    BANK_SELECT_REG = 0; /* the CPU owns every bank while it fills them */
    next_sample();
    for (unsigned b = 0; b < 3; b++)
        fill_bank(BANK(b));

    uint32_t t = cpu_cycles() + 4800u;
    for (uint32_t k = 0; k <= last_bank; k++) {
        const uint32_t b = k % 3u;
        if ((int32_t)(t - cpu_cycles()) < 0) {
            late++;
            t = cpu_cycles() + 200u;
        }
        while ((int32_t)(t - cpu_cycles()) > 4000)
            pull();
        wait_exact(t);
        BANK_SELECT_REG = 1u << b;
        DAC_REG = base;
        DAC_REG = base | RUN_BIT;
        t += SLOT_CYCLES;
        if (k)
            fill_bank(BANK((k + 2u) % 3u)); /* the bank just left plays again two banks from now */
        if (st.ended && last_bank == 0xFFFFFFFFu)
            last_bank = k + 2u; /* what is in the banks has still to be played */
        if (!st.ended && cpu_cycles() - st.last_rx > 120000000u) { /* 500 ms without data */
            reason = TX_END_WATCHDOG;
            break;
        }
        if (k >= limit_banks) {
            reason = TX_END_LIMIT;
            break;
        }
        if (!(k & 15u))
            status_frame(late, TX_STATUS_CARRIER);
    }
    wait_exact(t);
    DAC_REG = 0;
    BANK_SELECT_REG = 0;
    return (uint32_t)reason << 24 | (st.underruns > 255 ? 255u : st.underruns) << 16 | (late > 0xFFFF ? 0xFFFF : late);
}
