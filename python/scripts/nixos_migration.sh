#!/bin/bash
# nixos_migration.sh - Pre-migration: validate, download, stage initramfs
#
# Called by PiFinder app (sys_utils.start_nixos_migration).
# Runs on RPi OS before rebooting into initramfs for the actual migration.
#
# The initramfs (nixos_migration_init.sh) will:
#   1. Check the tarball on the card
#   2. Grow partition 2, convert its ext4 to btrfs in place
#   3. Keep the settings, move PiFinder_data into a subvolume, remove Pi OS,
#      extract NixOS
#   4. Reboot into NixOS
#
# Usage: nixos_migration.sh <migration_url> [sha256] [progress_file] [display_class] [display_resolution]
#
# Exit codes:
#   0 - Success (initramfs staged, ready to reboot), or a run is active
#   1 - Pre-flight check failure
#   2 - Download failure
#   3 - Checksum mismatch
#   5 - Initramfs staging failure

set -euo pipefail

export PATH="/usr/sbin:/sbin:${PATH}"

MIGRATION_URL="${1:?Usage: nixos_migration.sh <url> [sha256] [progress_file]}"
MIGRATION_SHA256="${2:-}"
PROGRESS_FILE="${3:-/tmp/nixos_migration_progress}"
DISPLAY_CLASS="${4:-}"
DISPLAY_RESOLUTION="${5:-}"
# Every CM4 PiFinder is a v4 with the 176x176 SSD1333 panel. Pi OS does not
# always find the v4 hardware (the charger on the hardware I2C bus), and the
# app then reports the 128x128 panel; the progress screen must not follow it.
if tr -d '\0' < /proc/device-tree/model 2>/dev/null | grep -q '^Raspberry Pi Compute Module 4'; then
    DISPLAY_CLASS="DisplaySSD1333"
    DISPLAY_RESOLUTION="176x176"
fi

# One run at a time: a second run deletes the download of the first one.
# The lock stays until this script and its children stop.
LOCK_FILE="/tmp/nixos_migration.lock"
if command -v flock >/dev/null 2>&1 && { exec 9>"${LOCK_FILE}"; } 2>/dev/null; then
    if ! flock -n 9; then
        echo "A migration run is active. This run stops." >&2
        exit 0
    fi
fi

