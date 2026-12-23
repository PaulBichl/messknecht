"""Driver for Keysight InfiniiVision 3000T X-series oscilloscopes (e.g. DSO-X 3014T).

Scope of this driver (deliberately small): complex triggering, resolution and
channel alignment are best done interactively at the instrument. The
application layer focuses on what you want to automate afterwards - basic
channel/timebase/trigger setup, acquisition control, saving waveforms to CSV,
taking screenshots and placing the cursors.

Waveform scaling (manual, ``:WAVeform:PREamble``)::

    voltage = (raw - y_reference) * y_increment + y_origin
    time    = (index - x_reference) * x_increment + x_origin

Usage::

    from messknecht import KeysightDSOX3000T

    with KeysightDSOX3000T() as scope:
        scope.initialize("USB0::0x2A8D::...::INSTR", reset=False)
        scope.save_waveform_csv("waveform.csv", channels=[1, 2])
        scope.screenshot("screen.png")

Driver specific option (``initialize()`` option string):

``set_date_time``         ``true``/``false`` - set the scope clock to the date
                          and time of this PC after connecting (default
                          ``false``). ``SetDateTime`` is accepted as well.
"""

from __future__ import annotations

import csv
import dataclasses
import math
import re
import struct
import zlib
from datetime import datetime
from pathlib import Path

import numpy as np

from messknecht.core.exceptions import InstrumentDataError
from messknecht.core.instrument import InstrumentApplication, VisaInstrument
from messknecht.core.options import option_as_bool
from messknecht.core.scpi import scpi_bool, scpi_number
from messknecht.core.simulation import SimulationBackend

#: Timeout used for acquisition-dependent transfers (digitize can take a while).
TRANSFER_TIMEOUT_MS = 30000.0
#: Number of on-screen annotation text boxes (``:DISPlay:ANNotation<n>``).
ANNOTATION_COUNT = 10
#: Maximum length of an annotation text.
ANNOTATION_MAX_LENGTH = 254

#: ``:ACQuire:COUNt`` range in averaging mode.
AVERAGE_COUNT_MIN = 2
AVERAGE_COUNT_MAX = 65536

_ACQUIRE_TYPES = {"NORMAL": "NORMal", "AVERAGE": "AVERage", "HRESOLUTION": "HRESolution", "PEAK": "PEAK"}
_MEASURE_INTERVALS = {"CYCLE": "CYCLe", "DISPLAY": "DISPlay"}
_POINTS_MODES = {"NORMAL": "NORMal", "MAXIMUM": "MAXimum", "RAW": "RAW"}
_IMAGE_FORMATS = {".png": "PNG", ".bmp": "BMP"}

#: Cursors X1/Y1 and X2/Y2 (``:MARKer`` commands).
CURSOR_COUNT = 2
_MARKER_MODES = {
    "OFF": "OFF",
    "MEASUREMENT": "MEASurement",
    "MEAS": "MEASurement",
    "MANUAL": "MANual",
    "MAN": "MANual",
    "WAVEFORM": "WAVeform",
    "WAV": "WAVeform",
    "BINARY": "BINary",
    "BIN": "BINary",
    "HEX": "HEX",
}
_MARKER_X_UNITS = {
    "SECONDS": "SEConds",
    "SEC": "SEConds",
    "HERTZ": "HERTz",
    "HERT": "HERTz",
    "DEGREES": "DEGRees",
    "DEGR": "DEGRees",
    "PERCENT": "PERCent",
    "PERC": "PERCent",
}
_MARKER_Y_UNITS = {"BASE": "BASE", "PERCENT": "PERCent", "PERC": "PERCent"}
#: User facing cursor modes of :meth:`KeysightDSOX3000T.setup_cursors` -> ``:MARKer:MODE``.
_CURSOR_MODES = {"OFF": "OFF", "MANUAL": "MANual", "TRACK": "WAVeform"}
#: ``:MARKer:MODE?`` answers -> mode names of :class:`ScopeCursors`.
_CURSOR_MODE_NAMES = {
    "OFF": "off",
    "MAN": "manual",
    "WAV": "track",
    "MEAS": "measurement",
    "BIN": "binary",
    "HEX": "hex",
}


@dataclasses.dataclass(frozen=True)
class WaveformPreamble:
    """Decoded ``:WAVeform:PREamble?`` response."""

    format: int  #: 0 = BYTE, 1 = WORD, 4 = ASCii
    type: int  #: 0 = NORMal, 1 = PEAK, 2 = AVERage, 3 = HRESolution
    points: int
    count: int
    x_increment: float
    x_origin: float
    x_reference: int
    y_increment: float
    y_origin: float
    y_reference: int


@dataclasses.dataclass(frozen=True)
class ScopeWaveform:
    """A downloaded waveform: sample times in seconds, values in Volts."""

    source: str
    time: np.ndarray
    voltage: np.ndarray
    preamble: WaveformPreamble


@dataclasses.dataclass(frozen=True)
class ScopeCursors:
    """The scope's cursors as read back by :meth:`KeysightDSOX3000T.read_cursors`.

    Positions are ``None`` while the scope has no cursor positions (mode
    ``"off"``, ``"binary"`` or ``"hex"``).
    """

    mode: str  #: "off", "manual", "track", "measurement", "binary" or "hex"
    source1: str  #: source of X1/Y1 as the scope names it, e.g. "CHAN1"; "NONE" when off
    source2: str  #: source of X2/Y2
    x1: float | None  #: seconds
    x2: float | None  #: seconds
    y1: float | None  #: unit of source1 (Volts for a channel)
    y2: float | None  #: unit of source2

    @property
    def dx(self) -> float | None:
        """``x2 - x1`` in seconds (the scope's ΔX)."""
        return None if self.x1 is None or self.x2 is None else self.x2 - self.x1

    @property
    def dy(self) -> float | None:
        """``y2 - y1`` (the scope's ΔY)."""
        return None if self.y1 is None or self.y2 is None else self.y2 - self.y1

    @property
    def inverse_dx(self) -> float | None:
        """``1 / dx`` in Hertz (the scope's 1/ΔX); ``None`` when ``dx`` is missing or zero."""
        dx = self.dx
        return None if not dx else 1.0 / dx


def _keyword(table: dict[str, str], value: str, what: str) -> str:
    """Look up the SCPI keyword for ``value`` (case-insensitive); ``ValueError`` if unknown."""
    keyword = table.get(value.strip().upper())
    if keyword is None:
        allowed = ", ".join(sorted({word.lower() for word in table.values()}))
        msg = f"Invalid {what} {value!r}; allowed: {allowed}"
        raise ValueError(msg)
    return keyword


