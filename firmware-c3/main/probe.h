/* SPDX-License-Identifier: 0BSD
 * Research build only (idf.py -DC3_PROBE=1): peek, poke, key the test carrier, fill a buffer and replay it with the DAC engine, all from
 * the host, to find out how the ESP32-C3's playback engine works. Not part of the transmitter. */
#pragma once
#include <math.h>
#include "esp_system.h"

#define PROBE_ADDR 0xC0 /* set the address for PEEK, POKE and FILL */
#define PROBE_PEEK 0xC1
#define PROBE_POKE 0xC2
#define PROBE_KEY 0xC3  /* LO in 100 Hz units, 0 = carrier off; value: the PLL word */
#define PROBE_FILL 0xC4 /* 16384 words at the address: bits 0..15 periods per buffer, 16..31 amplitude (0 = the constant I = 200) */
#define PROBE_PLAY 0xC5 /* replay for so many ms (<= 3000); arg bit 31: 80 Msps. value: buffers played */

#define PROBE_GRANTS 0xC6 /* bytes: grant for even buffers, for odd buffers, grant while playing (0xFF: leave it) */

#define PROBE_WTEST 0xC9 /* play one buffer with the grant of arg (bits 0..3) and write 4096 words at the address meanwhile;
                          * value: wrong words while playing | wrong words afterwards << 16 */
#define PROBE_IQGAIN 0xCC /* gain code of the following I/Q sessions */
#define PROBE_SP 0xCB    /* value: an address on the command task's stack */
#define PROBE_UP 0xCA    /* value: reset reason << 24 | seconds of uptime */
#define PROBE_DUR 0xC7  /* value: the shortest trigger-to-done time of the last PLAY, CPU cycles */
#define PROBE_FILLCYCLES 0xC8 /* value: the longest bank fill of the last I/Q session */

#define PROBE_GRANT_REG REG(0x600C1020u)
#define PROBE_DAC_REG REG(0x60033D64u) /* words - 1, bit 15, bit 31 run, bit 18 done */

static uint32_t probe_grants = 0xFFFFFFFFu;

static uint32_t probe_addr, probe_key_at, probe_dur;
static bool probe_keyed;

static void probe_unkey(void)
{
    start_tx_tone_step(0, 0, 0, 0, 0, 0);
    txcal_work_mode();
    tune_pll(pll_word(PARK_HZ));
    probe_keyed = false;
}

#define PROBE_DRIVE 0xD6 /* capacitor register << 16 (0x100 << 16: searched) | rf gain code, for the following tunes */
#define PROBE_ANA 0xCE  /* block << 8 | register: read an analog register */
#define PROBE_ANAW 0xD2 /* block << 16 | register << 8 | value: write one */
#define PROBE_TONE 0xD3 /* tone gain << 16 | MHz: the resonance search's test tone there; 0 = off */
#define PROBE_SAR 0xD4  /* value: the power detector */
#define PROBE_RESONANCE 0xD5 /* value: what the last tune found: detector << 16 | tone gain << 8 | capacitor */

