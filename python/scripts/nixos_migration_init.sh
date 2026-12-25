#!/bin/busybox sh
# nixos_migration_init.sh - Initramfs init for NixOS migration
#
# Strategy (ADR 0039):
#   1. Check the tarball on the card
#   2. Grow partition 2 and its ext4, then convert it to btrfs in place
#      (btrfs-convert keeps every file, the catalog images included)
#   3. Keep the settings (WiFi, hostname, login) in a directory on the card
#   4. Move PiFinder_data into its own subvolume, remove Pi OS
#   5. Extract the tarball, put the settings on the new root
#   6. Write the firmware partition, reboot into NixOS
#
# Until the end of step 2 a failure sends the device back to Pi OS. After
# step 2 the firmware partition still starts this script, and each step
# records that it is done in .migration-state on the card. A run after a
# power loss continues at the first step that is not done. The firmware
# partition is written last, in a few seconds.

set -e

# The OLED progress display is driven through a pipe (fd 3). If that process
# ever dies, a write must not take a fatal SIGPIPE and abort the migration —
# the display is best-effort, the migration is not.
trap '' PIPE

/bin/busybox --install -s /bin 2>/dev/null || true

mount -t proc proc /proc 2>/dev/null || true
mount -t sysfs sysfs /sys 2>/dev/null || true
mount -t devtmpfs devtmpfs /dev 2>/dev/null || true
mount -t tmpfs -o size=90% tmpfs /tmp 2>/dev/null || true

# Load SPI modules for OLED progress display
if [ -f /lib/modules/spi-bcm2835.ko ]; then
    insmod /lib/modules/spi-bcm2835.ko 2>/dev/null || true
    insmod /lib/modules/spidev.ko 2>/dev/null || true
    sleep 0.5 2>/dev/null || sleep 1 || true
fi

# Shared lib path for dynamically linked tools (e2fsck, btrfs-convert, etc.)
export LD_LIBRARY_PATH=/lib:/usr/lib:/lib/aarch64-linux-gnu:/usr/lib/aarch64-linux-gnu

# A test gives other devices in the environment.
BOOT_DEV="${MIGRATION_BOOT_DEV:-/dev/mmcblk0p1}"
ROOT_DEV="${MIGRATION_ROOT_DEV:-/dev/mmcblk0p2}"
SD_DEV="${MIGRATION_SD_DEV:-/dev/mmcblk0}"
MOUNT_ROOT="/mnt/root"
MOUNT_NEW="/mnt/new"
MOUNT_BOOT="/mnt/boot"
PROGRESS="/bin/migration_progress"

STAGE_NUM=0
STAGE_TOTAL=19
PROGRESS_FIFO="/tmp/migration_progress.fifo"
PROGRESS_READY=0

# The progress server reads the panel type from its environment when it
# starts, so export it from migration_meta first. Without it the server
# draws for the 128x128 panel, also on the 176x176 panel of a v4.
if [ -f /migration_meta ]; then
    . /migration_meta
    export MIGRATION_DISPLAY_CLASS="${DISPLAY_CLASS:-}"
    export MIGRATION_DISPLAY_RESOLUTION="${DISPLAY_RESOLUTION:-}"
fi

# Drive the OLED with a single long-lived process. It initialises the panel
# once and redraws in place from stdin, so the display never resets to black
# between stages (a fresh process per stage would re-assert the panel's RST
# line and blank it). fd 3 is the persistent writer; keeping it open stops the
# server seeing EOF until the migration is done.
if [ -x "${PROGRESS}" ]; then
    rm -f "${PROGRESS_FIFO}"
    mkfifo "${PROGRESS_FIFO}" 2>/dev/null || true
    "${PROGRESS}" --serve < "${PROGRESS_FIFO}" >/dev/null 2>&1 &
    exec 3>"${PROGRESS_FIFO}"
    PROGRESS_READY=1
fi

console() {
    echo "$1" > /dev/console 2>/dev/null || true
}

# Start a new step. The first argument is the overall percentage, for the
# console log only. The display bar shows the progress of the current step:
# -1 (an empty bar, no number) until show_update gives a measure. The
# display has room for 21 characters.
show() {
    local pct="$1"
    local msg="$2"
    STAGE_NUM=$((STAGE_NUM + 1))
    console "[${pct}%] ${msg}"
    echo "[${pct}%] ${msg}"
    if [ "${PROGRESS_READY}" -eq 1 ]; then
        echo "-1 ${STAGE_NUM} ${STAGE_TOTAL} ${msg}" >&3 2>/dev/null || true
    fi
}

# Progress of the current step (0-100), for long steps that must visibly
# move. The step number does not change.
show_update() {
    console "[step ${STAGE_NUM}] $1% $2"
    if [ "${PROGRESS_READY}" -eq 1 ]; then
        echo "$1 ${STAGE_NUM} ${STAGE_TOTAL} $2" >&3 2>/dev/null || true
    fi
}

# One line on the display with no step number and no bar.
show_plain() {
    if [ "${PROGRESS_READY}" -eq 1 ]; then
        echo "-1 0 0 $1" >&3 2>/dev/null || true
    fi
}

# 0 while Pi OS is intact: a failure then sends the device back to Pi OS.
# 1 from the moment the root is btrfs.
DESTRUCTIVE=0
# 1 when this run continues a migration that stopped after the conversion.
RESUME=0
# 1 when the firmware partition has no files that start: a power cycle
# cannot run this script again.
NO_RETRY=0

