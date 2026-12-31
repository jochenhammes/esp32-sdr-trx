# Research notes

Everything that was found out on the way to the transmitter, with the measurements and, in [archive/](archive/README.md), the research code. A result that is not
in one of these files was not measured. What the product does today is described in [the transmitter guide](../transmitter.md) and [internals](../internals.md).

The notes were written on the branches `research/iq-tx` and `feature/iq-stream`. Those branches are gone; their complete state, history included, is the tag
[`research-iq-lora`](https://github.com/jochenhammes/esp32-sdr-trx/tree/research-iq-lora). Where a note names a branch, or a file under `scripts/` or `firmware/`
that is not in `main`, look in [archive/](archive/README.md) or at that tag.

| Topic | State | Files |
|---|---|---|
| **I/Q transmit** through the chip's playback engine | **in the product** (`espdr-tx -m iq --linear`; calibration: `scripts/iq_cal.py`) | [IQ-TX-RING.md](IQ-TX-RING.md): the streaming solution and its measurements. [IQ-TX-PHASE-A.md](IQ-TX-PHASE-A.md): how the engine was made to radiate, TX filter registers, image, level, IM3, seam, phase noise. [DESIGN-IQ-TX.md](DESIGN-IQ-TX.md): the experiments that failed (refilling the bank being played, GDMA). [PLAN-IQ-TX.md](PLAN-IQ-TX.md), [PLAN-IQ-TX-B.md](PLAN-IQ-TX-B.md): the plans |
| **LoRa** at 13 cm | research only | [LORA-IQ.md](LORA-IQ.md): log. [PLAN-LORA-IQ.md](PLAN-LORA-IQ.md): plan |
| **Carrier drift** | partly corrected in the product (`--thermal`) | [FREQUENCY-DRIFT.md](FREQUENCY-DRIFT.md): against the chip temperature, with the series `drift-*.json` |
| **Polar transmitter** (FM, SSB, RTTY) | in the product | [TX-RESEARCH.md](TX-RESEARCH.md) |
| **ESP32-C3** transmitter | in the product, experimental | [C3-TX.md](C3-TX.md) |
| **ESP32** (the first one): transmitter and receiver | in the product, experimental | [ESP32.md](ESP32.md) |
| **M17** and constant-envelope IQ | in the product (`-m iq`) | [PLAN-M17.md](PLAN-M17.md) |
| **Registers** of the PHY libraries | static analysis, inferred | [REGISTER-MAP.md](REGISTER-MAP.md) |

## Results in short (all measured, board: ESP32-S3 dev kit QFN56 rev v0.2, LO 2350 MHz unless noted)

| Topic | Result |
|---|---|
| Does the engine radiate? | yes, **after keying the chain and clearing bit 18 of `0x60006040`**; tone at the commanded frequency, +69.6 dB over the noise (PlutoSDR), +61.6 dB (HackRF); sign of rotation, rate bit (halves every frequency), constant word (carrier), bank grant all as reported |
| Bandwidth | the default TX filter drops 28 dB at 20 MHz and 56 dB at 35 MHz; **analog block `0x67` registers 12/13 = 0** make it flat within +-3 dB to +-35 MHz |
| Image (opposite sideband) | 33 dB raw; **62 dB** after pre-correcting the samples with `Q' = 1.010 Q - 0.055 I` (board specific); `0x6000607C` has no effect |
| Level | the gain code `0x60006040[17:10]` does nothing for the engine; analog gain is in PBUS (5,1)/(5,3); linear up to a peak amplitude of about 200 of 511, clips above 250 |
| Intermodulation | IM3 better than 48 dBc below peak 200 (noise-limited), 26 dBc at 260 |
| Seam between re-triggers | pause 337 ns; counted as 27 extra samples in the tone phase it gives sidebands of -48 dBc; sharp and reproducible |
| Phase noise | about -80 dBc/Hz at 2 kHz, -90 dBc/Hz from 20 to 300 kHz, -100 dBc/Hz at 1 MHz (Pluto and ESP together, upper bound) |
| Refill the playing bank | **not usable**: CPU writes into the bank the engine reads are wrong in 4 to 12 % of the words (0 % with the engine idle), GDMA copies are wrong in 95 % and take 1 ms per buffer |
| Refill the other banks | writes are correct (0 wrong words); a ring over banks 0 to 2 plays without gaps, I/Q from the host at 100 ksps ([IQ-TX-RING.md](IQ-TX-RING.md)) |
| Crashes | granting bank 3 (`0x600C101C` bit 3) hangs the chip; the research firmware masks it |

## Open

* The carrier's starting frequency (it follows the temperature) and its drift after short pauses.
* A carrier leak that differs from one transmission to the next.
* A second board; absolute power; the harmonics.
* LoRa in the product; a LoRa receiver for long frames that follows the drift.
