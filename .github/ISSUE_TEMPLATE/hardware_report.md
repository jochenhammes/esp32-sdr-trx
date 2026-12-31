---
name: Board / hardware report
about: Tell us what you tried the tools on, whether it worked or not
title: "[hardware] <board> on <OS>"
labels: hardware report
---

**Board** (name, ESP32-S3 or ESP32-C3 module, number of USB ports, USB-UART bridge chip):

**Host** (OS, kernel, Python version, USB port type / hub):

**Release or commit used:**

**Result** (loaded? `bench` MB/s? a run of 60 s? SDR++ via the bridge? transmitting, received with what?):

**Output of** (the last two: ESP32-S3, with the receiver firmware loaded by `espdr-rx` and `espdr-rx` stopped again)

```
lsusb | grep -iE "303a|1a86|10c4|0403"
~/.local/share/esp32-sdr-trx/venv/bin/python -m espdr.nb bench --seconds 5
~/.local/share/esp32-sdr-trx/venv/bin/python -m espdr.nb dspbench
```

**Anything odd** (spurs, wrong frequency, resets, ports that changed):
