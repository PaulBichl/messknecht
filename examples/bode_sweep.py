"""Bode sweep of a DUT with the Keysight 33500B and the DSO-X 3014T.

Generator -> DUT input and scope CH1, DUT output -> scope CH2, both with 10:1 probes.
"""

import numpy as np

from messknecht import GainPhaseMeter, Keysight33500B, KeysightDSOX3000T, log_frequencies

PROBE = 10.0
AMPLITUDE = 0.1  # Vpp

with KeysightDSOX3000T() as scope, Keysight33500B() as wfg:
    scope.initialize("TCPIP0::192.168.1.20::INSTR", reset=False)
    wfg.initialize("TCPIP0::192.168.1.21::INSTR", reset=True)

    wfg.set_output_load("highz")
    wfg.configure_sine(frequency=1e3, amplitude=AMPLITUDE, offset=0.0)
    wfg.output(True)
    for channel in (1, 2):
        scope.setup_channel(channel, offset=0.0, coupling="DC", probe_attenuation=PROBE, display=True)
    scope.setup_edge_trigger(source=1, level=0.0)

    meter = GainPhaseMeter(scope, wfg, AMPLITUDE, min_scale=1e-3 * PROBE, max_scale=5.0 * PROBE, max_amplitude=1.0)
    data = meter.sweep(
        log_frequencies(100, 100e3, 10),
        on_point=lambda f, gain, phase: print(f"{f:9.1f} Hz  {gain:7.2f} dB  {phase:7.1f} deg"),
    )
    wfg.output(False)

np.savetxt("bode.csv", data, delimiter=",", header="f_Hz,gain_dB,phase_deg", comments="")
