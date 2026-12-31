import pytest

from espdr import board


def test_kind_of_build_flags():
    assert board.kind_of(None) is None
    assert board.kind_of(1) == board.RX
    assert board.kind_of(3) == board.TX


def test_ensure_returns_the_port_when_the_right_firmware_runs(monkeypatch):
    monkeypatch.setattr(board, "native_ports", lambda: ["/dev/ttyACM1"])
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5: 3)
    monkeypatch.setattr(board, "load_ram", lambda *a, **k: pytest.fail("must not load"))
    assert board.ensure(board.TX) == "/dev/ttyACM1"


def test_ensure_loads_when_another_firmware_runs(monkeypatch):
    state = {"flags": 1, "loaded": 0}
    monkeypatch.setattr(board, "native_ports", lambda: ["/dev/ttyACM1"])
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5: state["flags"])

    def fake_load(kind, **k):
        state["flags"], state["loaded"] = (3 if kind == board.TX else 1), state["loaded"] + 1
        return "/dev/ttyACM1"
    monkeypatch.setattr(board, "load_ram", fake_load)
    assert board.ensure(board.TX, log=lambda m: None) == "/dev/ttyACM1"
    assert state["loaded"] == 1


def test_ensure_with_no_load_explains_what_is_wrong(monkeypatch):
    monkeypatch.setattr(board, "native_ports", lambda: ["/dev/ttyACM1"])
    monkeypatch.setattr(board, "bridge_ports", lambda: [])          # not the boards plugged into this computer
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5: 1)
    with pytest.raises(board.BoardError, match="receiver firmware is running, not the transmitter"):
        board.ensure(board.TX, load="never")
    monkeypatch.setattr(board, "native_ports", lambda: [])
    with pytest.raises(board.BoardError, match="no native USB port"):
        board.ensure(board.RX, load="never")


def test_load_without_a_bridge_says_how_to_continue(monkeypatch):
    monkeypatch.setattr(board, "bridge_ports", lambda: [])
    monkeypatch.setattr(board, "image_path", lambda kind, override=None: "x.bin")
    with pytest.raises(board.BoardError, match="UART"):
        board.load_ram(board.RX)


def test_several_bridges_need_a_choice(monkeypatch):
    monkeypatch.setattr(board, "bridge_ports", lambda: ["/dev/ttyUSB0", "/dev/ttyUSB1"])
    with pytest.raises(board.BoardError, match="--bridge-port"):
        board.find_bridge()


def test_esptool_is_run_as_a_module_when_this_python_has_it(monkeypatch):
    import sys
    monkeypatch.setattr(board, "_module_major", lambda: 5)
    monkeypatch.setattr("shutil.which", lambda name: pytest.fail("the PATH is not needed"))
    assert board.esptool_command() == [sys.executable, "-m", "esptool"]


def test_esptool_falls_back_to_the_program_on_the_path(monkeypatch):
    monkeypatch.setattr(board, "_module_major", lambda: 0)
    monkeypatch.setattr("shutil.which", lambda name: "/home/u/.local/bin/esptool" if name == "esptool" else None)
    monkeypatch.setattr(board, "_program_major", lambda exe: 5)
    assert board.esptool_command() == ["/home/u/.local/bin/esptool"]


def test_an_old_esptool_is_not_used(monkeypatch, tmp_path):
    monkeypatch.setattr(board, "_module_major", lambda: 4)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/esptool")
    monkeypatch.setattr(board, "_program_major", lambda exe: 4)
    monkeypatch.setattr(board, "tools_dir", lambda: tmp_path)
    monkeypatch.setattr(board, "install_esptool", lambda log=None: ["downloaded"])
    assert board.esptool_command() == ["downloaded"]


