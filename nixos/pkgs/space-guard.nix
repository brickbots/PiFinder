# pifinder-space-guard [LOW_BYTES]: when the free space of /nix/store is
# below LOW_BYTES, delete the store paths that no generation uses and the
# delta work files. The pifinder-space-guard unit runs it before the app
# starts (nixos/services.nix). All generations are garbage collector roots,
# so no generation is lost. When it deletes paths, it writes a diagnostics
# record (nixos/pkgs/diagnostics.nix).
{ pkgs, lowSpaceBytes, diagnostics, bootSplash ? null }:

pkgs.writeShellApplication {
  name = "pifinder-space-guard";
  runtimeInputs = (with pkgs; [ nix coreutils gnugrep ])
    ++ [ diagnostics ]
    ++ pkgs.lib.optional (bootSplash != null) bootSplash;
  text = ''
    LOW=''${1:-${toString lowSpaceBytes}}
    free_bytes() { df --output=avail -B1 /nix/store | tail -n 1 | tr -d ' '; }
    FREE=$(free_bytes)
    if [ "$FREE" -ge "$LOW" ]; then
      exit 0
    fi
    echo "SD card full: $FREE bytes free. Deleting unused store paths."
    if command -v boot-splash > /dev/null 2>&1; then
      boot-splash --message "SD CARD FULL" "FREEING SPACE" "PLEASE WAIT" || true
    fi
    HAD_DELTA=0
    if [ -e /var/lib/pifinder/delta-work ]; then
      HAD_DELTA=1
      rm -rf /var/lib/pifinder/delta-work
    fi
    GC_OUT=$(nix-store --gc 2>&1 || echo "nix-store --gc failed")
    echo "$GC_OUT"
    AFTER=$(free_bytes)
    echo "$AFTER bytes free now."
    # Only write a diagnostics record when space or files were actually
    # reclaimed, so repeated boots on a full card do not push older faults
    # out of the diagnostics history.
    if [ "$AFTER" -gt "$FREE" ] || [ "$HAD_DELTA" = 1 ] \
      || echo "$GC_OUT" | grep -Eq '^[1-9][0-9]* store paths deleted'; then
      pifinder-diagnostics space-freed "SD card full: $FREE bytes free before, $AFTER after"
    fi
  '';
}
