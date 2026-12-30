#!/usr/bin/env python3
"""RESEARCH: the complex baseband that pluto-tx would put on the air, written to a file (nothing is transmitted).

    iqmake.py ssb|psk31|rtty|freedv|rade|fm OUT.cf32 [--wav speech.wav] [--text "..."] [--seconds 10]

pluto-tx's flowgraph runs with a device of its own here, a file instead of a radio (96000 complex samples a second). Play the file with
`espdr-tx -m iq --linear --iq-rate 96000`."""
import argparse
import sys
import time

import _plutotx

RATE = 96000


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=("ssb", "psk31", "rtty", "freedv", "rade", "fm"))
    p.add_argument("out")
    p.add_argument("--wav", help="speech for ssb, freedv, rade and fm")
    p.add_argument("--text", default="CQ CQ de DA2JH DA2JH ESP32 I/Q test pse k")
    p.add_argument("--call", default="DA2JH")
    p.add_argument("--seconds", type=float, default=10.0, help="how long the transmitter is keyed")
    p.add_argument("--pluto-tx", default=str(_plutotx.DEFAULT_DIR))
    args = p.parse_args(argv)
    _plutotx.prepare(args.pluto_tx)

    import numpy as np
    from gnuradio import gr
    from pluto_tx import devices
    from pluto_tx.devices.base import PowerStage, TxDevice
    from pluto_tx.flowgraph import PlutoTxFlowgraph as Flowgraph

    parts = []

    class Sink(gr.sync_block):
        """Takes the samples at the real-time rate, keeps them while keyed."""

        def __init__(self, device):
            gr.sync_block.__init__(self, name="FileSink", in_sig=[np.complex64], out_sig=None)
            self.device, self.due = device, None

        def work(self, input_items, output_items):
            x = input_items[0]
            if self.device.keyed:
                parts.append(x.copy())
            now = time.monotonic()
            if self.due is None or self.due < now - 0.5:
                self.due = now
            self.due += len(x) / RATE
            if self.due > now:
                time.sleep(min(self.due - now, 0.5))
            return len(x)

    class FileDevice(TxDevice):
        device_type = "iqfile"
        display_name = "IQ file"
        connection_kind = "uri"
        DEFAULT_CONNECTION = ""
        frequency_range_hz = (2.32e9, 2.45e9)
        sample_rate_range_hz = (RATE, RATE)
        default_sample_rate_hz = RATE
        default_bandwidth_hz = None
        supports_persistent_sink = True
        supports_frequency_correction = True
        tx_end_loss_s = 0.0
        supported_modes = frozenset({"fm", "ssb", "lsb", "psk31", "rtty", "freedv", "rade"})
        power_stages = (PowerStage(name="gain", label="Gain", kind="continuous_db", min_value=-30.0, max_value=0.0, unit="dB",
                                   is_primary=True, off_value=-30.0),)
        default_power_ceiling = 0.0
        keyed = False

        def build_sink(self):
            return Sink(self)

        def prepare_for_start(self):
            pass

        def set_frequency(self, hz):
            self.frequency_hz = hz

        def _apply_frequency(self):
            pass

        def set_power(self, stage, value):
            pass

        def pre_key(self):
            self.keyed = True

        def post_unkey(self):
            self.keyed = False

        def force_safe_state(self):
            self.keyed = False

        def read_hw_state(self):
            return {"keyed": self.keyed}

        @staticmethod
        def probe_with_timeout(connection, timeout_s=5.0):
            return None

        @staticmethod
        def scan_devices_with_timeout(timeout_s=5.0):
            return {}, None

    devices.DEVICE_REGISTRY["iqfile"] = FileDevice
    mode = getattr(Flowgraph, "MODE_" + args.mode.upper())
    kwargs = dict(device_type="iqfile", frequency=2.35e9, mode=mode, source=Flowgraph.SRC_FILE, wav_path=args.wav)
    if args.mode == "psk31":
        kwargs["psk31_text"] = args.text
    if args.mode == "rtty":
        kwargs["rtty_text"] = args.text
    if args.mode == "freedv":
        kwargs["freedv_callsign"] = args.call
    tb = Flowgraph(**kwargs)
    if tb.mode != mode:
        raise SystemExit(f"iqmake: pluto-tx cannot do {args.mode} here (a library is missing)")
    tb.set_target_power(0.0)
    tb.start()
    try:
        time.sleep(1.0)
        tb.key_ptt()
        time.sleep(args.seconds)
        tb.unkey_ptt()
        time.sleep(0.5)
    finally:
        tb.stop()
        tb.wait()
    x = np.concatenate(parts).astype(np.complex64)
    mag = np.abs(x)
    peak = float(np.percentile(mag, 99.99))
    if peak <= 0:
        raise SystemExit("iqmake: the flowgraph delivered silence")
    x *= 0.999 / max(peak, float(mag.max()))
    x.tofile(args.out)
    rms = float(np.sqrt(np.mean(np.abs(x) ** 2)))
    print(f"{args.out}: {len(x) / RATE:.2f} s at {RATE} Hz, peak was {peak:.3f}, PAPR now {20 * np.log10(0.999 / max(rms, 1e-9)):.1f} dB")


if __name__ == "__main__":
    main(sys.argv[1:])
