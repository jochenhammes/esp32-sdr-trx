#!/usr/bin/env python3
"""Measures the image and carrier-leak correction of a board for `espdr-tx -m iq --linear`, with a PlutoSDR as the receiver.

THIS TRANSMITS single tones of 2 s on -f (seven of them with the default two rounds). Use it only with a licence that covers the
frequency; the tones carry no call sign. The PlutoSDR only receives (its transmitter is set to maximum attenuation).

    export PYTHONPATH=/usr/lib/python3/dist-packages             # libiio's Python bindings in a venv
    .venv/bin/python scripts/iq_cal.py --ppm 1.0                 # calibrate, save and print the options for espdr-tx
    .venv/bin/python scripts/iq_cal.py --ppm 1.0 --measure       # one tone: how good is the saved correction

--ppm is the board's crystal error against the PlutoSDR; the tone must land within 30 kHz of where it is expected. Without the
correction the image is about 30 dB below the signal. The values belong to one board; they are saved in ~/.config/espdr/iq-board.json,
an ESP32-C3's in iq-board-c3-<MAC>.json there (its image is about 40 dB down without)."""
import argparse
import json
import math
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from espdr import board, cli_tx, config, iqengine, nb

FS = 3e6
OFFSET = 500e3             # the Pluto is tuned this far below the wanted frequency, away from its DC spike
TONE_HZ = 10_000.0
TONE_S = 2.0
NOTHING = {"iq": [0.0, 0.0], "dc": [0.0, 0.0]}


class Pluto:
    def __init__(self, uri, center_hz, gain_db):
        import iio
        self.iio = iio
        ctx = iio.Context(uri)
        phy = ctx.find_device("ad9361-phy")
        self.rx = ctx.find_device("cf-ad9361-lpc")
        self.rx.find_channel("voltage0").enabled = True
        self.rx.find_channel("voltage1").enabled = True
        phy.find_channel("voltage0", True).attrs["hardwaregain"].value = "-89.75"      # the Pluto must not transmit
        rx = phy.find_channel("voltage0", False)
        rx.attrs["sampling_frequency"].value = str(int(FS))
        rx.attrs["rf_bandwidth"].value = str(int(0.9 * FS))
        rx.attrs["gain_control_mode"].value = "manual"
        rx.attrs["hardwaregain"].value = str(gain_db)
        phy.find_channel("altvoltage0", True).attrs["frequency"].value = str(int(center_hz))

    def record(self, while_running, timeout):
        """Records as long as `while_running()` runs; returns (its result, the samples)."""
        parts, done = [], threading.Event()

        def capture():
            buf = self.iio.Buffer(self.rx, 1 << 18, False)
            t_end = time.monotonic() + timeout
            while time.monotonic() < t_end and not done.is_set():
                buf.refill()
                parts.append(np.frombuffer(buf.read(), dtype="<i2").copy())

        th = threading.Thread(target=capture)
        th.start()
        try:
            result = while_running()
            time.sleep(0.3)
        finally:
            done.set()
            th.join()
        raw = np.concatenate(parts)
        return result, raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)


