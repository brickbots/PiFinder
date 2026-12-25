#!/usr/bin/env bash
# End-to-end simulation of the Pi OS 2.6.x -> NixOS migration (ADR 0039).
#
#   nixos/tests/migration-e2e/run.sh <pi-os.img> <pi-os-checkout> [stage]
#
# <pi-os.img>       a released Pi OS image, for example PiFinder_2.6.3.img
# <pi-os-checkout>  a checkout of the Pi OS line with the migration scripts to
#                   test (python/scripts/nixos_migration*.sh)
# [stage]           start at this stage (card, prepare, init, firstboot, full,
#                   packs)
#
# Stages:
#   card       reflink copy of the image, grown to a small 16 GB card
#   prepare    put the migration scripts and the tarball of this flake on the
#              card; run nixos_migration.sh in an aarch64 chroot (network on)
#   init       QEMU raspi4b boots the Pi OS kernel with the migration
#              initramfs; the card is converted to btrfs
#   firstboot  QEMU runs U-Boot from the new FAT partition until it has read
#              extlinux.conf from btrfs and starts the kernel; then QEMU boots
#              the default extlinux entry (the migration system), and first
#              boot switches to the full system
#   full       QEMU boots the new default entry, the full system; the carried
#              settings are in place and the ext2_saved cleanup runs
#   packs      QEMU boots the full system again until the first run of
#              pifinder-packs ends; the kept catalog images of each matching
#              shard are adopted into the store (ADR 0040) and deleted, and
#              the download of the rest fails, because QEMU has no network
#
# MIGRATION_E2E_TARBALL: a migration tarball (file) to test in place of the
# one that prepare builds from this flake, for example the tarball of a
# release. The 2.6.4 migration of a released beta uses that release's tarball.
#
# MIGRATION_E2E_SYSTEM: a full system (store path) to test in place of the
# one that prepare baked. The firstboot stage copies it into the card's store
# and makes it the first-boot target. With card-init.img, a new build needs
# no new two-hour conversion.
#
# QEMU has no display, camera or GPIO. The full stage puts a systemd drop-in
# on the card that starts the PiFinder app with fake hardware (see
# fake_hardware), so the app runs and the boot watchdog confirms the full
# system as on a real device. Snapshots of the card after init and firstboot
# (card-init.img, card-firstboot.img) let a later stage rerun without the
# two-hour conversion.
#
# QEMU raspi4b has no network, so the full system's closure is copied into
# the card's store before first boot, and first boot falls back to the baked
# first-boot target. QEMU puts the SD card on the controller that the Pi 4
# device tree calls mmc1, so the device trees get mmc0 and mmc1 swapped;
# then the card is mmcblk0, as on a real Pi 4. Under QEMU, U-Boot's hand-over
# to the NixOS kernel hangs before the kernel's first output (on a real Pi 4
# it works), so after the U-Boot check QEMU starts the extlinux default entry
# itself, with console=ttyAMA1: a real Pi has the HDMI framebuffer as
# console, QEMU without a display has none, and stage 1 needs one. All these
# changes go to copies; the card holds the real boot entries.
#
# Needs: sudo, nix with aarch64 emulation (binfmt), about 40 GB free.
# Work files: $MIGRATION_E2E_DIR (default /var/tmp/pifinder-migration-e2e).
#
# Host safety: the script re-runs itself in a private mount namespace, so no
# mount it makes is visible on the host, and the prepare chroot is a bwrap
# sandbox with its own /dev and /proc. Never bind host /dev, /proc or /sys.
set -euo pipefail

if [ -z "${MIGRATION_E2E_NS:-}" ]; then
  exec sudo unshare --mount --propagation private -- \
    sudo -u "$(id -un)" MIGRATION_E2E_NS=1 MIGRATION_E2E_DIR="${MIGRATION_E2E_DIR:-}" \
    MIGRATION_E2E_QEMU="${MIGRATION_E2E_QEMU:-}" MIGRATION_E2E_SYSTEM="${MIGRATION_E2E_SYSTEM:-}" \
    MIGRATION_E2E_TARBALL="${MIGRATION_E2E_TARBALL:+$(readlink -f "$MIGRATION_E2E_TARBALL")}" \
    PATH="$PATH" NIX_PATH="${NIX_PATH:-}" bash "$0" "$@"
fi

PIOS_IMG=$(readlink -f "$1")
PIOS_SRC=$(readlink -f "$2")
START=${3:-card}
HERE=$(cd "$(dirname "$0")" && pwd)
FLAKE=$(cd "$HERE/../../.." && pwd)
DIR=${MIGRATION_E2E_DIR:-/var/tmp/pifinder-migration-e2e}
CARD=$DIR/card.img
MNT=$DIR/mnt
mkdir -p "$DIR" "$MNT"

