# esp32-sdr-trx: a software-defined transceiver from one ESP32 board (ESP32-S3; the first ESP32 and the ESP32-C3 with less)

![SDR++ receiving the ESP32-S3's own single-sideband voice transmission, recorded with a HackRF](docs/images/esp32-SSB-transmit.png)

*SDR++ with a HackRF, USB demodulator, tuned to an ESP32-S3 that transmits single-sideband voice on 13 cm. The ESP32-S3 is the only
transmitter.*

Every ESP32-S3 has a 2.4 GHz Wi-Fi radio, and somewhere inside it is an I/Q stream and a test-tone generator that Espressif does not
document. This project uses both, on a plain dev board with no FPGA. (The figures below are the ESP32-S3's; the first ESP32 and the ESP32-C3 do
less, see [what you need](#1-what-you-need).)

* **Receive** (`espdr-rx`): 1.84 to 2.79 GHz, 250 or 333 ksps of 8-bit I/Q. The chip decimates its 16 Msps ADC stream itself; a bridge makes it an
  `rtl_tcp` server, so **SDR++**, GNU Radio and anything else that speaks `rtl_tcp` can use it.
* **Transmit** (`espdr-tx`): narrowband **FM** and **SSB (USB/LSB)** voice, **RTTY** and, experimentally, **any I/Q signal a few kHz wide** in the 13 cm amateur band (2320 to 2450 MHz), from a WAV file, a pipe,
  a sound card or a text, with a cancellation of the carrier's thermal drift once the board has a model file (`--thermal`, using the chip's temperature sensor). It is an *experiment* that works: the chip's carrier is steered in frequency and amplitude by software (polar modulation),
  which needs no sample buffers and can run for as long as you like. `-m iq --linear` uses the chip's I/Q playback engine instead (samples from SRAM, found by
  h0m3us3r; streaming method after [NoModem](https://github.com/jonathanmuller/NoModem)) and sends amplitude too: [how it performs](docs/transmitter.md#iq-with-amplitude---linear-experimental). Transmitting takes an amateur radio licence; read [the transmitter guide](docs/transmitter.md) first.

## Quick start (Linux)

### 1. What you need

* A board:

  | Board | Receive | Transmit | Cables |
  |---|---|---|---|
  | **ESP32-S3** with **two** USB ports | yes | yes | two (the second port, a USB-UART bridge, loads the firmware) |
  | **ESP32**, the first one (tested: D0WD-V3 with a CH340) | yes, narrow: ±22 kHz | yes, experimental | one |
  | **ESP32-C3** (tested: C3 Super Mini) | **no** | yes, experimental | one |

* Linux with Python 3.10 or newer (Windows and macOS are untested).
* For transmitting: **an amateur radio licence** that covers the frequency. Read [the transmitter guide](docs/transmitter.md#read-this-first) first.

### 2. Install

Download the two files `esp32_sdr_trx-X.Y.Z-py3-none-any.whl` and `install-linux.sh` of the newest release from the
[releases page](https://github.com/jochenhammes/esp32-sdr-trx/releases) (release candidates are marked *Pre-release*) into one folder, then:

```sh
sudo apt install python3-venv                   # Debian and Ubuntu
chmod +x install-linux.sh                       # downloads have no execute right yet
./install-linux.sh esp32_sdr_trx-*.whl --audio  # --audio: a sound card as a transmit source (also: sudo apt install libportaudio2)
sudo usermod -aG dialout $USER                  # access to the serial ports; then log out and in again
```

The script installs into an environment of its own, puts the commands `espdr-rx` and `espdr-tx` into `~/.local/bin` and asks whether to install a
udev rule (say yes: it keeps ModemManager away from the board). There is nothing to build: the firmware is in the package. Other ways to install,
and how to remove it: [docs/install.md](docs/install.md).

### 3. Receive (ESP32-S3; ESP32: step 6)

Connect **both** USB cables, then:

```sh
espdr-rx                    # loads the receiver into the board's RAM (about 8 s) and serves rtl_tcp on 127.0.0.1:1234
```

In SDR++ choose the source **RTL-TCP**, host `127.0.0.1`, port `1234`, and press play (1.84 to 2.79 GHz; about 200 kHz wide). Stop `espdr-rx` with
Ctrl-C. If signals appear a few kHz off, correct the board's crystal: `espdr-rx --ppm 5.5`. More: [receiver guide](docs/receiver.md).

### 4. Transmit (all three)

```sh
espdr-tx --accept-licence -f 2350 --test-tone 1000 --duration 5    # first test; --accept-licence is needed only once
espdr-tx -f 2350 -i speech.wav                                     # FM voice from a WAV file
espdr-tx -f 2350 -m usb -i soundcard                               # SSB from the sound card (-m lsb: lower sideband)
espdr-tx -f 2350 -m rtty --text "CQ CQ DE <your call sign> K"      # RTTY, 45.45 baud, 170 Hz shift
arecord -f S16_LE -r 16000 -c 1 | espdr-tx -f 2350 -i - --rate 16000    # raw samples from a pipe
```

`-f` is the frequency in MHz (2320 to 2450). Ctrl-C stops. `--power -6` sends 6 dB weaker, `--ppm` corrects the crystal (positive if the board
transmits too high), `--dry-run` shows the settings and sends nothing. **The tool adds no call sign.** All options: `espdr-tx -h`; modes, IQ input
(M17, PSK31, FreeDV) and tuning your receiver: [transmitter guide](docs/transmitter.md).

The tools switch the S3 between receiver and transmitter by themselves. Nothing is written to the S3's flash (unless you ask with
`espdr-rx --flash`): a reset brings back what was on the board before.

### 5. With an ESP32-C3

Connect its one cable and use the `espdr-tx` commands of step 4. The first time, the tool **writes the firmware into the C3's flash, replacing what
was there**. If the computer has no `esptool`, it downloads it (needs the internet once). It does not receive. Its carrier drifts more than the S3's;
what it does and how well: [docs/research/C3-TX.md](docs/research/C3-TX.md).

### 6. With an ESP32 (the first one)

Connect its one cable and use the `espdr-rx` and `espdr-tx` commands of steps 3 and 4. The tool loads the firmware into the board's RAM (about 3 s);
**the flash is not touched**, a reset brings back your program. It receives 62.5 ksps (±22 kHz: enough to listen to one FM or SSB signal, not to look
around), from about 2.17 to 2.72 GHz. It has no `--linear`. With other boards attached, name its port: `--port /dev/ttyUSB0`.
How well it does: [docs/research/ESP32.md](docs/research/ESP32.md).

### If something does not work

| Symptom | Fix |
|---|---|
| `espdr-rx: command not found` | `~/.local/bin` is not in your `PATH`: log out and in again, or call `~/.local/bin/espdr-rx` |
| `Permission denied` on `/dev/ttyACM...` or `/dev/ttyUSB...` | join the `dialout` group (step 2) and log in again |
| `no USB-UART bridge found` | S3: connect the second USB port too |
| `no native USB port (303a:1001) ...` | connect the board's native USB port |
| several boards attached | name the port: `--port` (S3 and C3: the native one; ESP32: its only one) and, for the S3, `--bridge-port` (UART bridge) |

More symptoms: [receiver](docs/receiver.md#troubleshooting) and [transmitter](docs/transmitter.md#troubleshooting) troubleshooting.

## ESP32-S3 at a glance

| | Receiver | Transmitter |
|---|---|---|
| Command | `espdr-rx` | `espdr-tx` |
| Range | 1.84 to 2.79 GHz | 2.32 to 2.45 GHz |
| Bandwidth | 250 ksps (±100 kHz) or 333 ksps (±133 kHz) | voice, 300 to 3000 Hz; RTTY 170 Hz shift |
| Modes | rtl_tcp server | FM (±2.5 kHz), USB, LSB, RTTY, IQ input with a constant envelope (M17, FSK); any IQ with `--linear` (PSK31, FreeDV, RADE) |
| Sources | the Wi-Fi front end | WAV file, `-` (pipe), sound card; RTTY: text or text file |
| Status | stable, one board tested | experimental, one board tested (thermal correction: two) |

The ESP32-C3 has the same transmit modes; its firmware is in the releases from `v1.0.0-rc5` on. The first ESP32 has them too and receives narrow;
its firmware is in the releases from `v1.1.0` on.

## Temperature correction for the transmitter (`--thermal`)

The board warms up while it sends, and its crystal moves the carrier with it: by up to some kHz within minutes, too much for RTTY and SSB. The tool
reads the chip's temperature, predicts the error with a model and adds the opposite to the signal. **The numbers belong to the board.** `--thermal auto`
(the default) corrects only if a model file for the board exists (`~/.config/espdr/thermal-<serial number of the USB-UART bridge>.json`); without one
the signal is not changed. With its own model the change of the frequency over a transmission fell from several kHz to some hundred Hz on the two S3
boards tested. How to measure a model (about 40 minutes and a PlutoSDR), the figures and the limits:
[transmitter guide, "Thermal drift"](docs/transmitter.md#thermal-drift---thermal) and [research notes](docs/research/FREQUENCY-DRIFT.md).

## Documentation

| | |
|---|---|
| [Installation](docs/install.md) | step by step: venv, execute rights, `pipx`, the udev rule, removal |
| [Receiver guide](docs/receiver.md) | requirements, first run, SDR++, GNU Radio, gain, frequency accuracy, limits, troubleshooting |
| [Transmitter guide](docs/transmitter.md) | **licence and safety**, modes, power, tuning your receiver, sources, measured performance, limits |
| [espdr-rx](docs/espdr-rx.md), [espdr-tx](docs/espdr-tx.md) | command line reference (also `-h`) |
| [ESP32-C3](docs/research/C3-TX.md), [its firmware](firmware-c3/README.md) | what the C3 does and how well, how to build it |
| [ESP32](docs/research/ESP32.md) | what the first ESP32 does and how well, and how it receives |
| [How it works](docs/internals.md) | the time budget, the decimator, the USB stream, the transmit protocol and polar modulation |
| [Research notes](docs/research/TX-RESEARCH.md) | how the transmitter was found out, with every measurement |
| [Research archive](docs/research/README.md) | I/Q playback engine, LoRa, carrier drift: every measurement and the research code |
| [Releasing](docs/releasing.md) | for maintainers |

## LoRa at 13 cm (research, not in the releases)

Experiments showed that this board can send LoRa in the amateur band; nothing of it is in `espdr-tx` or the releases. The log with all measurements and limits is
[docs/research/LORA-IQ.md](docs/research/LORA-IQ.md), the code is in the [research archive](docs/research/archive/README.md).

## 70 cm reception (tried, not usable)

In its 5/6 LO mode (below 2.21 GHz) the ESP32-S3 also receives at a fifth of the tuned frequency, which is 1/6 of the PLL: tuned to 2172.6 MHz, it
hears 434.52 MHz too. [esp32-multiband-sdr](https://github.com/kbeckmann/esp32-multiband-sdr) by kbeckmann uses this effect on the ESP32-C6 and reports
reception at 433 and 446 MHz. On the **one** S3 board tried here the effect is there, but **too weak to be useful**: over the same air path it was some
74 dB below direct reception at 2172 MHz (antennas and the board's 2.4 GHz matching included; the chip alone was not measured). A PlutoSDR at full
output with a whip, a short distance from the board, gave a line only 12 dB above the noise in about 23 Hz of bandwidth, so an FM signal of that
strength would be far below the noise. The normal reception around 2.17 GHz goes on at the same time, into the same baseband. The tools have no
support for it.

## Honest limits

* ESP32-C3: transmit only, tested on **one** C3 Super Mini. Its carrier drifts by some 5 kHz within a minute, about 0.6 kHz with a model of the board (longer or warmer transmissions: more); the carrier leak of `--linear` is only 27 to 39 dB down ([measurements](docs/research/C3-TX.md)).
* The first ESP32: tested on **one** board with a CH340. It receives only 62.5 ksps; its sensitivity is not measured. Its transmitter has no
  drift correction (about 0.6 kHz in 2 minutes) and no `--linear` ([measurements](docs/research/ESP32.md)).
* Tested on **one** board (a generic ESP32-S3-WROOM-1 dev board with two USB-C ports), one Linux host, a PlutoSDR and a HackRF as test equipment.
  Windows and macOS are untested. Reports from other boards are welcome (issue template *Board / hardware report*).
* The transmitter's power is **not calibrated** (an estimate: some microwatts at the antenna of a dev board), its harmonics and spurious
  emissions are **not measured**, and its frequency is only as good as the board's crystal (up to ±24 kHz; correct it with `--ppm`).
* Receiving: no calibrated levels, a spur at 2400.000 and 2440.000 MHz (the crystal's 60th and 61st harmonic), Wi-Fi-class sensitivity.

## Credits and licence

Built on [eSpDR](https://github.com/h0m3us3r/eSpDR) by h0m3us3r, who found how to read the ESP32-S3's undocumented radio dump path and wrote the
firmware around it; see [NOTICE](NOTICE). This project's additions (the on-chip decimator, USB stream, flash boot, the `rtl_tcp` bridge, the
transmitter, the tools and the documentation) were developed by Jochen Hammes with Claude (Anthropic) as the coding assistant. Every number in the
documentation was measured. Not affiliated with or endorsed by Espressif.

**Licences:** the source is Zero-Clause BSD ([LICENSE](LICENSE)) except `firmware/src/iq_stream.c` and its ESP32-C3 port `firmware-c3/main/iq_stream_c3.c`, which follow the stream mode of
[NoModem](https://github.com/jonathanmuller/NoModem) by Jonathan Muller and are GPL-3.0-or-later (as are two files of the research archive). The **transmitter images (S3 and C3) are therefore GPL-3.0-or-later** as a whole,
and all images contain Espressif code under Apache-2.0. Details and where the source of a release is: [NOTICE](NOTICE).
