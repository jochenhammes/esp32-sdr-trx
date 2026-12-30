/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Transmit with amplitude on the ESP32-C3: I/Q from the host through the chip's playback engine (firmware/protocol/transmit.h,
 * TX_OP_IQ_BEGIN). The C3 form of firmware/src/iq_stream.c, whose method follows the stream mode of NoModem by Jonathan Muller
 * (github.com/jonathanmuller/NoModem, GPL-3.0-or-later; based on ESPARGOS esp-sdr, github.com/ESPARGOS/esp-sdr).
 *
 * The engine plays 16384 words (409.6 us at 40 Msps) from the start of the SRAM block that is granted to it: grant 2 is 0x3FCA0000,
 * grant 4 is 0x3FCC0000. While it plays, the CPU cannot use that whole block of 128 KiB (writes are lost, reads are wrong), so all
 * data the session touches lies below 0x3FCA0000 or in the other bank. The C3 has these two banks (the S3 has three): the one that
 * is not playing is refilled, so filling a bank must take less time than playing one. (Bit 3 of the grant register selects the upper half of a block, but then the CPU's accesses to
 * the lower half go there too, so it is no third bank.) The next bank is started at an exact CPU cycle, and between two banks there is
 * a hole of constant length.
 */
#include <stdbool.h>
#include <stdint.h>
#include "esp_attr.h"
#include "esp_cpu.h"
#include "hal/usb_serial_jtag_ll.h"
#include "heap_memory_layout.h"
#include "iq_stream_c3.h"
#include "transmit.h"

#define CPU_HZ 160000000u
#define REG(a) (*(volatile uint32_t *)(a))
#define GRANT_REG REG(0x600C1020u) /* SENSITIVE_INTERNAL_SRAM_USAGE_3: bits 2:0 the blocks of the MAC dump, bit 3 their half */
#define DAC_REG REG(0x60033D64u)   /* word count - 1, bit 15: 80 Msps, bit 18: done, bit 31: run */
#define RUN_BIT (1u << 31)
#define BANK_WORDS 16384u
#define CYCLES_PER_WORD 4u /* 160 MHz CPU, 40 Msps */
#define HOLD 16u           /* a new I/Q value every HOLD words (2.5 MHz) */
#define SEAM_CYCLES 56u    /* from the last word of a bank to the first of the next: 14 words' time, as on the S3 */
#define SLOT_CYCLES (BANK_WORDS * CYCLES_PER_WORD + SEAM_CYCLES)

static volatile uint32_t RING[TX_IQ_RING_RECORDS]; /* static data: below 0x3FCA0000, checked in iq_c3_prefill() */

/* not for the heap: bank A and bank B */
SOC_RESERVE_MEMORY_REGION(C3_BANK_A, C3_BANK_A + 0x10000, iq_bank_a);
SOC_RESERVE_MEMORY_REGION(C3_BANK_B, C3_BANK_B + 0x10000, iq_bank_b);

static struct {
    uint32_t head, tail, stage, staged, last_rx, underruns;
    uint32_t pos;           /* position between the two samples (Q32) */
    int32_t i0, q0, i1, q1; /* the samples around it, DAC units * 64 */
    uint32_t seq;
    bool ended;
} st;

uint32_t iq_c3_gain = TX_IQ_GAIN;
uint32_t iq_c3_fill_cycles; /* the longest time a bank took to fill in the last session */

static inline uint32_t cycles(void) { return esp_cpu_get_cycle_count(); }

