/* SPDX-License-Identifier: 0BSD
 * ESP32-C3 transmitter: the protocol of the ESP32-S3 transmitter (firmware/protocol/control.h and transmit.h) on the C3's USB
 * Serial/JTAG port, polar modulation of the PHY's test carrier (FM, SSB, RTTY, constant-envelope IQ; the record loop is
 * radio_tx_run() of firmware/src/radio.c) and I/Q sessions through the playback engine (iq_stream_c3.c, which makes the image as a
 * whole GPL-3.0-or-later). No receiver. */
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "driver/temperature_sensor.h"
#include "esp_attr.h"
#include "esp_cpu.h"
#include "esp_mac.h"
#include "esp_phy_cert_test.h"
#include "esp_phy_init.h"
#include "esp_private/periph_ctrl.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal/temperature_sensor_ll.h"
#include "hal/usb_serial_jtag_ll.h"
#include "soc/rtc_cntl_reg.h"
#include "control.h"
#include "iq_stream_c3.h"
#include "radio_c3.h"
#include "transmit.h"

#define CPU_HZ 160000000u
#define C3_REVISION 2u /* of this firmware; espdr-tx replaces an older one (CTL_INFO argument 4, espdr.board.C3_REVISION) */
#define CTL_BUILD_FLAGS (CTL_BUILD_NARROWBAND | CTL_BUILD_TX | CTL_BUILD_TX_IQ | CTL_BUILD_C3)
#define RING_RECORDS 16384u /* 64 KiB; the host keeps at most about 8000 in it */
#define WATCHDOG_CYCLES (CPU_HZ / 2u)
#define CARRIER_LEAD_US 20000u
#define STATUS_PERIOD_US 5000u
#define PARK_HZ 2412000000u /* after a session the LO leaves the frequency it sent on: it leaks a little */

static uint32_t *const ring = (uint32_t *)C3_BANK_A; /* reserved in iq_stream_c3.c, free outside an I/Q session */
static struct {
    uint32_t lo_hz, rate_hz, limit_s;
    int32_t drift_hz;
    uint32_t word;
} tx = {.rate_hz = 40000, .limit_s = 600};

static inline uint32_t cycles(void) { return esp_cpu_get_cycle_count(); }

/* ---- the USB port, polled ---------------------------------------------------- */

static inline int serial_read(void)
{
    uint8_t c;
    return usb_serial_jtag_ll_read_rxfifo(&c, 1) ? c : -1;
}

/* Writes if the IN buffer is free, else drops: never waits. */
static inline void serial_try_write(const void *data, unsigned size)
{
    if (usb_serial_jtag_ll_txfifo_writable()) {
        usb_serial_jtag_ll_write_txfifo(data, size);
        usb_serial_jtag_ll_txfifo_flush();
    }
}

/* ---- control protocol ---------------------------------------------------------- */