def _tiny_png() -> bytes:
    """A minimal valid 1x1 PNG (simulation screenshot placeholder)."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)  # 1x1 px, 8 bit grayscale
    pixel_data = zlib.compress(b"\x00\x80")  # scanline filter 0 + one gray pixel
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixel_data) + chunk(b"IEND", b"")


def _tiny_bmp() -> bytes:
    """A minimal valid 1x1 24-bit BMP (simulation screenshot placeholder)."""
    pixel = b"\x80\x80\x80\x00"  # BGR + row padding
    dib = struct.pack("<IiiHHIIiiII", 40, 1, 1, 1, 24, 0, len(pixel), 2835, 2835, 0, 0)
    offset = 14 + len(dib)
    file_header = struct.pack("<2sIHHI", b"BM", offset + len(pixel), 0, 0, offset)
    return file_header + dib + pixel


class _KeysightDSOX3000TSimulation(SimulationBackend):
    """Minimal simulation: a fixed-scale sine waveform and a placeholder screenshot.

    Unlike the other drivers this backend returns synthetic *binary* data,
    because binary transfers (waveform download, screenshot) cannot fall back to
    a generic default the way numeric queries can. Apart from a canned ``*OPT?``
    response it models nothing else: the
    only state is the requested point count so that ``get_waveform(points=N)``
    returns ``N`` samples; all setup writes are logged and ignored. The cursor
    mode and source queries get fixed answers (manual, channel 1); cursor
    positions fall back to the generic float default. The frame is
    always WORD format (matching what :meth:`KeysightDSOX3000T.get_waveform`
    requests) with a +/-3 V, 3-cycle sine.
    """

    IDN = "KEYSIGHT TECHNOLOGIES,DSO-X 3014T,MYSIM00001,07.60.2024"
    #: Canned ``*OPT?`` response (the licenses of the lab scope, no MSO).
    OPTIONS = "0,0,MEMUP,SGM,EDK,WAVEGEN,ADVMATH,DVMCTR,RML"

    _DEFAULT_POINTS = 1000
    _TIMEBASE = 100e-6  # s/div; the screen spans 10 divisions
    _Y_REFERENCE = 32768  # WORD-format mid scale
    _Y_INCREMENT = 8.0 / 65536  # 8 divisions of 1 V/div across the WORD range
    _AMPLITUDE_V = 3.0  # sine peak, in Volts

    def reset(self) -> None:
        self.state.clear()
        self.state["points"] = self._DEFAULT_POINTS

    def _points(self) -> int:
        value = self.state.get("points", self._DEFAULT_POINTS)
        assert isinstance(value, int)
        return value

    def handle_write(self, command: str) -> None:
        match = re.fullmatch(r":?WAV(?:EFORM)?:POIN(?:TS)?\s+(\d+)", command.strip(), flags=re.IGNORECASE)
        if match is not None:
            self.state["points"] = int(match.group(1))

    def handle_query(self, command: str) -> str | None:
        normalized = command.strip().lstrip(":").upper()
        if normalized == "*OPT?":
            return self.OPTIONS
        if normalized.startswith(("WAV:PRE", "WAVEFORM:PRE")):
            points = self._points()
            x_increment = 10.0 * self._TIMEBASE / points
            x_origin = -5.0 * self._TIMEBASE
            return (
                f"1,0,{points},1,{x_increment:.6E},{x_origin:.6E},0,"
                f"{self._Y_INCREMENT:.6E},0.000000E+00,{self._Y_REFERENCE}"
            )
        if normalized.startswith(("WAV:POIN", "WAVEFORM:POIN")):
            return str(self._points())
        if normalized.startswith(("TIM:MODE", "TIMEBASE:MODE")):
            return "MAIN"
        if normalized.startswith(("MARK:MODE", "MARKER:MODE")):
            return "MAN"
        if re.match(r"MARK(?:ER)?:X[12]Y[12]", normalized):
            return "CHAN1"
        return None

    def handle_query_binary(self, command: str) -> bytes | None:
        normalized = command.strip().lstrip(":").upper()
        if normalized.startswith(("DISP:DATA", "DISPLAY:DATA")):
            return _tiny_bmp() if "BMP" in normalized else _tiny_png()
        if normalized.startswith(("WAV:DATA", "WAVEFORM:DATA")):
            points = self._points()
            indices = np.arange(points)
            amplitude_counts = self._AMPLITUDE_V / self._Y_INCREMENT
            samples = self._Y_REFERENCE + amplitude_counts * np.sin(2.0 * math.pi * 3.0 * indices / points)
            return samples.astype("<u2").tobytes()  # get_waveform requests LSBFirst
        return None


class KeysightDSOX3000TLowLevel(VisaInstrument):
    """Low level SCPI wrapper for the InfiniiVision 3000T X-series."""

    SIMULATION_BACKEND = _KeysightDSOX3000TSimulation
    ID_PATTERN = r"DSO-X 3\d{3}T"

    @staticmethod
    def _channel(channel: int) -> str:
        if not 1 <= channel <= KeysightDSOX3000T.CHANNEL_COUNT:
            msg = f"Channel must be 1..{KeysightDSOX3000T.CHANNEL_COUNT}, got {channel}"
            raise ValueError(msg)
        return f"CHANnel{channel}"

    # -- acquisition control ---------------------------------------------------

    def run(self) -> None:
        """``:RUN`` - continuous acquisition."""
        self.write(":RUN")

    def stop(self) -> None:
        """``:STOP`` - stop acquiring."""
        self.write(":STOP")

    def single(self) -> None:
        """``:SINGle`` - a single acquisition, then stop."""
        self.write(":SINGle")

    def digitize(self, *sources: str) -> None:
        """``:DIGitize [<source>,...]`` - acquire the sources, then stop."""
        argument = " " + ",".join(sources) if sources else ""
        self.write(f":DIGitize{argument}")

    def autoscale(self) -> None:
        """``:AUToscale`` - automatic scope setup for the connected signals."""
        self.write(":AUToscale")

    def set_acquire_type(self, type_: str) -> None:
        """``:ACQuire:TYPE {NORMal|AVERage|HRESolution|PEAK}``."""
        keyword = _ACQUIRE_TYPES.get(type_.strip().upper())
        if keyword is None:
            msg = f"Invalid acquisition type {type_!r}; allowed: normal, average, hresolution, peak"
            raise ValueError(msg)
        self.write(f":ACQuire:TYPE {keyword}")

    def set_acquire_count(self, count: int) -> None:
        """``:ACQuire:COUNt <count>`` - number of averages in averaging mode (2..65536)."""
        if not AVERAGE_COUNT_MIN <= count <= AVERAGE_COUNT_MAX:
            msg = f"Average count must be {AVERAGE_COUNT_MIN}..{AVERAGE_COUNT_MAX}, got {count}"
            raise ValueError(msg)
        self.write(f":ACQuire:COUNt {int(count)}")

    # -- vertical / horizontal / trigger -----------------------------------------

    def set_channel_display(self, channel: int, on: bool) -> None:
        """``:CHANnel<n>:DISPlay {ON|OFF}``."""
        self.write(f":{self._channel(channel)}:DISPlay {scpi_bool(on)}")

    def set_channel_scale(self, channel: int, volts_per_div: float) -> None:
        """``:CHANnel<n>:SCALe <scale>`` in Volts/division."""
        self.write(f":{self._channel(channel)}:SCALe {scpi_number(volts_per_div)}")

    def set_channel_offset(self, channel: int, volts: float) -> None:
        """``:CHANnel<n>:OFFSet <offset>`` in Volts (center screen value)."""
        self.write(f":{self._channel(channel)}:OFFSet {scpi_number(volts)}")

    def set_channel_coupling(self, channel: int, coupling: str) -> None:
        """``:CHANnel<n>:COUPling {AC|DC}``."""
        keyword = coupling.strip().upper()
        if keyword not in {"AC", "DC"}:
            msg = f"Coupling must be 'AC' or 'DC', got {coupling!r}"
            raise ValueError(msg)
        self.write(f":{self._channel(channel)}:COUPling {keyword}")

    def set_channel_label(self, channel: int, label: str) -> None:
        """``:CHANnel<n>:LABel <string>`` - label shown on screen (truncated to 32 characters)."""
        if '"' in label:
            msg = f"A channel label must not contain double quotes, got {label!r}"
            raise ValueError(msg)
        self.write(f':{self._channel(channel)}:LABel "{label}"')

    def set_display_labels(self, on: bool) -> None:
        """``:DISPlay:LABel {ON|OFF}`` - show the channel labels."""
        self.write(f":DISPlay:LABel {scpi_bool(on)}")

    def set_channel_probe(self, channel: int, attenuation: float) -> None:
        """``:CHANnel<n>:PROBe <attenuation>`` - probe attenuation factor (e.g. 10)."""
        self.write(f":{self._channel(channel)}:PROBe {scpi_number(attenuation)}")

    def set_timebase_scale(self, seconds_per_div: float) -> None:
        """``:TIMebase:SCALe <scale>`` in seconds/division."""
        self.write(f":TIMebase:SCALe {scpi_number(seconds_per_div)}")

    def set_timebase_position(self, seconds: float) -> None:
        """``:TIMebase:POSition <pos>`` - delay between trigger and screen center."""
        self.write(f":TIMebase:POSition {scpi_number(seconds)}")

    def get_timebase_mode(self) -> str:
        """``:TIMebase:MODE?`` - ``MAIN``, ``WIND``, ``XY`` or ``ROLL``."""
        return self.query(":TIMebase:MODE?").upper()

    def set_timebase_mode(self, mode: str) -> None:
        """``:TIMebase:MODE {MAIN|WINDow|XY|ROLL}``."""
        self.write(f":TIMebase:MODE {mode}")

    def set_trigger_mode_edge(self) -> None:
        """``:TRIGger:MODE EDGE``."""
        self.write(":TRIGger:MODE EDGE")

    def set_edge_trigger_source(self, source: str) -> None:
        """``:TRIGger:EDGE:SOURce <source>`` (e.g. ``CHANnel1``, ``EXTernal``, ``LINE``)."""
        self.write(f":TRIGger:EDGE:SOURce {source}")

    def set_edge_trigger_level(self, volts: float) -> None:
        """``:TRIGger:EDGE:LEVel <level>`` in Volts."""
        self.write(f":TRIGger:EDGE:LEVel {scpi_number(volts)}")

    def set_edge_trigger_slope(self, slope: str) -> None:
        """``:TRIGger:EDGE:SLOPe {POSitive|NEGative|EITHer|ALTernate}``."""
        allowed = {
            "POSITIVE": "POSitive",
            "POS": "POSitive",
            "NEGATIVE": "NEGative",
            "NEG": "NEGative",
            "EITHER": "EITHer",
            "EITH": "EITHer",
            "ALTERNATE": "ALTernate",
            "ALT": "ALTernate",
        }
        mnemonic = allowed.get(slope.strip().upper())
        if mnemonic is None:
            msg = f"Invalid slope {slope!r}; allowed: positive, negative, either, alternate"
            raise ValueError(msg)
        self.write(f":TRIGger:EDGE:SLOPe {mnemonic}")

    # -- waveform transfer -------------------------------------------------------

    def set_waveform_source(self, source: str) -> None:
        """``:WAVeform:SOURce <source>``."""
        self.write(f":WAVeform:SOURce {source}")

    def set_waveform_format(self, format_: str) -> None:
        """``:WAVeform:FORMat {BYTE|WORD|ASCii}``."""
        self.write(f":WAVeform:FORMat {format_}")

    def set_waveform_points_mode(self, mode: str) -> None:
        """``:WAVeform:POINts:MODE {NORMal|MAXimum|RAW}``."""
        self.write(f":WAVeform:POINts:MODE {mode}")

    def set_waveform_points(self, points: int) -> None:
        """``:WAVeform:POINts <n>`` - requested number of points (100..10M)."""
        self.write(f":WAVeform:POINts {int(points)}")

    def set_waveform_unsigned(self, unsigned: bool) -> None:
        """``:WAVeform:UNSigned {0|1}``."""
        self.write(f":WAVeform:UNSigned {scpi_bool(unsigned)}")

    def set_waveform_byte_order(self, lsb_first: bool) -> None:
        """``:WAVeform:BYTeorder {LSBFirst|MSBFirst}`` (WORD format only)."""
        self.write(f":WAVeform:BYTeorder {'LSBFirst' if lsb_first else 'MSBFirst'}")

    def get_waveform_preamble(self) -> WaveformPreamble:
        """``:WAVeform:PREamble?`` - scaling information for the selected source."""
        response = self.query(":WAVeform:PREamble?")
        fields = response.split(",")
        if len(fields) != 10:
            msg = f"Unexpected preamble response: {response!r}"
            raise InstrumentDataError(msg)
        return WaveformPreamble(
            format=int(float(fields[0])),
            type=int(float(fields[1])),
            points=int(float(fields[2])),
            count=int(float(fields[3])),
            x_increment=float(fields[4]),
            x_origin=float(fields[5]),
            x_reference=int(float(fields[6])),
            y_increment=float(fields[7]),
            y_origin=float(fields[8]),
            y_reference=int(float(fields[9])),
        )

    def read_waveform_data(self) -> bytes:
        """``:WAVeform:DATA?`` - raw binary block payload for the selected source."""
        return self.query_binary_block(":WAVeform:DATA?")

    # -- system ---------------------------------------------------------------------

    def get_installed_options(self) -> str:
        """``*OPT?`` - installed licenses, ``0`` for each option slot not installed."""
        return self.query("*OPT?")

    def set_system_date(self, year: int, month: int, day: int) -> None:
        """``:SYSTem:DATE <year>,<month>,<day>`` - date of the real-time clock."""
        self.write(f":SYSTem:DATE {int(year)},{int(month)},{int(day)}")

    def set_system_time(self, hours: int, minutes: int, seconds: int) -> None:
        """``:SYSTem:TIME <hours>,<minutes>,<seconds>`` - time of the real-time clock (24 hour)."""
        self.write(f":SYSTem:TIME {int(hours)},{int(minutes)},{int(seconds)}")

    # -- display / screenshot -------------------------------------------------------

    def set_inksaver(self, on: bool) -> None:
        """``:HARDcopy:INKSaver {ON|OFF}`` - OFF gives non-inverted screenshots."""
        self.write(f":HARDcopy:INKSaver {scpi_bool(on)}")

    @staticmethod
    def _annotation(annotation: int) -> str:
        if not 1 <= annotation <= ANNOTATION_COUNT:
            msg = f"Annotation must be 1..{ANNOTATION_COUNT}, got {annotation}"
            raise ValueError(msg)
        return f"ANNotation{annotation}"

    def set_annotation_display(self, annotation: int, on: bool) -> None:
        """``:DISPlay:ANNotation<n> {ON|OFF}`` - show the annotation text box n on screen."""
        self.write(f":DISPlay:{self._annotation(annotation)} {scpi_bool(on)}")

    def set_annotation_text(self, annotation: int, text: str) -> None:
        """``:DISPlay:ANNotation<n>:TEXT <string>`` - annotation text (at most 254 characters)."""
        if '"' in text:
            msg = f"An annotation must not contain double quotes, got {text!r}"
            raise ValueError(msg)
        if len(text) > ANNOTATION_MAX_LENGTH:
            msg = f"An annotation is at most {ANNOTATION_MAX_LENGTH} characters, got {len(text)}"
            raise ValueError(msg)
        self.write(f':DISPlay:{self._annotation(annotation)}:TEXT "{text}"')

    def read_screen_image(self, format_: str = "PNG", palette: str = "COLor") -> bytes:
        """``:DISPlay:DATA? <format>,<palette>`` - screen image as binary block."""
        return self.query_binary_block(f":DISPlay:DATA? {format_}, {palette}")

    # -- measurements ------------------------------------------------------------------

    def measure_vpp(self, source: str) -> float:
        """``:MEASure:VPP? <source>`` - peak-to-peak voltage."""
        return self.query_float(f":MEASure:VPP? {source}")

    def measure_frequency(self, source: str) -> float:
        """``:MEASure:FREQuency? <source>``."""
        return self.query_float(f":MEASure:FREQuency? {source}", sim_value=1000.0)

    def measure_vaverage(self, source: str) -> float:
        """``:MEASure:VAVerage? <source>`` - average voltage of the display."""
        return self.query_float(f":MEASure:VAVerage? {source}")

    def measure_vrms(self, source: str, ac: bool = False) -> float:
        """``:MEASure:VRMS? DISPlay,{AC|DC},<source>`` - RMS voltage over the display.

        ``ac=True`` removes the DC component (AC RMS).
        """
        return self.query_float(f":MEASure:VRMS? DISPlay,{'AC' if ac else 'DC'},{source}")

    def measure_vmax(self, source: str) -> float:
        """``:MEASure:VMAX? <source>`` - maximum voltage."""
        return self.query_float(f":MEASure:VMAX? {source}")

    def measure_vmin(self, source: str) -> float:
        """``:MEASure:VMIN? <source>`` - minimum voltage."""
        return self.query_float(f":MEASure:VMIN? {source}")

    def measure_period(self, source: str) -> float:
        """``:MEASure:PERiod? <source>`` - period in seconds."""
        return self.query_float(f":MEASure:PERiod? {source}", sim_value=1e-3)

    def measure_rise_time(self, source: str) -> float:
        """``:MEASure:RISetime? <source>`` - rise time of the edge closest to the timebase reference."""
        return self.query_float(f":MEASure:RISetime? {source}", sim_value=1e-6)

    def measure_fall_time(self, source: str) -> float:
        """``:MEASure:FALLtime? <source>`` - fall time of the edge closest to the timebase reference."""
        return self.query_float(f":MEASure:FALLtime? {source}", sim_value=1e-6)

    def measure_duty_cycle(self, source: str) -> float:
        """``:MEASure:DUTYcycle? <source>`` - positive duty cycle in percent."""
        return self.query_float(f":MEASure:DUTYcycle? {source}", sim_value=50.0)

    def measure_phase(self, source1: str, source2: str) -> float:
        """``:MEASure:PHASe? <source1>,<source2>`` - phase of source1 relative to source2 in degrees."""
        return self.query_float(f":MEASure:PHASe? {source1},{source2}", sim_value=0.0)

    @staticmethod
    def _interval(interval: str) -> str:
        keyword = _MEASURE_INTERVALS.get(interval.strip().upper())
        if keyword is None:
            msg = f"Invalid measurement interval {interval!r}; allowed: cycle, display"
            raise ValueError(msg)
        return keyword

    def measure_vratio(self, source1: str, source2: str, interval: str = "CYCLe") -> float:
        """``:MEASure:VRATio? {CYCLe|DISPlay},<source1>,<source2>`` - AC RMS ratio source1/source2 in dB."""
        return self.query_float(f":MEASure:VRATio? {self._interval(interval)},{source1},{source2}", sim_value=0.0)

    def clear_measurements(self) -> None:
        """``:MEASure:CLEar`` - remove all measurements and markers from the screen."""
        self.write(":MEASure:CLEar")

    def install_measurement_frequency(self, source: str) -> None:
        """``:MEASure:FREQuency <source>`` - show a frequency measurement on screen."""
        self.write(f":MEASure:FREQuency {source}")

    def install_measurement_phase(self, source1: str, source2: str) -> None:
        """``:MEASure:PHASe <source1>,<source2>`` - show a phase measurement on screen."""
        self.write(f":MEASure:PHASe {source1},{source2}")

    def install_measurement_vratio(self, source1: str, source2: str, interval: str = "CYCLe") -> None:
        """``:MEASure:VRATio {CYCLe|DISPlay},<source1>,<source2>`` - show a ratio measurement (dB) on screen."""
        self.write(f":MEASure:VRATio {self._interval(interval)},{source1},{source2}")

    def set_delay_definition(
        self,
        slope1: str = "rising",
        edge1: int = 0,
        threshold1: str = "middle",
        slope2: str = "rising",
        edge2: int = 0,
        threshold2: str = "middle",
    ) -> None:
        """``:MEASure:DELay:DEFine <slope1>,<edge1>,<threshold1>,<slope2>,<edge2>,<threshold2>``.

        Slopes ``{RISing|FALLing}`` and thresholds ``{LOWer|MIDDle|UPPer}`` apply
        to both delay modes; the edge numbers (1..1000, counted from the left
        screen edge) only to ``MANual``. Edge number 0 selects the edge closest
        to the timebase reference and must then be 0 for both sources.
        """
        slopes = {"RISING": "RISing", "RIS": "RISing", "FALLING": "FALLing", "FALL": "FALLing"}
        thresholds = {
            "LOWER": "LOWer",
            "LOW": "LOWer",
            "MIDDLE": "MIDDle",
            "MIDD": "MIDDle",
            "UPPER": "UPPer",
            "UPP": "UPPer",
        }
        specs = []
        for slope, edge, threshold in ((slope1, edge1, threshold1), (slope2, edge2, threshold2)):
            slope_mnemonic = slopes.get(slope.strip().upper())
            if slope_mnemonic is None:
                msg = f"Invalid delay edge slope {slope!r}; allowed: rising, falling"
                raise ValueError(msg)
            threshold_mnemonic = thresholds.get(threshold.strip().upper())
            if threshold_mnemonic is None:
                msg = f"Invalid delay edge threshold {threshold!r}; allowed: lower, middle, upper"
                raise ValueError(msg)
            if not 0 <= edge <= 1000:
                msg = f"Delay edge number must be 0..1000, got {edge}"
                raise ValueError(msg)
            specs.append(f"{slope_mnemonic},{edge},{threshold_mnemonic}")
        if (edge1 == 0) != (edge2 == 0):
            msg = f"Delay edge numbers must both be 0 (auto) or both 1..1000, got {edge1} and {edge2}"
            raise ValueError(msg)
        self.write(f":MEASure:DELay:DEFine {','.join(specs)}")

    def measure_delay(self, source1: str, source2: str, auto_edges: bool = True) -> float:
        """``:MEASure:DELay? {AUTO|MANual},<source1>,<source2>`` - delay source1 -> source2 in seconds.

        ``AUTO`` uses the source1 edge closest to the timebase reference and the
        nearest source2 edge; ``MANual`` the edge numbers set with
        :meth:`set_delay_definition` (the manual's default for the query when the
        mode is omitted). Slopes and thresholds always come from
        :meth:`set_delay_definition`.
        """
        mode = "AUTO" if auto_edges else "MANual"
        return self.query_float(f":MEASure:DELay? {mode},{source1},{source2}", sim_value=0.0)

    # -- cursors (markers) ---------------------------------------------------------------
    # Position queries need the cursors on (MANual or WAVeform), or the scope reports an error.

    @staticmethod
    def _cursor(cursor: int) -> int:
        if not 1 <= cursor <= CURSOR_COUNT:
            msg = f"Cursor must be 1..{CURSOR_COUNT}, got {cursor}"
            raise ValueError(msg)
        return cursor

    def set_marker_mode(self, mode: str) -> None:
        """``:MARKer:MODE {OFF|MEASurement|MANual|WAVeform|BINary|HEX}``.

        ``WAVeform``: the Y cursors track the waveform at the X cursors.
        """
        self.write(f":MARKer:MODE {_keyword(_MARKER_MODES, mode, 'marker mode')}")

    def get_marker_mode(self) -> str:
        """``:MARKer:MODE?`` - ``OFF``, ``MEAS``, ``MAN``, ``WAV``, ``BIN`` or ``HEX``."""
        return self.query(":MARKer:MODE?").upper()

    def set_marker_source(self, cursor: int, source: str) -> None:
        """``:MARKer:X<n>Y<n>source <source>`` - source of cursor pair n (``CHANnel<n>``, ``FUNCtion<m>``, ...).

        Unless the mode is WAVeform, this sets MANual mode and the source of
        *both* cursor pairs.
        """
        n = self._cursor(cursor)
        self.write(f":MARKer:X{n}Y{n}source {source}")

    def get_marker_source(self, cursor: int) -> str:
        """``:MARKer:X<n>Y<n>source?`` - e.g. ``CHAN1``, ``FUNC``, ``WMEM1``; ``NONE`` when off."""
        n = self._cursor(cursor)
        return self.query(f":MARKer:X{n}Y{n}source?").upper()

    def set_marker_x_position(self, cursor: int, position: float) -> None:
        """``:MARKer:X<n>Position <position>`` - X cursor n, in X units (seconds).

        Sets MANual mode unless the mode is WAVeform.
        """
        self.write(f":MARKer:X{self._cursor(cursor)}Position {scpi_number(position)}")

    def get_marker_x_position(self, cursor: int) -> float:
        """``:MARKer:X<n>Position?`` - X cursor n, in X units (seconds)."""
        return self.query_float(f":MARKer:X{self._cursor(cursor)}Position?", sim_value=0.0)

    def set_marker_y_position(self, cursor: int, position: float) -> None:
        """``:MARKer:Y<n>Position <position>`` - Y cursor n, in the source's unit (Volts).

        Sets MANual mode; not possible in WAVeform mode.
        """
        self.write(f":MARKer:Y{self._cursor(cursor)}Position {scpi_number(position)}")

    def get_marker_y_position(self, cursor: int) -> float:
        """``:MARKer:Y<n>Position?`` - Y cursor n, in the source's unit (Volts)."""
        return self.query_float(f":MARKer:Y{self._cursor(cursor)}Position?", sim_value=0.0)

    def get_marker_x_delta(self) -> float:
        """``:MARKer:XDELta?`` - X2 - X1."""
        return self.query_float(":MARKer:XDELta?", sim_value=0.0)

    def get_marker_y_delta(self) -> float:
        """``:MARKer:YDELta?`` - Y2 - Y1."""
        return self.query_float(":MARKer:YDELta?", sim_value=0.0)

    def set_marker_x_units(self, units: str) -> None:
        """``:MARKer:XUNits {SEConds|HERTz|DEGRees|PERCent}`` - unit of the X positions and XDELta."""
        self.write(f":MARKer:XUNits {_keyword(_MARKER_X_UNITS, units, 'X cursor unit')}")

    def set_marker_y_units(self, units: str) -> None:
        """``:MARKer:YUNits {BASE|PERCent}`` - BASE: the source's unit (Volts for a channel)."""
        self.write(f":MARKer:YUNits {_keyword(_MARKER_Y_UNITS, units, 'Y cursor unit')}")


