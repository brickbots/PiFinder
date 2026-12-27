"""Command line for the UI fuzzer. Run from python/:

    python -m tools.ui_fuzz --minutes 10
    python -m tools.ui_fuzz --runs 5000 --seed 7 --corpus /tmp/ui_corpus.jsonl
    python -m tools.ui_fuzz --replay fuzz_findings/<finding>.pfs

Findings go to --out as .pfs key scripts. --replay runs one in the fuzzer's
UI, with its events and all checks. Replay one in the real app (keys only):

    cp <finding>.pfs scripts/
    python -m PiFinder.main -fh --camera debug --keyboard local -x \\
        --script <finding name without .pfs>
"""

import argparse
import logging
import sys
from pathlib import Path

# MUST come before any PiFinder import.
import tools.ui_fuzz.empty_home  # noqa: F401
from tools.ui_fuzz.coverage import Coverage
from tools.ui_fuzz.fuzzer import Fuzzer, read_script, write_findings
from tools.ui_fuzz.harness import UIHarness


def replay(harness: UIHarness, path: Path) -> int:
    case = read_script(path)
    result = harness.run(case.keys, case.warm, force_checks=True)
    if result.failure is None:
        print(f"{path}: {len(case.keys)} inputs, no failure")
        return 0
    failure = result.failure
    print(f"{path}: {failure.signature} at input {failure.step}: {failure.message}")
    if failure.detail:
        print(failure.detail.rstrip())
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Coverage-guided PiFinder UI fuzzer")
    parser.add_argument("--minutes", type=float, help="stop after this many minutes")
    parser.add_argument("--runs", type=int, help="stop after this many runs")
    parser.add_argument("--seed", type=int, default=0, help="random seed")
    parser.add_argument(
        "--corpus", type=Path, help="load the corpus from, and save it to, this file"
    )
    parser.add_argument(
        "--out", type=Path, default=Path("fuzz_findings"), help="folder for findings"
    )
    parser.add_argument(
        "--step-timeout", type=float, default=10.0, help="seconds per key before a hang"
    )
    parser.add_argument(
        "--slow-ms",
        type=float,
        help="report a key that takes longer than this many milliseconds",
    )
    parser.add_argument(
        "--no-escape-check",
        action="store_true",
        help="do not check that LEFT returns to the top menu",
    )
    parser.add_argument(
        "--replay", type=Path, help="run one .pfs key script and report its failure"
    )
    args = parser.parse_args()
    if args.minutes is None and args.runs is None:
        args.minutes = 5.0

    # The UI logs much at INFO. The fuzzer needs the errors and the warnings
    # that carry an exception. It collects them itself, so no handler prints
    # them.
    logging.disable(logging.INFO)
    logging.getLogger().setLevel(logging.WARNING)

    with (
        Coverage() as coverage,
        UIHarness(
            step_timeout=args.step_timeout,
            check_escape=not args.no_escape_check,
            slow_step=None if args.slow_ms is None else args.slow_ms / 1000,
            coverage=coverage.take_new,
        ) as harness,
    ):
        harness.silence_other_log_handlers()
        if args.replay is not None:
            return replay(harness, args.replay)
        fuzzer = Fuzzer(harness, seed=args.seed)
        if args.corpus is not None and args.corpus.exists():
            print(f"loaded {fuzzer.load_corpus(args.corpus)} corpus cases")
        try:
            stats = fuzzer.fuzz(
                seconds=None if args.minutes is None else args.minutes * 60,
                max_executions=args.runs,
            )
        except KeyboardInterrupt:
            print("stopped")
            stats = fuzzer.stats
        print(stats.summary())
        print(f"lines {coverage.lines.total}, branch counts {coverage.branches.total}")
        if args.corpus is not None:
            fuzzer.save_corpus(args.corpus)
            print(f"saved {len(fuzzer.corpus)} corpus cases to {args.corpus}")
        for path in write_findings(fuzzer.findings, args.out):
            print(f"finding: {path}")
    return 1 if fuzzer.findings else 0


if __name__ == "__main__":
    sys.exit(main())