# A report for support on the firmware partition, mounted at /mnt/bootfix.
write_report() {
    {
        echo "PiFinder NixOS migration failed"
        echo "Message: $1"
        [ -n "$2" ] && echo "Detail: $2"
        echo "Stage: ${STAGE_NUM}/${STAGE_TOTAL}"
        echo "Pi OS intact: $([ "${DESTRUCTIVE}" = 0 ] && echo yes || echo no)"
        echo "Continued run: ${RESUME}"
        for log in /tmp/e2fsck.log /tmp/convert.log /tmp/extract.log; do
            [ -f "${log}" ] || continue
            echo "--- ${log}"
            tail -n 20 "${log}"
        done
        echo "--- kernel"
        dmesg 2>/dev/null | tail -n 40
    } > /mnt/bootfix/nixos_migration_failed.txt 2>/dev/null
}

# fail <message> [detail]. The message goes to the display, so keep it to 21
# characters. The detail goes to the console and to the report.
fail() {
    # A fault in this function must not start it again.
    trap - EXIT
    set +e
    echo "[FAILED] $1 ${2:-}"
    console "MIGRATION FAILED: $1 ${2:-}"
    show_plain "FAILED: $1"

    # A mount left open by an interrupted step (e.g. ro on BOOT_DEV) would
    # block the read-write mount of /mnt/bootfix below.
    umount "${MOUNT_BOOT}" /mnt/bootchk 2>/dev/null || true

    mkdir -p /mnt/bootfix
    if [ "${DESTRUCTIVE}" = "0" ]; then
        # Pi OS is intact: restore its boot configuration and reboot into
        # it. The pre-migration script keeps .premigration backups.
        echo "Pi OS is intact. Restoring its boot configuration."
        if mount -t vfat "${BOOT_DEV}" /mnt/bootfix 2>/dev/null; then
            [ -f /mnt/bootfix/config.txt.premigration ] && \
                cp /mnt/bootfix/config.txt.premigration /mnt/bootfix/config.txt
            [ -f /mnt/bootfix/cmdline.txt.premigration ] && \
                cp /mnt/bootfix/cmdline.txt.premigration /mnt/bootfix/cmdline.txt
            sed -i '/^initramfs initramfs-migration\.gz/d' /mnt/bootfix/config.txt 2>/dev/null
            rm -f /mnt/bootfix/nixos_migration
            write_report "$1" "${2:-}"
            sync
            umount /mnt/bootfix
            # Time to read the cause: three texts, shown in turn for 24 s.
            for _ in 1 2; do
                show_plain "Upgrade failed"
                sleep 4
                show_plain "$1"
                sleep 4
                show_plain "Old system restarts"
                sleep 4
            done
            reboot -f
        fi
        echo "Cannot restore the boot configuration."
    else
        # The firmware partition still starts this script, so the next
        # power-on continues the migration. NO_RETRY: it does not.
        if mount -t vfat "${BOOT_DEV}" /mnt/bootfix 2>/dev/null; then
            write_report "$1" "${2:-}"
            umount /mnt/bootfix
        fi
        sync
        NEXT_TEXT="Power off+on to retry"
        [ "${NO_RETRY}" = 1 ] && NEXT_TEXT="Card needs new image"
        (
            while :; do
                show_plain "Upgrade failed"
                sleep 4
                show_plain "$1"
                sleep 4
                show_plain "${NEXT_TEXT}"
                sleep 4
            done
        ) &
    fi

    echo "Dropping to shell for debugging..."
    exec /bin/sh
}

# set -e turns ANY uncaught failure into init exiting -> kernel panic
# ("Attempted to kill init"). Route it into fail() instead: fail() ends in
# exec or reboot, so the trap never re-fires.
trap 'fail "Unexpected fault" "near stage ${STAGE_NUM}"' EXIT

show 28 "Starting upgrade"

# Wait for SD card device to appear
n=0
while { [ ! -b "${BOOT_DEV}" ] || [ ! -b "${ROOT_DEV}" ]; } && [ "${n}" -lt 30 ]; do
    sleep 1
    n=$((n + 1))
done
[ -b "${BOOT_DEV}" ] && [ -b "${ROOT_DEV}" ] || fail "SD card not found" "after 30s: ${BOOT_DEV} ${ROOT_DEV}"

