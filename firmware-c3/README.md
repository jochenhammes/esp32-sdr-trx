# ESP32-C3 transmitter (experimental)

FM, SSB, RTTY and I/Q (also with amplitude, `-m iq --linear`) on an ESP32-C3 board with the ordinary `espdr-tx`. No receiver. Transmitting takes an amateur radio licence; see
[the transmitter guide](../docs/transmitter.md) first, and [docs/research/C3-TX.md](../docs/research/C3-TX.md) for what was measured
(in particular the frequency drift, and the model file that corrects part of it).

A package with the image (a release from `v1.0.0-rc5` on) needs nothing to be built: `espdr-tx` finds the C3 and writes the image into its **flash**,
replacing what was there, and again when the board carries an older version or with `--reload`. If there is no `esptool` on the computer, it is
downloaded on first use into the user's data directory (`~/.local/share/espdr`; this needs a network once). With an S3 plugged in as well, name the
board with `--port`.

To build it yourself, with ESP-IDF v5.5.5 (`./install.sh esp32c3`, `. export.sh`):

```sh
idf.py build
idf.py -p /dev/ttyACM0 flash        # overwrites what is in the board's flash
espdr-tx -f 2350 -m usb -i speech.wav
```

`espdr-tx` run from the source tree uses `build/` in this folder in the same way, so it replaces an older firmware by itself.

A `sdkconfig` left from an earlier build must be deleted first: the I/Q sessions need the settings of `sdkconfig.defaults` (they are refused
if the memory layout does not allow them). `idf.py -B build-probe -DC3_PROBE=1 build` makes the research build with register access
([main/probe.h](main/probe.h)).

Licence: the image as a whole is GPL-3.0-or-later (`main/iq_stream_c3.c`, after NoModem by Jonathan Muller); the other files here are 0BSD.
