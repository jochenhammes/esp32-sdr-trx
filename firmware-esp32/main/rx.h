/* SPDX-License-Identifier: 0BSD
 * ESP32 receiver: the radio writes 16 Msps into a ring, the CPU decimates by 256 and sends 62.5 ksps, int8 I/Q, over UART0 in the
 * packets of the ESP32-S3 receiver (firmware/protocol/narrowband.h). Part of tx.c.
 *
 * The capture engine can own one of two 32 KiB halves of the dump memory (DPORT) and counts through 8192 words over and over. At each
 * wrap the CPU hands it the other half and works on the one just filled: nothing is lost between them. */
#pragma once
#include "esp_cpu.h"
#include "heap_memory_layout.h"
#include "narrowband.h"

#define DUMP_BASE 0x3FFE8000u
#define BANK_WORDS 8192u /* 512 us at 16 Msps */
SOC_RESERVE_MEMORY_REGION(DUMP_BASE, DUMP_BASE + 2u * 4u * BANK_WORDS, espdr_rf_dump);

#define DUMP_CTRL_REG REG(0x60033D90u)
#define DUMP_INDEX_REG REG(0x60033D94u)
#define DUMP_LANES_REG REG(0x60033DC4u)
#define DUMP_OWNER_REG REG(0x3FF000A8u) /* bits 6:5: which half of the memory is the radio's (2: lower, 1: upper) */
#define ADC_FORCE_REG REG(0x3FF460A0u)  /* bits 9:8: ADC on, whatever the PHY's gating says */

#define RX_LO_MIN_HZ 2100000000u
#define RX_LO_MAX_HZ 2800000000u
#define RX_GAIN_MAX 72u   /* the end of the PHY's gain table */
#define RX_R2 16          /* output rate = 16 MHz / 16 / R2 (narrowband.h) */
#define BLOCK_WORDS 64u   /* CIC decimation: 250 ksps */
#define BLOCKS (BANK_WORDS / BLOCK_WORDS)
#define FIR_TAPS 48u
#define OUT_PER_BANK (BLOCKS / 4u)
#define OUT_PER_PACKET (4u * OUT_PER_BANK)
#define PACKET_BYTES (NB_HEADER_BYTES + 2u * OUT_PER_PACKET)
#define TXQ_BYTES 2048u
#define TXFIFO_SPARE 32u /* never filled: filled to the last place, the FIFO loses a byte now and then */

extern void rom_rx_gain_force(int enable, int code);

/* low-pass before the last decimation by 4: flat to 22 kHz, -51 dB from 40.5 kHz (at 250 ksps), sum 32768 */
static const int16_t rx_fir[FIR_TAPS] = {-3,   -16,   -26,   -16,  23,   78,   105,  57,   -74,   -227,  -285,  -147,
                                         181,  537,   657,   333,  -408, -1215, -1520, -807, 1077, 3745,  6359,  7976,
                                         7976, 6359,  3745,  1077, -807, -1520, -1215, -408, 333,  657,   537,   181,
                                         -147, -285,  -227,  -74,  57,   105,   78,   23,   -16,  -26,   -16,   -3};

static struct {
    uint32_t lo_hz, gain, shift;
    uint32_t dropped, late, busy_max, queue_peak;
} rx = {.lo_hz = 2400000000u, .gain = 65, .shift = 4};

static struct {
    int32_t cic[4];                       /* two integrators and two comb delays for I ... */
    int32_t cicq[4];                      /* ... and for Q */
    int16_t line[2][FIR_TAPS + BLOCKS];   /* FIR input, I and Q: the end of the last bank, then this one */
    uint8_t packet[PACKET_BYTES];
    uint8_t queue[TXQ_BYTES];
    uint32_t head, tail;
} rxs;

static uint32_t rx_lo_actual(uint32_t word) { return (uint32_t)(960000000ull + (((uint64_t)word * 30000000u + 32768u) >> 16)); }

static uint8_t rx_tune(uint32_t *value)
{
    const uint32_t word = pll_word(rx.lo_hz);
    if (!tune_pll(word))
        return CTL_FAILED;
    *value = rx_lo_actual(word);
    return CTL_OK;
}

