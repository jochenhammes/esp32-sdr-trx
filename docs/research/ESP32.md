# The first ESP32: transmitter and receiver

`firmware-esp32/` runs on the chip of 2016 (ESP32-D0WD). Tested on **one** board: an ESP32-D0WD-V3 (rev 3.1) development board with a CH340 USB-UART
bridge, against a PlutoSDR+ (2026-12-31).

## What it is

* One image for both directions, about 144 KiB. The ROM loader puts it into RAM through the bridge (`espdr-tx`, `espdr-rx`); **the flash is not
  touched**, a reset brings back what it holds.
* The radio runs without Wi-Fi: only the PHY is started and calibrated.
* Everything goes over UART0: commands and audio records at 2 Mbaud, received samples at 1.5 Mbaud.
* The synthesizer is the one of the S3 and the C3 (LO = 30 MHz × (32 + W/65536), steps of 458 Hz).

## Receiver

### How

The ESP32 has the S3's kind of I/Q dump: the radio writes samples into internal RAM. No driver uses it as a stream; ESPARGOS
[esp-sdr](https://github.com/ESPARGOS/esp-sdr) takes single captures with it on this chip. It can be made continuous:

* The dump engine counts through a ring. A DPORT field (`0x3FF000A8`, bits 6:5) says which 32 KiB half of the dump memory is the radio's.
* With a ring of 8192 words and 16 Msps, the CPU hands the radio the other half at every wrap (512 µs) and works on the one just filled. The switch
  happens within a few samples of the wrap, and no discontinuity shows at the joins.
* One core decimates: a 2nd-order CIC by 64 and a 48-tap FIR by 4, then removes the converter's offset. That takes 108 800 of the 122 880 cycles a
  half lasts (89 %). The result is 62.5 ksps of int8 I/Q in the packets of the S3's receiver (`firmware/protocol/narrowband.h`).

### Measured

| | |
|---|---|
| Sample rate | 62.5 ksps complex; flat to ±22 kHz (0.3 dB) and aliases at least 40 dB down (both computed from the filters) |
| Tuning range | the PLL locked at every 10 MHz step from 2170 to 2720 MHz, not at 2150 and 2160; above 2720 MHz not tried |
| Continuity | a PlutoSDR carrier over 20 s: amplitude within ±4.4 %, phase change over 1 ms 2.4° rms and 8.9° at worst |
| FM | 1 kHz tone, 3 kHz deviation, strong signal: SINAD 36.9 dB |
| Gain | codes 40 to 72, roughly 0.9 dB per code; the PHY's table ends at 72, and above it the samples are useless |
| Image | about 38 dB below a strong carrier |
| Own spurs | lines at ±488 Hz (the packet rate) from a strong carrier, 47 dB below it |
| Data | 135 kB/s; 10 s runs without a missing byte at 1.5 Mbaud |
| Retune | about 20 ms of commands, plus the client's debounce |

Not measured: sensitivity, level calibration, spurs from the crystal's harmonics.

### The serial link

At 2 Mbaud the path from the ESP32 to the computer lost single bytes (about 7 % of the 276-byte packets came in one byte short), whatever the program on
the computer did. At 1.5 Mbaud nothing was lost. The host therefore changes the rate for receiving (`CTL_SET_BAUD`) and finds a firmware that was
left there again. The other direction, the transmitter's records, runs at 2 Mbaud without loss.

A second, separate fault was in the firmware: filling the UART's transmit FIFO to its last place loses a byte now and then. The receiver keeps 32 places free.

## Transmitter

FM, SSB, RTTY and constant-envelope IQ as on the S3 (polar modulation of the PHY's test tone). Differences:

* 32 000 updates/s instead of 40 000: the CH340 carries no more.
* Its own gain curve (codes 127 to 64, 15.8 dB).
* The carrier's phase follows the transmit power, partly at once (+23° at full scale) and partly with a time constant of 300 µs (−87°). The SSB
  modulator takes this out; without that, the third-order intermodulation of a two-tone signal was only −20 dB.
* The audio delay of the SSB envelope is 0.5 updates.

| | |
|---|---|
| Two-tone SSB, full power | third-order products −43 to −56 dB (−33 dB with 400 + 900 Hz); at `--power -3` −38 dB, at `-6` −29 dB |
| Mirror sideband, two-tone | −53 to −68 dB |
| Speech (FM, USB, LSB; file and pipe) | no underrun or late update; envelope correlation 0.89 to 0.96; other sideband −18.4 dB (USB), −17.3 dB (LSB) against −19.7 dB of an ideal simulation |
| RTTY | 45.45 baud, 170 Hz: decoded without an error |
| M17 (`-m iq`) | 51 link setup frames and 12.40 s of 12.52 s of voice decoded |
| `--power` −3, −6, −10, −14 | −2.5, −5.6, −9.1, −13.1 dB total power |
| Ctrl-C | carrier gone within 0.2 s; a killed program: within 1 s (the buffer plays out) |
| Spurs | at most −44 dBc from 2300 to 2420 MHz; second harmonic about −48 dB (a rough measurement) |
| Crystal | −9.3 ppm on this board (`--ppm -9.3`) |
| Drift | about −0.6 kHz (0.25 ppm) in 2 minutes, little in the first 14 s; no correction, the chip gives no usable temperature |

## `--linear` (I/Q with amplitude): not on this chip, so far

The S3 and the C3 send I/Q samples from memory with a playback engine. The ESP32 has a register of the same layout (`0x60033D98`): with a test tone
running it reports "done" after exactly the time the buffer should take (410 µs for 16 384 words at 40 Msps, half of that at 80). Nothing of the buffer
appears on air. Register flips in the neighbouring blocks, all dump modes and the transmit calibration mode changed nothing. Espressif's S3 libraries
contain the function that arms the playback (`dactrig`), the ESP32's only the one for capturing (`adctrig`).
