"""Finding the board, telling which firmware runs on it, and loading the right image into its RAM.

A board with two USB ports has a USB-UART bridge (CH343, CH340, CP210x or FTDI) whose RTS/DTR lines drive EN and BOOT: esptool resets
the chip into its ROM loader through it, no button needed. The firmware then talks on the chip's native USB Serial/JTAG port
(USB id 303a:1001). A board with only the native port can be loaded too, with BOOT held and RESET tapped (`native=True`).

S3 images run from RAM and nothing is written to the flash unless `flash_receiver()` is used; a reset brings back whatever the flash holds.

The first ESP32 has no native USB: one image holds its transmitter and receiver, and everything goes over its USB-UART bridge. It is
loaded into RAM like the S3's.

An ESP32-C3 (native USB only, transmitter only) is different: its firmware lives in its flash. `ensure()` writes it there when it finds a C3
without it or with an older one.

esptool, which does the loading and writing, is not part of this package. `esptool_command()` takes an installed one, and otherwise downloads
it once into a virtual environment of its own.
"""
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import nb

# USB-UART bridges used on ESP32-S3 boards: (vendor, product)
BRIDGES = {(0x1A86, 0x55D3), (0x1A86, 0x7523), (0x1A86, 0x55D4), (0x10C4, 0xEA60), (0x0403, 0x6001), (0x0403, 0x6010),
           (0x0403, 0x6014)}
NATIVE = (0x303A, 0x1001)

CTL_BUILD_NARROWBAND, CTL_BUILD_TX, CTL_BUILD_TX_IQ, CTL_BUILD_C3 = 1, 2, 4, 8   # CTL_INFO argument 3 (firmware/protocol/control.h)
CTL_BUILD_ESP32 = 16    # the first ESP32: it has no native USB, the firmware speaks on its UART behind the bridge
ESP32_BAUD = 2_000_000  # of that firmware (firmware-esp32/main/tx.c)
ESP32_RX_BAUD = 1_500_000  # while receiving: at 2 Mbaud the CH340 loses a byte now and then on the way to the host
ESP32_REVISION = 2      # of the ESP32 firmware that this package carries (CTL_INFO argument 4)
C3_REVISION = 2     # of the ESP32-C3 firmware that this package carries (CTL_INFO argument 4; firmware-c3/main/tx.c)
ESPTOOL_SPEC = "esptool>=5,<6"      # what is downloaded if there is no esptool
last_flags = 0      # build flags of the firmware that ensure() found (0: unknown)
RX, TX = "rx", "tx"


class BoardError(Exception):
    """Something the user can fix: the message says how."""


def _ports():
    from serial.tools import list_ports
    return list(list_ports.comports())


def bridge_ports():
    return [p.device for p in _ports() if (p.vid, p.pid) in BRIDGES]


def native_ports():
    return [p.device for p in _ports() if (p.vid, p.pid) == NATIVE]


def find_bridge(hint=None):
    if hint:
        return hint
    found = bridge_ports()
    if len(found) > 1:
        raise BoardError(f"several USB-UART bridges found ({', '.join(found)}); name the board's with --bridge-port")
    return found[0] if found else None


def find_native(hint=None):
    if hint:
        return hint
    found = native_ports()
    if len(found) > 1:
        raise BoardError(f"several ESP32 boards (S3 or C3) found on native USB ({', '.join(found)}); choose one with --port")
    return found[0] if found else None


def probe(port, timeout=1.5, baud=None):
    """Asks the firmware on `port` what it is: returns its build flags (CTL_BUILD_*), or None if nothing sensible answers."""
    import serial
    try:
        link = nb.open_link(port, baud) if baud else nb.open_link(port)
    except (serial.SerialException, OSError):
        return None
    try:
        link.send(nb.CTL_INFO, 0)
        status, fid = link._response(nb.CTL_INFO, timeout=timeout)
        if status != 0 or fid != nb.FIRMWARE_ID:
            return None
        link.send(nb.CTL_INFO, 3)
        status, flags = link._response(nb.CTL_INFO, timeout=timeout)
        return flags if status == 0 else CTL_BUILD_NARROWBAND   # a receiver image from before the flags existed
    except nb.ProtocolError:
        return None
    finally:
        try:
            link.ser.close()
        except Exception:
            pass


