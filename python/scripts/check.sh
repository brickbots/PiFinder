#!/usr/bin/env bash
# Lint, type and test checks for the Python code. CI, the pre-commit hooks and
# developers all run this script, so every check uses the same tools: the flake
# dev shell, built from python/uv.lock by uv2nix.
#
# Usage: scripts/check.sh [lint|format|types|smoke|unit|integration|fuzz|indi|all]...
# With no stage it runs all of them except indi. "format" reformats the code;
# "lint" only reports format faults. "indi" runs the mount tests with the
# device's INDI. It needs x86_64 and takes about 15 minutes.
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
    HOME="$test_home" PIFINDER_TEST_HOME="$test_home" pytest "$@"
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
        # PATH. This stage puts the device's INDI on PATH.
        indi)
            indi="$(nix build --no-link --print-out-paths "$repo_dir#packages.x86_64-linux.indi")"
            PATH="$indi/bin:$PATH" run_pytest -m integration \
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
