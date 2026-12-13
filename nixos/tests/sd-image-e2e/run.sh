#!/usr/bin/env bash
# First boot of a PiFinder SD image under QEMU raspi4b.
#
#   nixos/tests/sd-image-e2e/run.sh <image.img.zst | image.img> [full]
#
# The image goes on a 16 GB card. U-Boot from the FAT partition must read
# extlinux.conf from the btrfs root. Then QEMU boots the default entry until
# the first run of pifinder-packs ends. The test checks that:
#   - the system reaches the login prompts and starts pifinder.service
#   - the root grows to fill the card
#   - the store paths of the image are registered
#   - current-build.json names the image system
# With "full", it also checks the data packs of the full image (ADR 0040):
# each pack of the selection has its profile, its store path is valid and
# has files, and pifinder-packs does not download it again.
#
# U-Boot, the device trees and the console are as in
# nixos/tests/migration-e2e/run.sh: see the header of that script.
#
# Needs: sudo, about 40 GB free.
# Work files: $SD_IMAGE_E2E_DIR (default /var/tmp/pifinder-sd-image-e2e).
#
# Host safety: the script re-runs itself in a private mount namespace, so no
# mount it makes is visible on the host. Never bind host /dev, /proc or /sys.
set -euo pipefail

if [ -z "${SD_IMAGE_E2E_NS:-}" ]; then
  exec sudo unshare --mount --propagation private -- \
    sudo -u "$(id -un)" SD_IMAGE_E2E_NS=1 SD_IMAGE_E2E_DIR="${SD_IMAGE_E2E_DIR:-}" \
    MIGRATION_E2E_QEMU="${MIGRATION_E2E_QEMU:-}" \
    PATH="$PATH" NIX_PATH="${NIX_PATH:-}" bash "$0" "$@"
fi

IMAGE=$(readlink -f "$1")
FULL=${2:-}
DIR=${SD_IMAGE_E2E_DIR:-/var/tmp/pifinder-sd-image-e2e}
CARD=$DIR/card.img
MNT=$DIR/mnt
mkdir -p "$DIR" "$MNT"

tool() { echo "$(nix build --no-link --print-out-paths "nixpkgs#$1")/bin/$2"; }
QEMU=${MIGRATION_E2E_QEMU:-$(tool qemu qemu-system-aarch64)}
FDTPUT=$(tool dtc fdtput)
FDTGET=$(tool dtc fdtget)
ZSTD=$(tool zstd.bin zstd)

log() { echo "[sd-e2e $(date +%T)] $*"; }
die() { log "FAIL: $*"; exit 1; }

part_offset() { sfdisk -J "$CARD" | jq -r ".partitiontable.partitions[$(($1 - 1))].start * 512"; }
part_size() { sfdisk -J "$CARD" | jq -r ".partitiontable.partitions[$(($1 - 1))].size * 512"; }

LOOPS=()
mount_part() { # <part> <dir> [fstype]
  local loop
  loop=$(sudo losetup -f --show -o "$(part_offset "$1")" --sizelimit "$(part_size "$1")" "$CARD")
  LOOPS+=("$loop")
  sudo mkdir -p "$2"
  sudo mount ${3:+-t "$3"} "$loop" "$2"
}
cleanup() {
  for m in "$MNT"/boot "$MNT"/root; do
    mountpoint -q "$m" 2>/dev/null && sudo umount "$m"
  done
  sync
  for l in "${LOOPS[@]:-}"; do [ -n "$l" ] && sudo losetup -d "$l" 2>/dev/null; done
  LOOPS=()
}
trap cleanup EXIT

# Swap the mmc0 and mmc1 aliases and turn off SPI0 (see migration-e2e).
patch_dtb() { # <in> <out>
  local mmc0 mmc1
  cp "$1" "$2"; chmod u+w "$2"
  mmc0=$("$FDTGET" -t s "$2" /aliases mmc0)
  mmc1=$("$FDTGET" -t s "$2" /aliases mmc1)
  "$FDTPUT" -t s "$2" /aliases mmc0 "$mmc1"
  "$FDTPUT" -t s "$2" /aliases mmc1 "$mmc0"
  if "$FDTGET" "$2" /soc/spi@7e204000 status >/dev/null 2>&1; then
    "$FDTPUT" -t s "$2" /soc/spi@7e204000 status disabled
  fi
}

qemu_run() { # <log> <timeout-s> <stop-text> <qemu args...>
  local logf=$1 limit=$2 stop=$3 pid waited=0; shift 3
  log "QEMU: $* (log $logf, limit ${limit}s)"
  : > "$logf"
  "$QEMU" -machine raspi4b -m 2G -no-reboot -nographic \
    -serial "file:$logf" -monitor none -display none \
    -drive "format=raw,file=$CARD,if=sd" "$@" >/dev/null 2>&1 &
  pid=$!
  while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt "$limit" ]; do
    if [ -n "$stop" ] && grep -aq "$stop" "$logf"; then
      sleep 60  # btrfs writes its changes to the card every 30 s
      break
    fi
    sleep 10; waited=$((waited + 10))
  done
  kill "$pid" 2>/dev/null || true
  sleep 15
  kill -9 "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
}