# The app's bar shows the progress of the current step: 0-100 for the
# download, -1 (an empty bar, no number) for steps with no measure. The
# status goes into JSON as it is, so the characters that end a JSON string
# are replaced.
progress() {
    local pct="$1"
    local msg="$2"
    msg=${msg//\\//}
    msg=${msg//\"/\'}
    msg=${msg//$'\n'/ }
    echo "{\"percent\": ${pct}, \"status\": \"${msg}\"}" > "${PROGRESS_FILE}" || true
    echo "[${pct}%] ${msg}"
}

trap '_trap_err $LINENO "$BASH_COMMAND"' ERR
_trap_err() {
    progress -1 "FAILED at line $1: $2"
    echo "ERROR at line $1: $2" >&2
}

# Each exit with a fault shows FAILED in the app, also one that the ERR trap
# does not see (a fault in a function).
trap '_trap_exit $?' EXIT
_trap_exit() {
    if [ "$1" -ne 0 ] && ! grep -q '"status": "FAILED' "${PROGRESS_FILE}" 2>/dev/null; then
        progress -1 "FAILED (code $1)"
    fi
}

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PIFINDER_HOME="/home/pifinder"
TARBALL="${PIFINDER_HOME}/pifinder-nixos-migration.tar.zst"
BOOT_PARTITION="/boot"
INITRAMFS_DIR="/tmp/nixos_initramfs"
INITRAMFS_GZ="/tmp/nixos_migration_initramfs.gz"
PROGRESS_BIN="${SCRIPT_DIR}/migration_progress"
INIT_SCRIPT="${SCRIPT_DIR}/nixos_migration_init.sh"

fail() {
    local code="$1"
    local msg="$2"
    progress -1 "FAILED: ${msg}"
    echo "ERROR: ${msg}" >&2
    exit "${code}"
}

# Copy a binary and all its shared library dependencies into the initramfs.
copy_with_libs() {
    local bin_path="$1"
    local dest="$2"

    cp "${bin_path}" "${dest}/bin/"

    copy_libs "${bin_path}" "${dest}"
}

# Copy only the shared library dependencies of a binary into the initramfs.
copy_libs() {
    local bin_path="$1"
    local dest="$2"

    ldd "${bin_path}" 2>/dev/null | grep -oP '/\S+' | while read -r lib; do
        local dir
        dir=$(dirname "${lib}")
        mkdir -p "${dest}${dir}"
        cp -n "${lib}" "${dest}${dir}/" 2>/dev/null || true
    done
}

sha256_of() {
    sha256sum "$1" | awk '{print $1}'
}

# --- Checks that need no download ---
KVER=$(uname -r)
# btrfs is a part of the kernel image and not a module: the initramfs
# needs no module file. A module that is loaded has an initstate file.
btrfs_built_in() {
    grep -qw btrfs /proc/filesystems && [ ! -e /sys/module/btrfs/initstate ]
}
# The initramfs boots the kernel that runs now and needs its btrfs module.
# After a kernel update, the modules of the kernel that runs are gone until
# the next start.
if [ ! -d "/lib/modules/${KVER}" ] && ! btrfs_built_in; then
    fail 1 "Restart the PiFinder, then try again"
fi
# The initramfs and the boot configuration go to the FAT boot partition.
# findmnt gives one line for each mount on the directory; the last line is
# the mount that is visible.
BOOT_FSTYPE=$(findmnt -n -o FSTYPE "${BOOT_PARTITION}" 2>/dev/null | tail -n 1 || true)
if [ "${BOOT_FSTYPE}" != "vfat" ]; then
    fail 1 "The boot partition is not mounted. Restart the PiFinder"
fi
[ -f "${BOOT_PARTITION}/config.txt" ] || fail 1 "config.txt is not on the boot partition"

# --- Phase 0: Install required packages ---
progress -1 "Installing dependencies"
MISSING_PKGS=""
for pkg in btrfs-progs busybox cpio curl dosfstools e2fsprogs fdisk gzip xz-utils zstd; do
    if ! dpkg -s "${pkg}" >/dev/null 2>&1; then
        MISSING_PKGS="${MISSING_PKGS} ${pkg}"
    fi
done
# The oldest btrfs-progs the migration is tested with (Debian 11 ships
# 5.10.1; nixos/tests/migration-e2e on the NixOS line runs it).
MIN_BTRFS_PROGS="5.10"
btrfs_progs_version() {
    dpkg-query -W -f='${Version}' btrfs-progs 2>/dev/null || true
}
btrfs_progs_ok() {
    local v
    v=$(btrfs_progs_version)
    [ -n "${v}" ] && dpkg --compare-versions "${v}" ge "${MIN_BTRFS_PROGS}"
}
# Wait for a package operation of another program, for 2 minutes at most.
APT_OPTS="-o DPkg::Lock::Timeout=120"
install_pkgs() {
    # shellcheck disable=SC2086 # one word per option and per package
    sudo env DEBIAN_FRONTEND=noninteractive apt-get ${APT_OPTS} "$@" install -y ${MISSING_PKGS} btrfs-progs
}
# Debian moves an old release from deb.debian.org to archive.debian.org. The
# packages there are the same. The package lists of the system stay.
install_from_archive() {
    local codename list
    codename=$(. /etc/os-release 2>/dev/null && echo "${VERSION_CODENAME:-}")
    [ -n "${codename}" ] || codename="bullseye"
    list="/tmp/nixos_migration_archive.list"
    echo "deb http://archive.debian.org/debian ${codename} main" > "${list}"
    set -- -o "Dir::Etc::sourcelist=${list}" -o "Dir::Etc::sourceparts=-" \
        -o "Acquire::Check-Valid-Until=false" -o "APT::Get::List-Cleanup=0"
    # shellcheck disable=SC2086 # one word per option
    sudo apt-get ${APT_OPTS} "$@" update || return 1
    install_pkgs "$@"
}
# Try the package lists already on the card first: apt-get update can take
# minutes on a slow connection. Refresh them only if the install fails or
# btrfs-progs is too old.
if [ -n "${MISSING_PKGS}" ] || ! btrfs_progs_ok; then
    if ! install_pkgs || ! btrfs_progs_ok; then
        progress -1 "Updating package lists"
        # A package operation that did not finish stops each install.
        sudo env DEBIAN_FRONTEND=noninteractive dpkg --configure -a || true
        # One repository that does not answer must not stop the install
        # from the others, so the result of the install decides.
        # shellcheck disable=SC2086 # one word per option
        sudo apt-get ${APT_OPTS} update || true
        if ! install_pkgs || ! btrfs_progs_ok; then
            progress -1 "Trying the Debian archive"
            install_from_archive \
                || fail 1 "Cannot install:${MISSING_PKGS:- btrfs-progs}. Check the WiFi, then try again"
        fi
    fi
fi
btrfs_progs_ok || fail 1 "btrfs-progs $(btrfs_progs_version) is older than ${MIN_BTRFS_PROGS}"

# --- Phase 1: Pre-flight checks ---
# nixos_migration_calc.py is the single source of truth for whether this
# system is ready to migrate (model, RAM, SD size + layout, free space,
# WiFi mode, supported display). A non-zero exit means all_ok is false.
progress -1 "Running pre-flight checks"

if ! python3 "${SCRIPT_DIR}/nixos_migration_calc.py" --json \
    --display-class "${DISPLAY_CLASS}" \
    --display-resolution "${DISPLAY_RESOLUTION}" \
    > /tmp/migration_checks.json 2>&1; then
    # Name what failed, so the user knows what to change.
    REASONS=$(python3 - <<'PYEOF' 2>/dev/null || true
import json
reasons = {
    "is_pi4": "a Raspberry Pi 4 or CM4 is needed",
    "ram_ok": "2 GB RAM is needed",
    "free_ok": "4 GB free space is needed",
    "wifi_ok": "WiFi must be in client mode",
    "display_ok": "this display is not supported",
    "layout_ok": "the card layout is not standard",
}
checks = json.load(open("/tmp/migration_checks.json"))
print("; ".join(text for key, text in reasons.items() if checks.get(key) is False))
PYEOF
)
    fail 1 "Cannot upgrade: ${REASONS:-pre-flight checks failed}"
fi

progress -1 "Pre-flight OK"

# --- Phase 2: Download image ---
# The download goes to a part file, and a later attempt continues it. The
# file beside it holds the checksum of the tarball that the part is of.
PART="${TARBALL}.part"
PART_SHA_FILE="${PART}.sha256"
TARBALL_SHA256=""
CURL_RC=0

# One download attempt. curl continues the part file and stops when the
# speed stays below 10 kB/s for 60 s. CURL_RC gets the exit code of curl.
fetch() {
    curl -L -f -C - -o "${PART}" \
        --connect-timeout 30 --speed-limit 10000 --speed-time 60 \
        --progress-bar \
        "${MIGRATION_URL}" 2>&1 | tr '\r' '\n' | while IFS= read -r line; do
            if [[ "$line" =~ ([0-9]+)\.[0-9]% ]]; then
                progress "${BASH_REMATCH[1]}" "Downloading..."
            fi
        done && CURL_RC=0 || CURL_RC=${PIPESTATUS[0]}
}

SKIP_DOWNLOAD=false
if [ -f "${TARBALL}" ]; then
    if [ -z "${MIGRATION_SHA256}" ]; then
        progress -1 "Using cached download (no checksum)"
        SKIP_DOWNLOAD=true
    else
        progress -1 "Verifying existing download"
        TARBALL_SHA256=$(sha256_of "${TARBALL}")
        if [ "${TARBALL_SHA256}" = "${MIGRATION_SHA256}" ]; then
            progress -1 "Using cached download"
            SKIP_DOWNLOAD=true
        fi
    fi
fi

if [ "${SKIP_DOWNLOAD}" = false ]; then
    rm -f "${TARBALL}"
    if [ -z "${MIGRATION_SHA256}" ] \
        || [ "$(cat "${PART_SHA_FILE}" 2>/dev/null || true)" != "${MIGRATION_SHA256}" ]; then
        rm -f "${PART}"
    fi
    echo "${MIGRATION_SHA256}" > "${PART_SHA_FILE}"

    progress -1 "Downloading..."
    ATTEMPT=1
    while :; do
        fetch
        [ "${CURL_RC}" -eq 0 ] && break
        echo "Download attempt ${ATTEMPT}: curl exit code ${CURL_RC}" >&2
        case "${CURL_RC}" in
            23)
                rm -f "${PART}"
                fail 2 "Download failed: cannot write to the card"
                ;;
            22|33|36)
                # The server cannot continue the part file. The part is
                # the full tarball, or it is of no use.
                if [ -n "${MIGRATION_SHA256}" ] && [ -s "${PART}" ] \
                    && [ "$(sha256_of "${PART}")" = "${MIGRATION_SHA256}" ]; then
                    break
                fi
                rm -f "${PART}"
                ;;
        esac
        ATTEMPT=$((ATTEMPT + 1))
        [ "${ATTEMPT}" -le 5 ] || fail 2 "Download failed. Check the WiFi, then try again"
        progress -1 "Download stopped, trying again"
        sleep 5
    done

    # --- Phase 3: Verify checksum ---
    if [ -z "${MIGRATION_SHA256}" ]; then
        progress -1 "SHA256 not provided, skipping verification"
    else
        progress -1 "Verifying checksum"
        TARBALL_SHA256=$(sha256_of "${PART}")
        if [ "${TARBALL_SHA256}" != "${MIGRATION_SHA256}" ]; then
            rm -f "${PART}" "${PART_SHA_FILE}"
            fail 3 "Checksum mismatch. Try again"
        fi
    fi
    mv "${PART}" "${TARBALL}"
    rm -f "${PART_SHA_FILE}"
fi

progress -1 "Download OK"

# --- Phase 4: Get image size ---
progress -1 "Preparing"

TARBALL_SIZE=$(stat -c%s "${TARBALL}")
# The initramfs compares the tarball on the card with this checksum.
[ -n "${TARBALL_SHA256}" ] || TARBALL_SHA256=$(sha256_of "${TARBALL}")

# The initramfs converts the root in place and reads the tarball from the
# card, so the tarball does not have to fit in RAM.
TARBALL_MB=$((TARBALL_SIZE / 1048576))

progress -1 "Tarball: ${TARBALL_MB}MB"

# --- Phase 5: Build initramfs ---
progress -1 "Building initramfs"

rm -rf "${INITRAMFS_DIR}"
mkdir -p "${INITRAMFS_DIR}"/{bin,lib,dev,proc,sys,mnt,tmp}

# Busybox (provides sh, mount, umount, dd, tar, cp, etc.)
if command -v busybox >/dev/null 2>&1; then
    copy_with_libs "$(command -v busybox)" "${INITRAMFS_DIR}"
else
    fail 5 "busybox not found"
fi

# Filesystem tools
for tool in e2fsck resize2fs btrfs btrfs-convert mkfs.vfat sfdisk zstd; do
    tool_path=$(command -v "${tool}" 2>/dev/null || true)
    if [ -z "${tool_path}" ]; then
        fail 5 "${tool} not found — install e2fsprogs btrfs-progs dosfstools util-linux zstd"
    fi
    copy_with_libs "${tool_path}" "${INITRAMFS_DIR}"
done

# glibc loads libgcc_s at run time for pthread_cancel, so ldd does not list
# it; btrfs-convert aborts without it. awk reads each line: an early exit
# closes the pipe while ldconfig writes, and pipefail makes that a fault.
LIBGCC_S=$(ldconfig -p 2>/dev/null | awk '/libgcc_s\.so\.1 / && !found {print $NF; found = 1}')
[ -n "${LIBGCC_S}" ] || LIBGCC_S=$(find /lib /usr/lib -name libgcc_s.so.1 2>/dev/null | head -1 || true)
[ -n "${LIBGCC_S}" ] || fail 5 "libgcc_s.so.1 not found"
mkdir -p "${INITRAMFS_DIR}$(dirname "${LIBGCC_S}")"
cp "${LIBGCC_S}" "${INITRAMFS_DIR}${LIBGCC_S}"

# GNU cp as gcp: the reflink copy into the PiFinder_data subvolume needs
# --reflink, which busybox cp does not have.
cp "$(command -v cp)" "${INITRAMFS_DIR}/bin/gcp"
copy_libs "$(command -v cp)" "${INITRAMFS_DIR}"

# btrfs kernel module and its dependencies, decompressed, numbered in load
# order. The init loads /lib/modules/btrfs/*.ko in that order.
# Modules must match the running kernel, which also boots the initramfs.
BTRFS_MOD_DIR="${INITRAMFS_DIR}/lib/modules/btrfs"
mkdir -p "${BTRFS_MOD_DIR}"
n=0
while read -r ko; do
    [ -f "${ko}" ] || continue
    n=$((n + 1))
    name=$(printf '%02d-%s' "${n}" "$(basename "${ko}" | sed 's/\.ko.*$//')")
    case "${ko}" in
        *.xz) xz -dc "${ko}" > "${BTRFS_MOD_DIR}/${name}.ko" ;;
        *.gz) gzip -dc "${ko}" > "${BTRFS_MOD_DIR}/${name}.ko" ;;
        *.zst) zstd -dc "${ko}" > "${BTRFS_MOD_DIR}/${name}.ko" ;;
        *) cp "${ko}" "${BTRFS_MOD_DIR}/${name}.ko" ;;
    esac
