/* SPDX-License-Identifier: 0BSD
 * ESP32-C3 transmit primitives. Register map read from the C3's libphy.a; it matches the ESP32-S3's (firmware/src/radio.c). */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "esp_rom_sys.h"

#define REG(a) (*(volatile uint32_t *)(a))
#define RFPLL_OWNER_REG 0x6000E0C4u /* bit 25: software RFPLL control */
#define TX_FRONTEND_I_REG REG(0x60006040u)
#define I2C_RFPLL 0x62
#define I2C_SDM 0x63

extern void txcal_debuge_mode(void);
extern void txcal_work_mode(void);
extern void start_tx_tone_step(int a, int i, int g, int b, int q, int h);

/* The PHY library's own accessors: they select the I2C master that serves the block, which the plain ROM functions
 * (esp_rom_regi2c_*) do not: everything read as 0 with those. */
extern uint8_t rom1_chip_i2c_readReg(uint8_t block, uint8_t host, uint8_t reg);
extern void rom1_chip_i2c_writeReg(uint8_t block, uint8_t host, uint8_t reg, uint8_t value);

static inline void analog_write(uint8_t block, uint8_t reg, uint8_t v) { rom1_chip_i2c_writeReg(block, 1, reg, v); }
static inline uint8_t analog_read(uint8_t block, uint8_t reg) { return rom1_chip_i2c_readReg(block, 1, reg); }
static inline void analog_write_bits(uint8_t block, uint8_t reg, uint8_t mask, uint8_t v)
{
    analog_write(block, reg, (uint8_t)((analog_read(block, reg) & ~mask) | (v & mask)));
}

/* Bits 17:10 hold (-g) & 0xFF: the gain code; smaller g is stronger. */
static inline void tx_set_gain(unsigned g)
{
    TX_FRONTEND_I_REG = (TX_FRONTEND_I_REG & ~(0xFFu << 10)) | (((0u - g) & 0xFFu) << 10);
}

/* LO = 30 MHz * (32 + W/65536) */
static inline uint32_t pll_word(uint32_t hz) { return (uint32_t)(((uint64_t)hz * 65536u + 15000000u) / 30000000u - 32u * 65536u); }

static inline void set_pll_capacitor(unsigned cap)
{
    analog_write(I2C_RFPLL, 1, (uint8_t)cap);
    analog_write_bits(I2C_RFPLL, 2, 0x10, (uint8_t)((cap >> 8) << 4));
}

static struct { unsigned first, length, cap, calibrated; } pll_lock;

/* As tune_pll() of the S3 firmware: program the word, calibrate, then pin the VCO capacitor to the middle of the locked range. */
static inline bool tune_pll(uint32_t word)
{
    REG(RFPLL_OWNER_REG) |= 1u << 25;
    analog_write_bits(I2C_RFPLL, 11, 0x40, 0);
    analog_write(I2C_SDM, 0, 0x07);
    analog_write(I2C_SDM, 3, (uint8_t)(word >> 16));
    analog_write(I2C_SDM, 4, (uint8_t)(word >> 8));
    analog_write(I2C_SDM, 5, (uint8_t)word);
    analog_write(I2C_SDM, 0, 0x17);
    analog_write_bits(I2C_RFPLL, 0, 0x40, 0x40);
    analog_write_bits(I2C_RFPLL, 0, 0x20, 0x00);
    analog_write_bits(I2C_RFPLL, 0, 0x20, 0x20);
    analog_write_bits(I2C_RFPLL, 0, 0x40, 0x00);
    bool calibrated = false;
    for (unsigned poll = 0; poll < 100 && !calibrated; poll++) {
        esp_rom_delay_us(20);
        calibrated = analog_read(I2C_RFPLL, 7) & 2;
    }
    pll_lock.calibrated = calibrated;
    if (!calibrated)
        return false;
    esp_rom_delay_us(5);
    uint8_t low = analog_read(I2C_RFPLL, 1), high = analog_read(I2C_RFPLL, 2), mode = analog_read(I2C_RFPLL, 11);
    analog_write_bits(I2C_RFPLL, 11, 0x40, 0x40);
    unsigned start = 0, len = 0, best_start = 0, best = 0;
    for (unsigned cap = 0; cap < 512; cap++) {
        set_pll_capacitor(cap);
        esp_rom_delay_us(20);
        if ((analog_read(I2C_RFPLL, 12) >> 2) & 3) {
            len = 0;
            continue;
        }
        if (len++ == 0)
            start = cap;
        if (len > best) {
            best = len;
            best_start = start;
        }
    }
    analog_write(I2C_RFPLL, 1, low);
    analog_write_bits(I2C_RFPLL, 2, 0x10, high);
    analog_write_bits(I2C_RFPLL, 11, 0x40, mode);
    if (!best)
        return false;
    pll_lock.first = best_start;
    pll_lock.length = best;
    pll_lock.cap = best_start + (best - 1) / 2;
    set_pll_capacitor(pll_lock.cap);
    analog_write_bits(I2C_RFPLL, 11, 0x40, 0x40);
    return true;
}

static inline bool tx_tune(uint32_t word)
{
    if (!tune_pll(word))
        return false;
    txcal_debuge_mode(); /* the PHY's transmit test mode; it may move the PLL, so tune again */
    return tune_pll(word);
}