for ko in /lib/modules/btrfs/*.ko; do
    [ -f "${ko}" ] && insmod "${ko}" 2>/dev/null || true
done

# The btrfs superblock is at 64 KiB, with its magic 64 bytes in.
# btrfs-convert writes it as its last step, so a root that has the magic and
# mounts as btrfs is a complete btrfs: an earlier run did the conversion and
# then stopped. The mount decides: old data on an ext4 can have the magic.
has_btrfs_magic() {
    [ "$(dd if="${ROOT_DEV}" bs=8 skip=8200 count=1 2>/dev/null)" = "_BHRfS_M" ]
}
mkdir -p "${MOUNT_ROOT}" "${MOUNT_NEW}"
BTRFS_MAGIC=0
has_btrfs_magic && BTRFS_MAGIC=1
if ! grep -qw btrfs /proc/filesystems; then
    DESTRUCTIVE=${BTRFS_MAGIC}
    fail "No btrfs module" "the kernel cannot mount btrfs"
fi
if [ "${BTRFS_MAGIC}" = 1 ]; then
    if mount -t btrfs -o ro "${ROOT_DEV}" "${MOUNT_NEW}" 2>/dev/null; then
        umount "${MOUNT_NEW}"
        RESUME=1
        DESTRUCTIVE=1
        console "The root is btrfs: this run continues a migration"
    elif mount -t ext4 -o ro "${ROOT_DEV}" "${MOUNT_ROOT}" 2>/dev/null; then
        umount "${MOUNT_ROOT}"
        console "The root is ext4, with old btrfs data at 64 KiB"
    else
        DESTRUCTIVE=1
        fail "Cannot mount card" "the root has the btrfs magic and does not mount"
    fi
fi

# A tool that cannot start (not there, or a library is not there) gives
# code 126 or 127. Find that now, while Pi OS is intact.
for tool in btrfs btrfs-convert gcp zstd mkfs.vfat sfdisk e2fsck resize2fs; do
    TOOL_RC=0
    "${tool}" --version >/dev/null 2>&1 || TOOL_RC=$?
    if [ "${TOOL_RC}" -eq 126 ] || [ "${TOOL_RC}" -eq 127 ]; then
        fail "Tool does not start" "${tool} (code ${TOOL_RC})"
    fi
done

show 30 "Upgrade started"

# -------------------------------------------------------------------
# Phase 1: Validate
# -------------------------------------------------------------------

# Check migration flag on boot partition
mkdir -p /mnt/bootchk
mount -t vfat -o ro "${BOOT_DEV}" /mnt/bootchk || fail "Cannot mount boot"
if [ ! -f /mnt/bootchk/nixos_migration ]; then
    umount /mnt/bootchk
    fail "No migration flag"
fi

# Camera type: Pi OS selects the camera with a dtoverlay line in config.txt
# (switch_camera.py). The pre-migration copy is the unmodified one. NixOS
# reads the camera from /var/lib/pifinder/camera-type, written in Phase 9.
# The imx462 uses the imx290 driver. No overlay: NixOS uses its base camera.
CAMERA_TYPE=""
CAMERA_CONFIG=/mnt/bootchk/config.txt.premigration
[ -f "${CAMERA_CONFIG}" ] || CAMERA_CONFIG=/mnt/bootchk/config.txt
if [ -f "${CAMERA_CONFIG}" ]; then
    CAMERA_OVERLAY=$(sed -n 's/^[[:space:]]*dtoverlay=\(imx[0-9]*\).*/\1/p' \
        "${CAMERA_CONFIG}" | tail -n 1)
    case "${CAMERA_OVERLAY}" in
        imx296) CAMERA_TYPE=imx296 ;;
        imx290|imx462) CAMERA_TYPE=imx462 ;;
        imx477) CAMERA_TYPE=imx477 ;;
    esac
fi
umount /mnt/bootchk

# Read metadata written by pre-migration script
if [ ! -f /migration_meta ]; then
    fail "No migration_meta" "migration_meta not found in initramfs"
fi
. /migration_meta
# Now we have: TARBALL_PATH, TARBALL_SIZE, TARBALL_SHA256, PIFINDER_DATA_PATH

# The tarball and the user data stay on the card, so only the tools and
# btrfs-convert need RAM.
MEM_KB=$(awk '/MemAvailable/ {print $2}' /proc/meminfo)
MEM_MB=$((MEM_KB / 1024))
console "RAM available: ${MEM_MB} MB"

show 31 "Checks OK"

# Sectors (512 bytes) read from the root partition since the start. The
# long steps measure their progress with it.
root_sectors_read() {
    awk '{print $3}' "/sys/class/block/${ROOT_DEV##*/}/stat" 2>/dev/null || echo 0
}

if [ "${RESUME}" = 0 ]; then

# -------------------------------------------------------------------
# Phase 2: Check the tarball
# -------------------------------------------------------------------

# The tarball must be complete on the card before a step that cannot be
# undone. A tarball with a fault found later leaves a card with no system.
show 33 "Checking download"

mount -t ext4 -o ro "${ROOT_DEV}" "${MOUNT_ROOT}" || fail "Cannot mount root"
TARBALL_ON_ROOT="${MOUNT_ROOT}${TARBALL_PATH}"
if [ ! -f "${TARBALL_ON_ROOT}" ]; then
    umount "${MOUNT_ROOT}"
    fail "Download not found" "${TARBALL_PATH}"
fi
TARBALL_BYTES=$(stat -c %s "${TARBALL_ON_ROOT}")
if [ -n "${TARBALL_SIZE:-}" ] && [ "${TARBALL_BYTES}" != "${TARBALL_SIZE}" ]; then
    umount "${MOUNT_ROOT}"
    fail "Download incomplete" "${TARBALL_BYTES} bytes, not ${TARBALL_SIZE}"
fi
if [ -n "${TARBALL_SHA256:-}" ] && command -v sha256sum >/dev/null 2>&1; then
    READ_START=$(root_sectors_read)
    sha256sum "${TARBALL_ON_ROOT}" > /tmp/tarball.sha256 2>/dev/null &
    SHA_PID=$!
    while kill -0 "${SHA_PID}" 2>/dev/null; do
        READ_BYTES=$(( ($(root_sectors_read) - READ_START) * 512 ))
        if [ "${TARBALL_BYTES}" -gt 0 ]; then
            DONE_PCT=$(awk -v r="${READ_BYTES}" -v t="${TARBALL_BYTES}" \
                'BEGIN { p = int(r * 100 / t); if (p > 99) p = 99; if (p < 0) p = 0; print p }')
            show_update "${DONE_PCT}" "Checking download"
        fi
        sleep 2
    done
    set +e
    wait "${SHA_PID}"
    SHA_RC=$?
    set -e
    SHA_ON_CARD=$(awk '{print $1; exit}' /tmp/tarball.sha256)
    if [ "${SHA_RC}" -ne 0 ] || [ "${SHA_ON_CARD}" != "${TARBALL_SHA256}" ]; then
        umount "${MOUNT_ROOT}"
        fail "Download damaged" "sha256 ${SHA_ON_CARD:-none} (code ${SHA_RC}), not ${TARBALL_SHA256}"
    fi
else
    console "No checksum check of the tarball"
fi
umount "${MOUNT_ROOT}"

# -------------------------------------------------------------------
# Phase 3: Grow partition and ext4
# -------------------------------------------------------------------