SUBS="https://cache.pifinder.io/pifinder https://cache.nixos.org"
KEYS="pifinder:8UU/O3oLkaJHHUyqEcPGl+9F1m4MqDca39Ewl49jBmE= cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
nixb() { nix build --no-link --print-out-paths --option extra-substituters "$SUBS" --option extra-trusted-public-keys "$KEYS" "$@"; }
tool() { echo "$(nix build --no-link --print-out-paths "nixpkgs#$1")/bin/$2"; }

# MIGRATION_E2E_QEMU: another qemu-system-aarch64. QEMU 11.1 stops at start
# with "Failed to initialize io_uring" on some hosts. QEMU 10.1 and earlier
# refuse the card, because they need a size that is a power of 2.
QEMU=${MIGRATION_E2E_QEMU:-$(tool qemu qemu-system-aarch64)}
FDTPUT=$(tool dtc fdtput)
FDTGET=$(tool dtc fdtget)

log() { echo "[e2e $(date +%T)] $*"; }
die() { log "FAIL: $*"; exit 1; }

stage_index() {
  case $1 in card) echo 1 ;; prepare) echo 2 ;; init) echo 3 ;; firstboot) echo 4 ;; full) echo 5 ;; packs) echo 6 ;; *) die "unknown stage $1" ;; esac
}
run_stage() { [ "$(stage_index "$1")" -ge "$(stage_index "$START")" ]; }

# Partition offsets of the card, in bytes.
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
  # Only the card partitions are mounted, and only in this namespace.
  for m in "$MNT"/chroot/boot "$MNT"/chroot "$MNT"/boot "$MNT"/root; do
    mountpoint -q "$m" 2>/dev/null && sudo umount "$m"
  done
  # QEMU reads the card file next. Without a sync it can read the FAT before
  # the last writes of the unmount (seen: "Volume was not properly
  # unmounted" and a missing migration flag).
  sync
  for l in "${LOOPS[@]:-}"; do [ -n "$l" ] && sudo losetup -d "$l" 2>/dev/null; done
  LOOPS=()
}
trap cleanup EXIT

# Swap the mmc0 and mmc1 aliases of a Pi 4 device tree (see header).
patch_dtb() { # <in> <out>
  local mmc0 mmc1
  cp "$1" "$2"; chmod u+w "$2"
  mmc0=$("$FDTGET" -t s "$2" /aliases mmc0)
  mmc1=$("$FDTGET" -t s "$2" /aliases mmc1)
  "$FDTPUT" -t s "$2" /aliases mmc0 "$mmc1"
  "$FDTPUT" -t s "$2" /aliases mmc1 "$mmc0"
  # QEMU emulates the SPI0 controller, but no display answers: the kernel
  # driver then waits for ever inside boot-splash ("soft lockup"), and the
  # watchdog, which calls boot-splash, never ends. Without SPI0 there is no
  # /dev/spidev0.0 and boot-splash stops at once, as with no display.
  if "$FDTGET" "$2" /soc/spi@7e204000 status >/dev/null 2>&1; then
    "$FDTPUT" -t s "$2" /soc/spi@7e204000 status disabled
  fi
}

# Run QEMU raspi4b until the guest reboots or powers off (-no-reboot), until
# the serial log shows <stop-text> (empty: no text), or until the timeout.
# The serial console goes to <log>.
qemu_run() { # <log> <timeout-s> <stop-text> <qemu args...>
  local logf=$1 limit=$2 stop=$3 pid waited=0; shift 3
  log "QEMU: $* (log $logf, limit ${limit}s)"
  : > "$logf"
  "$QEMU" -machine raspi4b -m 2G -no-reboot -nographic \
    -serial "file:$logf" -monitor none -display none \
    -drive "format=raw,file=$CARD,if=sd" "$@" >/dev/null 2>&1 &
  pid=$!
  while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt "$limit" ]; do
    if [ -n "$stop" ] && grep -q "$stop" "$logf"; then
      sleep 60  # btrfs writes its changes to the card every 30 s
      break
    fi
    sleep 10; waited=$((waited + 10))
  done
  kill "$pid" 2>/dev/null || true
  sleep 15
  kill -9 "$pid" 2>/dev/null || true  # QEMU can ignore SIGTERM
  wait "$pid" 2>/dev/null || true
}

