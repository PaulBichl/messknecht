"""Upload the code coverage of the last lab run to Codecov, one flag per instrument.

Usage, after a lab run (``hatch run lab --scope "USB0::...::INSTR"``)::

    hatch run codecov:upload-lab          # needs the CODECOV_TOKEN environment variable

Each instrument of the run gets its Codecov flag (``lab-scope``, ``lab-dmm``,
...). The flags are carried forward (``codecov.yml``): a flag keeps its last
upload until the next lab run of that instrument. Run one instrument per lab
session to keep the flags separate - a combined run uploads the same report
under every flag of the run.

Codecov maps the report onto a commit, so the run must be on a clean,
pushed commit.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAST_RUN_FILE = ROOT / ".lab-run.json"
COVERAGE_FILE = ROOT / "coverage-lab.xml"
SLUG = "PaulBichl/messknecht"


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def _fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 1


def main() -> int:
    if not LAST_RUN_FILE.exists() or not COVERAGE_FILE.exists():
        return _fail("no lab run found - run 'hatch run lab --<instrument> <resource>' first")
    last_run = json.loads(LAST_RUN_FILE.read_text(encoding="utf-8"))
    commit = _git("rev-parse", "HEAD")
    if last_run["dirty"]:
        return _fail("the lab run was on uncommitted changes - commit, rerun the lab tests, then upload")
    if last_run["commit"] != commit:
        return _fail(f"the lab run was on commit {last_run['commit'][:12]}, HEAD is {commit[:12]} - rerun the lab tests")
    if not _git("branch", "--remotes", "--contains", commit):
        return _fail("the commit is not on GitHub yet - push it first")
    token = os.environ.get("CODECOV_TOKEN")
    if not token:
        return _fail("set the CODECOV_TOKEN environment variable (repository upload token from codecov.io)")

    command = [
        "codecovcli",
        "upload-process",
        "--disable-search",
        "--file",
        str(COVERAGE_FILE),
        "--commit-sha",
        commit,
        "--slug",
        SLUG,
        "--git-service",
        "github",
        "--token",
        token,
    ]
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    if branch != "HEAD":
        command += ["--branch", branch]
    flags = [f"lab-{instrument}" for instrument in last_run["instruments"]]
    for flag in flags:
        command += ["--flag", flag]
    print(f"Uploading {COVERAGE_FILE.name} for {commit[:12]} with flags {', '.join(flags)}")
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
