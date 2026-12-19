"""GainPhaseMeter logic on the simulated scope/generator, with the scope readings of a known DUT."""

from __future__ import annotations

import cmath
import math
from typing import TYPE_CHECKING

import numpy as np
import pytest

from messknecht import GainPhaseMeter, log_frequencies

if TYPE_CHECKING:
    from collections.abc import Callable

    from messknecht import Keysight33500B, KeysightDSOX3000T

INVALID = 9.9e37
SINE_CREST = 2 * math.sqrt(2)


def low_pass(f: float) -> complex:
    """First order low pass, corner at 1 kHz."""
    return 1 / (1 + 1j * f / 1e3)


def make_meter(
    monkeypatch: pytest.MonkeyPatch,
    scope: KeysightDSOX3000T,
    wfg: Keysight33500B,
    dut: Callable[[float], complex] = low_pass,
    amplitude: float = 1.0,
    max_scale: float = 5.0,
    max_amplitude: float | None = None,
    min_amplitude: float | None = None,
) -> GainPhaseMeter:
    """Meter whose scope readings are those of ``dut`` (input CH1, output CH2), limited to the screen."""
    meter = GainPhaseMeter(
        scope,
        wfg,
        amplitude,
        max_scale=max_scale,
        max_amplitude=max_amplitude,
        min_amplitude=min_amplitude,
        settle_s=0.0,
    )

    def peak(channel: int) -> float:
        gain = abs(dut(meter.frequency)) if channel == meter.ch_out else 1.0
        return min(gain * meter.used_amplitude / 2, 4 * meter.scales[channel])

    monkeypatch.setattr(scope, "measure_vmax", peak)
    monkeypatch.setattr(scope, "measure_vmin", lambda channel: -peak(channel))
    monkeypatch.setattr(scope, "measure_vpp", lambda channel: 2 * peak(channel))
    monkeypatch.setattr(scope, "measure_vrms", lambda channel, ac: 2 * peak(channel) / SINE_CREST)
    monkeypatch.setattr(scope, "measure_vratio", lambda out, in_: 20 * math.log10(abs(dut(meter.frequency))))
    monkeypatch.setattr(scope, "measure_phase", lambda out, in_: math.degrees(cmath.phase(dut(meter.frequency))))
    return meter


def test_log_frequencies() -> None:
    assert log_frequencies(100, 100e3, 1) == pytest.approx([100, 1e3, 10e3, 100e3])
    assert len(log_frequencies(100, 100e3, 10)) == 31


def test_sweep(monkeypatch: pytest.MonkeyPatch, sim_scope: KeysightDSOX3000T, sim_wfg: Keysight33500B) -> None:
    meter = make_meter(monkeypatch, sim_scope, sim_wfg)
    points: list[tuple[float, float, float]] = []
    data = meter.sweep([100.0, 1e3], on_point=lambda *point: points.append(point))
    assert data[:, 0] == pytest.approx([100, 1e3])
    assert data[:, 1] == pytest.approx([-0.043, -3.010], abs=1e-3)
    assert data[:, 2] == pytest.approx([-5.711, -45.0], abs=1e-3)
    assert np.array(points) == pytest.approx(data)


def test_measure_sets_generator_and_timebase(
    monkeypatch: pytest.MonkeyPatch, sim_scope: KeysightDSOX3000T, sim_wfg: Keysight33500B
) -> None:
    meter = make_meter(monkeypatch, sim_scope, sim_wfg, amplitude=0.5)
    scope_session, wfg_session = sim_scope.lowlevel.simulation, sim_wfg.lowlevel.simulation
    assert scope_session is not None
    assert wfg_session is not None
    wfg_session.log.clear()
    sim_wfg.configure_sine(frequency=2e3, amplitude=0.5, offset=0.0)
    expected = list(wfg_session.log)
    wfg_session.log.clear()
    scope_session.log.clear()
    meter.measure(2e3)
    assert wfg_session.log == expected
    # at least 3 periods of 2 kHz on 10 divisions: 150 us/div -> 200 us/div
    timebase = next(command for command in scope_session.log if command.startswith(":TIMebase:SCALe"))
    assert float(timebase.split()[1]) == 200e-6
    assert ":DIGitize" in scope_session.log


