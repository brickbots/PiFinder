#!/usr/bin/env bash
# Lint, type and test checks for the Python code. CI, the pre-commit hooks and
# developers all run this script, so every check uses the same tools: the flake
# dev shell, built from python/uv.lock by uv2nix.
#
# Usage: scripts/check.sh [lint|format|types|smoke|unit|integration|fuzz|indi|all]...
# With no stage it runs all of them except indi. "format" reformats the code;
# "lint" only reports format faults. "indi" runs the mount tests with the
# device's INDI, on aarch64 and on x86_64. It takes about a minute.
set -euo pipefail

python_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
repo_dir="$(dirname "$python_dir")"

# CI saves the environment of the dev shell (nix print-dev-env) with the
# dev shell cache and gives it in PIFINDER_DEV_ENV. Loading it skips the
# evaluation of flake.nix. Without it, the script enters the dev shell.
if [ -z "${PIFINDER_DEV_SHELL:-}" ] && [ -s "${PIFINDER_DEV_ENV:-}" ]; then
    set +u
    # shellcheck disable=SC1090
    source "$PIFINDER_DEV_ENV"
    set -u
fi
if [ -z "${PIFINDER_DEV_SHELL:-}" ]; then
    exec nix develop "$repo_dir#default" -c "$python_dir/scripts/check.sh" "$@"
fi

cd "$python_dir"

# The tests run with an empty HOME, as on a new CI runner. Then they never
# read or change the developer's ~/PiFinder_data, and a local run sees the
# same files as CI.
test_home="$(mktemp -d)"
trap 'rm -rf "$test_home"' EXIT

run_pytest() {
    HOME="$test_home" PIFINDER_TEST_HOME="$test_home" XDG_RUNTIME_DIR="$test_home" pytest "$@"
}

# The unit and integration tests run in parallel worker processes, one for
# each CPU (pytest-xdist). A test file stays in one worker, so a module
# fixture starts once. PYTEST_WORKERS=0 runs them in one process.
run_pytest_parallel() {
    run_pytest -n "${PYTEST_WORKERS:-auto}" --dist loadfile "$@"
}

run_stage() {
    case "$1" in
        lint)
            ruff check .
            ruff format --check .
            ;;
        format) ruff format . ;;
        types) mypy PiFinder ;;
        smoke) run_pytest -m smoke ;;
        unit) run_pytest_parallel -m unit ;;
        # The web tests need a Selenium grid and a running PiFinder.
        integration)
            run_pytest_parallel -m integration --ignore-glob='tests/test_web_*' \
                -k "not test_fuzz_campaign"
            ;;
        # The UI fuzz campaign, split in parts that run in parallel.
        fuzz)
            run_pytest -n "${PYTEST_WORKERS:-auto}" --dist load -m integration \
                tests/test_ui_fuzz.py -k test_fuzz_campaign
            ;;
        # The integration stage skips these tests when indiserver is not on
        # PATH. This stage puts the device's INDI on PATH: the flake has the
        # package for aarch64 (the device, CI) and for x86_64 (a desktop), and
        # nix build takes the one of this computer.
        # The INDI telescope simulator moves in real time, so these tests
        # run with a fast clock (libfaketime): the tests, indiserver and the
        # simulator all see time pass INDI_CLOCK_SPEED times faster.
        # INDI_CLOCK_SPEED=1 runs them in real time. Each worker has its own
        # indiserver, so the tests of one file also run in parallel.
        # On arm, libfaketime does not change the monotonic clock unless
        # FAKETIME_DONT_FAKE_MONOTONIC is 0. On x86_64, 0 is the default.
        indi)
            indi="$(nix build --no-link --print-out-paths "$repo_dir#indi")"
            faketime="$(nix build --no-link --print-out-paths --inputs-from "$repo_dir" "nixpkgs#libfaketime^out")"
            speed="${INDI_CLOCK_SPEED:-10}"
            clock=()
            if [ "$speed" != 1 ]; then
                clock=(env LD_PRELOAD="$faketime/lib/libfaketimeMT.so.1" FAKETIME="+0 x$speed" FAKETIME_DONT_FAKE_MONOTONIC=0)
            fi
            PATH="$indi/bin:$PATH" "${clock[@]}" env HOME="$test_home" PIFINDER_TEST_HOME="$test_home" \
                pytest -n "${PYTEST_WORKERS:-4}" --dist load -m integration \
                tests/mount_client/test_mountcontrol_indi.py \
                tests/mount_client/test_indi_client.py \
                tests/mount_client/test_indi_drivers.py
            ;;
        all)
            for stage in lint types smoke unit integration fuzz; do
                run_stage "$stage"
            done
            ;;
        *)
            echo "unknown stage: $1" >&2
            exit 2
            ;;
    esac
}

if [ "$#" -eq 0 ]; then
    set -- all
fi
for stage in "$@"; do
    echo "== $stage"
    run_stage "$stage"
done
