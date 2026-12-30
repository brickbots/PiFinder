{ pkgs }:
# Sets the WiFi country for the web interface (via sudo). Takes one
# two-letter country code, applies it now, and keeps it for the next boots
# (pifinder-wifi-country in networking.nix).
pkgs.writeShellScriptBin "pifinder-set-wifi-country" ''
  set -euo pipefail
  country=''${1:-}
  if ! [[ "$country" =~ ^[A-Z][A-Z]$ ]]; then
    echo "not a two-letter country code" >&2
    exit 2
  fi
  # The file only after iw accepts the country, so that the next boot does
  # not apply a country that failed.
  ${pkgs.iw}/bin/iw reg set "$country"
  ${pkgs.coreutils}/bin/mkdir -p /var/lib/pifinder
  tmp=$(${pkgs.coreutils}/bin/mktemp /var/lib/pifinder/wifi-country.XXXXXX)
  trap '${pkgs.coreutils}/bin/rm -f "$tmp"' EXIT
  printf '%s\n' "$country" > "$tmp"
  ${pkgs.coreutils}/bin/chmod 644 "$tmp"
  ${pkgs.coreutils}/bin/mv -f "$tmp" /var/lib/pifinder/wifi-country
  trap - EXIT
''