# Copy the default extlinux entry from the card (kernel, initrd, device tree,
# kernel line) to $DIR/entry-* and start it in QEMU (see header).
# [kernel-args] go after the kernel line of the entry.
boot_default_entry() { # <log> <timeout-s> [stop-text] [kernel-args]
  local conf default label linux initrd append fdtdir
  mount_part 2 "$MNT/root" btrfs
  conf=$MNT/root/boot/extlinux/extlinux.conf
  default=$(sudo awk '$1 == "DEFAULT" {print $2}' "$conf")
  entry() { sudo awk -v l="$default" -v k="$1" '$1 == "LABEL" {on = ($2 == l)} on && $1 == k {sub(/^[ \t]*[A-Z]+[ \t]+/, ""); print; exit}' "$conf"; }
  linux=$(entry LINUX); initrd=$(entry INITRD); append=$(entry APPEND); fdtdir=$(entry FDTDIR)
  label=$default
  log "boot entry $label: ${append%% *}"
  sudo cp "$MNT/root/boot/extlinux/$linux" "$DIR/entry-Image"
  sudo cp "$MNT/root/boot/extlinux/$initrd" "$DIR/entry-initrd"
  sudo cp "$MNT/root/boot/extlinux/$fdtdir/broadcom/bcm2711-rpi-4-b.dtb" "$DIR/entry-orig.dtb"
  sudo chown "$(id -u)" "$DIR"/entry-*
  cleanup
  patch_dtb "$DIR/entry-orig.dtb" "$DIR/entry.dtb"
  qemu_run "$1" "$2" "${3:-}" -kernel "$DIR/entry-Image" -initrd "$DIR/entry-initrd" \
    -dtb "$DIR/entry.dtb" -append "$append console=ttyAMA1,115200${4:+ $4}"
}

# Make pifinder.service of the full system on the mounted card start the app
# with fake hardware. The system in the Nix store does not change: systemd
# also reads drop-ins from /etc/systemd/system.control, which NixOS leaves
# alone. The Python environment is the one of the system's own start script.
fake_hardware() { # <root> <system>
  local start python dropin=$1/etc/systemd/system.control/pifinder.service.d
  start=$(sudo sed -n 's/^ExecStart=//p' "$1$2/etc/systemd/system/pifinder.service")
  python=$(sudo sed -n 's/^exec \(.*\) -m PiFinder\.main$/\1/p' "$1$start")
  [ -n "$python" ] || die "no start command of the app in $start"
  sudo mkdir -p "$dropin"
  printf '[Service]\nExecStart=\nExecStart=%s\n' \
    "$python -m PiFinder.main -fh --camera debug --keyboard none --display headless" \
    | sudo tee "$dropin/fake-hardware.conf" >/dev/null
}

# An init that keeps its state on the card continues after a power loss
# (Pi OS 2.6.5 and later). The init of 2.6.4 has no such state.
RESUMES=0
if grep -q migration-state "$PIOS_SRC/python/scripts/nixos_migration_init.sh"; then RESUMES=1; fi

# --------------------------------------------------------------------------
if run_stage card; then
  # A card sold as 16 GB has at most 16 * 10^9 bytes, and many have fewer.
  # The pre-flight check is a stand-in here (see prepare). On a device, a
  # stock 2.6.3 image has the 4 GiB of free space that the check needs from
  # about 15.13 * 10^9 bytes. The test card is 15.2 * 10^9 bytes, near that
  # limit. QEMU 10.2 and later need a multiple of 512 KiB.
  CARD_BYTES=$((28992 * 524288))
  log "card: copy $PIOS_IMG and grow it to $CARD_BYTES bytes"
  cp --reflink=auto "$PIOS_IMG" "$CARD"
  truncate -s "$CARD_BYTES" "$CARD"
fi