def kind_of(flags):
    return None if flags is None else TX if flags & CTL_BUILD_TX else RX


def image_path(kind, override=None):
    """The firmware image of this package (or `override`, or a build in a source tree)."""
    if override:
        p = Path(override)
        if not p.exists():
            raise BoardError(f"{p}: no such file")
        return p
    here = Path(__file__).resolve().parent
    if kind == "esp32":
        candidates = [here / "images" / "esp32.bin", here.parents[1] / "firmware-esp32" / "build" / "espdr_esp32.bin"]
    else:
        candidates = [here / "images" / f"{kind}.bin", here.parents[1] / "firmware" / f"build-{kind}" / "iq-source.bin"]
    for p in candidates:
        if p.exists():
            return p
    raise BoardError(f"no {kind} firmware image found (looked in {', '.join(str(c.parent) for c in candidates)}); "
                     f"install a release of esp32-sdr-trx, or build one with "
                     + ("`idf.py build` in firmware-esp32" if kind == "esp32" else f"`make -C firmware{' TX=1' if kind == TX else ''}`"))


VERBOSE = False     # set by the command lines' -v: show esptool's own output


def tools_dir():
    """Where the downloaded esptool lives: a virtual environment of its own, outside the Python that runs espdr."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "espdr" / "esptool"


def _venv_python(directory):
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _module_major():
    """The major version of the esptool module of this Python, 0 if there is none."""
    import importlib.metadata
    import importlib.util
    if importlib.util.find_spec("esptool") is None:
        return 0
    try:
        return int(importlib.metadata.version("esptool").split(".")[0])
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return 0


def _program_major(exe):
    """The major version of the `esptool` program `exe`, 0 if it cannot be told."""
    try:
        proc = subprocess.run([exe, "version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return 0
    m = re.search(r"v?(\d+)\.\d+", proc.stdout or "")
    return int(m.group(1)) if m else 0


def _say(message):
    print(message, file=sys.stderr, flush=True)          # before what follows, also into a pipe


def install_esptool(log=_say):
    """Downloads esptool from the Python package index into tools_dir(); returns the command that runs it."""
    directory = tools_dir()
    python = _venv_python(directory)
    log(f"esptool, which writes the firmware into the board, is not installed: downloading it into {directory} (once; needs the internet) ...")
    try:
        for cmd in ([sys.executable, "-m", "venv", "--clear", str(directory)],
                    [str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", ESPTOOL_SPEC]):
            subprocess.run(cmd, check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError) as e:
        tail = "\n".join(((getattr(e, "stderr", "") or "") + (getattr(e, "stdout", "") or "")).strip().splitlines()[-6:])
        raise BoardError(f"esptool could not be downloaded: {tail or e}\nCheck the internet connection (on Debian and Ubuntu also "
                         f"`sudo apt install python3-venv`), or install it yourself with `pipx install esptool`. The esptool package of "
                         f"Debian and Ubuntu is version 4 and does not work here")
    (directory / "complete").write_text(ESPTOOL_SPEC + "\n")      # a download that was interrupted is made again
    return [str(python), "-m", "esptool"]


def esptool_command(log=_say):
    """How to run esptool 5 or newer: the module in this Python if there is one, else the `esptool` program on the PATH, else the copy that
    was downloaded before, else a download now."""
    if _module_major() >= 5:
        return [sys.executable, "-m", "esptool"]
    exe = shutil.which("esptool")
    if exe and _program_major(exe) >= 5:
        return [exe]
    directory = tools_dir()
    if (directory / "complete").exists() and _venv_python(directory).exists():
        return [str(_venv_python(directory)), "-m", "esptool"]
    return install_esptool(log)


def _esptool(args, what, chip="esp32s3", quiet=False):
    """Runs esptool; returns its output (empty with -v, unless `quiet`)."""
    cmd = esptool_command() + ["--chip", chip] + args
    try:
        if VERBOSE and not quiet:
            rc = subprocess.call(cmd)
            out = ""
        else:
            proc = subprocess.run(cmd, capture_output=True, text=True)
            rc, out = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except OSError as e:
        raise BoardError(f"cannot run esptool: {e}")
    if rc != 0:
        tail = "\n".join(out.strip().splitlines()[-8:])
        raise BoardError(f"esptool failed while {what}:\n{tail}\nCheck the cable and the port, and that no other program "
                         f"(a terminal, ModemManager, another espdr tool) holds it. Run again with -v for the full output.")
    return out


def _without(ports, others):
    """`ports` without those of other boards (`others` as os.path.realpath names)."""
    return [p for p in ports if os.path.realpath(p) not in others]


def _wait_native(timeout=10.0, others=()):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = _without(native_ports(), others)
        if found:
            return found[0]
        time.sleep(0.3)
    return None


def load_ram(kind, bridge=None, native=False, image=None, log=print, others=()):
    """Loads the image into the chip's RAM and waits for the native port; returns its device name. `others` are the native ports of
    other boards that are plugged in (os.path.realpath names): none of them is taken for the loaded one."""
    path = image_path(kind, image)
    if native:
        found = _without(native_ports(), others)
        if len(found) != 1:
            raise BoardError("expected exactly one ESP32-S3 on its native USB port (303a:1001); hold BOOT, tap RESET, and try again")
        port, before = found[0], "usb-reset"
    else:
        port = find_bridge(bridge)
        if not port:
            raise BoardError("no USB-UART bridge found, so the firmware cannot be loaded. Connect the board's UART port (the "
                             "second USB-C port) as well, or put a board with only the native port in download mode (hold BOOT, "
                             "tap RESET) and use --native.")
        before = "default-reset"
    log(f"loading the {'transmitter' if kind == TX else 'receiver'} firmware into RAM through {port} (about 8 s) ...")
    _esptool(["--port", port, "--before", before, "--after", "no-reset", "--no-stub", "load-ram", str(path)], "loading the image")
    native_port = _wait_native(others=others)
    if not native_port:
        raise BoardError("the image was loaded, but no native USB port (303a:1001) appeared. Connect the board's native USB port "
                         "too, not only the UART port.")
    return native_port


def detect_chip(port):
    """The chip behind `port` ("ESP32-C3", "ESP32-S3", ...) as esptool sees it, or None. Resets the chip (it boots again afterwards)."""
    try:
        out = _esptool(["--port", port, "chip-id"], "identifying the chip", chip="auto", quiet=True)
    except BoardError:
        return None
    m = re.search(r"(?:Chip type:\s*|Detecting chip type\.+\s*)(ESP32(?:-[A-Z]\d+)?)", out)
    return m.group(1) if m else None


def is_classic_esp32(chip):
    """`chip` as detect_chip names it: the first ESP32 ("ESP32", "ESP32-D0..."), not one of the later families."""
    return chip is not None and not re.match(r"ESP32-[CSHP]\d", chip)


def _esp32_candidate(port, bridge, native):
    """The bridge port that may lead to a first ESP32, or None. Such a board has no native USB port: it is the port named with --port,
    or the bridge named or found alone while no native port is there (an S3 or a C3 shows one)."""
    if native:
        return None
    bridges = bridge_ports()
    if port:
        return port if os.path.realpath(port) in {os.path.realpath(p) for p in bridges} else None
    if native_ports():
        return None
    if bridge:
        return bridge
    return bridges[0] if len(bridges) == 1 else None


def esp32_revision(port):
    """The revision of the ESP32 firmware on `port`, 0 if it cannot be asked."""
    import serial
    try:
        link = nb.open_link(port, ESP32_BAUD)
    except (serial.SerialException, OSError):
        return 0
    try:
        link.send(nb.CTL_INFO, 4)
        status, value = link._response(nb.CTL_INFO, timeout=1.0)
        return value if status == 0 else 0
    except nb.ProtocolError:
        return 0
    finally:
        try:
            link.ser.close()
        except Exception:
            pass


def _esp32_set_baud(link, baud):
    """Moves the link and the firmware behind it to `baud`."""
    link.command(nb.CTL_SET_BAUD, baud // 100)
    time.sleep(0.01)                                    # the firmware changes its rate after the reply has left
    link.ser.baudrate = baud
    link.ser.reset_input_buffer()


def _esp32_probe(port):
    """probe() for a first ESP32. A receiver that was in use last is still at ESP32_RX_BAUD: it is brought back."""
    flags = probe(port, timeout=0.5, baud=ESP32_BAUD)
    if flags is not None or probe(port, timeout=0.5, baud=ESP32_RX_BAUD) is None:
        return flags
    link = nb.open_link(port, ESP32_RX_BAUD)
    try:
        _esp32_set_baud(link, ESP32_BAUD)
    finally:
        link.ser.close()
    return probe(port, timeout=0.5, baud=ESP32_BAUD)


def open_esp32_receiver(port):
    """A link to the receiver of a first ESP32, at the rate it receives with."""
    if probe(port, timeout=0.5, baud=ESP32_RX_BAUD) is not None:
        return nb.open_link(port, ESP32_RX_BAUD)        # still there from before
    link = nb.open_link(port, ESP32_BAUD)
    try:
        _esp32_set_baud(link, ESP32_RX_BAUD)
    except nb.ProtocolError:
        link.ser.close()
        raise
    return link


def ensure_esp32(kind, port, load="auto", image=None, log=print, need=0):
    """As ensure(), for a first ESP32 behind the bridge `port`: returns the running firmware's build flags, or None if the chip there
    is none (an S3 without its native port connected) or, with load="never", cannot be told."""
    flags = _esp32_probe(port)
    running = flags is not None and bool(flags & CTL_BUILD_ESP32)
    if not running:
        # finding out what chip it is resets the board, which --no-load does not allow
        if load == "never" or not is_classic_esp32(detect_chip(port)):
            return None
    if running and load != "always" and (load == "never" or esp32_revision(port) >= ESP32_REVISION):
        if kind == RX and not flags & CTL_BUILD_NARROWBAND:
            raise BoardError("the firmware running on the ESP32 is too old to receive; run without --no-load to replace it")
        if flags & need != need:
            raise BoardError("the ESP32 transmitter cannot do this (no I/Q sessions, --linear)")
        return flags
    path = image_path("esp32", image)
    log(f"loading the firmware into the ESP32's RAM through {port} (about 3 s); its flash is not touched ...")
    _esptool(["--port", port, "--baud", "921600", "--before", "default-reset", "--after", "no-reset", "--no-stub", "load-ram", str(path)],
             "loading the image", chip="esp32")
    flags = probe(port, timeout=4.0, baud=ESP32_BAUD)
    if flags is None or not flags & CTL_BUILD_ESP32:
        raise BoardError(f"the firmware was loaded, but {port} does not answer. Unplug and replug the board and try again.")
    if flags & need != need:
        raise BoardError("the ESP32 transmitter cannot do this (no I/Q sessions, --linear)")
    return flags


def c3_parts(override=None):
    """[(offset, file)] to write into an ESP32-C3's flash: the package's one merged image, or the three files of a build in a source tree.
    Raises BoardError if there is neither."""
    if override:
        return [(0, image_path(TX, override))]
    here = Path(__file__).resolve().parent
    merged = here / "images" / "c3.bin"
    if merged.exists():
        return [(0, merged)]
    build = here.parents[1] / "firmware-c3" / "build"
    parts = [(0, build / "bootloader" / "bootloader.bin"), (0x8000, build / "partition_table" / "partition-table.bin"),
             (0x10000, build / "espdr_c3_tx.bin")]
    if all(p.exists() for _, p in parts):
        return parts
    raise BoardError("no ESP32-C3 firmware image found; install a release of esp32-sdr-trx, or build one with `idf.py build` in firmware-c3")


def c3_revision(port):
    """The revision of the C3 firmware on `port`; 1 for firmware from before it could be asked."""
    import serial
    try:
        link = nb.open_link(port)
    except (serial.SerialException, OSError):
        return 1
    try:
        link.send(nb.CTL_INFO, 4)
        status, value = link._response(nb.CTL_INFO, timeout=1.5)
        return value if status == 0 else 1
    except nb.ProtocolError:
        return 1
    finally:
        try:
            link.ser.close()
        except Exception:
            pass


def flash_c3(port, image=None, log=print, others=()):
    """Writes the C3 transmitter firmware into the flash of the ESP32-C3 on `port`; returns (its port, its build flags) once it answers."""
    parts = c3_parts(image)
    log(f"writing the transmitter firmware into the flash of the ESP32-C3 on {port}; whatever it holds is replaced (about 15 s) ...")
    files = [a for offset, path in parts for a in (hex(offset), str(path))]
    _esptool(["--port", port, "--baud", "460800", "--before", "default-reset", "--after", "hard-reset", "write-flash"] + files,
             "writing the flash of the ESP32-C3", chip="esp32c3")
    end = time.monotonic() + 30.0                       # the port comes back, and the radio calibrates at every start
    while time.monotonic() < end:
        time.sleep(0.5)
        found = _without(native_ports(), others)
        new = port if port in found or os.path.exists(port) else found[0] if found else None
        flags = probe(new) if new else None
        if flags is not None and flags & CTL_BUILD_C3:
            return new, flags
    raise BoardError("the firmware was written, but the ESP32-C3 does not answer. Unplug it, plug it in again, and try once more.")


def flash_receiver(bridge=None, image=None, yes=False, log=print):
    """Writes the receiver image with ESP-IDF's bootloader and a partition table to the flash: the board then starts the receiver
    by itself at every power-up. Overwrites whatever is in the flash."""
    path = image_path(RX, image)
    here = Path(__file__).resolve().parent
    for base in (here / "images", here.parents[1] / "firmware" / "flash"):
        parts = [base / "bootloader.bin", base / "partition-table.bin"]
        if all(p.exists() for p in parts):
            break
    else:
        raise BoardError("bootloader.bin and partition-table.bin are missing from the installation")
    port = find_bridge(bridge)
    if not port:
        raise BoardError("no USB-UART bridge found; connect the board's UART port to write its flash")
    log("This writes the bootloader (0x0), a partition table (0x8000) and the receiver (0x10000) to the board's flash. Whatever program "
        "is in the flash now is lost. To get back to RAM-only use, run: python -m esptool erase-flash")
    if not yes:
        try:
            answer = input("Continue? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() != "y":
            raise BoardError("not written")
    log(f"writing the receiver to flash through {port} ...")
    _esptool(["--port", port, "--baud", "921600", "--before", "default-reset", "--after", "hard-reset", "write-flash",
              "--flash-mode", "dio", "--flash-freq", "80m", "--flash-size", "detect",
              "0x0", str(parts[0]), "0x8000", str(parts[1]), "0x10000", str(path)], "writing the flash")
    return _wait_native()


def reset(bridge=None):
    """Resets the chip through the bridge's RTS/DTR lines so that it boots what its flash holds. Returns False if there is no bridge."""
    import serial
    port = find_bridge(bridge)
    if not port:
        return False
    with serial.Serial(port, 115200) as s:
        s.dtr = False       # GPIO0 high: boot from flash
        s.rts = True        # EN low
        time.sleep(0.15)
        s.rts = False
    return True