# btrfs-convert writes its metadata into the free space of the ext4, and a
# full card has little. Grow the partition and the ext4 first. Both steps
# leave Pi OS bootable.
show 40 "Using full card"

echo ", +" | sfdisk -N 2 "${SD_DEV}" --no-reread 2>/dev/null || true
blockdev --rereadpt "${SD_DEV}" 2>/dev/null || true
sleep 1

show 42 "Checking card"
# e2fsck exit codes 0 and 1 mean clean or fixed; btrfs-convert needs a clean
# fs. A second run can repair what the first run found and did not finish.
E2FSCK_RC=0
for pass in 1 2; do
    set +e
    e2fsck -f -y "${ROOT_DEV}" > /tmp/e2fsck.log 2>&1
    E2FSCK_RC=$?
    set -e
    cat /tmp/e2fsck.log
    [ "${E2FSCK_RC}" -le 1 ] && break
    console "e2fsck run ${pass}: code ${E2FSCK_RC}"
done
[ "${E2FSCK_RC}" -le 1 ] || fail "Card check failed" "e2fsck code ${E2FSCK_RC}"
# Used size in MiB, from the summary line "rootfs: 123/456 files (...),
# 2786543/7654321 blocks". Pi OS makes the ext4 with 4 KiB blocks.
USED_MB=$(awk '/ blocks$/ { split($(NF-1), b, "/"); used = b[1] }
    END { printf "%d", used * 4 / 1024 }' /tmp/e2fsck.log)

show 45 "Using full card"
# -f: the Pi has no RTC, so the initramfs clock is in 1970 and e2fsck stores a
# check time before the last mount. resize2fs would then ask for e2fsck again.
# The check above has just passed.
resize2fs -f "${ROOT_DEV}" || fail "Card resize failed" "resize2fs"

# btrfs-convert keeps each block of Pi OS in ext2_saved/image, so the
# removal of Pi OS frees no space: the new system must fit in the free
# space of the ext4. The files of the tarball are about 3.5 times its size,
# and the btrfs compresses them. 512 MiB is for the btrfs metadata and the
# work files.
mount -t ext4 -o ro "${ROOT_DEV}" "${MOUNT_ROOT}" || fail "Cannot mount root" "after the resize"
FREE_KB=$(df -kP "${MOUNT_ROOT}" 2>/dev/null | awk 'END { if ($4 ~ /^[0-9]+$/) print $4 }')
umount "${MOUNT_ROOT}"
NEED_MB=$(( TARBALL_BYTES * 4 / 1048576 + 512 ))
if [ -n "${FREE_KB}" ]; then
    FREE_MB=$((FREE_KB / 1024))
    console "Free on the root: ${FREE_MB} MiB, needed: ${NEED_MB} MiB"
    [ "${FREE_MB}" -ge "${NEED_MB}" ] \
        || fail "Card too full" "${FREE_MB} MiB free on the root, ${NEED_MB} MiB needed"
else
    console "No free space check: df gave no number"
fi

# -------------------------------------------------------------------
# Phase 4: Convert ext4 to btrfs
# -------------------------------------------------------------------

# btrfs-convert keeps every file, PiFinder_data with the catalog images
# included. It writes the btrfs superblock last, so a failure before the end
# leaves the ext4 intact and the old OS can still boot.
show 48 "Converting card"

# The conversion takes many minutes, and a display that does not move looks
# like a hang: a user who thinks it hangs pulls the power. btrfs-convert
# reads every used data block once to make its checksums, so the step's
# percentage is the data read from the root partition against the used size
# from e2fsck. The output of btrfs-convert is no use for this: it goes to a
# file, so it arrives in 4 KiB blocks, and its inode counter runs past its
# total.
READ_START=$(root_sectors_read)
btrfs-convert -l PIFINDER_SD "${ROOT_DEV}" > /tmp/convert.log 2>&1 &
CONVERT_PID=$!
# A fault in the display of the progress must not end the script while
# btrfs-convert runs: the script would restart into a Pi OS that the end of
# the conversion removes.
set +e
while kill -0 "${CONVERT_PID}" 2>/dev/null; do
    READ_MB=$(( ($(root_sectors_read) - READ_START) / 2048 ))
    if [ "${USED_MB}" -gt 0 ]; then
        DONE_PCT=$(( READ_MB * 100 / USED_MB ))
        [ "${DONE_PCT}" -gt 99 ] && DONE_PCT=99
        show_update "${DONE_PCT}" "Converting card"
    fi
    sleep 5
done
wait "${CONVERT_PID}"
CONVERT_RC=$?
set -e
cat /tmp/convert.log
if [ "${CONVERT_RC}" -ne 0 ]; then
    # The superblock decides, not the exit code: with the btrfs magic on
    # the card, Pi OS cannot start any more.
    has_btrfs_magic && DESTRUCTIVE=1
    fail "Convert failed" "btrfs-convert code ${CONVERT_RC}"
fi

# Point of no return: the root is btrfs now.
DESTRUCTIVE=1
show 58 "Card converted"

else
    # The steps before the conversion are done.
    STAGE_NUM=8
    show 58 "Continuing upgrade"
fi

mount -t btrfs -o compress=zstd:1,noatime "${ROOT_DEV}" "${MOUNT_NEW}" \
    || fail "Cannot mount card" "the btrfs root does not mount"
btrfs filesystem resize max "${MOUNT_NEW}" || true
# btrfs-convert 5.10 (Debian 11) keeps the ext4 label and ignores -l.
btrfs filesystem label "${MOUNT_NEW}" PIFINDER_SD || true
# btrfs-convert 5.10 can store wrong checksums for the parts of the old ext4
# that it moves. Then each read of that part of ext2_saved/image gives an
# I/O error. No file of the new system is in the image, so the migration
# goes on; this line is for the console log.
if dd if="${MOUNT_NEW}/ext2_saved/image" of=/dev/null bs=1024k count=1 2>/dev/null; then
    echo "ext2_saved/image: the first 1 MiB can be read"
else
    echo "ext2_saved/image: the first 1 MiB cannot be read (wrong checksums)"
fi

# Each step records that it is done with an empty file in STATE. A run after
# a power loss skips the steps that are done. The sync first: the record
# must not be on the card before the work of the step is.
STATE="${MOUNT_NEW}/.migration-state"
mkdir -p "${STATE}" || fail "Cannot write to card" "${STATE}"
chmod 700 "${STATE}"
stage_done() {
    [ -e "${STATE}/$1" ]
}
mark_done() {
    sync
    : > "${STATE}/$1" || fail "Cannot write to card" "${STATE}/$1"
}

# -------------------------------------------------------------------
# Phase 5: Keep the settings
# -------------------------------------------------------------------

# The settings of Pi OS go to CARRY on the card: Phase 7 removes Pi OS, and
# a run that continues after a power loss still needs them. Phase 9 puts
# them on the new root. The password hash and the host keys are in CARRY,
# so only root can read it, and the last step deletes it.
show 60 "Saving settings"

CARRY="${STATE}/carry"
if ! stage_done settings; then
    set +e
    rm -rf "${CARRY}"
    mkdir -p "${CARRY}/wifi/nm-connections" "${CARRY}/wifi/raw" "${CARRY}/ssh"
    chmod 700 "${CARRY}"

    # Keyfiles generated by the pre-migration Python step (parses
    # wpa_supplicant.conf on Debian, unit-tested). Bundled into the
    # initramfs at /wifi-staged.
    if [ -d /wifi-staged ]; then
        cp -a /wifi-staged/. "${CARRY}/wifi/nm-connections/" 2>/dev/null
    fi

    # Any NM keyfiles the user already had on Debian — preserved as-is.
    NM_SRC="${MOUNT_NEW}/etc/NetworkManager/system-connections"
    if [ -d "${NM_SRC}" ]; then
        cp -a "${NM_SRC}/." "${CARRY}/wifi/nm-connections/" 2>/dev/null
    fi

    # The Pi OS WiFi files as they are. A keyfile holds the name and the
    # password of a network only. NixOS reads the country, the hidden
    # networks and the other settings from these files at its first boot.
    # The file wifi-kept-complete says that each file that Pi OS had is
    # kept.
    WIFI_KEPT_OK=1
    for f in etc/wpa_supplicant/wpa_supplicant.conf etc/hostapd/hostapd.conf; do
        if [ -f "${MOUNT_NEW}/${f}" ]; then
            cp "${MOUNT_NEW}/${f}" "${CARRY}/wifi/raw/${f##*/}" 2>/dev/null || WIFI_KEPT_OK=0
        fi
    done
    [ "${WIFI_KEPT_OK}" = 1 ] && : > "${CARRY}/wifi-kept-complete"

    # Pi OS stores the hostname in /etc/hostname, the NixOS image reads it
    # from PiFinder_data/hostname. busybox tr has no character classes:
    # '[:space:]' would delete the letters of the set, so name the
    # whitespace characters.
    if [ -s "${MOUNT_NEW}/etc/hostname" ]; then
        head -n1 "${MOUNT_NEW}/etc/hostname" | tr -d ' \t\r\n' > "${CARRY}/hostname"
    fi

    # The access point name: Pi OS keeps it in hostapd.conf, NixOS in
    # PiFinder_data/ap_name.
    if [ -f "${MOUNT_NEW}/etc/hostapd/hostapd.conf" ]; then
        sed -n 's/^ssid=//p' "${MOUNT_NEW}/etc/hostapd/hostapd.conf" | head -n 1 \
            | tr -d '\r\n' > "${CARRY}/ap_name"
    fi

    # Login credentials: the pifinder password hash, the SSH host keys and
    # the user's authorized_keys. NixOS applies them once at the first boot
    # (pifinder-migrated-credentials); the hash and host keys never go into
    # PiFinder_data, which the network share exposes.
    if [ -f "${MOUNT_NEW}/etc/shadow" ]; then
        awk -F: '$1 == "pifinder" {print $2}' "${MOUNT_NEW}/etc/shadow" > "${CARRY}/password-hash"
    fi
    for key in "${MOUNT_NEW}"/etc/ssh/ssh_host_*_key "${MOUNT_NEW}"/etc/ssh/ssh_host_*_key.pub; do
        [ -f "${key}" ] || continue
        cp -p "${key}" "${CARRY}/ssh/" || console "Cannot keep ${key}"
    done
    console "SSH host keys kept: $(ls "${CARRY}/ssh" | wc -l)"
    if [ -f "${MOUNT_NEW}/home/pifinder/.ssh/authorized_keys" ]; then
        cp "${MOUNT_NEW}/home/pifinder/.ssh/authorized_keys" "${CARRY}/authorized_keys"
    fi
    set -e
    mark_done settings
fi

# -------------------------------------------------------------------
# Phase 6: PiFinder_data subvolume
# -------------------------------------------------------------------

# PiFinder_data gets its own subvolume, so an upgrade can snapshot user data
# (ADR 0039). A reflink copy shares the data blocks, so it needs no space.
show 62 "Keeping your data"

HOME_NEW="${MOUNT_NEW}/home/pifinder"
DATA_OLD="${MOUNT_NEW}${PIFINDER_DATA_PATH}"
DATA_SUBVOL="${HOME_NEW}/PiFinder_data.subvol"
if ! stage_done data; then
    mkdir -p "${HOME_NEW}"
    if ! stage_done data-copied; then
        # A subvolume here is a copy that did not finish.
        if [ -e "${DATA_SUBVOL}" ]; then
            btrfs subvolume delete "${DATA_SUBVOL}" \
                || fail "Data copy failed" "cannot delete ${DATA_SUBVOL}"
        fi
        btrfs subvolume create "${DATA_SUBVOL}" \
            || fail "Data copy failed" "cannot create the PiFinder_data subvolume"
        if [ -d "${DATA_OLD}" ]; then
            # gcp is GNU cp from Pi OS: busybox cp has no --reflink.
            gcp -a --reflink=always "${DATA_OLD}/." "${DATA_SUBVOL}/" \
                || fail "Data copy failed" "cannot copy PiFinder_data"
        fi
        mark_done data-copied
    fi
    # The directory goes only while the complete copy is there. With no
    # copy, the directory is the subvolume: the rename is done.
    if [ -d "${DATA_SUBVOL}" ]; then
        rm -rf "${DATA_OLD}" || fail "Data copy failed" "cannot remove the old PiFinder_data"
        mv "${DATA_SUBVOL}" "${DATA_OLD}" || fail "Data copy failed" "cannot rename the subvolume"
    fi
    [ -d "${DATA_OLD}" ] || fail "Data copy failed" "PiFinder_data is not on the card"
    mark_done data
fi

if [ -s "${CARRY}/hostname" ] && [ ! -f "${DATA_OLD}/hostname" ]; then
    cp "${CARRY}/hostname" "${DATA_OLD}/hostname" || true
fi
if [ -s "${CARRY}/ap_name" ] && [ ! -f "${DATA_OLD}/ap_name" ]; then
    cp "${CARRY}/ap_name" "${DATA_OLD}/ap_name" || true
fi

# -------------------------------------------------------------------
# Phase 7: Remove Pi OS
# -------------------------------------------------------------------

# Keep only PiFinder_data, the tarball, the state, and ext2_saved (the ext4
# image that btrfs-convert leaves for rollback; NixOS deletes it after the
# first good boot).
show 64 "Removing old system"

TARBALL_NEW="${MOUNT_NEW}/.migration.tar.zst"
if ! stage_done pios-removed; then
    if [ -f "${MOUNT_NEW}${TARBALL_PATH}" ]; then
        mv "${MOUNT_NEW}${TARBALL_PATH}" "${TARBALL_NEW}" || fail "Cannot move download"
    fi
    [ -f "${TARBALL_NEW}" ] || fail "Download not found" "${TARBALL_NEW}"

    for item in "${MOUNT_NEW}"/* "${MOUNT_NEW}"/.[!.]* "${MOUNT_NEW}"/..?*; do
        [ -e "${item}" ] || [ -L "${item}" ] || continue
        case "$(basename "${item}")" in
            ext2_saved|home|.migration.tar.zst|.migration-state) ;;
            *) rm -rf "${item}" || fail "Cannot remove Pi OS" "${item}" ;;
        esac
    done
    for item in "${MOUNT_NEW}"/home/* "${MOUNT_NEW}"/home/.[!.]*; do
        [ -e "${item}" ] || [ -L "${item}" ] || continue
        [ "$(basename "${item}")" = pifinder ] || rm -rf "${item}"
    done
    for item in "${HOME_NEW}"/* "${HOME_NEW}"/.[!.]* "${HOME_NEW}"/..?*; do
        [ -e "${item}" ] || [ -L "${item}" ] || continue
        [ "$(basename "${item}")" = PiFinder_data ] || rm -rf "${item}"
    done
    mark_done pios-removed
fi

# -------------------------------------------------------------------
# Phase 8: Extract NixOS
# -------------------------------------------------------------------

show 68 "Installing NixOS"

if ! stage_done extracted; then
    [ -f "${TARBALL_NEW}" ] || fail "Download not found" "${TARBALL_NEW}"
    # What an extraction that did not finish left.
    rm -rf "${MOUNT_NEW:?}/rootfs" "${MOUNT_NEW:?}/boot" \
        || fail "Extract failed" "cannot remove the incomplete extraction"

    # The step's percentage is how far zstd has read the tarball: the read
    # position of its file descriptor, against the tarball size.
    TARBALL_BYTES=$(stat -c %s "${TARBALL_NEW}")
    tarball_read_bytes() {
        for fd in /proc/"$1"/fd/*; do
            if [ "$(readlink "${fd}" 2>/dev/null)" = "${TARBALL_NEW}" ]; then
                awk '$1 == "pos:" {print $2}' "/proc/$1/fdinfo/${fd##*/}" 2>/dev/null || echo 0
                return 0
            fi
        done
        echo 0
    }
    rm -f /tmp/extract.fifo
    mkfifo /tmp/extract.fifo
    zstd -dcq "${TARBALL_NEW}" > /tmp/extract.fifo 2> /tmp/extract.log &
    ZSTD_PID=$!
    tar xf /tmp/extract.fifo -C "${MOUNT_NEW}" 2>> /tmp/extract.log &
    TAR_PID=$!
    # The percentage never goes down: once zstd has read the whole tarball
    # and closed it, tar still writes, and the read position is gone.
    LAST_PCT=0
    while kill -0 "${TAR_PID}" 2>/dev/null; do
        READ_BYTES=$(tarball_read_bytes "${ZSTD_PID}")
        if [ -n "${READ_BYTES}" ] && [ "${TARBALL_BYTES}" -gt 0 ]; then
            EXTRACT_PCT=$(awk -v r="${READ_BYTES}" -v t="${TARBALL_BYTES}" \
                'BEGIN { p = int(r * 100 / t); if (p > 99) p = 99; print p }')
            [ "${EXTRACT_PCT}" -gt "${LAST_PCT}" ] && LAST_PCT=${EXTRACT_PCT}
            show_update "${LAST_PCT}" "Installing NixOS"
        fi
        sleep 3
    done
    set +e
    wait "${TAR_PID}"
    TAR_RC=$?
    # tar is gone. With no reader, zstd waits for ever at the pipe.
    [ "${TAR_RC}" -eq 0 ] || kill "${ZSTD_PID}" 2>/dev/null
    wait "${ZSTD_PID}"
    ZSTD_RC=$?
    set -e
    rm -f /tmp/extract.fifo
    cat /tmp/extract.log
    [ "${ZSTD_RC}" -eq 0 ] && [ "${TAR_RC}" -eq 0 ] \
        || fail "Extract failed" "zstd code ${ZSTD_RC}, tar code ${TAR_RC}"
    [ -d "${MOUNT_NEW}/rootfs" ] && [ -d "${MOUNT_NEW}/boot" ] \
        || fail "Extract failed" "the tarball has no rootfs or no boot"
    mark_done extracted
