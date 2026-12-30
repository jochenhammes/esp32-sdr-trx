"""espdr.iqengine: the host side of the research I/Q path (no hardware)."""
import json
import queue

import numpy as np
import pytest

from espdr import cli_tx, config, iqengine, nb, sim, thermal, txlink


def split(records):
    i = (records & 0xFFFF).astype(np.uint16).view(np.int16).astype(float) / 64
    q = (records >> 16).astype(np.uint16).view(np.int16).astype(float) / 64
    return i, q


def test_records_hold_dac_units_and_never_look_like_the_end_record():
    s = iqengine.Shaper(iqengine.HOST_RATE, power_db=0.0)
    x = np.exp(2j * np.pi * np.arange(1000) / 100)
    rec = s.process(x)
    i, q = split(rec)
    assert np.allclose(i, iqengine.FULL_PEAK * x.real, atol=0.05) and np.allclose(q, iqengine.FULL_PEAK * x.imag, atol=0.05)
    assert not np.any(rec & 0x10000)                       # the end record has this bit set
    i, q = split(iqengine.Shaper(iqengine.HOST_RATE, power_db=-6.0).process(x))
    assert abs(np.abs(i + 1j * q).max() - iqengine.FULL_PEAK * 10 ** (-6 / 20)) < 0.1


def test_too_large_an_envelope_is_limited_without_turning_the_phase():
    s = iqengine.Shaper(iqengine.HOST_RATE)
    i, q = split(s.process(np.array([3 + 4j, 0.1 + 0.1j])))
    assert s.clipped == 1
    assert abs(np.hypot(i[0], q[0]) - iqengine.FULL_PEAK) < 0.1 and abs(q[0] / i[0] - 4 / 3) < 1e-3


def test_the_offset_is_applied_across_block_boundaries():
    s = iqengine.Shaper(iqengine.HOST_RATE, offset_hz=1234.0)
    rec = np.concatenate([s.process(np.ones(n, complex)) for n in (7, 500, 93)])
    i, q = split(rec)
    z = i + 1j * q
    assert np.allclose(np.angle(z[1:] * np.conj(z[:-1])), 2 * np.pi * 1234.0 / iqengine.HOST_RATE, atol=1e-3)


def test_tune_reaches_the_wanted_frequency_with_the_offset():
    for hz in (2_320_100_000, 2_350_000_000, 2_449_900_000):
        for ppm in (0.0, 2.8, -5.0):
            lo, actual, offset = iqengine.tune(hz, ppm)
            assert abs(actual + offset - hz) < 1e-6 and abs(offset) < 400


def test_the_drift_memory(tmp_path):
    state = tmp_path / "heat.json"
    cold = iqengine.Drift(thermal.Thermal(42.0, iqengine.HOST_RATE, 2.35e9), state, now=1000.0)
    assert cold.start == 0.0
    cold(10 * iqengine.HOST_RATE)                           # ten seconds on the air: most of the rise has happened
    full = thermal.DEFAULT["iq_early_hz"]
    assert 0.8 * full < cold.rise() < full
    cold.save(now=1010.0)
    soon = iqengine.Drift(thermal.Thermal(42.0, iqengine.HOST_RATE, 2.35e9), state, now=1012.0)
    later = iqengine.Drift(thermal.Thermal(42.0, iqengine.HOST_RATE, 2.35e9), state, now=1100.0)
    assert 0.8 * json.loads(state.read_text())["rise"] < soon.start < json.loads(state.read_text())["rise"]
    assert later.start < 10
    assert soon(100)[0] < cold.thermal.correction_hz(1)[0] + full          # it starts from the warm state, not from zero
    assert abs((later(1)[0] - soon(1)[0]) - (soon.start - later.start)) < 20


def test_the_switch_on_rise_with_two_lags_starts_flat():
    p = dict(thermal.DEFAULT, early_hz=1000.0, early_lag=3.0, k=0.0, k3=0.0)
    e = thermal.error_hz(np.array([0.0, 0.1, 3.0, 60.0]), 42.0, p)
    assert e[0] == 0 and e[1] < 1.0 and abs(e[2] - 1000 * (1 - 2 / np.e)) < 1e-6 and abs(e[3] - 1000) < 0.1


def stream(link, records, lo=2_350_000_000):
    s = txlink.Session(link)
    s.configure_iq(lo, 60)
    s.begin_iq(expect_word=txlink.lo_word(lo))
    q = queue.Queue()
    for r in records:
        q.put(r)
    q.put(None)
    return s.stream(q, target_fill=iqengine.TARGET_FILL)


def test_a_session_reaches_the_simulated_chip():
    esp = sim.SimTx(speed=1.0)          # real time: at ten times the speed the simulated ring holds only 8 ms
    shaper = iqengine.Shaper(iqengine.HOST_RATE, -6.0)
    records = [shaper.process(0.5 * np.exp(2j * np.pi * 700 * np.arange(a, a + 2000) / iqengine.HOST_RATE)) for a in range(0, 30000, 2000)]
    summary = stream(nb.Link(esp), records)
    sent = np.concatenate(records)
    assert summary["reason"] == 0 and summary["underruns"] == 0
    assert np.array_equal(np.array(esp.played[:len(sent)], dtype=np.uint32), sent)


def test_the_chip_keeps_the_signal_inside_the_band():
    for lo in (txlink.TX_MIN_HZ + 40_000, txlink.TX_MAX_HZ - 40_000):
        with pytest.raises(txlink.TxError):
            stream(nb.Link(sim.SimTx()), [], lo=lo)


def test_the_command_line(tmp_path, capsys):
    f = tmp_path / "x.cf32"
    np.zeros(960, np.complex64).tofile(f)
    base = ["-f", "2350", "-m", "iq", "--linear", "-i", str(f), "--iq-rate", "96000", "--dry-run", "--accept-licence"]
    assert cli_tx.main(base) == 0
    assert "IQ with amplitude" in capsys.readouterr().err
    for bad in (["-m", "usb"], ["-f", "2320.01"], ["--power", "3"], ["--iq-rate", "1000"]):
        with pytest.raises(SystemExit):
            cli_tx.main(base + bad)


def test_the_power_can_change_during_a_session():
    s = iqengine.Shaper(iqengine.HOST_RATE, power_db=0.0)
    s.set_power(-6.0)
    assert abs(s.peak - iqengine.FULL_PEAK * 10 ** (-6 / 20)) < 1e-9
    for bad in (1.0, -41.0):
        with pytest.raises(ValueError):
            s.set_power(bad)


def test_the_saved_correction_and_the_heat_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert config.iq_correction() is None
    config.iq_correction_file().parent.mkdir(parents=True)
    config.iq_correction_file().write_text('{"iq": [-0.02, -0.06], "dc": [0.0, -0.36]}')
    assert config.iq_correction() == ((-0.02, -0.06), (0.0, -0.36))
    config.iq_correction_file().write_text('{"iq": [1]}')
    with pytest.raises(ValueError):
        config.iq_correction()
    assert config.heat_file("/x/thermal-ABC.json").name == "iq-heat-ABC.json"
    assert config.heat_file("/x/thermal.json").name == "iq-heat-thermal.json"
