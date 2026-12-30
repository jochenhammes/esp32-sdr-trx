"""scripts/iq_cal.py against a simulated board: a mixer with a known image and carrier leak behind the real Shaper."""
import importlib.util
from pathlib import Path

import numpy as np
import pytest

from espdr import iqengine

spec = importlib.util.spec_from_file_location("iq_cal", Path(__file__).resolve().parents[1] / "scripts" / "iq_cal.py")
iq_cal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iq_cal)


def test_the_calibration_finds_the_correction_of_a_simulated_board():
    signal = pytest.importorskip("scipy.signal")
    gain, phase, leak = 1.03, 0.055, 2.0 - 3.0j                       # the simulated mixer, DAC units
    offset = 120.0

    def measure(corr):
        shaper = iqengine.Shaper(iqengine.HOST_RATE, -6.0, offset, *corr["iq"], dc=tuple(corr["dc"]))
        t = np.arange(120_000) / iqengine.HOST_RATE
        rec = shaper.process(np.exp(2j * np.pi * iq_cal.TONE_HZ * t))
        i = (rec & 0xFFFF).astype(np.uint16).view(np.int16) / 64.0
        q = (rec >> 16).astype(np.uint16).view(np.int16) / 64.0
        air = i + 1j * gain * (q * np.cos(phase) + i * np.sin(phase)) + leak
        x = signal.resample_poly(air, 30, 1)
        s = np.arange(len(x)) / iq_cal.FS
        lo = 1700.0 * s + 150.0 * s ** 2                              # the board's LO: off and drifting (cycles)
        x = x * np.exp(2j * np.pi * (iq_cal.OFFSET * s - offset * s + lo))
        return iq_cal.lines(x, iq_cal.TONE_HZ, offset)

    before = measure(iq_cal.NOTHING)
    corr = iq_cal.calibrate(measure, dict(iq_cal.NOTHING), iqengine.FULL_PEAK * 10 ** (-6 / 20), log=lambda m: None)
    after = measure(corr)
    assert before["image_db"] > -35 and before["leak_db"] > -35
    assert after["image_db"] < -55 and after["leak_db"] < -55
