"""Where the tools keep their settings, and what every front end (the command line, other programs that use the transmitter) needs to know
about them: the licence acceptance, the thermal model file of a board, what an I/Q session remembers and the board's I/Q correction."""
import json
import os
from pathlib import Path

LICENCE_NOTICE = """\
Transmitting takes an amateur radio licence, and you are responsible for what you send. This transmitter is a Wi-Fi chip's
test tone, steered in frequency and amplitude; it was measured on one board only. Its power is not calibrated (some microwatts
at the antenna of a plain dev board, an estimate), its harmonics and spurious emissions were not measured, and its frequency
is only as good as the board's crystal (up to +-24 kHz; correct it with --ppm). It sends only inside 2320..2450 MHz.
"""


def config_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "espdr"


def licence_accepted():
    return (config_dir() / "licence-accepted").exists()


def accept_licence(version=""):
    d = config_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "licence-accepted").write_text(f"accepted with espdr-tx {version}\n")


def model_names(bridge_port=None, c3_mac=None, esp32_mac=None):
    """The names of the thermal model files of the board, best first: thermal-<serial number of its USB-UART bridge>.json, then
    thermal.json. (The native port reports the same serial number on every board while the firmware runs, the bridge's differs.) With
    several boards attached the bridge must be named with `bridge_port`.

    An ESP32-C3 (`c3_mac`, 12 hex digits, as its firmware reports it) has no bridge, and the other models are of ESP32-S3 boards:
    only thermal-c3-<MAC>.json is its own."""
    if c3_mac:
        return [f"thermal-c3-{c3_mac}.json"]
    if esp32_mac:
        return [f"thermal-esp32-{esp32_mac}.json"]     # its bridge (often a CH340) has no serial number to name it by
    from serial.tools import list_ports

    from . import board
    bridges = [p for p in list_ports.comports() if (p.vid, p.pid) in board.BRIDGES and p.serial_number]
    if bridge_port:
        bridges = [p for p in bridges if p.device == bridge_port]
    return ([f"thermal-{bridges[0].serial_number}.json"] if len(bridges) == 1 else []) + ["thermal.json"]


def board_model(bridge_port=None, c3_mac=None, esp32_mac=None):
    """The path of the board's thermal model file, or None if it has none."""
    for n in model_names(bridge_port, c3_mac, esp32_mac):
        if (config_dir() / n).exists():
            return str(config_dir() / n)
    return None


def heat_file(model_path):
    """Where an I/Q session remembers how warm it left the chip (iqengine.Drift's `state`), next to the board's thermal model file."""
    model = Path(model_path)
    return model.with_name("iq-heat-" + model.stem.removeprefix("thermal-") + ".json")


def iq_correction_file(c3_mac=None):
    """Where the mixer's image and carrier leak correction of the board is kept (scripts/iq_cal.py writes an ESP32-S3's). An
    ESP32-C3 (`c3_mac`) has its own file: the S3's numbers are not its."""
    return config_dir() / (f"iq-board-c3-{c3_mac}.json" if c3_mac else "iq-board.json")


def iq_correction(path=None, c3_mac=None):
    """The saved correction as ((iq_gain, iq_phase), (dc_i, dc_q)) for iqengine.Shaper, or None if there is no file.
    ValueError if the file cannot be read as such a correction."""
    path = Path(path) if path else iq_correction_file(c3_mac)
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    try:
        data = json.loads(text)
        (gain, phase), (i, q) = data["iq"], data["dc"]
        return (float(gain), float(phase)), (float(i), float(q))
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"{path} is not an I/Q correction: {e}")
