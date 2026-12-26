{ pkgs }:
# Completes the WiFi networks of a device that came from Pi OS (ADR 0039).
#
# This script finds the Pi OS files wpa_supplicant.conf and hostapd.conf.
# python/PiFinder/wifi_repair.py then sets the WiFi country and writes each
# network again. It reads the files and makes each keyfile with
# python/PiFinder/pios_wifi.py, which the converter on Pi OS also uses, and
# with the WiFi rules of python/PiFinder/wifi_spec.py.
#
# Where the Pi OS files come from, in this order:
# 1. /var/lib/pifinder/migrated-wifi, where the migration of Pi OS 2.6.5 and
#    later keeps a copy of both files. The file "complete" there says that
#    the copy has all the files that Pi OS had.
# 2. /ext2_saved/image, the old ext4 file system, which stays on the card
#    until the cleanup deletes it.
# 3. A repaired copy of that image. btrfs-convert 5.10 (Pi OS) moves the
#    ranges of the ext4 where btrfs keeps its superblocks, and it can store
#    wrong checksums for the moved data. The data on the card is correct, but
#    each read gives an I/O error, so the image does not mount.
# When no source can be read, NetworkManager does not answer, or no keyfile
# can be written, the script does not mark the repair as done, and the next
# start tries again.
#
# The journal of the migration system is in RAM only, so each message also
# goes to PiFinder_data/logs/network.log.
let
  # The 3 modules as the package PiFinder. They use the standard library
  # only, so a Python without packages runs them.
  modules = pkgs.runCommand "pifinder-wifi-repair-python" { } ''
    mkdir -p $out/PiFinder
    touch $out/PiFinder/__init__.py
    cp ${../../python/PiFinder/wifi_spec.py} $out/PiFinder/wifi_spec.py
    cp ${../../python/PiFinder/pios_wifi.py} $out/PiFinder/pios_wifi.py
    cp ${../../python/PiFinder/wifi_repair.py} $out/PiFinder/wifi_repair.py
  '';