done < <(modprobe -S "${KVER}" --show-depends btrfs 2>/dev/null | awk '$1 == "insmod" {print $2}')
if [ "${n}" -eq 0 ] && ! btrfs_built_in; then
    fail 5 "btrfs kernel module not found. Restart the PiFinder, then try again"
fi

# OLED progress display (static binary, no libs needed)
cp "${PROGRESS_BIN}" "${INITRAMFS_DIR}/bin/" 2>/dev/null || true

# SPI kernel modules — needed for OLED progress display
# Modules may be compressed (.ko.xz); decompress for insmod in initramfs
KMOD_DIR="/lib/modules/${KVER}/kernel/drivers/spi"
if [ -d "${KMOD_DIR}" ]; then
    INITRAMFS_SPI="${INITRAMFS_DIR}/lib/modules"
    mkdir -p "${INITRAMFS_SPI}"
    for mod in spi-bcm2835 spidev; do
        if [ -f "${KMOD_DIR}/${mod}.ko.xz" ]; then
            xz -dc "${KMOD_DIR}/${mod}.ko.xz" > "${INITRAMFS_SPI}/${mod}.ko"
        elif [ -f "${KMOD_DIR}/${mod}.ko.gz" ]; then
            gzip -dc "${KMOD_DIR}/${mod}.ko.gz" > "${INITRAMFS_SPI}/${mod}.ko"
        elif [ -f "${KMOD_DIR}/${mod}.ko.zst" ]; then
            zstd -dc "${KMOD_DIR}/${mod}.ko.zst" > "${INITRAMFS_SPI}/${mod}.ko"
        elif [ -f "${KMOD_DIR}/${mod}.ko" ]; then
            cp "${KMOD_DIR}/${mod}.ko" "${INITRAMFS_SPI}/${mod}.ko"
        fi
    done
