/*
 * RESEARCH ONLY (IQTEST=1 builds, never part of a release): control ops to test the DAC playback engine at 0x60033D64
 * (docs/research/PLAN-IQ-TX.md, Phase A). All ops are ordinary requests/responses; the host script is scripts/iqtest.py.
 *
 * Sequence: TX_OP_LO, IQ_OP_BEGIN (receiver released, PLL tuned, PHY transmit test mode), IQ_OP_KEY (carrier chain on, bank granted),
 * IQ_OP_ROT_* + IQ_OP_FILL (samples into bank 2), IQ_OP_PLAY (re-trigger the engine for IQ_OP_MS milliseconds), ..., IQ_OP_END.
 * If no IQ op arrives for IQ_IDLE_MS the chip ends the session by itself.
 */
#pragma once

#define IQ_OP_BEGIN 50 /* prepare like TX_OP_BEGIN (needs TX_OP_LO); arg bit 0: leave out txcal_debuge_mode(); the response value is the PLL word */
#define IQ_OP_KEY 51   /* arg: bits 7:0 gain code for start_tx_tone_step, bits 15:8 value for 0x600C101C (bank grant) written after keying; value: its readback */
#define IQ_OP_GAIN 52  /* arg: gain code (bits 17:10 of 0x60006040) */
#define IQ_OP_ROT_COS 53 /* arg: cos of the phase step per sample, signed Q30 */
#define IQ_OP_ROT_SIN 54 /* arg: sin of the phase step per sample, signed Q30 */
#define IQ_OP_FILL 55  /* arg: bits 9:0 amplitude (0..511), bits 19:16 mode (IQ_MODE_*): fills the whole of bank 2 (16384 words) */
#define IQ_OP_MS 56    /* arg: duration of the next IQ_OP_PLAY in ms (1 .. 3000) */
#define IQ_OP_PLAY 57  /* arg: bits written to 0x60033D64 (count-1 in 13:0, rate bit 15, hold bit 19, ...; bit 31 and 18 are handled here);
                          value: bits 15:0 triggers completed, bits 31:16 polls that timed out */
