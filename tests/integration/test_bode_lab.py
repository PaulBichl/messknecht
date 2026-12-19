"""Lab integration test for the Bode measurement (Keysight 33500B + DSO-X 3014T).

Connect the generator output to scope CH1 and CH2 (T-piece, BNC cables, no DUT), then::

    hatch run test tests/integration/test_bode_lab.py --scope "TCPIP0::...::INSTR" --wfg "TCPIP0::...::INSTR" -s

Without a DUT the gain is 0 dB and the phase 0 degrees at every frequency.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from messknecht import GainPhaseMeter, Keysight33500B, KeysightDSOX3000T, log_frequencies
from tests.conftest import integration_resource

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration


@pytest.fixture
def meter(request: pytest.FixtureRequest) -> Iterator[GainPhaseMeter]:
    scope_resource = integration_resource(request, "--scope")
    wfg_resource = integration_resource(request, "--wfg")
    with KeysightDSOX3000T() as scope, Keysight33500B() as wfg:
        scope.initialize(scope_resource, False)
        wfg.initialize(wfg_resource, True)
        wfg.set_output_load("highz")
        wfg.configure_sine(frequency=1e3, amplitude=1.0, offset=0.0)
        wfg.output(True)
        for channel in (1, 2):
            scope.setup_channel(channel, offset=0.0, coupling="DC", probe_attenuation=1.0, display=True)
        scope.setup_edge_trigger(source=1, level=0.0)
        yield GainPhaseMeter(scope, wfg, amplitude=1.0)
        wfg.output(False)
        scope.run()


def test_through_connection_is_flat(meter: GainPhaseMeter) -> None:
    print()
    data = meter.sweep(
        log_frequencies(100, 100e3, 2),
        on_point=lambda f, gain, phase: print(f"{f:9.1f} Hz  {gain:6.2f} dB  {phase:6.1f} deg"),
    )
    assert data[:, 1] == pytest.approx(0.0, abs=0.5)
    assert data[:, 2] == pytest.approx(0.0, abs=5.0)
