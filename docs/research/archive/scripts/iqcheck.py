#!/usr/bin/env python3
"""RESEARCH: does the recording of a transmission hold what was sent? (nothing is transmitted)

    iqcheck.py MODE SENT.cf32 REC.cf32      MODE: ssb psk31 rtty freedv rade

SENT is the file of `iqmake.py` (96000 samples a second), REC the recording of `iqair.py send` (100000). The recording is aligned to the
sent samples (time, frequency, phase, level) and the rest is the error; then the same decoder runs on both."""
import argparse
import ctypes
import sys

import _plutotx

FS = 100_000


def lowpass(x, cut, taps=801):
    from scipy import signal
    return signal.fftconvolve(x, signal.firwin(taps, cut, fs=FS), mode="same")


def align(y, ref):
    """Returns (error, fitted reference, frequency per block, its times) over the sent signal, both at FS. The frequency is followed block by
    block, so that the carrier's drift does not count as an error."""
    import numpy as np
    from scipy import signal
    k = 20
    d = lambda x: (x[k:] * np.conj(x[:-k])) - np.mean(x[k:] * np.conj(x[:-k]))
    lag = int(np.argmax(np.abs(signal.correlate(d(y), d(ref), mode="full", method="fft")))) - (len(ref) - k - 1)
    ref = ref[max(0, -lag):]
    y = y[max(0, lag):]
    n = min(len(y), len(ref))
    y, ref = y[:n], ref[:n]
    r = y * np.conj(ref)
    spec = np.fft.fft(r, 1 << 23)
    f = np.fft.fftfreq(1 << 23, 1 / FS)
    near = np.abs(f) < 500
    f0 = f[near][np.argmax(np.abs(spec[near]))]
    y = y * np.exp(-2j * np.pi * f0 * np.arange(n) / FS)

    block, shift = FS // 5, 0
    err, fit, freq, when = [], [], [], []
    mean = np.mean(np.abs(ref) ** 2)
    dref = np.gradient(ref)
    for a in range(FS // 5, n - block - FS // 5, block):
        if np.mean(np.abs(ref[a:a + block]) ** 2) < 1e-3 * mean:
            continue
        t = np.linspace(-1, 1, block)
        best = None
        for m in range(shift - 3, shift + 4):                       # the two clocks differ by some ppm
            if a - m < 0 or a - m + block > n:
                continue
            u, du = ref[a - m:a - m + block], dref[a - m:a - m + block]
            s = np.fft.fft(y[a:a + block] * np.conj(u), 1 << 18)
            fr = np.fft.fftfreq(1 << 18, 1 / FS)
            close = np.abs(fr) < 300
            df = fr[close][np.argmax(np.abs(s[close]))]
            seg = y[a:a + block] * np.exp(-2j * np.pi * df * np.arange(block) / FS)
            A = np.stack([u, du, t * u, t * t * u], axis=1)
            c = np.linalg.lstsq(A, seg, rcond=None)[0]
            e = seg - A @ c
            p = np.vdot(e, e).real
            if best is None or p < best[0]:
                best = (p, m, e, A @ c, df)
        shift = best[1]
        err.append(best[2])
        fit.append(best[3])
        freq.append(f0 + best[4])
        when.append((a - FS // 5) / FS)
    return np.concatenate(err), np.concatenate(fit), np.array(freq), np.array(when), f0, lag


def band(x, lo, hi):
    """Power of x between lo and hi Hz (signed)."""
    import numpy as np
    from scipy import signal
    f, p = signal.welch(x, FS, nperseg=8192, return_onesided=False, detrend=False)
    return float(p[(f >= lo) & (f < hi)].sum())


def to_8k(x):
    from scipy import signal
    return signal.resample_poly(x, 2, 25)


def decode_psk31(x, tone):
    import numpy as np
    from pluto_advanced_rx.psk31_deframer import PSK31VaricodeDeframer
    sps = 256                                                      # 8000 / 31.25
    z = to_8k(x)
    z = z * np.exp(-2j * np.pi * tone * np.arange(len(z)) / 8000)
    z = np.convolve(z, np.hanning(sps), mode="same")
    start = max(range(0, sps, 4), key=lambda o: np.mean(np.abs(z[o::sps])))
    s = z[start::sps]
    bits = ((s[1:] * np.conj(s[:-1])).real > 0).astype(np.uint8)
    text = []
    PSK31VaricodeDeframer(text.append).work([bits], None)
    return repr("".join(text).strip("\x00"))


def decode_rtty(x, config):
    import numpy as np
    from espdr import rtty
    z = to_8k(x)
    centre = config.RTTY_MARK_HZ_DEFAULT + config.RTTY_SHIFT_HZ_DEFAULT / 2
    z = z * np.exp(-2j * np.pi * centre * np.arange(len(z)) / 8000)
    from scipy import signal
    z = signal.fftconvolve(z, signal.firwin(255, 200, fs=8000), mode="same")
    z = z[np.abs(z) > 0.3 * np.percentile(np.abs(z), 90)]
    inst = np.angle(z[1:] * np.conj(z[:-1])) * 8000 / (2 * np.pi)
    return repr(rtty.decode_frequency(inst, 8000, baud_rate=config.RTTY_BAUD_RATE_DEFAULT))


def decode_freedv(x, config):
    import numpy as np
    from pluto_tx import freedv_ctypes
    lib = freedv_ctypes._lib
    lib.freedv_nin.argtypes = [ctypes.c_void_p]
    lib.freedv_rx.argtypes = [ctypes.c_void_p] * 3
    lib.freedv_get_modem_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_float)]
    h = lib.freedv_open(config.FREEDV_DEFAULT_MODE)
    z = to_8k(x)
    audio = z.real
    audio = np.round(audio / max(np.abs(audio).max(), 1e-9) * 12000).astype(np.int16)
    out = np.zeros(16000, np.int16)
    sync, snr, i, frames, good, snrs = ctypes.c_int(), ctypes.c_float(), 0, 0, 0, []
    while True:
        nin = lib.freedv_nin(h)
        if i + nin > len(audio):
            break
        block = np.ascontiguousarray(audio[i:i + nin])
        lib.freedv_rx(h, out.ctypes.data, block.ctypes.data)
        lib.freedv_get_modem_stats(h, ctypes.byref(sync), ctypes.byref(snr))
        i += nin
        frames += 1
        if sync.value:
            good += 1
            snrs.append(snr.value)
    lib.freedv_close(h)
    return f"sync in {good} of {frames} modem frames" + (f", SNR estimate {np.median(snrs):.1f} dB" if snrs else "")


def decode_rade(x, config):
    import numpy as np
    from pluto_tx import rade_ctypes
    s = rade_ctypes.RadeSession()
    z = to_8k(x).astype(np.complex64)
    z /= max(float(np.percentile(np.abs(z), 99.9)), 1e-9)
    i, frames, good, snrs, offs = 0, 0, 0, [], []
    while True:
        nin = s.nin()
        if i + nin > len(z):
            break
        s.rx(z[i:i + nin])
        i += nin
        frames += 1
        if s.sync():
            good += 1
            snrs.append(s.snr_db())
            offs.append(s.freq_offset())
    s.close()
    return f"sync in {good} of {frames} frames" + (f", SNR estimate {np.median(snrs):.1f} dB, offset {np.median(offs):+.1f} Hz" if snrs else "")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=("ssb", "psk31", "rtty", "freedv", "rade"))
    p.add_argument("sent")
    p.add_argument("recorded")
    p.add_argument("--pluto-tx", default=str(_plutotx.DEFAULT_DIR))
    args = p.parse_args(argv)
    _plutotx.prepare(args.pluto_tx)

    import numpy as np
    from scipy import signal
    from pluto_tx import config

    ref = signal.resample_poly(np.fromfile(args.sent, np.complex64), 25, 24)
    raw = np.fromfile(args.recorded, np.complex64)
    y, r = lowpass(raw, 5000), lowpass(ref, 5000)
    err, fit, freq, when, f0, lag = align(y, r)
    late = when > 4.0
    skip = FS
    print(f"{args.mode}: error {10 * np.log10(np.vdot(err, err).real / np.vdot(fit, fit).real):.1f} dB (within +-5 kHz), "
          f"{10 * np.log10(np.vdot(err[skip:], err[skip:]).real / np.vdot(fit[skip:], fit[skip:]).real):.1f} dB after the first second; frequency "
          f"{np.median(freq):+.0f} Hz, range {np.ptp(freq):.0f} Hz" + (f" ({np.ptp(freq[late]):.0f} Hz after 4 s)" if late.any() else ""))

    a = max(0, lag)
    on = raw[a:a + len(ref)]
    for name, x in (("sent", ref), ("received", on)):
        total = band(x, -5000, 5000)
        other = band(x, -3500, -300) / band(x, 300, 3500)
        away = (band(x, -45000, -5000) + band(x, 5000, 45000)) / total
        print(f"  {name:8s}: other sideband {10 * np.log10(other + 1e-12):6.1f} dB, 5..45 kHz away {10 * np.log10(away + 1e-12):6.1f} dB")

    dec = {"psk31": lambda x: decode_psk31(x, config.PSK31_DEFAULT_TONE_HZ), "rtty": lambda x: decode_rtty(x, config),
           "freedv": lambda x: decode_freedv(x, config), "rade": lambda x: decode_rade(x, config)}.get(args.mode)
    if dec:
        f_late = np.median(freq[late]) if late.any() else np.median(freq)     # as a receiver tuned once to the signal would be
        track = np.interp(np.arange(len(on)) / FS, when + 0.3, freq)          # the carrier's drift, as an ideal AFC would follow it
        for name, x in (("sent", ref), ("received", on * np.exp(-2j * np.pi * f_late * np.arange(len(on)) / FS)),
                        ("  w. AFC", on * np.exp(-2j * np.pi * np.cumsum(track) / FS))):
            print(f"  {name:8s}: {dec(x)}")


if __name__ == "__main__":
    main(sys.argv[1:])
