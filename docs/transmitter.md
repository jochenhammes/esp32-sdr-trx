# The transmitter: FM and SSB voice, RTTY and IQ signals from an ESP32-S3

**Boards:** the ESP32-S3 (everything on this page) and, experimentally, the ESP32-C3 (transmitting only; see
[firmware-c3](../firmware-c3/README.md) and [C3-TX.md](research/C3-TX.md) for how it performs). The figures on this page were
measured on the S3.

`espdr-tx` sends narrowband FM or single-sideband voice, or RTTY text, from an ESP32-S3 board on the 13 cm band (2320 to 2450 MHz). It uses the chip's Wi-Fi test tone, which can be steered in frequency and amplitude (polar modulation), and that is enough for voice and for RTTY.
For other signals there is an experimental second way through the chip's I/Q playback engine, which sends amplitude and phase: see [IQ with amplitude](#iq-with-amplitude---linear-experimental). This page is the user guide. The command line reference
is [espdr-tx.md](espdr-tx.md) (and `espdr-tx -h`), how it works is in [internals.md](internals.md), and every measurement is in
[the research notes](research/TX-RESEARCH.md).

## Read this first

* **You need an amateur radio licence** that allows you to transmit on the frequency you choose, with the mode and the identification your
  licence conditions require. The tool asks you to confirm this once (`--accept-licence`) and repeats the frequency, mode and power of every
  transmission in its first line. Identify yourself as you would with any transmitter; the tool does not.
* **The signal is not that of a transceiver.** The power is not calibrated: it is some microwatts at the antenna of a plain dev board (an
  estimate from a PlutoSDR 50 cm away; the uncertainty is ±10 dB). Harmonics and spurious emissions were **not measured**. The board's
  antenna is made for Wi-Fi. Do not connect an amplifier or an antenna of gain without measuring what comes out of it.
* **The firmware only sends inside 2320 to 2450 MHz** and ends every transmission itself if the host stops sending for half a second
  (tested by killing the tool in the middle of a transmission: the carrier was gone 0.54 s later).
* It is experimental and was tested on one board. No receive while transmitting.
* **The first ESP32** transmits too (FM, SSB, RTTY and constant-envelope IQ, 32 000 updates/s, no `--linear`, no drift correction):
  [research/ESP32.md](research/ESP32.md).

## What you need

* With an ESP32-C3: one USB cable. Its firmware lives in its flash; `espdr-tx` writes it there when the C3 does not have it or has an older
  one, which **replaces whatever the flash held**. The next point is about the S3.