# --------------------------------------------------------------------------
if run_stage prepare; then
  log "prepare: build the migration tarball and the full system"
  if [ -n "${MIGRATION_E2E_TARBALL:-}" ]; then
    TARBALL=$MIGRATION_E2E_TARBALL
    log "prepare: tarball $TARBALL"
  else
    TARBALL=$(nixb "$FLAKE#packages.aarch64-linux.migration-tarball")/pifinder-migration.tar.zst
  fi
  SHA=$(sha256sum "$TARBALL" | cut -d' ' -f1)

  mount_part 2 "$MNT/chroot" ext4
  mount_part 1 "$MNT/chroot/boot" vfat
  R=$MNT/chroot
  KVER=""
  for k in "$R"/lib/modules/*-v8*; do KVER=$(basename "$k"); break; done
  log "prepare: Pi OS kernel $KVER"

  # The migration scripts under test.
  sudo cp "$PIOS_SRC"/python/scripts/nixos_migration.sh "$PIOS_SRC"/python/scripts/nixos_migration_init.sh "$R/home/pifinder/PiFinder/python/scripts/"
  # The WiFi converter and the modules that it imports. A source tree of
  # release 2.6.4 has the converter only.
  for module in nixos_migration_wifi.py pios_wifi.py wifi_spec.py; do
    [ -f "$PIOS_SRC/python/PiFinder/$module" ] || continue
    sudo cp "$PIOS_SRC/python/PiFinder/$module" "$R/home/pifinder/PiFinder/python/PiFinder/"
  done
  sudo cp "$TARBALL" "$R/home/pifinder/pifinder-nixos-migration.tar.zst"
  # A user who renamed the access point: the migration must carry the name.
  sudo sed -i 's/^ssid=.*/ssid=PiFinderE2E/' "$R/etc/hostapd/hostapd.conf"
  # A hidden network with '#', ';' and '\' in its name and password, as the
  # PiFinder web page writes it. The 2.6.4 converter cuts both at the '#';
  # pifinder-wifi-repair in the migration system must write them again.
  printf '\nnetwork={\n\tssid="E2E#Home"\n\tpsk="Sterren#2024;x\\y"\n\tscan_ssid=1\n\tkey_mgmt=WPA-PSK\n}\n' \
    | sudo tee -a "$R/etc/wpa_supplicant/wpa_supplicant.conf" >/dev/null
  sudo cat "$R/etc/hostname" | tee "$DIR/hostname.expected" >/dev/null
  # Login credentials the migration must carry over.
  sudo awk -F: '$1 == "pifinder" {print $2}' "$R/etc/shadow" | tee "$DIR/password-hash.expected" >/dev/null
  sudo cat "$R/etc/ssh/ssh_host_ed25519_key.pub" | tee "$DIR/hostkey.expected" >/dev/null
  sudo install -d -o 1000 -g 1000 -m 700 "$R/home/pifinder/.ssh"
  echo "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIE2eTestKeyForTheMigrationSimulation0000 e2e" \
    | sudo tee -a "$R/home/pifinder/.ssh/authorized_keys" >/dev/null

  # Simulation stand-ins, removed again below: the pre-flight check needs a
  # real Pi (model, SD device, WiFi mode); uname must name the Pi OS kernel;
  # reboot must not reach the host.
  sudo cp "$R/home/pifinder/PiFinder/python/scripts/nixos_migration_calc.py" "$DIR/calc.py.orig" 2>/dev/null || true
  printf 'import json\nprint(json.dumps({"all_ok": True}))\n' | sudo tee "$R/home/pifinder/PiFinder/python/scripts/nixos_migration_calc.py" >/dev/null
  printf '#!/bin/sh\n[ "$1" = -r ] && echo %s && exit 0\nexec /bin/uname "$@"\n' "$KVER" | sudo tee "$R/usr/local/bin/uname" >/dev/null
  printf '#!/bin/sh\necho "reboot (simulated)"\n' | sudo tee "$R/usr/local/sbin/reboot" >/dev/null
  sudo chmod +x "$R/usr/local/bin/uname" "$R/usr/local/sbin/reboot"

  # bwrap sandbox: own /dev, /proc and /tmp; the aarch64 emulator is
  # registered without the F flag, so the sandbox needs the host's
  # /run/binfmt link and the store it points into, both read-only.
  BWRAP=$(tool bubblewrap bwrap)
  sudo mkdir -p "$R/run/binfmt" "$R/nix/store"
  log "prepare: run nixos_migration.sh in a bwrap sandbox"
  sudo "$BWRAP" --bind "$R" / --bind "$R/boot" /boot \
    --dev /dev --proc /proc --perms 1777 --tmpfs /tmp \
    --ro-bind /nix/store /nix/store --ro-bind /run/binfmt /run/binfmt \
    --ro-bind /etc/resolv.conf /etc/resolv.conf \
    --unshare-pid --die-with-parent \
    /usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root \
    bash /home/pifinder/PiFinder/python/scripts/nixos_migration.sh \
    "file:///e2e-no-download" "$SHA" /tmp/nixos_migration_progress DisplaySSD1351 128x128 \
    | tee "$DIR/prepare.log" || true
  grep -q '"Rebooting in 5s..."\|Migration staged' "$DIR/prepare.log" || die "nixos_migration.sh did not stage the migration"

  sudo rmdir "$R/run/binfmt" "$R/nix/store" "$R/nix"
  sudo rm -f "$R/usr/local/bin/uname" "$R/usr/local/sbin/reboot"
  [ -f "$DIR/calc.py.orig" ] && sudo cp "$DIR/calc.py.orig" "$R/home/pifinder/PiFinder/python/scripts/nixos_migration_calc.py"
  [ -f "$R/boot/initramfs-migration.gz" ] || die "no initramfs-migration.gz on the boot partition"
  grep -q '^initramfs initramfs-migration.gz' "$R/boot/config.txt" || die "config.txt has no initramfs line"
  cp "$R/boot/kernel8.img" "$R/boot/bcm2711-rpi-4-b.dtb" "$R/boot/initramfs-migration.gz" "$DIR/"
  cleanup
  patch_dtb "$DIR/bcm2711-rpi-4-b.dtb" "$DIR/pios.dtb"
