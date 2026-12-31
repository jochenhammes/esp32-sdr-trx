"""FM, SSB and FSK modulators for the ESP32-S3 transmitter.

The chip has no I/Q input. What it can do is move its carrier in frequency (the RF PLL's sigma-delta word, 457.76 Hz per step, updated
40000 times a second) and in amplitude (a gain code, 0.28 dB per step over 18 dB). A modulator turns 8 kHz audio into one 32-bit record per
update (firmware/protocol/transmit.h): the frequency offset in 1/16 word steps, the gain code, flags.

FM  sets the frequency from the audio and keeps the gain constant.
SSB is polar modulation: the analytic signal of the audio (the audio plus j times its Hilbert transform: positive frequencies only, which is
    the upper sideband) plus a carrier gives an envelope, sent as the gain code, and a phase, sent as its derivative, the frequency.
FSK sends a given frequency (RTTY: two values) with a constant gain, like FM without audio.
"""
import numpy as np

from . import dsp

STEP_HZ = 30e6 / 65536          # one PLL word step
Q4_HZ = STEP_HZ / 16            # unit of the frequency field of a record
MAX_STEPS = 44                  # the firmware clamps the offset to +-44 steps (TX_MAX_STEPS)
MAX_Q4 = (MAX_STEPS - 2) * 16   # the host stays two steps inside
GAIN_STRONGEST, GAIN_WEAKEST = 64, 127
AUDIO_RATE = 8000

# Amplitude of the carrier against gain code 127 in dB, measured with a PlutoSDR (docs/research/TX-RESEARCH.md, stage A1).
GAIN_CURVE = [(127, 0.0), (124, 1.32), (121, 1.94), (118, 2.79), (115, 3.82), (112, 4.74), (109, 5.22), (106, 6.05), (103, 7.03),
              (100, 8.05), (97, 8.79), (94, 9.78), (91, 10.56), (88, 11.57), (85, 12.26), (82, 13.07), (79, 13.91), (76, 14.76),
              (73, 15.51), (70, 16.33), (67, 17.12), (64, 17.90)]
# The same for the ESP32-C3 (firmware-c3, whose own tuning of the output circuit and fixed amplifier gain make it the same from start to
# start), measured with a HackRF (docs/research/C3-TX.md): 16.3 dB of range.
GAIN_CURVE_C3 = [(127, 0.00), (124, 0.99), (121, 1.73), (118, 2.49), (115, 3.09), (112, 3.98), (109, 4.67), (106, 5.45),
                 (103, 6.20), (100, 7.06), (97, 7.76), (94, 8.48), (91, 9.19), (88, 10.03), (85, 10.72), (82, 11.54),
                 (79, 12.25), (76, 13.06), (73, 13.78), (70, 14.53), (67, 15.25), (64, 16.31)]


# The same for the first ESP32 (firmware-esp32), every code, measured with a PlutoSDR on one board: 16 dB of range.
GAIN_CURVE_ESP32 = [(127, 0.00), (126, 0.64), (125, 0.64), (124, 1.26), (123, 1.26), (122, 1.85),
                    (121, 1.89), (120, 1.89), (119, 2.46), (118, 2.46), (117, 2.97), (116, 2.97),
                    (115, 3.48), (114, 3.50), (113, 3.94), (112, 4.41), (111, 4.41), (110, 4.82),
                    (109, 4.82), (108, 5.20), (107, 5.58), (106, 5.58), (105, 5.92), (104, 6.36),
                    (103, 6.36), (102, 6.74), (101, 7.07), (100, 7.34), (99, 7.61), (98, 7.92),
                    (97, 7.94), (96, 8.20), (95, 8.45), (94, 8.47), (93, 8.82), (92, 9.12),
                    (91, 9.36), (90, 9.57), (89, 9.80), (88, 10.26), (87, 10.43), (86, 10.75),
                    (85, 10.94), (84, 11.13), (83, 11.48), (82, 11.68), (81, 12.03), (80, 12.23),
                    (79, 12.40), (78, 12.70), (77, 12.85), (76, 12.98), (75, 13.28), (74, 13.62),
                    (73, 13.76), (72, 13.99), (71, 14.26), (70, 14.52), (69, 14.76), (68, 14.98),
                    (67, 15.19), (66, 15.28), (65, 15.51), (64, 15.82)]
# Its carrier phase also follows the transmit power: part at once, part with a short lag. (degrees at full power for the first,
# degrees at full power for the second, its time constant in seconds). The SSB modulator takes that out of the frequency; on the
# S3 and the C3 it does not. Fitted to random level steps on one board and trimmed on two tones: IM3 goes from -20 dB to below -40 dB.
PHASE_MODEL_ESP32 = (23.0, -87.0, 300e-6)


