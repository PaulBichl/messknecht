from __future__ import annotations

import csv
from datetime import datetime
from typing import TYPE_CHECKING

import numpy as np
import pytest

from messknecht import KeysightDSOX3000T, ScopeCursors

if TYPE_CHECKING:
    from pathlib import Path


def _log(scope: KeysightDSOX3000T) -> list[str]:
    simulation = scope.lowlevel.simulation
    assert simulation is not None
    return simulation.log


def test_idn(sim_scope: KeysightDSOX3000T) -> None:
    assert "DSO-X 3014T" in sim_scope.idn


def test_get_waveform_shape_and_scaling(sim_scope: KeysightDSOX3000T) -> None:
    waveform = sim_scope.get_waveform(channel=1, points=500)
    assert waveform.source == "CHANnel1"
    assert waveform.voltage.size == 500
    assert waveform.time.size == 500
    # Simulation: fixed +/-3 V sine (see _KeysightDSOX3000TSimulation).
    assert waveform.voltage.max() == pytest.approx(3.0, rel=0.05)
    assert waveform.voltage.min() == pytest.approx(-3.0, rel=0.05)
    # Simulation: 100 us/div -> 1 ms across the 10 division screen.
    span = waveform.time[-1] - waveform.time[0]
    assert span == pytest.approx(1e-3, rel=0.05)
    assert waveform.preamble.points == 500


