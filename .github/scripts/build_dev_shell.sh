#!/usr/bin/env bash
# Builds the dev shell of this runner and makes GC roots for it and for the
# flake inputs. The dev shell cache (.github/actions/dev-shell-cache) removes
# all other paths from the Nix store before it saves it; the roots keep what
# the next run needs: the dev shell, and the sources of the flake inputs
# (nixpkgs and others) that an evaluation of flake.nix reads.
#
# The source of this repository gets no root. It is about 600 MB, each commit
# has a different one, and a run with a cache hit does not evaluate flake.nix.
#
# Usage: .github/scripts/build_dev_shell.sh SYSTEM   (from the repository root)
set -euo pipefail

system="$1"
roots="${RUNNER_TEMP:-/tmp}/dev-shell-roots"
mkdir -p "$roots"

# The build downloads from the binary caches and from GitHub. A server that
# does not answer stops it; Nix keeps the paths it has, so a later try
# downloads only the remainder.
tries=3
for try in $(seq "$tries"); do
    if nix build --out-link "$roots/dev-shell" ".#devShells.$system.default"; then
        break
    fi
    if [ "$try" = "$tries" ]; then
        echo "The dev shell build failed $tries times." >&2
        exit 1
    fi
    wait_s=$((try * 30))
    echo "The dev shell build failed (try $try of $tries). The next try starts in $wait_s s." >&2
    sleep "$wait_s"
done
nix flake archive --json . \
    | jq -r '.inputs | .. | objects | .path? // empty' \
    | while read -r path; do
        nix-store --realise --add-root "$roots/input-$(basename "$path")" "$path" >/dev/null
    done
nix develop .#default -c true
