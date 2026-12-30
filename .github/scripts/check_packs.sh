#!/usr/bin/env bash
# Check that the pack cache has each data pack of a build (ADR 0040).
#
# A device downloads a pack and its shards by store path. When the cache does
# not have a path, the device shows "Failed: not in the cache". This script
# gets the paths from the flake and reads their narinfo in the public bucket.
# It builds nothing, uploads nothing and needs no secrets.
#
# Usage: check_packs.sh [FLAKE]
set -euo pipefail

# The same bucket as pifinder.packCache in nixos/packs.nix.
CACHE_URL="${PACK_CACHE_URL:-https://pifinder-packs.s3.us-west-1.amazonaws.com}"
FLAKE="${1:-.}"

# One line per path: the pack name and the store path.
paths=$(
  nix eval --option accept-flake-config false --json "${FLAKE}#dataPacks" --apply '
    builtins.mapAttrs (_: pack:
      map (path: path.outPath) ([ pack ] ++ builtins.attrValues pack.shards))
  ' | jq -r 'to_entries[] | .key as $pack | .value[] | "\($pack) \(.)"'
)
if [ -z "$paths" ]; then
  echo "::error::The flake has no data packs"
  exit 1
fi

# Prints "<HTTP code> <pack> <path>". The code is 000 when there is no answer.
probe() {
  local name code
  name=$(basename "$2")
  code=$(curl -s -o /dev/null -w '%{http_code}' --retry 3 --retry-connrefused \
    --max-time 30 "${CACHE_URL}/${name%%-*}.narinfo") || true
  echo "${code} $1 $2"
}
export -f probe
export CACHE_URL

# Eight requests at a time. The inner shell expands $1 and $2.
# shellcheck disable=SC2016
results=$(xargs -P 8 -L 1 bash -c 'probe "$1" "$2"' _ <<< "$paths" | sort -k2)
echo "$results"

total=$(wc -l <<< "$paths")
found=$(grep -c '^200 ' <<< "$results" || true)
missing=$(grep -c '^404 ' <<< "$results" || true)
unknown=$((total - found - missing))

if [ "$missing" -gt 0 ]; then
  echo "::error::${missing} data pack paths are not in the pack cache, so a" \
    "device cannot download them. If this change is not about a pack, the" \
    "pack path changed by mistake: see nixpkgs-packs in flake.nix. If it" \
    "changes a pack, run \"Upload data packs\" (nixos/DATA-PACKS.md)."
  exit 1
fi
if [ "$unknown" -gt 0 ]; then
  echo "::error::The pack cache did not answer for ${unknown} paths. Run the job again."
  exit 1
fi
echo "All ${total} data pack paths are in the pack cache."