in
pkgs.writeShellApplication {
  name = "pifinder-wifi-repair";
  runtimeInputs = with pkgs; [
    coreutils gawk util-linux networkmanager iw btrfs-progs e2fsprogs
  ];
  text = ''
    image=/ext2_saved/image
    copy=$image.repaired
    state=/var/lib/pifinder
    staged=$state/migrated-wifi
    logfile=/home/pifinder/PiFinder_data/logs/network.log
    mnt=""
    log() {
      echo "wifi-repair: $*"
      mkdir -p "''${logfile%/*}" 2>/dev/null || return 0
      echo "$(date -u +%FT%T) wifi-repair: $*" >> "$logfile" 2>/dev/null || true
    }
    # The EXIT trap calls it.
    # shellcheck disable=SC2329
    cleanup() {
      if [ -n "$mnt" ]; then
        umount "$mnt" 2>/dev/null || true
        rmdir "$mnt" 2>/dev/null || true
      fi
      rm -f "$copy"
    }
    trap cleanup EXIT
    # The repair is done: no later start runs it again. The kept files hold
    # the WiFi passwords, so they go.
    finish() {
      mkdir -p "$state"
      touch "$state/wifi-repaired"
      rm -rf "$staged"
      exit 0
    }

    # Mounts the ext4 image $1. A file in a range with wrong checksums can
    # be there and still not be readable, so read both files; any error
    # other than a missing file fails the mount.
    mount_image() {
      local f err
      mnt=$(mktemp -d)
      if err=$(LC_ALL=C mount -t ext4 -o ro,loop,noload "$1" "$mnt" 2>&1); then
        for f in "$mnt/etc/wpa_supplicant/wpa_supplicant.conf" "$mnt/etc/hostapd/hostapd.conf"; do
          if ! err=$(LC_ALL=C cat "$f" 2>&1 >/dev/null); then
            case "$err" in
              *"No such file or directory"*) ;;
              *)
                log "cannot read ''${f#"$mnt"} in $1: ''${err//$'\n'/; }"
                f=""
                break
                ;;
            esac
          fi
        done
        [ -z "$f" ] || return 0
        umount "$mnt" 2>/dev/null || true
      else
        log "cannot mount $1: ''${err//$'\n'/; }"
      fi
      rmdir "$mnt" 2>/dev/null || true
      mnt=""
      return 1
    }

    # Makes $copy, a copy of the image that can be read. The image inode is
    # read-only, also for root, so the copy is a reflink copy (it shares the
    # data, and needs no space). Each range that btrfs-convert moved is
    # written into the copy again, read from the card itself, which gives
    # the range a correct checksum. The ranges are those of the btrfs
    # superblocks: 1 MiB at 0, and 64 KiB at 64 MiB and at 256 GiB.
    # filefrag gives the btrfs address of each extent; btrfs-map-logical
    # gives the place of that address on the card. An extent is in one
    # piece on the card.
    repair_copy() {
      local dev blocks extents range first count lstart pstart len a b phys err
      if ! dev=$(findmnt -no SOURCE -T "$image"); then
        log "repair copy: cannot find mount source for $image"
        return 1
      fi
      dev=''${dev%%\[*}
      if [ ! -b "$dev" ]; then
        log "repair copy: $dev is not a block device"
        return 1
      fi
      rm -f "$copy"
      if ! err=$(LC_ALL=C cp --reflink=always "$image" "$copy" 2>&1); then
        log "repair copy: reflink copy of $image failed: ''${err//$'\n'/; }"
        return 1
      fi
      chmod 600 "$copy" || return 1
      blocks=$(( $(stat -c %s "$copy") / 4096 ))
      # One line per extent, in blocks of 4 KiB: the place in the file, the
      # btrfs address, the length.
      extents=$(filefrag -v -b4096 "$copy" 2>/dev/null \
        | awk '/^ *[0-9]+:/ { gsub(/\.\.|:/, " "); print $2, $4, $6 }') || true
      if [ -z "$extents" ]; then
        log "repair copy: filefrag gave no extents for $copy"
        return 1
      fi
      for range in "0 256" "16384 16" "67108864 16"; do
        read -r first count <<< "$range"
        [ "$first" -lt "$blocks" ] || continue
        while read -r lstart pstart len; do
          a=$(( lstart > first ? lstart : first ))
          b=$(( lstart + len < first + count ? lstart + len : first + count ))
          [ "$a" -lt "$b" ] || continue
          phys=$(btrfs-map-logical -l $(( (pstart + a - lstart) * 4096 )) "$dev" 2>/dev/null \
            | awk '!found && match($0, / physical ([0-9]+) device /, m) { print m[1]; found = 1 }') || true
          if [ -z "$phys" ] || [ $(( phys % 4096 )) -ne 0 ]; then
            log "repair copy: cannot map logical offset $(( (pstart + a - lstart) * 4096 )) on $dev"
            return 1
          fi
          if ! err=$(LC_ALL=C dd if="$dev" of="$copy" bs=4096 skip=$(( phys / 4096 )) seek="$a" \
            count=$(( b - a )) conv=notrunc status=none 2>&1); then
            log "repair copy: dd failed for blocks $a..$b: ''${err//$'\n'/; }"
            return 1
          fi
        done <<< "$extents"
      done
    }

    if [ -e "$staged/complete" ]; then
      wpa=$staged/wpa_supplicant.conf
      hostapd=$staged/hostapd.conf
      log "Pi OS WiFi files: the copy that the migration kept"
    elif [ -e "$image" ] && mount_image "$image"; then
      wpa=$mnt/etc/wpa_supplicant/wpa_supplicant.conf
      hostapd=$mnt/etc/hostapd/hostapd.conf
      log "Pi OS WiFi files: $image"
    elif [ -e "$image" ] && repair_copy && mount_image "$copy"; then
      wpa=$mnt/etc/wpa_supplicant/wpa_supplicant.conf
      hostapd=$mnt/etc/hostapd/hostapd.conf
      log "Pi OS WiFi files: a repaired copy of $image, which has wrong checksums"
    elif [ -d "$staged" ]; then
      # Not all files were kept, and the image gives none: use what is there.
      wpa=$staged/wpa_supplicant.conf
      hostapd=$staged/hostapd.conf
      log "Pi OS WiFi files: the incomplete copy that the migration kept"
    elif [ -e "$image" ]; then
      log "cannot read the Pi OS files in $image; the networks stay as the migration converted them"
      exit 0
    else
      exit 0
    fi

    # 0: the repair is done. 75: retry at the next start (NetworkManager
    # did not answer, or no keyfile could be written).
    rc=0
    PYTHONPATH=${modules} ${pkgs.python3Minimal}/bin/python3 -B -P -m PiFinder.wifi_repair \
      --wpa-conf "$wpa" --hostapd-conf "$hostapd" --state "$state" \
      --connections /etc/NetworkManager/system-connections --log "$logfile" || rc=$?
    case "$rc" in
      0) finish ;;
      75) exit 0 ;;
      *)
        log "wifi_repair exited with code $rc; the next start tries again"
        exit "$rc"
        ;;
    esac
  '';
}