# --------------------------------------------------------------------------
log "card: $IMAGE on a 16 GB card"
case $IMAGE in
  *.zst) "$ZSTD" -d -f "$IMAGE" -o "$CARD" ;;
  *) cp --reflink=auto "$IMAGE" "$CARD" ;;
esac
# A copy from the store keeps its read-only mode.
chmod u+w "$CARD"
IMAGE_BYTES=$(stat -c%s "$CARD")
truncate -s 16G "$CARD"
ROOT_BEFORE=$(part_size 2)

mount_part 1 "$MNT/boot" vfat
sudo cp "$MNT/boot/u-boot-rpi4.bin" "$DIR/u-boot.bin"
sudo cp "$MNT/boot/bcm2711-rpi-4-b.dtb" "$DIR/fw.dtb"
sudo chown "$(id -u)" "$DIR/u-boot.bin" "$DIR/fw.dtb"
cleanup
patch_dtb "$DIR/fw.dtb" "$DIR/uboot.dtb"

log "uboot: U-Boot reads extlinux.conf from btrfs and starts the kernel"
qemu_run "$DIR/uboot.log" 300 "Starting kernel" -kernel "$DIR/u-boot.bin" -dtb "$DIR/uboot.dtb"
grep -aq "Retrieving file: /boot/extlinux/extlinux.conf" "$DIR/uboot.log" || die "U-Boot did not read extlinux.conf"
grep -aq "Starting kernel" "$DIR/uboot.log" || die "U-Boot did not start the kernel"

# --------------------------------------------------------------------------
mount_part 2 "$MNT/root" btrfs
conf=$MNT/root/boot/extlinux/extlinux.conf
default=$(sudo awk '$1 == "DEFAULT" {print $2}' "$conf")
entry() { sudo awk -v l="$default" -v k="$1" '$1 == "LABEL" {on = ($2 == l)} on && $1 == k {sub(/^[ \t]*[A-Z]+[ \t]+/, ""); print; exit}' "$conf"; }
linux=$(entry LINUX); initrd=$(entry INITRD); append=$(entry APPEND); fdtdir=$(entry FDTDIR)
sudo cp "$MNT/root/boot/extlinux/$linux" "$DIR/entry-Image"
sudo cp "$MNT/root/boot/extlinux/$initrd" "$DIR/entry-initrd"
sudo cp "$MNT/root/boot/extlinux/$fdtdir/broadcom/bcm2711-rpi-4-b.dtb" "$DIR/entry-orig.dtb"
sudo chown "$(id -u)" "$DIR"/entry-*
sudo cat "$MNT/root/var/lib/pifinder/current-build.json" | tee "$DIR/current-build.json"
cleanup
patch_dtb "$DIR/entry-orig.dtb" "$DIR/entry.dtb"

log "boot: entry $default until pifinder-packs ends"
qemu_run "$DIR/boot.log" 3600 \
  "pifinder-packs.service: Deactivated successfully\|pifinder-packs.service: Failed" \
  -kernel "$DIR/entry-Image" -initrd "$DIR/entry-initrd" -dtb "$DIR/entry.dtb" \
  -append "$append console=ttyAMA1,115200 systemd.journald.forward_to_console=1"