class KeysightDSOX3000T(InstrumentApplication[KeysightDSOX3000TLowLevel]):
    """Application layer for InfiniiVision 3000T X-series oscilloscopes."""

    CHANNEL_COUNT = 4

    def __init__(self) -> None:
        super().__init__(KeysightDSOX3000TLowLevel())

    def initialize(self, res: str, reset: bool, option_string: str = "") -> None:
        """Open the connection. See :meth:`VisaInstrument.initialize`.

        With option ``set_date_time=true`` (or ``SetDateTime=true``) the scope
        clock is set to this PC's local time afterwards (:meth:`set_date_time`).
        """
        super().initialize(res, reset, option_string)
        options = self._lowlevel.options
        if any(option_as_bool(options, key, default=False) for key in ("set_date_time", "setdatetime")):
            self.set_date_time()

    def set_date_time(self, moment: datetime | None = None) -> None:
        """Set the scope's real-time clock (used for the screenshot header and saved file time stamps).

        Args:
            moment: Date and time to set; ``None`` uses this PC's local time.
                Fractions of a second are dropped.
        """
        if moment is None:
            moment = datetime.now()
        lowlevel = self._lowlevel
        lowlevel.set_system_date(moment.year, moment.month, moment.day)
        lowlevel.set_system_time(moment.hour, moment.minute, moment.second)
        self.check_errors()

    @staticmethod
    def _source_name(channel: int | str) -> str:
        if isinstance(channel, str):
            return channel
        return KeysightDSOX3000TLowLevel._channel(channel)

    # -- acquisition ------------------------------------------------------------

    def run(self) -> None:
        """Start continuous acquisition."""
        self._lowlevel.run()

    def stop(self) -> None:
        """Stop acquiring."""
        self._lowlevel.stop()

    def single(self) -> None:
        """Arm a single acquisition, then stop."""
        self._lowlevel.single()

    def digitize(self, *channels: int | str, timeout_ms: float = TRANSFER_TIMEOUT_MS) -> None:
        """Acquire the given channels (all displayed ones if empty) and stop.

        This is the recommended way to get a consistent acquisition before
        downloading waveform data. ``:DIGitize`` is rejected in Roll mode, so
        the timebase is switched to Normal (``MAIN``) mode first if needed.
        Waits until the acquisition is complete (at most ``timeout_ms``).
        """
        lowlevel = self._lowlevel
        if lowlevel.get_timebase_mode() == "ROLL":
            lowlevel.set_timebase_mode("MAIN")
        with lowlevel.temporary_timeout(timeout_ms):
            lowlevel.digitize(*(self._source_name(channel) for channel in channels))
            # The scope answers the error query only once the acquisition is done.
            self.check_errors()

    def autoscale(self) -> None:
        """Automatic setup for the connected signals (like the front panel key)."""
        self._lowlevel.autoscale()

    def setup_acquisition(self, mode: str = "normal", averages: int | None = None) -> None:
        """Select the acquisition mode, e.g. averaging to measure small, noisy signals.

        Args:
            mode: ``"normal"``, ``"average"``, ``"hresolution"`` or ``"peak"``.
            averages: Number of averages (2..65536), only with ``mode="average"``;
                ``None`` keeps the scope's setting.

        Raises:
            ValueError: If ``mode`` is unknown, ``averages`` is out of range or given
                for a mode other than ``"average"``.
        """
        if averages is not None and mode.strip().upper() != "AVERAGE":
            msg = f"averages only applies to mode 'average', got mode {mode!r}"
            raise ValueError(msg)
        self._lowlevel.set_acquire_type(mode)
        if averages is not None:
            self._lowlevel.set_acquire_count(averages)
        self.check_errors()

    @property
    def installed_options(self) -> list[str]:
        """Names of the installed licenses (``*OPT?``), e.g. ``["MEMUP", "WAVEGEN"]``.

        Digital channels need the ``MSO`` license.
        """
        response = self._lowlevel.get_installed_options()
        return [name for name in (field.strip() for field in response.split(",")) if name not in {"", "0"}]

    @property
    def has_digital_channels(self) -> bool:
        """Whether the ``MSO`` license for the digital channels is installed (``*OPT?``)."""
        return "MSO" in self.installed_options

    # -- setup -------------------------------------------------------------------

    def setup_channel(
        self,
        channel: int,
        scale: float | None = None,
        offset: float | None = None,
        coupling: str | None = None,
        probe_attenuation: float | None = None,
        display: bool | None = None,
        label: str | None = None,
    ) -> None:
        """Basic vertical setup of one analog channel (only given values are set).

        A ``label`` is also switched visible on screen (``:DISPlay:LABel ON``).
        """
        lowlevel = self._lowlevel
        if display is not None:
            lowlevel.set_channel_display(channel, display)
        if label is not None:
            lowlevel.set_channel_label(channel, label)
            lowlevel.set_display_labels(True)
        if probe_attenuation is not None:
            lowlevel.set_channel_probe(channel, probe_attenuation)
        if coupling is not None:
            lowlevel.set_channel_coupling(channel, coupling)
        if scale is not None:
            lowlevel.set_channel_scale(channel, scale)
        if offset is not None:
            lowlevel.set_channel_offset(channel, offset)
        self.check_errors()

    def setup_timebase(self, scale: float | None = None, position: float | None = None) -> None:
        """Basic horizontal setup (seconds/division, trigger position offset)."""
        if scale is not None:
            self._lowlevel.set_timebase_scale(scale)
        if position is not None:
            self._lowlevel.set_timebase_position(position)
        self.check_errors()

    def setup_edge_trigger(
        self,
        source: int | str = 1,
        level: float | None = None,
        slope: str = "positive",
    ) -> None:
        """Set up a simple edge trigger.

        Anything beyond an edge trigger is intentionally out of scope - set it
        up interactively at the scope.
        """
        lowlevel = self._lowlevel
        lowlevel.set_trigger_mode_edge()
        lowlevel.set_edge_trigger_source(self._source_name(source))
        lowlevel.set_edge_trigger_slope(slope)
        if level is not None:
            lowlevel.set_edge_trigger_level(level)
        self.check_errors()

    # -- waveform download ----------------------------------------------------------

    def get_waveform(
        self,
        channel: int | str = 1,
        points: int | None = None,
        points_mode: str = "normal",
        timeout_ms: float = TRANSFER_TIMEOUT_MS,
    ) -> ScopeWaveform:
        """Download one waveform and convert it to physical units.

        The data of the *current* acquisition is read (use :meth:`digitize`
        or stop the scope first for consistent data).

        Args:
            channel: Analog channel number, or a raw source string like
                ``"FUNCtion1"``.
            points: Requested number of points (instrument may return fewer).
                ``None`` keeps the instrument setting.
            points_mode: ``"normal"`` (displayed data), ``"maximum"`` or
                ``"raw"`` (full memory, acquisition must be stopped).
            timeout_ms: VISA timeout for the transfer.

        Returns:
            :class:`ScopeWaveform` with time/voltage numpy arrays.
        """
        mode = _POINTS_MODES.get(points_mode.strip().upper())
        if mode is None:
            msg = f"Invalid points_mode {points_mode!r}; allowed: normal, maximum, raw"
            raise ValueError(msg)
        source = self._source_name(channel)
        lowlevel = self._lowlevel
        lowlevel.set_waveform_source(source)
        lowlevel.set_waveform_format("WORD")
        lowlevel.set_waveform_unsigned(True)
        lowlevel.set_waveform_byte_order(lsb_first=True)
        lowlevel.set_waveform_points_mode(mode)
        if points is not None:
            lowlevel.set_waveform_points(points)
        with lowlevel.temporary_timeout(timeout_ms):
            preamble = lowlevel.get_waveform_preamble()
            payload = lowlevel.read_waveform_data()
        dtype = "<u2" if preamble.format == 1 else "u1"
        raw = np.frombuffer(payload, dtype=dtype)
        voltage = (raw.astype(np.float64) - preamble.y_reference) * preamble.y_increment + preamble.y_origin
        time = (np.arange(raw.size, dtype=np.float64) - preamble.x_reference) * preamble.x_increment + preamble.x_origin
        self.check_errors()
        return ScopeWaveform(source=source, time=time, voltage=voltage, preamble=preamble)

    def save_waveform_csv(
        self,
        path: str | Path,
        channels: int | str | list[int | str] = 1,
        points: int | None = None,
        points_mode: str = "normal",
        acquire: bool = True,
        timeout_ms: float = TRANSFER_TIMEOUT_MS,
    ) -> Path:
        """Save one or more channel waveforms to a CSV file.

        The file has a ``time_s`` column and one voltage column per channel.

        Args:
            path: Target CSV file path.
            channels: One channel or a list of channels to save.
            points: Requested number of points per waveform.
            points_mode: See :meth:`get_waveform`.
            acquire: Run a fresh :meth:`digitize` of the channels first
                (guarantees one consistent acquisition; leaves the scope
                stopped). Set to False to read what is currently on screen.
            timeout_ms: VISA timeout for acquisition and transfer.

        Returns:
            The written path.
        """
        channel_list = channels if isinstance(channels, list) else [channels]
        if not channel_list:
            msg = "At least one channel is required"
            raise ValueError(msg)
        if acquire:
            self.digitize(*channel_list, timeout_ms=timeout_ms)
        waveforms = [
            self.get_waveform(channel, points=points, points_mode=points_mode, timeout_ms=timeout_ms)
            for channel in channel_list
        ]
        lengths = {waveform.voltage.size for waveform in waveforms}
        if len(lengths) != 1:
            msg = f"Channels returned different record lengths: {sorted(lengths)}"
            raise InstrumentDataError(msg)

        file_path = Path(path)
        with file_path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["time_s", *(f"{waveform.source.lower()}_V" for waveform in waveforms)])
            columns = [waveforms[0].time, *(waveform.voltage for waveform in waveforms)]
            writer.writerows(zip(*columns, strict=True))
        return file_path

    # -- display annotations --------------------------------------------------------------

    def show_annotation(self, text: str, annotation: int = 1) -> None:
        """Show a text note on the scope screen, e.g. to document the setup.

        The note stays on screen (and in screenshots) until :meth:`hide_annotation`.

        Args:
            text: Note text (at most 254 characters, no double quotes).
            annotation: Annotation text box (1..10); its previous text is overwritten.
        """
        lowlevel = self._lowlevel
        lowlevel.set_annotation_text(annotation, text)
        lowlevel.set_annotation_display(annotation, True)
        self.check_errors()

    def hide_annotation(self, annotation: int = 1) -> None:
        """Remove annotation text box ``annotation`` (1..10) from the screen; its text is kept."""
        self._lowlevel.set_annotation_display(annotation, False)
        self.check_errors()

    # -- screenshot ---------------------------------------------------------------------

    def screenshot(self, path: str | Path, palette: str = "color", inksaver: bool = False) -> Path:
        """Save a screenshot of the scope display to a file on this PC.

        Args:
            path: Target file; the suffix selects the format (``.png`` or ``.bmp``).
            palette: ``"color"`` or ``"grayscale"``.
            inksaver: Inverted (white background) image when True.

        Returns:
            The written path.
        """
        file_path = Path(path)
        image_format = _IMAGE_FORMATS.get(file_path.suffix.lower())
        if image_format is None:
            msg = f"Unsupported screenshot format {file_path.suffix!r}; use .png or .bmp"
            raise ValueError(msg)
        palettes = {"COLOR": "COLor", "GRAYSCALE": "GRAYscale"}
        palette_keyword = palettes.get(palette.strip().upper())
        if palette_keyword is None:
            msg = f"Invalid palette {palette!r}; allowed: color, grayscale"
            raise ValueError(msg)
        lowlevel = self._lowlevel
        lowlevel.set_inksaver(inksaver)
        with lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            data = lowlevel.read_screen_image(image_format, palette_keyword)
        file_path.write_bytes(data)
        self.check_errors()
        return file_path

    # -- measurements ----------------------------------------------------------------------
    # A measurement query waits for a complete acquisition, which takes longer
    # than the default VISA timeout on slow timebases (10 divisions of 500 ms).

    def measure_vpp(self, channel: int | str = 1) -> float:
        """Peak-to-peak voltage of the displayed signal."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_vpp(self._source_name(channel))

    def measure_frequency(self, channel: int | str = 1) -> float:
        """Frequency of the displayed signal."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_frequency(self._source_name(channel))

    def measure_vaverage(self, channel: int | str = 1) -> float:
        """Average voltage of the displayed signal."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_vaverage(self._source_name(channel))

    def measure_vrms(self, channel: int | str = 1, ac: bool = False) -> float:
        """RMS voltage of the displayed signal (``ac=True``: DC component removed)."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_vrms(self._source_name(channel), ac)

    def measure_vmax(self, channel: int | str = 1) -> float:
        """Maximum voltage of the displayed signal."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_vmax(self._source_name(channel))

    def measure_vmin(self, channel: int | str = 1) -> float:
        """Minimum voltage of the displayed signal."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_vmin(self._source_name(channel))

    def measure_period(self, channel: int | str = 1) -> float:
        """Period of the displayed signal in seconds."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_period(self._source_name(channel))

    def measure_rise_time(self, channel: int | str = 1) -> float:
        """Rise time of the rising edge closest to the timebase reference, in seconds."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_rise_time(self._source_name(channel))

    def measure_fall_time(self, channel: int | str = 1) -> float:
        """Fall time of the falling edge closest to the timebase reference, in seconds."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_fall_time(self._source_name(channel))

    def measure_duty_cycle(self, channel: int | str = 1) -> float:
        """Positive duty cycle of the displayed signal in percent."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_duty_cycle(self._source_name(channel))

    def measure_phase(self, channel1: int | str = 1, channel2: int | str = 2) -> float:
        """Phase of ``channel1`` relative to ``channel2`` in degrees."""
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_phase(self._source_name(channel1), self._source_name(channel2))

    def measure_vratio(self, channel1: int | str = 1, channel2: int | str = 2, interval: str = "cycle") -> float:
        """Ratio of the AC RMS values ``channel1`` / ``channel2`` in dB, e.g. the gain of a DUT.

        Args:
            channel1: Numerator, e.g. the DUT output.
            channel2: Denominator, e.g. the DUT input.
            interval: ``"cycle"`` (whole signal periods, default) or ``"display"`` (full screen).
        """
        with self._lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return self._lowlevel.measure_vratio(self._source_name(channel1), self._source_name(channel2), interval)

    # -- on-screen measurements (e.g. for screenshots) -------------------------------------

    def show_frequency(self, channel: int | str = 1) -> None:
        """Show the frequency of ``channel`` in the scope's measurement panel."""
        self._lowlevel.install_measurement_frequency(self._source_name(channel))
        self.check_errors()

    def show_phase(self, channel1: int | str = 1, channel2: int | str = 2) -> None:
        """Show the phase of ``channel1`` relative to ``channel2`` in the measurement panel."""
        self._lowlevel.install_measurement_phase(self._source_name(channel1), self._source_name(channel2))
        self.check_errors()

    def show_vratio(self, channel1: int | str = 1, channel2: int | str = 2, interval: str = "cycle") -> None:
        """Show the AC RMS ratio ``channel1`` / ``channel2`` (dB) in the measurement panel."""
        self._lowlevel.install_measurement_vratio(self._source_name(channel1), self._source_name(channel2), interval)
        self.check_errors()

    def clear_measurements(self) -> None:
        """Remove all measurements from the screen."""
        self._lowlevel.clear_measurements()
        self.check_errors()

    def measure_delay(
        self,
        channel1: int | str = 1,
        channel2: int | str = 2,
        edge1: int = 0,
        edge2: int = 0,
        slope1: str = "rising",
        slope2: str = "rising",
        threshold1: str = "middle",
        threshold2: str = "middle",
    ) -> float:
        """Delay from a ``channel1`` edge to a ``channel2`` edge, in seconds.

        Args:
            channel1: Reference channel.
            channel2: Delayed channel.
            edge1: Edge number of ``channel1``, counted from the left screen
                edge (1..1000). 0 (default) uses the edge closest to the
                timebase reference and the nearest ``channel2`` edge.
            edge2: Edge number of ``channel2``; must be 0 exactly when ``edge1`` is.
            slope1: ``"rising"`` or ``"falling"`` edge on ``channel1``.
            slope2: ``"rising"`` or ``"falling"`` edge on ``channel2``.
            threshold1: ``"lower"``, ``"middle"`` or ``"upper"`` threshold on ``channel1``.
            threshold2: ``"lower"``, ``"middle"`` or ``"upper"`` threshold on ``channel2``.
        """
        lowlevel = self._lowlevel
        lowlevel.set_delay_definition(slope1, edge1, threshold1, slope2, edge2, threshold2)
        with lowlevel.temporary_timeout(TRANSFER_TIMEOUT_MS):
            return lowlevel.measure_delay(
                self._source_name(channel1), self._source_name(channel2), auto_edges=edge1 == 0
            )

    # -- cursors ------------------------------------------------------------------------------

    def setup_cursors(self, mode: str = "manual", source: int | str = 1, source2: int | str | None = None) -> None:
        """Switch the scope's cursors on or off and choose what they measure.

        The X cursors are set in seconds and the Y cursors in the source's unit
        (Volts for a channel), whatever was selected at the front panel.

        Args:
            mode: ``"manual"`` (X and Y cursors placed freely), ``"track"`` (the
                Y cursors follow the waveform at the X cursors) or ``"off"``.
            source: Channel (or raw source like ``"FUNCtion1"``) of cursor 1,
                and of cursor 2 unless ``source2`` is given. Must be on screen.
            source2: Separate source of cursor 2, e.g. for a delay between two
                channels; only in ``"track"`` mode.

        Raises:
            ValueError: If ``mode`` is unknown, or ``source2`` differs from
                ``source`` in ``"manual"`` mode (the scope uses one source there).
        """
        keyword = _keyword(_CURSOR_MODES, mode, "cursor mode")
        source1_name = self._source_name(source)
        source2_name = source1_name if source2 is None else self._source_name(source2)
        if keyword == "MANual" and source2_name != source1_name:
            msg = f"Separate cursor sources need mode 'track', got mode {mode!r}"
            raise ValueError(msg)
        lowlevel = self._lowlevel
        lowlevel.set_marker_mode(keyword)
        if keyword != "OFF":
            lowlevel.set_marker_x_units("SEConds")
            lowlevel.set_marker_y_units("BASE")
            lowlevel.set_marker_source(1, source1_name)
            lowlevel.set_marker_source(2, source2_name)
        self.check_errors()

    def place_cursor(self, cursor: int, x: float | None = None, y: float | None = None) -> None:
        """Move cursor 1 or 2 on the scope screen.

        Placing a cursor switches the cursors on in ``"manual"`` mode unless they
        are in ``"track"`` mode (see :meth:`setup_cursors`).

        Args:
            cursor: 1 (X1/Y1) or 2 (X2/Y2).
            x: Time in seconds (relative to the trigger); ``None`` keeps it.
            y: Value in the source's unit (Volts); ``None`` keeps it. Not
                possible in ``"track"`` mode, where the scope sets Y.

        Raises:
            ValueError: If ``cursor`` is not 1 or 2, or neither ``x`` nor ``y`` is given.
            InstrumentCommandError: If the scope rejects the position (e.g. ``y``
                in ``"track"`` mode).
        """
        if x is None and y is None:
            msg = "Give x, y or both"
            raise ValueError(msg)
        lowlevel = self._lowlevel
        if x is not None:
            lowlevel.set_marker_x_position(cursor, x)
        if y is not None:
            lowlevel.set_marker_y_position(cursor, y)
        self.check_errors()

    def read_cursors(self) -> ScopeCursors:
        """Read the cursors as the scope shows them, also after changes at the front panel.

        Returns:
            :class:`ScopeCursors` with mode, sources, positions and the deltas.
        """
        lowlevel = self._lowlevel
        answer = lowlevel.get_marker_mode()
        mode = _CURSOR_MODE_NAMES.get(answer, answer.lower())
        source1 = lowlevel.get_marker_source(1)
        source2 = lowlevel.get_marker_source(2)
        if mode not in {"manual", "track", "measurement"}:
            return ScopeCursors(mode, source1, source2, None, None, None, None)
        return ScopeCursors(
            mode=mode,
            source1=source1,
            source2=source2,
            x1=lowlevel.get_marker_x_position(1),
            x2=lowlevel.get_marker_x_position(2),
            y1=lowlevel.get_marker_y_position(1),
            y2=lowlevel.get_marker_y_position(2),
        )
