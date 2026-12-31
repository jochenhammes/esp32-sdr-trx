**New in v1.1.0: the first ESP32** (the chip of 2016, one USB cable through its USB-UART bridge) transmits and receives. It receives narrow (62.5 ksps,
±22 kHz, about 2.17 to 2.72 GHz) and transmits FM, SSB, RTTY and constant-envelope I/Q; no `--linear`, no drift correction. The firmware is loaded into
RAM, the flash is not touched. [What it does and how well](https://github.com/jochenhammes/esp32-sdr-trx/blob/main/docs/research/ESP32.md).

**esp32-sdr-trx** turns one ESP32-S3 dev board into a software-defined transceiver for 13 cm: an `rtl_tcp` receiver for SDR++ (1.84 to 2.79 GHz, 250 or 333 ksps, no FPGA) and an
experimental FM/SSB voice, RTTY and I/Q transmitter (2320 to 2450 MHz). Built on [eSpDR](https://github.com/h0m3us3r/eSpDR) by h0m3us3r.

An **ESP32-C3** board (C3 Super Mini) can transmit too, experimentally (no receiver). `espdr-tx` writes `esp32-sdr-trx-c3.bin` into its **flash**,
replacing what was there, and downloads `esptool` on first use if the computer has none.
[What it does and how well](https://github.com/jochenhammes/esp32-sdr-trx/blob/main/docs/research/C3-TX.md).

## Install (Linux, Python 3.10+)

Download the wheel and `install-linux.sh` below, then:

```sh
chmod +x install-linux.sh
./install-linux.sh esp32_sdr_trx-*.whl --audio       # --audio: a sound card as a transmit source
espdr-rx                                              # receiver: rtl_tcp server on 127.0.0.1:1234 for SDR++
espdr-tx --accept-licence -f 2350 -m usb -i soundcard # transmitter: read docs/transmitter.md first
```

The wheel contains the firmware images and the tools load the right one into the board's RAM by themselves. Step by step, including the virtual environment and the
udev rule: [docs/install.md](https://github.com/jochenhammes/esp32-sdr-trx/blob/main/docs/install.md). `esp32-sdr-trx-rx.bin`, `esp32-sdr-trx-tx.bin` (both ESP32-S3), `esp32-sdr-trx-c3.bin` and `esp32-sdr-trx-esp32.bin` are the bare images,
`SHA256SUMS` lists everything.

## Licences

The host tools and most of the source are 0BSD. The **transmitter images (S3 and C3) are GPL-3.0-or-later** (they contain `iq_stream.c` or its port), and all images contain Espressif
code under Apache-2.0: see `NOTICE` and the licence texts below. The complete source of the images is this release's tag (the *Source code* archives below); it
builds with ESP-IDF v5.5.5, `make -C firmware images` (the C3's: `idf.py -C firmware-c3 build`, the ESP32's: `idf.py -C firmware-esp32 build`).

## Tested

One board of each kind, all by the author, one Linux host, a PlutoSDR and a HackRF as test equipment.

* **ESP32-S3** (a generic ESP32-S3-WROOM-1 dev board with two USB-C ports). Receiver, checked again with this version's package: a PlutoSDR tone through
  rtl_tcp at 250 and 333 ksps, client rates up to 2.4 MS/s, retuning and gain, no lost blocks. SDR++ over the bridge and 120 s runs without lost samples were
  tested with earlier candidates. Transmitter: last tested on the board with `v1.0.0-rc5`, its firmware is unchanged. FM and SSB voice from a WAV file, a pipe
  and a sound card (20 to 30 s without an underrun), five frequencies over the band, the carrier stops 0.54 s after the host disappears, crystal correction
  with `--ppm`. Two tones with the carrier suppressed: unwanted sideband 43 to 53 dB and third-order intermodulation 26 to 40 dB below the wanted tones.
  All numbers: `docs/research/TX-RESEARCH.md`. I/Q (`--linear`, experimental): RTTY, PSK31, FreeDV and RADE signals made by pluto-tx received with a
  PlutoSDR; the carrier can sit some hundred Hz off, so narrow modes need a receiver that follows it. Numbers: `docs/transmitter.md`.
* **ESP32** (ESP32-D0WD-V3 with a CH340): reception with a test rtl_tcp client, not with SDR++. Numbers: `docs/research/ESP32.md`.
* **ESP32-C3** (C3 Super Mini): transmitter as in `v1.0.0-rc5`. Numbers: `docs/research/C3-TX.md`.

## Read before you transmit

Transmitting takes an **amateur radio licence**. The firmware only sends in 2320 to 2450 MHz. The power is **not calibrated** (an estimate: microwatts at the antenna of a plain dev board), harmonics and
spurious emissions were **not measured**, and the frequency is only as good as the board's crystal (use `--ppm`). Windows and macOS are untested. Much of the code and the documentation was written
with Claude (Anthropic) as the coding assistant; every number in the documentation was measured.
