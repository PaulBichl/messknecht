"""Bench record of the lab (integration) tests: what was tested on real hardware, and when.

After a lab run, ``lab-results/<instrument>.json`` is updated and
``lab-results/README.md`` is regenerated. Commit both - the git history is the
lab log. Per instrument the record holds:

- **Lab tests**: the latest outcome of every lab test (date, commit, package
  version, the instrument's ``*IDN?``). A newer run replaces only the entries
  of the tests it ran, so ``-k`` partial runs are fine. Collected tests
  without a result yet are listed as ``not run``.
- **Webcam checks**: where only a look at the bench can tell (a waveform on
  the scope, a display reading), a lab test calls ``camera_check("...")``.
  With ``--camera`` the run photographs the instrument under test and saves
  the photo (plus attached files, e.g. a screenshot) to
  ``lab-results/evidence/``, marked *pending*. Claude Code reviews the pending
  checks afterwards and records yes/no with a reason (``hatch run lab-review``,
  skill ``.claude/skills/lab-review``). The run itself never waits for anyone.
- **Driver methods**: while lab tests run, the driver modules are traced
  (coverage.py, one context per test). Each test entry lists the public driver
  methods it executed on the instrument, so the summary can show, per method,
  which passing lab tests ran it on hardware - and which methods never ran.

The instrument of a lab test is taken from its file name
(``test_<instrument>_lab.py``). Only instruments that actually ran are touched;
tests skipped because no resource was passed are ignored.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import coverage

import messknecht
import messknecht.instruments

if TYPE_CHECKING:
    from collections.abc import Iterable

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "lab-results"
EVIDENCE = "evidence"  #: photos and attached files, below RESULTS_DIR

#: A record, test entry or check as stored in the JSON files.
JsonDict = dict[str, Any]

_LAB_FILE = re.compile(r"test_(?P<instrument>\w+)_lab")
_OUTCOME_LABELS = {"passed": "✅ passed", "failed": "❌ failed"}
_MAX_TESTS_LISTED = 3  #: per method in the summary (fixture code runs in every test)


class Camera(Protocol):
    """Takes the photo of a webcam check (``tests.lab_webcam.Webcam``)."""

    def photo(self, path: Path) -> Path: ...


def _file_stem(test: str) -> str:
    return re.sub(r"[^\w.]", "_", test)


def lab_instrument(path: Path) -> str | None:
    """The instrument of a lab test file (``test_scope_lab.py`` -> ``scope``), else ``None``."""
    match = _LAB_FILE.fullmatch(path.stem)
    return match.group("instrument") if match else None


def git_state(root: Path = ROOT) -> tuple[str, bool]:
    """Return ``(commit sha, dirty)``; dirty ignores the lab results themselves."""
    try:
        sha = _git(root, "rev-parse", "HEAD")
        changes = _git(root, "status", "--porcelain", "--", ".", ":(exclude)lab-results")
    except (OSError, subprocess.CalledProcessError):
        return "unknown", True
    return sha, bool(changes)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()


# ---------------------------------------------------------------------------
# Driver methods
# ---------------------------------------------------------------------------


def _module_path(module: str) -> Path:
    spec = importlib.util.find_spec(module)
    if spec is None or spec.origin is None:
        msg = f"Driver module {module!r} not found"
        raise ValueError(msg)
    return Path(spec.origin).resolve()


def _method_name(class_name: str, function: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    is_setter = any(
        isinstance(decorator, ast.Attribute) and decorator.attr == "setter" for decorator in function.decorator_list
    )
    return f"{class_name}.{function.name}" + (" (set)" if is_setter else "")


def driver_methods(module: str) -> dict[str, int]:
    """Public methods of the module's public classes, in source order.

    Returns:
        ``"Class.method"`` -> line of the method's first statement (after the
        docstring); that line runs exactly when the method is called. Property
        setters are listed as ``"Class.name (set)"``.
    """
    tree = ast.parse(_module_path(module).read_text(encoding="utf-8"))
    methods: dict[str, int] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
            continue
        for function in node.body:
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef) or function.name.startswith("_"):
                continue
            body = function.body
            if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                body = body[1:]  # docstring
            if body:
                methods[_method_name(node.name, function)] = body[0].lineno
    return methods


class MethodTracer:
    """Traces the driver modules while lab tests run, one coverage context per test.

    Nests with pytest-cov: coverage.py pauses an active measurement while this
    one runs.
    """

    def __init__(self) -> None:
        drivers = Path(messknecht.instruments.__file__).resolve().parent
        self._coverage = coverage.Coverage(data_file=None, config_file=False, include=[str(drivers / "*.py")])
        self._coverage.start()
        self._coverage.switch_context("")

    def switch(self, test: str) -> None:
        """Attribute the lines run from now on to ``test`` (``""``: to no lab test)."""
        self._coverage.switch_context(test)

    def stop(self, tests: dict[str, str]) -> dict[str, list[str]]:
        """Stop tracing; return the driver methods each test ran.

        Args:
            tests: Context (as passed to :meth:`switch`) -> driver module of its instrument.

        Returns:
            Context -> names of the driver methods it ran (see :func:`driver_methods`).
        """
        self._coverage.stop()
        data = self._coverage.get_data()
        ran: dict[str, list[str]] = {}
        for module in set(tests.values()):
            contexts_by_line = data.contexts_by_lineno(str(_module_path(module)))
            for method, line in driver_methods(module).items():
                for context in contexts_by_line.get(line, []):
                    if tests.get(context) == module:
                        ran.setdefault(context, []).append(method)
        return ran


# ---------------------------------------------------------------------------
# Session record
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class LabTest:
    """Result of one lab test in the current session."""

    instrument: str
    outcome: str = "not run"  #: ``passed``, ``failed``, ``skipped`` or ``not run``
    checks: list[JsonDict] = dataclasses.field(default_factory=list)  #: webcam checks
    methods: list[str] = dataclasses.field(default_factory=list)  #: driver methods it ran


@dataclasses.dataclass
class LabSession:
    """Collects the lab test results of one pytest session."""

    tests: dict[str, LabTest] = dataclasses.field(default_factory=dict)  #: by node id
    identities: dict[str, str] = dataclasses.field(default_factory=dict)  #: instrument -> ``*IDN?``
    modules: dict[str, str] = dataclasses.field(default_factory=dict)  #: instrument -> driver module

    def add_test(self, nodeid: str, instrument: str) -> None:
        self.tests[nodeid] = LabTest(instrument)

    def record_report(self, nodeid: str, when: str, outcome: str) -> None:
        """Feed a pytest report phase (``setup``/``call``/``teardown``)."""
        test = self.tests.get(nodeid)
        if test is None:
            return
        if outcome == "failed":
            test.outcome = "failed"  # a failing setup or teardown fails the test as well
        elif outcome == "skipped":
            test.outcome = "skipped"
        elif when == "call" and test.outcome == "not run":
            test.outcome = "passed"

    def take_check(
        self,
        nodeid: str,
        question: str,
        files: Iterable[Path] = (),
        camera: Camera | None = None,
        results_dir: Path = RESULTS_DIR,
    ) -> None:
        """Record a webcam check: photograph the bench (if there is a camera) for a later review.

        Args:
            nodeid: The lab test.
            question: What the reviewer must see in the photo; self-contained,
                with the expected values (``"1 kHz / 1 Vpp sine on the scope?"``).
            files: Files to review along with the photo (e.g. a screenshot);
                copied next to the photo.
            camera: ``None`` (no ``--camera``) records the question without a photo.
            results_dir: Root of the lab results.
        """
        test = self.tests.get(nodeid)
        if test is None:
            msg = f"camera_check() is only for lab tests (test_<instrument>_lab.py), not {nodeid}"
            raise ValueError(msg)
        check: JsonDict = {"question": question, "photo": None, "files": [], "verdict": None, "reason": ""}
        if camera is not None:
            stem = f"{_file_stem(nodeid.split('::', 1)[-1])}-{len(test.checks) + 1}"
            folder = results_dir / EVIDENCE / test.instrument
            photo = camera.photo(folder / f"{stem}.jpg")
            check["photo"] = photo.relative_to(results_dir).as_posix()
            copies = []
            for file in files:
                folder.mkdir(parents=True, exist_ok=True)
                copy = shutil.copyfile(file, folder / f"{stem}-{Path(file).name}")
                copies.append(copy.relative_to(results_dir).as_posix())
            check["files"] = copies
        test.checks.append(check)

    def record_methods(self, tracer: MethodTracer) -> None:
        """Stop ``tracer`` and store the driver methods each lab test ran."""
        modules = {
            nodeid: self.modules[test.instrument] for nodeid, test in self.tests.items() if test.instrument in self.modules
        }
        for nodeid, methods in tracer.stop(modules).items():
            self.tests[nodeid].methods = methods

    @property
    def instruments_run(self) -> list[str]:
        """Instruments with at least one lab test that was not skipped."""
        return sorted({test.instrument for test in self.tests.values() if test.outcome in {"passed", "failed"}})

    def write(self, commit: str, dirty: bool, results_dir: Path = RESULTS_DIR) -> None:
        """Merge this session into the result files (no-op if no lab test ran)."""
        instruments = self.instruments_run
        if not instruments:
            return
        results_dir.mkdir(exist_ok=True)
        date = datetime.now().isoformat(timespec="seconds")
        commit_label = commit[:12] + ("-dirty" if dirty else "")
        for instrument in instruments:
            path = results_dir / f"{instrument}.json"
            record: JsonDict = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if instrument in self.modules:
                record["module"] = self.modules[instrument]
            entries: dict[str, JsonDict] = record.setdefault("tests", {})
            for nodeid, test in self.tests.items():
                if test.instrument != instrument:
                    continue
                name = nodeid.split("::", 1)[-1]
                if test.outcome in {"passed", "failed"}:
                    _remove_old_evidence(results_dir / EVIDENCE / instrument, name, test.checks, results_dir)
                    entries[name] = {
                        "outcome": test.outcome,
                        "checks": test.checks,
                        "date": date,
                        "commit": commit_label,
                        "messknecht": messknecht.__version__,
                        "idn": self.identities.get(instrument, ""),
                        "methods": test.methods,
                    }
                elif name not in entries:
                    entries[name] = {"outcome": "not run"}
            path.write_text(json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        write_summary(results_dir)


def _remove_old_evidence(folder: Path, test: str, checks: list[JsonDict], results_dir: Path) -> None:
    """Delete the evidence files of an earlier run of ``test`` (a rerun replaces them)."""
    if not folder.is_dir():
        return
    keep = {check["photo"] for check in checks} | {file for check in checks for file in check["files"]}
    for path in folder.glob(f"{_file_stem(test)}-*"):
        if path.relative_to(results_dir).as_posix() not in keep:
            path.unlink()


# ---------------------------------------------------------------------------
# Review of the webcam checks (hatch run lab-review)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Check:
    """One webcam check of a lab test, as stored in ``lab-results/<instrument>.json``."""

    instrument: str
    test: str
    number: int  #: 1-based, in the order the test took them
    question: str
    photo: str | None  #: relative to the results folder
    files: list[str]
    verdict: str | None  #: ``"yes"``, ``"no"`` or ``None`` (pending)
    reason: str


def _load(results_dir: Path, instrument: str) -> JsonDict:
    path = results_dir / f"{instrument}.json"
    if not path.exists():
        msg = f"No lab results for {instrument!r} in {results_dir}"
        raise ValueError(msg)
    record: JsonDict = json.loads(path.read_text(encoding="utf-8"))
    return record


def checks(results_dir: Path = RESULTS_DIR) -> list[Check]:
    """All webcam checks of the latest lab runs, in instrument and test order."""
    found = []
    for path in sorted(results_dir.glob("*.json")):
        entries: dict[str, JsonDict] = json.loads(path.read_text(encoding="utf-8")).get("tests", {})
        for test, entry in sorted(entries.items()):
            for number, check in enumerate(entry.get("checks", []), start=1):
                found.append(
                    Check(
                        path.stem,
                        test,
                        number,
                        check["question"],
                        check["photo"],
                        check["files"],
                        check["verdict"],
                        check["reason"],
                    )
                )
    return found


def record_verdict(
    instrument: str, test: str, number: int, verdict: bool, reason: str, results_dir: Path = RESULTS_DIR
) -> None:
    """Store the review of a webcam check and regenerate the summary."""
    record = _load(results_dir, instrument)
    entries: dict[str, JsonDict] = record.get("tests", {})
    test_checks: list[JsonDict] = entries.get(test, {}).get("checks", [])
    if not 1 <= number <= len(test_checks):
        msg = f"{instrument}/{test} has no check {number} (it has {len(test_checks)})"
        raise ValueError(msg)
    check = test_checks[number - 1]
    if check["photo"] is None:
        msg = f"{instrument}/{test} check {number} has no photo (the run was without --camera)"
        raise ValueError(msg)
    if not reason.strip():
        msg = "A verdict needs a reason (what the photo shows)"
        raise ValueError(msg)
    check["verdict"] = "yes" if verdict else "no"
    check["reason"] = reason.strip()
    (results_dir / f"{instrument}.json").write_text(
        json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    write_summary(results_dir)


# ---------------------------------------------------------------------------
# Summary (README.md)
# ---------------------------------------------------------------------------


def _rejected(entry: JsonDict) -> bool:
    return any(check["verdict"] == "no" for check in entry.get("checks", []))


def _check_label(entry: JsonDict) -> str:
    test_checks: list[JsonDict] = entry.get("checks", [])
    if not test_checks:
        return ""
    photos = [str(check["photo"]) for check in test_checks if check["photo"]]
    if not photos:
        return "no photo"
    links = " ".join(f"[{number}]({photo})" for number, photo in enumerate(photos, start=1))
    rejected = [check for check in test_checks if check["verdict"] == "no"]
    if rejected:
        reason = str(rejected[0]["reason"]).replace("|", "\\|")
        return f"❌ no: {reason} {links}"
    if any(check["verdict"] is None for check in test_checks):
        return f"📷 pending {links}"
    return f"✅ yes {links}"


def _test_table(entries: dict[str, JsonDict]) -> list[str]:
    lines = ["| Test | Result | Webcam check | Date | Commit |", "|---|---|---|---|---|"]
    for name, entry in sorted(entries.items()):
        outcome = str(entry["outcome"])
        date = str(entry.get("date", ""))[:10]
        lines.append(
            f"| `{name}` | {_OUTCOME_LABELS.get(outcome, outcome)} | {_check_label(entry)} | {date} |"
            f" {entry.get('commit', '')} |"
        )
    return lines


def _method_table(module: str, entries: dict[str, JsonDict]) -> list[str]:
    tested_by: dict[str, list[str]] = {}
    last_date: dict[str, str] = {}
    for name, entry in sorted(entries.items()):
        if entry["outcome"] != "passed" or _rejected(entry):
            continue
        for method in entry.get("methods", []):
            tested_by.setdefault(method, []).append(name)
            last_date[method] = max(last_date.get(method, ""), str(entry["date"])[:10])
    methods = list(driver_methods(module))
    tested = sum(method in tested_by for method in methods)
    lines = [
        f"### Driver methods run on hardware: {tested} of {len(methods)}",
        "",
        "| Method | Run on hardware by (passed lab tests, webcam check not rejected) | Last run |",
        "|---|---|---|",
    ]
    for method in methods:
        if method in tested_by:
            names = tested_by[method]
            tests = ", ".join(f"`{name}`" for name in names[:_MAX_TESTS_LISTED])
            if len(names) > _MAX_TESTS_LISTED:
                tests += f" +{len(names) - _MAX_TESTS_LISTED} more"
            lines.append(f"| `{method}` | ✅ {tests} | {last_date[method]} |")
        else:
            lines.append(f"| `{method}` | — never | |")
    return lines


def write_summary(results_dir: Path = RESULTS_DIR) -> None:
    """Regenerate ``README.md`` (tables per instrument) from the JSON files."""
    lines = [
        "# Lab results",
        "",
        "Generated by the lab tests (`hatch run lab --<instrument> <resource>`) - do not edit.",
        "Per instrument: the latest bench result of every lab test, its webcam check",
        "(a photo of the instrument, reviewed by Claude Code), and which driver methods",
        "passing lab tests actually ran on the instrument. The git history of this",
        "folder is the lab log.",
    ]
    pending = sum(check.photo is not None and check.verdict is None for check in checks(results_dir))
    if pending:
        lines += ["", f"**{pending} webcam check(s) pending review** - ask Claude Code to review the lab results."]
    for path in sorted(results_dir.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        entries: dict[str, JsonDict] = record.get("tests", {})
        identities = sorted({str(entry["idn"]) for entry in entries.values() if entry.get("idn")})
        lines += ["", f"## {path.stem}", ""]
        if identities:
            lines += [*(f"Instrument: `{idn}`  " for idn in identities), ""]
        lines += ["### Lab tests", "", *_test_table(entries)]
        if "module" in record:
            lines += ["", *_method_table(record["module"], entries)]
    (results_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
