"""espdr-tx: transmit FM or SSB voice, RTTY, or a constant-envelope IQ signal (M17, FSK, FM) from an ESP32-S3, ESP32-C3 or ESP32 board on the 13 cm band."""
import argparse
import queue
import re
import signal
import sys
import threading
import time
from pathlib import Path

from . import __version__, audio, board, config, iq, nb, polar, rtty, txlink, txmodes
from .config import LICENCE_NOTICE

ESP32_UPDATE_RATE = 32000       # the first ESP32's UART bridge carries about 150 kB/s, 40000 records a second need 160



class _Default(int):
    """A default that can be told from the same number typed by the user (the first ESP32 has another one)."""


EPILOG = """\
examples:
  espdr-tx -f 2350.000 -i speech.wav                         FM voice from a WAV file
  espdr-tx -f 2350.000 -m usb -i speech.wav                  the same as single sideband (upper)
  espdr-tx -f 2350.000 -m usb -i soundcard                   SSB from the default sound card input
  espdr-tx -f 2350.000 -m fm -i soundcard:2 --power -6       FM from input device 2, 6 dB below the strongest setting
  arecord -f S16_LE -r 16000 -c 1 | espdr-tx -f 2350 -m usb -i - --rate 16000     raw samples from a pipe
  sox music.mp3 -t wav - | espdr-tx -f 2350 -i -             a WAV stream from a pipe
  espdr-tx -f 2350 --test-tone 1000 --duration 5             a 1 kHz tone for 5 seconds
  espdr-tx -f 2350 -m rtty --text "RYRY CQ CQ DE TEST"       RTTY, 45.45 baud, 170 Hz shift (true FSK)
  espdr-tx -f 2350 -m iq -i m17.cf32 --iq-rate 80000         a recorded constant-envelope IQ signal (M17, FSK, FM)
  espdr-tx -f 2350 -m iq --linear -i ssb.cf32 --iq-rate 96000      any IQ signal, amplitude included (experimental)
  espdr-tx -f 2350 -i speech.wav --dry-run                   show what would happen, send nothing
  espdr-tx --list-devices                                    list sound card inputs

The first time, add --accept-licence (the notice you accept is printed). The transmitter firmware is loaded into the board's RAM
automatically when it is not running (this needs the board's UART USB port as well; --no-load forbids it). A reset, or
`--restore`, brings back the receiver from the flash.

An ESP32-C3 needs one USB cable only. Its firmware lives in its flash: the tool writes it there when it finds a C3 without it or with an
older one (--reload writes it again, --no-load forbids it). Writing replaces whatever the C3's flash held.
The first ESP32 needs one USB cable too. Its firmware is loaded into RAM, the flash is not touched (--restore resets it, which starts
what the flash holds). It has no --linear; --update-rate is 32000 and SSB has its own gain curve by default.
esptool is downloaded the first time it is needed, if it is not installed.
"""


def _config_dir():
    return config.config_dir()


def _licence_accepted():
    return config.licence_accepted()


def _accept_licence():
    config.accept_licence(__version__)


