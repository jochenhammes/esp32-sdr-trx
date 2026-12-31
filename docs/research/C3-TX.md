# Transmitting with an ESP32-C3 (experimental)

Tested on one ESP32-C3 Super Mini (chip revision v0.4, 40 MHz crystal), 2026-12-30 and 31, with a HackRF One and a PlutoSDR as receivers, at
2350 MHz unless a line says otherwise. Code: `firmware-c3/`. The host tool is the ordinary `espdr-tx`.

## What works

The C3 has the transmit functions of the S3. There is no receiver.

| | ESP32-C3 | ESP32-S3 (for comparison, [TX-RESEARCH.md](TX-RESEARCH.md)) |
|---|---|---|
| RTTY, 45.45 baud | shift 168 Hz measured; all words of a 64-character text decoded from the recording, 3 of 3 runs | works |
| FM, 1 kHz tone | SINAD 29 dB, 2nd and 3rd harmonic -47 dB or better (`--no-agc --no-preemph`) | 31.8 dB at +-3 kHz |
| SSB, two tones 700 + 1900 Hz, carrier 0 | unwanted sideband -41 to -49 dB, IM3 -37 to -42 dB, rest of the carrier -32 to -34 dB | 43 to 53 dB, IM3 26 to 40 dB (700 + 1700 Hz, [transmitter guide](../transmitter.md#modes)) |
| M17 through `-m iq` | every frame ([below](#m17)) | works |
| I/Q with amplitude, `-m iq --linear` | works ([below](#iq-with-amplitude---linear)) | works |
| drift correction `--thermal` | with a model of the board ([below](#frequency-drift)) | with a model of the board |
| underruns / late updates | 0 / 0 | |

Power, harmonics and spurious emissions far from the carrier were not measured.

## Getting the firmware onto the board

`espdr-tx` writes it into the C3's **flash** when the board does not have it or carries an older version (and with `--reload`); what was in the
flash before is gone. The tool for that is `esptool`: if the computer has none (version 5 or later), it is downloaded on first use into the user's
data directory. The image is not loaded into RAM as on the S3: it is about 187 KB and needs some 220 KB of RAM, and with the two sample banks of
`--linear` reserved only about 144 KB are left.

## Bringing up the radio without Wi-Fi

The firmware switches on the modem's power domain and calls the PHY library (`esp_wifi_power_domain_on()`, `wifi_module_enable()`,
`esp_phy_enable()`, `phy_wifi_enable_set()`); there is no Wi-Fi stack, no NVS and no event loop. A first attempt had hung in the calibration
because the power domain was off.

## The transmitter's output circuit

The output of the power amplifier is tuned by a bank of capacitors (analog block `0x6B`, register 2). The PHY library calibrates it for Wi-Fi
channels, not for 2350 MHz, and what it chose depended on the chip's temperature:

* started warm, it chose `0x39`, well away from the resonance at 2350 MHz. The amplifier was then not driven hard, and everything was clean.
* started cold (four of four starts after 4 minutes of rest), it chose `0x4e`, `0x4f` or `0x3f`, near the resonance. The amplifier was overdriven:
  two tones with `--linear` had -7 dB third-order intermodulation instead of -42 dB, and about 5 dB more output. Writing `0x39` by hand in a cold
  start put it right at once.

An earlier version of this page reported that as an open fault. Now the firmware searches the resonance itself, at the frequency of each session,
with the chip's power detector, and takes an amplifier gain code (115) that stays linear at the resonance (79 and 87, tried before, do not).
Checked with `--linear` after 4 minutes of rest, after restarts and after 60 s of transmitting (8 sessions): IM3 -45.8 to -50.4 dB, carrier leak
-26 to -49 dB, output within 2.4 dB. The output is about 3 dB weaker than in the lucky warm state before.

The gain curve of this state is `txmodes.GAIN_CURVE_C3` (frontend register `0x60006040`, bits 17:10, codes 64 to 127: 16.3 dB; two runs agreed
within 1.1 dB; the S3 has 17.9 dB). The resonance search was checked against the air at 2320, 2350, 2400 and 2450 MHz.

## M17

`espdr-tx -m iq` (the polar path, not `--linear`) with a 13 s signal from `scripts/m17_iq_make.py`, `--ppm 35`, a HackRF a short distance away,
decoded with `scripts/m17_iq_check.py` (the receive chain of pluto-tx): 3 of 3 runs gave 54 link setup frames and 13.00 s of voice, the signal 0.4 to 0.7 kHz below the dial throughout.
The decoder removes the average offset over 0.1 s, so it follows the drift. Not tested: a weak signal, another receiver.

## Frequency drift

Much larger than on the first S3 board. A 60 s SSB tone after 3 minutes of rest, without correction: the frequency covers 4.8 to 5.0 kHz, and
does so almost the same way each time (three runs): it falls by some 4 kHz in the first 20 s and comes back.

The model is that of the S3 (`espdr.thermal`), fitted to 14 transmissions of 30 to 240 s with start temperatures of 45 to 80 C. It is in
[scripts/drift/models/c3-supermini.json](../../scripts/drift/models/c3-supermini.json) and leaves 0.35 kHz rms on the data of the fit (about
2 kHz without). The chip's sensor does not tell the whole state of the board: two runs that started at 47 C differed by 1.4 kHz at the start,
one of them shortly after long transmissions.

Three new 60 s SSB tones after 3 minutes of rest, with this model, against the frequency of the dial:

| correction | span (highest minus lowest one-second value) | span from 10 s on | rms about its mean |
|---|---|---|---|
| off (3 runs) | 4.8 to 5.0 kHz | 1.9 to 2.2 kHz | 1.1 to 1.2 kHz |
| on (3 runs) | 0.55 to 0.64 kHz | 0.17 to 0.46 kHz | 0.14 to 0.18 kHz |

This is the favourable case: five of the transmissions of the fit were of this kind (made with the model before it). On the transmissions of
30 to 240 s the fit leaves up to 0.9 kHz rms. With the correction and `--ppm 35` the carrier sat 0.1 to 0.9 kHz below the dial.

To use a model, save it as `~/.config/espdr/thermal-c3-<MAC>.json` (`espdr-tx -v` names the file it looked for) or give it with
`--thermal-model`. Another board needs its own: `scripts/drift/ab_series.py --rx hackrf` (or a PlutoSDR), then
`fit_thermal.py MODEL.json series.json --idle 47 --fixed k3=0 --bounds t0=20:110,t_inf=55:130,k=0:600,early_hz=-40000:40000,early_tau=1:600,tau_chip=5:600`.
Without the cubic term the model stays sensible above the temperatures it was fitted to; with it, one fit had predicted -11 kHz for a warm start.

### The correction and the record's frequency range

The host adds the correction to the frequency of every record, which reaches +-19.2 kHz. An SSB signal uses all of that: at the nulls of its
envelope the phase jumps. A correction of some kHz in the records cuts those jumps off on one side, which costs intermodulation:

| constant correction in the records | 0 | -3 kHz | +11 kHz | -11 kHz |
|---|---|---|---|---|
| IM3 of the two tones, `--ssb-delay 0` | -35 dB | -32 dB | -30 dB | -21 dB |

So on the C3 `espdr-tx` puts the middle of what the correction will be in the first 90 s into the LO (the PLL word), and the records carry only the
rest. In a transmission of several minutes the rest still grows to some kHz, and SSB gets a few dB worse.

## Steering the carrier

The C3 matches the S3 where it matters (read from its `libphy.a`, then measured):

* frontend register `0x60006040`, bits 17:10: the gain code. Codes above 127 are a flat plateau, as on the S3.
* PLL sigma-delta word in analog block 0x63, registers 3 to 5: LO = 30 MHz x (32 + W / 65536). Writing register 5 alone steps 458 Hz.
* VCO calibration and capacitor scan in block 0x62, ownership bit 25 of `0x6000E0C4`: as `tune_pll()` of the S3 firmware.

What differs:

* The analog registers must be accessed with the PHY library's `rom1_chip_i2c_readReg/writeReg`; `esp_rom_regi2c_*` read 0. One write
  takes 667 cycles (4.2 us) of the 25 us update period.
* The firmware is flashed.
* After a session the PLL is parked at 2412 MHz. No line was left at 2350 MHz afterwards (the noise floor of the recordings).

## SSB delay

`--ssb-delay` (amplitude against frequency, in updates), two tones, `--thermal off`, the worse of the two products in two runs:

| delay | 0 | 0.5 | 1 |
|---|---|---|---|
| unwanted sideband, dB | -42 | -42 | -42 |
| IM3, dB | -35 | -38 | -38 |

The default of 1 stays.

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
* So there are two banks (the S3 has three). The sample ring and the stack lie in the lowest 128 KiB; for that, the code that need not be in RAM
  was moved to the flash (`sdkconfig.defaults`).
* One bank takes exactly 65536 CPU cycles (409.6 us); the next is started to the cycle, 56 cycles later (350 ns of nothing). Filling a bank takes
  53059 cycles with a new I/Q value every 16 words (2.5 MHz; the S3 has 5 MHz).

### Measured

2350 MHz, `--ppm 35`, PlutoSDR a short distance away, `--thermal off`, 4 to 12 sessions per column, levels against one of the two tones:

| two tones 700 + 1900 Hz | C3, `--power 0` | C3, `--power -6` | S3 (corrected, 700 + 1700 Hz), 0 / -6 |
|---|---|---|---|
| third-order intermodulation | -39 to -50 dB | -51 to -56 dB | -50 / -57 to -59 dB |
| fifth-order | -58 to -60 dB | -57 to -59 dB | -55 / -64 to -72 dB |
| image, no correction | -39 dB | -39 dB | |
| image, corrected | -46 dB | -46 dB | -48 to -52 / -68 dB or better |
| carrier leak | -32 to -39 dB | -27 to -32 dB | -29 to -65 dB |

The image is the same in every session and `--iq-correct` removes part of it; `scripts/iq_cal.py` (with a PlutoSDR) gives this board's numbers,
`--iq-correct -0.0138 0.0001`. The carrier leak changes from session to session, apparently with the chip's temperature, and a fixed
`--dc-correct` did not reliably lower it. Image and leak sit around the hardware's LO, some hundred Hz from the dial (the correction of the
drift moves them). An earlier version of this page gave both as -56 dB or better and said the C3 needs no `--iq-correct`: that was read at the
wrong frequencies.

Across the band, two tones with `--linear --power 0` and a HackRF: IM3 -49 dB at 2321 MHz, -47 dB at 2350 MHz, -37 dB at 2400 MHz, -52 dB at
2449 MHz. SSB (polar) had -35 to -41 dB at the same four frequencies. No underruns, no late banks.

Other lines with a single tone at 3 kHz, `--power 0`, against it (PlutoSDR):

| where | level | |
|---|---|---|
| +-317 kHz | -61 dB | not in the polar mode |
| +-2.5 MHz | -57 to -58 dB | the steps of the 2.5 MHz sample hold |
| +40 MHz (2390 MHz) | -53 to -54 dB | |
| -40, +-80 MHz (2310, 2270, 2430 MHz) | -56 to -60 dB | **2310 and 2270 MHz are outside the amateur band**; at some microwatts of carrier they are nanowatts |

Harmonics and power were not measured.

| SSB, a speech-like signal (61 tones, 300 to 2700 Hz), HackRF, 2 runs each | error against the ideal single sideband |
|---|---|
| polar, `-m usb --carrier 0` | -15 dB |
| `--linear`, `--power 0` | -32 dB |
| `--linear`, `--power -6` | -28 dB |

The carrier's drift was followed in the analysis: an ordinary receiver does not do that. RTTY (the same 20 words): all 20 decoded in the polar
mode and with `--linear`. A 90 s session had no underrun and no late bank.

A session with `espdr-tx` killed: the signal was gone within 0.1 s and the next session ran.
