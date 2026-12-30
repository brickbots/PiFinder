#!/usr/bin/env bash
# Start PiFinder on this computer: macOS, Linux, or Windows in WSL2.
# It enters the Nix dev shell, starts cedar-detect-server, then PiFinder with
# the emulated screen. Ctrl+C or closing the window stops all of it.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: ./run-dev.sh [PiFinder.main options]

Starts cedar-detect-server and PiFinder from the Nix dev shell, with
  -fh --camera debug --keyboard local -x
Your options come after these, so they win. Examples:
  ./run-dev.sh --lang de
  ./run-dev.sh --display pg_176

Ports 50551 (cedar), 80 or 8080 (web) and 4030 (SkySafari) must be free.
Stop with Ctrl+C or close the window. The script then stops every process
that it started.
EOF
}

case "${1:-}" in
    -h | --help)
        usage
        exit 0
        ;;
esac

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$root"

# Run again inside the Nix dev shell, the one environment for development.
if [ -z "${IN_NIX_SHELL:-}" ]; then
    if ! command -v nix-shell >/dev/null 2>&1; then
        echo "Nix is not installed. See 'Set up a development environment' in" >&2
        echo "docs/source/dev_guide.rst." >&2
        exit 1
    fi
    echo "Entering the Nix dev shell (the first time can take some minutes)..."
    exec nix-shell --run "$(printf '%q ' "$root/run-dev.sh" "$@")"
fi

port_in_use() {
    (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null
}

busy=()
for port in 50551 80 8080 4030; do
    if port_in_use "$port"; then
        busy+=("$port")
    fi
done
if [ ${#busy[@]} -gt 0 ]; then
    echo "These ports are in use: ${busy[*]}." >&2
    echo "Another PiFinder or cedar-detect-server probably runs. Stop it first." >&2
    exit 1
fi

# Each job gets its own process group, so a stop reaches every child process
# of PiFinder (camera, solver, web server, ...), also after PiFinder ends.
set -m
pids=()

stop_all() {
    trap - EXIT INT TERM
    local pid
    for pid in "${pids[@]}"; do
        kill -INT -- "-$pid" 2>/dev/null || true
    done
    for _ in $(seq 1 20); do
        local alive=0
        for pid in "${pids[@]}"; do
            if kill -0 -- "-$pid" 2>/dev/null; then
                alive=1
            fi
        done
        [ "$alive" = 0 ] && return
        sleep 0.5
    done
    for pid in "${pids[@]}"; do
        kill -KILL -- "-$pid" 2>/dev/null || true
    done
}
trap stop_all EXIT
trap 'exit 130' INT TERM

cedar-detect-server -p 50551 &
pids+=($!)

cd python
python -m PiFinder.main -fh --camera debug --keyboard local -x "$@" &
pids+=($!)
wait "$!" || true