def use_gain_curve(curve=GAIN_CURVE, phase=None):
    """Selects the board's gain curve for the modulators made from now on; `phase` is its PHASE_MODEL where the carrier's phase
    depends on the power."""
    global _CODES, _DB, RANGE_DB, _PHASE
    _PHASE = phase
    _CODES = np.array([c for c, _ in curve][::-1], dtype=float)     # 64 .. 127
    _DB = np.array([d for _, d in curve][::-1], dtype=float)        # strongest .. 0
    RANGE_DB = float(_DB[0])


use_gain_curve()


def peak_code(power_db):
    """Gain code of the strongest envelope for a power setting in dB against the strongest possible (0, -17.9 at the weakest)."""
    if power_db > 0:
        raise ValueError("the power cannot be raised above 0 dB (the strongest setting)")
    if power_db < -RANGE_DB:
        raise ValueError(f"the weakest possible power is {-RANGE_DB:.1f} dB")
    return int(round(float(np.interp(RANGE_DB + power_db, _DB[::-1], _CODES[::-1]))))


def db_of_code(code):
    return np.interp(code, _CODES, _DB)


def codes_for_levels(level, peak):
    """Gain codes for envelope values `level` (1.0 = the peak) when the peak is sent with code `peak`."""
    db = db_of_code(peak) + 20 * np.log10(np.maximum(level, 1e-6))
    codes = np.interp(db, _DB[::-1], _CODES[::-1])         # inverse of the curve; below the curve's end it stays at 127
    return np.clip(np.rint(codes), peak, GAIN_WEAKEST).astype(np.uint32)


class PhaseTurn:
    """The phase in radians that the chip adds, record by record, to what the frequencies say (see PHASE_MODEL_ESP32)."""

    def __init__(self, rate, code):
        self.model = _PHASE
        if self.model is None:
            return
        self.pole = float(np.exp(-1.0 / (rate * self.model[2])))
        self.lagged = self._power(np.array([code]))[0]
        self.last = np.radians(self.model[0] + self.model[1]) * self.lagged

    @staticmethod
    def _power(codes):
        return 10.0 ** ((db_of_code(codes) - RANGE_DB) / 10.0)   # 1.0 at the strongest code

    def steps(self, codes):
        """By how much the added phase grows at each record (zeros for a chip that adds none worth taking out)."""
        if self.model is None or not len(codes):
            return np.zeros(len(codes))
        import scipy.signal as sig
        p = self._power(codes)
        lagged, _ = sig.lfilter([1.0 - self.pole], [1.0, -self.pole], p, zi=[self.pole * self.lagged])
        turn = np.radians(self.model[0]) * p + np.radians(self.model[1]) * lagged
        out = np.diff(turn, prepend=self.last)
        self.lagged, self.last = lagged[-1], turn[-1]
        return out


def pack(q4, codes, end=False):
    q4 = np.clip(np.rint(q4), -MAX_Q4, MAX_Q4).astype(np.int16)
    rec = q4.view(np.uint16).astype(np.uint32) | (np.asarray(codes, dtype=np.uint32) << 16)
    if end and len(rec):
        rec[-1] |= np.uint32(1 << 24)
    return rec


def end_record(code=GAIN_WEAKEST):
    return np.array([(code << 16) | (1 << 24)], dtype=np.uint32)


class _Front:
    """Band-pass, AGC (optional) for 8 kHz audio blocks."""

    def __init__(self, band, agc, gain_db):
        self.bp = dsp.Fir(dsp.bandpass(255, band[0], band[1], AUDIO_RATE))
        self.agc = dsp.Agc(AUDIO_RATE, gain_db=gain_db) if agc else None
        self.manual = 10 ** (gain_db / 20)
        self.delay = self.bp.delay

    def process(self, x):
        y = self.bp.process(np.asarray(x, dtype=float))
        return self.agc.process(y) if self.agc else np.clip(y * self.manual, -1, 1)


class FmModulator:
    """Narrowband FM: `deviation` Hz at full scale, with the usual voice pre-emphasis (+6 dB per octave from 300 to 3000 Hz)."""

    name = "FM"

    def __init__(self, rate=40000, deviation=2500.0, power_db=0.0, preemph=True, agc=True, gain_db=0.0, band=(300.0, 3000.0)):
        if deviation / Q4_HZ > MAX_Q4:
            raise ValueError(f"the deviation can be at most {MAX_Q4 * Q4_HZ:.0f} Hz")
        self.rate, self.deviation = rate, deviation
        self.code = peak_code(power_db)
        self.front = _Front(band, agc, gain_db)
        self.pre = dsp.preemphasis(AUDIO_RATE) if preemph else None
        self.up = dsp.Resampler(AUDIO_RATE, rate)
        self.latency_s = (self.front.delay + self.up.latency / (rate / AUDIO_RATE)) / AUDIO_RATE

    def process(self, audio):
        x = self.front.process(audio)
        if self.pre:
            x = np.clip(self.pre.process(x), -1, 1)
        y = self.up.process(x)
        return pack(y * self.deviation / Q4_HZ, np.full(len(y), self.code, dtype=np.uint32))

    def trim(self, ppm):
        self.up.trim = ppm


