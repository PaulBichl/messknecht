"""Bench record of the lab (integration) tests: what passed, on which instrument, when.

After a lab run, the outcome of every lab test that ran is merged into
``lab-results/<instrument>.json`` (one entry per test; a newer run replaces
the older entry of the same test) and ``lab-results/README.md`` is
regenerated. Commit both - the git history is the lab log.

The instrument of a lab test is taken from its file name
(``test_<instrument>_lab.py``). Only instruments that actually ran are
touched: their collected tests without a result yet are listed as
``not run``; tests skipped because no resource was passed are ignored.

The instruments and commit of the last run also go to ``.lab-run.json``
(git-ignored), which ``tools/upload_lab_coverage.py`` reads.
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

import messknecht

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "lab-results"
LAST_RUN_FILE = ROOT / ".lab-run.json"
CODECOV_URL = "https://codecov.io/gh/PaulBichl/messknecht"

_LAB_FILE = re.compile(r"test_(?P<instrument>\w+)_lab")
_OUTCOME_LABELS = {"passed": "✅ passed", "failed": "❌ failed"}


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


@dataclasses.dataclass
class LabTest:
    """Result of one lab test in the current session."""

    instrument: str
    outcome: str = "not run"  #: ``passed``, ``failed``, ``skipped`` or ``not run``
    confirmed: bool | None = None  #: bench confirmation; ``None`` if none was asked


@dataclasses.dataclass
class LabSession:
    """Collects the lab test results of one pytest session."""

    tests: dict[str, LabTest] = dataclasses.field(default_factory=dict)  #: by node id
    identities: dict[str, str] = dataclasses.field(default_factory=dict)  #: instrument -> ``*IDN?``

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

    def record_confirmation(self, nodeid: str, confirmed: bool) -> None:
        test = self.tests.get(nodeid)
        if test is not None:
            test.confirmed = confirmed if test.confirmed is None else test.confirmed and confirmed

    @property
    def instruments_run(self) -> list[str]:
        """Instruments with at least one lab test that was not skipped."""
        return sorted({test.instrument for test in self.tests.values() if test.outcome in {"passed", "failed"}})

    def write(
        self,
        commit: str,
        dirty: bool,
        results_dir: Path = RESULTS_DIR,
        last_run_file: Path = LAST_RUN_FILE,
    ) -> None:
        """Merge this session into the result files (no-op if no lab test ran)."""
        instruments = self.instruments_run
        if not instruments:
            return
        results_dir.mkdir(exist_ok=True)
        date = datetime.now().isoformat(timespec="seconds")
        commit_label = commit[:12] + ("-dirty" if dirty else "")
        for instrument in instruments:
            path = results_dir / f"{instrument}.json"
            entries: dict[str, dict[str, object]] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            for nodeid, test in self.tests.items():
                if test.instrument != instrument:
                    continue
                name = nodeid.split("::", 1)[-1]
                if test.outcome in {"passed", "failed"}:
                    entries[name] = {
                        "outcome": test.outcome,
                        "confirmed": test.confirmed,
                        "date": date,
                        "commit": commit_label,
                        "messknecht": messknecht.__version__,
                        "idn": self.identities.get(instrument, ""),
                    }
                elif name not in entries:
                    entries[name] = {"outcome": "not run"}
            path.write_text(json.dumps(entries, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        write_summary(results_dir)
        last_run_file.write_text(
            json.dumps({"instruments": instruments, "commit": commit, "dirty": dirty}, indent=2) + "\n",
            encoding="utf-8",
        )


def _confirmed_label(value: object) -> str:
    if value is None:
        return "not asked"
    return "yes" if value is True else "**no**"


def write_summary(results_dir: Path = RESULTS_DIR) -> None:
    """Regenerate ``README.md`` (a table per instrument) from the JSON files."""
    lines = [
        "# Lab results",
        "",
        "Generated by the lab tests (`hatch run lab --<instrument> <resource>`) - do not edit.",
        "One row per lab test: its latest bench result, and whether the person at",
        "the bench confirmed it (`--confirm`). The git history of this folder is the lab log.",
        f"Lab code coverage per instrument: [Codecov]({CODECOV_URL}) (flags `lab-<instrument>`).",
    ]
    for path in sorted(results_dir.glob("*.json")):
        entries: dict[str, dict[str, object]] = json.loads(path.read_text(encoding="utf-8"))
        identities = sorted({str(entry["idn"]) for entry in entries.values() if entry.get("idn")})
        lines += ["", f"## {path.stem}", ""]
        lines += [f"Instrument: `{idn}`  " for idn in identities]
        if identities:
            lines.append("")
        lines += ["| Test | Result | Confirmed | Date | Commit |", "|---|---|---|---|---|"]
        for name, entry in sorted(entries.items()):
            outcome = str(entry["outcome"])
            ran = outcome != "not run"
            confirmed = _confirmed_label(entry.get("confirmed")) if ran else ""
            date = str(entry.get("date", ""))[:10]
            lines.append(
                f"| `{name}` | {_OUTCOME_LABELS.get(outcome, outcome)} | {confirmed} | {date} | {entry.get('commit', '')} |"
            )
    (results_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
