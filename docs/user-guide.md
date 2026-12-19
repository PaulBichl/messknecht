# User Guide

messknecht is a small instrument driver library on top of [pyvisa](https://pyvisa.readthedocs.io/).
It currently drives:

| Instrument | Class | Highlights |
|---|---|---|
| TTi PL303QMD (dual PSU) | `TTiPL303QMD` | channel properties, output on/off, protection |
| Keysight DSO-X 3014T (scope) | `KeysightDSOX3000T` | waveform → CSV, screenshots, basic setup |
| Keysight 33500B (waveform gen.) | `Keysight33500B` | standard waveforms, arbs from CSV |
| Keysight 34450A (DMM) | `Keysight34450A` | `configure.voltage_dc(...)`, continuous/triggered |

Complete runnable scripts live in [`examples/`](../examples) — they are the fastest way to get started.

## Installation

```bash
pip install .
```

You also need a VISA backend, one of:

- Keysight IO Libraries or NI-VISA (recommended in the lab), or
- the pure Python backend: `pip install pyvisa-py` (then pass `visa_library=@py`, see below).

With pyvisa-py, USB instruments need `pip install pyusb` and serial ones
`pip install pyserial` (the hatch dev environment has both). On Linux, USB
devices are root-only by default; a udev rule gives your user access (replug
the instrument afterwards):

```bash
# /etc/udev/rules.d/99-keysight-usbtmc.rules
SUBSYSTEM=="usb", ATTR{idVendor}=="2a8d", MODE="0660", GROUP="users"
SUBSYSTEM=="usb", ATTR{idVendor}=="0957", MODE="0660", GROUP="users"
```

## Finding your instrument

```bash
python -m messknecht        # lists all VISA resources visible on this machine
```

Typical resource strings: `USB0::0x2A8D::0x0396::MY58493xx::INSTR`,
`TCPIP0::192.168.1.20::INSTR`, `ASRL/dev/ttyACM0::INSTR` (serial).
pyvisa-py lists USB IDs in decimal (`USB0::10893::45848::MY58020105::0::INSTR`);
the hex form `USB0::0x2A8D::0xB318::MY58020105::INSTR` opens the same instrument.

## Connecting: `initialize()`

Every driver is used the same way:

```python
from messknecht import Keysight34450A

dmm = Keysight34450A()
dmm.initialize("USB0::...::INSTR", reset=True)   # reset: start from *RST defaults
...
dmm.close()
```

or with a context manager (closes automatically):

```python
with Keysight34450A() as dmm:
    dmm.initialize("USB0::...::INSTR", True)
    ...
```

### The option string

`initialize(res, reset, option_string="")` takes `key=value` pairs separated by `,` or `;`:

| Key | Example | Meaning |
|---|---|---|
| `simulate` | `simulate=true` | run against the built-in simulation (no hardware) |
| `timeout` | `timeout=10000` | VISA I/O timeout in ms (default 5000) |
| `id_query` | `id_query=false` | check `*IDN?` against the driver's model before the reset (default `true`) |
| `error_check` | `error_check=true` | query the error queue after **every** write (slow, great for debugging) |
| `visa_library` | `visa_library=@py` | select the pyvisa backend (e.g. pyvisa-py) |

```python
dmm.initialize("USB0::...::INSTR", True, "timeout=10000, error_check=true")
```

## Error handling

The library raises exceptions and never logs — wrap calls in `try/except` and
log yourself if you need to. All library errors derive from
`messknecht.MessknechtError`:

```python
from messknecht import MessknechtError, InstrumentTimeoutError

try:
    value = dmm.read()
except InstrumentTimeoutError:
    print("increase the timeout or check the trigger settings")
except MessknechtError as error:
    print(f"instrument problem: {error}")
```

Invalid *arguments* (wrong channel number, unknown keyword, ...) raise plain
`ValueError` before anything is sent to the instrument.

## Power supply — TTi PL303QMD

```python
from messknecht import TTiPL303QMD

with TTiPL303QMD() as psu:
    psu.initialize("ASRL/dev/ttyACM0::INSTR", True)

    psu.ch1.configure(voltage=5.0, current_limit=0.1)   # one call ...
    psu.ch2.voltage = 12.0                              # ... or properties
    psu.ch2.current_limit = 0.5

    psu.ch1.output = True
    print(psu.ch1.measured_voltage, psu.ch1.measured_current)

    psu.output_all(False)     # both outputs off
    psu.local()               # give the front panel back to the user
```

Also available per channel: `ovp`, `ocp` (protection trip points),
`current_range` (`CurrentRange.LOW` = 500 mA range, 0.1 mA meter resolution
and 0.01 mA setting resolution; the output must be off to change it).

Over LAN the PSU must be opened as a raw socket on port 9221:
`TCPIP0::<ip>::9221::SOCKET`. Its `TCPIP0::<ip>::INSTR` (VXI-11) resource
only supports LXI discovery: every query returns the `*IDN?` string.

## Oscilloscope — Keysight DSO-X 3014T

Set up signals, trigger and resolution interactively at the scope — the driver
deliberately covers only basic setup plus data readout:

```python
from messknecht import KeysightDSOX3000T

with KeysightDSOX3000T() as scope:
    scope.initialize("USB0::...::INSTR", False)     # False: keep the scope setup!

    scope.save_waveform_csv("wave.csv", channels=[1, 2], points=2000)
    scope.screenshot("screen.png")                  # .png or .bmp

    print(scope.measure_vpp(1), scope.measure_frequency(1))
```

Measurements (all take a channel number, default 1, and wait for a complete
acquisition): `measure_vpp`, `measure_vmax`, `measure_vmin`, `measure_vaverage`,
`measure_vrms` (`ac=True` removes the DC part), `measure_frequency`,
`measure_period`, `measure_duty_cycle` (%), `measure_rise_time`,
`measure_fall_time`, and between two channels `measure_phase(1, 2)` (degrees)
and `measure_delay(1, 2)` (seconds, `t(channel2 edge) - t(channel1 edge)`).
A measurement the scope cannot make (e.g. no edge on screen) returns `9.9e37`.

For a DUT's gain and phase (e.g. a Bode sweep, input on CH1, output on CH2):
`measure_vratio(2, 1)` returns 20·log10(ACRMS CH2 / ACRMS CH1) in dB, over whole
signal periods (`interval="display"` uses the full screen), and
`measure_phase(2, 1)` the phase of CH2 relative to CH1. Small, noisy signals
get better with averaging: `setup_acquisition("average", averages=16)`
(back with `setup_acquisition("normal")`; also `"hresolution"` and `"peak"`).

To have measurements in a screenshot, put them in the scope's measurement panel:
`show_frequency(1)`, `show_vratio(2, 1)`, `show_phase(2, 1)`;
`clear_measurements()` removes them all.

`measure_delay` always sets the delay edges first (`:MEASure:DELay:DEFine`),
so the result does not depend on what was configured at the front panel:

- `slope1`/`slope2`: `"rising"` (default) or `"falling"`.
- `threshold1`/`threshold2`: `"lower"`, `"middle"` (default) or `"upper"` -
  the scope's measurement thresholds, 10/50/90 % of Vbase..Vtop unless
  changed at the scope.
- `edge1`/`edge2`: 0 (default) uses the `channel1` edge closest to the
  timebase reference and the nearest `channel2` edge. 1..1000 picks the n-th
  edge counted from the left screen edge. Either both are 0 or neither.

```python
scope.measure_delay(1, 2)                    # rising -> rising, 50 %
scope.measure_delay(1, 2, slope2="falling")  # rising -> falling
scope.measure_delay(1, 2, edge1=1, edge2=2)  # 1st CH1 edge -> 2nd CH2 edge
```

Notes:

- `save_waveform_csv(..., acquire=True)` (default) runs one fresh acquisition
  (`:DIGitize`) so all channels come from the same trigger; the scope is left
  stopped. Use `acquire=False` to read what is currently on screen.
- `points_mode="raw"` reads the full acquisition memory (scope must be stopped).
- `get_waveform(channel)` returns time/voltage numpy arrays if you want the
  data instead of a file.
- Basic setup helpers exist if you need them:
  `setup_channel(1, scale=0.5, coupling="dc", label="VOUT")`, `setup_timebase(scale=1e-3)`,
  `setup_edge_trigger(source=1, level=0.5, slope="positive")`, `autoscale()`,
  `run()/stop()/single()/digitize()`.
- `setup_channel` and `setup_timebase` round `scale` up to the next 1-2-5 step
  (0.03 → 0.05 V/div), like the scope's knobs. For an exact value use
  `scope.lowlevel.set_channel_scale(1, 0.03)` / `set_timebase_scale(...)`.
- `initialize(..., option_string="set_date_time=true")` (or `SetDateTime=true`)
  sets the scope clock to this PC's local time after connecting, so the time
  stamps in screenshots and saved files are right. `scope.set_date_time()` does
  the same at any time; pass a `datetime` to set a specific moment.
- `scope.show_annotation("CH1: VOUT, 10:1 probe")` puts a text note on the
  screen (e.g. to document the setup; it shows up in screenshots too) until
  `scope.hide_annotation()`. It uses annotation box 1, pick another with
  `annotation=2..10`.
- `scope.installed_options` lists the installed licenses (e.g. `WAVEGEN`,
  `MEMUP`). Digital channels need the `MSO` license
  (`scope.has_digital_channels`) and are not wrapped.

## Waveform generator — Keysight 33500B

```python
from messknecht import Keysight33500B

with Keysight33500B() as wfg:
    wfg.initialize("TCPIP0::...::INSTR", True)

    # standard waveforms (amplitude in Vpp)
    wfg.configure_sine(frequency=1e3, amplitude=1.0, offset=0.0)
    wfg.configure_square(frequency=1e3, amplitude=1.0, duty_cycle=25.0)
    wfg.configure_ramp(frequency=100.0, amplitude=2.0, symmetry=50.0)  # triangle
    wfg.set_phase(90.0)            # phase offset in degrees (-360 ... +360)
    wfg.configure_dc(offset=1.5)

    wfg.set_output_load(50)        # 50 Ohm terminated load (default)
    wfg.set_output_load("highz")   # scope / high impedance input
    wfg.get_output_load()          # -> 50.0 or math.inf
    wfg.output(True)

    # arbitrary waveform from CSV (one value per line, or comma separated)
    wfg.load_arbitrary_csv("my_arb.csv", sample_rate=100e3, amplitude=1.0)
```

Sweep and burst modulate the waveform configured before (sine, square, ...):

```python
wfg.configure_sine(amplitude=1.0)
wfg.configure_sweep(start=1e3, stop=10e3, time=1.0)          # repeats continuously
wfg.configure_sweep(start=10.0, stop=100e3, time=2.0, spacing="log")
wfg.disable_sweep()

wfg.configure_sine(frequency=1e3, amplitude=1.0)
wfg.configure_burst(cycles=5, period=10e-3)                  # 5 cycles every 10 ms
wfg.configure_burst(cycles=5, trigger_source="bus")          # 5 cycles per trigger() ...
wfg.trigger()                                                # ... software trigger
wfg.disable_burst()
```

Only one of sweep, burst and modulation can be active at a time: enabling one
switches the others off (instrument behaviour).

Output load: the generator always has a 50 Ω source impedance. The load
setting only tells it what is connected, so the programmed amplitude and
offset appear at the load. If the setting is wrong, you get twice
(`50` into high Z) or half (`"highz"` into 50 Ω) the voltage.

Arb notes: samples are normalized to −1…+1 (`normalize=False` to forbid),
8…1,000,000 points, repetition rate = `sample_rate / number_of_points`.
`load_arbitrary(values, ...)` takes a Python sequence instead of a file.

## Bode measurement — generator + scope

`GainPhaseMeter` measures gain and phase of a DUT. Connect the generator to the
DUT input and scope CH1, the DUT output to CH2:

```python
from messknecht import GainPhaseMeter, log_frequencies

PROBE = 10.0
wfg.set_output_load("highz")
wfg.configure_sine(frequency=1e3, amplitude=0.1, offset=0.0)
wfg.output(True)
for channel in (1, 2):
    scope.setup_channel(channel, offset=0.0, coupling="DC", probe_attenuation=PROBE, display=True)
scope.setup_edge_trigger(source=1, level=0.0)

meter = GainPhaseMeter(scope, wfg, amplitude=0.1, min_scale=1e-3 * PROBE, max_scale=5.0 * PROBE, max_amplitude=1.0)
data = meter.sweep(log_frequencies(100, 100e3, 10), on_point=print)  # rows of f / Hz, gain / dB, phase / deg
```

- Both channels are rescaled at every point so the signal fills the screen
  without clipping, always in 1-2-5 steps. `min_scale`/`max_scale` are the V/div limits: scope limit
  times probe attenuation.
- The generator amplitude starts at `amplitude` / Vpp. With `max_amplitude` it
  is raised while the signal is noisy, with `min_amplitude` lowered while the
  output is flattened (the DUT clips). Both are judged by the crest factor.
- A reading the scope cannot make is repeated, then returned as `nan`.
- `meter.measure(f)` measures one frequency. `meter.find_corner(f0, gain, step=0.99)`
  steps down from `f0` to the first frequency 3 dB below `gain` (`step=1.01`: up).

Full script: [`examples/bode_sweep.py`](../examples/bode_sweep.py).

## Multimeter — Keysight 34450A

```python
from messknecht import Keysight34450A

with Keysight34450A() as dmm:
    dmm.initialize("USB0::...::INSTR", True)

    # continuous (default): every read() triggers a fresh measurement
    dmm.configure.voltage_dc(range=10, resolution=1.5e-6)
    print(dmm.read())

    # triggered: measure only on demand (BUS trigger)
    dmm.configure.voltage_dc(range=10, continuous=False)
    print(dmm.read())              # arms, software-triggers, fetches

    # several readings per trigger + statistics (works in both modes)
    samples = dmm.read_samples(50, timeout_ms=30000)
    print(samples.mean, samples.std, samples.min, samples.max)
    print(samples.values)          # numpy array of all readings
```

- Ranges (V DC): 0.1, 1, 10, 100, 1000 or `"AUTO"`; resolutions: `3.0e-5`,
  `2.0e-5`, `1.5e-6` (5½ digits) — only together with a fixed range.
- Other functions: `configure.voltage_ac / current_dc / current_ac /
  resistance / resistance_4wire / frequency / capacitance / continuity / diode`.
- An over-range measurement raises `OverloadError` instead of returning 9.9e37.
- `read_samples(n)` takes the readings back to back (`SAMPle:COUNt n`) and
  sets the sample count back to 1 afterwards. Allow for `n` times the time of
  one reading in `timeout_ms`. `std` is the sample standard deviation.

## Simulation mode

Every driver runs without hardware when you pass `simulate=true`:

```python
psu.initialize("SIM::psu", True, "simulate=true")
```

This is a debugging aid for *script logic*, not a device model. Commands are
accepted and logged; numeric reads (`dmm.read()`, measurements, frequency, …)
return a plausible default with a little noise, and the scope produces a fixed
sine wave and placeholder screenshots. It deliberately does **not** model
device state, so setpoints do not round-trip, and most string readbacks
(e.g. `FUNCtion?`) raise `SimulationError` — the few that are simulated
(`CONFigure?`, the scope's waveform preamble and `*OPT?`) return a fixed canned response
that does not reflect what you configured.
Use it to check that a script *runs* and sends the right commands; confirm real
values on hardware.

## Low level access

Everything the application layer does not cover is available on the low level
driver, which is a thin, documented wrapper around the SCPI commands:

```python
scope.lowlevel.set_waveform_points_mode("RAW")
scope.lowlevel.write(":ACQuire:TYPE AVERage")     # raw SCPI as last resort
print(scope.lowlevel.query(":ACQuire:TYPE?"))
```

## Troubleshooting

- **`InstrumentConnectionError`** — wrong resource string or no VISA backend.
  Run `python -m messknecht` to list resources. "identifies as ..." means the
  address belongs to a different instrument; `id_query=false` skips the check
  (e.g. for a compatible model with a different name).
- **`InstrumentTimeoutError`** — the instrument needs longer than the VISA
  timeout (big transfers, slow measurements): pass `timeout=...` in the option
  string, or check that the instrument isn't waiting for a trigger.
- **Raw TCP sockets** (`TCPIP0::host::5025::SOCKET`) work; prefer `::INSTR`
  resources when available. Exception: the PL303QMD needs
  `TCPIP0::<ip>::9221::SOCKET` (see its section).
- **Debugging SCPI traffic**: `error_check=true` in the option string raises
  immediately on the command that the instrument rejected.
