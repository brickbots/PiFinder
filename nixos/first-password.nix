# The password of the pifinder user, for the web interface, SSH and sudo
# (ADR 0055).
#
# A new SD image has the file password-provision (flake.nix). The first boot
# then makes a random password for this device, before SSH and the app start.
# An update or a migration does not have that file, so it keeps its password.
#
# The app shows the password on its Web Password screen, so the text is in a
# file that only the pifinder user can read. It is not in PiFinder_data,
# because that folder is a guest Samba share. sys_utils.change_password makes
# the file empty.
{ pkgs, ... }:
{
  systemd.tmpfiles.rules = [ "d /var/lib/pifinder/login 0700 pifinder users -" ];

  systemd.services.pifinder-first-password = {
    description = "Make a password for this PiFinder";
    after = [ "pifinder-password-usable.service" ];
    before = [ "sshd.service" "systemd-user-sessions.service" "pifinder.service" ];
    wantedBy = [ "multi-user.target" ];
    unitConfig.ConditionPathExists = "/var/lib/pifinder/password-provision";
    serviceConfig = {
      Type = "oneshot";
      UMask = "0077";
    };
    path = with pkgs; [ coreutils shadow ];
    script = ''
      file=/var/lib/pifinder/login/password

      # The set has no characters that look the same (0 O, 1 I l). The file
      # comes first: after a power loss, the next boot uses the same password.
      if [ ! -s "$file" ]; then
        new=$(LC_ALL=C tr -dc 'a-hjkmnp-z2-9' < /dev/urandom | head -c 12 | fold -w 4 | paste -sd - -)
        [ "''${#new}" -eq 14 ] || { echo "no random password"; exit 1; }
        tmp=$(mktemp "$file.XXXXXX")
        printf '%s\n' "$new" > "$tmp"
        chown pifinder:users "$tmp"
        mv -f "$tmp" "$file"
        sync
      fi
      printf 'pifinder:%s\n' "$(cat "$file")" | chpasswd
      sync
      rm -f /var/lib/pifinder/password-provision
      # Without this, a power loss can bring the file back, and the next boot
      # would replace a password that the user changed.
      sync
      echo "made a password for the pifinder user"
    '';
  };
}