fi

# --------------------------------------------------------------------------
if run_stage init; then
  INIT_ARGS=(-kernel "$DIR/kernel8.img" -dtb "$DIR/pios.dtb"
    -initrd "$DIR/initramfs-migration.gz" -append "console=ttyAMA0,115200")
  # Stop QEMU while the init extracts the tarball, then start it again.
  if [ "$RESUMES" = 1 ]; then
    log "init: boot the migration initramfs, power loss in the extraction"
    qemu_run "$DIR/init-power-loss.log" 10800 "Installing NixOS" "${INIT_ARGS[@]}"
    grep -q "Installing NixOS" "$DIR/init-power-loss.log" || { tail -30 "$DIR/init-power-loss.log"; die "migration init did not reach the extraction"; }
    ! grep -q "Rebooting into NixOS" "$DIR/init-power-loss.log" || die "migration init finished before the power loss"
  fi
  log "init: boot the migration initramfs"
  qemu_run "$DIR/init.log" 10800 "" "${INIT_ARGS[@]}"
  grep -q "Rebooting into NixOS" "$DIR/init.log" || { tail -30 "$DIR/init.log"; die "migration init did not finish"; }
  if [ "$RESUMES" = 1 ]; then
    grep -q "Continuing upgrade" "$DIR/init.log" || die "migration init did not continue after the power loss"
  fi

  log "init: check the card"
  [ "$(sudo blkid -o value -s TYPE -p -O "$(part_offset 2)" "$CARD")" = btrfs ] || die "partition 2 is not btrfs"
  [ "$(sudo blkid -o value -s LABEL -p -O "$(part_offset 2)" "$CARD")" = PIFINDER_SD ] || die "partition 2 label is not PIFINDER_SD"
  [ "$(sudo blkid -o value -s LABEL -p -O "$(part_offset 1)" "$CARD")" = FIRMWARE ] || die "partition 1 label is not FIRMWARE"
  mount_part 2 "$MNT/root" btrfs
  sudo btrfs subvolume list "$MNT/root" | tee "$DIR/subvolumes.txt"
  grep -q 'path home/pifinder/PiFinder_data$' "$DIR/subvolumes.txt" || die "no PiFinder_data subvolume"
  IMAGES=$(sudo find "$MNT/root/home/pifinder/PiFinder_data/catalog_images" -type f | wc -l)
  log "init: $IMAGES catalog images kept"
  [ "$IMAGES" -gt 1000 ] || die "catalog images were not kept"
  [ -f "$MNT/root/home/pifinder/PiFinder_data/observations.db" ] || die "observations.db was not kept"
  [ "$(sudo cat "$MNT/root/var/lib/pifinder/camera-type" 2>/dev/null)" = imx462 ] || die "camera-type is not imx462"
  # The Pi OS migration script writes the names to PiFinder_data (2.6.x) or
  # to /var/lib/pifinder. pifinder-names-move moves them at the first boot.
  card_name() { # <name in /var/lib/pifinder> <name in PiFinder_data>
    sudo cat "$MNT/root/var/lib/pifinder/$1" 2>/dev/null ||
      sudo cat "$MNT/root/home/pifinder/PiFinder_data/$2" 2>/dev/null
  }
  [ "$(card_name host/name hostname)" = "$(cat "$DIR/hostname.expected")" ] || die "hostname was not kept"
  [ "$(card_name ap/name ap_name)" = PiFinderE2E ] || die "access point name was not kept"
  [ -f "$MNT/root/boot/extlinux/extlinux.conf" ] || die "no extlinux.conf on the btrfs root"
  [ ! -e "$MNT/root/usr/bin/apt" ] || die "Pi OS files are still there"
  if [ "$RESUMES" = 1 ]; then
    for work in .migration-state .fw-staging .migration.tar.zst rootfs; do
      sudo test ! -e "$MNT/root/$work" || die "the init left /$work on the card"
    done
    sudo test -f "$MNT/root/var/lib/pifinder/migrated-wifi/complete" || die "the Pi OS WiFi files were not kept"
  fi

  # No network in QEMU raspi4b: put the full system in the card's store.
  FULL=$(sudo cat "$MNT/root/var/lib/pifinder/first-boot-target")
  log "init: copy the full system $FULL into the card's store"
  nixb "$FULL" >/dev/null
  sudo nix copy --no-check-sigs --to "local?root=$MNT/root" "$FULL"
  cleanup

  mount_part 1 "$MNT/boot" vfat
  sudo cp "$MNT/boot/u-boot-rpi4.bin" "$DIR/u-boot.bin"
  sudo cp "$MNT/boot/bcm2711-rpi-4-b.dtb" "$DIR/fw.dtb"
  cleanup
  patch_dtb "$DIR/fw.dtb" "$DIR/uboot.dtb"
  cp --reflink=auto "$CARD" "$DIR/card-init.img"
