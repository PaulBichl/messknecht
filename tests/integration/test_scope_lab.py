"""Lab integration test for the Keysight DSO-X 3014T oscilloscope.

Feed any signal (e.g. the probe compensation output) into channel 1, then::

    hatch run lab --scope "USB0::...::INSTR" [--confirm]

The screenshot/CSV paths are printed so you can inspect the files.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from messknecht import KeysightDSOX3000T
from tests.conftest import integration_resource, record_lab_identity

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

pytestmark = pytest.mark.integration


@pytest.fixture
def scope(request: pytest.FixtureRequest) -> Iterator[KeysightDSOX3000T]:
    instrument = KeysightDSOX3000T()
    # No reset: keep the setup the user prepared at the instrument.
    instrument.initialize(integration_resource(request, "--scope"), False)
    record_lab_identity(request, instrument)
    yield instrument
    instrument.run()  # leave the scope running for the user
    instrument.close()


def test_identification(scope: KeysightDSOX3000T) -> None:
    idn = scope.idn
    print(f"\nScope *IDN? -> {idn}")
    assert "3014T" in idn or "DSO-X" in idn


def test_screenshot(scope: KeysightDSOX3000T, tmp_path: Path, confirm: Callable[[str], None]) -> None:
    target = scope.screenshot(tmp_path / "scope_screen.png")
    size = target.stat().st_size
    print(f"\nScreenshot saved to {target} ({size} bytes) - please open and confirm")
    assert target.read_bytes().startswith(b"\x89PNG")
    assert size > 10_000  # a real screen dump is tens of kilobytes
    confirm(f"Does {target} show the current scope screen?")


def test_waveform_to_csv(scope: KeysightDSOX3000T, tmp_path: Path) -> None:
    target = scope.save_waveform_csv(tmp_path / "scope_waveform.csv", channels=[1], points=1000)
    lines = target.read_text().splitlines()
    print(f"\nWaveform CSV saved to {target} ({len(lines) - 1} samples)")
    print(f"  header: {lines[0]}")
    print(f"  first : {lines[1]}")
    assert lines[0].startswith("time_s,")
    # :WAVeform:POINts is a request - the scope may return fewer points.
    assert 100 <= len(lines) - 1 <= 1000


def test_waveform_measurement(scope: KeysightDSOX3000T, confirm: Callable[[str], None]) -> None:
    vpp = scope.measure_vpp(1)
    frequency = scope.measure_frequency(1)
    print(f"\nCH1 measurements: Vpp={vpp:.4g} V, f={frequency:.6g} Hz (please sanity check)")
    assert vpp > 0.0  # a flat line means nothing is connected to CH1
    confirm("Do Vpp and f match the CH1 signal on the scope screen?")


def test_more_measurements(scope: KeysightDSOX3000T, confirm: Callable[[str], None]) -> None:
    print(
        f"\nCH1: Vrms={scope.measure_vrms(1):.4g} V, Vmax={scope.measure_vmax(1):.4g} V, "
        f"Vmin={scope.measure_vmin(1):.4g} V, T={scope.measure_period(1):.4g} s, "
        f"rise={scope.measure_rise_time(1):.4g} s, fall={scope.measure_fall_time(1):.4g} s, "
        f"duty={scope.measure_duty_cycle(1):.4g} % (please sanity check)"
    )
    # Phase/delay need a signal on CH2 as well; 9.9E+37 means "no valid measurement".
    print(f"CH1->CH2: phase={scope.measure_phase(1, 2):.4g} deg, delay={scope.measure_delay(1, 2):.4g} s")
    confirm("Are these measurements plausible for the signals on the scope?")


def test_channel_label(scope: KeysightDSOX3000T, confirm: Callable[[str], None]) -> None:
    scope.setup_channel(1, label="MESSKNECHT")
    print("\nCH1 label set to 'MESSKNECHT' - please check the scope screen")
    confirm("Is CH1 labelled 'MESSKNECHT' on the scope screen?")


def test_installed_options(scope: KeysightDSOX3000T) -> None:
    options = scope.installed_options
    print(f"\nInstalled options: {options}")
    assert all(option != "0" for option in options)


def test_set_date_time(scope: KeysightDSOX3000T, confirm: Callable[[str], None]) -> None:
    scope.set_date_time()
    print("\nScope clock set to this PC's time - please check the time shown on the scope screen")
    confirm("Does the scope show this PC's date and time?")


def test_no_pending_instrument_errors(scope: KeysightDSOX3000T) -> None:
    scope.check_errors()