def on_air(x):
    """The part of a recording during which the transmitter was on: the longest stretch well above the floor."""
    k = int(FS * 0.01)
    p = np.sqrt((np.abs(x[: len(x) // k * k].reshape(-1, k)) ** 2).mean(axis=1))
    on = p > 0.3 * np.percentile(p, 99)
    best, start = (0, 0), None
    for n, v in enumerate(np.append(on, False)):
        if v and start is None:
            start = n
        elif not v and start is not None:
            if n - start > best[1] - best[0]:
                best = (start, n)
            start = None
    return x[best[0] * k:best[1] * k]


def lines(x, tone_hz, offset_hz):
    """Levels of a tone's image and carrier leak against the tone, in dB, from one second in the middle of a recording. `offset_hz` is
    what the host added to the samples, so the tone leaves the chip `bb = tone_hz + offset_hz` above its LO.

    The carrier drifts, by far more during one second than the width of a line. The tone, its image (2 bb below it) and the leak
    (bb below it) move together, so the recording is first turned by the tone's own phase: then the tone stands still at 0 and the
    two others at exactly -2 bb and -bb."""
    n = min(len(x), int(FS * 1.0))
    s = x[(len(x) - n) // 2:(len(x) + n) // 2]
    f = np.fft.fftfreq(n, 1 / FS)
    near = np.flatnonzero(np.abs(f - (OFFSET + tone_hz)) < 30e3)
    f_tone = f[near[np.argmax(np.abs(np.fft.fft(s * np.blackman(n))[near]))]]
    t = np.arange(n) / FS
    z = s * np.exp(-2j * np.pi * f_tone * t)
    slow = np.fft.fft(z)
    slow[np.abs(f) > 2000] = 0                       # the tone alone: leak and image are kilohertz away
    z = z * np.exp(-1j * np.angle(np.fft.ifft(slow)))
    w = np.blackman(n)
    bb = tone_hz + offset_hz

    def level(hz):
        return abs(np.sum(z * w * np.exp(-2j * np.pi * hz * t))) / w.sum()

    tone = level(0.0)
    return {"tone_error_hz": f_tone - OFFSET - tone_hz, "image_db": 20 * math.log10(level(-2 * bb) / tone),
            "leak_db": 20 * math.log10(level(-bb) / tone)}


def board_file():
    """The attached board's correction file, as espdr-tx -m iq --linear reads it: an ESP32-C3 has its own, named after its MAC."""
    port = board.ensure(board.TX, need=board.CTL_BUILD_TX_IQ)
    if not board.last_flags & board.CTL_BUILD_C3:
        return config.iq_correction_file()
    link = nb.open_link(port)
    try:
        return config.iq_correction_file(cli_tx._c3_mac(link))
    finally:
        link.ser.close()


def calibrate(measure, corr, amplitude, rounds=2, log=print):
    """`measure(corr)` sends a tone with that correction and returns lines(). `amplitude` is the tone's in DAC units.
    Image: it is proportional to the distance of (gain, phase) from the right values, so three magnitudes give the point.
    Leak: proportional to |c + D| with the DC D added to the samples."""
    for n in range(rounds):
        step, d = (0.05, 3.0) if n == 0 else (0.015, 1.0)
        (g0, p0), (i0, q0) = corr["iq"], corr["dc"]
        a = measure({"iq": [g0, p0], "dc": [i0, q0]})
        b = measure({"iq": [g0 + step, p0], "dc": [i0 + d, q0]})
        c = measure({"iq": [g0, p0 + step], "dc": [i0, q0 + d]})
        m = [10 ** (r["image_db"] / 20) for r in (a, b, c)]
        h = step / 2
        re = (m[0] ** 2 + h ** 2 - m[1] ** 2) / (2 * h)
        im = (m[2] ** 2 - m[0] ** 2 - h ** 2) / (2 * h)
        leak = [amplitude * 10 ** (r["leak_db"] / 20) for r in (a, b, c)]
        c_re = (leak[1] ** 2 - leak[0] ** 2 - d ** 2) / (2 * d)
        c_im = (leak[2] ** 2 - leak[0] ** 2 - d ** 2) / (2 * d)
        log(f"round {n + 1}: image {a['image_db']:.1f} dBc, leak {a['leak_db']:.1f} dBc before the step")
        corr = {"iq": [float(g0 + 2 * re), float(p0 - 2 * im)], "dc": [float(i0 - c_re), float(q0 - c_im)]}
        if max(map(abs, corr["iq"])) > 0.2 or max(map(abs, corr["dc"])) > 20:
            raise SystemExit(f"the calibration ran away: {corr} (is the signal strong enough, and nothing else on the frequency?)")
    return corr


def options(corr):
    return f"--iq-correct {corr['iq'][0]:.4f} {corr['iq'][1]:.4f} --dc-correct {corr['dc'][0]:.2f} {corr['dc'][1]:.2f}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-f", "--freq", type=float, default=2350.0, help="MHz (default 2350)")
    ap.add_argument("--ppm", type=float, default=0.0, help="the board's crystal error against the PlutoSDR")
    ap.add_argument("--power", type=float, default=-6.0, help="dB, as for espdr-tx (default -6)")
    ap.add_argument("--measure", action="store_true", help="one tone with the saved correction; change nothing")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--uri", default="ip:plutoplus.local", help="libiio address of the PlutoSDR")
    ap.add_argument("--pluto-gain", type=float, default=30.0, help="receive gain of the PlutoSDR in dB")
    ap.add_argument("--file", type=Path, help="where the correction is kept (default: the attached board's file, see above)")
    args = ap.parse_args(argv)
    args.file = args.file or board_file()
    try:
        corr = json.loads(args.file.read_text())
    except (OSError, ValueError):
        corr = dict(NOTHING)
    offset = iqengine.tune(args.freq * 1e6, args.ppm)[2]
    pluto = Pluto(args.uri, args.freq * 1e6 - OFFSET, args.pluto_gain)

    with tempfile.TemporaryDirectory() as work:
        tone = Path(work) / "tone.cf32"
        t = np.arange(int(TONE_S * iqengine.HOST_RATE)) / iqengine.HOST_RATE
        (0.999 * np.exp(2j * np.pi * TONE_HZ * t)).astype(np.complex64).tofile(tone)

        def measure(c):
            cmd = [sys.executable, "-m", "espdr.cli_tx", "-m", "iq", "--linear", "-f", f"{args.freq:.6f}", "-i", str(tone),
                   "--iq-rate", str(iqengine.HOST_RATE), "--ppm", f"{args.ppm:g}", "--power", f"{args.power:g}",
                   "--iq-correct", f"{c['iq'][0]:.5f}", f"{c['iq'][1]:.5f}", "--dc-correct", f"{c['dc'][0]:.3f}", f"{c['dc'][1]:.3f}", "-q",
                   "--thermal", "off"]            # the measurement follows the drift itself; a correction in the samples would move the image
            r, x = pluto.record(lambda: subprocess.run(cmd, capture_output=True, text=True, timeout=90), timeout=120)
            if r.returncode:
                raise SystemExit(f"espdr-tx failed:\n{r.stdout}{r.stderr}")
            if np.abs(x.real).max() > 0.95 * 2048:
                raise SystemExit("the PlutoSDR clips: lower --pluto-gain or move it away from the board")
            return lines(on_air(x), TONE_HZ, offset)

        if not args.measure:
            corr = calibrate(measure, corr, iqengine.FULL_PEAK * 10 ** (args.power / 20), args.rounds)
        r = measure(corr)
    print(f"with the correction: image {r['image_db']:.1f} dBc, carrier leak {r['leak_db']:.1f} dBc, tone {r['tone_error_hz']:+.0f} Hz off (no drift correction)")
    if not args.measure:
        args.file.parent.mkdir(parents=True, exist_ok=True)
        args.file.write_text(json.dumps(corr))
        print(f"saved in {args.file}")
    print(f"for espdr-tx -m iq --linear: {options(corr)}")


if __name__ == "__main__":
    main()
