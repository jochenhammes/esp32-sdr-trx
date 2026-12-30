# ESP32-C3 transmitter (experimental)

FM, SSB and RTTY on an ESP32-C3 board with the ordinary `espdr-tx`. No receiver. Transmitting takes an amateur radio licence; see
[the transmitter guide](../docs/transmitter.md) first, and [docs/research/C3-TX.md](../docs/research/C3-TX.md) for what was measured
(in particular the frequency drift, and the model file that corrects part of it).

With ESP-IDF v5.5.5 (`./install.sh esp32c3`, `. export.sh`):

```sh
idf.py build
idf.py -p /dev/ttyACM0 flash        # overwrites what is in the board's flash
espdr-tx -f 2350 -m usb -i speech.wav
```

The package's firmware images are for the ESP32-S3; `espdr-tx` sees that it talks to a C3 and leaves its firmware alone.
With an S3 plugged in as well, name the board with `--port`.