@pytest.mark.parametrize(
    ("gain", "scale"),
    [
        (100.0, 20.0),  # peak 50 V / 3 div = 16.7 V/div
        (1.0, 0.2),
        (0.01, 2e-3),
        (1.26, 0.2),  # peak 3.15 div: within the tolerance, stays at 0.2 V/div
    ],
)
def test_output_scale_is_a_1_2_5_step(
    monkeypatch: pytest.MonkeyPatch, sim_scope: KeysightDSOX3000T, sim_wfg: Keysight33500B, gain: float, scale: float
) -> None:
    meter = make_meter(monkeypatch, sim_scope, sim_wfg, dut=lambda f: complex(gain), max_scale=50.0)
    meter.measure(1e3)
    assert meter.out_scale == scale


def test_invalid_reading_is_retried_then_nan(
    monkeypatch: pytest.MonkeyPatch, sim_scope: KeysightDSOX3000T, sim_wfg: Keysight33500B
) -> None:
    meter = make_meter(monkeypatch, sim_scope, sim_wfg)
    readings = [INVALID, INVALID, -6.0]
    monkeypatch.setattr(sim_scope, "measure_vratio", lambda out, in_: readings.pop(0))
    assert meter.measure(1e3)[0] == -6.0

    monkeypatch.setattr(sim_scope, "measure_vratio", lambda out, in_: INVALID)
    monkeypatch.setattr(sim_scope, "measure_phase", lambda out, in_: INVALID)
    assert np.isnan(meter.measure(1e3)).all()


def test_amplitude_raised_when_noisy(
    monkeypatch: pytest.MonkeyPatch, sim_scope: KeysightDSOX3000T, sim_wfg: Keysight33500B
) -> None:
    meter = make_meter(monkeypatch, sim_scope, sim_wfg, amplitude=0.1, max_amplitude=1.0)
    monkeypatch.setattr(meter, "crest", lambda channel: 4.0 if meter.used_amplitude < 0.5 else SINE_CREST)
    meter.measure(1e3)
    assert meter.used_amplitude == pytest.approx(0.9)


def test_amplitude_lowered_when_output_is_flattened(
    monkeypatch: pytest.MonkeyPatch, sim_scope: KeysightDSOX3000T, sim_wfg: Keysight33500B
) -> None:
    meter = make_meter(monkeypatch, sim_scope, sim_wfg, amplitude=0.9, min_amplitude=0.01)
    monkeypatch.setattr(meter, "crest", lambda channel: 2.0 if meter.used_amplitude > 0.2 else SINE_CREST)
    meter.measure(1e3)
    assert meter.used_amplitude == pytest.approx(0.1)


def test_amplitude_is_fixed_by_default(
    monkeypatch: pytest.MonkeyPatch, sim_scope: KeysightDSOX3000T, sim_wfg: Keysight33500B
) -> None:
    meter = make_meter(monkeypatch, sim_scope, sim_wfg, amplitude=0.1)
    monkeypatch.setattr(meter, "crest", lambda channel: math.nan)
    meter.measure(1e3)
    assert meter.used_amplitude == 0.1


def test_find_corner(monkeypatch: pytest.MonkeyPatch, sim_scope: KeysightDSOX3000T, sim_wfg: Keysight33500B) -> None:
    meter = make_meter(monkeypatch, sim_scope, sim_wfg)
    assert meter.find_corner(500.0, gain_ref=0.0, step=1.01) == pytest.approx(1e3, rel=0.02)
    with pytest.raises(RuntimeError, match="No -3 dB point"):
        meter.find_corner(100.0, gain_ref=0.0, step=0.9, max_steps=5)
