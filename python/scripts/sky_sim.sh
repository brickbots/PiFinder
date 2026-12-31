#!/usr/bin/env bash
# Start PiFinder on this computer with the sky simulator: fake hardware, no
# screen, the web server on http://localhost:8080 (password solveit). With
# --mount it also starts indiserver with the INDI telescope simulator and
# turns mount control on. A test home folder keeps ~/PiFinder_data out of
# it. Run with -h for the options.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: python/scripts/sky_sim.sh [options]

  --mount           Start indiserver and use the INDI telescope simulator as
                    the mount (mount control on). Without it, mount control
                    is off.
  --sky-sim NAME    Start with this tour or scenario, for example clouds or
                    tour_winter. Without it, start one on the web page or
                    with the API.
  --home DIR        The test home folder. Default: $TMPDIR/pifinder-sky-sim.
                    It stays between runs.
  --fresh           Empty the test home folder first.
  -h, --help        Show this text.

Other PiFinder.main options pass through. Stop with Ctrl+C.

The web page:  http://localhost:8080/dev/skysim
The API:       docs/source/api.rst, section "Sky simulator"
The guide:     docs/source/dev_guide.rst, section "Simulating the sky"
EOF
}

repo="$(cd "$(dirname "$0")/../.." && pwd)"
home="${TMPDIR:-/tmp}/pifinder-sky-sim"
mount=0
fresh=0
args=()
while [ $# -gt 0 ]; do
    case "$1" in
        -h | --help)
            usage
            exit 0
            ;;
        --mount)
            mount=1
            shift
            ;;
        --fresh)
            fresh=1
            shift
            ;;
        --home)
            [ $# -ge 2 ] || { echo "--home needs a folder" >&2; exit 2; }
            home="$(realpath -m -- "$2")"
            shift 2
            ;;
        *)
            args+=("$1")
            shift
            ;;
    esac
done

# One PiFinder runs per user (an instance lock), and the web server needs
# port 8080. Stop here when one runs, before the build and the test home.
running="$(pgrep -fa 'm PiFinder[.]main' | head -1 || true)"
if [ -n "$running" ] || (exec 3<>/dev/tcp/127.0.0.1/8080) 2>/dev/null; then
    echo "Another PiFinder or web server runs on this computer:" >&2
    echo "  ${running:-a program on port 8080}" >&2
    echo "Only one PiFinder runs per user. Use that one (http://localhost:8080)," >&2
    echo "or stop it first. It can belong to another session." >&2
    exit 1
fi

if [ "$fresh" = 1 ]; then
    rm -rf -- "$home"
fi
mkdir -p "$home/PiFinder_data"
# PiFinder finds its code through ~/PiFinder, as on the device.
ln -sfn "$repo" "$home/PiFinder"

# Mount control on or off, in the config of the test home only.
python3 - "$home/PiFinder_data/config.json" "$mount" <<'PY'
import json
import sys
from pathlib import Path

path, mount = Path(sys.argv[1]), sys.argv[2] == "1"
config = json.loads(path.read_text()) if path.is_file() else {}
config["mount_control"] = mount
if mount:
    config["mount_control_model"] = "Telescope Simulator"
    config["mount_control_setup"] = "equatorial"
path.write_text(json.dumps(config, indent=2) + "\n")
PY

env_vars=(HOME="$home" PIFINDER_USE_FAKE_SYS_UTILS=1)
if [ "$mount" = 1 ]; then
    echo "Building the INDI package of the device (nix build .#indi)..."
    indi="$(nix build --no-link --print-out-paths "$repo#indi")"
    mkdir -p "$home/indi"
    fifo="$home/indi/fifo"
    rm -f -- "$fifo" "$home/indi/running-driver"
    mkfifo "$fifo"
    # indiserver starts the driver by name, so the drivers must be on PATH.
    PATH="$indi/bin:$PATH" "$indi/bin/indiserver" -v -f "$fifo" \
        >"$home/indi/indiserver.log" 2>&1 &
    indiserver_pid=$!
    env_vars+=(INDI_FIFO="$fifo" INDI_DATA_DIR="$indi/share/indi")
    echo "indiserver runs (log: $home/indi/indiserver.log)."
fi

cat <<EOF
Test home: $home
Web page:  http://localhost:8080/dev/skysim (password solveit)
Log:       $home/PiFinder_data/pifinder.log
EOF

cd "$repo/python"
cmd=(python -m PiFinder.main -fh --camera debug --keyboard none --display headless)
if [ "${#args[@]}" -gt 0 ]; then
    cmd+=("${args[@]}")
fi
if [ -z "${IN_NIX_SHELL:-}" ]; then
    cmd=(nix develop "$repo#default" -c "${cmd[@]}")
fi

# PiFinder does not stop on Ctrl+C (SIGINT). It runs in a process group of
# its own, and Ctrl+C sends SIGTERM to that group and stops indiserver.
app_pid=""
indiserver_pid="${indiserver_pid:-}"
stop() {
    trap - INT TERM EXIT
    [ -n "$app_pid" ] && kill -TERM -- "-$app_pid" 2>/dev/null || true
    [ -n "$indiserver_pid" ] && kill "$indiserver_pid" 2>/dev/null || true
    wait 2>/dev/null || true
}
trap stop INT TERM EXIT
setsid env "${env_vars[@]}" "${cmd[@]}" &
app_pid=$!
wait "$app_pid" || true