fi

# Dynamic linker — needed for non-busybox tools
LD_PATH=$(find /lib /lib64 /usr/lib -name "ld-linux-*" -type f 2>/dev/null | head -1 || true)
if [ -n "${LD_PATH}" ]; then
    mkdir -p "${INITRAMFS_DIR}$(dirname "${LD_PATH}")"
    cp "${LD_PATH}" "${INITRAMFS_DIR}${LD_PATH}"
fi

# Init script
cp "${INIT_SCRIPT}" "${INITRAMFS_DIR}/init"
chmod +x "${INITRAMFS_DIR}/init"

# Pre-stage NetworkManager keyfiles from the live wpa_supplicant.conf.
# Generating them here (with Python, on the full Debian system) rather
# than in the busybox initramfs lets us unit-test the conversion. The
# init script just copies these into the new rootfs.
#
# root reads the file, because its mode can keep this user out. A failure
# here does not stop the migration: the init script also keeps the file
# itself, and NixOS writes the networks again from it at its first boot.
WIFI_STAGED_DIR="${INITRAMFS_DIR}/wifi-staged"
WPA_CONF="/etc/wpa_supplicant/wpa_supplicant.conf"
if sudo test -f "${WPA_CONF}"; then
    PIFINDER_PYTHON_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
    if ! sudo cat "${WPA_CONF}" | PYTHONPATH="${PIFINDER_PYTHON_ROOT}" python3 \
        -m PiFinder.nixos_migration_wifi \
        --wpa-conf - \
        --out "${WIFI_STAGED_DIR}"; then
        echo "WARNING: WiFi keyfile generation failed; NixOS reads wpa_supplicant.conf at its first boot"
        rm -rf "${WIFI_STAGED_DIR}"
    fi