fi

# --------------------------------------------------------------------------
if run_stage firstboot; then
  [ "$START" = firstboot ] && [ -f "$DIR/card-init.img" ] && cp --reflink=auto "$DIR/card-init.img" "$CARD"
  if [ -n "${MIGRATION_E2E_SYSTEM:-}" ]; then
    log "firstboot: first-boot target $MIGRATION_E2E_SYSTEM"
    nixb "$MIGRATION_E2E_SYSTEM" >/dev/null
    mount_part 2 "$MNT/root" btrfs
    sudo nix copy --no-check-sigs --to "local?root=$MNT/root" "$MIGRATION_E2E_SYSTEM"
    echo "$MIGRATION_E2E_SYSTEM" | sudo tee "$MNT/root/var/lib/pifinder/first-boot-target" >/dev/null
    cleanup
  fi
  log "firstboot: U-Boot reads extlinux.conf from btrfs and starts the kernel"
  qemu_run "$DIR/uboot.log" 300 "Starting kernel" -kernel "$DIR/u-boot.bin" -dtb "$DIR/uboot.dtb"
  grep -q "Retrieving file: /boot/extlinux/extlinux.conf" "$DIR/uboot.log" || die "U-Boot did not read extlinux.conf"
  grep -q "Starting kernel" "$DIR/uboot.log" || die "U-Boot did not start the kernel"
  log "firstboot: migration system -> switch to the full system"
  boot_default_entry "$DIR/firstboot.log" 5400
  mount_part 2 "$MNT/root" btrfs
  # The migration system's journal is in RAM; first boot keeps its own log.
  sudo cat "$MNT/root/home/pifinder/PiFinder_data/logs/first-boot.log" 2>/dev/null | tee "$DIR/first-boot.log" >/dev/null || true
  tail -20 "$DIR/first-boot.log"
  grep -q "Rebooting into full PiFinder system" "$DIR/first-boot.log" || die "first boot did not switch to the full system"
  sudo readlink "$MNT/root/nix/var/nix/profiles/system" | tee "$DIR/profile.txt"
  cleanup
  cp --reflink=auto "$CARD" "$DIR/card-firstboot.img"
fi