#define IQ_OP_END 58   /* stop, un-key, set the receiver up again */
#define IQ_OP_ADDR 59  /* arg: address for IQ_OP_POKE / IQ_OP_PEEK (0x60000000..0x600FFFFF, 32-bit aligned) */
#define IQ_OP_POKE 60  /* arg: 32-bit value written to the address */
#define IQ_OP_PEEK 61  /* value: the 32-bit word at the address (addresses also in capture banks 0..2, 0x3FCB0000..0x3FCDFFFC) */
#define IQ_OP_KEY_RAW 65 /* like KEY2 but with the receiver left configured (no BEGIN, no PBUS release, no PLL change); IQ_OP_END restores it. arg as KEY2 */
#define IQ_OP_PWR 66     /* arg bit 0: trigger the engine (with the bits of the last IQ_OP_PLAY) around each reading. value: sum of 64 readings of the PHY's txtone_linear_pwr() (signed 16 bit each) */
#define IQ_OP_ANA_RD 67  /* arg: host << 24 | block << 8 | register (analog I2C block, e.g. 0x67; host 0 means 1); value: its content */
#define IQ_OP_ANA_WR 68  /* arg: host << 24 | value << 16 | block << 8 | register */
#define IQ_OP_PRE_G 69   /* arg: signed Q16 gain error of Q for IQ_OP_FILL: Q' = (1 + g) * Q + p * I */
#define IQ_OP_PRE_P 70   /* arg: signed Q16 I-to-Q leakage p (see IQ_OP_PRE_G) */
#define IQ_OP_ROT2_COS 71 /* second rotator for IQ_MODE_TWO, as IQ_OP_ROT_COS */
#define IQ_OP_ROT2_SIN 72
#define IQ_OP_STREAM_G 73   /* arg: pause between two buffers in 40 MHz samples, unsigned Q8 (added to the NCO phase at every buffer boundary) */
#define IQ_OP_STREAM_INC 74 /* arg: NCO phase increment per 40 MHz sample, 2^32 = 40 MHz (signed) */
#define IQ_OP_STREAM_INC2 75 /* arg: second increment; if not 0 odd buffers use it (a test that the content changes between buffers) */
#define IQ_OP_STREAM 76     /* arg: amplitude 1..255. E1: the engine plays at 40 Msps for IQ_OP_MS ms while the CPU writes the next buffer behind the reader. value: bits 15:0 buffers played, 31:16 late words (saturating) */
#define IQ_OP_BENCH 77     /* arg 0: cycles to write 16384 words from the lookup table (engine idle); 1: the same while the engine plays at 40 Msps; 2: the same at 80 Msps; 3: only the engine duration at 40 Msps (cycles) */
#define IQ_OP_STREAM_CHECK 78 /* after IQ_OP_STREAM with an exact increment: compares bank 2 with the ideal tone continuing from word 0; value: bits 15:0 mismatching words, 31:16 index of the first one (0xFFFF none) */
#define IQ_OP_WCHECK 79   /* arg 0: write 16384 words with the block writer (IQ_OP_STREAM_INC, amplitude 150) with the engine idle and check them; 1: the same with the engine playing at 40 Msps meanwhile; value as IQ_OP_STREAM_CHECK */
#define IQ_OP_GDMA 80      /* E2: copy bank 1 (tone from IQ_OP_STREAM_INC, amplitude 150) to bank 2 with the GDMA memory-to-memory channel; arg bit 0: engine playing at 40 Msps meanwhile, bit 1: burst mode. value: bits 15:0 words of bank 2 that differ from bank 1, 31:16 index of the first */
#define IQ_OP_GDMA_TIME 81 /* CPU cycles the last IQ_OP_GDMA copy took */
#define IQ_OP_TEMP 82      /* arg: range index 0..4 of the chip's temperature sensor (2 is the SDK default). value: index << 24 | sum of 16 raw readings; degrees C = 0.4386 * raw - 27.88 * offset[index] - 20.52, offset = -2, -1, 0, 1, 2 */
#define IQ_OP_LDPOS 83     /* LoRa plan, L1: arg: index (0..16383) of the next word written by IQ_OP_LD */
#define IQ_OP_LDI 84       /* arg: I of the next word (10 bits, two's complement) */
#define IQ_OP_LDQ 86       /* arg: Q (10 bits): writes the word I | Q << 10 to bank 2 at the load index, which then advances (engine idle only). Two ops per word keep every argument below 16 bits, so they can be sent in bulk */
#define IQ_OP_GAP 85       /* arg: pause in microseconds between two triggers of IQ_OP_PLAY (0 = the 337 ns re-trigger pause only) */
#define IQ_OP_LDTGT 87     /* LoRa plan, L2: arg 0: IQ_OP_LDPOS / LDI / LDQ write bank 2 (default); 1: they write the ring in bank 1 (0x3FCC0000, 16384 words) */
#define IQ_OP_SYM 88       /* arg (< 0xFFFF): append a symbol code to the frame list (up to 1500): bits 11:0 up-chirp id; bit 15 down-chirp; bit 14 a quarter of a symbol period of silence (where the SFD has its quarter down-chirp) */
#define IQ_OP_SYMCLR 89    /* empty the frame list */
#define IQ_OP_LORA 90      /* play the frame list IQ_OP_LPAR reps times: per symbol the chip copies a window of the ring into bank 2, waits for the symbol clock and triggers the engine for lp words.
                              Ring layout: the base up-chirp twice (2 * w words), then the down-chirp (w words). window of an up-chirp with id k: ring[(k * os_q8) >> 8 ...] (w words).
                              value: bits 15:0 cycles of the last window copy, bits 31:16 triggers that came late */
#define IQ_OP_LPAR 91      /* arg: index << 24 | value. 0: w (window words), 1: os_q8 (words per chip * 256), 2: lp (words played per symbol), 3: tc (symbol period in CPU cycles at 240 MHz),
                              4: reps, 5: engine bits (bit 15 = 80 Msps; count is set here), 6: ov (CPU cycles of fixed cost per symbol, default 400; unused) */