sed 's/\x1b\[[0-9;]*[a-zA-Z]//g; s/\r/\n/g' "$DIR/boot.log" > "$DIR/boot-serial.txt"
grep -a "pack_service\|pifinder-packs\|grow-root\|register-nix-paths" "$DIR/boot-serial.txt" | tail -40 | tee "$DIR/packs-service.txt"
grep -aq "Reached target Login Prompts" "$DIR/boot-serial.txt" || die "the system did not reach the login prompts"
grep -aq "Starting PiFinder" "$DIR/boot-serial.txt" || die "the system did not start pifinder.service"
grep -aq "pifinder-packs.service: Deactivated successfully\|pifinder-packs.service: Failed" "$DIR/boot-serial.txt" \
  || die "pifinder-packs did not run"

# --------------------------------------------------------------------------
ROOT_AFTER=$(part_size 2)
log "root partition: $ROOT_BEFORE -> $ROOT_AFTER bytes (image $IMAGE_BYTES bytes)"
[ "$ROOT_AFTER" -gt $((ROOT_BEFORE + 8 * 1024 * 1024 * 1024)) ] || die "the root partition did not grow"

R=$MNT/root
mount_part 2 "$R" btrfs
sudo btrfs filesystem show "$R" | tee "$DIR/btrfs-show.txt"
[ ! -e "$R/nix-path-registration" ] || die "the store paths were not registered"
SYSTEM=$(jq -r .store_path "$DIR/current-build.json")
STORE="local?root=$R"
sudo nix path-info --store "$STORE" "$SYSTEM" >/dev/null || die "the system $SYSTEM is not valid"
[ "$(sudo readlink -f "$R/nix/var/nix/profiles/system" | sed "s|^$R||")" = "$SYSTEM" ] \
  || die "the system profile is not $SYSTEM"

# The first boot made a name and a passphrase for the access point.
[ ! -e "$R/var/lib/pifinder/ap-provision" ] || die "the access point has no random name and passphrase"
sudo grep -Eqx '([a-z2-9]{4}-){3}[a-z2-9]{4}' "$R/var/lib/pifinder/ap/passphrase" || die "the access point passphrase is wrong"
sudo grep -Eqx 'PiFinder-[A-Z2-9]{5}' "$R/home/pifinder/PiFinder_data/ap_name" || die "the access point name is wrong"
# And a password for the pifinder user.
[ ! -e "$R/var/lib/pifinder/password-provision" ] || die "the pifinder user has no random password"
sudo grep -Eqx '([a-z2-9]{4}-){2}[a-z2-9]{4}' "$R/var/lib/pifinder/login/password" || die "the pifinder password is wrong"

if [ "$FULL" = full ]; then
  PACK_LIST=$SYSTEM/etc/pifinder/packs.json
  [ -e "$PACK_LIST" ] || die "the system has no pack list"
  sudo cat "$R/var/lib/pifinder/pack-selection.json" | tee "$DIR/pack-selection.json"
  for name in $(jq -r '.packs[] | select(.inFullImage) | .name' "$PACK_LIST"); do
    want=$(jq -r --arg n "$name" '.packs[] | select(.name == $n) | .storePath' "$PACK_LIST")
    [ "$(jq -r --arg n "$name" '.[$n]' "$DIR/pack-selection.json")" = true ] || die "$name is not selected"
    have=$(sudo readlink -f "$R/nix/var/nix/profiles/packs/$name" | sed "s|^$R||")
    [ "$have" = "$want" ] || die "the profile of $name is $have, not $want"
    sudo nix path-info --store "$STORE" "$want" >/dev/null || die "$want is not valid"
    files=$(sudo find -L "$R$want" -type f | wc -l)
    log "pack $name: $want, $files files"
    [ "$files" -gt 1000 ] || die "the pack $name has only $files files"
  done
  ! grep -aq "pack_service.*[Dd]ownload.*catalog-images" "$DIR/boot-serial.txt" \
    || die "pifinder-packs downloaded a pack of the full image"
fi
cleanup
log "PASS: the SD image boots${FULL:+ with its data packs}"