static uint8_t probe_execute(uint8_t op, uint32_t arg, uint32_t *value)
{
    switch (op) {
    case PROBE_ANA:
        *value = analog_read((uint8_t)(arg >> 8), (uint8_t)arg);
        return CTL_OK;
    case PROBE_ANAW:
        analog_write((uint8_t)(arg >> 16), (uint8_t)(arg >> 8), (uint8_t)arg);
        return CTL_OK;
    case PROBE_TONE:
        if (!arg) {
            probe_unkey();
            return CTL_OK;
        }
        if (!tx_tune(pll_word((arg & 0xFFFF) * 1000000u)))
            return CTL_FAILED;
        start_tx_tone_step(1, 128, (int)(arg >> 16), 0, 0, 0);
        probe_keyed = true;
        probe_key_at = cycles();
        return CTL_OK;
    case PROBE_SAR:
        *value = (uint32_t)get_tone_sar_dout(1) & 0xFFFFu;
        return CTL_OK;
    case PROBE_RESONANCE:
        *value = (uint32_t)resonance.detector << 16 | (uint32_t)resonance.tone_gain << 8 | resonance.cap;
        return CTL_OK;
    case PROBE_DRIVE:
        drive.rf = (uint8_t)arg;
        drive.cap = (arg >> 16) >= 0x100 ? -1 : (int16_t)(arg >> 16);
        return CTL_OK;
    case PROBE_ADDR:
        probe_addr = arg;
        return CTL_OK;
    case PROBE_GRANTS:
        probe_grants = arg;
        return CTL_OK;
    case PROBE_IQGAIN:
        iq_c3_gain = arg & 0xFF;
        return CTL_OK;
    case PROBE_SP: {
        uint32_t here;
        *value = (uint32_t)(uintptr_t)&here;
        return CTL_OK;
    }
    case PROBE_UP:
        *value = (uint32_t)esp_reset_reason() << 24 | (xTaskGetTickCount() / configTICK_RATE_HZ);
        return CTL_OK;
    case PROBE_WTEST: {
        volatile uint32_t *p = (volatile uint32_t *)probe_addr;
        uint32_t wrong = 0, later = 0, before = PROBE_GRANT_REG;
        for (uint32_t n = 0; n < 4096; n++)
            p[n] = 0;
        portDISABLE_INTERRUPTS();
        PROBE_GRANT_REG = (before & ~15u) | (arg & 15u);
        PROBE_DAC_REG = 16383u;
        PROBE_DAC_REG = 16383u | 1u << 31;
        for (uint32_t n = 0; n < 4096; n++)
            p[n] = 0x5A000000u | n;
        for (uint32_t n = 0; n < 4096; n++)
            wrong += p[n] != (0x5A000000u | n);
        uint32_t t = cycles();
        while (!(PROBE_DAC_REG & 1u << 18) && cycles() - t < CPU_HZ / 100u)
            ;
        PROBE_DAC_REG = 0;
        PROBE_GRANT_REG = before;
        portENABLE_INTERRUPTS();
        for (uint32_t n = 0; n < 4096; n++)
            later += p[n] != (0x5A000000u | n);
        *value = wrong | later << 16;
        return CTL_OK;
    }
    case PROBE_DUR:
        *value = probe_dur;
        return CTL_OK;
    case PROBE_FILLCYCLES:
        *value = iq_c3_fill_cycles;
        return CTL_OK;
    case PROBE_PEEK:
        *value = REG(probe_addr);
        return CTL_OK;
    case PROBE_POKE:
        REG(probe_addr) = arg;
        return CTL_OK;
    case PROBE_KEY: {
        if (!arg) {
            probe_unkey();
            return CTL_OK;
        }
        uint32_t hz = arg * 100u;
        if (hz < TX_MIN_HZ || hz > TX_MAX_HZ)
            return CTL_BAD_ARGUMENT;
        *value = pll_word(hz);
        if (!tx_tune(*value))
            return CTL_FAILED;
        start_tx_tone_step(1, 0, 70, 0, 0, 0);
        probe_keyed = true;
        probe_key_at = cycles();
        return CTL_OK;
    }
    case PROBE_FILL: {
        volatile uint32_t *p = (volatile uint32_t *)probe_addr;
        uint32_t periods = arg & 0xFFFF;
        float amp = (float)(arg >> 16 > 500 ? 500 : arg >> 16);
        for (uint32_t n = 0; n < 16384; n++) {
            float x = 6.2831853f * (float)((periods * n) & 16383u) / 16384.0f;
            int32_t i = amp > 0 ? (int32_t)lroundf(amp * cosf(x)) : 200;
            int32_t q = amp > 0 ? (int32_t)lroundf(amp * sinf(x)) : 0;
            p[n] = ((uint32_t)i & 0x3FFu) | (((uint32_t)q & 0x3FFu) << 10);
        }
        return CTL_OK;
    }
    case PROBE_PLAY: {
        uint32_t ms = arg & 0xFFFF, cfg = 16383u | (arg >> 31 ? 1u << 15 : 0), count = 0;
        if (ms > 3000)
            return CTL_BAD_ARGUMENT;
        portDISABLE_INTERRUPTS();
        probe_dur = 0xFFFFFFFFu;
        uint32_t start = cycles();
        while (cycles() - start < ms * (CPU_HZ / 1000u)) {
            uint32_t grant = (probe_grants >> (count & 1 ? 8 : 0)) & 0xFF, during = (probe_grants >> 16) & 0xFF;
            if (grant != 0xFF)
                PROBE_GRANT_REG = (PROBE_GRANT_REG & ~15u) | grant;
            PROBE_DAC_REG = cfg;
            PROBE_DAC_REG = cfg | 1u << 31;
            uint32_t t = cycles();
            if (during != 0xFF) {
                while (cycles() - t < CPU_HZ / 50000u) /* 20 us into the buffer */
                    ;
                PROBE_GRANT_REG = (PROBE_GRANT_REG & ~15u) | during;
            }
            while (!(PROBE_DAC_REG & 1u << 18) && cycles() - t < CPU_HZ / 100u)
                ;
            if (!(PROBE_DAC_REG & 1u << 18))
                break; /* the engine does not finish */
            uint32_t took = cycles() - t;
            if (during == 0xFF && took < probe_dur)
                probe_dur = took;
            count++;
        }
        PROBE_DAC_REG = 0;
        portENABLE_INTERRUPTS();
        *value = count;
        return CTL_OK;
    }
    default:
        return CTL_UNKNOWN_OP;
    }
}

/* the carrier does not stay on if the host goes away */
static void probe_idle(void)
{
    if (probe_keyed && cycles() - probe_key_at > 20u * CPU_HZ)
        probe_unkey();
}