# --------------------------------------------------------------------------
if run_stage full; then
  [ "$START" = full ] && [ -f "$DIR/card-firstboot.img" ] && cp --reflink=auto "$DIR/card-firstboot.img" "$CARD"
  log "full: start the app with fake hardware (QEMU only, see header)"
  mount_part 2 "$MNT/root" btrfs
  FULL_SYSTEM=$(sudo readlink -f "$MNT/root/nix/var/nix/profiles/$(sudo readlink "$MNT/root/nix/var/nix/profiles/system")")
  FULL_SYSTEM=${FULL_SYSTEM#"$MNT/root"}
  fake_hardware "$MNT/root" "$FULL_SYSTEM"
  cleanup
  log "full: boot the full system $FULL_SYSTEM"
  # The cleanup runs after the watchdog, and only on a confirmed system. A
  # system that the watchdog does not confirm rolls back and reboots, which
  # ends QEMU.
  boot_default_entry "$DIR/full.log" 3600 "Finished.*Remove the ext4 rollback image"
  sed 's/\x1b\[[0-9;]*[a-zA-Z]//g; s/\r/\n/g' "$DIR/full.log" > "$DIR/full-serial.txt"
  grep -q "Reached target Login Prompts" "$DIR/full-serial.txt" || die "the full system did not reach the login prompts"
  # systemd prints "Started" when the app has reported that its screen is live.
  grep -q "Started PiFinder\.$" "$DIR/full-serial.txt" || die "the PiFinder app did not start"
  ! grep -q "Failed to start PiFinder\.$" "$DIR/full-serial.txt" || die "a start of the PiFinder app failed"
  grep -q "Finished Apply the PiFinder access point name and passphrase" "$DIR/full-serial.txt" || die "the access point name was not applied"
  ! grep -q "Failed to start Apply PiFinder custom hostname" "$DIR/full-serial.txt" || die "the host name was not applied"
  mount_part 2 "$MNT/root" btrfs
  [ "$(sudo cat "$MNT/root/var/lib/pifinder/ap/name")" = PiFinderE2E ] || die "the access point name is not in /var/lib/pifinder/ap/name"
  [ "$(sudo cat "$MNT/root/var/lib/pifinder/host/name")" = "$(cat "$DIR/hostname.expected")" ] || die "the hostname is not in /var/lib/pifinder/host/name"
  [ ! -e "$MNT/root/home/pifinder/PiFinder_data/ap_name" ] || die "PiFinder_data/ap_name was not moved"
  [ ! -e "$MNT/root/home/pifinder/PiFinder_data/hostname" ] || die "PiFinder_data/hostname was not moved"
  sudo grep -qxF "$FULL_SYSTEM" "$MNT/root/var/lib/pifinder/confirmed-generations" \
    || die "the watchdog did not confirm the full system"
  # The log also holds lines of Pi OS. Only the NixOS app has source paths in
  # the Nix store.
  sudo cat "$MNT/root/home/pifinder/PiFinder_data/pifinder.log" > "$DIR/pifinder.log"
  ! grep -q 'File "/nix/store/.*/PiFinder/' "$DIR/pifinder.log" || die "the PiFinder app logged a traceback (pifinder.log)"
  sudo grep -q "^ssid=PiFinderE2E$" "$MNT/root/etc/NetworkManager/system-connections/PiFinder-AP.nmconnection" || die "the access point profile has no PiFinderE2E"
  # The WiFi network of prepare, as the repair writes it: the name E2E#Home
  # as a list of its bytes, and a '\' of the password as '\\'.
  home=$(sudo grep -rlx 'ssid=69;50;69;35;72;111;109;101;' "$MNT/root/etc/NetworkManager/system-connections" | head -n 1 || true)
  [ -n "$home" ] || die "the WiFi network E2E#Home is not there"
  sudo grep -qxF 'psk=Sterren#2024;x\\y' "$home" || die "the WiFi network E2E#Home has a wrong password"
  sudo grep -qx 'hidden=true' "$home" || die "the WiFi network E2E#Home is not hidden"
  # The repair said what it did, marked itself done and removed the kept
  # Pi OS files, which hold passwords.
  sudo grep "wifi-repair:" "$MNT/root/home/pifinder/PiFinder_data/logs/network.log" | tee "$DIR/wifi-repair.log" || true
  [ -s "$DIR/wifi-repair.log" ] || die "the WiFi repair wrote no line to network.log"
  sudo test -e "$MNT/root/var/lib/pifinder/wifi-repaired" || die "the WiFi repair did not finish"
  sudo test ! -e "$MNT/root/var/lib/pifinder/migrated-wifi" || die "the kept Pi OS WiFi files are still there"
  sudo btrfs subvolume list "$MNT/root" | tee "$DIR/subvolumes-full.txt"
  ! grep -q ext2_saved "$DIR/subvolumes-full.txt" || die "ext2_saved was not removed"
  # NixOS checks only the strong hash types. A Pi OS hash of another type
  # ($5$ on the release images) is not carried; the NixOS default stays.
  shadow_hash=$(sudo awk -F: '$1 == "pifinder" {print $2}' "$MNT/root/etc/shadow")
  case "$(cat "$DIR/password-hash.expected")" in
    '$y$'* | '$gy$'* | '$7$'* | '$2b$'* | '$6$'*)
      [ "$shadow_hash" = "$(cat "$DIR/password-hash.expected")" ] || die "the password was not carried over" ;;
    *)
      case "$shadow_hash" in
        '$y$'* | '$gy$'* | '$7$'* | '$2b$'* | '$6$'*) ;;
        *) die "the pifinder password hash is not a type NixOS can check" ;;
      esac ;;
  esac
  [ "$(sudo cat "$MNT/root/etc/ssh/ssh_host_ed25519_key.pub")" = "$(cat "$DIR/hostkey.expected")" ] || die "the SSH host key was not carried over"
  sudo grep -q "TestKeyForTheMigrationSimulation" "$MNT/root/home/pifinder/.ssh/authorized_keys" || die "authorized_keys was not carried over"
  [ ! -e "$MNT/root/var/lib/pifinder/migrated" ] || die "the staged credentials were not removed"
  cleanup
  cp --reflink=auto "$CARD" "$DIR/card-full.img"
  log "PASS: Pi OS -> NixOS migration boots the full system"
fi

