# Research code, archived

A snapshot of the code of the former branches `research/iq-tx` and `feature/iq-stream` that is not part of the product, kept for further development. Nothing here
is built, installed or tested by CI. It was written against `main` at commit `26e106e`; the product has moved on since. **The scripts that transmit need a licence
that covers the frequency.**

| Path | What it is |
|---|---|
| `src/espdr/lora_phy.py`, `tests/test_lora.py` | LoRa PHY in numpy (all SF, any bandwidth) and its tests |
| `scripts/lora_iq/` | LoRa experiments: whole frames from one buffer, symbol by symbol, through the polar path; reception with the ESP32 |
| `research-changes.patch` | the changes to files that exist in `main`: `espdr-tx -m lora`, the wider offset range (`TX_OP_RANGE`), the research operations of the firmware (`ESPDR_IQTEST`: load, peek, poke, key), documentation |
| `firmware/protocol/iqtest.h`, `firmware/src/iq_ring.c` | research operations; ring experiments (GPL-3.0-or-later, licence text in `firmware/LICENSE.GPL-3.0`) |
| `scripts/iqtest.py`, `scripts/iqring.py` | drive the research firmware: engine reproduction, ring checks, spur search |
| `scripts/iqmake.py`, `iqcheck.py`, `iqair.py` | pluto-tx signals as files, transmit and record, compare and decode (need [pluto-tx](https://github.com/jochenhammes/pluto-tx) and `scripts/_plutotx.py`). `iqcheck.py` looks for the frequency offset only within 500 Hz: widen `near` if the board is further off |
| `src/espdr/iqengine.py`, `tests/test_iqengine.py` | the research version of the host side, which `iqring.py` and `iqair.py` expect |
| `scripts/drift/` | carrier drift against time and temperature (series, analysis) |

## Getting a runnable tree

The simplest way is the tag, which holds the same state with its history:

```sh
git switch --detach research-iq-lora
```

From these files alone (checked: this gives the tree of the tag, apart from `docs/research/`):

```sh
repo=$PWD; mkdir ../research-tree
git archive 26e106e | tar -x -C ../research-tree
tar -C docs/research/archive --exclude=README.md --exclude=research-changes.patch -c . | tar -x -C ../research-tree
cd ../research-tree && git apply "$repo/docs/research/archive/research-changes.patch"
```

The research firmware: `make -C firmware TX=1 IQTEST=1 NARROWBAND=1 IDF_PATH=... ESPTOOL="python -m esptool"` (ESP-IDF v5.5).