fi
rm -f "${TARBALL_NEW}"

show 78 "Setting up NixOS"

if ! stage_done installed; then
    # The tarball's top-level boot/ is the FIRMWARE partition payload;
    # rootfs/ carries its own non-empty /boot (extlinux + kernels live on
    # the btrfs root). Stage the firmware payload aside first or the rootfs
    # move collides on "boot". With .fw-staging there, that is done, and a
    # boot/ is the one of rootfs.
    if [ ! -e "${MOUNT_NEW}/.fw-staging" ]; then
        mv "${MOUNT_NEW}/boot" "${MOUNT_NEW}/.fw-staging" || fail "Install failed" "cannot stage the firmware files"
    fi

    # Each move is one rename, so an item is in rootfs/ or in its place.
    if [ -d "${MOUNT_NEW}/rootfs" ]; then
        cd "${MOUNT_NEW}/rootfs"
        for item in * .[!.]* ..?*; do
            [ -e "$item" ] || [ -L "$item" ] || continue
            if [ "$item" = home ]; then
                # home/pifinder/PiFinder_data already exists as the subvolume; merge.
                mkdir -p "${MOUNT_NEW}/home"
                cp -a home/. "${MOUNT_NEW}/home/" || fail "Install failed" "cannot merge rootfs/home"
                rm -rf home
                continue
            fi
            mv "$item" "${MOUNT_NEW}/" || fail "Install failed" "cannot move rootfs/${item}"
        done
        cd /
        rmdir "${MOUNT_NEW}/rootfs" || fail "Install failed" "rootfs is not empty after the move"
    fi

    # NetworkManager refuses plugin files not owned by root, so normalise
    # store ownership while the new root is still writable.
    # (fix-nix-store-ownership on NixOS is the runtime backstop.)
    chown -R 0:0 "${MOUNT_NEW}/nix/store" "${MOUNT_NEW}/nix/var/nix/db" 2>/dev/null || true
    chown 0:0 "${MOUNT_NEW}" "${MOUNT_NEW}/home" 2>/dev/null || true
    mark_done installed
