/* SPDX-License-Identifier: 0BSD
 * Research build only (idf.py -DESP32_PROBE=1): peek, poke, analog registers, channel and test carrier from the host. Not part of the
 * transmitter. */
#pragma once

#define PROBE_ADDR 0xC0 /* the address for PEEK and POKE */
#define PROBE_PEEK 0xC1
#define PROBE_POKE 0xC2
#define PROBE_ANA 0xCE  /* host << 16 | block << 8 | register */
#define PROBE_ANAW 0xD2 /* host << 24 | block << 16 | register << 8 | value */
#define PROBE_CHAN 0xD7 /* Wi-Fi channel 1..14 */
#define PROBE_TONE 0xD3 /* attenuation code of the test tone; 0x100 = off */
#define PROBE_RESYNCS 0xDA /* value: bytes skipped to find the records again, in the last session */
#define PROBE_BAUD 0xDB /* change the baud rate after the reply */
#define PROBE_TXMODE 0xD8 /* 1: the PHY's transmit test mode, 0: back */

#define PROBE_TUNE 0xD9 /* LO in 100 Hz units; value: locked << 16 | width of the lock << 8 | capacitor */

extern void chip_v7_set_chan_nomac(int channel, int width);

static uint32_t probe_addr, baud_wanted;

static uint8_t probe_execute(uint8_t op, uint32_t arg, uint32_t *value)
{
    switch (op) {
    case PROBE_ADDR:
        probe_addr = arg;
        return CTL_OK;
    case PROBE_PEEK:
        *value = REG(probe_addr);
        return CTL_OK;
    case PROBE_POKE:
        REG(probe_addr) = arg;
        return CTL_OK;
    case PROBE_ANA:
        *value = ram_chip_i2c_readReg((uint8_t)(arg >> 8), (uint8_t)(arg >> 16), (uint8_t)arg);
        return CTL_OK;
    case PROBE_ANAW:
        ram_chip_i2c_writeReg((uint8_t)(arg >> 16), (uint8_t)(arg >> 24), (uint8_t)(arg >> 8), (uint8_t)arg);
        return CTL_OK;
    case PROBE_RESYNCS:
        *value = last_resyncs;
        return CTL_OK;
    case PROBE_BAUD:
        baud_wanted = arg;
        return CTL_OK;
    case PROBE_CHAN:
        chip_v7_set_chan_nomac((int)arg, 0);
        return CTL_OK;
    case PROBE_TUNE: {
        uint32_t done = tune_pll(pll_word(arg * 100u));
        *value = done << 16 | (uint32_t)pll_lock.length << 8 | pll_lock.cap;
        return CTL_OK;
    }
    case PROBE_TONE:
        if (arg >= 0x100)
            ram_start_tx_tone(0, 0, 0, 0, 0, 0);
        else
            ram_start_tx_tone(1, 0, (int)arg, 0, 0, 0);
        return CTL_OK;
    case PROBE_TXMODE:
        if (arg)
            txcal_debuge_mode(0);
        else
            ram_txcal_work_mode();
        return CTL_OK;
    default:
        return CTL_UNKNOWN_OP;
    }
}
