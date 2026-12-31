---
name: Bug report
about: Something in the tools, the firmware or the bridge does not work
title: ""
labels: bug
---

**What you did** (the exact commands):

**What you expected, and what happened** (error text in full):

**Setup**

* Board (ESP32-S3 or ESP32-C3) and USB-UART bridge:
* Host OS and Python version:
* Release or commit:
* Image: prebuilt release / built yourself (ESP-IDF version):

**Output** of the failing command with `-v` added. For the receiver also
`~/.local/share/esp32-sdr-trx/venv/bin/python -m espdr.nb run --freq 2412e6 --seconds 5 -o /dev/null` with the receiver firmware loaded (the lines
about `worst unit service time` and any `WARNING` or `RUN FAILED`):