def build_parser():
    p = argparse.ArgumentParser(prog="espdr-tx", description=__doc__, epilog=EPILOG,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-V", "--version", action="version", version=f"espdr-tx {__version__}")
    main = p.add_argument_group("what to send")
    main.add_argument("-f", "--freq", type=float, metavar="MHZ", help="carrier frequency in MHz (2320 .. 2450); required")
    main.add_argument("-m", "--mode", choices=("fm", "usb", "lsb", "rtty", "iq"), default="fm",
                      help="fm: narrowband FM; usb or lsb: single sideband; rtty: text as two-tone FSK; iq: a complex baseband signal "
                           "with a constant envelope (M17, FSK, FM) from a file or a pipe, only its frequency is sent (any signal with --linear); for rtty and iq the "
                           "audio, FM and SSB options and --duration do not apply (default fm)")
    src = p.add_argument_group("audio source")
    src.add_argument("-i", "--input", metavar="SOURCE",
                     help="a WAV file, '-' for a pipe on stdin (a WAV stream or raw samples), or 'soundcard' / 'soundcard:DEVICE' "
                          "(DEVICE is a number or part of a name; see --list-devices)")
    src.add_argument("--test-tone", type=float, metavar="HZ", help="send a sine tone instead of an audio source")
    src.add_argument("--list-devices", action="store_true", help="list the sound card inputs and exit")
    src.add_argument("--rate", type=int, metavar="HZ", help="sample rate of raw audio on stdin (required there; sound cards use theirs)")
    src.add_argument("--channels", type=int, default=1, metavar="N", help="channels of raw audio on stdin, mixed to mono (default 1)")
    src.add_argument("--format", default="s16le", choices=sorted(audio.RAW_FORMATS), help="sample format of raw audio on stdin (default s16le)")
    src.add_argument("--loop", action="store_true", help="repeat a file until --duration or Ctrl-C")
    src.add_argument("--gain", type=float, default=0.0, metavar="DB", help="raise (or lower) the audio before the automatic level control (default 0)")
    src.add_argument("--no-agc", action="store_true", help="no automatic level control: the audio is only clipped at full scale")
    lvl = p.add_argument_group("level and tuning")
    lvl.add_argument("--power", type=float, default=0.0, metavar="DB",
                     help="transmit power in dB against the strongest setting, 0 .. -17.9 (default 0). A weaker setting leaves SSB "
                          "less amplitude range and costs quality; the absolute power is not calibrated")
    lvl.add_argument("--ppm", type=float, default=0.0, metavar="PPM",
                     help="the board's crystal error: positive if the board transmits too high. Measure it against a known signal")
    fmg = p.add_argument_group("FM")
    fmg.add_argument("--deviation", type=float, default=2500.0, metavar="HZ", help="peak deviation at full scale audio (default 2500)")
    fmg.add_argument("--no-preemph", action="store_true", help="no pre-emphasis (+6 dB per octave from 300 to 3000 Hz)")
    ssb = p.add_argument_group("SSB")
    ssb.add_argument("--carrier", type=float, default=0.05, metavar="FRACTION",
                     help="the carrier's share of the peak envelope, 0 .. 0.9: 0 suppresses it, 0.05 leaves a faint pilot to tune to (default)")
    ssb.add_argument("--ssb-delay", type=float, default=None, metavar="UPDATES",
                     help="delay of the gain path against the frequency path in updates (default 1.0, on the first ESP32 0.5; "
                          "measured on one board each)")
    rt = p.add_argument_group("RTTY (-m rtty)")
    rt.add_argument("--text", metavar="TEXT", help="the text to send; the typed characters \\r and \\n are sent as carriage return and line feed. "
                                                   "Put your call sign in it: the tool adds none")
    rt.add_argument("--text-file", metavar="FILE", help="send the text of this file ('-' for stdin); line ends are sent as CR LF")
    rt.add_argument("--mark-hz", type=float, default=rtty.MARK_DEFAULT, metavar="HZ",
                    help="the mark tone above -f, 300 .. 2700 (default 2125). -f is the dial frequency of an upper-sideband transmitter, "
                         "as with pluto-tx: the same -f gives the same tones")
    rt.add_argument("--shift-hz", type=float, default=rtty.SHIFT_DEFAULT, metavar="HZ",
                    help="space minus mark, 1 .. 1000 (default 170; common: 170, 425, 850)")
    rt.add_argument("--baud-rate", type=float, default=rtty.BAUD_DEFAULT, metavar="BAUD",
                    help="20 .. 200 (default 45.45; common: 45.45, 50, 75, 100)")
    rt.add_argument("--reverse", action="store_true", help="swap which tone is mark (for a station with flipped polarity)")
    rt.add_argument("--edge", type=float, default=0.2, metavar="BITS",
                    help="rise time of the frequency steps in bit periods, 0 .. 0.5 (default 0.2; 0 = abrupt steps)")
    rt.add_argument("--repeat-count", type=int, default=1, metavar="N", help="send the text N times, 1 .. 999 (default 1)")
    rt.add_argument("--repeat-interval", type=float, default=10.0, metavar="SECONDS",
                    help="pause between two transmissions, 1 .. 86400; the transmitter is off in between (default 10)")
    iqg = p.add_argument_group("IQ input (-m iq)")
    iqg.add_argument("--iq-rate", type=float, metavar="HZ", help="sample rate of the IQ input, at least the update rate; required with -m iq. "
                                                                  "The signal is centred on -f; its envelope is ignored unless --linear is given")
    iqg.add_argument("--iq-format", choices=sorted(iq.FORMATS), default="cf32", help="sample format of the IQ input: cf32 (float32 I and Q, "
                                                                                     "GNU Radio complex), cs16 or cs8 (default cf32)")
    iqg.add_argument("--iq-deviation", type=float, default=4000.0, metavar="HZ",
                     help="the largest frequency excursion of the signal, 0 .. 15000: the transmitter keeps this much of its +-19 kHz range free "
                          "when it moves the LO (default 4000, enough for M17)")
    iqg.add_argument("--linear", action="store_true", help="experimental: send the IQ input with its amplitude, through the chip's I/Q "
                     "playback engine (SSB, PSK31, FreeDV or any other signal a few kHz wide; --iq-rate from 8000, --power -40 .. 0, "
                     "--iq-deviation and --drift do not apply)")
    iqg.add_argument("--iq-correct", type=float, nargs=2, default=(0.0, 0.0), metavar=("GAIN", "PHASE"),
                     help="--linear: image correction of this board, Q' = (1+GAIN) Q + PHASE I (without it the image is about 30 dB down)")
    iqg.add_argument("--dc-correct", type=float, nargs=2, default=(0.0, 0.0), metavar=("I", "Q"),
                     help="--linear: carrier leak correction of this board in DAC units")
    run = p.add_argument_group("session")
    run.add_argument("--duration", type=float, metavar="SECONDS", help="stop after this many seconds (default: until the source ends)")
    run.add_argument("--update-rate", type=int, default=_Default(40000), metavar="HZ",
                     help="records per second sent to the chip, 8000 .. 40000 (default 40000; on a first ESP32 32000)")
    run.add_argument("--thermal", choices=("auto", "off", "sensor", "nominal"), default="auto",
                     help="cancel the carrier's thermal drift with a model of the board: 'sensor' reads the chip's temperature first, 'nominal' assumes its idle "
                          "temperature, 'auto' (default) is 'sensor' if the board has a model file (thermal-SERIAL.json, SERIAL being that of its USB-UART bridge, or thermal.json "
                          "in the configuration directory, or --thermal-model) and 'off' otherwise")
    run.add_argument("--thermal-model", metavar="FILE", help="JSON file with the thermal model's numbers of this board (see espdr.thermal.DEFAULT and scripts/drift/fit_thermal.py); "
                                                              "without it 'sensor' and 'nominal' use the built-in numbers of the first tested board (of an S3 or of a C3)")
    run.add_argument("--drift", type=int, default=None, metavar="HZ",
                     help="thermal frequency drift to cancel at switch-on, measured on one S3 board (default 210, on an ESP32-C3 0; 0 = off)")
    run.add_argument("--dry-run", action="store_true", help="show the settings and send nothing (the board is not touched)")
    run.add_argument("--accept-licence", action="store_true", help="confirm the notice that is printed (needed once)")
    run.add_argument("-q", "--quiet", action="store_true", help="no progress line")
    run.add_argument("-v", "--verbose", action="store_true", help="more detail")
    brd = p.add_argument_group("board")
    brd.add_argument("--port", metavar="DEVICE", help="the board's native USB port; a first ESP32's only port (default: find it)")
    brd.add_argument("--bridge-port", metavar="DEVICE", help="the board's USB-UART port, used to load the firmware (default: find it)")
    brd.add_argument("--no-load", action="store_true", help="do not load firmware: fail if the transmitter is not running")
    brd.add_argument("--reload", action="store_true", help="load the transmitter firmware even if it is running")
    brd.add_argument("--native", action="store_true", help="load through the native port (board without a UART port: hold BOOT, tap RESET)")
    brd.add_argument("--image", metavar="FILE", help="use this transmitter image instead of the one of the package")
    brd.add_argument("--restore", action="store_true", help="when done, reset the board so that it boots the receiver from its flash")
    p.add_argument("--selftest", action="store_true", help="check the signal processing without hardware and exit")
    return p


def _modulator(args, power_db, plan=None):
    if args.mode == "iq":
        return polar.IqModulator(args.iq_rate, rate=args.update_rate, power_db=power_db, static_hz=plan["static_hz"])
    if args.mode == "rtty":
        return txmodes.FskModulator(rate=args.update_rate, power_db=power_db, static_hz=plan["static_hz"])
    if args.mode == "fm":
        return txmodes.FmModulator(rate=args.update_rate, deviation=args.deviation, power_db=power_db, preemph=not args.no_preemph,
                                   agc=not args.no_agc, gain_db=args.gain)
    return txmodes.SsbModulator(rate=args.update_rate, sideband=args.mode, carrier=args.carrier, power_db=power_db,
                                delay=1.0 if args.ssb_delay is None else args.ssb_delay, agc=not args.no_agc, gain_db=args.gain)


def _blocks(args, stop):
    """(8 kHz audio blocks as a generator, the sound card source or None, a description)."""
    if args.test_tone:
        return audio.test_tone(args.test_tone, 0.5), None, f"test tone {args.test_tone:g} Hz"
    src = audio.open_source(args.input, rate=args.rate, channels=args.channels, fmt=args.format)
    live = isinstance(src, audio.SoundCardSource)
    desc = f"sound card {src.name!r} at {src.rate} Hz" if live else f"{args.input if args.input != '-' else 'stdin'} ({src.rate} Hz)"
    mono = audio.Mono8k(src)
    can_loop = args.loop and not live and args.input != "-"

    def gen():
        while not stop.is_set():
            for b in mono.blocks():
                yield b
                if stop.is_set():
                    return
            if not can_loop:
                return
            mono.source.close()
            mono.source = audio.open_source(args.input, rate=args.rate, channels=args.channels, fmt=args.format)
    return gen(), (mono if live else None), desc


def _rtty_text(args):
    if args.text_file:
        raw = sys.stdin.read() if args.text_file == "-" else Path(args.text_file).read_text(errors="replace")
        return re.sub(r"\r?\n", "\r\n", raw)
    return args.text.replace("\\r", "\r").replace("\\n", "\n")


def _check_rtty(args):
    """Arguments of -m rtty; returns the text."""
    if (args.text is None) == (args.text_file is None):
        raise SystemExit("espdr-tx: -m rtty needs exactly one of --text and --text-file")
    if args.input or args.test_tone:
        raise SystemExit("espdr-tx: -m rtty sends text; -i and --test-tone are for the audio modes")
    if not 300 <= args.mark_hz <= 2700:
        raise SystemExit("espdr-tx: --mark-hz must be between 300 and 2700")
    if not 1 <= args.shift_hz <= 1000:
        raise SystemExit("espdr-tx: --shift-hz must be between 1 and 1000")
    if not 20 <= args.baud_rate <= 200:
        raise SystemExit("espdr-tx: --baud-rate must be between 20 and 200")
    if not 0 <= args.edge <= 0.5:
        raise SystemExit("espdr-tx: --edge must be between 0 and 0.5")
    if not 1 <= args.repeat_count <= 999:
        raise SystemExit("espdr-tx: --repeat-count must be between 1 and 999")
    if not 1 <= args.repeat_interval <= 86400:
        raise SystemExit("espdr-tx: --repeat-interval must be between 1 and 86400")
    text = _rtty_text(args)
    if rtty.estimate_duration(text, args.baud_rate) > 3500:
        raise SystemExit("espdr-tx: the text takes more than 3500 s to send; the chip ends a transmission after 3600 s. Send it in parts")
    return text


def _rtty_plan(args):
    """Where the two tones go. The lower tone is -f + mark; the board's LO is moved to a PLL word that is easy to program (txlink.choose_lo)
    and a constant in every record makes up for the move, as far as the records reach (about +-19 kHz). The LO is the one the PLL word
    really programs, and the constant and the shift are whole record units (28.6 Hz): the tones are within about 15 Hz of the wanted ones."""
    ppm = 1.0 + args.ppm * 1e-6
    low = args.freq * 1e6 + args.mark_hz
    if low < txlink.TX_MIN_HZ or low + args.shift_hz > txlink.TX_MAX_HZ:
        raise SystemExit(f"espdr-tx: the tones ({low / 1e6:.6f} and {(low + args.shift_hz) / 1e6:.6f} MHz) are outside 2320 .. 2450 MHz")
    lo_hz, _ = txlink.choose_lo(low / ppm)
    lo_real = txlink.word_hz(txlink.lo_word(lo_hz)) * ppm
    unit = txmodes.Q4_HZ * ppm                                          # one record unit on the air
    shift_q4 = max(1, int(round(args.shift_hz / unit)))
    static_q4 = int(round((low - lo_real) / unit))
    clamped = min(max(static_q4, -txmodes.MAX_Q4), txmodes.MAX_Q4 - shift_q4)
    low_real = lo_real + clamped * unit
    return dict(lo_hz=lo_hz, static_hz=clamped * txmodes.Q4_HZ, shift_nominal=shift_q4 * txmodes.Q4_HZ, low_hz=low_real,
                shift_real=shift_q4 * unit, miss_hz=low_real - low)


def _check_iq(args):
    """Arguments of -m iq."""
    if not args.input or args.input == "soundcard" or args.input.startswith("soundcard:") or args.test_tone:
        raise SystemExit("espdr-tx: -m iq reads a file or '-' (a pipe) with -i; a sound card and --test-tone are for the audio modes")
    if not args.iq_rate:
        raise SystemExit("espdr-tx: -m iq needs --iq-rate, the sample rate of the IQ input")
    if args.iq_rate < args.update_rate:
        raise SystemExit(f"espdr-tx: --iq-rate must be at least the update rate ({args.update_rate} Hz)")
    if args.iq_rate > 20e6:
        raise SystemExit("espdr-tx: --iq-rate above 20 MHz is not supported")
    if not 0 <= args.iq_deviation <= 15000:
        raise SystemExit("espdr-tx: --iq-deviation must be between 0 and 15000")


def _iq_plan(args):
    """Where the LO goes and what the records add so that the signal sits on -f (txlink.plan_lo), with room left for its deviation."""
    p = txlink.plan_lo(args.freq * 1e6, args.ppm, args.iq_deviation)
    if not txlink.TX_MIN_HZ <= p["lo_hz"] <= txlink.TX_MAX_HZ:
        raise SystemExit(f"espdr-tx: {args.freq:g} MHz is too close to the edge of 2320 .. 2450 MHz")
    return p


def _model_names(args):
    return config.model_names(args.bridge_port, getattr(args, "c3_mac", None), getattr(args, "esp32_mac", None))


def _board_model(args):
    return config.board_model(args.bridge_port, getattr(args, "c3_mac", None), getattr(args, "esp32_mac", None))


def _thermal(args, session, out, rate=None):
    """The drift correction for this transmission (espdr.thermal.Thermal) or None. 'auto' switches it on when the board has a model file."""
    from . import thermal
    mode, path = args.thermal, args.thermal_model
    if mode == "auto":
        path = path or _board_model(args)
        if not path:
            if args.verbose:
                print(f"thermal drift correction is off: no model file for this board (looked for {' or '.join(_model_names(args))} in {_config_dir()})", file=out)
            return None
        mode = "sensor"
    if mode == "off":
        return None
    try:
        params = thermal.load_params(path, thermal.C3_DEFAULT if getattr(args, "c3_mac", None) else thermal.DEFAULT)
    except (OSError, ValueError) as e:
        raise SystemExit(f"espdr-tx: cannot read the thermal model {path}: {e}")
    start_c = params["idle"]
    if mode == "sensor":
        try:
            start_c = session.chip_temperature()
        except (nb.CommandError, OSError) as e:
            print(f"warning: the chip's temperature could not be read ({e}); assuming {start_c:g} C", file=out)
    rate = rate or args.update_rate
    c = thermal.Thermal(start_c, rate, args.freq * 1e6, params)
    peak = max(abs(c.correction_hz(int(rate * 150))))
    print(f"thermal drift correction ({path or 'built-in model'}): chip {start_c:.1f} C {'(read)' if mode == 'sensor' else '(assumed)'}, "
          f"up to {peak:.0f} Hz within 150 s", file=out)
    return c


def _transmit(args, out, mod, session, lo_hz, stop, interrupted, blocks, live, stream):
    """One transmission: configure and begin the chip, feed it, report. Returns (the chip's summary, ended by the user)."""
    import numpy as np
    correct = _thermal(args, session, out)
    if correct and getattr(args, "c3_mac", None):
        # The records' frequency field ends at +-19.2 kHz, and an SSB signal needs all of it for the jumps at the envelope's nulls: a
        # correction of some kHz in the records cuts them off on one side (intermodulation). So the middle of what it will be in the first
        # 90 s goes into the LO, and the records carry only what is left.
        ahead = correct.correction_hz(int(correct.rate * 90))
        lo_hz, correct.offset_hz = txlink.shift_lo(lo_hz, float(ahead.max() + ahead.min()) / 2)
    drift_hz = args.drift if args.drift is not None else 0 if getattr(args, "c3_mac", None) or getattr(args, "esp32_mac", None) else 210
    session.configure(lo_hz, args.update_rate, drift_hz=drift_hz, limit_s=3600)
    session.begin(expect_word=txlink.lo_word(lo_hz))

    q = queue.Queue(maxsize=64)
    err = []
    level = [-120.0]                                     # input level in dBFS of the last audio block, shown in the progress line

    def producer():
        try:
            for b in blocks:
                if stream is None:
                    level[0] = 20 * np.log10(max(float(np.sqrt(np.mean(np.square(b)))), 1e-6))
                r = mod.process(b)
                q.put(correct.apply(r) if correct else r)
            if stream is None:
                for _ in range(10):                          # flush the filters with silence
                    r = mod.process(np.zeros(160))
                    q.put(correct.apply(r) if correct else r)
        except Exception as e:                                   # noqa: BLE001 - reported by the main thread
            err.append(e)
        finally:
            q.put(None)

    th = threading.Thread(target=producer, daemon=True)
    th.start()
    started = time.monotonic()
    last_print = [0.0]
    warned = [False]
    trim = [0.0]
    by_user = [False]

    def on_status(ev):
        if live is not None:
            e = (ev["fill"] - 8000) / 8000.0
            trim[0] = max(-1000.0, min(1000.0, trim[0] + 5.0 * e))     # follow the sound card's clock
            live.trim(trim[0])
        now = time.monotonic()
        if not args.quiet and now - last_print[0] > 0.5:
            last_print[0] = now
            what = f"sent {100 * stream.fraction():3.0f} %" if stream is not None else f"audio {level[0]:6.1f} dBFS"
            print(f"\r  on air {now - started:6.1f} s   {what}   buffer {ev['fill'] * 1000 // args.update_rate:4d} ms   underruns {ev['underruns']}   late {ev['late']}   ",
                  end="", file=out, flush=True)
            if stream is None and level[0] < -70 and now - started > 3 and not warned[0]:
                warned[0] = True
                print("\nwarning: almost no audio arrives (input level below -70 dBFS). Is the microphone muted or the wrong input chosen? "
                      "See --list-devices and -i soundcard:NUMBER.", file=out)
        if stream is None and args.duration and now - started >= args.duration:
            by_user[0] = True
            stop.set()

    def on_sigint(*_):
        interrupted.set()
        by_user[0] = True
        stop.set()

    old = signal.signal(signal.SIGINT, on_sigint)
    try:
        summary = session.stream(q, target_fill=8000, on_status=on_status, stop=stop)
    finally:
        signal.signal(signal.SIGINT, old)
        stop.set()
    print("", file=out)
    if err:
        raise SystemExit(f"espdr-tx: {err[0]}")
    print(f"done: {txlink.END_REASONS.get(summary['reason'], summary['reason'])}; underruns {summary['underruns']}, late updates {summary['late']}", file=out)
    return summary, by_user[0]


def _mac(link):
    """The MAC of the chip on `link`, 12 hex digits: the model files of an ESP32-C3 and of a first ESP32 are named after it."""
    low, high = link.command(nb.CTL_INFO, 1)[1], link.command(nb.CTL_INFO, 2)[1]
    return (low.to_bytes(4, "little") + high.to_bytes(2, "little")).hex()


def _run_linear(args, out):
    """-m iq --linear: the input with its amplitude, through the chip's I/Q playback engine (espdr.iqengine)."""
    from . import iqengine
    if args.mode != "iq":
        raise SystemExit("espdr-tx: --linear belongs to -m iq")
    if args.freq is None:
        raise SystemExit("espdr-tx: --freq is required")
    if not args.input or args.input.startswith("soundcard") or args.test_tone:
        raise SystemExit("espdr-tx: -m iq reads a file or '-' (a pipe) with -i; a sound card and --test-tone are for the audio modes")
    if not args.iq_rate or not 8000 <= args.iq_rate <= 20e6:
        raise SystemExit("espdr-tx: --linear needs --iq-rate, 8000 .. 20000000 samples per second")
    lowest, highest = txlink.TX_MIN_HZ + iqengine.EDGE_HZ, txlink.TX_MAX_HZ - iqengine.EDGE_HZ
    if not lowest <= args.freq * 1e6 <= highest:
        raise SystemExit(f"espdr-tx: with --linear -f must be {lowest / 1e6:.2f} .. {highest / 1e6:.2f} MHz")
    lo_hz, actual, offset = iqengine.tune(args.freq * 1e6, args.ppm)
    if not lowest <= lo_hz <= highest:
        raise SystemExit(f"espdr-tx: {args.freq:g} MHz is too close to the edge of the band")
    try:
        shaper = iqengine.Shaper(args.iq_rate, args.power, offset, args.iq_correct[0], args.iq_correct[1], tuple(args.dc_correct))
    except ValueError as e:
        raise SystemExit(f"espdr-tx: {e}")
    print(f"espdr-tx {__version__}: IQ with amplitude ({args.iq_rate:g} samples/s, {args.iq_format}) on {args.freq:.6f} MHz (LO {actual / 1e6:.6f} MHz, "
          f"{offset:+.0f} Hz added to the samples), power {args.power:g} dB", file=out)
    if not (_licence_accepted() or args.accept_licence):
        print(LICENCE_NOTICE, file=out)
        raise SystemExit("espdr-tx: read the notice above; run once with --accept-licence to confirm it")
    if args.accept_licence and not _licence_accepted():
        _accept_licence()
    src = iq.open_iq(args.input, args.iq_rate, args.iq_format)
    if args.dry_run:
        print(f"dry run: would send IQ {src.name}; nothing is sent and the board is not touched", file=out)
        return 0
    port = board.ensure(board.TX, port=args.port, bridge=args.bridge_port, load="never" if args.no_load else ("always" if args.reload else "auto"),
                        native=args.native, image=args.image, log=lambda m: print(m, file=out), need=board.CTL_BUILD_TX_IQ)
    link = nb.open_link(port)
    c3 = bool(board.last_flags & board.CTL_BUILD_C3)
    if c3:
        args.c3_mac = _mac(link)
    session = txlink.Session(link)
    model = _thermal(args, session, out, iqengine.HOST_RATE)
    heat = None
    if model and c3:
        # the I/Q path's own switch-on rise (iq_early_*) was measured on an S3: keep the model's own rise, and no memory between runs
        model.p = dict(model.p, iq_early_hz=model.p["early_hz"], iq_early_lag=0.0)
        shaper.drift = iqengine.Drift(model)
    elif model:
        model_file = args.thermal_model or _board_model(args)
        if model_file:                                       # remembers how warm the last transmission left the chip
            heat = config.heat_file(model_file)
        shaper.drift = iqengine.Drift(model, heat)
    stop, q, err = threading.Event(), queue.Queue(maxsize=16), []

    def producer():
        try:
            for block in src.blocks():
                if stop.is_set():
                    break
                q.put(shaper.process(block))
        except Exception as e:                                   # noqa: BLE001 - reported by the main thread
            err.append(e)
        finally:
            q.put(None)

    threading.Thread(target=producer, daemon=True).start()
    session.configure_iq(lo_hz, limit_s=3600)
    session.begin_iq(expect_word=txlink.lo_word(lo_hz))
    started, last = time.monotonic(), [0.0]

    def on_status(ev):
        if not args.quiet and time.monotonic() - last[0] > 0.5:
            last[0] = time.monotonic()
            print(f"\r  on air {last[0] - started:6.1f} s   sent {100 * src.fraction():3.0f} %   buffer {ev['fill'] * 1000 // iqengine.HOST_RATE:4d} ms   "
                  f"underruns {ev['underruns']}   late {ev['late']}   ", end="", file=out, flush=True)

    old = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        summary = session.stream(q, target_fill=iqengine.TARGET_FILL, on_status=on_status, stop=stop)
    finally:
        signal.signal(signal.SIGINT, old)
        by_user = stop.is_set()
        stop.set()
        if shaper.drift:
            shaper.drift.save()
    print("", file=out)
    if err:
        raise SystemExit(f"espdr-tx: {err[0]}")
    print(f"done: {txlink.END_REASONS.get(summary['reason'], summary['reason'])}; underruns {summary['underruns']}, late banks {summary['late']}"
          + (f", {shaper.clipped} samples limited to full scale" if shaper.clipped else ""), file=out)
    if args.restore:
        print("resetting the board: it boots what its flash holds", file=out)
        if not board.reset(args.bridge_port):
            print("no UART port found; unplug and replug the board (or press RESET) to get the receiver back", file=out)
    return 0 if summary["reason"] in (0, 2) or by_user else 1


def run(args, out=None):
    out = out or sys.stderr
    if args.selftest:
        return selftest()
    if args.list_devices:
        for line in audio.list_devices() or ["  (no sound card input found)"]:
            print(line)
        return 0
    if args.linear:
        return _run_linear(args, out)
    is_rtty, is_iq = args.mode == "rtty", args.mode == "iq"
    if args.freq is None:
        raise SystemExit("espdr-tx: --freq is required (for example: espdr-tx -f 2350 -i speech.wav); see espdr-tx -h")
    if is_rtty:
        text = _check_rtty(args)
    else:
        if args.text is not None or args.text_file is not None or args.repeat_count != 1:
            raise SystemExit("espdr-tx: --text, --text-file and --repeat-count belong to -m rtty")
        if is_iq:
            _check_iq(args)
        elif args.iq_rate is not None:
            raise SystemExit("espdr-tx: --iq-rate belongs to -m iq")
        elif not args.input and not args.test_tone:
            raise SystemExit("espdr-tx: give an audio source with -i (a WAV file, '-' for stdin, or 'soundcard') or use --test-tone")
    if not txlink.TX_MIN_HZ / 1e6 <= args.freq <= txlink.TX_MAX_HZ / 1e6:
        raise SystemExit(f"espdr-tx: {args.freq:g} MHz is outside 2320 .. 2450 MHz, the only range this transmitter sends in")
    if not 8000 <= args.update_rate <= 40000 or args.update_rate % 8000:
        raise SystemExit("espdr-tx: --update-rate must be 8000, 16000, 24000, 32000 or 40000")
    if not 0 <= args.carrier <= 0.9:
        raise SystemExit("espdr-tx: --carrier must be between 0 and 0.9")
    plan = _rtty_plan(args) if is_rtty else _iq_plan(args) if is_iq else None
    txmodes.use_gain_curve()  # the S3's; replaced below if the board turns out to be a C3
    try:
        mod = _modulator(args, args.power, plan)
    except ValueError as e:
        raise SystemExit(f"espdr-tx: {e}")

    if is_rtty:
        lo_hz = plan["lo_hz"]
        frames = rtty.message_frames(text, args.baud_rate)
        duration = rtty.duration_s(frames, args.baud_rate)
        low_hz = plan["low_hz"]
        mark_is = "high" if args.reverse else "low"
        print(f"espdr-tx {__version__}: RTTY (FSK) low tone {low_hz / 1e6:.6f} MHz, high tone {(low_hz + plan['shift_real']) / 1e6:.6f} MHz "
              f"(shift {plan['shift_real']:.1f} Hz, mark is the {mark_is} tone), {args.baud_rate:g} baud, {len(text)} characters, about {duration:.1f} s, "
              f"power {args.power:g} dB, gain code {txmodes.peak_code(args.power)}, edge {args.edge:g} bit, {args.update_rate} updates/s", file=out)
        if abs(plan["miss_hz"]) > 20:
            print(f"warning: the PLL word cannot reach the wanted frequency here; the tones are {plan['miss_hz']:+.0f} Hz off. "
                  f"Tune your receiver to the tones above, or change -f by a few kHz", file=out)
    elif is_iq:
        lo_hz = plan["lo_hz"]
        print(f"espdr-tx {__version__}: IQ input ({args.iq_rate:g} samples/s, {args.iq_format}) centred on {plan['center_hz'] / 1e6:.6f} MHz, "
              f"power {args.power:g} dB, gain code {txmodes.peak_code(args.power)}, excursions up to {args.iq_deviation:g} Hz kept free, "
              f"{args.update_rate} updates/s", file=out)
        if abs(plan["miss_hz"]) > 20:
            print(f"warning: the PLL word cannot reach the wanted frequency here; the signal is {plan['miss_hz']:+.0f} Hz off. "
                  f"Change -f by a few kHz or tune your receiver to {plan['center_hz'] / 1e6:.6f} MHz", file=out)
    else:
        # the carrier the board has to produce: the request corrected for the crystal, moved a little if its PLL word is near a byte boundary
        want_hz = args.freq * 1e6 / (1.0 + args.ppm * 1e-6)
        lo_hz, shift = txlink.choose_lo(want_hz)
        actual = lo_hz * (1.0 + args.ppm * 1e-6) / 1e6
        print(f"espdr-tx {__version__}: {mod.name} voice at {actual:.4f} MHz"
              + (f" (you asked for {args.freq:.4f}; the PLL word allows only this near it)" if abs(actual - args.freq) > 0.00005 else "")
              + f", power {args.power:g} dB, gain codes {txmodes.peak_code(args.power)}..{txmodes.GAIN_WEAKEST}"
              + (f", carrier {args.carrier:g}" if args.mode != "fm" else f", deviation {args.deviation:g} Hz")
              + f", {args.update_rate} updates/s", file=out)
        if args.power < -9 and args.mode != "fm":
            print(f"note: at {args.power:g} dB the SSB amplitude range shrinks to {txmodes.RANGE_DB + args.power:.1f} dB; expect more distortion", file=out)
    if not (_licence_accepted() or args.accept_licence):
        print(LICENCE_NOTICE, file=out)
        raise SystemExit("espdr-tx: read the notice above; run once with --accept-licence to confirm it")
    if args.accept_licence and not _licence_accepted():
        _accept_licence()

    def sources():
        stop = threading.Event()
        if is_rtty:
            stream = rtty.OffsetStream(frames, args.update_rate, args.baud_rate, plan["shift_nominal"], args.reverse, args.edge)
            return stop, stream.blocks(), None, f"RTTY text, {len(text)} characters", stream
        if is_iq:
            src = iq.open_iq(args.input, args.iq_rate, args.iq_format)
            return stop, src.blocks(), None, f"IQ {src.name} ({args.iq_rate:g} Hz, {args.iq_format})", src
        blocks, live, desc = _blocks(args, stop)
        return stop, blocks, live, desc, None

    stop, blocks, live, desc, stream = sources()
    if args.dry_run:
        print(f"dry run: would send {desc}; nothing is sent and the board is not touched", file=out)
        return 0
    print(f"source: {desc}", file=out)
    port = board.ensure(board.TX, port=args.port, bridge=args.bridge_port, load="never" if args.no_load else ("always" if args.reload else "auto"),
                        native=args.native, image=args.image, log=lambda m: print(m, file=out))
    c3 = bool(board.last_flags & board.CTL_BUILD_C3)
    esp32 = bool(board.last_flags & board.CTL_BUILD_ESP32)
    if c3 or esp32:
        if c3:
            print("ESP32-C3: using its gain curve", file=out)
            txmodes.use_gain_curve(txmodes.GAIN_CURVE_C3)
        else:
            txmodes.use_gain_curve(txmodes.GAIN_CURVE_ESP32, txmodes.PHASE_MODEL_ESP32)
            if args.ssb_delay is None:
                args.ssb_delay = 0.5
            if isinstance(args.update_rate, _Default):
                args.update_rate = ESP32_UPDATE_RATE
                if is_rtty:
                    stop, blocks, live, desc, stream = sources()         # the text's frequency steps are made for the update rate
            # the line above was printed before the board was known: these two numbers are this chip's
            print(f"ESP32: using its gain curve (strongest gain code {txmodes.peak_code(args.power)}) and {args.update_rate} updates/s, "
                  f"which its serial link keeps up with", file=out)
        try:
            mod = _modulator(args, args.power, plan)
        except ValueError as e:
            raise SystemExit(f"espdr-tx: {e}")
    link = nb.open_link(port, board.ESP32_BAUD) if esp32 else nb.open_link(port)
    if c3:
        args.c3_mac = _mac(link)
    if esp32:
        args.esp32_mac = _mac(link)
    session = txlink.Session(link)
    interrupted = threading.Event()
    summary, by_user = None, False
    for n in range(args.repeat_count):
        if n:
            print(f"pause of {args.repeat_interval:g} s; the transmitter is off", file=out)
            if interrupted.wait(args.repeat_interval):
                break
            stop, blocks, live, desc, stream = sources()
            print(f"source: {desc} (transmission {n + 1} of {args.repeat_count})", file=out)
        summary, by_user = _transmit(args, out, mod, session, lo_hz, stop, interrupted, blocks, live, stream)
        if interrupted.is_set() or summary["reason"] not in (0, 2):
            break
    if args.restore and c3:
        print("--restore: nothing to do, the ESP32-C3 keeps its transmitter firmware", file=out)
    elif args.restore:
        print("resetting the board: it boots what its flash holds", file=out)
        link.ser.close()
        if not board.reset(port if esp32 else args.bridge_port):
            print("no UART port found; unplug and replug the board (or press RESET) to get the receiver back", file=out)
    return 0 if summary is None or summary["reason"] in (0, 2) or by_user else 1


def selftest():
    """No hardware: modulators against an ideal polar transmitter, the session against a simulated chip."""
    import numpy as np
    from . import sim
    ok = True

    def check(name, good, detail=""):
        nonlocal ok
        ok &= bool(good)
        print(f"{name}: {'OK' if good else 'FAIL'} {detail}")

    def ideal(rec, rate=40000):
        q4 = (rec & 0xFFFF).astype(np.uint16).view(np.int16).astype(float)
        ph = 2 * np.pi * np.cumsum(q4 * txmodes.Q4_HZ) / rate
        amp = 10 ** (-(txmodes.RANGE_DB - txmodes.db_of_code(((rec >> 16) & 0xFF).astype(float))) / 20)
        return np.roll(amp, -1) * np.exp(1j * ph)

    t = np.arange(8000) / 8000.0
    x = 0.5 * np.sin(2 * np.pi * 700 * t) + 0.5 * np.sin(2 * np.pi * 1700 * t)
    for carrier in (0.55, 0.05, 0.0):
        m = txmodes.SsbModulator(carrier=carrier, agc=False)
        rec = np.concatenate([m.process(x[i:i + 160]) for i in range(0, len(x), 160)])
        s = ideal(rec)[8000:-2000]
        sp = np.abs(np.fft.fftshift(np.fft.fft(s * np.hanning(len(s)))))
        f = np.fft.fftshift(np.fft.fftfreq(len(s), 1 / 40000))
        line = lambda hz: sp[np.abs(f - hz) < 40].max()
        r = 20 * np.log10(min(line(700), line(1700)) / max(line(-700), line(-1700)))
        check(f"SSB two-tone, carrier {carrier:g}: unwanted sideband", r > 40, f"{r:.1f} dB below the wanted tones")
    m = txmodes.FmModulator(deviation=2500, agc=False, preemph=False)
    rec = np.concatenate([m.process(0.8 * np.sin(2 * np.pi * 1000 * t)[i:i + 160]) for i in range(0, 8000, 160)])
    dev = np.abs((rec[len(rec) // 2:] & 0xFFFF).astype(np.uint16).view(np.int16)).max() * txmodes.Q4_HZ
    check("FM deviation", abs(dev - 2000) < 200, f"{dev:.0f} Hz for 0.8 of 2500 Hz (the band-pass is not flat at 1 kHz)")
    audio_hz = 2500 * 0.8 * np.sin(2 * np.pi * 1000 * np.arange(8000) / 40000)
    fm_iq = np.exp(2j * np.pi * np.cumsum(np.repeat(audio_hz, 2)) / 80000)                    # FM at 80 kHz, as an IQ file would hold it
    im = polar.IqModulator(80000)
    rec = np.concatenate([im.process(fm_iq[i:i + 1600]) for i in range(0, len(fm_iq), 1600)])
    f = (rec[100:] & 0xFFFF).astype(np.uint16).view(np.int16) * txmodes.Q4_HZ
    check("IQ input", np.sqrt(np.mean((f - audio_hz[100:len(f) + 100]) ** 2)) < 60, f"FM IQ comes back within {np.sqrt(np.mean((f - audio_hz[100:len(f) + 100]) ** 2)):.0f} Hz rms")
    check("power setting", [txmodes.peak_code(p) for p in (0, -6, -12)] == [64, 87, 107], "codes for 0, -6, -12 dB")

    text = "RYRY DE TEST 123. CQ (OK)?"
    stream = rtty.OffsetStream(rtty.message_frames(text), 40000, rtty.BAUD_DEFAULT, 6 * txmodes.Q4_HZ)
    m = txmodes.FskModulator(static_hz=-3000.0)
    rec = np.concatenate([m.process(b) for b in stream.blocks()])
    sig = ideal(rec)
    inst = np.angle(sig[1:] * np.conj(sig[:-1])) * 40000 / (2 * np.pi)
    check("RTTY text through the polar model", rtty.decode_frequency(inst, 40000) == text and len({int(r >> 16) for r in rec}) == 1,
          f"{len(text)} characters")

    lo, _ = txlink.choose_lo(2_350_000_000)
    esp = sim.SimTx()
    s = txlink.Session(nb.Link(esp))
    s.configure(lo, 40000, 210, 60)
    s.begin(expect_word=txlink.lo_word(lo))
    m = txmodes.SsbModulator(carrier=0.05)
    q = queue.Queue()
    recs = [m.process(x[i:i + 160]) for i in range(0, len(x), 160)]
    for r in recs:
        q.put(r)
    q.put(None)
    summary = s.stream(q)
    sent = np.concatenate(recs)
    same = np.array_equal(np.array(esp.played[:len(sent)], dtype=np.uint32), sent)
    check("session against the simulated chip", summary["reason"] == 0 and summary["underruns"] == 0 and same,
          f"{len(sent)} records, end: {txlink.END_REASONS[summary['reason']]}")
    from . import iqengine
    sim_iq = sim.SimTx(speed=1.0)          # real time: at ten times the speed the simulated ring holds only 8 ms
    s = txlink.Session(nb.Link(sim_iq))
    lo, actual, offset = iqengine.tune(2_350_000_000, 2.0)
    s.configure_iq(lo, 60)
    s.begin_iq(expect_word=txlink.lo_word(lo))
    shaper = iqengine.Shaper(iqengine.HOST_RATE, -6.0, offset)
    recs = [shaper.process(0.9 * np.exp(2j * np.pi * 700 * np.arange(a, a + 2000) / iqengine.HOST_RATE)) for a in range(0, 20000, 2000)]
    q = queue.Queue()
    for r in recs:
        q.put(r)
    q.put(None)
    summary = s.stream(q, target_fill=iqengine.TARGET_FILL)
    sent = np.concatenate(recs)
    same = np.array_equal(np.array(sim_iq.played[:len(sent)], dtype=np.uint32), sent)
    check("I/Q session against the simulated chip", summary["reason"] == 0 and summary["underruns"] == 0 and same,
          f"{len(sent)} records, end: {txlink.END_REASONS[summary['reason']]}")
    for hz in (2_320_000_000, 2_385_000_000, 2_449_999_000):
        lo2, shift = txlink.choose_lo(hz)
        check(f"LO choice near {hz / 1e6:.3f} MHz", txlink.TX_LOW_MARGIN <= txlink.lo_word(lo2) & 0xFF <= 255 - txlink.TX_LOW_MARGIN and abs(shift) <= 22_000,
              f"moved by {shift / 1e3:+.1f} kHz")
    print("SELFTEST", "PASSED" if ok else "FAILED")
    return 0 if ok else 1


def main(argv=None):
    args = build_parser().parse_args(argv)
    board.VERBOSE = bool(args.verbose)
    try:
        return run(args)
    except (board.BoardError, txlink.TxError, audio.AudioError, iq.IqError, nb.ProtocolError) as e:
        print(f"espdr-tx: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
