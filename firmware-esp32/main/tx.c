/* SPDX-License-Identifier: 0BSD
 * ESP32 transmitter and receiver: the protocols of the ESP32-S3's (firmware/protocol/control.h, transmit.h and narrowband.h) on UART0.
 * The receiver is in rx.h. */
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include "esp_attr.h"
#include "esp_cpu.h"
#include "esp_mac.h"
#include "esp_phy_cert_test.h"
#include "esp_phy_init.h"
#include "esp_private/periph_ctrl.h"
#include "esp_rom_gpio.h"
#include "esp_rom_sys.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal/uart_ll.h"
#include "soc/gpio_sig_map.h"
#include "soc/io_mux_reg.h"
#include "soc/uart_struct.h"
#include "control.h"
#include "radio_esp32.h"
#include "transmit.h"

#define CPU_HZ 240000000u
#define ESP32_REVISION 2u /* of this firmware (CTL_INFO argument 4) */
#define BAUD 2000000u
#define RX_BAUD 1500000u /* while receiving: at 2 Mbaud a CH340 loses bytes on the way to the host */
#define CTL_BUILD_FLAGS (CTL_BUILD_TX | CTL_BUILD_NARROWBAND | CTL_BUILD_ESP32)
#define RING_RECORDS 16384u /* 64 KiB; the host keeps at most about 8000 in it */
#define WATCHDOG_CYCLES (CPU_HZ / 2u)
#define CARRIER_LEAD_US 20000u
#define STATUS_PERIOD_US 5000u
#define PARK_HZ 2412000000u /* after a session the LO leaves the frequency it sent on: it leaks a little */

static uint32_t ring[RING_RECORDS];
static struct {
    uint32_t lo_hz, rate_hz, limit_s;
    int32_t drift_hz;
    uint32_t word;
} tx = {.rate_hz = 40000, .limit_s = 600};

static inline uint32_t cycles(void) { return esp_cpu_get_cycle_count(); }

/* ---- UART0, polled ----------------------------------------------------------- */

/* Without a console the startup code leaves UART0 switched off: set it up from scratch, on its own pins (GPIO1 and GPIO3). */
static void serial_init(void)
{
    periph_module_enable(PERIPH_UART0_MODULE);
    PIN_FUNC_SELECT(PERIPHS_IO_MUX_U0TXD_U, FUNC_U0TXD_U0TXD);
    PIN_INPUT_ENABLE(PERIPHS_IO_MUX_U0RXD_U);
    PIN_FUNC_SELECT(PERIPHS_IO_MUX_U0RXD_U, FUNC_U0RXD_U0RXD);
    esp_rom_gpio_connect_in_signal(3, U0RXD_IN_IDX, false); /* the startup code leaves the input tied high */
    uart_ll_set_sclk(&UART0, UART_SCLK_APB);
    uart_ll_set_mode(&UART0, UART_MODE_UART);
    uart_ll_set_data_bit_num(&UART0, UART_DATA_8_BITS);
    uart_ll_set_parity(&UART0, UART_PARITY_DISABLE);
    uart_ll_set_stop_bits(&UART0, UART_STOP_BITS_1);
    uart_ll_set_baudrate(&UART0, BAUD, 80000000u);
    uart_ll_rxfifo_rst(&UART0);
    uart_ll_txfifo_rst(&UART0);
}

static inline int serial_read(void)
{
    if (!uart_ll_get_rxfifo_len(&UART0))
        return -1;
    uint8_t c;
    uart_ll_read_rxfifo(&UART0, &c, 1);
    return c;
}

/* Writes if the whole block fits into the FIFO, else drops: never waits. */
static inline void serial_try_write(const void *data, unsigned size)
{
    if (uart_ll_get_txfifo_len(&UART0) >= size)
        uart_ll_write_txfifo(&UART0, data, size);
}

/* ---- control protocol -------------------------------------------------------- */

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

static uint32_t last_resyncs; /* bytes skipped to find the records again, in the last session */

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
    for (uint32_t t = cycles(); uart_ll_get_txfifo_len(&UART0) < sizeof(f) && cycles() - t < CPU_HZ / 10u;)
        ;
    serial_try_write(f, sizeof(f));
}

/* ---- session ------------------------------------------------------------------- */

/* What has arrived of the record that is being received. */
struct intake {
    uint32_t stage, last_rx, resyncs;
    unsigned staged;
};

/* A record's top byte is 0, or TX_FLAG_END: anything else there means that a byte of the stream was lost, and the next one is tried
 * as the start of a record. */
