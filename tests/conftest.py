"""Shared pytest fixtures and integration test command line options.

Integration tests need a VISA resource string per instrument, e.g.::

    hatch run lab --psu "USB0::0x103E::0x0402::123456::INSTR" [--confirm]

Without the matching option an integration test is skipped. Integration
tests always talk to real instruments - anything checkable without hardware
belongs in a unit test (those use the simulation fixtures below).

A lab run records what was tested on hardware in ``lab-results/`` (see
``tests/lab_results.py``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from messknecht import Keysight33500B, Keysight34450A, KeysightDSOX3000T, TTiPL303QMD
from tests.lab_results import LabSession, MethodTracer, git_state, lab_instrument

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator

    from messknecht import InstrumentApplication

_LAB_SESSION = pytest.StashKey[LabSession]()
_METHOD_TRACER = pytest.StashKey[MethodTracer]()
_INSTRUMENT_OPTIONS = ("--psu", "--scope", "--wfg", "--dmm")


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("messknecht", "messknecht integration instruments")
    group.addoption("--psu", default=None, help="VISA resource of the TTi PL303QMD power supply")
    group.addoption("--scope", default=None, help="VISA resource of the Keysight DSO-X 3014T oscilloscope")
    group.addoption("--wfg", default=None, help="VISA resource of the Keysight 33500B waveform generator")
    group.addoption("--dmm", default=None, help="VISA resource of the Keysight 34450A multimeter")
    group.addoption(
        "--confirm",
        action="store_true",
        help="ask the person at the bench to confirm what lab tests show (y/n); recorded in lab-results/",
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
def confirm(request: pytest.FixtureRequest) -> Callable[[str], None]:
    """Ask the person at the bench a y/n question (only with ``--confirm``).

    A "no" fails the test. Without ``--confirm`` nothing is asked and the
    test is recorded as "not asked".
    """

    def ask(question: str) -> None:
        if not request.config.getoption("--confirm"):
            return
        capture: Any = request.config.pluginmanager.getplugin("capturemanager")
        if capture is not None:
            capture.suspend_global_capture(in_=True)
        try:
            answer = input(f"\n>>> {question} [y/n] ").strip().lower()
        finally:
            if capture is not None:
                capture.resume_global_capture()
        confirmed = answer in {"y", "yes", "j", "ja"}
        request.config.stash[_LAB_SESSION].record_confirmation(request.node.nodeid, confirmed)
        if not confirmed:
            pytest.fail(f"Not confirmed at the bench: {question}")

    return ask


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