class FskModulator:
    """Two-tone FSK (RTTY): the input is the frequency of the tone in Hz against a fixed base frequency, one value per update (not audio).

    The gain code stays constant, like FM. `static_hz` is a constant added to every record: the base frequency against the board's LO, which
    makes up for the LO having been moved to a PLL word that is easy to program (the records can carry about +-19 kHz). Records count in
    units of Q4_HZ (28.6 Hz): the constant and the steps are rounded to whole units separately, so that the distance of two tones does not
    depend on where the constant falls."""

    name = "RTTY"

    def __init__(self, rate=40000, power_db=0.0, static_hz=0.0):
        self.rate = rate
        self.code = peak_code(power_db)
        self.static_q4 = int(round(static_hz / Q4_HZ))

    @property
    def static_hz(self):
        return self.static_q4 * Q4_HZ

    def process(self, offsets_hz):
        y = np.asarray(offsets_hz, dtype=float)
        return pack(np.rint(y / Q4_HZ) + self.static_q4, np.full(len(y), self.code, dtype=np.uint32))


class SsbModulator:
    """Single sideband by polar modulation. `carrier` is the carrier's share of the peak envelope: 0 suppresses it completely (the
    envelope then runs through zero, which the 18 dB range of the gain code cannot follow exactly and the frequency cannot follow at
    the nulls; measured quality: docs/research), 0.05 leaves a faint pilot to tune to, 0.5 or more is a robust AM-compatible signal.
    `delay` (in updates) delays the gain path against the frequency path: the transmitter's amplitude responds 25 us earlier."""

    def __init__(self, rate=40000, sideband="usb", carrier=0.05, power_db=0.0, delay=1.0, agc=True, gain_db=0.0, band=(300.0, 2700.0)):
        if sideband not in ("usb", "lsb"):
            raise ValueError("sideband must be usb or lsb")
        if not 0.0 <= carrier < 1.0:
            raise ValueError("the carrier share must be 0 .. 1")
        self.name = sideband.upper()
        self.rate, self.lsb, self.c, self.delay = rate, sideband == "lsb", carrier, delay
        self.peak = peak_code(power_db)
        self.front = _Front(band, agc, gain_db)
        self.analytic = dsp.Analytic(255)
        self.up = dsp.Resampler(AUDIO_RATE, rate)
        self.z_prev = carrier + 0j
        self.a_tail = np.full(4, carrier)
        self.turn = PhaseTurn(rate, codes_for_levels(np.array([carrier]), self.peak)[0])
        self.latency_s = (self.front.delay + self.analytic.delay) / AUDIO_RATE + self.up.latency / rate

    def process(self, audio):
        x = self.front.process(audio)
        xa = self.analytic.process(x)
        if self.lsb:
            xa = np.conj(xa)
        xa = dsp.clip_magnitude(xa, 1.0)
        z = self.c + (1.0 - self.c) * self.up.process(xa)
        if len(z) == 0:
            return np.zeros(0, dtype=np.uint32)
        env = np.minimum(np.abs(z), 1.0)
        prev = np.concatenate([[self.z_prev], z[:-1]])
        # the gain path later by `delay` updates (linear interpolation for a fraction)
        n = int(np.floor(self.delay))
        frac = self.delay - n
        hist = np.concatenate([self.a_tail, env])
        base = len(self.a_tail)
        a = (1 - frac) * hist[base - n: base - n + len(env)] + frac * hist[base - n - 1: base - n - 1 + len(env)]
        self.a_tail = hist[len(hist) - len(self.a_tail):]
        codes = codes_for_levels(a, self.peak)
        # what the chip will turn the carrier by at these levels is taken out of the frequency beforehand
        f = (np.angle(z * np.conj(prev)) - self.turn.steps(codes)) * self.rate / (2 * np.pi)  # instantaneous frequency in Hz
        self.z_prev = z[-1]
        return pack(f / Q4_HZ, codes)

    def trim(self, ppm):
        self.up.trim = ppm


def idle_record(code=GAIN_WEAKEST):
    return np.array([code << 16], dtype=np.uint32)
