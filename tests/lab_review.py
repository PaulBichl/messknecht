"""Review the webcam checks of the lab runs (done by Claude Code, see .claude/skills/lab-review).

    hatch run lab-review                       # list the pending checks
    hatch run lab-review list --all            # list all checks with their verdicts
    hatch run lab-review record scope test_sine_output 1 yes "Scope shows a 1 kHz sine, about 1 Vpp"

A verdict is stored in ``lab-results/<instrument>.json`` and the summary
(``lab-results/README.md``) is regenerated.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tests.lab_results import RESULTS_DIR, checks, record_verdict


def _list(results_dir: Path, show_all: bool) -> int:
    found = [check for check in checks(results_dir) if show_all or (check.photo is not None and check.verdict is None)]
    if not found:
        print("No pending webcam checks." if not show_all else "No webcam checks recorded.")
        return 0
    for check in found:
        status = check.verdict or ("pending" if check.photo else "no photo")
        print(f"{check.instrument} {check.test} {check.number}  [{status}]")
        print(f"  question: {check.question}")
        if check.photo:
            print(f"  photo:    {results_dir / check.photo}")
        for file in check.files:
            print(f"  file:     {results_dir / file}")
        if check.reason:
            print(f"  reason:   {check.reason}")
        print()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review the webcam checks of the lab runs.")
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command")
    listing = commands.add_parser("list", help="list the webcam checks (default: pending only)")
    listing.add_argument("--all", action="store_true", help="also list reviewed checks and checks without a photo")
    record = commands.add_parser("record", help="store the verdict of a check")
    record.add_argument("instrument", help="e.g. scope")
    record.add_argument("test", help="e.g. test_sine_output")
    record.add_argument("number", type=int, help="check number within the test (1, 2, ...)")
    record.add_argument("verdict", choices=["yes", "no"], help="does the photo show what the question asks?")
    record.add_argument("reason", help="what the photo actually shows")
    args = parser.parse_args(argv)

    if args.command == "record":
        try:
            record_verdict(args.instrument, args.test, args.number, args.verdict == "yes", args.reason, args.results_dir)
        except ValueError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        print(f"Recorded {args.verdict} for {args.instrument} {args.test} {args.number}")
        return 0
    return _list(args.results_dir, show_all=getattr(args, "all", False))


if __name__ == "__main__":
    sys.exit(main())
