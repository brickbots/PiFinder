#!/usr/bin/env bash
# Build the data packs (ADR 0040) and upload them to the pack cache.
#
# The pack cache is a public S3 bucket: a plain binary cache, signed with the
# key pifinder-packs-1. Devices download the packs from the bucket, so no pack
# data goes through cache.pifinder.io. The differ reads the bucket to patch a
# changed shard. The bucket keeps each upload for ever.
#
# A pack is not in any system closure, so the system push does not carry it.
# A pack can be gigabytes, so a run checks the narinfo of each pack in the
# bucket first, and builds and uploads it only when the bucket does not have
# it. The build gets the shards that the bucket has from the bucket. It
# fetches the other shards from files.pifinder.eu, one at a time, because a
# parallel fetch of 40 shards of 100 MB made that server stop responding.
# `nix copy` uploads only the paths that the bucket does not have.
#
# Environment:
#   AWS credentials     write access to the bucket. In CI, these are the
#                       short-lived credentials of the OIDC role that
#                       aws-actions/configure-aws-credentials sets.
#   PACKS_SIGNING_KEY   the secret key pifinder-packs-1
#
# Usage:
#   push_packs.sh [FLAKE]
#
# FLAKE is the folder of the flake with the packs, the current folder by
# default. The flake is evaluated in pure mode and the packs build in the
# sandbox, so code in FLAKE cannot read the keys.
set -euo pipefail

FLAKE="${1:-.}"

# The same bucket as pifinder.packCache.url in nixos/packs.nix.
BUCKET="pifinder-packs"
REGION="us-west-1"
CACHE_URL="https://${BUCKET}.s3.${REGION}.amazonaws.com"

key=$(mktemp)
trap 'rm -f "$key"' EXIT
printf '%s\n' "$PACKS_SIGNING_KEY" > "$key"
public_key=$(nix key convert-secret-to-public < "$key")

mapfile -t PACKS < <(nix eval --json "${FLAKE}#dataPacks" --apply builtins.attrNames | jq -r '.[]')

for pack in "${PACKS[@]}"; do
  attr="${FLAKE}#dataPacks.${pack}"
  out=$(nix eval --raw "${attr}.outPath")
  hash=$(basename "$out" | cut -d- -f1)
  if curl -sf -o /dev/null "${CACHE_URL}/${hash}.narinfo"; then
    echo "${pack}: ${out} is in ${CACHE_URL}"
    continue
  fi
  nix build "$attr" -L --no-link --max-jobs 1 \
    --option extra-substituters "$CACHE_URL" \
    --option extra-trusted-public-keys "$public_key"
  nix copy --to "s3://${BUCKET}?region=${REGION}&compression=zstd&secret-key=${key}" "$out"
  echo "${pack}: uploaded ${out} to ${CACHE_URL}"
done
