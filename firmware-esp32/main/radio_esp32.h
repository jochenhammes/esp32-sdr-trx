/* SPDX-License-Identifier: 0BSD
 * ESP32 (the first one) transmit primitives, read from the chip's libphy.a. */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "esp_rom_sys.h"

#define REG(a) (*(volatile uint32_t *)(a))

extern void txcal_debuge_mode(int mode);
extern void ram_txcal_work_mode(void);
extern void ram_start_tx_tone(int on, int frequency, int attenuation, int on2, int frequency2, int attenuation2);
extern uint8_t ram_chip_i2c_readReg(uint8_t block, uint8_t host, uint8_t reg);
extern void ram_chip_i2c_writeReg(uint8_t block, uint8_t host, uint8_t reg, uint8_t value);

/* ---- the RF PLL --------------------------------------------------------------- */

#define I2C_RFPLL 0x62 /* served by I2C master 1 */
#define I2C_SDM 0x63   /* served by I2C master 0 */

static inline uint8_t analog_read(uint8_t block, uint8_t reg) { return ram_chip_i2c_readReg(block, block == I2C_SDM ? 0 : 1, reg); }
static inline void analog_write(uint8_t block, uint8_t reg, uint8_t v) { ram_chip_i2c_writeReg(block, block == I2C_SDM ? 0 : 1, reg, v); }
static inline void analog_write_bits(uint8_t block, uint8_t reg, uint8_t mask, uint8_t v)
{
    analog_write(block, reg, (uint8_t)((analog_read(block, reg) & ~mask) | (v & mask)));
}

/* LO = 30 MHz * (32 + W/65536), with the board's 40 MHz crystal */
static inline uint32_t pll_word(uint32_t hz) { return (uint32_t)(((uint64_t)hz * 65536u + 15000000u) / 30000000u - 32u * 65536u); }

/* Bit 25: software owns the RFPLL; bit 8: the hardware may set frequencies. As phy_dis_hw_set_freq() leaves them. */
#define RFPLL_OWNER_REG 0x3FF4E0C4u

static struct { uint8_t first, length, cap; } pll_lock;

/* Register 5 of the PLL block says where the VCO capacitor (register 1) stands: 1 too low, 2 too high, 0 locked. */
static inline unsigned pll_flags(unsigned cap)
{
    analog_write(I2C_RFPLL, 1, (uint8_t)cap);
    esp_rom_delay_us(50);
    return analog_read(I2C_RFPLL, 5) & 3u;
}

/* The word as the ROM's set_rf_freq_offset() writes it, a restart of the calibration, and then the capacitor in the middle of the
 * locked range, which is two or three codes wide. */
static inline bool tune_pll_once(uint32_t word)
{
    REG(RFPLL_OWNER_REG) = (REG(RFPLL_OWNER_REG) | 1u << 25) & ~(1u << 8);
    esp_rom_delay_us(2);
    analog_write(I2C_SDM, 0, 0x07);
    analog_write(I2C_SDM, 3, (uint8_t)(word >> 16));
    analog_write(I2C_SDM, 4, (uint8_t)(word >> 8));
    analog_write(I2C_SDM, 5, (uint8_t)word);
    analog_write(I2C_SDM, 0, 0x17);
    analog_write_bits(I2C_RFPLL, 0, 0x40, 0x40);
    analog_write_bits(I2C_RFPLL, 0, 0x20, 0x00);
    analog_write_bits(I2C_RFPLL, 0, 0x20, 0x20);
    analog_write_bits(I2C_RFPLL, 0, 0x40, 0x00);
    esp_rom_delay_us(200);
    unsigned low = 0, high = 255, cap = 0;
    bool found = false;
    while (low <= high && !found) {
        cap = (low + high) / 2;
        unsigned f = pll_flags(cap);
        if (f == 0)
            found = true;
        else if (f == 1)
            low = cap + 1;
        else if (cap)
            high = cap - 1;
        else
            break;
    }
    if (!found)
        return false;
    unsigned first = cap, last = cap;
    while (first > 0 && pll_flags(first - 1) == 0)
        first--;
    while (last < 255 && pll_flags(last + 1) == 0)
        last++;
    pll_lock.first = (uint8_t)first;
    pll_lock.length = (uint8_t)(last - first + 1);
    pll_lock.cap = (uint8_t)((first + last) / 2);
    return pll_flags(pll_lock.cap) == 0;
}

/* ---- the transmit path --------------------------------------------------------- */

/* The test tone's register, as the ROM's start_tx_tone_step() fills it: bits 17:10 hold (-g) & 0xFF, the gain code (smaller g is
 * stronger), bit 18 switches the tone generator on. */
#define TX_FRONTEND_I_REG REG(0x600060B8u)
static inline void tx_set_gain(unsigned g)
{
    TX_FRONTEND_I_REG = (TX_FRONTEND_I_REG & ~(0xFFu << 10)) | (((0u - g) & 0xFFu) << 10);
}

/* The lowest byte of the PLL word while the carrier is on, straight to the analog I2C master that serves the block (the library's
 * accessor switches the hardware tuning off and on around each write). The write goes on in the background. */
#define I2C_MASTER0_REG REG(0x3FF4E000u)
static inline void sdm_write_low(uint8_t v)
{
    while (I2C_MASTER0_REG & 1u << 25)
        ;
    I2C_MASTER0_REG = I2C_SDM | 5u << 8 | (uint32_t)v << 16 | 1u << 24;
}

/* At the low end of the band the locked range is a single code now and then, and a search can step past it: calibrate again. */
static inline bool tune_pll(uint32_t word)
{
    for (unsigned attempt = 0; attempt < 5; attempt++)
        if (tune_pll_once(word))
            return true;
    return false;
}