def ensure(kind, port=None, bridge=None, load="auto", native=False, image=None, log=print, need=0):
    """Makes sure that the firmware of `kind` (RX or TX) runs on the board and returns the native port's name (of a first ESP32,
    which has none: the bridge's, with CTL_BUILD_ESP32 in last_flags).

    load: "auto" loads when another firmware (or none) answers, "never" only checks, "always" loads in any case.
    need: build flags (CTL_BUILD_*) that the firmware must have besides; one without them is replaced."""
    global last_flags
    last_flags = 0
    candidate = _esp32_candidate(port, bridge, native)
    if candidate:
        flags = ensure_esp32(kind, candidate, load=load, image=image, log=log, need=need)
        if flags is not None:
            last_flags = flags
            return candidate
        if port:
            raise BoardError(f"{port} is a USB-UART bridge, and no ESP32 (the first one) running the transmitter answers there"
                             + ("; run without --no-load" if load == "never" else
                                "; --port takes the board's native USB port, --bridge-port its UART one"))
    found = find_native(port)
    state = None
    flags = probe(found) if found else None
    # With a port named, other boards may be plugged in (an ESP32-C3 has the same USB id): while this one restarts they would be the
    # only native ports there are.
    present = native_ports()
    others = {os.path.realpath(p) for p in present} - {os.path.realpath(found or "")} if len(present) > 1 else set()
    if flags is not None and flags & CTL_BUILD_C3:
        # an ESP32-C3: its firmware is in its flash, and the RAM images of this package are not for it
        if kind != TX:
            raise BoardError(f"{found} is an ESP32-C3 with the transmitter firmware (firmware-c3); it has no receiver")
        if load != "never":
            old = flags & need != need
            if not old and load != "always" and c3_revision(found) < C3_REVISION:
                try:
                    c3_parts(image)
                    old = True
                except BoardError:
                    pass                                # a source tree without a C3 build: the running firmware will do
            if old:
                log("the ESP32-C3 runs an older firmware than this package carries")
            if old or load == "always":
                found, flags = flash_c3(found, image=image, log=log, others=others)
        if flags & need != need:
            raise BoardError(f"the ESP32-C3 on {found} cannot do this: its firmware has no I/Q sessions (--linear); run without "
                             f"--no-load to replace it" if load == "never" else "the ESP32-C3 firmware image is too old for this")
        last_flags = flags
        return found
    if found and flags is None and load != "never" and detect_chip(found) == "ESP32-C3":
        if kind != TX:
            raise BoardError(f"{found} is an ESP32-C3, which has no receiver")
        if not port and bridge_ports():
            # an S3 with its two ports is the usual set-up: an unknown C3 beside it may hold somebody's program
            raise BoardError(f"{found} is an ESP32-C3 without the transmitter firmware, and there is a USB-UART bridge too "
                             f"({', '.join(bridge_ports())}). Name the C3 with --port {found} to write the firmware into its flash, or "
                             f"unplug it to use the other board")
        found, flags = flash_c3(found, image=image, log=log, others=others)
        if flags & need != need:
            raise BoardError("the ESP32-C3 firmware image is too old for this: build or install a newer one")
        last_flags = flags
        return found
    if found and load != "always":
        state = kind_of(flags)
        if state == kind and flags & need == need:
            last_flags = flags
            return found
        if state == kind and load == "never":
            raise BoardError("the running firmware is too old for this; run without --no-load to replace it")
    if load == "never":
        what = "no native USB port (303a:1001) found" if not found else (
            f"the {'transmitter' if state == TX else 'receiver'} firmware is running, not the {'transmitter' if kind == TX else 'receiver'}"
            if state else f"{found} does not answer as an espdr firmware")
        raise BoardError(f"{what}; run without --no-load to load the right firmware")
    if state and state != kind:
        log(f"the {'transmitter' if state == TX else 'receiver'} firmware is running; replacing it")
    new = load_ram(kind, bridge=bridge, native=native, image=image, log=log, others=others)
    flags = probe(new, timeout=3.0)
    if flags is not None and flags & CTL_BUILD_C3:
        raise BoardError(f"{new} is an ESP32-C3, not the board that was just loaded; unplug it, or name the S3's native port with --port")
    if kind_of(flags) != kind:
        raise BoardError(f"the {kind} firmware was loaded, but {new} does not answer as one. Unplug and replug the board and try again.")
    if flags & need != need:
        raise BoardError("the firmware image is too old for this: build or install a newer one")
    return new
