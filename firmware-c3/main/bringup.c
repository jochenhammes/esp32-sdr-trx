/* SPDX-License-Identifier: 0BSD
 * Bring-up firmware for measuring the ESP32-C3's test carrier: frequency and amplitude steering. Text commands over USB.
 * The carrier is on only inside a command and for at most 30 s. */
#include <stdio.h>
#include <string.h>
#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "esp_cpu.h"
#include "esp_event.h"
#include "esp_wifi.h"
#include "nvs_flash.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "radio_c3.h"

#define MAX_ON_MS 30000
static uint32_t word;
static bool tuned;

static void delay_ms(unsigned ms)
{
    while (ms--)
        esp_rom_delay_us(1000);
}

static void carrier_on(unsigned g)
{
    start_tx_tone_step(1, 0, g, 0, 0, 0);
}

static void carrier_off(void)
{
    analog_write(I2C_SDM, 5, (uint8_t)word);
    start_tx_tone_step(0, 0, 0, 0, 0, 0);
}

static void command(const char *line)
{
    unsigned a, b, c, dwell;
    int from, to, step;
    if (sscanf(line, "r %x", &a) == 1) {
        printf("OK %08x = %08x\n", a, (unsigned)REG(a));
    } else if (sscanf(line, "w %x %x", &a, &b) == 2) {
        REG(a) = b;
        printf("OK %08x = %08x\n", a, (unsigned)REG(a));
    } else if (sscanf(line, "ana %u %u", &a, &b) == 2) {
        unsigned v = analog_read(a, b);
        printf("OK %u.%u = %02x  host0=%08x host1=%08x cfg=%08x %08x\n", a, b, v, (unsigned)REG(0x6000E000u), (unsigned)REG(0x6000E004u),
               (unsigned)REG(0x6000E044u), (unsigned)REG(0x6000E048u));
    } else if (!strcmp(line, "dump")) {
        printf("OK own=%08x rfpll:", (unsigned)REG(RFPLL_OWNER_REG));
        for (int r = 0; r < 13; r++)
            printf(" %02x", analog_read(I2C_RFPLL, r));
        printf(" sdm:");
        for (int r = 0; r < 7; r++)
            printf(" %02x", analog_read(I2C_SDM, r));
        printf(" fe=%08x\n", (unsigned)TX_FRONTEND_I_REG);
    } else if (sscanf(line, "tune %u", &a) == 1) {
        if (a < 2320000000u || a > 2450000000u) {
            puts("ERR range 2320..2450 MHz");
            return;
        }
        word = pll_word(a);
        tuned = tx_tune(word);
        printf("%s word=0x%06x low=%u cap=%u locked=%u+%u cal=%u\n", tuned ? "OK" : "ERR tune", (unsigned)word, (unsigned)(word & 255),
               pll_lock.cap, pll_lock.first, pll_lock.length, pll_lock.calibrated);
    } else if (!tuned) {
        puts("ERR tune first");
    } else if (sscanf(line, "carrier %u %u", &a, &b) == 2 && a <= 127 && b <= MAX_ON_MS) {
        carrier_on(a);
        delay_ms(b);
        carrier_off();
        puts("OK");
    } else if (sscanf(line, "fsweep %u %d %d %d %u", &a, &from, &to, &step, &dwell) == 5 && a <= 127 && step > 0 && to >= from &&
               (unsigned)((to - from) / step + 1) * dwell <= MAX_ON_MS) {
        /* offsets in PLL word steps, written to the low byte only; refuse what would carry */
        int base = word & 255;
        if (base + from < 0 || base + to > 255) {
            puts("ERR offsets carry out of the low byte");
            return;
        }
        carrier_on(a);
        delay_ms(200);
        for (int o = from; o <= to; o += step) {
            analog_write(I2C_SDM, 5, (uint8_t)(base + o));
            delay_ms(dwell);
        }
        carrier_off();
        puts("OK");
    } else if (sscanf(line, "gsweep %u %u %u %u", &a, &b, &c, &dwell) == 4 && b <= 255 && a <= b && c > 0 &&
               ((b - a) / c + 1) * dwell <= MAX_ON_MS) {
        carrier_on(127);
        delay_ms(200);
        for (unsigned g = a; g <= b; g += c) {
            tx_set_gain(g);
            delay_ms(dwell);
        }
        carrier_off();
        puts("OK");
    } else if (!strncmp(line, "bench", 5)) {
        uint32_t t0 = esp_cpu_get_cycle_count();
        for (int i = 0; i < 1000; i++)
            analog_write(I2C_SDM, 5, (uint8_t)word);
        uint32_t t1 = esp_cpu_get_cycle_count();
        for (int i = 0; i < 1000; i++)
            tx_set_gain(127);
        uint32_t t2 = esp_cpu_get_cycle_count();
        printf("OK cycles per pll-byte write %u, per gain write %u (at 160 MHz)\n", (unsigned)((t1 - t0) / 1000),
               (unsigned)((t2 - t1) / 1000));
    } else {
        puts("ERR unknown command");
    }
}

void app_main(void)
{
    usb_serial_jtag_driver_config_t cfg = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&cfg));
    usb_serial_jtag_vfs_use_driver();
    setvbuf(stdin, NULL, _IONBF, 0);
    /* The ordinary Wi-Fi start brings up clocks, power domain and PHY calibration (esp_phy_enable() alone hung in the
     * calibration). The station is never told to scan or connect, so it does not transmit. */
    ESP_ERROR_CHECK(nvs_flash_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    puts("READY espdr-c3 bringup");
    char line[96];
    unsigned n = 0;
    for (;;) {
        uint8_t ch;
        if (usb_serial_jtag_read_bytes(&ch, 1, portMAX_DELAY) != 1)
            continue;
        if (ch == '\n' || ch == '\r') {
            line[n] = 0;
            if (n)
                command(line);
            fflush(stdout);
            n = 0;
        } else if (n < sizeof(line) - 1) {
            line[n++] = (char)ch;
        }
    }
}
