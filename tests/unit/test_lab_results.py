from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from tests.lab_results import LabSession, MethodTracer, driver_methods, lab_instrument

if TYPE_CHECKING:
    from messknecht import KeysightDSOX3000T

SCOPE_MODULE = "messknecht.instruments.keysight_dsox3000t"
SCOPE_TEST = "tests/integration/test_scope_lab.py::test_screenshot"
SCOPE_LABEL = "tests/integration/test_scope_lab.py::test_channel_label"
DMM_TEST = "tests/integration/test_dmm_lab.py::test_identification"


def _run(session: LabSession, nodeid: str, *phases: tuple[str, str]) -> None:
    for when, outcome in phases:
        session.record_report(nodeid, when, outcome)


def _session() -> LabSession:
    session = LabSession()
    session.add_test(SCOPE_TEST, "scope")
    session.add_test(SCOPE_LABEL, "scope")
    session.add_test(DMM_TEST, "dmm")
    session.identities["scope"] = "KEYSIGHT,DSO-X 3014T,MY1,07.60"
    session.modules["scope"] = SCOPE_MODULE
    return session


def test_lab_instrument_from_file_name() -> None:
    assert lab_instrument(Path("tests/integration/test_scope_lab.py")) == "scope"
    assert lab_instrument(Path("tests/unit/test_scpi.py")) is None


def test_outcomes() -> None:
    session = _session()
    _run(session, SCOPE_TEST, ("setup", "passed"), ("call", "passed"), ("teardown", "passed"))
    _run(session, SCOPE_LABEL, ("setup", "passed"), ("call", "passed"), ("teardown", "failed"))
    _run(session, DMM_TEST, ("setup", "skipped"))
    assert session.tests[SCOPE_TEST].outcome == "passed"
    assert session.tests[SCOPE_LABEL].outcome == "failed"
    assert session.tests[DMM_TEST].outcome == "skipped"
    assert session.instruments_run == ["scope"]


def test_write_nothing_without_lab_run(tmp_path: Path) -> None:
    session = _session()
    _run(session, DMM_TEST, ("setup", "skipped"))
    session.write("a" * 40, False, tmp_path / "lab-results")
    assert not (tmp_path / "lab-results").exists()


def test_write_merges_results_and_summary(tmp_path: Path) -> None:
    results_dir = tmp_path / "lab-results"

    first = _session()
    _run(first, SCOPE_TEST, ("setup", "passed"), ("call", "passed"))
    first.record_confirmation(SCOPE_TEST, True)
    first.tests[SCOPE_TEST].methods = ["KeysightDSOX3000T.screenshot", "KeysightDSOX3000TLowLevel.read_screen_image"]
    first.write("a" * 40, False, results_dir)
    record = json.loads((results_dir / "scope.json").read_text(encoding="utf-8"))
    assert record["module"] == SCOPE_MODULE
    entries = record["tests"]
    assert entries["test_screenshot"]["outcome"] == "passed"
    assert entries["test_screenshot"]["confirmed"] is True
    assert entries["test_screenshot"]["commit"] == "a" * 12
    assert entries["test_screenshot"]["idn"].startswith("KEYSIGHT")
    assert entries["test_screenshot"]["methods"] == [
        "KeysightDSOX3000T.screenshot",
        "KeysightDSOX3000TLowLevel.read_screen_image",
    ]
    assert entries["test_channel_label"] == {"outcome": "not run"}
    assert not (results_dir / "dmm.json").exists()  # the DMM did not run

    # A later run of only the label test keeps the earlier screenshot result.
    second = _session()
    _run(second, SCOPE_LABEL, ("setup", "passed"), ("call", "failed"))
    second.tests[SCOPE_LABEL].methods = ["KeysightDSOX3000T.setup_channel"]
    second.write("b" * 40, True, results_dir)
    entries = json.loads((results_dir / "scope.json").read_text(encoding="utf-8"))["tests"]
    assert entries["test_screenshot"]["commit"] == "a" * 12
    assert entries["test_channel_label"]["outcome"] == "failed"
    assert entries["test_channel_label"]["confirmed"] is None
    assert entries["test_channel_label"]["commit"] == "b" * 12 + "-dirty"

    summary = (results_dir / "README.md").read_text(encoding="utf-8")
    date = entries["test_screenshot"]["date"][:10]
    assert "## scope" in summary
    assert "`KEYSIGHT,DSO-X 3014T,MY1,07.60`" in summary
    assert "| `test_screenshot` | ✅ passed | yes |" in summary
    assert "| `test_channel_label` | ❌ failed | not asked |" in summary
    total = len(driver_methods(SCOPE_MODULE))
    assert f"### Driver methods run on hardware: 2 of {total}" in summary
    assert f"| `KeysightDSOX3000T.screenshot` | ✅ `test_screenshot` | {date} |" in summary
    # Only passing tests count: the failed label test does not mark setup_channel as tested.
    assert "| `KeysightDSOX3000T.setup_channel` | — never | |" in summary


def test_confirmation_combines_answers() -> None:
    session = _session()
    session.record_confirmation(SCOPE_TEST, True)
    session.record_confirmation(SCOPE_TEST, False)
    session.record_confirmation(SCOPE_TEST, True)
    assert session.tests[SCOPE_TEST].confirmed is False


def test_driver_methods_lists_public_methods() -> None:
    methods = driver_methods(SCOPE_MODULE)
    assert "KeysightDSOX3000T.screenshot" in methods
    assert "KeysightDSOX3000TLowLevel.read_screen_image" in methods
    assert not any(name.startswith("_") or "._" in name for name in methods)  # no private classes/methods


def test_driver_methods_lists_property_setters() -> None:
    methods = driver_methods("messknecht.instruments.tti_pl303qmd")
    assert any(name.endswith(" (set)") for name in methods)


def test_method_tracer_attributes_methods_to_tests(sim_scope: KeysightDSOX3000T) -> None:
    tracer = MethodTracer()
    tracer.switch("lab_test")
    sim_scope.run()
    tracer.switch("")
    sim_scope.stop()  # outside any lab test
    ran = tracer.stop({"lab_test": SCOPE_MODULE})
    assert "KeysightDSOX3000T.run" in ran["lab_test"]
    assert "KeysightDSOX3000TLowLevel.run" in ran["lab_test"]
    assert "KeysightDSOX3000T.stop" not in ran["lab_test"]