def test_without_esptool_it_is_downloaded_once(monkeypatch, tmp_path):
    monkeypatch.setattr(board, "_module_major", lambda: 0)
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(board, "tools_dir", lambda: tmp_path / "t")
    ran = []

    def fake_run(cmd, **k):
        ran.append(cmd)
        if "venv" in cmd:
            python = board._venv_python(tmp_path / "t")
            python.parent.mkdir(parents=True)
            python.write_text("")
    monkeypatch.setattr("subprocess.run", fake_run)
    said = []
    first = board.esptool_command(log=said.append)
    assert first == [str(board._venv_python(tmp_path / "t")), "-m", "esptool"]
    assert len(ran) == 2 and board.ESPTOOL_SPEC in ran[1] and "downloading" in said[0]
    assert board.esptool_command() == first and len(ran) == 2


def test_a_failed_download_says_how_to_get_esptool(monkeypatch, tmp_path):
    import subprocess
    monkeypatch.setattr(board, "tools_dir", lambda: tmp_path / "t")

    def fail(cmd, **k):
        raise subprocess.CalledProcessError(1, cmd, stderr="no network")
    monkeypatch.setattr("subprocess.run", fail)
    with pytest.raises(board.BoardError, match="pipx install esptool"):
        board.install_esptool(log=lambda m: None)
    assert not (tmp_path / "t" / "complete").exists()


def test_the_esptool_command_is_built_from_the_lookup(monkeypatch):
    seen = []
    monkeypatch.setattr(board, "esptool_command", lambda: ["/x/esptool"])
    monkeypatch.setattr("subprocess.run", lambda cmd, **k: seen.append(cmd) or type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})())
    board._esptool(["--port", "/dev/ttyUSB0", "chip-id"], "testing")
    assert seen == [["/x/esptool", "--chip", "esp32s3", "--port", "/dev/ttyUSB0", "chip-id"]]


C3_FLAGS = board.CTL_BUILD_TX | board.CTL_BUILD_TX_IQ | board.CTL_BUILD_C3


def _c3(monkeypatch, flags=C3_FLAGS, revision=board.C3_REVISION, bridges=(), chip="ESP32-C3"):
    """A C3 on /dev/ttyACM1; returns the list of the ports that were flashed."""
    flashed = []
    monkeypatch.setattr(board, "native_ports", lambda: ["/dev/ttyACM1"])
    monkeypatch.setattr(board, "bridge_ports", lambda: list(bridges))
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5: flags)
    monkeypatch.setattr(board, "c3_revision", lambda port: revision)
    monkeypatch.setattr(board, "c3_parts", lambda image=None: [(0, "c3.bin")])
    monkeypatch.setattr(board, "detect_chip", lambda port: chip)
    monkeypatch.setattr(board, "load_ram", lambda *a, **k: pytest.fail("no S3 image for a C3"))
    monkeypatch.setattr(board, "flash_c3", lambda port, **k: flashed.append(port) or (port, C3_FLAGS))
    return flashed


@pytest.mark.parametrize("load", ["auto", "never"])
def test_a_c3_with_the_current_firmware_is_used_as_it_is(monkeypatch, load):
    flashed = _c3(monkeypatch)
    assert board.ensure(board.TX, load=load, need=board.CTL_BUILD_TX_IQ) == "/dev/ttyACM1"
    assert board.last_flags & board.CTL_BUILD_C3 and not flashed
    with pytest.raises(board.BoardError, match="no receiver"):
        board.ensure(board.RX, load=load)


@pytest.mark.parametrize("case", [dict(revision=1), dict(flags=board.CTL_BUILD_TX | board.CTL_BUILD_C3), dict(flags=None)])
def test_a_c3_without_the_current_firmware_is_flashed(monkeypatch, case):
    flashed = _c3(monkeypatch, **case)
    assert board.ensure(board.TX, need=board.CTL_BUILD_TX_IQ, log=lambda m: None) == "/dev/ttyACM1"
    assert flashed == ["/dev/ttyACM1"] and board.last_flags == C3_FLAGS


def test_reload_flashes_the_c3_again(monkeypatch):
    flashed = _c3(monkeypatch)
    board.ensure(board.TX, load="always", log=lambda m: None)
    assert flashed