/* gap-free playback over the three banks (src/iq_ring.c) */
#define IQ_OP_BANK 92    /* arg: bank 0..2 that IQ_OP_FILL writes (default 2) */
#define IQ_OP_RSET 93    /* arg: index << 24 | value, index IQ_RSET_* */
#define IQ_OP_RINC 94    /* arg: NCO phase increment per 40 MHz sample, 2^32 = 40 MHz (two's complement) */
#define IQ_OP_RING 95    /* play banks 0, 1, 2, 0, ... at 40 Msps for IQ_RSET_MS; value: banks played */
#define IQ_OP_RSTAT 96   /* arg 0: banks played, 1: armed late, 2: previous bank not done at arming, 3: smallest slack in cycles, 4: longest refill in cycles */
#define IQ_OP_CHECK 97   /* arg: bits 1:0 playing bank, 5:4 written bank, 31:8 seed; value: wrong words after the CPU wrote while the engine played */
#define IQ_OP_CWBITS 98  /* arg: the next 32 keying units of the identification, bit 0 first */

#define IQ_OP_STREAMTX 99 /* needs KEY: stream I/Q from the host through the three banks. After the response the host sends records (I in bits 15:0, Q in 31:16, both
                             int16 in DAC units * 64, IQ_HOST_RATE per second) and reads the status frames of the transmitter (protocol/transmit.h); the record
                             IQ_END_RECORD ends it (hosts keep bit 16 of data records clear), then the summary comes as the response to TX_OP_END. */
#define IQ_HOST_RATE 100000u
#define IQ_END_RECORD 0x017F0000u
#define IQ_RING_BASE 0x3FCE0000u /* capture bank 3, below the ROM's data at 0x3FCED710; the engine is never given this bank */
#define IQ_RING_RECORDS 8192u
#define IQ_PREFILL 4096u
#define IQ_HOLD 8u               /* the chip computes a new I/Q value every IQ_HOLD words (5 MHz) */

#define IQ_RSET_SEAM 0     /* CPU cycles from the end of one bank to the start of the next (default 84) */
#define IQ_RSET_GAP_Q8 1   /* the same hole as the tone generator counts it, in samples, Q8 (default 14 << 8) */
#define IQ_RSET_AMP 2      /* tone amplitude 0..500 of 511 */
#define IQ_RSET_REFILL 3   /* 1: the CPU rewrites every finished bank, 0: the three banks are replayed as they are */
#define IQ_RSET_WORDS 4    /* words per bank, a multiple of 8 */
#define IQ_RSET_MS 5       /* duration, 1 .. 65000 */
#define IQ_RSET_CW_UNIT 6  /* banks per keying unit */
#define IQ_RSET_CW_CLEAR 7 /* forget the keying pattern */

#define IQ_OP_PBUS_RD 63 /* arg: block << 4 | index; value: the analog bus register (9 bits) */
#define IQ_OP_PBUS_WR 64 /* arg: value << 8 | block << 4 | index */
#define IQ_OP_KEY2 62  /* like IQ_OP_KEY but with the PHY's phy_txtone_start(mhz, 0, power): arg bits 15:0 mhz, 23:16 power, 31:24 bank grant */

#define IQ_MODE_ROTATOR 0 /* I + jQ = A * w^n (complex tone; w from IQ_OP_ROT_*) */
#define IQ_MODE_REAL 1    /* I = Re(A * w^n), Q = 0 */
#define IQ_MODE_CONST 2   /* I = A, Q = 0 */
#define IQ_MODE_ZERO 3    /* all words 0 */
#define IQ_MODE_TWO 5     /* I + jQ = A/2 * (w1^n + w2^n): two complex tones (w1 from the ROT ops, w2 from the ROT2 ops) */
#define IQ_MODE_RAW 4     /* every word = the value given with IQ_OP_ROT_COS (raw 32-bit pattern) */

#define IQ_BANK2 0x3FCD0000u
#define IQ_WORDS 16384u
#define IQ_DAC_REG 0x60033D64u
#define IQ_BANK_SELECT_REG 0x600C101Cu
#define IQ_IDLE_MS 20000u
