# The camera switch scripts (nixos/services.nix).
#
# The base system boots baseCamera. It has one specialisation for each other
# camera. The device tree of a camera loads only at boot, so a camera switch
# writes the boot menu and reboots.
#
#   set-extlinux-default CAMERA    point the extlinux DEFAULT at the boot
#                                  entry of CAMERA
#   pifinder-switch-camera CAMERA  make CAMERA the boot camera and reboot
#
# Each system has its own copy of the scripts. isSpecialisation is true in
# the copy of a specialisation. The scripts never use the camera of the
# system that runs them: a specialisation has a different camera than the
# base system.
#
# The VM test nixos/tests/camera-switch gives currentSystem and reboot.
{
  pkgs,
  baseCamera,
  isSpecialisation,
  currentSystem ? "/run/current-system",
  reboot ? "${pkgs.systemd}/bin/systemctl reboot",
}:
let
  # Point the extlinux DEFAULT at the boot entry of a camera. Run it after the
  # switch-to-configuration of that camera's system: the builder then writes
  # that system as nixos-default. On each fault the script keeps the
  # DEFAULT that is there and exits 0.
  set-extlinux-default = pkgs.writeShellScriptBin "set-extlinux-default" ''
    set -euo pipefail
    CAM="''${1:?usage: set-extlinux-default <camera>}"
    CONF=/boot/extlinux/extlinux.conf

    [ -f "$CONF" ] || { echo "set-extlinux-default: $CONF missing" >&2; exit 0; }

    if [ "$CAM" = "${baseCamera}" ]; then
      # The base camera is the builder's own default entry.
      TARGET=nixos-default
    else
      # Highest-numbered generation carrying this camera's specialisation entry.
      TARGET=$(grep -oE "^LABEL nixos-[0-9]+-$CAM" "$CONF" \
        | sed 's/^LABEL //' | sort -t- -k2,2n | tail -n1 || true)
    fi

    if [ -z "$TARGET" ] || ! grep -qx "LABEL $TARGET" "$CONF"; then
      echo "set-extlinux-default: no boot entry for '$CAM'; DEFAULT left unchanged" >&2
      exit 0
    fi

    TMP="$CONF.tmp.$$"
    sed "s/^DEFAULT .*/DEFAULT $TARGET/" "$CONF" > "$TMP"
    # Install the file only with exactly one DEFAULT that names a real LABEL.
    # A bad extlinux.conf stops the next boot.
    if [ "$(grep -c '^DEFAULT ' "$TMP")" = "1" ] && grep -qx "LABEL $TARGET" "$TMP"; then
      mv "$TMP" "$CONF"
      sync
      echo "set-extlinux-default: DEFAULT -> $TARGET" >&2
    else
      rm -f "$TMP"
      echo "set-extlinux-default: sanity check failed; DEFAULT left unchanged" >&2
      exit 0
    fi
  '';

  # Make a camera the boot camera and reboot. The script works from the base
  # system and from each specialisation, also when a rollback set the system
  # profile to a specialisation.
  pifinder-switch-camera = pkgs.writeShellScriptBin "pifinder-switch-camera" ''
    set -euo pipefail
    CAM="''${1:?usage: pifinder-switch-camera <camera>}"
    PERSIST=/var/lib/pifinder/camera-type
    PROFILE=/nix/var/nix/profiles/system
    CURRENT=$(readlink -f ${currentSystem})

    # Exit 0 when $2 is a specialisation of the system $1.
    is_specialisation_of() {
      for S in "$1"/specialisation/*; do
        [ -e "$S" ] || continue
        [ "$(readlink -f "$S")" = "$2" ] && return 0
      done
      return 1
    }

    # Print the base system of the specialisation $1. The search looks at the
    # system profile generations, newest first, and then at each store path
    # that refers to $1.
    base_of() {
      for G in $(ls -d "$PROFILE"-*-link 2>/dev/null | sort -t- -k2 -rn) \
               $(${pkgs.nix}/bin/nix-store --query --referrers "$1" 2>/dev/null); do
        G=$(readlink -f "$G")
        if is_specialisation_of "$G" "$1"; then
          echo "$G"
          return 0
        fi
      done
      return 1
    }

    if [ "${pkgs.lib.boolToString isSpecialisation}" = true ]; then
      if ! BASE=$(base_of "$CURRENT"); then
        echo "Cannot switch the camera: no base system found for $CURRENT" >&2
        exit 1
      fi
    else
      BASE=$CURRENT
    fi

    # Accept only the base camera or a camera with a specialisation.
    if [ "$CAM" = "${baseCamera}" ]; then
      TARGET=$BASE
    elif [ -d "$BASE/specialisation/$CAM" ]; then
      TARGET=$(readlink -f "$BASE/specialisation/$CAM")
    else
      echo "Unknown camera: $CAM" >&2
      exit 1
    fi

    # A rollback can set the profile to a specialisation. Such a generation
    # has no boot entry for the other cameras. Set the profile to the base
    # system again.
    if is_specialisation_of "$BASE" "$(readlink -f "$PROFILE")"; then
      ${pkgs.nix}/bin/nix-env -p "$PROFILE" --set "$BASE"
    fi

    # The switch-to-configuration of the camera's system writes the boot
    # menu with that system as nixos-default. The builder sets DEFAULT to
    # nixos-default, so the next boot uses the camera's system. 'boot' mode
    # touches no running services.
    "$TARGET/bin/switch-to-configuration" boot
    mkdir -p "$(dirname "$PERSIST")"
    echo "$CAM" > "$PERSIST"

    # Device-tree overlays load only at boot, so apply the new camera by
    # rebooting into its entry.
    exec ${reboot}
  '';
in
{
  inherit set-extlinux-default pifinder-switch-camera;
}