static uint32_t crc32(const uint8_t *p, unsigned n)
{
    uint32_t c = 0xFFFFFFFFu;
    while (n--) {
        c ^= *p++;
        for (int k = 0; k < 8; k++)
            c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return ~c;
}

static uint32_t load_le(const uint8_t *p, unsigned n)
{
    uint32_t v = 0;
    while (n--)
        v = v << 8 | p[n];
    return v;
}

static void store_le(uint8_t *p, uint32_t v, unsigned n)
{
    for (unsigned i = 0; i < n; i++)
        p[i] = (uint8_t)(v >> (8 * i));
}

static void reply(uint8_t op, uint8_t status, uint16_t seq, uint32_t value)
{
    uint8_t f[CTL_RESPONSE_BYTES] = {CTL_RESPONSE_MAGIC, CTL_NODE_ESP, op, status};
    store_le(f + 4, seq, 2);
    store_le(f + 8, value, 4);
    store_le(f + 12, crc32(f, 12), 4);
    for (uint32_t t = cycles(); !usb_serial_jtag_ll_txfifo_writable() && cycles() - t < CPU_HZ / 10u;)
        ;
    serial_try_write(f, sizeof(f));
}

/* ---- session ------------------------------------------------------------------- */

static uint8_t tx_begin(uint32_t *value)
{
    if (tx.lo_hz < TX_MIN_HZ || tx.lo_hz > TX_MAX_HZ)
        return CTL_BAD_ARGUMENT;
    uint32_t word = pll_word(tx.lo_hz);
    *value = word;
    unsigned low = word & 0xFF;
    if (low < TX_LOW_MARGIN || low > 255 - TX_LOW_MARGIN)
        return CTL_BAD_ARGUMENT;
    if (!tx_tune(word))
        return CTL_FAILED;
    tx.word = word;
    return CTL_OK;
}

static inline void tx_pull(uint32_t *head, uint32_t tail, uint32_t *stage, unsigned *count, uint32_t *last_rx)
{
    int c;
    for (unsigned budget = 64; budget && (c = serial_read()) >= 0; budget--) {
        *stage |= (uint32_t)c << (8 * *count);
        *last_rx = cycles();
        if (++*count == TX_RECORD_BYTES) {
            uint32_t next = *head + 1 == RING_RECORDS ? 0 : *head + 1;
            if (next != tail) { /* else the host did not respect the fill level: drop */
                ring[*head] = *stage;
                *head = next;
            }
            *stage = 0;
            *count = 0;
        }
    }
}

static inline uint32_t sat8(uint32_t v) { return v > 255 ? 255 : v; }

static inline void send_status(unsigned seq, uint32_t fill, uint32_t underruns, uint32_t late, uint8_t flags)
{
    uint8_t f[TX_STATUS_BYTES] = {TX_STATUS_MAGIC,       (uint8_t)seq,       (uint8_t)fill, (uint8_t)(fill >> 8),
                                  (uint8_t)sat8(underruns), (uint8_t)sat8(late), flags,      0};
    f[7] = (uint8_t)(0x100 - (f[0] + f[1] + f[2] + f[3] + f[4] + f[5] + f[6]));
    serial_try_write(f, sizeof(f));
}

/* Runs with interrupts off from the first record to the end of the session. */
static uint32_t IRAM_ATTR tx_run(void)
{
    uint32_t head = 0, tail = 0, stage = 0, underruns = 0, late = 0, last_rx = cycles();
    unsigned staged = 0, reason = TX_END_REQUESTED, seq = 0;
    bool ended = false, carrier = false, end_flag_seen = false;
    const uint32_t period = CPU_HZ / tx.rate_hz;
    const uint32_t base = tx.word & 0xFF;
    uint32_t status_due = cycles();

    portDISABLE_INTERRUPTS();
    /* wait for the prefill (or a short clip that already carries the end record), reporting the fill level meanwhile */
    uint32_t started = cycles();
    for (;;) {
        tx_pull(&head, tail, &stage, &staged, &last_rx);
        uint32_t fill = head >= tail ? head - tail : head + RING_RECORDS - tail;
        if (fill >= TX_PREFILL)
            break;
        if (fill && ((ring[(head ? head : RING_RECORDS) - 1] >> 24) & TX_FLAG_END))
            break;
        if (cycles() - started > 3u * CPU_HZ) {
            reason = TX_END_WATCHDOG;
            ended = true;
            break;
        }
        if ((int32_t)(cycles() - status_due) >= 0) {
            send_status(seq++, fill, 0, 0, 0);
            status_due += STATUS_PERIOD_US * (CPU_HZ / 1000000u);
        }
    }

    uint32_t played = 0;
    if (!ended) {
        /* key the carrier at the weakest end of the smooth gain branch, with 20 ms of plain carrier before the first record */
        start_tx_tone_step(1, 0, TX_GAIN_WEAKEST, 0, 0, 0);
        carrier = true;
        int32_t c = (int32_t)(-((int64_t)tx.drift_hz << 24) * 65536 / 30000000), cacc = 0; /* drift correction in word steps, Q24 */
        uint32_t lead_end = cycles() + CARRIER_LEAD_US * (CPU_HZ / 1000000u);
        while ((int32_t)(cycles() - lead_end) < 0)
            tx_pull(&head, tail, &stage, &staged, &last_rx);
        for (uint32_t i = 0; i < tx.rate_hz / 50u; i++)
            c -= c >> 15;
        int32_t e1 = 0, e2 = 0; /* quantisation errors of the last two updates, Q16 */
        uint32_t record = TX_GAIN_WEAKEST << 16;
        const uint32_t total = tx.limit_s * tx.rate_hz;
        uint32_t next = cycles() + period;
        uint32_t status_every = tx.rate_hz / 200u, status_count = 0;
        while (!ended) {
            if ((int32_t)(cycles() - next) > 0)
                late++;
            while ((int32_t)(cycles() - next) < 0)
                ;
            next += period;
            tx_pull(&head, tail, &stage, &staged, &last_rx);
            if (tail != head) {
                record = ring[tail];
                tail = tail + 1 == RING_RECORDS ? 0 : tail + 1;
                if ((record >> 24) & TX_FLAG_END)
                    end_flag_seen = true;
            } else {
                underruns++;
                if (cycles() - last_rx > WATCHDOG_CYCLES) {
                    reason = TX_END_WATCHDOG;
                    break;
                }
            }
            unsigned g = (record >> 16) & 0xFF;
            g = g < TX_GAIN_STRONGEST ? TX_GAIN_STRONGEST : g > TX_GAIN_WEAKEST ? TX_GAIN_WEAKEST : g;
            int32_t v = (int32_t)(int16_t)(record & 0xFFFF) * 4096; /* 1/16 step in Q16 */
            cacc += c;
            int32_t wc = (cacc + (1 << 23)) >> 24;
            cacc -= wc << 24;
            c -= c >> 15;
            int32_t u = v - 2 * e1 + e2; /* second-order error feedback: noise transfer function (1 - z^-1)^2 */
            int32_t w = (u + 0x8000) >> 16;
            e2 = e1;
            e1 = w * 65536 - u;
            int32_t dw = w + wc;
            dw = dw > TX_MAX_STEPS ? TX_MAX_STEPS : dw < -TX_MAX_STEPS ? -TX_MAX_STEPS : dw;
            tx_set_gain(g);
            analog_write(I2C_SDM, 5, (uint8_t)((int32_t)base + dw));
            played++;
            if (end_flag_seen) {
                ended = true;
                break;
            }
            if (played >= total) {
                reason = TX_END_LIMIT;
                break;
            }
            if (++status_count >= status_every) {
                status_count = 0;
                send_status(seq++, head >= tail ? head - tail : head + RING_RECORDS - tail, underruns, late, TX_STATUS_CARRIER);
            }
        }
    }

    if (carrier) {
        analog_write(I2C_SDM, 5, (uint8_t)base);
        start_tx_tone_step(0, 0, 0, 0, 0, 0);
    }
    portENABLE_INTERRUPTS();
    txcal_work_mode();
    if (!tune_pll(pll_word(PARK_HZ)))
        reason = TX_END_FAILED;
    return (uint32_t)reason << 24 | sat8(underruns) << 16 | (late > 0xFFFF ? 0xFFFF : late);
}

static uint8_t iq_begin(uint32_t *value)
{
    if (tx.lo_hz < TX_MIN_HZ + TX_IQ_EDGE_HZ || tx.lo_hz > TX_MAX_HZ - TX_IQ_EDGE_HZ)
        return CTL_BAD_ARGUMENT;
    *value = pll_word(tx.lo_hz);
    if (!tx_tune(*value))
        return CTL_FAILED;
    tx.word = *value;
    return CTL_OK;
}

static uint32_t iq_run(void)
{
    uint32_t summary = (uint32_t)TX_END_WATCHDOG << 24;
    portDISABLE_INTERRUPTS();
    if (iq_c3_prefill()) {
        start_tx_tone_step(1, 0, (int)iq_c3_gain, 0, 0, 0);
        TX_FRONTEND_I_REG &= ~(1u << 18); /* switch off the PHY's tone generator: only the engine's samples are sent */
        summary = iq_c3_play(tx.limit_s);
        start_tx_tone_step(0, 0, 0, 0, 0, 0);
    }
    portENABLE_INTERRUPTS();
    txcal_work_mode();
    if (!tune_pll(pll_word(PARK_HZ)))
        summary = (summary & 0xFFFFFFu) | (uint32_t)TX_END_FAILED << 24;
    return summary;
}

/* ---- temperature ---------------------------------------------------------------- */

/* TX_OP_TEMP in the encoding of the S3: range << 24 | sum of 16 raw readings. The sensor runs in one range, -10 .. 80 C, which is
 * range 2 (offset 0) of the host's formula, whatever range is asked for. */
static uint32_t chip_temperature(void)
{
    uint32_t sum = 0;
    for (unsigned k = 0; k < 16; k++) {
        sum += temperature_sensor_ll_get_raw_value() & 0xFFu;
        esp_rom_delay_us(50);
    }
    return 2u << 24 | sum;
}

#ifdef C3_PROBE
#include "probe.h"
#endif

/* ---- commands ------------------------------------------------------------------ */

static uint32_t (*session_wanted)(void); /* a begin was answered: this runs the session after the reply */

static uint8_t execute(uint8_t op, uint32_t arg, uint32_t *value)
{
    uint8_t mac[6];
    switch (op) {
    case CTL_INFO:
        if (arg > 4)
            return CTL_BAD_ARGUMENT;
        esp_read_mac(mac, ESP_MAC_WIFI_STA);
        *value = arg == 0 ? CTL_ESP_FIRMWARE_ID : arg == 1 ? load_le(mac, 4) : arg == 2 ? load_le(mac + 4, 2)
                 : arg == 3 ? CTL_BUILD_FLAGS : C3_REVISION;
        return CTL_OK;
    case CTL_SAFE:
    case ESP_STOP:
    case ESP_ARG_HIGH: /* kept by the command loop */
        return CTL_OK;
    case TX_OP_LO:
        if (arg < TX_MIN_HZ / 100u || arg > TX_MAX_HZ / 100u)
            return CTL_BAD_ARGUMENT;
        tx.lo_hz = arg * 100u;
        return CTL_OK;
    case TX_OP_RATE:
        if (arg < 8000 || arg > 40000)
            return CTL_BAD_ARGUMENT;
        tx.rate_hz = arg;
        return CTL_OK;
    case TX_OP_DRIFT:
        tx.drift_hz = (int16_t)arg;
        return tx.drift_hz >= -2000 && tx.drift_hz <= 2000 ? CTL_OK : CTL_BAD_ARGUMENT;
    case TX_OP_LIMIT:
        if (arg < 1 || arg > 3600)
            return CTL_BAD_ARGUMENT;
        tx.limit_s = arg;
        return CTL_OK;
    case TX_OP_TEMP:
        *value = chip_temperature();
        return CTL_OK;
    case TX_OP_BEGIN: {
        uint8_t status = tx_begin(value);
        session_wanted = status == CTL_OK ? tx_run : 0;
        return status;
    }
    case TX_OP_IQ_BEGIN: {
        uint8_t status = iq_begin(value);
        session_wanted = status == CTL_OK ? iq_run : 0;
        return status;
    }
    default:
#ifdef C3_PROBE
        return probe_execute(op, arg, value);
#else
        return CTL_UNKNOWN_OP;
#endif
    }
}

void app_main(void)
{
    /* The radio without Wi-Fi: the modem's power domain (esp_phy_enable() alone hangs in the calibration without it), then the
     * PHY's clocks and its full calibration. The marks in RTC_CNTL_STORE2 say how far a start that hangs got. */
    REG(RTC_CNTL_STORE2_REG) = 1;
    esp_wifi_power_domain_on();
    REG(RTC_CNTL_STORE2_REG) = 2;
    wifi_module_enable();
    esp_phy_enable(PHY_MODEM_WIFI);
    phy_wifi_enable_set(1);
    REG(RTC_CNTL_STORE2_REG) = 3;

    temperature_sensor_handle_t sensor;
    temperature_sensor_config_t range = TEMPERATURE_SENSOR_CONFIG_DEFAULT(-10, 80);
    ESP_ERROR_CHECK(temperature_sensor_install(&range, &sensor));
    ESP_ERROR_CHECK(temperature_sensor_enable(sensor));

    uint8_t request[CTL_REQUEST_BYTES];
    unsigned received = 0;
    uint16_t arg_high = 0; /* from ESP_ARG_HIGH, for the next request only */
    uint32_t last_byte = cycles();
    for (;;) {
        if (received && cycles() - last_byte > CPU_HZ / 4u) {
            received = 0; /* abandon a request whose sender went away */
            arg_high = 0;
        }
#ifdef C3_PROBE
        probe_idle();
#endif
        int byte = serial_read();
        if (byte < 0) {
            vTaskDelay(1);
            continue;
        }
        last_byte = cycles();
        if (received == 0 && byte != CTL_REQUEST_MAGIC)
            continue;
        request[received++] = (uint8_t)byte;
        if (received < sizeof(request))
            continue;
        received = 0;
        if (load_le(request + 6, 4) != crc32(request, 6)) {
            /* misaligned: resume from the next magic byte in what we have */
            arg_high = 0;
            for (unsigned i = 1; i < sizeof(request); i++) {
                if (request[i] != CTL_REQUEST_MAGIC)
                    continue;
                received = sizeof(request) - i;
                memmove(request, request + i, received);
                break;
            }
            continue;
        }
        uint8_t op = request[1];
        uint16_t arg = (uint16_t)load_le(request + 2, 2);
        uint16_t sequence = (uint16_t)load_le(request + 4, 2);
        uint32_t value = 0;
        uint8_t status = execute(op, (uint32_t)arg_high << 16 | arg, &value);
        arg_high = op == ESP_ARG_HIGH ? arg : 0;
        reply(op, status, sequence, value);
        if (session_wanted) {
            uint32_t summary = session_wanted();
            session_wanted = 0;
            reply(TX_OP_END, CTL_OK, sequence, summary);
            received = 0;
        }
    }
}