def test_get_waveform_uses_word_format(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.get_waveform(channel=2)
    log = _log(sim_scope)
    assert ":WAVeform:SOURce CHANnel2" in log
    assert ":WAVeform:FORMat WORD" in log
    assert ":WAVeform:UNSigned 1" in log
    assert ":WAVeform:BYTeorder LSBFirst" in log
    assert ":WAVeform:DATA?" in log


def test_save_waveform_csv(sim_scope: KeysightDSOX3000T, tmp_path: Path) -> None:
    target = tmp_path / "waveform.csv"
    written = sim_scope.save_waveform_csv(target, channels=[1, 2], points=250)
    assert written == target
    assert ":DIGitize CHANnel1,CHANnel2" in _log(sim_scope)
    with target.open() as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == ["time_s", "channel1_V", "channel2_V"]
    assert len(rows) == 1 + 250
    values = [float(cell) for cell in rows[1]]
    assert len(values) == 3


def test_save_waveform_csv_single_channel_without_acquire(sim_scope: KeysightDSOX3000T, tmp_path: Path) -> None:
    target = tmp_path / "single.csv"
    sim_scope.save_waveform_csv(target, channels=1, acquire=False)
    assert not any(entry.startswith(":DIGitize") for entry in _log(sim_scope))
    assert target.exists()


def test_screenshot_png(sim_scope: KeysightDSOX3000T, tmp_path: Path) -> None:
    target = sim_scope.screenshot(tmp_path / "screen.png")
    data = target.read_bytes()
    assert data.startswith(b"\x89PNG")
    assert ":HARDcopy:INKSaver 0" in _log(sim_scope)


def test_screenshot_bmp_grayscale(sim_scope: KeysightDSOX3000T, tmp_path: Path) -> None:
    target = sim_scope.screenshot(tmp_path / "screen.bmp", palette="grayscale")
    assert target.read_bytes().startswith(b"BM")
    assert any("GRAYscale" in entry for entry in _log(sim_scope))


def test_screenshot_invalid_suffix_and_palette(sim_scope: KeysightDSOX3000T, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unsupported screenshot format"):
        sim_scope.screenshot(tmp_path / "screen.jpg")
    with pytest.raises(ValueError, match="Invalid palette"):
        sim_scope.screenshot(tmp_path / "screen.png", palette="sepia")


def test_setup_channel_and_timebase(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.setup_channel(1, scale=0.5, offset=0.25, coupling="dc", probe_attenuation=10, display=True)
    sim_scope.setup_timebase(scale=1e-3, position=0.0)
    log = _log(sim_scope)
    assert ":CHANnel1:SCALe 0.5" in log
    assert ":CHANnel1:OFFSet 0.25" in log
    assert ":CHANnel1:COUPling DC" in log
    assert ":CHANnel1:PROBe 10" in log
    assert ":TIMebase:SCALe 0.001" in log


def test_setup_edge_trigger(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.setup_edge_trigger(source=2, level=1.2, slope="negative")
    log = _log(sim_scope)
    assert ":TRIGger:MODE EDGE" in log
    assert ":TRIGger:EDGE:SOURce CHANnel2" in log
    assert ":TRIGger:EDGE:LEVel 1.2" in log
    assert ":TRIGger:EDGE:SLOPe NEGative" in log


def test_invalid_arguments(sim_scope: KeysightDSOX3000T) -> None:
    with pytest.raises(ValueError, match="Channel must be"):
        sim_scope.get_waveform(channel=5)
    with pytest.raises(ValueError, match="points_mode"):
        sim_scope.get_waveform(channel=1, points_mode="turbo")
    with pytest.raises(ValueError, match="Invalid slope"):
        sim_scope.setup_edge_trigger(slope="up")
    with pytest.raises(ValueError, match="Coupling"):
        sim_scope.setup_channel(1, coupling="XY")


def test_acquisition_control_commands(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.run()
    sim_scope.stop()
    sim_scope.single()
    sim_scope.digitize(1)
    sim_scope.autoscale()
    log = _log(sim_scope)
    for command in (":RUN", ":STOP", ":SINGle", ":DIGitize CHANnel1", ":AUToscale"):
        assert command in log


def test_digitize_leaves_roll_mode(sim_scope: KeysightDSOX3000T, monkeypatch: pytest.MonkeyPatch) -> None:
    sim_scope.digitize(1)
    assert ":TIMebase:MODE MAIN" not in _log(sim_scope)

    monkeypatch.setattr(sim_scope.lowlevel, "get_timebase_mode", lambda: "ROLL")
    start = len(_log(sim_scope))
    sim_scope.digitize(1)
    log = _log(sim_scope)[start:]
    assert log.index(":TIMebase:MODE MAIN") < log.index(":DIGitize CHANnel1")


def test_measurements_return_floats(sim_scope: KeysightDSOX3000T) -> None:
    assert isinstance(sim_scope.measure_vpp(1), float)
    assert sim_scope.measure_frequency(1) == pytest.approx(1000.0, abs=1.0)
    assert isinstance(sim_scope.measure_vaverage(1), float)


def test_waveform_time_axis_is_monotonic(sim_scope: KeysightDSOX3000T) -> None:
    waveform = sim_scope.get_waveform(1, points=100)
    assert np.all(np.diff(waveform.time) > 0)


def test_setup_channel_label(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.setup_channel(2, label="VOUT")
    log = _log(sim_scope)
    assert ':CHANnel2:LABel "VOUT"' in log
    assert ":DISPlay:LABel 1" in log


def test_channel_label_with_quotes_raises(sim_scope: KeysightDSOX3000T) -> None:
    with pytest.raises(ValueError, match="double quotes"):
        sim_scope.setup_channel(1, label='say "hi"')


def test_installed_options_drops_empty_slots(sim_scope: KeysightDSOX3000T) -> None:
    options = sim_scope.installed_options
    assert "*OPT?" in _log(sim_scope)
    assert "0" not in options
    assert "WAVEGEN" in options


def test_has_digital_channels(sim_scope: KeysightDSOX3000T, monkeypatch: pytest.MonkeyPatch) -> None:
    simulation = sim_scope.lowlevel.simulation
    assert simulation is not None
    assert sim_scope.has_digital_channels is False
    monkeypatch.setattr(simulation.backend, "OPTIONS", "0,MSO,MEMUP,WAVEGEN")
    assert sim_scope.has_digital_channels is True


def test_additional_measurement_commands(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.measure_vrms(1)
    sim_scope.measure_vrms(2, ac=True)
    sim_scope.measure_vmax(1)
    sim_scope.measure_vmin(1)
    sim_scope.measure_period(1)
    sim_scope.measure_rise_time(1)
    sim_scope.measure_fall_time(1)
    sim_scope.measure_duty_cycle(1)
    sim_scope.measure_phase(1, 2)
    sim_scope.measure_delay(3, 4)
    log = _log(sim_scope)
    assert ":MEASure:VRMS? DISPlay,DC,CHANnel1" in log
    assert ":MEASure:VRMS? DISPlay,AC,CHANnel2" in log
    assert ":MEASure:VMAX? CHANnel1" in log
    assert ":MEASure:VMIN? CHANnel1" in log
    assert ":MEASure:PERiod? CHANnel1" in log
    assert ":MEASure:RISetime? CHANnel1" in log
    assert ":MEASure:FALLtime? CHANnel1" in log
    assert ":MEASure:DUTYcycle? CHANnel1" in log
    assert ":MEASure:PHASe? CHANnel1,CHANnel2" in log
    assert ":MEASure:DELay:DEFine RISing,0,MIDDle,RISing,0,MIDDle" in log
    assert ":MEASure:DELay? AUTO,CHANnel3,CHANnel4" in log


def test_measure_delay_manual_edges(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.measure_delay(1, 2, edge1=2, edge2=3, slope2="falling", threshold1="upper")
    log = _log(sim_scope)
    assert log.index(":MEASure:DELay:DEFine RISing,2,UPPer,FALLing,3,MIDDle") < log.index(
        ":MEASure:DELay? MANual,CHANnel1,CHANnel2"
    )


def test_measure_delay_invalid_definition(sim_scope: KeysightDSOX3000T) -> None:
    with pytest.raises(ValueError, match="both be 0"):
        sim_scope.measure_delay(1, 2, edge1=0, edge2=1)
    with pytest.raises(ValueError, match="edge number"):
        sim_scope.measure_delay(1, 2, edge1=1001, edge2=1)
    with pytest.raises(ValueError, match="slope"):
        sim_scope.measure_delay(1, 2, slope1="up")
    with pytest.raises(ValueError, match="threshold"):
        sim_scope.measure_delay(1, 2, threshold2="50%")


def test_set_date_time(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.set_date_time(datetime(2026, 12, 4, 9, 5, 7, 900000))  # noqa: DTZ001 - the scope clock is local time
    log = _log(sim_scope)
    assert ":SYSTem:DATE 2026,12,4" in log
    assert ":SYSTem:TIME 9,5,7" in log


@pytest.mark.parametrize("option", ["set_date_time=true", "SetDateTime=true"])
def test_initialize_set_date_time_option(option: str) -> None:
    with KeysightDSOX3000T() as scope:
        scope.initialize("SIM::scope", False, f"simulate=true, {option}")
        log = _log(scope)
        assert any(entry.startswith(":SYSTem:DATE ") for entry in log)
        assert any(entry.startswith(":SYSTem:TIME ") for entry in log)


def test_initialize_keeps_clock_by_default(sim_scope: KeysightDSOX3000T) -> None:
    assert not any(entry.startswith((":SYSTem:DATE", ":SYSTem:TIME")) for entry in _log(sim_scope))


def test_show_annotation(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.show_annotation("CH1: VOUT, 10:1 probe", annotation=3)
    log = _log(sim_scope)
    text_index = log.index(':DISPlay:ANNotation3:TEXT "CH1: VOUT, 10:1 probe"')
    on_index = log.index(":DISPlay:ANNotation3 1")
    assert text_index < on_index


def test_hide_annotation(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.hide_annotation(2)
    assert ":DISPlay:ANNotation2 0" in _log(sim_scope)


def test_screenshot_leaves_annotations(sim_scope: KeysightDSOX3000T, tmp_path: Path) -> None:
    sim_scope.screenshot(tmp_path / "screen.png")
    assert not any("ANNotation" in entry for entry in _log(sim_scope))


@pytest.mark.parametrize(
    ("text", "annotation", "match"),
    [('say "hi"', 1, "double quotes"), ("x" * 255, 1, "254"), ("ok", 11, "Annotation"), ("ok", 0, "Annotation")],
)
def test_show_annotation_rejects_invalid(sim_scope: KeysightDSOX3000T, text: str, annotation: int, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        sim_scope.show_annotation(text, annotation=annotation)


def test_setup_acquisition_average(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.setup_acquisition("average", averages=16)
    log = _log(sim_scope)
    assert log.index(":ACQuire:TYPE AVERage") < log.index(":ACQuire:COUNt 16")


@pytest.mark.parametrize(("mode", "keyword"), [("normal", "NORMal"), ("HResolution", "HRESolution"), ("peak", "PEAK")])
def test_setup_acquisition_modes(sim_scope: KeysightDSOX3000T, mode: str, keyword: str) -> None:
    sim_scope.setup_acquisition(mode)
    log = _log(sim_scope)
    assert f":ACQuire:TYPE {keyword}" in log
    assert not any(command.startswith(":ACQuire:COUNt") for command in log)


@pytest.mark.parametrize(
    ("mode", "averages", "match"),
    [("sample", None, "acquisition type"), ("average", 1, "Average count"), ("normal", 8, "only applies")],
)
def test_setup_acquisition_rejects_invalid(
    sim_scope: KeysightDSOX3000T, mode: str, averages: int | None, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        sim_scope.setup_acquisition(mode, averages=averages)


def test_measure_vratio(sim_scope: KeysightDSOX3000T) -> None:
    assert isinstance(sim_scope.measure_vratio(2, 1), float)
    sim_scope.measure_vratio(3, 4, interval="display")
    log = _log(sim_scope)
    assert ":MEASure:VRATio? CYCLe,CHANnel2,CHANnel1" in log
    assert ":MEASure:VRATio? DISPlay,CHANnel3,CHANnel4" in log


def test_measure_vratio_rejects_invalid_interval(sim_scope: KeysightDSOX3000T) -> None:
    with pytest.raises(ValueError, match="interval"):
        sim_scope.measure_vratio(2, 1, interval="screen")


def test_on_screen_measurements(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.clear_measurements()
    sim_scope.show_frequency(1)
    sim_scope.show_vratio(2, 1)
    sim_scope.show_phase(2, 1)
    log = _log(sim_scope)
    assert ":MEASure:CLEar" in log
    assert ":MEASure:FREQuency CHANnel1" in log
    assert ":MEASure:VRATio CYCLe,CHANnel2,CHANnel1" in log
    assert ":MEASure:PHASe CHANnel2,CHANnel1" in log


def test_setup_cursors_manual(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.setup_cursors("manual", source=2)
    log = _log(sim_scope)
    commands = [
        ":MARKer:MODE MANual",
        ":MARKer:XUNits SEConds",
        ":MARKer:YUNits BASE",
        ":MARKer:X1Y1source CHANnel2",
        ":MARKer:X2Y2source CHANnel2",
    ]
    # Mode first: a source command outside WAVeform mode would switch to MANual anyway.
    assert [line for line in log if line.startswith(":MARKer")] == commands


def test_setup_cursors_track_with_two_sources(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.setup_cursors("track", source=1, source2=3)
    log = _log(sim_scope)
    assert log.index(":MARKer:MODE WAVeform") < log.index(":MARKer:X1Y1source CHANnel1")
    assert ":MARKer:X2Y2source CHANnel3" in log


def test_setup_cursors_off(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.setup_cursors("off")
    assert [line for line in _log(sim_scope) if line.startswith(":MARKer")] == [":MARKer:MODE OFF"]


@pytest.mark.parametrize(
    ("mode", "source2", "match"),
    [("measurement", None, "cursor mode"), ("manual", 2, "track"), ("track", 5, "Channel")],
)
def test_setup_cursors_rejects_invalid(
    sim_scope: KeysightDSOX3000T, mode: str, source2: int | None, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        sim_scope.setup_cursors(mode, source=1, source2=source2)


def test_place_cursor(sim_scope: KeysightDSOX3000T) -> None:
    sim_scope.place_cursor(1, x=-1.5e-3, y=0.25)
    sim_scope.place_cursor(2, x=2e-3)
    marker_commands = [line for line in _log(sim_scope) if line.startswith(":MARKer")]
    assert marker_commands == [":MARKer:X1Position -0.0015", ":MARKer:Y1Position 0.25", ":MARKer:X2Position 0.002"]


@pytest.mark.parametrize(("cursor", "x", "match"), [(3, 0.0, "Cursor"), (1, None, "x, y")])
def test_place_cursor_rejects_invalid(sim_scope: KeysightDSOX3000T, cursor: int, x: float | None, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        sim_scope.place_cursor(cursor, x=x)


def test_read_cursors(sim_scope: KeysightDSOX3000T) -> None:
    cursors = sim_scope.read_cursors()
    # Simulation: fixed mode/source answers, positions are the generic float default.
    assert cursors.mode == "manual"
    assert cursors.source1 == cursors.source2 == "CHAN1"
    assert all(isinstance(value, float) for value in (cursors.x1, cursors.x2, cursors.y1, cursors.y2))
    log = _log(sim_scope)
    for query in (":MARKer:MODE?", ":MARKer:X1Y1source?", ":MARKer:X2Position?", ":MARKer:Y2Position?"):
        assert query in log


def test_read_cursors_when_off_skips_positions(sim_scope: KeysightDSOX3000T, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sim_scope.lowlevel, "get_marker_mode", lambda: "OFF")
    cursors = sim_scope.read_cursors()
    assert cursors.mode == "off"
    assert cursors.x1 is None
    assert cursors.dx is None
    assert not any("Position?" in line for line in _log(sim_scope))


def test_scope_cursors_deltas() -> None:
    cursors = ScopeCursors("manual", "CHAN1", "CHAN1", x1=-1e-3, x2=1e-3, y1=0.5, y2=2.0)
    assert cursors.dx == pytest.approx(2e-3)
    assert cursors.inverse_dx == pytest.approx(500.0)
    assert cursors.dy == pytest.approx(1.5)
    same = ScopeCursors("track", "CHAN1", "CHAN2", x1=1e-3, x2=1e-3, y1=None, y2=None)
    assert same.inverse_dx is None
    assert same.dy is None


def test_marker_lowlevel_keywords(sim_scope: KeysightDSOX3000T) -> None:
    lowlevel = sim_scope.lowlevel
    lowlevel.set_marker_mode("hex")
    lowlevel.set_marker_x_units("hertz")
    lowlevel.set_marker_y_units("percent")
    lowlevel.get_marker_x_delta()
    lowlevel.get_marker_y_delta()
    log = _log(sim_scope)
    for command in (
        ":MARKer:MODE HEX",
        ":MARKer:XUNits HERTz",
        ":MARKer:YUNits PERCent",
        ":MARKer:XDELta?",
        ":MARKer:YDELta?",
    ):
        assert command in log
    with pytest.raises(ValueError, match="X cursor unit"):
        lowlevel.set_marker_x_units("volts")
