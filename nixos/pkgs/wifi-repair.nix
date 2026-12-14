{ pkgs }:
# Completes the WiFi networks of a device that came from Pi OS (ADR 0039).
#
# The Pi OS migration converts wpa_supplicant.conf to NetworkManager
# keyfiles with the SSID and the password only, and the 2.6.4 converter
# can get the password wrong: it cuts a password at the first '#' (as if it
# were a comment), and it escapes ';' and '\' in a way that NetworkManager
# does not read back. So this script sets each password again from
# wpa_supplicant.conf. Pi OS also used:
# - the WiFi country (country= in wpa_supplicant.conf, else country_code=
#   in hostapd.conf). Without it the WiFi chip keeps its default region,
#   which can leave out the channel of the network (for example 2.4 GHz
#   channel 12 or 13 in Europe), and the network is not visible.
# - scan_ssid=1 for a hidden network. NetworkManager finds a hidden network
#   only with 802-11-wireless.hidden.
# - key_mgmt=SAE for a WPA3-only network. The keyfile has wpa-psk.
# - no protected management frames (the wpa_supplicant default). The
#   NetworkManager default is "optional", which some routers refuse.
# - priority=, which becomes connection.autoconnect-priority.
#
# The old ext4 file system is still on the card as /ext2_saved/image until
# the cleanup deletes it, so this script reads the Pi OS files from there.
# It writes the country to /var/lib/pifinder/wifi-country, which the
# pifinder-wifi-country service applies at each boot.
pkgs.writeShellApplication {
  name = "pifinder-wifi-repair";
  runtimeInputs = with pkgs; [ coreutils gawk gnugrep gnused util-linux networkmanager iw ];
  text = ''
    image=/ext2_saved/image
    state=/var/lib/pifinder
    mnt=$(mktemp -d)
    log() { echo "wifi-repair: $*"; }

    mount -t ext4 -o ro,loop,noload "$image" "$mnt" || {
      log "cannot mount $image"
      exit 0
    }
    trap 'umount "$mnt" 2>/dev/null; rmdir "$mnt"' EXIT

    wpa="$mnt/etc/wpa_supplicant/wpa_supplicant.conf"
    hostapd="$mnt/etc/hostapd/hostapd.conf"

    country=""
    if [ -f "$wpa" ]; then
      country=$(sed -n 's/^[[:space:]]*country=\([A-Za-z][A-Za-z]\).*/\1/p' "$wpa" | head -n 1)
    fi
    if [ -z "$country" ] && [ -f "$hostapd" ]; then
      country=$(sed -n 's/^[[:space:]]*country_code=\([A-Za-z][A-Za-z]\).*/\1/p' "$hostapd" | head -n 1)
    fi
    if [ -n "$country" ]; then
      country=$(printf '%s' "$country" | tr '[:lower:]' '[:upper:]')
      mkdir -p "$state"
      printf '%s\n' "$country" > "$state/wifi-country"
      iw reg set "$country" || log "iw reg set $country failed"
      log "WiFi country $country"
    fi

    [ -f "$wpa" ] || exit 0

    # One line per network, the fields separated by the unit separator
    # (0x1f), which no name or password has:
    #   ssid, ssid as the 2.6.4 converter read it, scan_ssid, key_mgmt,
    #   priority, psk
    # wpa_supplicant takes a comment only at the start of a line: a '#' in a
    # quoted value is part of the value. The 2.6.4 converter cut each line at
    # its first '#', so its SSID can differ from the real one.
    networks=$(awk '
      function clean(v) { sub(/^[ \t]+/, "", v); sub(/[ \t\r]+$/, "", v); return v }
      /^[ \t]*#/ { next }
      /^[ \t]*network[ \t]*=[ \t]*\{/ { inside = 1; ssid = ""; conv = ""; scan = 0; km = ""; prio = ""; psk = ""; next }
      inside && /^[ \t]*\}[ \t\r]*$/ {
        if (ssid != "") printf "%s\037%s\037%s\037%s\037%s\037%s\n", ssid, conv, scan, km, prio, psk
        inside = 0; next
      }
      inside {
        line = $0
        eq = index(line, "="); if (eq == 0) next
        key = clean(substr(line, 1, eq - 1)); val = clean(substr(line, eq + 1))
        if (key == "ssid") {
          ssid = val
          cut = line; h = index(cut, "#"); if (h) cut = substr(cut, 1, h - 1)
          ceq = index(cut, "=")
          conv = ceq ? clean(substr(cut, ceq + 1)) : ""
        }
        else if (key == "scan_ssid") scan = val
        else if (key == "key_mgmt") km = val
        else if (key == "priority") prio = val
        else if (key == "psk") psk = val
        else if (key == "sae_password" && psk == "") psk = val
      }
    ' "$wpa")

    # NetworkManager must be up to change its connections.
    for _ in $(seq 1 30); do
      nmcli -t general status >/dev/null 2>&1 && break
      sleep 1
    done

    # wpa_supplicant reads a quoted value up to the last quote on the line.
    # An unquoted ssid is hex; an unquoted psk is the 64-hex key, which
    # NetworkManager also accepts.
    unquote() {
      if [ "''${#1}" -ge 2 ] && [ "''${1:0:1}" = '"' ] && [ "''${1: -1}" = '"' ]; then
        printf '%s' "''${1:1:''${#1}-2}"
      else
        printf '%s' "$1"
      fi
    }
    is_hex() {
      [ -n "$1" ] && [ $((''${#1} % 2)) -eq 0 ] && [[ "$1" =~ ^[0-9A-Fa-f]+$ ]]
    }
    from_hex() {
      printf '%b' "$(printf '%s' "$1" | sed 's/../\\x&/g')"
    }
    # The real SSID.
    wpa_ssid() {
      if [ "''${1:0:1}" = '"' ]; then unquote "$1"
      elif is_hex "$1"; then from_hex "$1"
      else printf '%s' "$1"
      fi
    }
    # The SSID as the 2.6.4 converter decoded its (cut) value: a value in
    # quotes at both ends loses them, a hex value is decoded, anything else
    # stays as it is.
    converter_ssid() {
      if [ "''${#1}" -ge 2 ] && [ "''${1:0:1}" = '"' ] && [ "''${1: -1}" = '"' ]; then
        printf '%s' "''${1:1:''${#1}-2}"
      elif is_hex "$1"; then from_hex "$1"
      else printf '%s' "$1"
      fi
    }

    # REAL maps an SSID in NetworkManager to the network it came from: the
    # real SSID, and the SSID that the converter made of it. A real SSID
    # wins over a converter SSID of another network.
    declare -A SCAN KM PRIO PSK REAL CONV
    while IFS=$'\x1f' read -r raw conv scan km prio psk; do
      [ -n "$raw" ] || continue
      real=$(wpa_ssid "$raw")
      # Bash refuses an empty key in an associative array.
      [ -n "$real" ] || continue
      SCAN[$real]=$scan
      KM[$real]=$km
      PRIO[$real]=$prio
      PSK[$real]=$(unquote "$psk")
      REAL[$real]=$real
      if [ -n "$conv" ]; then
        CONV[$real]=$(converter_ssid "$conv")
      fi
    done <<< "$networks"
    for real in "''${!CONV[@]}"; do
      c=''${CONV[$real]}
      [ -n "$c" ] || continue
      [ -n "''${REAL[$c]:-}" ] || REAL[$c]=$real
    done

    # The keyfile of one network, written by nmcli itself (--offline: no
    # NetworkManager needed), so NetworkManager reads back every name and
    # password exactly.
    keyfile() {
      local real=$1 km=" ''${KM[$1]} " psk=''${PSK[$1]}
      local -a args=(
        connection.id "$real" 802-11-wireless.ssid "$real"
        connection.autoconnect yes 802-11-wireless.mode infrastructure
        ipv4.method auto ipv6.method auto
      )
      if [ "''${SCAN[$real]}" = 1 ]; then
        args+=(802-11-wireless.hidden yes)
      fi
      if [[ "''${PRIO[$real]}" =~ ^-?[0-9]+$ ]]; then
        args+=(connection.autoconnect-priority "''${PRIO[$real]}")
      fi
      if [ -n "$psk" ] && [[ "$km" != *" NONE "* ]]; then
        if [[ "$km" == *" SAE "* && "$km" != *" WPA-PSK "* ]]; then
          args+=(802-11-wireless-security.key-mgmt sae)
        else
          # Protected management frames off, the wpa_supplicant default.
          args+=(802-11-wireless-security.key-mgmt wpa-psk 802-11-wireless-security.pmf disable)
        fi
        args+=(802-11-wireless-security.psk "$psk")
      fi
      nmcli --offline connection add type wifi "''${args[@]}"
    }

    # The WiFi connections that NetworkManager loaded, with 1 call each for
    # the list and the settings: every nmcli call reads all connections.
    # The detail view (connection show <id>) does not escape ':' and '\':
    # the value is all after the first ':'.
    declare -A LOADED
    mapfile -t wifi < <(nmcli -t -f UUID,TYPE connection show | sed -n 's/:802-11-wireless$//p')
    old=()
    if [ "''${#wifi[@]}" -gt 0 ]; then
      uuid="" ssid=""
      while IFS= read -r line; do
        field=''${line%%:*}
        value=''${line#*:}
        case "$field" in
          connection.uuid) uuid=$value; LOADED[$uuid]=1 ;;
          802-11-wireless.ssid) ssid=$value ;;
          802-11-wireless.mode)
            # A client connection that came from a network in the file.
            if [ "$value" != ap ] && [ -n "$ssid" ] && [ -n "''${REAL[$ssid]:-}" ]; then
              old+=("$uuid")
            fi
            ;;
        esac
      done < <(nmcli -t -f connection.uuid,802-11-wireless.ssid,802-11-wireless.mode \
        connection show "''${wifi[@]}")
    fi

    # Converted keyfiles that NetworkManager did not load (the converter
    # escapes ';' and '\' in the name too) are WiFi files with a uuid that
    # is not loaded.
    dir=/etc/NetworkManager/system-connections
    stale=()
    for f in "$dir"/*.nmconnection; do
      [ -f "$f" ] || continue
      grep -qx 'type=wifi' "$f" || continue
      grep -qx 'mode=ap' "$f" && continue
      u=$(sed -n 's/^uuid=//p' "$f" | head -n 1)
      [ -n "$u" ] && [ -n "''${LOADED[$u]:-}" ] && continue
      stale+=("$f")
    done

    if [ "''${#old[@]}" -gt 0 ]; then
      nmcli connection delete "''${old[@]}" >/dev/null || log "could not delete the converted connections"
    fi
    if [ "''${#stale[@]}" -gt 0 ]; then
      rm -f "''${stale[@]}"
    fi

    written=0
    for real in "''${!SCAN[@]}"; do
      body=$(keyfile "$real") || { log "no keyfile for $real"; continue; }
      u=$(printf '%s\n' "$body" | sed -n 's/^uuid=//p' | head -n 1)
      (umask 077; printf '%s\n' "$body" > "$dir/$u.nmconnection")
      written=$((written + 1))
    done
    nmcli connection reload
    log "replaced ''${#old[@]} converted connections and ''${#stale[@]} unread keyfiles with $written networks"
  '';
}