# --------------------------------------------------------------------------
if run_stage packs; then
  [ "$START" = packs ] && [ -f "$DIR/card-full.img" ] && cp --reflink=auto "$DIR/card-full.img" "$CARD"
  R=$MNT/root
  KEPT=/home/pifinder/PiFinder_data/catalog_images
  mount_part 2 "$R" btrfs
  # /etc on the card links to /etc/static, which only resolves on the card.
  # The system is also in the store of this host.
  SYSTEM=$(sudo readlink -f "$R/nix/var/nix/profiles/$(sudo readlink "$R/nix/var/nix/profiles/system")")
  SYSTEM=${SYSTEM#"$R"}
  PACK_LIST=$SYSTEM/etc/pifinder/packs.json
  [ -e "$PACK_LIST" ] || die "the full system has no pack list"
  # The pack holds the POSS images only. The adoption deletes the other
  # kept files (SDSS images, stray files).
  BEFORE=$(sudo find "$R$KEPT" -mindepth 2 -maxdepth 2 -type f -name '*_POSS.jpg' | wc -l)
  OTHER=$(sudo find "$R$KEPT" -type f | wc -l)
  OTHER=$((OTHER - BEFORE))
  cleanup
  log "packs: $BEFORE kept POSS images, $OTHER other files; boot until pifinder-packs ends"
  # The journal goes to the serial console, so the log shows the end of
  # the service run.
  boot_default_entry "$DIR/packs.log" 7200 \
    "pifinder-packs.service: Deactivated successfully\|pifinder-packs.service: Failed" \
    "systemd.journald.forward_to_console=1"
  sed 's/\x1b\[[0-9;]*[a-zA-Z]//g; s/\r/\n/g' "$DIR/packs.log" > "$DIR/packs-serial.txt"
  grep -a "pack_adoption\|pack_service\|pifinder-packs" "$DIR/packs-serial.txt" | tail -40 | tee "$DIR/packs-service.txt"
  grep -aq "pifinder-packs.service: Deactivated successfully\|pifinder-packs.service: Failed" "$DIR/packs-serial.txt" \
    || die "pifinder-packs did not run"

  mount_part 2 "$R" btrfs
  sudo cat "$R/var/lib/pifinder/packs-adopted.json" | tee "$DIR/packs-adopted.json" \
    || die "the adoption did not finish"
  ADOPTED=$(jq -r '."catalog-images".adopted' "$DIR/packs-adopted.json")
  SHARDS=$(jq -r '."catalog-images".shards' "$DIR/packs-adopted.json")
  log "packs: adopted $ADOPTED of $SHARDS shards"
  [ "$ADOPTED" -gt 0 ] || die "no shard was adopted"
  [ "$(sudo jq -r '."catalog-images"' "$R/var/lib/pifinder/pack-selection.json")" = true ] \
    || die "the adopted pack is not selected"

  # Each adopted shard: a root, a valid path with the right content, and
  # no kept copy of its files.
  ROOTS=$R/nix/var/nix/gcroots/pifinder-packs
  [ "$(sudo find "$ROOTS" -mindepth 1 -maxdepth 1 | wc -l)" = "$ADOPTED" ] \
    || die "the number of shard roots is not $ADOPTED"
  STORE="local?root=$R"
  for root in $(sudo find "$ROOTS" -mindepth 1 -maxdepth 1); do
    shard=$(sudo readlink "$root")
    sudo nix path-info --store "$STORE" "$shard" >/dev/null || die "$shard is not valid"
    sudo nix store verify --store "$STORE" --no-trust "$shard" || die "$shard has wrong content"
    while IFS= read -r file; do
      [ ! -e "$R$KEPT/$file" ] || die "$KEPT/$file was adopted but not deleted"
    done < <(cd "$R$shard" && sudo find . -type f -printf '%P\n')
  done
  AFTER=$(sudo find "$R$KEPT" -mindepth 2 -maxdepth 2 -type f -name '*_POSS.jpg' | wc -l)
  LEFT=$(sudo find "$R$KEPT" -type f | wc -l)
  [ "$LEFT" = "$AFTER" ] || die "$((LEFT - AFTER)) kept files that are not in the pack were not deleted"
  log "packs: $OTHER kept files that are not in the pack were deleted"
  IN_STORE=$(for root in $(sudo find "$ROOTS" -mindepth 1 -maxdepth 1); do
    sudo find "$R$(sudo readlink "$root")" -type f; done | wc -l)
  log "packs: $IN_STORE images in adopted shards, $AFTER of $BEFORE still kept"
  [ $((BEFORE - AFTER)) = "$IN_STORE" ] || die "the deleted images are not the adopted images"
  # QEMU has no network: the rest of the pack cannot download.
  if [ "$ADOPTED" != "$SHARDS" ] || ! sudo nix path-info --store "$STORE" \
      "$(jq -r '.packs[0].storePath' "$PACK_LIST")" >/dev/null 2>&1; then
    grep -aq "catalog-images.*offline\|offline" "$DIR/packs-service.txt" \
      || log "packs: note: no offline message in the console log"
  fi
  sudo df -h "$R" | tail -1
  cleanup
  log "PASS: the migrated card adopts its kept catalog images"
fi