* With a first ESP32: one USB cable (to its USB-UART bridge). The firmware is loaded into RAM; the flash is not touched.
* An ESP32-S3 board with two USB ports and a cable for each ([hardware notes](receiver.md#requirements)). Both tools use the second port (the
  USB-UART bridge) to load the firmware; the board's own USB port carries the audio data.
* `esp32-sdr-trx` installed ([README](../README.md#2-install)). For a sound card as a source also `sounddevice` and, on Linux, PortAudio
  (`sudo apt install libportaudio2`).
* A receiver to listen with (SDR++ with an SDR, or any 13 cm receiver), and for your first tests a dummy load or a distance of some metres.

## First transmission

```sh
espdr-tx --accept-licence -f 2350 -m fm -i speech.wav
```

The first time the tool loads the transmitter firmware into the board's RAM (about 8 seconds, the transmitter image is replaced by the receiver
the next time you run `espdr-rx`), prints what it will do, and sends. Press Ctrl-C to stop; the ring buffer of about 200 ms is played out first.
`--dry-run` shows the settings and touches nothing; `--test-tone 1000 --duration 5` sends a tone instead of speech.

## Tuning your receiver

The board's 40 MHz crystal is typically off by ±10 ppm, which is ±24 kHz at 2.4 GHz. On the tested board the carrier came out **12.6 kHz (+5.4 ppm)
above** the frequency asked for. For FM that is a small offset you can tune out. For **SSB it matters**: the audio is only as good as the carrier
frequency you tune to. Measure the error once against a known signal (a receiver with a stable reference, or a second SDR) and correct it:

```sh
espdr-tx -f 2350 -m usb -i speech.wav --ppm 5.4      # positive if the board transmits too high
```

With `--ppm 5.4` the carrier landed 160 Hz from the frequency asked for. The receiver's own error adds to the picture; calibrate against a
source you trust. For SSB tune the USB demodulator's dial to the **carrier** frequency (a faint pilot, 5 % by default, helps to find it): the
voice sits 300 to 2700 Hz above it (LSB: below).

## Modes

| Mode | What it is | When |
|---|---|---|
| `-m fm` | narrowband FM, ±2.5 kHz at full-scale audio, with the usual voice pre-emphasis (+6 dB per octave from 300 to 3000 Hz) | to be heard by any NBFM receiver; most forgiving |
| `-m usb` | upper sideband, polar modulation, 5 % pilot carrier by default | weak signal work above 10 MHz is USB by convention |
| `-m lsb` | lower sideband | |
| `-m rtty` | text as two-tone FSK (Baudot, 45.45 baud, 170 Hz shift by default): true FSK, the amplitude stays constant | RTTY; the tones are those of the RTTY mode of pluto-tx |
| `-m iq` | a complex baseband signal with a constant envelope from a file or a pipe: only its frequency is sent | M17, other FSK modes, FM; see [IQ input](#iq-input--m-iq) |
| `-m iq --linear` | any complex baseband signal a few kHz wide, amplitude included (experimental) | PSK31, FreeDV, RADE, SSB made elsewhere; see [IQ with amplitude](#iq-with-amplitude---linear-experimental) |

Options: `--deviation HZ` (FM), `--no-preemph`, `--carrier FRACTION` (SSB: the carrier's share of the peak envelope; `0` suppresses it fully,
`0.5` or more makes a signal that an AM receiver also copies), `--gain DB` and `--no-agc` for the audio level. The audio is band-limited, passes
a speech AGC and is clipped at full scale, so loud input cannot overdrive the modulator.

Measured with a two-tone test (700 and 1700 Hz, `--carrier 0`, a PlutoSDR a short distance away, one board, 2026-12-31): the unwanted sideband
is **43 to 53 dB** below the wanted tones and third-order intermodulation **26 to 40 dB** below them. The research firmware, which played a short
buffer in a loop, had given 61 to 63 dB and 33 dB ([research notes](research/TX-RESEARCH.md#reducing-the-carrier-measured-true-ssb-with-a-suppressed-carrier-works));
those figures were not reached again, and why is not known. Speech was understood on a second computer with a HackRF and SDR++.

## RTTY

```sh
espdr-tx -f 2350 -m rtty --text "RYRY CQ CQ DE <your call sign> K"
espdr-tx -f 2350 -m rtty --text-file message.txt --baud-rate 50 --repeat-count 3 --repeat-interval 30
```

`-f` is the **dial frequency of an upper-sideband transmitter**, as with the RTTY mode of pluto-tx: the mark tone sits `--mark-hz` (2125 Hz) above it and
the space tone `--shift-hz` (170 Hz) above the mark. The same `-f` therefore gives the same signal on the air, and an RTTY receiver in upper sideband, or the RTTY decoder of
pluto-tx, copies it on the same dial setting. `--reverse` swaps which tone is mark. The first line of the output prints the two tone frequencies, which are what to tune to if the
receiver has no dial in this sense. The tones come out within about 15 Hz of the frequencies asked for (the records count in steps of 28.6 Hz); `--ppm` matters as for the other modes.
On the few percent of frequencies where the PLL word is far from the one asked for, the move of the LO is larger than the records can make up for, and the tool warns and
says how far off the tones are; change `-f` by a few kHz then.

The transmitter is not keyed off between the characters: it sends the mark tone for a second before the text and 0.2 s after it, and the carrier is switched off at the end. The text goes out
as US Baudot with letters and figures shifts (a space returns to letters), 1 start bit, 5 data bits, 1.5 stop bits; letters are sent as capitals and what the table lacks as `?`.
In `--text` the typed characters `\r` and `\n` are sent as carriage return and line feed; `--text-file` (`-` for stdin) turns line ends into CR LF. The steps between the tones are
rounded over 0.2 bit (`--edge`; `0` makes abrupt steps; the measurements below show no difference in the spectrum). Start the text with a few `RY` so that a decoder with automatic tuning has the two tones to lock on: the first seconds of a transmission can be lost. **The tool adds no call sign or identification: put yours in the text.** The audio options, `--deviation`,
`--carrier` and `--duration` do not apply to RTTY.

## IQ input (`-m iq`)

A signal with a **constant envelope** is fully described by its instantaneous frequency, and the polar transmitter can send exactly that. `-m iq` reads
complex baseband samples, takes the frequency out of them (`arg(x[n] · conj(x[n-1]))`, averaged to the 40 000 updates a second) and sends it as the frequency field of the
records, with a constant gain code. The signal's envelope is ignored. That is exactly right for M17 (4FSK), other FSK modes and FM; it is **wrong for anything with
amplitude modulation** (SSB, PSK, FreeDV): use `--linear` for those, below.

```sh
espdr-tx -f 2350 -m iq -i m17.cf32 --iq-rate 80000 --power -12                      # a file of float32 I/Q pairs, centred on -f
some-iq-source | espdr-tx -f 2350 -m iq -i - --iq-rate 80000 --iq-format cs16        # a pipe
python3 scripts/m17_iq_make.py --wav speech.wav --src <your call sign> --out m17.cf32   # M17 with the transmit chain of pluto-tx (needs it installed)
```

* `--iq-rate` is the sample rate of the input (at least the update rate; 80 000 is convenient for M17). `--iq-format` is `cf32` (default), `cs16` or `cs8`.
* The signal is centred on `-f`. The PLL word has to leave room for the modulation, which moves the LO by up to 22 kHz, and a constant in every record makes up for that;
  `--iq-deviation` (default 4000 Hz, enough for M17) keeps that much of the records' ±19.2 kHz range free for the signal itself. For about **10 % of the frequencies**
  (the PLL word's low byte close to its ends) that does not suffice and the signal comes out a few kHz off; the tool says so and tells where the signal really is.
  Change `-f` by a few kHz, or tune your receiver to the frequency it names. `--ppm` and `--thermal` work as for the other modes.
* Silence in the input (zeros) holds the last frequency; the carrier stays on until the file ends.
* The measured quality of the chain (host and the chip's quantisation, model of the firmware): symbols of a 4800 symbol/s 4FSK signal with RRC filtering come out
  without error, and the error inside 4 kHz is about 45 dB below the signal.
* **On the air** (M17 at 2345 MHz, a PlutoSDR as the receiver, one board): the receive chain of pluto-tx decodes the link setup frames and the voice, also at the end of a
  120 s transmission. The occupied bandwidth is 9.1 kHz (99 %). **Outside the channel the transmitter is not clean:** the 9 kHz windows next to the channel are 37 dB (±12.5 kHz) and
  46 dB (±25 kHz) below the channel power, where the ideal signal has 48 and 90 dB; further out the floor stays at -53 to -58 dBc up to ±200 kHz. Lines at the update rate are small (-68 to
  -73 dBc at ±40 kHz). Harmonics were not measured. **The carrier drifts** (1.5 kHz down in 106 s, with `--thermal` on); an M17 receiver follows that, a narrow filter may not.
  Details and the setup: [docs/research/PLAN-M17.md](research/PLAN-M17.md), section 10.
* **Latency:** the carrier comes on only when the chip's ring holds 4000 records (100 ms); the first 100 ms of the signal wait in it. Ending a transmission takes as long as the
  ring needs to play out (about 125 ms).
* There is **no call sign added**: an M17 signal carries its own in the link setup frame (`--src` of the script); put it in whatever else you send, as the rules of your licence say.

## IQ with amplitude (`--linear`, experimental)

`-m iq --linear` sends the input **as it is**, amplitude and phase: the host brings it to 100 000 samples a second and the chip plays it through its I/Q playback
engine (how: [internals.md](internals.md#iq-sessions---linear)). Whatever another program can produce as a complex baseband a few kHz wide can be sent this way.

```sh
espdr-tx -f 2350 -m iq --linear -i signal.cf32 --iq-rate 96000 --power -6            # a file, centred on -f
some-iq-source | espdr-tx -f 2350 -m iq --linear -i - --iq-rate 48000                # a pipe
```

* `--iq-rate` from 8000 samples a second. The signal can use about ±40 kHz around `-f`. Full scale of the input (magnitude 1) is `--power 0`; `-40` to `0` dB.
  At `-6` dB the intermodulation is lower than at `0` (table below). Samples above full scale are limited in magnitude and counted.
* `-f` must be 2320.05 to 2449.95 MHz; the firmware enforces it. `--iq-deviation`, `--drift`, `--deviation`, `--carrier` do not apply.
* **Calibrate your board.** Without correction the mixer's image is only about **30 dB** below the signal, inside your own channel or next to it, on the other side of
  the carrier. `--iq-correct GAIN PHASE` and `--dc-correct I Q` cancel image and carrier leak. The values belong to one board; `scripts/iq_cal.py` measures them over
  the air with a PlutoSDR as the receiver and prints the options (it transmits seven tones of 2 s). On the tested board: `--iq-correct -0.0235 -0.0603`.

  ```sh
  PYTHONPATH=/usr/lib/python3/dist-packages .venv/bin/python scripts/iq_cal.py --ppm 1.0      # from a source tree; needs libiio's Python bindings
  ```
* **The carrier drifts** more than in the polar mode: 2 kHz in the first 16 s from a cold start. With a thermal model file (see below) the change *during* a
  transmission is cancelled to within some tens of Hz from a cold start; after a short pause (2 to 15 s) it can reach **500 Hz**. The **starting frequency** is not
  corrected: it follows the board's temperature, so `--ppm` is right at one temperature only (seen: -290 to +650 Hz with the chip between 35 and about 45 C). A receiver
  needs automatic frequency control, or tuning by hand; narrow modes such as PSK31 do not decode without. The tool remembers in
  `~/.config/espdr/iq-heat-<board>.json` how warm the last transmission left the chip.
* There is **no call sign added**.

Measured with a PlutoSDR a short distance away, one board, 2350 MHz, image and leak corrected:

| | |
|---|---|
| Two tones 700 + 1700 Hz, `--power -6` | third-order intermodulation -57 to -59 dBc, fifth-order -64 to -72 dBc, image -68 dBc or better |
| Two tones, `--power 0` | third-order -50 dBc, fifth-order -55 dBc, image -48 to -52 dBc |
| Carrier leak | -29 to -65 dBc, different from one transmission to the next |
| Other lines (single tone) | -51 dBc or weaker within ±800 kHz; nothing above -48 dBc from 2300 to 2500 MHz outside it (lines near 2426 MHz at that level are probably Bluetooth, not verified); second harmonic below -45 dBc, third not measured |
| Power 5 to 45 kHz from the carrier, all together (in the recording, receiver noise included) | about -40 dB for constant-level signals (RTTY, PSK31), -31 dB for SSB speech (low average level) |
| Data stream | no underrun, no late bank; between two banks of 409.6 us the signal has a hole of 350 ns |
| Stop | Ctrl-C: signal gone within 0.1 s. Tool killed: samples stop at once, the carrier leak (-40 dB) stays for 0.4 s |

Signals made by [pluto-tx](https://github.com/jochenhammes/pluto-tx), about 10 s each, sent with `--linear` and received with the PlutoSDR, decoded with pluto-tx's own
receivers. "Followed" means that the recording was corrected afterwards for the drift measured against the sent file, which is what an ideal automatic frequency
control would do:

| Mode | The sent file itself | Received, tuned once | Received, drift followed |
|---|---|---|---|
| RTTY 45.45 | complete text | complete text | complete text |
| PSK31 | complete text | garbled | complete text |
| FreeDV 2020 | 53 of 55 frames in sync | 43 of 61 | 52 of 56 |
| RADE V1 | 80 of 83 frames, 34.5 dB | 64 of 83, 16.6 dB | 76 of 83, 30.3 dB |
| SSB speech | | waveform error -11 to -13 dB (not listened to) | |

## Thermal drift (`--thermal`)

The board warms up while it transmits: the chip's own temperature sensor goes from room temperature or its idle 42 C to 57 C within a few minutes, and the frequency of the crystal and of the
chip's PLL changes with it by more than a RTTY decoder can follow (half the shift, 85 Hz) and more than an SSB receiver tolerates. Without a correction the carrier moved, on the first board,
**+230 Hz in 15 s, +730 to +860 Hz in 45 s, +1800 to +2050 Hz in 120 s and +2080 Hz in 150 s** (starting at 47 to 50 C), and **8 kHz** over 150 s from a cold start at 20 C.

`--thermal sensor` reads the chip's temperature before the transmission (`TX_OP_TEMP`), predicts the frequency error from that and the time since the start with a model, and adds the opposite to the frequency
field of every record. It works for all modes. The model (`espdr.thermal`): a crystal curve around a turning point `t0` (`k` Hz per degree squared, `k3` per degree cubed), the chip heating towards 58 C
with a time constant of 137 s (confirmed by the sensor on both boards: 51.9 C predicted, 51.8 C read after 240 s from 23 C), and a faster rise at the switch-on that the sensor does not show (`early_hz`, `early_tau`).

**The numbers belong to the board.** Two boards of the same make were measured, and their crystals differ:

| | board 1 | board 2 |
|---|---|---|
| turning point `t0` | 47.1 C | 41 C |
| curvature `k` | 19.5 Hz/C^2 | 21.2 Hz/C^2 |
| fast rise at the start (`early_hz`, `early_tau`) | 1100 Hz, 67 s | 3100 Hz, 5 s |
| crystal error (`--ppm`) | +5.4 ppm | +5.4 ppm |
| uncorrected: change over 45 s, 120 s (start 47 to 50 C) | +730 to +860 Hz, +1800 to +2050 Hz | +2700 to +2800 Hz, +4400 Hz |
| fastest rate, uncorrected | 20 to 38 Hz/s | 160 to 200 Hz/s |

With each board's own model the change over the transmission fell to **+27 to +66 Hz at 45 s and 120 s and +396 Hz at the worst (RTTY, 120 s)** on board 1 (SSB 150 s from 47 C: +2077 -> +162 Hz; cold start
from 20 C, 240 s: -7.9 kHz uncorrected), and to **+107 and +127 Hz at 45 s, -323 Hz at 120 s** on board 2 (uncorrected +2775, +2668, +4393 Hz); the fastest rate fell to 4 to 14 Hz/s on board 1 and 30 Hz/s on board 2.
Board 1's model on board 2 helped little (45 s: +2668 -> +2041 Hz). From a cold start (20 to 23 C) the correction cut the excursion on board 2 from 4.6 kHz to 1.2 kHz; the first 10 s are then off by about 1 kHz
(the fast rise is smaller after a long rest than after a short pause, and the model has one value). Board 1's figures come from a second session with the model that had been fitted to the first one; board 2's from a validation run after its model was fitted to an earlier run on the same day.

`--thermal` has four settings: `off`; `sensor`; `nominal` (no sensor reading: assume the idle temperature); and **`auto`, the default: `sensor` if the board has a model file, `off` otherwise.** The file is
`thermal-SERIAL.json` in the configuration directory (`~/.config/espdr/`), SERIAL being the serial number of the board's USB-UART bridge (`espdr-tx -v` names the file it looked for), or `thermal.json` for a single board; `--thermal-model FILE` names one explicitly. Without a file nothing is changed in the signal. With several boards attached name the board's
bridge with `--bridge-port`. A model file is a JSON with the names of `espdr.thermal.DEFAULT`; the numbers of the two boards above are in `scripts/drift/models/`.

**Making a model for your board** takes about 40 minutes and a PlutoSDR (or another receiver that records the carrier): `scripts/drift/ab_series.py` transmits an SSB tone and RTTY at 2350 MHz in several lengths
without and with the correction and records the carrier, `scripts/drift/ab_analyse.py` tabulates it and `scripts/drift/fit_thermal.py` fits the numbers (with `--per-run-offset`, `--skip` and `--fixed` for
awkward data). Include a cold start (a board that rested for 20 minutes, a 240 s run) because the curve is steepest there. Set `--ppm` again with the correction on (the carrier then sits 0.3 to 0.5 ppm lower
than with the setting from a cold board).

**Limits.** The frequency after the start still depends on the history of the board (a restart after a short pause begins 1 kHz lower than after a long rest on board 2); this is not in the model.
Transmissions longer than 240 s were not measured (the model flattens out). The measurements use one PlutoSDR as the referee, whose own drift is in all the numbers. Two boards are a small sample.
On a board that was still warm from repeated transmissions the model of board 2 (this was that board) corrected too much (2026-12-31, the same with `v1.0.0-rc4` and
`rc5`): over 8 s the carrier moved 1.0 to 1.5 kHz down with the correction and 0.7 to 1.4 kHz up without it. With `--thermal off` you can compare.
The research notes ([FREQUENCY-DRIFT.md](research/FREQUENCY-DRIFT.md)) hold the raw series.

## Power

`--power DB` is relative to the strongest setting: `0` (default) to `-17.9`. The amplitude control of the chip covers 18 dB in steps of 0.28 dB, and
SSB uses that range for its envelope. A weaker setting moves the whole range, so **it leaves SSB less amplitude range** (at `-12 dB`
only 6 dB remain) and costs quality; the tool tells you. FM has constant amplitude and loses nothing. Lower the output with an attenuator, not
with `--power`, if you need much less. The level varies by a few dB from run to run and drifts by about 3 dB in 20 s as the transmitter warms up
(carrier and voice scale together, which does not hurt SSB).

## Audio sources

| Source | Command |
|---|---|
| WAV file | `-i speech.wav` (16-bit PCM or 32-bit float; any rate, mono or stereo; `--loop` repeats it) |
| WAV stream on a pipe | `ffmpeg -i music.mp3 -f wav - \| espdr-tx -f 2350 -i -` |
| raw samples on a pipe | `arecord -f S16_LE -r 16000 -c 1 \| espdr-tx -f 2350 -i - --rate 16000` (`--channels`, `--format s16le\|f32le\|u8`) |
| sound card | `-i soundcard` (default input) or `-i soundcard:3` / `-i soundcard:name`; `--list-devices` shows the inputs |
| test tone | `--test-tone 1000` |

While transmitting, a progress line shows the time on air, the **audio input level**, the buffer in the chip (it should stay near 200 ms for a
file and 100 to 150 ms live), and counters for underruns and late updates. A warning appears if almost no audio arrives, which usually means a
muted microphone or the wrong input. A sound card's clock differs slightly from the chip's; the tool follows it by resampling a few ppm.

## Measured

| | |
|---|---|
| Carrier | stable to ±12 Hz over 5 s and ±15 Hz over 20 s (the first seconds are cancelled in the firmware: the board's frequency falls by 194 Hz in the first 5 s as it warms up); over minutes it drifts by up to 2 kHz from a warm start and 8 kHz from a cold one, see "Thermal drift" above |
| Data stream | 40 000 records per second, buffer steady at 190 ms for a file, 120 to 140 ms from a sound card; no underrun or late update in the tests (5 s to 30 s, file, pipes, sound card) |
| Frequencies | 2320.0, 2350.0, 2385.0, 2400.1234, 2449.9 MHz all came out where the tool said (plus the same +12.4 to +13.2 kHz of crystal error); near a PLL byte boundary the tool moves the carrier by up to 22 kHz and says so |
| Stop | the tool killed mid-transmission: carrier off 0.54 s later (buffer 190 ms plus the 500 ms watchdog) |
| FM voice | a 5.3 s recording sent, deviation 2073 Hz at the 99th percentile (2087 Hz in the input), understood |
| SSB voice | 20 s looped, understood; two-tone figures above |
| RTTY spectrum | 45.45 baud, 170 Hz shift, PlutoSDR 50 cm away: 99 % of the power within ±234 Hz of the strongest tone, the line 67 dB above the receiver noise. The quantisation of the PLL steps leaves a pedestal around the tones: -69 dBc/Hz 1 to 2 kHz from the line, -74 at 2 to 5, -79 at 5 to 10, -83 at 10 to 20, -91 at 20 to 50, -93 at 50 to 100 kHz (all 1 to 100 kHz together: -29 dB against the tones; -22 dB at 100 baud with 850 Hz shift). `--edge 0` and `--edge 0.2` gave the same spectrum |
| RTTY decoded | Our own decoder read the PlutoSDR recordings without an error: 45.45 baud / 170 Hz, 50 baud / 170 Hz reversed, 75 baud / 425 Hz, 100 baud / 850 Hz, with letters, figures and punctuation. The RTTY receiver of pluto-tx (`pluto-cli rx ssb --digimode rtty`, live, PlutoSDR) decoded the transmissions too: the whole text at 75 baud / 425 Hz, and the text after the first two to three seconds at 45.45 baud / 170 Hz, also reversed (`--reverse` here, `--rtty-reverse` there). Its AFC needs those seconds to lock; the recordings fed through its receive chain with the filter centred on the signal decoded without errors, and the chain fails when the centre is 80 Hz off (half the shift) |
| RTTY measuring | the tools that made these measurements are in the repository: `scripts/rtty_pluto_check.py` records a transmission with a PlutoSDR and reports the tones (the distance of the two was 170.4 Hz for 171.6 Hz in the records, the frequency noise inside the tones 56 Hz rms), the decoded text and the spectrum; it can also run the recording through the receive chain of pluto-tx. It transmits |
| RTTY frequency | after `--ppm` was set the tones were within a few tens of Hz of the wanted ones; the board's frequency kept sinking by 30 to 40 Hz per minute during the first ten minutes of repeated transmissions (it warms up), so set `--ppm` after a warm-up |

## Limits

* One board, one host. Frequencies 2320 to 2450 MHz only.
* Not calibrated, harmonics not measured, no output filter: do not use it near sensitive services, and keep it short and low.
* The PLL steps are 458 Hz, so FM and SSB are quantised in frequency; error feedback pushes the error out of the voice band (SINAD about 19 to 31 dB
  in the voice band, which is why it sounds like a plain NBFM or SSB radio and not like a broadcast).
* The transmitter image and the receiver image are separate; the tools switch them in a few seconds.
* With a very weak `--power` SSB loses amplitude range; with `--carrier 0` the envelope passes through zero and the 18 dB range cannot follow it
  exactly (the intermodulation figures above include that).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Permission denied` on `/dev/ttyACM...` | Your user may not open the serial port: `sudo usermod -aG dialout $USER`, then log out and in. |
| *no USB-UART bridge found, so the firmware cannot be loaded* | Only the native port is connected. Plug in the second USB port as well, or load by hand (hold BOOT, tap RESET) with `--native`. |
| *several USB-UART bridges found* | Name the board's with `--bridge-port /dev/ttyUSB0`. |
| SSB sounds like noise | The USB dial is not on the carrier (see *Tuning*), or the demodulator is LSB, or the audio level is too low: watch the input level in the progress line. |
| *almost no audio arrives* | Wrong or muted input. `espdr-tx --list-devices`, then `-i soundcard:NUMBER`. A laptop microphone is quiet (the progress line showed -36 to -58 dBFS while speaking); the speech AGC raises that, `--gain 10` raises it further. |
| *the chip does not take data any more* | The chip ended the transmission (watchdog, limit) or the cable was disturbed. Run again. |
| *the PLL did not lock at this frequency* | Rare inside 2320 to 2450 MHz on the tested board. Try 1 kHz away, or replug the board. |
| underruns | The computer could not keep up (a slow sound card driver or a busy USB hub). Use `-q` and a direct USB port. |
