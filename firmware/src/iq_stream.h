/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Transmit with amplitude (protocol/transmit.h, TX_OP_IQ_BEGIN): see iq_stream.c. TX=1 builds only. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

/* Takes records from the host until the ring holds enough to start (reporting the fill level meanwhile). False: nothing came. */
bool iq_stream_prefill(void);

/* Plays the stream until the end record, a silent host (500 ms) or `limit_s`; returns the summary (reason << 24 | underruns << 16 |
 * late banks). The caller keys the transmitter before and switches it off afterwards. */
uint32_t iq_stream_play(uint32_t limit_s);
