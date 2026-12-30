"""I/Q with its amplitude through the chip's playback engine (`espdr-tx -m iq --linear`, TX_OP_IQ_BEGIN; firmware/src/iq_stream.c).

The host brings the complex baseband to 100 000 samples a second, scales it to DAC units, cancels the carrier's drift and corrects
the mixer's image and carrier leak; the chip interpolates to 40 Msps and plays it without gaps. Session, records and flow control
are those of the transmitter's protocol (`txlink.Session.configure_iq`, `begin_iq`, `stream`)."""
import json
import math

from . import dsp, txlink

HOST_RATE = 100_000           # records per second (TX_IQ_RATE)
EDGE_HZ = HOST_RATE // 2      # how far the signal can reach from the LO: what the LO keeps away from the band edges
TARGET_FILL = 6000            # records the chip's ring (8192) is kept at: 60 ms
FULL_PEAK = 200               # I/Q amplitude of full scale input at 0 dB: the DAC is linear up to here and clips above 250 (of 511)


def tune(freq_hz, ppm=0.0):
    """Where the LO goes for a signal at `freq_hz`: the PLL word nearest to it (crystal corrected) and what the samples have to add.
    Returns (lo_hz to give the chip, the LO it really transmits, offset of the wanted frequency from it: at most about 230 Hz)."""
    scale = 1.0 + ppm * 1e-6
    word = txlink.lo_word(int(round(freq_hz / scale)))
    lo_hz = int(round(txlink.word_hz(word) / 100.0)) * 100
    while txlink.lo_word(lo_hz) != word:
        lo_hz += 100 if txlink.lo_word(lo_hz) < word else -100
    actual = txlink.word_hz(word) * scale
    return lo_hz, actual, freq_hz - actual


class Drift:
    """The carrier's drift, as the frequency to add to the samples: the thermal model (espdr.thermal.Thermal) with this path's own
    switch-on rise. That rise is still partly there when the last transmission ended a short while ago, so `state` names a file that
    remembers it between runs: give the file, call the object in playing order, and call save() after the transmission."""

    def __init__(self, thermal, state=None, now=None):
        import time
        self.thermal, self.state = thermal, state
        p = dict(thermal.p, early_hz=thermal.p["iq_early_hz"], early_lag=thermal.p["iq_early_lag"], early_cold_c=0.0)
        self.start = 0.0
        if state:
            try:
                with open(state) as f:
                    last = json.load(f)
                gap = max(0.0, (time.time() if now is None else now) - float(last["end"]))
                self.start = min(p["early_hz"], max(0.0, float(last["rise"]))) * math.exp(-gap / p["iq_cool_tau"])
            except (OSError, ValueError, KeyError, TypeError):
                pass                                        # no memory: a cold start
        thermal.p = dict(p, early_start=self.start)

    def __call__(self, n):
        hz = self.thermal.correction_hz(n)
        self.thermal.n += n
        return hz

    def rise(self):
        """What the switch-on rise has reached after the samples so far, in Hz at 2350 MHz."""
        p, t = self.thermal.p, self.thermal.n / self.thermal.rate
        lag, full = p["early_lag"], p["early_hz"]
        return full - (full - self.start) * (1.0 + t / lag) * math.exp(-t / lag)

    def save(self, now=None):
        import time
        if self.state:
            try:
                with open(self.state, "w") as f:
                    json.dump({"end": time.time() if now is None else now, "rise": round(self.rise(), 1)}, f)
            except OSError:
                pass


class Shaper:
    """Complex baseband (full scale 1) at any rate -> records for the chip.

    `iq_gain` and `iq_phase` correct the mixer's image: Q' = (1 + iq_gain) Q + iq_phase I. `dc` (I, Q in DAC units) cancels the
    carrier leak. Both belong to the board. `drift` (a Drift) is added to the frequency."""

    def __init__(self, rate_in, power_db=0.0, offset_hz=0.0, iq_gain=0.0, iq_phase=0.0, dc=(0.0, 0.0), drift=None):
        self.set_power(power_db)
        self.res = dsp.Resampler(rate_in, HOST_RATE) if rate_in != HOST_RATE else None
        self.offset_hz, self.drift = offset_hz, drift
        self.phase = 0.0
        self.iq_gain, self.iq_phase, self.dc = iq_gain, iq_phase, dc
        self.clipped = 0

    def set_power(self, power_db):
        """-40 .. 0 dB against full scale; takes effect with the next block, also during a session."""
        if not -40.0 <= power_db <= 0.0:
            raise ValueError("the power must be -40 .. 0 dB")
        self.peak = FULL_PEAK * 10 ** (power_db / 20.0)

    def process(self, x):
        import numpy as np
        y = np.asarray(x, dtype=np.complex128)
        if self.res is not None:
            y = self.res.process(y)
        if not len(y):
            return np.zeros(0, np.uint32)
        mag = np.abs(y)
        over = mag > 1.0
        if over.any():                                   # limit the envelope, not I and Q apart: that would turn the phase
            self.clipped += int(over.sum())
            y = np.where(over, y / np.maximum(mag, 1e-12), y)
        hz = np.full(len(y), float(self.offset_hz))
        if self.drift is not None:
            hz += self.drift(len(y))
        turn = 2 * math.pi / HOST_RATE * np.cumsum(hz)
        y = y * np.exp(1j * (self.phase + turn))
        self.phase = (self.phase + turn[-1]) % (2 * math.pi)
        i = self.peak * y.real
        q = self.peak * y.imag
        q = (1.0 + self.iq_gain) * q + self.iq_phase * i
        i = np.clip(np.round((i + self.dc[0]) * 64.0), -32000, 32000).astype(np.int32)
        q = np.clip(np.round((q + self.dc[1]) * 64.0), -32000, 32000).astype(np.int32) & ~1   # bit 16 of a record stays clear: the end record sets it
        return (i & 0xFFFF).astype(np.uint32) | ((q & 0xFFFF).astype(np.uint32) << 16)