fi

# -------------------------------------------------------------------
# Phase 9: WiFi, owners, login, camera
# -------------------------------------------------------------------

# The settings from Phase 5. The new system starts without them too, so no
# fault here stops the migration.
show 82 "Restoring settings"

set +e
NM_DIR="${MOUNT_NEW}/etc/NetworkManager/system-connections"
mkdir -p "${NM_DIR}"
if [ -d "${CARRY}/wifi/nm-connections" ]; then
    cp -a "${CARRY}/wifi/nm-connections/." "${NM_DIR}/" 2>/dev/null
    # NetworkManager refuses keyfiles not owned by root.
    chown -R 0:0 "${NM_DIR}" 2>/dev/null
    chmod 600 "${NM_DIR}"/*.nmconnection 2>/dev/null
fi

# The Pi OS WiFi files, for the first boot of NixOS. The file "complete"
# says that each file that Pi OS had is there.
WIFI_KEPT="${MOUNT_NEW}/var/lib/pifinder/migrated-wifi"
if mkdir -p "${WIFI_KEPT}" 2>/dev/null; then
    chmod 700 "${WIFI_KEPT}" 2>/dev/null
    WIFI_KEPT_OK=1
    [ -e "${CARRY}/wifi-kept-complete" ] || WIFI_KEPT_OK=0
    for f in "${CARRY}"/wifi/raw/*; do
        [ -f "${f}" ] || continue
        cp "${f}" "${WIFI_KEPT}/" 2>/dev/null || WIFI_KEPT_OK=0
    done
    chown -R 0:0 "${WIFI_KEPT}" 2>/dev/null
    chmod 600 "${WIFI_KEPT}"/* 2>/dev/null
    [ "${WIFI_KEPT_OK}" = 1 ] && : > "${WIFI_KEPT}/complete" 2>/dev/null
fi

# pifinder user: UID 1000, GID 100 (users) on NixOS
chown -R 1000:100 "${HOME_NEW}" 2>/dev/null

# Login credentials.
MIGRATED="${MOUNT_NEW}/var/lib/pifinder/migrated"
mkdir -p "${MIGRATED}"
chmod 700 "${MIGRATED}"
[ -s "${CARRY}/password-hash" ] && cp "${CARRY}/password-hash" "${MIGRATED}/password-hash"
if ls "${CARRY}"/ssh/ssh_host_* >/dev/null 2>&1; then
    mkdir -p "${MIGRATED}/ssh"
    cp -p "${CARRY}"/ssh/ssh_host_* "${MIGRATED}/ssh/" || console "Cannot restore the SSH host keys"
fi
chown -R 0:0 "${MIGRATED}"
if [ -s "${CARRY}/authorized_keys" ]; then
    mkdir -p "${HOME_NEW}/.ssh"
    cp "${CARRY}/authorized_keys" "${HOME_NEW}/.ssh/authorized_keys"
    chown -R 1000:100 "${HOME_NEW}/.ssh"
    chmod 700 "${HOME_NEW}/.ssh"
    chmod 600 "${HOME_NEW}/.ssh/authorized_keys"
fi

# Camera type from Phase 1; first boot selects the matching boot entry.
if [ -n "${CAMERA_TYPE}" ]; then
    mkdir -p "${MOUNT_NEW}/var/lib/pifinder"
    echo "${CAMERA_TYPE}" > "${MOUNT_NEW}/var/lib/pifinder/camera-type"
fi
set -e

# -------------------------------------------------------------------
# Phase 10: Firmware partition
# -------------------------------------------------------------------

# The firmware partition feeds the RPi firmware + U-Boot; extlinux.conf and
# the kernels live on the btrfs root (U-Boot reads them from mmc 0:2).
# Until here the firmware partition starts this script. From the format
# until the copy is on the card, nothing can start: a power loss in these
# seconds needs a new card image. So each check comes first, and the new
# root is on the card before the format. A write that fails is different:
# the Pi OS files go back, and the next power-on starts this script again.
show 88 "Setting up boot"

FW_STAGING="${MOUNT_NEW}/.fw-staging"
if [ ! -f "${FW_STAGING}/config.txt" ]; then
    ls -lR "${FW_STAGING}" >&2 || true
    fail "No firmware files" "config.txt is not in the firmware files"
fi
if [ ! -f "${MOUNT_NEW}/boot/extlinux/extlinux.conf" ]; then
    ls -lR "${MOUNT_NEW}/boot" >&2 || true
    fail "No extlinux.conf" "extlinux.conf is not on the root"
fi
FW_KB=$(du -sk "${FW_STAGING}" | awk '{print $1}')
BOOT_KB=$(( $(cat "/sys/class/block/${BOOT_DEV##*/}/size") / 2 ))
# 8 MiB for the tables of the FAT and the rounding to clusters.
[ $((FW_KB + 8192)) -lt "${BOOT_KB}" ] \
    || fail "Boot part too small" "firmware files ${FW_KB} KiB, partition ${BOOT_KB} KiB"

