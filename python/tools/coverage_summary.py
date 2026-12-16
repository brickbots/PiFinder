"""Line coverage figures for each test set, from coverage.py data files.

Each argument is ``name=data_file``, for example ``unit=covdata/unit``. The
script prints one Markdown table: the percentage of lines that each test set
ran, for the PiFinder package and for the ``PiFinder/ui`` folder alone. With
``--record`` it also writes the figures to a JSON file, one record for one
commit.

Run it from ``python/``::

    python -m tools.coverage_summary unit=covdata/unit all=covdata/all \
        --record coverage-record.json
"""

import argparse
import datetime
import json
import os
import tempfile
from typing import Dict, List, Tuple

import coverage

UI_FOLDER = "PiFinder/ui/"


def _counts(report: dict, folder: str = "") -> Tuple[int, int]:
    """Returns (lines that ran, lines that can run) for the files in ``folder``."""
    covered = 0
    statements = 0
    for path, data in report["files"].items():
        if path.replace(os.sep, "/").startswith(folder):
            covered += data["summary"]["covered_lines"]
            statements += data["summary"]["num_statements"]
    return covered, statements


def _percent(covered: int, statements: int) -> float:
    return round(100.0 * covered / statements, 1) if statements else 0.0


def measure(data_file: str) -> Dict[str, float]:
    """Returns the coverage figures of one data file."""
    cov = coverage.Coverage(data_file=data_file)
    cov.load()
    with tempfile.TemporaryDirectory() as folder:
        outfile = os.path.join(folder, "report.json")
        cov.json_report(outfile=outfile, ignore_errors=True)
        with open(outfile) as handle:
            report = json.load(handle)
    covered, statements = _counts(report)
    ui_covered, ui_statements = _counts(report, UI_FOLDER)
    return {
        "lines": statements,
        "covered": covered,
        "percent": _percent(covered, statements),
        "ui_lines": ui_statements,
        "ui_covered": ui_covered,
        "ui_percent": _percent(ui_covered, ui_statements),
    }


def table(sets: Dict[str, Dict[str, float]]) -> str:
    rows: List[str] = [
        "| Test set | PiFinder | PiFinder/ui |",
        "|---|---|---|",
    ]
    for name, figures in sets.items():
        rows.append(f"| {name} | {figures['percent']}% | {figures['ui_percent']}% |")
    return "\n".join(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sets", nargs="+", metavar="name=data_file")
    parser.add_argument("--record", help="write the figures to this JSON file")
    parser.add_argument("--commit", default="", help="commit id for the record")
    args = parser.parse_args()

    sets: Dict[str, Dict[str, float]] = {}
    for item in args.sets:
        name, _, data_file = item.partition("=")
        if not data_file:
            parser.error(f"{item!r} is not name=data_file")
        sets[name] = measure(data_file)

    print(table(sets))
    if args.record:
        record = {
            "commit": args.commit,
            "date": datetime.datetime.now(datetime.timezone.utc).isoformat(
                timespec="seconds"
            ),
            "sets": sets,
        }
        with open(args.record, "w") as handle:
            json.dump(record, handle, indent=2)
            handle.write("\n")


if __name__ == "__main__":
    main()
