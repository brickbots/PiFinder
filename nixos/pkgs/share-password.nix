# The password of the SMB share is the login password of the pifinder user
# (ADR 0072). Samba cannot check a password against /etc/shadow, so it has its
# own copy. These two scripts keep that copy equal. Both run as root.
#
# pifinder-set-password         new password on stdin: sets login and share.
# pifinder-share-password sync  login password on stdin: gives it to the share
#                               when the share does not have it.
# pifinder-share-password check gives the share the password that the device
#                               knows. If the user set a password that the device
#                               does not know, the share gets no login until the
#                               next `sync`, so an old password never stays valid.
{ pkgs }:
let
  common = ''
    set -euo pipefail
    export PATH=${
      pkgs.lib.makeBinPath [
        pkgs.coreutils
        pkgs.gnugrep
        pkgs.linux-pam
        pkgs.samba
        pkgs.shadow
        pkgs.util-linux
      ]
    }
    umask 077
    KNOWN_PASSWORD=/var/lib/pifinder/login/password
    OLD_DEFAULT_PASSWORD=solveit
    # The checksum of the login hash that the share password belongs to.
    MARKER=/var/lib/samba/private/pifinder-login
    mkdir -p /var/lib/samba/private

    exec 9> /run/pifinder-share-password.lock
    flock 9

    login_id() {
      grep '^pifinder:' /etc/shadow | cut -d: -f2 | sha256sum | cut -d' ' -f1
    }
    is_login_password() {
      printf '%s\0' "$1" | unix_chkpwd pifinder nonull
    }
    is_in_sync() {
      [ "$(cat "$MARKER" 2>/dev/null || true)" = "$(login_id)" ] \
        && pdbedit -u pifinder > /dev/null 2>&1
    }
    set_share_password() {
      rm -f "$MARKER"
      printf '%s\n%s\n' "$1" "$1" | smbpasswd -s -a pifinder > /dev/null || return 1
      login_id > "$MARKER.new"
      mv -f "$MARKER.new" "$MARKER"
    }
    remove_share_login() {
      rm -f "$MARKER"
      if pdbedit -u pifinder > /dev/null 2>&1; then
        smbpasswd -x pifinder > /dev/null
      fi
    }
  '';
in
{
  pifinder-set-password = pkgs.writeShellScriptBin "pifinder-set-password" ''
    ${common}
    IFS= read -r NEW_PASSWORD
    if [ -z "$NEW_PASSWORD" ]; then
      echo "empty password" >&2
      exit 1
    fi
    printf 'pifinder:%s\n' "$NEW_PASSWORD" | chpasswd
    if ! set_share_password "$NEW_PASSWORD"; then
      echo "the SMB share did not accept the password" >&2
      remove_share_login
    fi
  '';

  pifinder-share-password = pkgs.writeShellScriptBin "pifinder-share-password" ''
    ${common}
    case "''${1:-}" in
      sync)
        IFS= read -r PASSWORD
        if is_in_sync; then exit 0; fi
        is_login_password "$PASSWORD"
        set_share_password "$PASSWORD"
        ;;
      check)
        if is_in_sync; then exit 0; fi
        # No file: an updated device, which can have the old default password.
        # An empty file: the user set a password.
        if [ -e "$KNOWN_PASSWORD" ]; then
          PASSWORD=$(cat "$KNOWN_PASSWORD")
        else
          PASSWORD=$OLD_DEFAULT_PASSWORD
        fi
        if [ -n "$PASSWORD" ] && is_login_password "$PASSWORD"; then
          set_share_password "$PASSWORD"
          echo "the SMB share uses the login password"
        else
          remove_share_login
          echo "the SMB share has no login until the user logs in to the web interface"
        fi
        ;;
      *)
        echo "usage: pifinder-share-password sync|check" >&2
        exit 2
        ;;
    esac
  '';
}