fi

# Metadata: paths + sizes so init script knows where to find things
cat > "${INITRAMFS_DIR}/migration_meta" <<METAEOF
TARBALL_PATH=${TARBALL}
TARBALL_SIZE=${TARBALL_SIZE}
TARBALL_SHA256=${TARBALL_SHA256}
PIFINDER_DATA_PATH=${PIFINDER_HOME}/PiFinder_data
DISPLAY_CLASS=${DISPLAY_CLASS}
DISPLAY_RESOLUTION=${DISPLAY_RESOLUTION}
METAEOF

progress -1 "Staging initramfs"

# --- Phase 6: Create and stage initramfs ---
cd "${INITRAMFS_DIR}"
find . | cpio -o -H newc 2>/dev/null | gzip > "${INITRAMFS_GZ}"
cd /
gzip -t "${INITRAMFS_GZ}" || fail 5 "The initramfs is damaged"

sudo cp "${INITRAMFS_GZ}" "${BOOT_PARTITION}/initramfs-migration.gz"
sync
# Compare the copy on the boot partition with the initramfs. The direct
# read is from the card and not from the memory of the kernel; a kernel
# that cannot do it reads the file the usual way.
read_boot_copy() {
    sudo dd if="$1" iflag=direct bs=1M 2>/dev/null || sudo cat "$1"
}
if ! read_boot_copy "${BOOT_PARTITION}/initramfs-migration.gz" | cmp -s - "${INITRAMFS_GZ}"; then
    sudo rm -f "${BOOT_PARTITION}/initramfs-migration.gz"
    fail 5 "Cannot write to the boot partition"
