# pifinder-diagnostics EVENT [DETAIL] [ATTACHMENT]: write one diagnostics
# record (ADR 0038). Each failure path calls it: the upgrade, the watchdog
# and the space guard. A record is plain text: the event, the generation,
# the free space, the state of pifinder.service, the attachment (for
# example the upgrade error) and the end of the journal.
#
# The record goes to three places, so that it can be read in each state:
# - FW/PIFINDER-DIAG.TXT (newest) and FW/diagnostics/ (newest KEEP) on the
#   FAT partition. Any PC with a card reader can read them with no network,
#   and secondary reboot events do not erase the original fault.
# - DIR (/var/lib/pifinder/diagnostics), the newest KEEP records. The
#   recovery screen and the web log download read it.
# - DATA (PiFinder_data/diagnostics), the newest KEEP records, written as
#   the pifinder user. The Samba share shows it when the app does not run.
#
# The record is staged in tmpfs (/run) first and copied independently to
# each place, so a full or read-only root partition never prevents writing
# to the FAT partition.
#
# A failure path calls this script, so it never stops that path: it always
# exits 0. Each record is at most MAX bytes. The environment variables
# PIFINDER_DIAG_DIR, PIFINDER_DIAG_FIRMWARE, PIFINDER_DIAG_DATA and
# PIFINDER_DIAG_TMP replace the locations in tests.
{ pkgs }:

