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

`-m iq` uses the same records as FM and RTTY but was not measured on the C3. There is no receiver, no `--linear` and no thermal correction.
Power, harmonics and spurious emissions were not measured.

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

**No model has been made.** The firmware answers the temperature request (`TX_OP_TEMP`, 47.1 C idle, readings within 0.1 C) and `espdr-tx` takes a
model from `~/.config/espdr/thermal-c3-<MAC>.json` or `--thermal-model`, but without such a file nothing is corrected.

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
* The firmware is flashed (loaded into RAM with `load-ram` the calibration hung; not examined further).
* After a session the PLL is parked at 2412 MHz. No line was left at 2350 MHz afterwards (the noise floor of the recordings).

## SSB delay

`--ssb-delay` (amplitude against frequency, in updates) trades sideband for intermodulation on the C3:

| delay | 0 | 0.5 | 1 | 1.5 | 2 | 2.5 | 3 | 3.5 |
|---|---|---|---|---|---|---|---|---|
| unwanted sideband, dB | -31 | -34 | -38 | -37 | -41 | -45 | -41 | -41 |
| worst IM3, dB | -27 | -30 | -31 | -29 | -27 | -25 | -23 | -22 |

The default of 1 stays: it has the lowest strongest spur.

(Found on the way, independent of the C3: `--ssb-delay` of 4 or more makes the SSB modulator fail with a shape error.)