static inline void rx_pump(void)
{
    uint32_t n = (rxs.head - rxs.tail) % TXQ_BYTES, room = uart_ll_get_txfifo_len(&UART0);
    room = room > TXFIFO_SPARE ? room - TXFIFO_SPARE : 0;
    if (n > TXQ_BYTES - rxs.tail)
        n = TXQ_BYTES - rxs.tail;
    if (n > room)
        n = room;
    if (n) {
        uart_ll_write_txfifo(&UART0, rxs.queue + rxs.tail, n);
        rxs.tail = (rxs.tail + n) % TXQ_BYTES;
    }
}

static void IRAM_ATTR rx_queue(const uint8_t *data, uint32_t size)
{
    const uint32_t used = (rxs.head - rxs.tail) % TXQ_BYTES;
    if (size >= TXQ_BYTES - used) {
        rx.dropped++;
        return;
    }
    for (uint32_t i = 0; i < size; i++)
        rxs.queue[(rxs.head + i) % TXQ_BYTES] = data[i];
    rxs.head = (rxs.head + size) % TXQ_BYTES;
    rx.queue_peak = used + size > rx.queue_peak ? used + size : rx.queue_peak;
}

/* Second-order CIC over a bank, decimating by 64. Samples: I in bits 9:0, Q in bits 19:10, both signed. The integrators wrap. */
static __attribute__((noinline, optimize("O3"))) void IRAM_ATTR rx_cic(const uint32_t *p, int16_t *i_out, int16_t *q_out)
{
    uint32_t i1 = rxs.cic[0], i2 = rxs.cic[1], id1 = rxs.cic[2], id2 = rxs.cic[3];
    uint32_t q1 = rxs.cicq[0], q2 = rxs.cicq[1], qd1 = rxs.cicq[2], qd2 = rxs.cicq[3];
    for (unsigned b = 0; b < BLOCKS; b++) {
        for (unsigned k = 0; k < BLOCK_WORDS; k += 4u) {
#define RX_STEP(n)                                     \
    {                                                  \
        const int32_t w = (int32_t)p[n];               \
        i1 += (w << 22) >> 22, i2 += i1;               \
        q1 += (w << 12) >> 22, q2 += q1;               \
    }
            RX_STEP(0) RX_STEP(1) RX_STEP(2) RX_STEP(3)
            p += 4;
        }
        const uint32_t ic = i2 - id1, qc = q2 - qd1;
        id1 = i2, qd1 = q2;
        /* gain 64^2: keep four bits below the ADC's step */
        i_out[b] = (int16_t)((int32_t)(ic - id2) >> 8);
        q_out[b] = (int16_t)((int32_t)(qc - qd2) >> 8);
        id2 = ic, qd2 = qc;
        if ((b & 15u) == 15u)
            rx_pump();
    }
    rxs.cic[0] = i1, rxs.cic[1] = i2, rxs.cic[2] = id1, rxs.cic[3] = id2;
    rxs.cicq[0] = q1, rxs.cicq[1] = q2, rxs.cicq[2] = qd1, rxs.cicq[3] = qd2;
}

/* The FIR, decimating by 4, over the bank in `line`; then the history for the next one. */
static __attribute__((noinline, optimize("O3"))) void IRAM_ATTR rx_filter(int16_t *line, int32_t *out)
{
    for (unsigned n = 0; n < OUT_PER_BANK; n++) {
        const int16_t *x = line + 4u * n + 3u;
        int32_t acc = 1 << 14;
        for (unsigned k = 0; k < FIR_TAPS; k++)
            acc += rx_fir[k] * x[k];
        out[n] = acc >> 15;
    }
    for (unsigned k = 0; k < FIR_TAPS; k++)
        line[k] = line[BLOCKS + k];
}

static inline uint8_t rx_sample(int32_t v, uint32_t shift)
{
    v = shift ? (v + (1 << (shift - 1))) >> shift : v;
    return (uint8_t)(v > 127 ? 127 : v < -128 ? -128 : v);
}

