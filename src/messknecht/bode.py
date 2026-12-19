"""Frequency response (Bode) measurement with a waveform generator and a scope.

The generator drives the DUT; the scope measures the DUT input on ``ch_in`` and
the output on ``ch_out``. The result is gain (dB) and phase (degrees) per frequency.

Usage::

    from messknecht import GainPhaseMeter, log_frequencies

    meter = GainPhaseMeter(scope, wfg, amplitude=0.1)
    data = meter.sweep(log_frequencies(100, 100e3, 10))  # rows of (f, gain, phase)
"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

import numpy as np

from messknecht.instruments.keysight_dsox3000t import round_scale

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from messknecht.instruments.keysight_33500b import Keysight33500B
    from messknecht.instruments.keysight_dsox3000t import KeysightDSOX3000T

#: The scope answers 9.9e37 for "no valid measurement" (e.g. signal clipped off screen).
INVALID_READING = 9.0e37

#: Half the screen height in divisions (8 vertical divisions, offset 0 in the middle).
HALF_SCREEN_DIV = 4.0

#: A peak may exceed the target by this factor before the V/div changes (no toggling between two steps).
TARGET_TOLERANCE = 1.1


def log_frequencies(f_start: float, f_stop: float, points_per_decade: float) -> np.ndarray:
    """Logarithmically spaced frequencies from ``f_start`` to ``f_stop`` (both included)."""
    n = round(np.log10(f_stop / f_start) * points_per_decade) + 1
    return np.logspace(np.log10(f_start), np.log10(f_stop), n)


class GainPhaseMeter:
    """Measures gain and phase of a DUT at single frequencies.

    The channels must be set up beforehand (probe, coupling, labels) with offset 0;
    the generator output must be on. Per frequency the timebase shows at least
    ``periods`` signal periods, both channels are rescaled so the signal peaks fill
    up to ``target_div`` of the 4 half-screen divisions, and the generator amplitude
    is adapted to the signal quality (see :meth:`fit_amplitude`). V/div and s/div are
    always 1-2-5 steps.

    Everything is decided from what the scope shows; nothing assumes a DUT model.

    Args:
        scope: Connected scope, triggering on the DUT input.
        wfg: Connected waveform generator, output to the DUT input.
        amplitude: Preferred sine amplitude / Vpp; every point starts with it.
        ch_in: Scope channel at the DUT input.
        ch_out: Scope channel at the DUT output.
        min_scale: Smallest V/div (scope limit x probe attenuation).
        max_scale: Largest V/div (scope limit x probe attenuation).
        max_amplitude: Largest amplitude / Vpp for noisy outputs; ``None`` = ``amplitude`` (no raise).
        min_amplitude: Smallest amplitude / Vpp for distorted outputs; ``None`` = ``amplitude`` (no lowering).
        crest_limits: Crest factor Vpp / Vrms(AC) range taken as a clean sine (ideal 2.83);
            below means a flattened (clipped) output, above means noise.
        target_div: Largest signal peak / divisions after rescaling.
        periods: Smallest number of signal periods on screen.
        settle_s: Wait after a frequency or amplitude change.
    """

    def __init__(
        self,
        scope: KeysightDSOX3000T,
        wfg: Keysight33500B,
        amplitude: float,
        ch_in: int = 1,
        ch_out: int = 2,
        min_scale: float = 1e-3,
        max_scale: float = 5.0,
        max_amplitude: float | None = None,
        min_amplitude: float | None = None,
        crest_limits: tuple[float, float] = (2.6, 3.1),
        target_div: float = 3.0,
        periods: float = 3.0,
        settle_s: float = 0.1,
    ) -> None:
        self.scope = scope
        self.wfg = wfg
        self.amplitude = amplitude
        self.ch_in = ch_in
        self.ch_out = ch_out
        self.min_scale = min_scale
        self.max_scale = max_scale
        self.max_amplitude = amplitude if max_amplitude is None else max_amplitude
        self.min_amplitude = amplitude if min_amplitude is None else min_amplitude
        self.crest_limits = crest_limits
        self.target_div = target_div
        self.periods = periods
        self.settle_s = settle_s
        self.frequency = 1e3
        self.used_amplitude = amplitude  # amplitude of the last measured point
        # V/div per channel, kept between points
        self.scales = {ch_in: round_scale(max(amplitude / 2 / target_div, min_scale)), ch_out: 0.2}

    @property
    def out_scale(self) -> float:
        """Current V/div of ``ch_out``."""
        return self.scales[self.ch_out]

    def set_frequency(self, frequency: float) -> None:
        """Generator frequency (at the preferred ``amplitude``) and matching timebase."""
        self.frequency = frequency
        self.used_amplitude = self.amplitude
        self.wfg.configure_sine(frequency=frequency, amplitude=self.amplitude, offset=0.0)
        self.scope.setup_timebase(scale=self.periods / frequency / 10, position=0.0)
        time.sleep(self.settle_s)

    def set_amplitude(self, amplitude: float) -> None:
        """Generator amplitude / Vpp at the current frequency."""
        self.used_amplitude = amplitude
        self.wfg.configure_sine(frequency=self.frequency, amplitude=amplitude, offset=0.0)
        time.sleep(self.settle_s)

    def peak(self, channel: int) -> float:
        """Largest absolute voltage on ``channel`` in the current acquisition (inf if invalid)."""
        vmax = self.scope.measure_vmax(channel)
        vmin = self.scope.measure_vmin(channel)
        if abs(vmax) > INVALID_READING or abs(vmin) > INVALID_READING:
            return float("inf")
        return max(abs(vmax), abs(vmin))

    def is_clipped(self, channel: int, peak: float) -> bool:
        """Whether ``peak`` reaches the screen edge (the scope's ADC range) of ``channel``."""
        return peak >= 0.97 * HALF_SCREEN_DIV * self.scales[channel]

    def _limit_scale(self, scale: float) -> float:
        """``scale`` within ``min_scale`` .. ``max_scale``, as a 1-2-5 step."""
        return round_scale(min(max(scale, self.min_scale), self.max_scale))

    def fit_channels(self, channels: tuple[int, ...] | None = None, max_iterations: int = 8) -> dict[int, float]:
        """Rescale ``channels`` (default both) until none clips and each peak fits ``target_div``.

        A clipped channel (peak at the screen edge, or no valid reading) is zoomed out
        by a factor of 4, otherwise the V/div is set to peak / ``target_div``, both
        rounded up to a 1-2-5 step. All channels share one acquisition per iteration.
        Returns the V/div per channel.
        """
        channels = (self.ch_in, self.ch_out) if channels is None else channels
        for _ in range(max_iterations):
            for ch in channels:
                self.scope.setup_channel(ch, scale=self.scales[ch])
            self.scope.digitize()
            done = True
            for ch in channels:
                scale = self.scales[ch]
                peak = self.peak(ch)
                if self.is_clipped(ch, peak):
                    smallest = largest = self._limit_scale(scale * 4)
                else:
                    smallest = self._limit_scale(peak / self.target_div / TARGET_TOLERANCE)
                    largest = self._limit_scale(peak / self.target_div)
                if not smallest <= scale <= largest:
                    self.scales[ch] = largest
                    done = False
            if done:
                break
        return dict(self.scales)

    def fit_output(self, max_iterations: int = 8) -> float:
        """Rescale only ``ch_out`` (see :meth:`fit_channels`); returns its V/div."""
        return self.fit_channels((self.ch_out,), max_iterations)[self.ch_out]

    def crest(self, channel: int) -> float:
        """Crest factor Vpp / Vrms(AC) of ``channel`` in the current acquisition (nan if invalid)."""
        vpp = self.scope.measure_vpp(channel)
        vrms = self.scope.measure_vrms(channel, ac=True)
        if vpp > INVALID_READING or not 0 < vrms < INVALID_READING:
            return float("nan")
        return vpp / vrms

    def fit_amplitude(self, max_iterations: int = 6) -> float:
        """Rescale the channels and adapt the generator amplitude; returns the amplitude / Vpp.

        Starts at ``amplitude``. A clean sine has the crest factor 2.83. If the output
        is flattened (crest below ``crest_limits``, e.g. the DUT clips) the amplitude is
        divided by 3, down to ``min_amplitude``. If either channel is noisy (crest above)
        it is multiplied by 3, up to ``max_amplitude``, but never again after a lowering.
        No valid crest reading counts as noisy.
        """
        low, high = self.crest_limits
        amplitude = self.amplitude
        lowered = False
        for _ in range(max_iterations):
            if amplitude != self.used_amplitude:
                self.set_amplitude(amplitude)
            self.fit_channels()
            crest_out = self.crest(self.ch_out)
            crest_in = self.crest(self.ch_in)
            noisy = not (crest_out <= high and crest_in <= high)  # nan -> noisy
            if crest_out < low and amplitude > self.min_amplitude:
                amplitude = max(amplitude / 3, self.min_amplitude)
                lowered = True
            elif noisy and amplitude < self.max_amplitude and not lowered:
                amplitude = min(amplitude * 3, self.max_amplitude)
            else:
                break
        return self.used_amplitude

    def measure(self, frequency: float, retries: int = 2) -> tuple[float, float]:
        """Gain / dB and phase / deg (output relative to input) at ``frequency``.

        Before reading, both channels are rescaled and the amplitude is adapted
        (:meth:`fit_amplitude`). A reading the scope marks invalid, or a phase outside
        +-180 deg (noise), is taken again up to ``retries`` times and is ``nan`` if
        it never gets valid.
        """
        self.set_frequency(frequency)
        self.fit_amplitude()
        gain = phase = math.nan
        for _ in range(retries + 1):
            self.scope.digitize()
            gain = self.scope.measure_vratio(self.ch_out, self.ch_in)
            phase = self.scope.measure_phase(self.ch_out, self.ch_in)
            if abs(gain) >= INVALID_READING:
                gain = math.nan
            if abs(phase) > 180.0:
                phase = math.nan
            if not (math.isnan(gain) or math.isnan(phase)):
                break
        return gain, phase

    def sweep(
        self, frequencies: Iterable[float], on_point: Callable[[float, float, float], object] | None = None
    ) -> np.ndarray:
        """Measure all frequencies.

        Args:
            frequencies: Frequencies / Hz, e.g. from :func:`log_frequencies`.
            on_point: Called with (f, gain, phase) after each point, e.g. to print the progress.

        Returns:
            One row of (f / Hz, gain / dB, phase / deg) per frequency; readings
            that never got valid are ``nan`` (see :meth:`measure`).
        """
        rows = []
        for f in frequencies:
            gain, phase = self.measure(float(f))
            rows.append((float(f), gain, phase))
            if on_point is not None:
                on_point(float(f), gain, phase)
        return np.array(rows)

    def find_corner(
        self, f_start: float, gain_ref: float, step: float, drop_db: float = 3.0, max_steps: int = 200
    ) -> float:
        """Step from ``f_start`` by factor ``step`` until the gain is ``drop_db`` below the reference.

        The reference is ``gain_ref`` or the highest gain met on the way, whichever is larger,
        so a start in a ripple dip still measures from the passband peak on that side.
        Returns the first frequency at which the scope shows the drop (no interpolation).
        ``step < 1`` searches downwards (lower corner), ``step > 1`` upwards.

        Raises:
            RuntimeError: If no such frequency is found within ``max_steps``.
        """
        f = f_start
        for _ in range(max_steps):
            f *= step
            gain, _ = self.measure(f)
            if math.isnan(gain):
                continue
            gain_ref = max(gain_ref, gain)
            if gain <= gain_ref - drop_db:
                return f
        msg = f"No -{drop_db:g} dB point found from {f_start:g} Hz with step {step}"
        raise RuntimeError(msg)