fi

# Migration flag on boot partition (survives root format)
sudo touch "${BOOT_PARTITION}/nixos_migration"

progress -1 "Configuring boot"

# --- Phase 7: Configure boot to use migration initramfs ---
# A run that stopped can leave its line in config.txt, and a backup of
# cmdline.txt that the initramfs would put back.
sudo sed -i '/^initramfs initramfs-migration\.gz/d' "${BOOT_PARTITION}/config.txt"
sudo rm -f "${BOOT_PARTITION}/cmdline.txt.premigration"
sudo cp "${BOOT_PARTITION}/config.txt" "${BOOT_PARTITION}/config.txt.premigration"

# [all]: the line must count on each board, also when config.txt ends in a
# section for one board. The empty line first: config.txt can end without
# a newline.
printf '\n[all]\ninitramfs initramfs-migration.gz followkernel\n' | \
    sudo tee -a "${BOOT_PARTITION}/config.txt" > /dev/null
sync

progress -1 "Rebooting in 5s..."

echo "Migration staged. Tarball: ${TARBALL_SIZE} bytes"
echo "Rebooting in 5 seconds..."
sleep 5
if ! sudo reboot; then
    # No restart: remove the staging, so a later restart starts Pi OS and
    # not the migration.
    sudo cp "${BOOT_PARTITION}/config.txt.premigration" "${BOOT_PARTITION}/config.txt" || true
    sudo sed -i '/^initramfs initramfs-migration\.gz/d' "${BOOT_PARTITION}/config.txt" || true
    sudo rm -f "${BOOT_PARTITION}/nixos_migration" || true
    sync
    fail 5 "Cannot restart. Restart the PiFinder, then try again"
fi