static void rx_header(uint32_t seq, uint32_t first)
{
    uint16_t h[10] = {NB_MAGIC0 | NB_MAGIC1 << 8, NB_FORMAT_CS8 | RX_R2 << 8, OUT_PER_PACKET,
                      (uint16_t)(rx.dropped > 0xFFFF ? 0xFFFF : rx.dropped), (uint16_t)seq, (uint16_t)(seq >> 16), (uint16_t)first,
                      (uint16_t)(first >> 16), (uint16_t)rx.shift, 0};
    uint16_t sum = 0;
    for (unsigned k = 0; k < 9; k++)
        sum = (uint16_t)(sum + h[k]);
    h[9] = (uint16_t)(0xFFFF - sum);
    memcpy(rxs.packet, h, sizeof(h));
}

/* Runs until a byte arrives from the host (ESP_STOP, or anything else) or `seconds` are over. Returns 0 or an ESP_FAIL_* code. */
static uint32_t IRAM_ATTR rx_run(uint32_t seconds)
{
    uint32_t value;
    if (rx_tune(&value) != CTL_OK)
        return ESP_FAIL_RADIO;
    memset(&rxs, 0, sizeof(rxs));
    rx.dropped = rx.late = rx.busy_max = rx.queue_peak = 0;

    const uint32_t owner = DUMP_OWNER_REG, lanes = DUMP_LANES_REG, adc = ADC_FORCE_REG, base = owner & ~(3u << 5);
    static const uint32_t half_bits[2] = {2u << 5, 1u << 5};
    static int32_t out_i[OUT_PER_BANK], out_q[OUT_PER_BANK];
    rom_rx_gain_force(1, (int)rx.gain);
    ADC_FORCE_REG = adc | 3u << 8;
    DUMP_CTRL_REG = 0;
    DUMP_OWNER_REG = base | half_bits[0];
    DUMP_LANES_REG = 0x03020100u;
    const uint32_t ctrl = BANK_WORDS | 1u << 17 | 1u << 16; /* a ring of one half, 16 Msps */

    uint32_t in = 0, previous = 0, lap = 0, banks = 0, seq = 0, fail = 0, filled = 0;
    int32_t dc_i = 0, dc_q = 0; /* the converter's offset, in the output's units times 256 */
    const uint64_t limit = (uint64_t)seconds * 16000000u / BANK_WORDS;

    portDISABLE_INTERRUPTS();
    DUMP_CTRL_REG = ctrl | 1u << 18;
    DUMP_CTRL_REG = ctrl;
    DUMP_CTRL_REG = ctrl | 1u << 31;
    uint32_t seen = esp_cpu_get_cycle_count();
    for (;;) {
        const uint32_t at = DUMP_INDEX_REG & (BANK_WORDS - 1u);
        lap += at < previous;
        previous = at;
        if ((lap & 1u) == in) {
            rx_pump();
            if (esp_cpu_get_cycle_count() - seen > CPU_HZ / 10u) {
                fail = ESP_FAIL_END; /* the capture does not run */
                break;
            }
            continue;
        }
        const uint32_t now = lap & 1u;
        DUMP_OWNER_REG = base | half_bits[now]; /* the radio gets the half it has just entered */
        seen = esp_cpu_get_cycle_count();
        const uint32_t *bank = (const uint32_t *)DUMP_BASE + in * BANK_WORDS;

        rx_cic(bank, rxs.line[0] + FIR_TAPS, rxs.line[1] + FIR_TAPS);
        rx_filter(rxs.line[0], out_i);
        rx_pump();
        rx_filter(rxs.line[1], out_q);
        rx_pump();
        banks++;

        if (banks > 2) { /* the first ones hold the filters' start */
            int32_t sum_i = 0, sum_q = 0;
            for (unsigned n = 0; n < OUT_PER_BANK; n++)
                sum_i += out_i[n], sum_q += out_q[n];
            const int32_t mean_i = sum_i * (int32_t)(256u / OUT_PER_BANK), mean_q = sum_q * (int32_t)(256u / OUT_PER_BANK);
            if (banks == 3)
                dc_i = mean_i, dc_q = mean_q;
            dc_i += (mean_i - dc_i) >> 4; /* a high-pass at some 20 Hz */
            dc_q += (mean_q - dc_q) >> 4;
            uint8_t *d = rxs.packet + NB_HEADER_BYTES + 2u * filled;
            for (unsigned n = 0; n < OUT_PER_BANK; n++) {
                *d++ = rx_sample(out_i[n] - (dc_i >> 8), rx.shift);
                *d++ = rx_sample(out_q[n] - (dc_q >> 8), rx.shift);
            }
            filled += OUT_PER_BANK;
        }
        in = now;
        rx_pump();
        if (filled == OUT_PER_PACKET) {
            rx_header(seq, seq * OUT_PER_PACKET);
            rx_queue(rxs.packet, PACKET_BYTES); /* a full queue drops it: the gap shows in the sample index */
            seq++;
            filled = 0;
            if (uart_ll_get_rxfifo_len(&UART0) || (limit && banks >= limit))
                break;
        }
        const uint32_t busy = esp_cpu_get_cycle_count() - seen;
        rx.busy_max = busy > rx.busy_max ? busy : rx.busy_max;
        /* wrapped again while we worked: the engine has written over the start of the half it had */
        rx.late += busy > CPU_HZ / 16000000u * BANK_WORDS;
    }
    DUMP_CTRL_REG = 0;
    portENABLE_INTERRUPTS();
    esp_rom_delay_us(10);
    DUMP_OWNER_REG = owner;
    DUMP_LANES_REG = lanes;
    ADC_FORCE_REG = adc;
    rom_rx_gain_force(0, (int)rx.gain);
    for (uint32_t t = esp_cpu_get_cycle_count(); rxs.head != rxs.tail && esp_cpu_get_cycle_count() - t < CPU_HZ / 10u;)
        rx_pump();
    return fail;
}

