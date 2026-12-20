#!/usr/bin/env bash
# Builds the dev shell of this runner and makes GC roots for it and for the
# flake inputs. The dev shell cache (.github/actions/dev-shell-cache) trims
# the Nix store before it saves it; the roots keep what the next run needs:
# the dev shell, and the input sources that nix develop reads flake.nix from.
#
# Usage: .github/scripts/build_dev_shell.sh SYSTEM   (from the repository root)
set -euo pipefail

system="$1"
roots="${RUNNER_TEMP:-/tmp}/dev-shell-roots"
mkdir -p "$roots"

nix build --out-link "$roots/dev-shell" ".#devShells.$system.default"
nix flake archive --json . \
    | jq -r '.. | objects | .path? // empty' \
    | while read -r path; do
        nix-store --realise --add-root "$roots/input-$(basename "$path")" "$path" >/dev/null
    done
nix develop .#default -c true
