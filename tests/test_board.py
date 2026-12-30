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
    import importlib.util
    import sys
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object() if name == "esptool" else None)
    monkeypatch.setattr("shutil.which", lambda name: pytest.fail("the PATH is not needed"))
    assert board.esptool_command() == [sys.executable, "-m", "esptool"]


def test_esptool_falls_back_to_the_program_on_the_path(monkeypatch):
    import importlib.util
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr("shutil.which", lambda name: "/home/u/.local/bin/esptool" if name == "esptool" else None)
    assert board.esptool_command() == ["/home/u/.local/bin/esptool"]


def test_without_esptool_the_error_says_how_to_get_it(monkeypatch):
    import importlib.util
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(board.BoardError, match="pipx install esptool"):
        board.esptool_command()


def test_the_esptool_command_is_built_from_the_lookup(monkeypatch):
    seen = []
    monkeypatch.setattr(board, "esptool_command", lambda: ["/x/esptool"])
    monkeypatch.setattr("subprocess.run", lambda cmd, **k: seen.append(cmd) or type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})())
    board._esptool(["--port", "/dev/ttyUSB0", "chip-id"], "testing")
    assert seen == [["/x/esptool", "--chip", "esp32s3", "--port", "/dev/ttyUSB0", "chip-id"]]


@pytest.mark.parametrize("load", ["auto", "always", "never"])
def test_ensure_never_loads_an_image_into_a_c3(monkeypatch, load):
    monkeypatch.setattr(board, "find_native", lambda hint=None: "/dev/ttyACM1")
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5: board.CTL_BUILD_TX | board.CTL_BUILD_C3)
    monkeypatch.setattr(board, "load_ram", lambda *a, **k: pytest.fail("no S3 image for a C3"))
    assert board.ensure(board.TX, load=load) == "/dev/ttyACM1"
    assert board.last_flags & board.CTL_BUILD_C3
    with pytest.raises(board.BoardError, match="no receiver"):
        board.ensure(board.RX, load=load)
    with pytest.raises(board.BoardError, match="linear"):
        board.ensure(board.TX, load=load, need=board.CTL_BUILD_TX_IQ)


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
    monkeypatch.setattr(board, "_esptool", lambda args, what: state.update(loaded=True))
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