static inline void tx_pull(struct intake *in, uint32_t *head, uint32_t tail, unsigned budget)
{
    int c;
    for (; budget && (c = serial_read()) >= 0; budget--) {
        in->stage |= (uint32_t)c << (8 * in->staged);
        in->last_rx = cycles();
        if (++in->staged < TX_RECORD_BYTES)
            continue;
        if (in->stage >> 24 > TX_FLAG_END) {
            in->resyncs++;
            in->stage >>= 8;
            in->staged = TX_RECORD_BYTES - 1;
            continue;
        }
        uint32_t next = *head + 1 == RING_RECORDS ? 0 : *head + 1;
        if (next != tail) { /* else the host did not respect the fill level: drop */
            ring[*head] = in->stage;
            *head = next;
        }
        in->stage = 0;
        in->staged = 0;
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
static __attribute__((optimize("O3"))) uint32_t IRAM_ATTR tx_run(void)
{
    uint32_t head = 0, tail = 0, underruns = 0, late = 0;
    struct intake in = {.last_rx = cycles()};
    unsigned reason = TX_END_REQUESTED, seq = 0;
    bool ended = false, carrier = false, end_flag_seen = false;
    const uint32_t period = CPU_HZ / tx.rate_hz;
    const uint32_t base = tx.word & 0xFF;
    uint32_t status_due = cycles();

    portDISABLE_INTERRUPTS();
    /* wait for the prefill (or a short clip that already carries the end record), reporting the fill level meanwhile */
    uint32_t started = cycles();
    for (;;) {
        tx_pull(&in, &head, tail, 64);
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
        ram_start_tx_tone(1, 0, TX_GAIN_WEAKEST, 0, 0, 0);
        carrier = true;
        int32_t c = (int32_t)(-((int64_t)tx.drift_hz << 24) * 65536 / 30000000), cacc = 0; /* drift correction in word steps, Q24 */
        uint32_t lead_end = cycles() + CARRIER_LEAD_US * (CPU_HZ / 1000000u);
        while ((int32_t)(cycles() - lead_end) < 0)
            tx_pull(&in, &head, tail, 8);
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
            tx_pull(&in, &head, tail, 8); /* more than the line delivers in one period */
            if (tail != head) {
                record = ring[tail];
                tail = tail + 1 == RING_RECORDS ? 0 : tail + 1;
                if ((record >> 24) & TX_FLAG_END)
                    end_flag_seen = true;
            } else {
                underruns++;
                if (cycles() - in.last_rx > WATCHDOG_CYCLES) {
                    reason = TX_END_WATCHDOG;
                    break;
                }
            }
            unsigned g = (record >> 16) & 0xFF;
#ifndef ESP32_PROBE /* the research build takes every code */
            g = g < TX_GAIN_STRONGEST ? TX_GAIN_STRONGEST : g > TX_GAIN_WEAKEST ? TX_GAIN_WEAKEST : g;
#endif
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
            sdm_write_low((uint8_t)((int32_t)base + dw));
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
        sdm_write_low((uint8_t)base);
        esp_rom_delay_us(20);
        ram_start_tx_tone(0, 0, 0, 0, 0, 0);
    }
    portENABLE_INTERRUPTS();
    ram_txcal_work_mode();
    if (!tune_pll(pll_word(PARK_HZ)))
        reason = TX_END_FAILED;
    last_resyncs = in.resyncs;
    return (uint32_t)reason << 24 | sat8(underruns) << 16 | (late > 0xFFFF ? 0xFFFF : late);
}

static uint8_t tx_begin(uint32_t *value)
{
    if (tx.lo_hz < TX_MIN_HZ || tx.lo_hz > TX_MAX_HZ)
        return CTL_BAD_ARGUMENT;
    uint32_t word = pll_word(tx.lo_hz);
    *value = word;
    unsigned low = word & 0xFF;
    if (low < TX_LOW_MARGIN || low > 255 - TX_LOW_MARGIN)
        return CTL_BAD_ARGUMENT;
    if (!tune_pll(word))
        return CTL_FAILED;
    txcal_debuge_mode(0); /* the PHY's own transmit test mode; it may move the PLL, so tune again */
    if (!tune_pll(word))
        return CTL_FAILED;
    tx.word = word;
    return CTL_OK;
}

#include "rx.h"

static uint32_t baud_wanted; /* a new rate, set once the reply has left */

#ifdef ESP32_PROBE
#include "probe.h"
#endif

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
                 : arg == 3 ? CTL_BUILD_FLAGS : ESP32_REVISION;
        return CTL_OK;
    case CTL_SET_BAUD:
        if (arg != BAUD / 100u && arg != RX_BAUD / 100u)
            return CTL_BAD_ARGUMENT;
        baud_wanted = arg * 100u;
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
    case TX_OP_BEGIN: {
        uint8_t status = tx_begin(value);
        session_wanted = status == CTL_OK ? tx_run : 0;
        return status;
    }
    default: {
        uint8_t status = rx_execute(op, arg, value);
#ifdef ESP32_PROBE
        if (status == CTL_UNKNOWN_OP)
            status = probe_execute(op, arg, value);
#endif
        return status;
    }
    }
}

void app_main(void)
{
    serial_init();

    /* The radio without Wi-Fi: the modem's power domain, then the PHY's clocks and its full calibration. */
    esp_wifi_power_domain_on();
    wifi_module_enable();
    esp_phy_enable(PHY_MODEM_WIFI);
    phy_wifi_enable_set(1);

    uint8_t request[CTL_REQUEST_BYTES];
    unsigned received = 0;
    uint16_t arg_high = 0; /* from ESP_ARG_HIGH, for the next request only */
    uint32_t last_byte = cycles();
    for (;;) {
        if (received && cycles() - last_byte > CPU_HZ / 4u) {
            received = 0; /* abandon a request whose sender went away */
            arg_high = 0;
        }
        int byte = serial_read();
        if (byte < 0)
            continue;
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
        if (op == ESP_RUN) { /* answered when the run is over */
            value = rx_run((uint32_t)arg_high << 16 | arg);
            arg_high = 0;
            reply(op, value ? CTL_RUN_FAILED : CTL_OK, sequence, value);
            continue;
        }
        uint8_t status = execute(op, (uint32_t)arg_high << 16 | arg, &value);
        arg_high = op == ESP_ARG_HIGH ? arg : 0;
        reply(op, status, sequence, value);
        if (baud_wanted) {
            esp_rom_delay_us(2000); /* the reply leaves at the old rate */
            uart_ll_set_baudrate(&UART0, baud_wanted, 80000000u);
            baud_wanted = 0;
        }
        if (session_wanted) {
            uint32_t summary = session_wanted();
            session_wanted = 0;
            reply(TX_OP_END, CTL_OK, sequence, summary);
            received = 0;
        }
    }
}
