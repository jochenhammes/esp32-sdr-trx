"""The first ESP32: it is found behind its USB-UART bridge, and only there; its gain curve and its phase correction are its own."""
import numpy as np
import pytest

from espdr import board, cli_tx, config, txmodes


@pytest.fixture
def one_bridge(monkeypatch):
    monkeypatch.setattr(board, "bridge_ports", lambda: ["/dev/ttyUSB0"])
    monkeypatch.setattr(board, "native_ports", lambda: [])


@pytest.fixture(autouse=True)
def s3_curve_afterwards():
    yield
    txmodes.use_gain_curve()


def test_a_native_port_means_no_classic_esp32(monkeypatch, one_bridge):
    assert board._esp32_candidate(None, None, False) == "/dev/ttyUSB0"
    monkeypatch.setattr(board, "native_ports", lambda: ["/dev/ttyACM0"])
    assert board._esp32_candidate(None, None, False) is None
    assert board._esp32_candidate(None, None, True) is None


def test_the_chip_names():
    assert board.is_classic_esp32("ESP32") and board.is_classic_esp32("ESP32-D0WD-V3")
    assert not board.is_classic_esp32("ESP32-S3") and not board.is_classic_esp32("ESP32-C3") and not board.is_classic_esp32(None)


def test_running_firmware_is_used_as_it_is(monkeypatch, one_bridge):
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5, baud=None: board.CTL_BUILD_TX | board.CTL_BUILD_ESP32)
    monkeypatch.setattr(board, "esp32_revision", lambda port: board.ESP32_REVISION)
    monkeypatch.setattr(board, "detect_chip", lambda port: pytest.fail("this would reset the board"))
    assert board.ensure(board.TX) == "/dev/ttyUSB0" and board.last_flags & board.CTL_BUILD_ESP32
    with pytest.raises(board.BoardError, match="too old to receive"):
        board.ensure(board.RX, load="never")
    with pytest.raises(board.BoardError, match="--linear"):
        board.ensure(board.TX, need=board.CTL_BUILD_TX_IQ)


def test_no_load_never_resets_the_board(monkeypatch, one_bridge):
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5, baud=None: None)
    monkeypatch.setattr(board, "detect_chip", lambda port: pytest.fail("this would reset the board"))
    assert board.ensure_esp32(board.TX, "/dev/ttyUSB0", load="never") is None
    with pytest.raises(board.BoardError, match="without --no-load"):
        board.ensure(board.TX, port="/dev/ttyUSB0", load="never")


def test_another_chip_behind_the_bridge_is_left_to_the_usual_path(monkeypatch):
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5, baud=None: None)
    monkeypatch.setattr(board, "detect_chip", lambda port: "ESP32-S3")
    assert board.ensure_esp32(board.TX, "/dev/ttyUSB0") is None


def test_its_model_files_are_named_after_its_mac(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "config_dir", lambda: tmp_path)
    (tmp_path / "thermal.json").write_text("{}")            # an S3's model
    assert config.board_model(esp32_mac="ccdba7000001") is None
    own = tmp_path / "thermal-esp32-ccdba7000001.json"
    own.write_text("{}")
    assert str(config.board_model(esp32_mac="ccdba7000001")) == str(own)


def test_the_update_rate_typed_is_told_from_the_default():
    parser = cli_tx.build_parser()
    assert isinstance(parser.parse_args(["-f", "2350"]).update_rate, cli_tx._Default)
    typed = parser.parse_args(["-f", "2350", "--update-rate", "40000"]).update_rate
    assert typed == 40000 and not isinstance(typed, cli_tx._Default)


def test_the_gain_curve_rises_over_every_code():
    codes, db = zip(*txmodes.GAIN_CURVE_ESP32)
    assert codes == tuple(range(127, 63, -1)) and np.all(np.diff(db) >= 0)


def test_the_ssb_frequency_takes_out_what_the_chip_adds():
    """What the chip would radiate (the sent phase plus the model's) must come out as the S3's sent phase on the same audio."""
    x = 0.45 * np.sin(2 * np.pi * 700 * np.arange(1600) / 8000) + 0.45 * np.sin(2 * np.pi * 1900 * np.arange(1600) / 8000)

    def sent(model):
        txmodes.use_gain_curve(txmodes.GAIN_CURVE_ESP32, model)
        rec = txmodes.SsbModulator(rate=32000, delay=0.0, agc=False).process(x)
        hz = (rec & 0xFFFF).astype(np.uint16).view(np.int16) * txmodes.Q4_HZ
        return np.cumsum(hz) * 2 * np.pi / 32000, ((rec >> 16) & 0xFF).astype(float)

    plain, codes = sent(None)
    corrected, codes2 = sent(txmodes.PHASE_MODEL_ESP32)
    assert np.array_equal(codes, codes2)                    # only the frequency changes
    direct, lagged, tau = txmodes.PHASE_MODEL_ESP32
    power = 10.0 ** ((txmodes.db_of_code(codes) - txmodes.RANGE_DB) / 10.0)
    pole = np.exp(-1.0 / (32000 * tau))
    state, slow = power[0], []
    for p in power:
        state = pole * state + (1 - pole) * p
        slow.append(state)
    added = np.radians(direct) * power + np.radians(lagged) * np.array(slow)
    difference = corrected + added - plain
    # The frequency field is rounded, which with a repeating signal adds up to a fraction of a hertz: take a straight line out.
    n = np.arange(len(difference))
    assert np.std(difference - np.polyval(np.polyfit(n, difference, 1), n)) < np.radians(3)


def test_the_same_firmware_receives(monkeypatch, one_bridge):
    flags = board.CTL_BUILD_TX | board.CTL_BUILD_NARROWBAND | board.CTL_BUILD_ESP32
    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5, baud=None: flags)
    monkeypatch.setattr(board, "esp32_revision", lambda port: board.ESP32_REVISION)
    monkeypatch.setattr(board, "detect_chip", lambda port: pytest.fail("this would reset the board"))
    assert board.ensure(board.RX) == "/dev/ttyUSB0" and board.ensure(board.TX) == "/dev/ttyUSB0"


def test_a_receiver_left_at_its_rate_is_brought_back(monkeypatch):
    rates, at = [], {"baud": board.ESP32_RX_BAUD}

    class Ser:
        def close(self):
            pass

    class Link:
        ser = Ser()

    monkeypatch.setattr(board, "probe", lambda port, timeout=1.5, baud=None: 16 if baud == at["baud"] else None)
    monkeypatch.setattr(board.nb, "open_link", lambda port, baud: Link())
    monkeypatch.setattr(board, "_esp32_set_baud", lambda link, baud: (rates.append(baud), at.update(baud=baud)))
    assert board._esp32_probe("/dev/ttyUSB0") == 16 and rates == [board.ESP32_BAUD]
