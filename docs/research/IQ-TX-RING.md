# Gap-free I/Q transmission: any mode through the playback engine (ring over three banks)

> **Now in the product:** `espdr-tx -m iq --linear` needs no research firmware; the chip's side is `firmware/src/iq_stream.c`, the calibration `scripts/iq_cal.py`.
> This note describes the research stage before that; `iq_ring.c` and the scripts it names are in [archive/](archive/README.md). Its figures for image and carrier leak
> were taken without following the carrier's drift; `scripts/iq_cal.py`, which does, later gave -68 to -80 dBc (image) and -33 to -58 dBc (leak) on the same board.

The product transmitter moves a carrier in frequency (polar), so it can only send constant-envelope signals. This research path plays real I/Q,
amplitude included, continuously and from the host: SSB, PSK31, FreeDV, RADE or anything else that fits in a few kHz. It replaces the decision
of DESIGN-IQ-TX.md, which had dropped the streaming design.

**Licence.** `firmware/src/iq_ring.c` is derived from [NoModem](https://github.com/jonathanmuller/NoModem) (itself based on ESPARGOS esp-sdr) and
is GPL-3.0-or-later, unlike the rest of this repository. Publishing a firmware that contains it means publishing under its terms.

## Method

* The DAC engine reads one 16384-word bank (409.6 us at 40 Msps). NoModem's observation: the CPU may write any bank the engine does not own, and
  the engine can be re-armed on the next bank at an exact cycle. Three banks (0, 1, 2; never bank 3, which hangs the chip) form a ring. Between two
  banks there is a hole of 14 samples (350 ns).
* Measured here: writing a bank that is not playing gave 0 wrong words in every combination; writing the playing bank gave 15449 (the failure that
  ended the earlier design).
* The host sends 100 000 I/Q samples a second (int16 pairs in DAC units times 64) with the transmitter's record protocol into a ring of 8192 samples
  (82 ms) at `0x3FCE0000`. The chip interpolates linearly, a new value every 8 words (5 MHz), while it fills the next bank.
* The host (`espdr.iqengine`) resamples, scales (0 dB = 200 DAC units), adds the fine frequency offset, corrects the mixer's image and the carrier
  leak, and cancels the thermal drift.

## Use

From a source tree (the Python package does not contain this firmware). The build needs ESP-IDF v5.5 (headers and `libphy`) and its Xtensa toolchain
on `PATH`; `espdr-tx` loads `firmware/build-iqs/iq-source.bin` into the board's RAM by itself, and a reset brings back what the flash holds.
**It transmits:** use it only with a permission that covers the frequency.

    export PATH=$HOME/.platformio/packages/toolchain-xtensa-esp-elf/bin:$PATH      # or ESP-IDF's export.sh
    make -C firmware TX=1 IQTEST=1 NARROWBAND=1 BUILD=build-iqs IDF_PATH=$HOME/esp/esp-idf ESPTOOL=esptool
    espdr-tx -m iq --linear -f 2350 -i signal.cf32 --iq-rate 96000 --ppm 1.02 --iq-correct -0.0235 -0.0603

The PlutoSDR scripts need `iio` (run them with `PYTHONPATH=/usr/lib/python3/dist-packages` in a venv); `iqmake.py` and `iqcheck.py` need
[pluto-tx](https://github.com/jochenhammes/pluto-tx) installed and run with the system's Python.

`--iq-correct`, `--dc-correct` and `--ppm` belong to the board; `scripts/iqair.py cal` measures the first two with a PlutoSDR.
`scripts/iqmake.py` writes pluto-tx's baseband for a mode to a file, `scripts/iqair.py send` transmits and records it, `scripts/iqcheck.py` compares
and decodes. `scripts/iqring.py` holds the ring experiments (`banks`, `check`, `ring`).

## Results (one board, PlutoSDR a short distance away, 2350 MHz)

**Ring, tone generated on the chip, 60 s:** 157 845 banks, none late, no dropouts, no phase jumps. Strongest line -43 dBc (a 40 kHz comb that the
plain carrier of the product transmitter showed as well that day; not seen in later line spectra). Sidebands of the bank rate -60 dBc.

**Stream from the host:** no underruns and no late banks in any run.

| two-tone 700 + 1700 Hz | IM3 | IM5 | image |
|---|---|---|---|
| -6 dB | -57 .. -59 dBc | -70 .. -72 dBc | -68 .. -72 dBc (calibrated) |
| 0 dB | -50 dBc | -55 dBc | -48 .. -52 dBc |

Image without correction -30 dBc, with it -67 dBc or better. Carrier leak -29 to -65 dBc, different from one transmission to the next
(presumably the PHY's calibration at each start; not examined).

**Spectrum:** lines of a single tone within +-800 kHz are -51 dBc or weaker. A sweep over 2300 .. 2500 MHz showed nothing above -48 dBc; the lines
around 2426 MHz at that level are probably Bluetooth (not verified). Second harmonic below the Pluto's floor (-45 dBc); the third cannot be received.

**pluto-tx signals, 10 s each, 60 s apart.** "AFC" means that the receiver follows the remaining drift.

| mode | sent file | received | received, AFC |
|---|---|---|---|
| PSK31 | text | partly | complete |
| RTTY 45.45 | text | complete after the first characters | complete |
| FreeDV 2020 | 53 frames in sync | 48 of 65 | 53 of 57 |
| RADE V1 | 80 of 83 frames, 34.5 dB | 42 of 83, 17.7 dB | 80 of 83, 33.0 dB |
| SSB speech | | error -16 dB | |

The error (difference to the sent samples within +-5 kHz, drift removed per 0.2 s) after the first second is -16 to -23 dB over the whole file
and -25 to -36 dB in settled blocks. The modulation path is good; **the carrier's drift is what limits narrow modes.**

## Carrier drift

Without correction a cold start drifts 2 kHz in 16 s. Measured on this path:

* After keying, a rise of about 2100 Hz with the shape of two equal lags, `A (1 - (1 + t/tau) exp(-t/tau))`, tau 2.7 s (rms 20 Hz over four runs).
* After the transmission it dies away with about 16 s: 1700 Hz left after 2 s, 750 Hz after 15 s, 70 Hz after 60 s.

`espdr.thermal` got this shape (`iq_early_hz`, `iq_early_lag`, `iq_cool_tau`) and `espdr.iqengine.Drift` remembers in
`~/.config/espdr/iq-heat-<board>.json` how warm the last transmission left the chip. Remaining error:

* tone test, cold start: +-12 Hz from the first second; after a 45 s pause 36 Hz
* after pauses of 2 to 15 s: up to 500 Hz (the warm rise has another shape)
* pluto-tx signals above: a dip of 50 to 90 Hz at 1 s, then up to +150 Hz over 8 s

The polar transmitter's model (`early_hz`, `early_tau`) was not changed. Transmissions in the polar mode also heat the chip but are not remembered.

## Ending a transmission

The firmware un-keys as soon as the stream ends. Ctrl-C: signal gone within 0.1 s. Host killed (`kill -9`): the samples stop at once, the carrier
leak (-40 dB) stays for the 0.4 s of the watchdog, then nothing.

## Open

* The drift during the first seconds and after short pauses.
* Carrier leak that changes between transmissions.
* More than one board; absolute power; harmonics with an instrument that can measure them.
* The product: a mode in `espdr-tx` and pluto-tx without the research firmware, and the licence question above.