mkdir -p "${MOUNT_BOOT}"
# A copy of the Pi OS files of the firmware partition, on the root. The
# migration goes on without it; then a write that fails has no way back.
FAT_PIOS="${STATE}/fat-pios"
save_pios_firmware() {
    rm -rf "${FAT_PIOS}" || return 1
    mkdir -p "${FAT_PIOS}" || return 1
    mount -t vfat -o ro "${BOOT_DEV}" "${MOUNT_BOOT}" || return 1
    if ! cp -r "${MOUNT_BOOT}/." "${FAT_PIOS}/"; then
        umount "${MOUNT_BOOT}" 2>/dev/null || true
        return 1
    fi
    umount "${MOUNT_BOOT}" || return 1
    [ -f "${FAT_PIOS}/config.txt" ] || return 1
}
if ! stage_done fat-saved; then
    if save_pios_firmware; then
        mark_done fat-saved
    else
        console "Cannot keep the Pi OS files of the firmware partition"
        rm -rf "${FAT_PIOS}" || true
    fi
fi
sync

# Format, copy the files of directory $1, then read each file back from
# the card.
write_firmware() {
    umount "${MOUNT_BOOT}" 2>/dev/null || true
    mkfs.vfat -F 32 -n FIRMWARE "${BOOT_DEV}" || return 1
    mount -t vfat "${BOOT_DEV}" "${MOUNT_BOOT}" || return 1
    if ! cp -r "$1/." "${MOUNT_BOOT}/"; then
        umount "${MOUNT_BOOT}" 2>/dev/null || true
        return 1
    fi
    sync
    umount "${MOUNT_BOOT}" || return 1
    echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true
    mount -t vfat -o ro "${BOOT_DEV}" "${MOUNT_BOOT}" || return 1
    if [ ! -f "${MOUNT_BOOT}/config.txt" ]; then
        umount "${MOUNT_BOOT}" 2>/dev/null || true
        return 1
    fi
    if command -v cmp >/dev/null 2>&1; then
        if ! (cd "$1" && find . -type f) | while IFS= read -r f; do
            cmp -s "$1/${f}" "${MOUNT_BOOT}/${f}" || {
                console "Not the same on the firmware partition: ${f}"
                exit 1
            }
        done; then
            umount "${MOUNT_BOOT}" 2>/dev/null || true
            return 1
        fi
    fi
    umount "${MOUNT_BOOT}" || return 1
}
write_firmware "${FW_STAGING}" || {
    console "The firmware partition is not correct. Second try."
    write_firmware "${FW_STAGING}" || {
        if stage_done fat-saved && write_firmware "${FAT_PIOS}"; then
            fail "Boot write failed" "cannot write the firmware partition; the Pi OS files are back"
        fi
        NO_RETRY=1
        fail "Boot write failed" "cannot write the firmware partition; it has no files that start"
    }
}

show 92 "Cleaning up"
# The migration is done. The state and the firmware files go; NixOS removes
# them at its first boot if the power stops here.
rm -rf "${STATE}" "${FW_STAGING}" || true

show 95 "Saving to card"
sync
umount "${MOUNT_NEW}" 2>/dev/null || true

show 100 "Done, restarting"
sleep 3

# Success: disarm the failure trap before the deliberate reboot.
trap - EXIT
echo "Rebooting into NixOS..." > /dev/console 2>/dev/null || true
reboot -f
