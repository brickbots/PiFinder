#!/usr/bin/env bash
# Delete data packs from the pack cache (ADR 0040).
#
# Use it only for test packs, before a release uses them. A device of a
# released system downloads its pack from the bucket, so a pack of a release
# must stay.
#
# You give the packs to delete, as store paths or as their 32-character
# hashes. The script deletes the narinfo and the NAR file of each pack. It
# also deletes each shard of the pack that no other pack in the bucket uses.
# It never deletes a shard that another pack uses, and never deletes other
# objects, such as nix-cache-info.
#
# A pack is a narinfo whose name starts with "pifinder-". A shard is a path
# that a pack references.
#
# Usage:
#   delete_packs.sh --plan DELETE_LIST [PACK...]   list the objects to delete
#   delete_packs.sh --delete DELETE_LIST           delete the listed objects
#
# --plan reads only the public bucket and needs no credentials. Without a
# PACK it only lists the packs in the bucket. --delete needs AWS credentials
# with s3:DeleteObject on the bucket, and accepts only narinfo and NAR names.
set -euo pipefail

# The same bucket as pifinder.packCache in nixos/packs.nix.
BUCKET="pifinder-packs"
REGION="us-west-1"
CACHE_URL="https://${BUCKET}.s3.${REGION}.amazonaws.com"
KEY_RE='^([0-9a-z]{32}\.narinfo|nar/[0-9a-z]{52}\.nar(\.[a-z0-9]+)?)$'

summary() {
  echo "$*"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    echo "$*" >> "$GITHUB_STEP_SUMMARY"
  fi
}

# Each object name in the bucket. The bucket is public, so the list needs no
# credentials.
list_bucket() {
  local token="" page
  while :; do
    if [ -z "$token" ]; then
      page=$(curl -sfS -G "${CACHE_URL}/" --data-urlencode list-type=2)
    else
      page=$(curl -sfS -G "${CACHE_URL}/" --data-urlencode list-type=2 \
        --data-urlencode "continuation-token=${token}")
    fi
    echo "$page" | grep -oP '(?<=<Key>)[^<]+' || true
    token=$(echo "$page" | grep -oP '(?<=<NextContinuationToken>)[^<]+' || true)
    [ -n "$token" ] || break
  done
}

plan() {
  local out="$1"
  shift
  local work
  work=$(mktemp -d)
  trap 'rm -rf "$work"' RETURN

  # The packs to delete, as hashes.
  local arg hash
  : > "$work/targets"
  for arg in "$@"; do
    hash=$(basename "$arg")
    hash="${hash%%-*}"
    if ! [[ "$hash" =~ ^[0-9a-z]{32}$ ]]; then
      echo "not a store path or hash: ${arg}" >&2
      exit 1
    fi
    echo "$hash" >> "$work/targets"
  done

  # One line for each narinfo: "<hash> <name> <NAR file> <reference hashes>".
  : > "$work/paths"
  local key info name url refs
  while read -r key; do
    [[ "$key" =~ ^[0-9a-z]{32}\.narinfo$ ]] || continue
    hash="${key%.narinfo}"
    info=$(curl -sfS "${CACHE_URL}/${key}")
    name=$(echo "$info" | sed -n 's|^StorePath: /nix/store/[0-9a-z]\{32\}-||p')
    url=$(echo "$info" | sed -n 's/^URL: //p')
    refs=$(echo "$info" | sed -n 's/^References: //p' | tr ' ' '\n' \
      | sed -n 's/^\([0-9a-z]\{32\}\)-.*/\1/p' | grep -vx "$hash" | tr '\n' ' ' || true)
    echo "$hash $name $url $refs" >> "$work/paths"
  done < <(list_bucket)

  local packs
  packs=$(awk '$2 ~ /^pifinder-/' "$work/paths")
  summary "Packs in the bucket:"
  summary ""
  summary '```'
  while read -r hash name _; do
    [ -n "$hash" ] && summary "/nix/store/${hash}-${name}"
  done <<< "$packs"
  summary '```'

  : > "$out"
  if ! [ -s "$work/targets" ]; then
    return
  fi
  while read -r hash; do
    if ! awk -v h="$hash" '$1 == h { found = 1 } END { exit !found }' <<< "$packs"; then
      echo "not a pack in the bucket: ${hash}" >&2
      exit 1
    fi
  done < "$work/targets"

  # The shards that the other packs use stay.
  awk 'NR == FNR { del[$1] = 1; next }
       $2 ~ /^pifinder-/ && !($1 in del) { for (i = 4; i <= NF; i++) print $i }' \
    "$work/targets" "$work/paths" | sort -u > "$work/used"

  # Each pack to delete and each shard of it that no other pack uses.
  awk 'NR == FNR { del[$1] = 1; next }
       ($1 in del) { print $1; for (i = 4; i <= NF; i++) print $i }' \
    "$work/targets" "$work/paths" | sort -u | comm -23 - "$work/used" > "$work/gone"

  # Delete the narinfos first, so that no narinfo points to a deleted NAR.
  awk 'NR == FNR { gone[$1] = 1; next } ($1 in gone) { print $1 ".narinfo" }' \
    "$work/gone" "$work/paths" >> "$out"
  awk 'NR == FNR { gone[$1] = 1; next } ($1 in gone) && $3 != "" { print $3 }' \
    "$work/gone" "$work/paths" >> "$out"

  summary ""
  summary "To delete: $(wc -l < "$work/gone") paths, $(wc -l < "$out") objects."
  summary ""
  summary '```'
  while read -r key; do summary "$key"; done < "$out"
  summary '```'
}

delete_objects() {
  local list="$1" key
  while read -r key; do
    if ! [[ "$key" =~ $KEY_RE ]]; then
      echo "invalid object name: ${key}" >&2
      exit 1
    fi
  done < "$list"
  while read -r key; do
    aws s3api delete-object --region "$REGION" --bucket "$BUCKET" --key "$key" > /dev/null
    echo "deleted ${key}"
  done < "$list"
}

case "${1:-}" in
  --plan)
    shift
    out="${1:?usage: delete_packs.sh --plan DELETE_LIST [PACK...]}"
    shift
    plan "$out" "$@"
    ;;
  --delete)
    delete_objects "${2:?usage: delete_packs.sh --delete DELETE_LIST}"
    ;;
  *)
    echo "usage: delete_packs.sh --plan DELETE_LIST [PACK...] | --delete DELETE_LIST" >&2
    exit 1
    ;;
esac
