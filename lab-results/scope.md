# scope

Last sign-off: 2026-12-15, commit `7ef5daf`, messknecht 0.1.0
Instrument: `KEYSIGHT TECHNOLOGIES,DSO-X 3014T,MY59243060,07.60.2023080430`
Resource: `TCPIP0::192.168.125.44::INSTR` (LAN, VXI-11, pyvisa-py)

| Lab test | Feature | Result | Webcam | Date |
|---|---|---|---|---|
| `test_identification` | `idn` | ✅ | | 2026-12-15 |
| `test_screenshot` | `screenshot` | ✅ | | 2026-12-15 |
| `test_waveform_to_csv` | `save_waveform_csv` | ✅ | | 2026-12-15 |
| `test_waveform_measurement` | `measure_vpp`, `measure_frequency` | ✅ | | 2026-12-15 |
| `test_more_measurements` | `measure_vrms/vmax/vmin/period/rise_time/fall_time/duty_cycle`, `measure_phase/delay` | ✅ | | 2026-12-15 |
| `test_channel_label` | `setup_channel(label=)` | ✅ | ✅ | 2026-12-15 |
| `test_installed_options` | `installed_options`, `has_digital_channels` | ✅ | | 2026-12-15 |
| `test_set_date_time` | `set_date_time` | ✅ | | 2026-12-15 |
| `test_annotation` | `show_annotation`, `hide_annotation` | ✅ | ✅ | 2026-12-15 |
| `test_no_pending_instrument_errors` | `check_errors` | ✅ | | 2026-12-15 |

Notes:

- CH1 was connected to the probe comp output (10:1 probe): Vpp 2.6 V, f 1000 Hz,
  rise/fall 2.3 µs, duty 50 %. That matches the comp signal.
- `measure_phase`/`measure_delay` returned 9.9E+37 ("no valid measurement") because
  nothing was connected to CH2. They still need a run with a signal on CH2.
- `test_screenshot`, `test_set_date_time`, `test_annotation`: the screenshot PNGs
  were opened and checked. The date in the screenshot header matched the PC clock,
  and the note was in the image. On the live screen, the webcam showed the note gone
  after `hide_annotation`. While on LAN, the live status bar shows the IP address,
  not the clock.
- Installed options: MEMUP, SGM, EDK, WAVEGEN, ADVMATH, DVMCTR, RML (no MSO), so
  `has_digital_channels` is False.
