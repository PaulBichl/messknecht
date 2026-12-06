"""Shared pytest fixtures and integration test command line options.

Integration tests need a VISA resource string per instrument, e.g.::

    hatch run lab --psu "USB0::0x103E::0x0402::123456::INSTR" [--camera]

Without the matching option an integration test is skipped. Integration
tests always talk to real instruments - anything checkable without hardware
belongs in a unit test (those use the simulation fixtures below).

A lab run records what was tested on hardware in ``lab-results/`` (see
``tests/lab_results.py``).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import pytest

from messknecht import Keysight33500B, Keysight34450A, KeysightDSOX3000T, TTiPL303QMD
from tests.lab_results import LabSession, MethodTracer, git_state, lab_instrument
from tests.lab_webcam import Webcam

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Sequence
    from pathlib import Path

    from messknecht import InstrumentApplication

_LAB_SESSION = pytest.StashKey[LabSession]()
_METHOD_TRACER = pytest.StashKey[MethodTracer]()
_WEBCAM = pytest.StashKey[Webcam]()
_INSTRUMENT_OPTIONS = ("--psu", "--scope", "--wfg", "--dmm")


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("messknecht", "messknecht integration instruments")
    group.addoption("--psu", default=None, help="VISA resource of the TTi PL303QMD power supply")
    group.addoption("--scope", default=None, help="VISA resource of the Keysight DSO-X 3014T oscilloscope")
    group.addoption("--wfg", default=None, help="VISA resource of the Keysight 33500B waveform generator")
    group.addoption("--dmm", default=None, help="VISA resource of the Keysight 34450A multimeter")
    group.addoption(
        "--camera",
        nargs="?",
        type=int,
        const=0,
        default=None,
        metavar="INDEX",
        help="photograph the instrument under test at every camera_check() for a later review "
        "(webcam INDEX, default 0 = built-in camera)",
    )


def integration_resource(request: pytest.FixtureRequest, option: str) -> str:
    """Return the VISA resource for an integration fixture, or skip the test."""
    resource = request.config.getoption(option)
    if not resource:
        pytest.skip(f"pass {option} <visa-resource> to run this test")
    return str(resource)


# ---------------------------------------------------------------------------
# Lab results record (see tests/lab_results.py)
# ---------------------------------------------------------------------------


def pytest_configure(config: pytest.Config) -> None:
    config.stash[_LAB_SESSION] = LabSession()
    if any(config.getoption(option) for option in _INSTRUMENT_OPTIONS):
        config.stash[_METHOD_TRACER] = MethodTracer()
        camera = config.getoption("--camera")
        if camera is not None:
            config.stash[_WEBCAM] = Webcam(camera)


def pytest_unconfigure(config: pytest.Config) -> None:
    webcam = config.stash.get(_WEBCAM, None)
    if webcam is not None:
        webcam.close()


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    session = config.stash[_LAB_SESSION]
    for item in items:
        instrument = lab_instrument(item.path)
        if instrument is not None and item.get_closest_marker("integration") is not None:
            session.add_test(item.nodeid, instrument)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Generator[None, object, object]:
    """Attribute the driver code run by a lab test (incl. its fixtures) to that test."""
    tracer = item.config.stash.get(_METHOD_TRACER, None)
    if tracer is None or item.nodeid not in item.config.stash[_LAB_SESSION].tests:
        return (yield)
    tracer.switch(item.nodeid)
    try:
        return (yield)
    finally:
        tracer.switch("")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report: pytest.TestReport = yield
    item.config.stash[_LAB_SESSION].record_report(report.nodeid, report.when, report.outcome)
    return report


def pytest_sessionfinish(session: pytest.Session) -> None:
    lab_session = session.config.stash[_LAB_SESSION]
    tracer = session.config.stash.get(_METHOD_TRACER, None)
    if tracer is not None:
        lab_session.record_methods(tracer)
    if lab_session.instruments_run:
        lab_session.write(*git_state())


def record_lab_identity(request: pytest.FixtureRequest, instrument: InstrumentApplication[Any]) -> None:
    """Remember the instrument's ``*IDN?`` and driver module for the lab results (once per session)."""
    name = lab_instrument(request.node.path)
    session = request.config.stash[_LAB_SESSION]
    if name is not None and name not in session.identities:
        session.identities[name] = instrument.idn
        session.modules[name] = type(instrument).__module__


@pytest.fixture
def camera_check(request: pytest.FixtureRequest) -> Callable[..., None]:
    """Webcam check: photograph the instrument under test for a later review by Claude Code.

    ``camera_check(question, files=(), settle_s=1.0)``: ``question`` says what the
    photo must show, with the expected values, so it can be judged from the
    photo alone (``"Scope: 1 kHz / 1 Vpp sine on CH1?"``); ``files`` (e.g. a
    screenshot) are reviewed along with it; ``settle_s`` lets the display
    update first. Without ``--camera`` only the question is recorded. The test
    goes on right away - the verdict comes with the review
    (``hatch run lab-review``).
    """

    def check(question: str, files: Sequence[Path] = (), settle_s: float = 1.0) -> None:
        camera = request.config.stash.get(_WEBCAM, None)
        if camera is not None:
            time.sleep(settle_s)
        request.config.stash[_LAB_SESSION].take_check(request.node.nodeid, question, files, camera)

    return check


# ---------------------------------------------------------------------------
# Simulation fixtures (used by the unit tests)
# ---------------------------------------------------------------------------


@pytest.fixture
def sim_psu() -> Iterator[TTiPL303QMD]:
    psu = TTiPL303QMD()
    psu.initialize("SIM::psu", True, "simulate=true")
    yield psu
    psu.close()


@pytest.fixture
def sim_scope() -> Iterator[KeysightDSOX3000T]:
    scope = KeysightDSOX3000T()
    scope.initialize("SIM::scope", True, "simulate=true")
    yield scope
    scope.close()


@pytest.fixture
def sim_wfg() -> Iterator[Keysight33500B]:
    wfg = Keysight33500B()
    wfg.initialize("SIM::wfg", True, "simulate=true")
    yield wfg
    wfg.close()


@pytest.fixture
def sim_dmm() -> Iterator[Keysight34450A]:
    dmm = Keysight34450A()
    dmm.initialize("SIM::dmm", True, "simulate=true")
    yield dmm
    dmm.close()
