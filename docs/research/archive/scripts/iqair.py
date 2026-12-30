#!/usr/bin/env python3
"""RESEARCH: send with `espdr-tx -m iq --linear` and record with a PlutoSDR.

THIS TRANSMITS. Use it only with a transmit permission that covers the frequency.

    iqair.py tone                      # one tone: level of the image and of the carrier leak
    iqair.py cal                       # find --iq-correct and --dc-correct of the board
    iqair.py send FILE --rate R --out rec.cf32 [-- espdr-tx options]
                                       # send an IQ file, keep what the Pluto heard as 100 kHz IQ centred on -f

With the project's venv: PYTHONPATH=/usr/lib/python3/dist-packages (libiio).
"""
import argparse
import json
import math
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import iqring  # noqa: E402
import iqtest  # noqa: E402

FS = 3e6
OFFSET = 500e3             # the Pluto is tuned this far below the wanted frequency, away from its DC spike
BOARD_FILE = Path.home() / ".config" / "espdr" / "iq-board.json"


def settings():
    try:
        return json.loads(BOARD_FILE.read_text())
    except OSError:
        return {"iq": [0.0, 0.0], "dc": [0.0, 0.0]}


def send(pluto, args, path, rate, seconds, extra=(), corr=None):
    """Runs espdr-tx on the IQ file and records meanwhile. Returns (recording at FS, espdr-tx output)."""
    corr = corr or settings()
    pluto.tune(args.freq * 1e6 - OFFSET, FS, args.pluto_gain)
    cmd = [str(ROOT / ".venv/bin/espdr-tx"), "-m", "iq", "--linear", "-f", f"{args.freq:.6f}", "-i", str(path), "--iq-rate", f"{rate:g}",
           "--ppm", f"{args.ppm:g}", "--power", f"{args.power:g}", "--iq-correct", f"{corr['iq'][0]:.5f}", f"{corr['iq'][1]:.5f}",
           "--dc-correct", f"{corr['dc'][0]:.3f}", f"{corr['dc'][1]:.3f}", "-q"] + list(extra)
    parts, done, result = [], threading.Event(), {}

    def capture():
        buf = pluto.iio.Buffer(pluto.rx, 1 << 18, False)
        t_end = time.monotonic() + 60 + seconds
        while time.monotonic() < t_end and not done.is_set():
            buf.refill()
            parts.append(np.frombuffer(buf.read(), dtype="<i2").copy())

    th = threading.Thread(target=capture)
    th.start()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds + 60)
        result = r.stdout + r.stderr
        time.sleep(0.3)
    finally:
        done.set()
        th.join()
    if r.returncode:
        raise SystemExit(f"espdr-tx failed:\n{result}")
    return iqring.to_complex(np.concatenate(parts)), result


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
    """Levels of a tone's image and carrier leak against the tone, in dB, from the middle of a recording. `offset_hz` is what the host added to
    the samples (the LO sits that far below the wanted frequency), so the leak is at -offset and the image mirrors around it."""
    n = min(len(x), int(FS * 1.0))
    s = x[(len(x) - n) // 2:(len(x) + n) // 2]
    w = np.blackman(n)
    S = np.abs(np.fft.fft(s * w, 1 << 22)) / (w.sum() / 2)
    f = np.fft.fftfreq(1 << 22, 1 / FS)

    def peak(hz, half):
        m = np.abs(f - hz) < half
        j = np.flatnonzero(m)[np.argmax(S[m])]
        return f[j], S[j]

    f_tone, a_tone = peak(OFFSET + tone_hz, 30e3)
    lo = f_tone - tone_hz - offset_hz
    _, a_leak = peak(lo, 15)
    _, a_img = peak(lo - tone_hz - offset_hz, 15)
    return {"tone_error_hz": f_tone - OFFSET - tone_hz, "tone_amp": a_tone, "image_db": 20 * math.log10(a_img / a_tone),
            "leak_db": 20 * math.log10(a_leak / a_tone)}


def tone_file(path, tone_hz, seconds, level=0.999, rate=100000):
    t = np.arange(int(seconds * rate)) / rate
    (level * np.exp(2j * np.pi * tone_hz * t)).astype(np.complex64).tofile(path)


def host_offset(args):
    sys.path.insert(0, str(ROOT / "src"))
    from espdr import iqengine
    return iqengine.tune(args.freq * 1e6, args.ppm)[2]


def measure_tone(pluto, args, corr, level=0.999, tone=10_000.0, verbose=False):
    path = args.work / "tone.cf32"
    tone_file(path, tone, 2.0, level)
    x, out = send(pluto, args, path, 100000, 2.0, corr=corr)
    r = lines(on_air(x), tone, host_offset(args))
    r["clip"] = float(np.abs(x.real).max() / 2048)
    if verbose:
        print(out.strip().splitlines()[-1])
    return r


def cmd_tone(pluto, args):
    r = measure_tone(pluto, args, settings(), verbose=True)
    print(f"tone {r['tone_error_hz']:+.0f} Hz off, image {r['image_db']:.1f} dBc, carrier leak {r['leak_db']:.1f} dBc, recording peak {r['clip']:.2f} FS")


def cmd_cal(pluto, args):
    """Image: with x = I + jQ sent as I + j((1+g)Q + pI) the image is proportional to |z + (-g + jp)/2|; three magnitudes give z.
    Leak: proportional to |c + D| with the DC D added to the samples."""
    corr = settings()
    from_peak = 200.0          # DAC units of the full scale tone (iqengine.FULL_PEAK at 0 dB)
    amp = from_peak * 10 ** (args.power / 20)
    for round_ in range(args.rounds):
        step = 0.05 if round_ == 0 else 0.015
        d = 3.0 if round_ == 0 else 1.0
        g0, p0 = corr["iq"]
        i0, q0 = corr["dc"]
        a = measure_tone(pluto, args, {"iq": [g0, p0], "dc": [i0, q0]})
        b = measure_tone(pluto, args, {"iq": [g0 + step, p0], "dc": [i0 + d, q0]})
        c = measure_tone(pluto, args, {"iq": [g0, p0 + step], "dc": [i0, q0 + d]})
        m = [10 ** (r["image_db"] / 20) for r in (a, b, c)]
        h = step / 2
        re = (m[0] ** 2 + h ** 2 - m[1] ** 2) / (2 * h)
        im = (m[2] ** 2 - m[0] ** 2 - h ** 2) / (2 * h)
        L = [amp * 10 ** (r["leak_db"] / 20) for r in (a, b, c)]
        cre = (L[1] ** 2 - L[0] ** 2 - d ** 2) / (2 * d)
        cim = (L[2] ** 2 - L[0] ** 2 - d ** 2) / (2 * d)
        print(f"round {round_ + 1}: image {a['image_db']:.1f} dBc, leak {a['leak_db']:.1f} dBc before the step")
        corr = {"iq": [g0 + 2 * re, p0 - 2 * im], "dc": [i0 - cre, q0 - cim]}
        if abs(corr["iq"][0]) > 0.2 or abs(corr["iq"][1]) > 0.2 or max(map(abs, corr["dc"])) > 20:
            raise SystemExit(f"the calibration ran away: {corr}")
    r = measure_tone(pluto, args, corr)
    print(f"with the correction: image {r['image_db']:.1f} dBc, carrier leak {r['leak_db']:.1f} dBc")
    BOARD_FILE.write_text(json.dumps(corr))
    print(f"saved {corr} in {BOARD_FILE}")


def cmd_send(pluto, args):
    from scipy import signal
    seconds = Path(args.file).stat().st_size / 8 / args.rate
    x, out = send(pluto, args, args.file, args.rate, seconds, args.extra)
    print(out.strip())
    y = on_air(x)
    print(f"on air {len(y) / FS:.2f} s (file {seconds:.2f} s), recording peak {np.abs(x.real).max() / 2048:.2f} FS")
    n = np.arange(len(x))
    z = signal.resample_poly((x * np.exp(-2j * np.pi * OFFSET * n / FS)).astype(np.complex64), 1, 30).astype(np.complex64)
    z.tofile(args.out)
    print(f"wrote {args.out}: {len(z) / 1e5:.2f} s at 100 kHz")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("tone", "cal", "send"))
    ap.add_argument("file", nargs="?")
    ap.add_argument("--rate", type=float, default=100000)
    ap.add_argument("--out", default="rec.cf32")
    ap.add_argument("--freq", type=float, default=2350.0)
    ap.add_argument("--ppm", type=float, default=2.8)
    ap.add_argument("--power", type=float, default=-6.0)
    ap.add_argument("--pluto-gain", type=float, default=30.0)
    ap.add_argument("--uri", default="ip:plutoplus.local")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--work", type=Path, default=Path("/tmp"))
    args = ap.parse_args(argv)
    args.extra = extra
    pluto = iqtest.Pluto(args.uri)
    {"tone": cmd_tone, "cal": cmd_cal, "send": cmd_send}[args.cmd](pluto, args)


if __name__ == "__main__":
    main()