def test_an_unknown_c3_beside_a_bridge_is_not_flashed_unasked(monkeypatch):
    flashed = _c3(monkeypatch, flags=None, bridges=["/dev/ttyUSB0"])
    with pytest.raises(board.BoardError, match="--port /dev/ttyACM1"):
        board.ensure(board.TX)
    assert not flashed
    assert board.ensure(board.TX, port="/dev/ttyACM1", log=lambda m: None) == "/dev/ttyACM1" and flashed


def test_an_unknown_s3_on_the_native_port_is_loaded_as_before(monkeypatch):
    _c3(monkeypatch, flags=None, chip="ESP32-S3")
    monkeypatch.setattr(board, "flash_c3", lambda *a, **k: pytest.fail("not a C3"))
    states = iter([None, board.CTL_BUILD_TX])
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5: next(states))
    monkeypatch.setattr(board, "load_ram", lambda kind, **k: "/dev/ttyACM1")
    assert board.ensure(board.TX, log=lambda m: None) == "/dev/ttyACM1"


def test_the_detected_chip_is_read_from_esptool(monkeypatch):
    monkeypatch.setattr(board, "_esptool", lambda *a, **k: "Connected to ESP32-C3 on /dev/ttyACM0:\nChip type:          ESP32-C3 (QFN32)\n")
    assert board.detect_chip("/dev/ttyACM0") == "ESP32-C3"


def test_the_merged_c3_image_is_written_at_zero(monkeypatch, tmp_path):
    image = tmp_path / "my.bin"
    image.write_bytes(b"x")
    assert board.c3_parts(str(image)) == [(0, image)]

def _s3_and_c3(monkeypatch, s3_back_after=2):
    """An S3 (running the receiver) and a C3 on their native ports; loading the S3 takes its port away for a moment."""
    state = {"loaded": False, "polls": 0}

    def native_ports():
        if state["loaded"]:
            state["polls"] += 1
            if state["polls"] <= s3_back_after:
                return ["/dev/ttyC3"]
        return ["/dev/ttyC3", "/dev/ttyS3"]

    def probe(port, timeout=1.5):
        if port == "/dev/ttyC3":
            return board.CTL_BUILD_C3 | board.CTL_BUILD_TX | board.CTL_BUILD_NARROWBAND
        return board.CTL_BUILD_TX if state["loaded"] else board.CTL_BUILD_NARROWBAND

    monkeypatch.setattr(board, "native_ports", native_ports)
    monkeypatch.setattr(board, "probe", probe)
    monkeypatch.setattr(board, "find_bridge", lambda hint=None: "/dev/ttyBRIDGE")
    monkeypatch.setattr(board, "image_path", lambda kind, override=None: "tx.bin")
    monkeypatch.setattr(board, "_esptool", lambda args, what, **k: state.update(loaded=True))
    monkeypatch.setattr(board.time, "sleep", lambda s: None)


def test_loading_an_s3_next_to_a_c3_returns_the_s3(monkeypatch):
    _s3_and_c3(monkeypatch)
    assert board.ensure(board.TX, port="/dev/ttyS3", log=lambda m: None) == "/dev/ttyS3"


def test_a_c3_that_shows_up_in_place_of_the_loaded_board_is_refused(monkeypatch):
    ports = {"now": ["/dev/ttyS3"]}
    monkeypatch.setattr(board, "native_ports", lambda: ports["now"])
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5: board.CTL_BUILD_C3 | board.CTL_BUILD_TX if port == "/dev/ttyC3" else board.CTL_BUILD_NARROWBAND)

    def load(kind, **k):
        return "/dev/ttyC3"

    monkeypatch.setattr(board, "load_ram", load)
    with pytest.raises(board.BoardError, match="ESP32-C3"):
        board.ensure(board.TX, port="/dev/ttyS3", log=lambda m: None)
