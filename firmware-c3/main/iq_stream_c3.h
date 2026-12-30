/* SPDX-License-Identifier: GPL-3.0-or-later */
#pragma once
#include <stdbool.h>
#include <stdint.h>

/* The two SRAM banks the playback engine can be given. */
#define C3_BANK_A 0x3FCA0000 /* also the record ring of the polar sessions: 64 KiB */
#define C3_BANK_B 0x3FCC0000

#define TX_IQ_GAIN 70 /* gain code of the transmitter in an I/Q session; the level is set by the samples */

extern uint32_t iq_c3_gain; /* TX_IQ_GAIN, changed by the research build only */
extern uint32_t iq_c3_fill_cycles;
bool iq_c3_prefill(void);            /* waits for the first samples */
uint32_t iq_c3_play(uint32_t limit_s); /* runs the session; returns the summary word */