/* The receiver's operations; CTL_UNKNOWN_OP for any other. */
static uint8_t rx_execute(uint8_t op, uint32_t arg, uint32_t *value)
{
    switch (op) {
    case ESP_SET_LO: {
        if (arg < RX_LO_MIN_HZ || arg > RX_LO_MAX_HZ)
            return CTL_BAD_ARGUMENT;
        const uint32_t before = rx.lo_hz;
        rx.lo_hz = arg;
        const uint8_t status = rx_tune(value);
        if (status != CTL_OK)
            rx.lo_hz = before;
        return status;
    }
    case ESP_SET_RATE:
        *value = ESP_RATE_16M;
        return arg == ESP_RATE_16M ? CTL_OK : CTL_BAD_ARGUMENT;
    case ESP_SET_WIDTH:
        *value = 20;
        return arg == 20 ? CTL_OK : CTL_BAD_ARGUMENT;
    case ESP_SET_GAIN:
        if (arg > 127)
            return CTL_BAD_ARGUMENT;
        rx.gain = arg > RX_GAIN_MAX ? RX_GAIN_MAX : arg;
        *value = rx.gain;
        return CTL_OK;
    case NB_SET_DECIM:
        *value = RX_R2;
        return arg == RX_R2 ? CTL_OK : CTL_BAD_ARGUMENT;
    case NB_SET_FORMAT:
        *value = NB_FORMAT_CS8;
        return arg == NB_FORMAT_CS8 ? CTL_OK : CTL_BAD_ARGUMENT;
    case NB_SET_OUTSHIFT:
        if (arg > 12)
            return CTL_BAD_ARGUMENT;
        rx.shift = *value = arg;
        return CTL_OK;
    case CTL_STATUS:
        *value = arg == ESP_STAT_SERVICE_MAX0 || arg == ESP_STAT_SERVICE_MAX1 ? rx.busy_max
                 : arg == NB_STAT_DROPPED                                     ? rx.dropped
                 : arg == NB_STAT_FIFO_PEAK                                   ? rx.queue_peak
                 : arg == NB_STAT_SLIPS                                       ? rx.late
                                                                              : 0;
        return arg < NB_STAT_COUNT ? CTL_OK : CTL_BAD_ARGUMENT;
    default:
        return CTL_UNKNOWN_OP;
    }
}
