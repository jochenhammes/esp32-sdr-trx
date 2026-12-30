#!/usr/bin/env python3
"""RESEARCH ONLY: gap-free I/Q playback over the three dump banks (firmware/src/iq_ring.c), measured with a PlutoSDR.

THIS TRANSMITS. Use it only with a transmit permission that covers the frequencies, with the Pluto close by or cabled.

    iqring.py banks                      # fill banks 0, 1, 2 with three tones and play each alone
    iqring.py check                      # does the CPU write correctly into a bank while the engine plays another one?
    iqring.py ring --seconds 5           # cycle the banks with a fixed tone, record without gaps, report dropouts and spurs
    iqring.py ring --seconds 5 --static  # the same without rewriting the banks

Needs numpy, scipy, pyserial and libiio's Python binding (with the project's venv: PYTHONPATH=/usr/lib/python3/dist-packages).
"""
import argparse
import math
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import iqtest  # noqa: E402  (also puts src/ on sys.path)

IQ_OP_BANK, IQ_OP_RSET, IQ_OP_RINC, IQ_OP_RING, IQ_OP_RSTAT, IQ_OP_CHECK, IQ_OP_CWBITS = 92, 93, 94, 95, 96, 97, 98
RSET_SEAM, RSET_GAP_Q8, RSET_AMP, RSET_REFILL, RSET_WORDS, RSET_MS, RSET_CW_UNIT, RSET_CW_CLEAR = range(8)
SEL_REG, RATE = 0x600C101C, 40e6
CALL = "DA2JH"
MORSE = {"A": ".-", "D": "-..", "H": "....", "J": ".---", "2": "..---"}
IMAGE = iqtest.ROOT / "firmware" / "build-iqs" / "iq-source.bin"


def cw_units(text):
    """On/off units of a Morse text: dot 1, dash 3, gaps 1 and 3; a pause of 7 units at the end."""
    out = []
    for ch in text:
        for el in MORSE[ch]:
            out += [1] * (1 if el == "." else 3) + [0]
        out += [0, 0]
    return out + [0] * 4


class Ring(iqtest.Esp):
    def rset(self, index, value):
        self.c(IQ_OP_RSET, index << 24 | int(value))

    def ident(self, text, unit_s=0.06, words=16384, seam=84):
        units = cw_units(text) if text else []
        self.rset(RSET_CW_CLEAR, 0)
        self.rset(RSET_CW_UNIT, max(1, round(unit_s / ((words * 6 + seam) / 240e6))))
        while len(units) % 32:
            units.append(1)
        for i in range(0, len(units), 32):
            self.c(IQ_OP_CWBITS, sum(b << k for k, b in enumerate(units[i:i + 32])))
        return len(units) * unit_s

    def ring(self, ms):
        self.rset(RSET_MS, ms)
        self.link.send(IQ_OP_RING, 0)

    def ring_done(self, timeout):
        self.link._response(IQ_OP_RING, timeout=timeout)
        names = ("played", "late", "not_done", "min_slack_cycles", "max_refill_cycles")
        return {n: self.c(IQ_OP_RSTAT, i)[1] for i, n in enumerate(names)}


def start(args):
    esp = Ring(load=args.load, image=IMAGE)
    lo, _ = esp.begin(args.lo * 1e6)
    esp.key(args.gain, 4)
    print(f"ESP LO {lo / 1e6:.4f} MHz")
    return esp, lo


def line(p, f, hz, half=40e3):
    m = np.abs(f - hz) <= half
    i = np.argmax(np.where(m, p, -1e9))
    return f[i], p[i]


def cmd_banks(args):
    pluto = iqtest.Pluto(args.uri)
    esp, lo = start(args)
    tones = {0: 3e6, 1: 5e6, 2: 7e6}
    try:
        actual = {}
        for b, tone in tones.items():
            esp.c(IQ_OP_BANK, b)
            actual[b] = esp.fill(tone, 40, args.amp, iqtest.MODE_ROTATOR)
        pluto.tune(lo + 5e6, 10e6, args.pluto_gain)
        for b in tones:
            esp.poke(SEL_REG, 1 << b)
            time.sleep(0.15)
            esp.play_start(500, rate80=False)
            time.sleep(0.12)
            x = pluto.capture(1 << 17)
            esp.play_result()
            f, p = iqtest.spectrum(x, 10e6)
            fl = iqtest.floor_db(p)
            got = {t: line(p, f, actual[t] - 5e6 + lo * 5.4e-6)[1] - fl for t in tones}
            print(f"bank {b} granted: " + ", ".join(f"tone of bank {t} ({actual[t] / 1e6:.3f} MHz) {v:+.1f} dB" for t, v in got.items()) +
                  f"; clip {np.max(np.abs(x.real)) / 2048:.2f}")
    finally:
        esp.c(IQ_OP_BANK, 2)
        esp.end()


