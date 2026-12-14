#!/usr/bin/env bash
# Build the data packs (ADR 0040) and upload them to the pack cache.
#
# The pack cache is a public S3 bucket: a plain binary cache, signed with the
# key pifinder-packs-1. Devices download the packs from the bucket, so no pack
# data goes through cache.pifinder.io. The differ reads the bucket to patch a
# changed shard. delete_packs.sh deletes a pack that we name.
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
#   push_packs.sh --build [FLAKE] [MANIFEST]   build missing packs (no secrets)
#   push_packs.sh --upload [MANIFEST]          sign and copy paths in MANIFEST
#   push_packs.sh [FLAKE]                      build then upload (local use)
#
# In CI, --build runs BEFORE AWS OIDC credentials or PACKS_SIGNING_KEY are
# loaded, with sandbox=true and accept-flake-config=false. --upload never
# evaluates or builds flake code: it only validates store paths and runs
# `nix copy`.
set -euo pipefail

# The same bucket and public key as pifinder.packCache in nixos/packs.nix.
BUCKET="pifinder-packs"
REGION="us-west-1"
CACHE_URL="https://${BUCKET}.s3.${REGION}.amazonaws.com"
PACKS_PUBLIC_KEY="${PACKS_PUBLIC_KEY:-pifinder-packs-1:QFIQKArux7Ht4WPGDhEv38csFiFyvEZs4M3mIJ5Zk6A=}"
NIX_SAFE_OPTS=(
  --option sandbox true
  --option accept-flake-config false
)

build_packs() {
  local flake="$1"
  local manifest="$2"
  : > "$manifest"

  mapfile -t PACKS < <(
    nix eval "${NIX_SAFE_OPTS[@]}" --json "${flake}#dataPacks" \
      --apply builtins.attrNames | jq -r '.[]'
  )

  for pack in "${PACKS[@]}"; do
    if ! [[ "$pack" =~ ^[a-z0-9][a-z0-9-]*$ ]]; then
      echo "invalid pack name: ${pack}" >&2
      exit 1
    fi
    local attr="${flake}#dataPacks.${pack}"
    local out
    out=$(nix eval "${NIX_SAFE_OPTS[@]}" --raw "${attr}.outPath")
    if ! [[ "$out" =~ ^/nix/store/[a-z0-9]{32}-pifinder-[a-z0-9-]+$ ]]; then
      echo "unexpected store path for ${pack}: ${out}" >&2
      exit 1
    fi
    local hash
    hash=$(basename "$out" | cut -d- -f1)
    if curl -sf -o /dev/null "${CACHE_URL}/${hash}.narinfo"; then
      echo "${pack}: ${out} is in ${CACHE_URL}"
      continue
    fi
    nix build "${NIX_SAFE_OPTS[@]}" "$attr" -L --no-link --max-jobs 1 \
      --option extra-substituters "$CACHE_URL" \
      --option extra-trusted-public-keys "$PACKS_PUBLIC_KEY"
    printf '%s\n' "$out" >> "$manifest"
    echo "${pack}: built ${out} (queued for upload)"
  done
}

key=""
tmp_manifest=""
cleanup() {
  rm -f "${key}" "${tmp_manifest}"
}
trap cleanup EXIT

upload_packs() {
  local manifest="$1"
  if [ ! -s "$manifest" ]; then
    echo "no packs to upload"
    return 0
  fi

  key=$(umask 077 && mktemp)
  printf '%s\n' "$PACKS_SIGNING_KEY" > "$key"

  while IFS= read -r out; do
    [ -z "$out" ] && continue
    if ! [[ "$out" =~ ^/nix/store/[a-z0-9]{32}-pifinder-[a-z0-9-]+$ ]]; then
      echo "refusing to upload unexpected store path: ${out}" >&2
      exit 1
    fi
    nix copy \
      --to "s3://${BUCKET}?region=${REGION}&compression=zstd&parallel-compression=true&secret-key=${key}" \
      "$out"
    echo "uploaded ${out} to ${CACHE_URL}"
  done < "$manifest"
}

case "${1:-}" in
  --build)
    build_packs "${2:-.}" "${3:-.packs-to-upload.txt}"
    ;;
  --upload)
    upload_packs "${2:-.packs-to-upload.txt}"
    ;;
  *)
    tmp_manifest=$(mktemp)
    build_packs "${1:-.}" "$tmp_manifest"
    upload_packs "$tmp_manifest"
    ;;
esac
