# Transmitting with an ESP32-C3 (experimental)

Tested on one ESP32-C3 Super Mini (chip revision v0.4, 40 MHz crystal), 2026-12-30, with a HackRF One as the receiver, at 2350 MHz.
Code: `firmware-c3/`. The host tool is the ordinary `espdr-tx`.

## What works

| | ESP32-C3 | ESP32-S3 (for comparison, [TX-RESEARCH.md](TX-RESEARCH.md)) |
|---|---|---|
| RTTY, 45.45 baud | shift 171.1 Hz measured, text decoded from the recording | works |
| FM, 1 kHz tone | SINAD 27.7 dB at +-1.25 kHz deviation, 2nd and 3rd harmonic -48 dB | 31.8 dB at +-3 kHz |
| SSB, two tones 700 + 1900 Hz, carrier 0 | unwanted sideband -38 / -43 dB, IM3 -36 / -31 dB (`--ssb-delay 1`, the default) | 61 to 63 dB, IM3 33 dB |
| underruns / late updates | 0 / 0 (2 late updates in one of the runs) | |

M17 through `-m iq` works too ([below](#m17)). There is no receiver. The thermal correction works with a model of the board, less well than on the S3 ([below](#correction)).
I/Q with amplitude (`-m iq --linear`) works too, [at the end](#iq-with-amplitude---linear).
Power, harmonics and spurious emissions were not measured.

## M17

`espdr-tx -m iq` (the polar path, not `--linear`) with a 13 s signal from `scripts/m17_iq_make.py`, 2350 MHz, `--ppm 35`, a HackRF a short
distance away, decoded with `scripts/m17_iq_check.py` (the receive chain of pluto-tx):

| runs | `--thermal` | link setup frames | voice | signal against the dial during the 13 s |
|---|---|---|---|---|
| 3 | auto (the board's model) | 54, 54, 54 | 13.00 s each | +0.3 to +1.3 kHz |
| 2 | off | 54, 54 | 13.00 s each | from +1 kHz down to -1.3 kHz |

The file itself, without a radio, gives the same 54 frames and 13.00 s. The decoder removes the average offset over 0.1 s, so it follows the drift.
Not tested: a weak signal, another receiver, a start from cold (the chip was at 52 to 54 C).

## Frequency drift

Much larger than on the first S3 board, about as large as on the second. A 60 s carrier, sent after several short transmissions (not from cold):

| after | 2 s | 5 s | 10 s | 20 s | 30 s | 45 s | 59 s |
|---|---|---|---|---|---|---|---|
| change | -291 Hz | -1469 Hz | -2912 Hz | -3633 Hz | -2914 Hz | -1120 Hz | +343 Hz |

That is too much for RTTY with a receiver without AFC, and it detunes SSB. The absolute offset of this board against the HackRF was +80 kHz (34 ppm, both crystals together).

### How well can it be predicted?

Three times the same 60 s SSB transmission (`scripts/drift/ab_series.py --rx hackrf`), about 4.4 minutes apart, start temperature 47.1, 47.5 and 47.5 C.
The HackRF was checked against LTE base stations (GPS disciplined) before and after: +0.47 and +0.46 ppm, so it moved by about 25 Hz.

| frequency against the dial (`--ppm 35`), Hz, after | 0 s | 2 s | 5 s | 10 s | 20 s | 30 s | 40 s | 57 s |
|---|---|---|---|---|---|---|---|---|
| run 1 | +2255 | +1490 | +176 | -1272 | -2156 | -1661 | -950 | +1152 |
| run 2 | +1974 | +1142 | -20 | -1308 | -2024 | -1460 | -538 | +1036 |
| run 3 | +1431 | +558 | -549 | -1545 | -1948 | -1358 | -430 | +1181 |

Uncorrected the carrier covers 3.4 to 4.4 kHz. Predicting each run by the mean of the other two, which is about the best a model of start
temperature and time can do, leaves 0.3 to 1.15 kHz over 58 s (0.3 to 0.65 kHz from 10 s on). The differences are largest in the first seconds, also
between the two runs with the same start temperature (540 to 600 Hz), so the start temperature does not describe the board's state completely.

### Correction

The firmware answers the temperature request (`TX_OP_TEMP`; about 47 C idle, readings within 0.1 C; a minute of transmission heats the chip to some
77 C). The model is that of the S3 (`espdr.thermal`), fitted to the three runs above and to seven more of 15 to 240 s, one of them after 20 minutes
of rest and two starting warm (52.7 and 56.4 C). It is in [scripts/drift/models/c3-supermini.json](../../scripts/drift/models/c3-supermini.json). On
the data of the fit it leaves 0.3 kHz rms of 2.4 kHz.

Then new transmissions of 60 s, which were not part of the fit (span: highest minus lowest one-second value of the frequency):

| transmission | start | correction | span | span from 10 s on | rms about its mean |
|---|---|---|---|---|---|
| SSB | 47.4 C | off | 4392 Hz | 2820 Hz | 1141 Hz |
| RTTY | 47.9 C | off | 4012 Hz | 3407 Hz | 1202 Hz |
| SSB | 46.6 C | on | 1820 Hz | 1151 Hz | 507 Hz |
| SSB | 47.9 C | on | 1286 Hz | 755 Hz | 344 Hz |
| RTTY | 47.9 C | on | 928 Hz | 280 Hz | 244 Hz |
| RTTY | 47.9 C | on | 839 Hz | 317 Hz | 188 Hz |
| SSB | 53.2 C | on | 657 Hz | 408 Hz | 170 Hz |

The correction takes out most of the drift, but not enough to hold a frequency to some hundred Hz: the goal had been at most +-300 Hz (600 Hz span)
over a minute, and no run met it. The first seconds are the worst part, as the repeatability above suggests. Only 60 s transmissions were checked
against new data; longer ones than 240 s were not measured at all. One board, one afternoon, a room of constant temperature.

To use a model, save it as `~/.config/espdr/thermal-c3-<MAC>.json` (`espdr-tx -v` names the file it looked for) or give it with `--thermal-model`.
Another board needs its own: `scripts/drift/ab_series.py --rx hackrf` (or a PlutoSDR), then `fit_thermal.py MODEL.json series.json --idle 47
--bounds t0=20:110,t_inf=55:130,k=0:600,k3=-20:20,early_hz=-40000:40000,early_tau=1:600,tau_chip=5:600`.

## Steering the carrier

The C3 matches the S3 where it matters (read from its `libphy.a`, then measured):

* frontend register `0x60006040`, bits 17:10: the gain code. Codes 64 to 127 are monotone over 15.6 dB (0.248 dB per code; the S3 has
  17.9 dB). `txmodes.GAIN_CURVE_C3` is the measured curve. Codes above 127 are a flat plateau, as on the S3.
* PLL sigma-delta word in analog block 0x63, registers 3 to 5: LO = 30 MHz x (32 + W / 65536). Writing register 5 alone steps 458 Hz.
* VCO calibration and capacitor scan in block 0x62, ownership bit 25 of `0x6000E0C4`: as `tune_pll()` of the S3 firmware.

What differs:

* The analog registers must be accessed with the PHY library's `rom1_chip_i2c_readReg/writeReg`; `esp_rom_regi2c_*` read 0. One write
  takes 667 cycles (4.2 us) of the 25 us update period.
* The radio is brought up by an ordinary Wi-Fi start (station mode, never scanning or connecting). `esp_phy_enable()` alone hung in the
  calibration, and `CONFIG_ESP_WIFI_STA_DISCONNECTED_PM_ENABLE` must be off or the RF is powered down.
* The firmware is flashed. (The calibration that hung at first, from RAM and from flash alike, ran without the modem's power domain switched
  on.)
* After a session the PLL is parked at 2412 MHz. No line was left at 2350 MHz afterwards (the noise floor of the recordings).

## SSB delay

`--ssb-delay` (amplitude against frequency, in updates) trades sideband for intermodulation on the C3:

| delay | 0 | 0.5 | 1 | 1.5 | 2 | 2.5 | 3 | 3.5 |
|---|---|---|---|---|---|---|---|---|
| unwanted sideband, dB | -31 | -34 | -38 | -37 | -41 | -45 | -41 | -41 |
| worst IM3, dB | -27 | -30 | -31 | -29 | -27 | -25 | -23 | -22 |

The default of 1 stays: it has the lowest strongest spur.

(Found on the way, independent of the C3: `--ssb-delay` of 4 or more makes the SSB modulator fail with a shape error.)

## IQ with amplitude (`--linear`)

The C3 has the S3's playback engine (register `0x60033D64`, 40 Msps), so `espdr-tx -m iq --linear` sends amplitude and phase. Code:
`firmware-c3/main/iq_stream_c3.c` (GPL-3.0-or-later, like the S3's). No call sign is added.

### How the engine is fed

Found with the research build (`idf.py -DC3_PROBE=1`, `probe.h`):

* Register `0x600C1020` (`SENSITIVE_INTERNAL_SRAM_USAGE_3`) bits 2:0 give the engine one of the 128 KiB SRAM blocks; it plays 16384 words from
  the block's start: 2 is `0x3FCA0000`, 4 is `0x3FCC0000`. Bit 3 selects the block's upper half. The engine follows the register while it plays.
* **While the engine plays, the CPU cannot use that whole block**: writes are lost and reads are wrong. With bit 3 set, the CPU's accesses to the
  lower half go to the upper one.
* So there are two banks (the S3 has three). The sample ring and the stack lie in the lowest 128 KiB; for that, Wi-Fi and FreeRTOS code that need
  not be in RAM was moved to the flash (`sdkconfig.defaults`).
* One bank takes exactly 65536 CPU cycles (409.6 us); the next is started to the cycle, 56 cycles later (350 ns of nothing). Filling a bank takes
  53059 cycles with a new I/Q value every 16 words (2.5 MHz; the S3 has 5 MHz).

### Measured

One board, 2350 MHz, `--ppm 35`, PlutoSDR (and HackRF) a short distance away, **no image or leak correction**.

| two tones 700 + 1900 Hz | C3, `--power 0` | C3, `--power -6` | S3 (corrected, 700 + 1700 Hz), 0 / -6 |
|---|---|---|---|
| third-order intermodulation | -42 dB | -51 to -53 dB | -50 / -57 to -59 dB |
| fifth-order | -54 to -56 dB | -57 to -63 dB | -55 / -64 to -72 dB |
| image | -56 to -74 dB | -57 to -67 dB | -48 to -52 / -68 dB or better |
| carrier leak | -41 to -68 dB | -56 to -59 dB | -29 to -65 dB |

The C3 needs no `--iq-correct` for this. Image and leak differ from one transmission to the next (in twenty sessions with the HackRF the leak was
-33 to -58 dB).

Other lines with a single tone at 3 kHz, `--power 0`, against it:

| where | level | |
|---|---|---|
| +15 kHz | -46 dB | |
| +-317 kHz | -47 to -48 dB | not in the polar mode |
| +-2.5 MHz | -57 to -58 dB | the steps of the 2.5 MHz sample hold |
| +40 MHz (2390 MHz) | -44 dB | the polar mode has it too |
| -40, +-80 MHz (2310, 2270, 2430 MHz) | -55 to -56 dB | the polar mode has them too. **2310 and 2270 MHz are outside the amateur band**; at some microwatts of carrier they are nanowatts |

The second harmonic was not found above the receiver's noise (not calibrated). Power was not measured.

| SSB, a speech-like signal (61 tones, 300 to 2700 Hz), HackRF | error against the ideal single sideband |
|---|---|
| polar, `-m usb --carrier 0` | -15 dB |
| `--linear`, `--power 0` | -29 dB |
| `--linear`, `--power -6` | -26 dB |

The carrier's drift was followed in the analysis: an ordinary receiver does not do that. RTTY (the same 20 words, one run each): 20 decoded in
the polar mode, 16 with `--linear` (drift correction off in that run).

A 90 s session had no underrun and no late bank. With `espdr-tx` killed, the signal was gone within 0.1 s and the next session ran.

The thermal correction works here too, with the model of the polar mode (`--thermal auto` uses the board's model file, as on the S3). One 60 s
tone each, start 45.9 and 47.9 C, frequency against the dial:

| after | 2 s | 5 s | 10 s | 20 s | 40 s | 55 s |
|---|---|---|---|---|---|---|
| `--thermal off` | +3203 | +1829 | +2 | -1476 | -515 | +937 |
| corrected | +1375 | +1850 | +1438 | +908 | +727 | +622 |

### Open fault: overdriven after a cold start

The radio library calibrates the transmitter at every start. After a start with the chip at rest (45 to 50 C, for example after a few minutes
without transmitting) the gain comes out much too high and stays so until the next start, also when the chip has warmed up: two tones with -7 dB
third-order intermodulation instead of -42 dB, about 5 dB more output, the amplifier saturated (folding back above 65 % of the input, 80 degrees
of phase change). **Four of four starts after 4 minutes of rest** were like this. Nothing reports it (no underrun, no late bank).

Starts with a warm chip, right after other transmissions, were fine. That is why the fault first looked rare, and the figures on this page were
taken after such starts. Seen with `--linear`; the other modes use the same gain and are probably stronger by the same 5 dB (SSB distorted),
which was not measured. Why the calibration comes out like this is not known.

Workaround: transmit for about a minute, then restart the board (RESET) at once. Restarts at 62 and 72 C were clean with a research build; the
whole sequence was not checked with this firmware.

**Do not use `--linear` on the C3 after a cold start.**