def cmd_check(args):
    esp, _ = start(args)
    try:
        for p in range(3):
            res = []
            for w in range(3):
                bad = [esp.link.command(IQ_OP_CHECK, p | w << 4 | seed << 8)[1] for seed in range(1, args.repeat + 1)]
                res.append(f"write bank {w}: {max(bad):5d} wrong words" + (" (the playing bank: control)" if w == p else ""))
            print(f"engine plays bank {p}: " + "; ".join(res))
    finally:
        esp.end()


def capture_stream(pluto, fs, seconds, block, sink):
    """One persistent buffer, read without gaps; sink(int16 I, Q interleaved) is called for every block after the recording."""
    buf = pluto.iio.Buffer(pluto.rx, block, False)
    chunks = []
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        buf.refill()
        chunks.append(np.frombuffer(buf.read(), dtype="<i2").copy())
    wall = time.monotonic() - t0
    del buf
    n = sum(len(c) // 2 for c in chunks)
    for raw in chunks:
        sink(raw)
    return wall, n


def to_complex(raw):
    return raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)


def analyse_segment(x, fs, expect_hz):
    """One piece of the recording (a few seconds): dropouts, phase jumps and spurs of one tone."""
    from scipy import signal
    seg = x[:1 << 18]
    sp = np.abs(np.fft.fft(seg * np.hanning(len(seg))))
    fr = np.fft.fftfreq(len(seg), 1 / fs)
    sp[np.abs(fr - expect_hz) > 100e3] = 0
    f0 = fr[int(np.argmax(sp))]
    n = np.arange(len(x), dtype=np.float64)
    y = signal.resample_poly((x * np.exp(-2j * np.pi * f0 * n / fs)).astype(np.complex64), 1, 30)   # 100 kHz around the line
    rate = fs / 30
    k = int(round(rate * 100e-6))
    blocks = y[: len(y) // k * k].reshape(-1, k).mean(axis=1)
    env = np.abs(blocks)
    med = float(np.median(env))
    # a lost or repeated bank, or samples lost by the recorder, is a step of the phase; the slow drift of the carriers is smooth
    step = np.angle(blocks[1:] * np.conj(blocks[:-1]))
    trend = signal.medfilt(step, 101)
    out = {"line_hz": float(f0), "dropouts": int(np.sum(env < 0.8 * med)), "phase_jumps": int(np.sum(np.abs(step - trend)[60:-60] > 0.3)),
           "envelope_min": float(env.min() / med), "envelope_max": float(env.max() / med)}
    n1 = int(fs * 0.1)
    worst, where = -999.0, 0.0
    levels = []
    win = np.blackman(n1).astype(np.float32)
    fa = np.fft.fftfreq(n1, 1 / fs)
    for s in range(0, len(x) - n1 + 1, n1):
        S = np.abs(np.fft.fft(x[s:s + n1] * win)) ** 2
        ip = int(np.argmax(np.where(np.abs(fa - f0) < 20e3, S, 0)))
        d = np.abs(fa - fa[ip])
        m = (d > 200) & (d < 400e3) & (np.abs(fa) > 5e3)
        j = int(np.argmax(np.where(m, S, 0)))
        lvl = 10 * math.log10(S[j] / S[ip])
        levels.append(lvl)
        if lvl > worst:
            worst, where = lvl, fa[j] - fa[ip]
    out.update(spur_dbc_median=float(np.median(levels)), spur_dbc_worst=float(worst), worst_spur_offset_hz=float(where))
    return out


def analyse(chunks, fs, expect_hz, skip_s, segment_s=5.0):
    """The whole recording (int16 chunks) in pieces; returns the worst case over the pieces."""
    size = int(segment_s * fs)
    skip = int(skip_s * fs)
    have, pieces, parts = 0, [], []
    for raw in chunks:
        x = to_complex(raw)
        if skip:
            cut = min(skip, len(x))
            x, skip = x[cut:], skip - cut
        parts.append(x)
        have += len(x)
        while have >= size:
            whole = np.concatenate(parts)
            pieces.append(analyse_segment(whole[:size], fs, expect_hz))
            parts, have = [whole[size:]], len(whole) - size
    if have > fs:
        pieces.append(analyse_segment(np.concatenate(parts), fs, expect_hz))
    worst = max(pieces, key=lambda p: p["spur_dbc_worst"])
    return {"pieces": len(pieces), "seconds": sum(1 for _ in pieces) * segment_s,
            "dropouts": sum(p["dropouts"] for p in pieces), "phase_jumps": sum(p["phase_jumps"] for p in pieces),
            "envelope_min": min(p["envelope_min"] for p in pieces), "envelope_max": max(p["envelope_max"] for p in pieces),
            "spur_dbc_median": float(np.median([p["spur_dbc_median"] for p in pieces])),
            "spur_dbc_worst": worst["spur_dbc_worst"], "worst_spur_offset_hz": worst["worst_spur_offset_hz"],
            "line_drift_hz": pieces[-1]["line_hz"] - pieces[0]["line_hz"]}


def cmd_ring(args):
    pluto = iqtest.Pluto(args.uri)
    esp, lo = start(args)
    fs = 3e6
    try:
        words, seam = 16384, args.seam
        adv = words + seam / 6.0
        tone = args.tone
        if args.static:      # three banks must hold a whole number of cycles
            tone = round(tone * 3 * adv / RATE) * RATE / (3 * adv)
        esp.rset(RSET_SEAM, seam)
        esp.rset(RSET_GAP_Q8, round((seam / 6.0 + args.gap_trim) * 256))
        esp.rset(RSET_AMP, args.amp)
        esp.rset(RSET_REFILL, 0 if args.static else 1)
        esp.c(IQ_OP_RINC, int(round(tone / RATE * 2 ** 32)) & 0xFFFFFFFF)
        ident_s = esp.ident("" if args.static else args.ident, words=words, seam=seam)
        center = lo + tone - 500e3
        pluto.tune(center, fs, args.pluto_gain)
        time.sleep(0.2)
        total = ident_s + args.seconds + 0.5
        print(f"tone {tone / 1e6:+.6f} MHz, {'static' if args.static else 'rewritten'} banks, seam {seam} cycles, "
              f"identification {ident_s:.1f} s, then {args.seconds:g} s")
        parts = []
        result = {}
        th = threading.Thread(target=lambda: result.update(zip(("wall", "n"), capture_stream(pluto, fs, total - 0.3, 1 << 18, parts.append))))
        esp.ring(int((total + 0.3) * 1000))
        time.sleep(0.05)
        th.start()
        th.join()
        stats = esp.ring_done(timeout=30)
        print(f"chip: {stats}")
        print(f"recording: {result['n'] / fs:.2f} s of samples in {result['wall']:.2f} s, clip {max(int(np.abs(c).max()) for c in parts) / 2048:.2f}")
        a = analyse(parts, fs, 500e3 + lo * 5.4e-6, ident_s + 0.1)
        print("tone:", ", ".join(f"{k} {v:.6g}" for k, v in a.items()))
        if args.out:
            np.save(args.out, to_complex(np.concatenate(parts)).astype(np.complex64))
    finally:
        esp.end()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("banks", "check", "ring"))
    ap.add_argument("--lo", type=float, default=2350.0, help="ESP LO in MHz")
    ap.add_argument("--uri", default="ip:plutoplus.local")
    ap.add_argument("--load", choices=("auto", "always"), default="auto")
    ap.add_argument("--gain", type=int, default=70, help="gain code of the (then disabled) tone generator")
    ap.add_argument("--amp", type=int, default=150, help="I/Q amplitude, 0..500 of 511")
    ap.add_argument("--pluto-gain", type=float, default=30.0)
    ap.add_argument("--tone", type=float, default=1e6, help="ring: tone offset from the LO in Hz")
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--static", action="store_true")
    ap.add_argument("--seam", type=int, default=84, help="CPU cycles between two banks")
    ap.add_argument("--gap-trim", type=float, default=0.0, help="samples added to the seam's phase advance")
    ap.add_argument("--ident", default=CALL, help="Morse identification keyed on the tone at the start of a ring run")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--out", help="ring: keep the recording (.npy)")
    args = ap.parse_args(argv)
    if not 2320e6 <= args.lo * 1e6 <= 2450e6 or not 2320e6 <= args.lo * 1e6 + args.tone <= 2440e6:
        raise SystemExit("outside the band")
    {"banks": cmd_banks, "check": cmd_check, "ring": cmd_ring}[args.cmd](args)


if __name__ == "__main__":
    main()
