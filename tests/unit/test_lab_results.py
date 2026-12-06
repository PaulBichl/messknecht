from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.lab_results import LabSession, MethodTracer, checks, driver_methods, lab_instrument, record_verdict
from tests.lab_review import main as lab_review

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
    first.tests[SCOPE_TEST].methods = ["KeysightDSOX3000T.screenshot", "KeysightDSOX3000TLowLevel.read_screen_image"]
    first.write("a" * 40, False, results_dir)
    record = json.loads((results_dir / "scope.json").read_text(encoding="utf-8"))
    assert record["module"] == SCOPE_MODULE
    entries = record["tests"]
    assert entries["test_screenshot"]["outcome"] == "passed"
    assert entries["test_screenshot"]["checks"] == []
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
    assert entries["test_channel_label"]["commit"] == "b" * 12 + "-dirty"

    summary = (results_dir / "README.md").read_text(encoding="utf-8")
    date = entries["test_screenshot"]["date"][:10]
    assert "## scope" in summary
    assert "`KEYSIGHT,DSO-X 3014T,MY1,07.60`" in summary
    assert "| `test_screenshot` | ✅ passed |  |" in summary
    assert "| `test_channel_label` | ❌ failed |  |" in summary
    total = len(driver_methods(SCOPE_MODULE))
    assert f"### Driver methods run on hardware: 2 of {total}" in summary
    assert f"| `KeysightDSOX3000T.screenshot` | ✅ `test_screenshot` | {date} |" in summary
    # Only passing tests count: the failed label test does not mark setup_channel as tested.
    assert "| `KeysightDSOX3000T.setup_channel` | — never | |" in summary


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


class FakeCamera:
    def photo(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"jpeg")
        return path


def _checked_run(tmp_path: Path) -> Path:
    """A lab run in which test_screenshot took two webcam checks; returns the results folder."""
    results_dir, photos_dir = tmp_path / "lab-results", tmp_path / ".lab-photos"
    session = _session()
    _run(session, SCOPE_TEST, ("setup", "passed"), ("call", "passed"))
    session.tests[SCOPE_TEST].methods = ["KeysightDSOX3000T.screenshot"]
    session.take_check(SCOPE_TEST, "Scope: 1 kHz sine on CH1?", FakeCamera(), photos_dir)
    session.take_check(SCOPE_TEST, "Scope: ~1 Vpp?", FakeCamera(), photos_dir)
    session.write("a" * 40, False, results_dir)
    return results_dir


def test_take_check_photo_stays_out_of_the_results(tmp_path: Path) -> None:
    results_dir = _checked_run(tmp_path)
    entry = json.loads((results_dir / "scope.json").read_text(encoding="utf-8"))["tests"]["test_screenshot"]
    assert entry["checks"] == [
        {"question": "Scope: 1 kHz sine on CH1?", "photo": "scope/test_screenshot-1.jpg", "verdict": None},
        {"question": "Scope: ~1 Vpp?", "photo": "scope/test_screenshot-2.jpg", "verdict": None},
    ]
    assert (tmp_path / ".lab-photos/scope/test_screenshot-1.jpg").exists()
    assert not list(results_dir.rglob("*.jpg"))
    summary = (results_dir / "README.md").read_text(encoding="utf-8")
    assert "**2 webcam check(s) pending**" in summary
    assert "| `test_screenshot` | ✅ passed | 📷 pending |" in summary


def test_take_check_without_camera() -> None:
    session = _session()
    session.take_check(SCOPE_TEST, "Scope: 1 kHz sine on CH1?", None)
    assert session.tests[SCOPE_TEST].checks == [{"question": "Scope: 1 kHz sine on CH1?", "photo": None, "verdict": None}]


def test_take_check_only_in_lab_tests() -> None:
    with pytest.raises(ValueError, match="only for lab tests"):
        _session().take_check("tests/unit/test_x.py::test_y", "?", None)


def test_record_verdicts(tmp_path: Path) -> None:
    results_dir = _checked_run(tmp_path)
    record_verdict("scope", "test_screenshot", 1, True, results_dir)
    summary = (results_dir / "README.md").read_text(encoding="utf-8")
    assert "**1 webcam check(s) pending**" in summary
    assert "| `KeysightDSOX3000T.screenshot` | ✅ `test_screenshot` |" in summary

    record_verdict("scope", "test_screenshot", 2, False, results_dir)
    summary = (results_dir / "README.md").read_text(encoding="utf-8")
    assert "pending" not in summary
    assert "| `test_screenshot` | ✅ passed | ❌ no |" in summary
    # A rejected webcam check takes the test out of the driver-method table.
    assert "| `KeysightDSOX3000T.screenshot` | — never | |" in summary
    assert [(check.number, check.verdict) for check in checks(results_dir)] == [(1, "yes"), (2, "no")]
    with pytest.raises(ValueError, match="has no check 3"):
        record_verdict("scope", "test_screenshot", 3, True, results_dir)


def test_lab_review_lists_and_records(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    option = ["--results-dir", str(_checked_run(tmp_path))]
    assert lab_review(option) == 0
    listing = capsys.readouterr().out
    assert "scope test_screenshot 1  [pending]" in listing
    assert "question: Scope: 1 kHz sine on CH1?" in listing

    assert lab_review([*option, "record", "scope", "test_screenshot", "1", "yes"]) == 0
    assert lab_review([*option, "record", "scope", "test_screenshot", "2", "no"]) == 0
    capsys.readouterr()
    assert lab_review(option) == 0
    assert capsys.readouterr().out.strip() == "No pending webcam checks."