pkgs.writeShellApplication {
  name = "pifinder-diagnostics";
  runtimeInputs = with pkgs; [ coreutils findutils gnugrep util-linux systemd btrfs-progs ];
  # No errexit: a step that fails must not stop the next ones.
  bashOptions = [ "nounset" "pipefail" ];
  text = ''
    EVENT=''${1:-unknown}
    DETAIL=''${2:-}
    ATTACH=''${3:-}
    DIR=''${PIFINDER_DIAG_DIR:-/var/lib/pifinder/diagnostics}
    FW=''${PIFINDER_DIAG_FIRMWARE:-/boot/firmware}
    DATA=''${PIFINDER_DIAG_DATA:-/home/pifinder/PiFinder_data/diagnostics}
    STAGE_DIR=''${PIFINDER_DIAG_TMP:-/run}
    KEEP=5
    MAX=1048576

    # Pick a UTC filename timestamp strictly newer than any existing record.
    # The Pi has no RTC: an offline reboot can start with an earlier clock,
    # which would cause sort-by-name pruning to drop the newest record or hide
    # it from recovery mode. Same-second calls also stay distinct.
    NOW_EPOCH=$(date -u +%s)
    MAX_EPOCH=0
    for folder in "$DIR" "$FW/diagnostics"; do
      [ -d "$folder" ] || continue
      LATEST=$(find "$folder" -maxdepth 1 -type f -regextype posix-extended \
        -regex '.*/[0-9]{8}-[0-9]{6}-[a-z-]+\.txt' -printf '%f\n' 2>/dev/null \
        | sort -r | head -n 1 || true)
      if [ -n "$LATEST" ]; then
        STAMP="''${LATEST:0:4}-''${LATEST:4:2}-''${LATEST:6:2} ''${LATEST:9:2}:''${LATEST:11:2}:''${LATEST:13:2}"
        EPOCH=$(date -u -d "$STAMP" +%s 2>/dev/null || echo 0)
        if [ "$EPOCH" -gt "$MAX_EPOCH" ]; then
          MAX_EPOCH=$EPOCH
        fi
      fi
    done
    if [ "$NOW_EPOCH" -le "$MAX_EPOCH" ]; then
      NAME_EPOCH=$((MAX_EPOCH + 1))
    else
      NAME_EPOCH=$NOW_EPOCH
    fi
    NAME="$(date -u -d "@$NAME_EPOCH" +%Y%m%d-%H%M%S)-$EVENT.txt"

    record() {
      CURRENT=$(readlink -f /run/current-system)
      STATE="not confirmed"
      grep -qxF "$CURRENT" /var/lib/pifinder/confirmed-generations 2>/dev/null \
        && STATE="confirmed"
      RECOVERY=no
      [ -e /run/pifinder-recovery-mode ] && RECOVERY=yes
      SYNCED=$(timedatectl show -p NTPSynchronized --value 2>/dev/null || echo unknown)
      echo "PiFinder diagnostics record"
      echo "Event:         $EVENT"
      echo "Detail:        $DETAIL"
      echo "Time (UTC):    $(date -u '+%Y-%m-%d %H:%M:%S') (synced: $SYNCED)"
      echo "Running:       $CURRENT ($STATE)"
      echo "Boot default:  $(readlink -f /nix/var/nix/profiles/system)"
      echo "Recovery mode: $RECOVERY"
      echo "Build:         $(cat /var/lib/pifinder/current-build.json 2>/dev/null)"
      echo
      echo "== Free space =="
      df -h / /nix/store /home/pifinder/PiFinder_data "$FW" 2>&1
      echo
      echo "== Btrfs usage =="
      btrfs filesystem usage / 2>&1
      echo
      echo "== pifinder.service =="
      systemctl status pifinder.service --no-pager --lines 0 2>&1
      if [ -n "$ATTACH" ] && [ -r "$ATTACH" ]; then
        echo
        echo "== $ATTACH =="
        cat "$ATTACH"
      fi
      echo
      echo "== Journal: kernel warnings/errors, this boot =="
      journalctl -b -k -p warning --no-pager -n 100 2>&1
      echo
      echo "== Journal: pifinder.service, last 200 lines =="
      journalctl -b -u pifinder.service --no-pager -n 200 2>&1
      echo
      echo "== Journal: pifinder-upgrade.service, last 100 lines =="
      journalctl -b -u pifinder-upgrade.service --no-pager -n 100 2>&1
      echo
      echo "== Journal: this boot, last 300 lines =="
      journalctl -b --no-pager -n 300 2>&1
    }

    # Delete all but the KEEP newest records in the folder $1, as user $2.
    prune() {
      local old
      find "$1" -maxdepth 1 -type f -regextype posix-extended \
        -regex '.*/[0-9]{8}-[0-9]{6}-[a-z-]+\.txt' -printf '%f\n' 2>/dev/null \
        | sort -r | tail -n +$((KEEP + 1)) | while read -r old; do
          runuser -u "$2" -- rm -f -- "$1/$old"
        done
    }

    # Atomic copy of $STAGE to $1 with sync (for FAT).
    copy_synced() {
      local dest=$1
      if cp "$STAGE" "$dest.tmp" \
        && sync -f "$dest.tmp" \
        && mv -f "$dest.tmp" "$dest"; then
        sync -f "$dest"
        return 0
      fi
      rm -f "$dest.tmp"
      return 1
    }

    # Stage in tmpfs (/run) so a full or read-only root partition cannot block
    # writing the record to the separate FAT partition.
    STAGE=$(mktemp "$STAGE_DIR/.pifinder-diag.XXXXXX" 2>/dev/null \
      || mktemp "/tmp/.pifinder-diag.XXXXXX" 2>/dev/null || true)
    if [ -z "$STAGE" ]; then
      echo "pifinder-diagnostics: cannot create staging file" >&2
      exit 0
    fi
    trap 'rm -f "$STAGE"' EXIT

    # head stops a long record at MAX bytes; the pipe then fails on purpose,
    # so the check is on the file, not on the exit code of the pipe.
    record 2> /dev/null | head -c "$MAX" > "$STAGE"
    if [ ! -s "$STAGE" ]; then
      echo "pifinder-diagnostics: empty record" >&2
      exit 0
    fi

    # 1. The FAT partition: newest at the root plus KEEP newest in diagnostics/.
    if mountpoint -q "$FW"; then
      if copy_synced "$FW/PIFINDER-DIAG.TXT"; then
        echo "pifinder-diagnostics: wrote $FW/PIFINDER-DIAG.TXT"
      else
        echo "pifinder-diagnostics: cannot copy to $FW/PIFINDER-DIAG.TXT" >&2
      fi
      if mkdir -p "$FW/diagnostics" && copy_synced "$FW/diagnostics/$NAME"; then
        prune "$FW/diagnostics" root
      else
        echo "pifinder-diagnostics: cannot copy to $FW/diagnostics/$NAME" >&2
      fi
    fi

    # 2. /var/lib/pifinder/diagnostics (recovery screen + web log download).
    if mkdir -p "$DIR" \
      && cp "$STAGE" "$DIR/.$NAME.tmp" \
      && mv -f "$DIR/.$NAME.tmp" "$DIR/$NAME"; then
      prune "$DIR" root
      echo "pifinder-diagnostics: wrote $DIR/$NAME"
    else
      rm -f "$DIR/.$NAME.tmp" 2>/dev/null || true
      echo "pifinder-diagnostics: cannot write $DIR/$NAME" >&2
    fi

    # 3. The data folder belongs to the pifinder user: write as that user, so
    # that root never opens a path in it and a symlink cannot redirect the
    # write.
    if id pifinder > /dev/null 2>&1; then
      if runuser -u pifinder -- mkdir -p "$DATA" \
        && runuser -u pifinder -- tee "$DATA/$NAME" < "$STAGE" > /dev/null; then
        prune "$DATA" pifinder
      else
        echo "pifinder-diagnostics: cannot copy to $DATA" >&2
      fi
    fi
    exit 0
  '';
}
