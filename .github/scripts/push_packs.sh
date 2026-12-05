#!/usr/bin/env bash
# Build and push the data packs (ADR 0040) when the caches do not have them.
#
# A pack is not in any system closure, so the system push does not carry it.
# A pack can be gigabytes, so a run checks the narinfo of each pack in both
# caches first, and builds and pushes it only when neither has it. The build
# fetches only the shards that are missing. The packs are the flake output
# `dataPacks`.
#
# The shards and the cache are on one small server. A parallel fetch of 40
# shards of 100 MB made it stop responding, so the build fetches one shard at
# a time and the push sends two paths at a time.
#
# Usage:
#   push_packs.sh <attic cache>     e.g. pifinder-release
set -euo pipefail

CACHE="$1"
CACHE_URL="https://cache.pifinder.io"
mapfile -t PACKS < <(nix eval --json .#dataPacks --apply builtins.attrNames | jq -r '.[]')

for pack in "${PACKS[@]}"; do
  attr=".#dataPacks.${pack}"
  out=$(nix eval --raw "${attr}.outPath")
  hash=$(basename "$out" | cut -d- -f1)
  cached=""
  for cache in pifinder-release pifinder; do
    if curl -sf -o /dev/null "${CACHE_URL}/${cache}/${hash}.narinfo"; then
      cached="$cache"
      break
    fi
  done
  if [ -n "$cached" ]; then
    echo "${pack}: ${out} is in ${cached}"
    continue
  fi
  nix build "$attr" -L --no-link --max-jobs 1
  attic push --jobs 2 "pifinder:${CACHE}" "$out"
  echo "${pack}: pushed ${out} to ${CACHE}"
done