/* Takes what the host has sent into the ring (at most one USB packet per call). The host keeps the fill level. */
static void IRAM_ATTR pull(void)
{
    uint8_t c;
    for (unsigned budget = 64; budget && usb_serial_jtag_ll_read_rxfifo(&c, 1); budget--) {
        st.stage |= (uint32_t)c << (8 * st.staged);
        st.last_rx = cycles();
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

static void IRAM_ATTR status_frame(uint32_t late, unsigned flags)
{
    uint32_t fill = fill_level();
    uint8_t f[TX_STATUS_BYTES] = {TX_STATUS_MAGIC, (uint8_t)st.seq++, (uint8_t)fill, (uint8_t)(fill >> 8),
                                  (uint8_t)(st.underruns > 255 ? 255 : st.underruns), (uint8_t)(late > 255 ? 255 : late), (uint8_t)flags, 0};
    f[7] = (uint8_t)(0x100 - (f[0] + f[1] + f[2] + f[3] + f[4] + f[5] + f[6]));
    if (usb_serial_jtag_ll_txfifo_writable()) { /* never waits */
        usb_serial_jtag_ll_write_txfifo(f, sizeof(f));
        usb_serial_jtag_ll_txfifo_flush();
    }
}

bool IRAM_ATTR iq_c3_prefill(void)
{
    st.head = st.tail = st.stage = st.staged = st.underruns = st.pos = st.seq = 0;
    st.i0 = st.q0 = st.i1 = st.q1 = 0;
    st.ended = false;
    uint32_t on_stack;
    if ((uintptr_t)(RING + TX_IQ_RING_RECORDS) > C3_BANK_A || (uintptr_t)&on_stack > C3_BANK_A)
        return false; /* the engine would take them away */
    uint32_t started = cycles(), status_due = started;
    st.last_rx = started;
    for (;;) {
        pull();
        uint32_t fill = fill_level();
        if (fill >= TX_IQ_PREFILL || (fill && RING[(st.head + TX_IQ_RING_RECORDS - 1) % TX_IQ_RING_RECORDS] == TX_IQ_END_RECORD))
            return true; /* or a short clip that is complete */
        if (cycles() - started > 3u * CPU_HZ)
            return false;
        if ((int32_t)(cycles() - status_due) >= 0) {
            status_frame(0, 0);
            status_due += 5000u * (CPU_HZ / 1000000u);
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
static void IRAM_ATTR fill_bank(uint32_t *dst)
{
    uint32_t started = cycles();
    for (uint32_t done = 0; done < BANK_WORDS; done += 512) {
        for (uint32_t *end = dst + 512; dst < end; dst += HOLD) {
            int32_t f = (int32_t)(st.pos >> 17); /* 0 .. 32767 */
            int32_t i = (st.i0 + (((st.i1 - st.i0) * f) >> 15) + 32) >> 6;
            int32_t q = (st.q0 + (((st.q1 - st.q0) * f) >> 15) + 32) >> 6;
            uint32_t w = ((uint32_t)i & 0x3FFu) | (((uint32_t)q & 0x3FFu) << 10);
            dst[0] = w, dst[1] = w, dst[2] = w, dst[3] = w, dst[4] = w, dst[5] = w, dst[6] = w, dst[7] = w;
            dst[8] = w, dst[9] = w, dst[10] = w, dst[11] = w, dst[12] = w, dst[13] = w, dst[14] = w, dst[15] = w;
            advance(STEP(HOLD));
        }
        pull();
    }
    advance(STEP(SEAM_CYCLES / CYCLES_PER_WORD));
    __asm__ volatile("fence" ::: "memory");
    uint32_t took = cycles() - started;
    if (took > iq_c3_fill_cycles)
        iq_c3_fill_cycles = took;
}

/* Returns at CPU cycle t, to the cycle: a coarse loop, then a jump into a run of one-cycle nops. */
static inline __attribute__((always_inline)) void wait_exact(uint32_t t)
{
    while ((int32_t)(t - cycles()) > 40)
        ;
    uint32_t d, to;
    __asm__ volatile(".option push\n"
                     ".option norvc\n"
                     "csrr %0, 0x7e2\n" /* the cycle counter of esp_cpu_get_cycle_count() */
                     "sub  %0, %2, %0\n"
                     "slti %1, %0, 0\n" /* too late: no nops */
                     "addi %1, %1, -1\n"
                     "and  %0, %0, %1\n"
                     "andi %0, %0, 63\n"
                     "slli %0, %0, 2\n"
                     "la   %1, 1f\n"
                     "sub  %1, %1, %0\n"
                     "jr   %1\n"
                     ".rept 63\n"
                     "nop\n"
                     ".endr\n"
                     "1:\n"
                     ".option pop\n"
                     : "=&r"(d), "=&r"(to)
                     : "r"(t));
}

uint32_t IRAM_ATTR iq_c3_play(uint32_t limit_s)
{
    static uint32_t *const bank[2] = {(uint32_t *)C3_BANK_A, (uint32_t *)C3_BANK_B};
    const uint32_t base = BANK_WORDS - 1u; /* bit 15 clear: 40 Msps */
    const uint32_t limit_banks = (uint32_t)((uint64_t)limit_s * CPU_HZ / SLOT_CYCLES);
    const uint32_t grant_before = GRANT_REG;
    unsigned reason = TX_END_REQUESTED;
    uint32_t late = 0, last_bank = 0xFFFFFFFFu;

    GRANT_REG = grant_before & ~15u;
    iq_c3_fill_cycles = 0;
    next_sample();
    fill_bank(bank[0]);
    fill_bank(bank[1]);
    iq_c3_fill_cycles = 0;

    uint32_t t = cycles() + 4800u;
    for (uint32_t k = 0; k <= last_bank; k++) {
        const uint32_t b = k & 1u;
        if ((int32_t)(t - cycles()) < 100) {
            late++;
            t = cycles() + 200u;
        }
        while ((int32_t)(t - cycles()) > 2500)
            pull();
        wait_exact(t);
        GRANT_REG = (grant_before & ~15u) | (b ? 4u : 2u);
        DAC_REG = base;
        DAC_REG = base | RUN_BIT;
        t += SLOT_CYCLES;
        if (k)
            fill_bank(bank[b ^ 1u]); /* the bank just left plays again next */
        if (st.ended && last_bank == 0xFFFFFFFFu)
            last_bank = k + 1u; /* what is in the other bank has still to be played */
        if (!st.ended && cycles() - st.last_rx > CPU_HZ / 2u) { /* 500 ms without data */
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
    GRANT_REG = grant_before;
    return (uint32_t)reason << 24 | (st.underruns > 255 ? 255u : st.underruns) << 16 | (late > 0xFFFF ? 0xFFFF : late);
}
