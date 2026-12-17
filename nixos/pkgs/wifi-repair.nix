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
# When no source can be read, the script does not mark the repair as done,
# and the next start tries again.
#
# It writes the country to /var/lib/pifinder/wifi-country, which the
# pifinder-wifi-country service applies at each boot. The journal of the
# migration system is in RAM only, so each message also goes to
# PiFinder_data/logs/network.log.
pkgs.writeShellApplication {
  name = "pifinder-wifi-repair";
  runtimeInputs = with pkgs; [
    coreutils gawk gnugrep gnused util-linux networkmanager iw btrfs-progs e2fsprogs
  ];
  text = ''
    image=/ext2_saved/image
    copy=$image.repaired
    state=/var/lib/pifinder
    staged=$state/migrated-wifi
    logdir=/home/pifinder/PiFinder_data/logs
    mnt=""
    log() {
      echo "wifi-repair: $*"
      mkdir -p "$logdir" 2>/dev/null || return 0
      echo "$(date -u +%FT%T) wifi-repair: $*" >> "$logdir/network.log" 2>/dev/null || true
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
    # be there and still not be readable, so read both files.
    mount_image() {
      local f
      mnt=$(mktemp -d)
      if mount -t ext4 -o ro,loop,noload "$1" "$mnt" 2>/dev/null; then
        for f in "$mnt/etc/wpa_supplicant/wpa_supplicant.conf" "$mnt/etc/hostapd/hostapd.conf"; do
          [ ! -e "$f" ] || cat "$f" > /dev/null 2>&1 || { f=""; break; }
        done
        [ -z "$f" ] || return 0
        umount "$mnt" 2>/dev/null || true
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
      local dev blocks extents range first count lstart pstart len a b phys
      dev=$(findmnt -no SOURCE -T "$image") || return 1
      dev=''${dev%%\[*}
      [ -b "$dev" ] || return 1
      rm -f "$copy"
      cp --reflink=always "$image" "$copy" 2>/dev/null || return 1
      chmod 600 "$copy" || return 1
      blocks=$(( $(stat -c %s "$copy") / 4096 ))
      # One line per extent, in blocks of 4 KiB: the place in the file, the
      # btrfs address, the length.
      extents=$(filefrag -v -b4096 "$copy" 2>/dev/null \
        | awk '/^ *[0-9]+:/ { gsub(/\.\.|:/, " "); print $2, $4, $6 }') || return 1
      [ -n "$extents" ] || return 1
      for range in "0 256" "16384 16" "67108864 16"; do
        read -r first count <<< "$range"
        [ "$first" -lt "$blocks" ] || continue
        while read -r lstart pstart len; do
          a=$(( lstart > first ? lstart : first ))
          b=$(( lstart + len < first + count ? lstart + len : first + count ))
          [ "$a" -lt "$b" ] || continue
          phys=$(btrfs-map-logical -l $(( (pstart + a - lstart) * 4096 )) "$dev" 2>/dev/null \
            | awk '!found && match($0, / physical ([0-9]+) device /, m) { print m[1]; found = 1 }') || return 1
          if [ -z "$phys" ] || [ $(( phys % 4096 )) -ne 0 ]; then return 1; fi
          dd if="$dev" of="$copy" bs=4096 skip=$(( phys / 4096 )) seek="$a" \
            count=$(( b - a )) conv=notrunc status=none || return 1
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

    [ -f "$wpa" ] || finish

    # One line per network, the fields separated by the unit separator
    # (0x1f), which no name or password has:
    #   ssid, ssid as the 2.6.4 converter read it, scan_ssid, key_mgmt,
    #   priority, psk
    # A '#' in a quoted value is part of the value. wpa_supplicant takes a
    # comment from the first '#' after the last quote of a line (with fewer
    # than 2 quotes: from the first '#'). The 2.6.4 converter cut each line
    # at its first '#', so its SSID can differ from the real one.
    networks=$(awk '
      function clean(v) { sub(/^[ \t]+/, "", v); sub(/[ \t\r]+$/, "", v); return v }
      function uncomment(l,   q, i, last, h) {
        last = 0
        q = index(l, "\"")
        if (q) for (i = length(l); i > q; i--) if (substr(l, i, 1) == "\"") { last = i; break }
        h = index(substr(l, last + 1), "#")
        return h ? substr(l, 1, last + h - 1) : l
      }
      /^[ \t]*#/ { next }
      /^[ \t]*network[ \t]*=[ \t]*\{/ { inside = 1; ssid = ""; conv = ""; scan = 0; km = ""; prio = ""; psk = ""; next }
      inside && /^[ \t]*\}[ \t\r]*$/ {
        if (ssid != "") printf "%s\037%s\037%s\037%s\037%s\037%s\n", ssid, conv, scan, km, prio, psk
        inside = 0; next
      }
      inside {
        line = uncomment($0)
        eq = index(line, "="); if (eq == 0) next
        key = clean(substr(line, 1, eq - 1)); val = clean(substr(line, eq + 1))
        if (key == "ssid") {
          ssid = val
          cut = $0; h = index(cut, "#"); if (h) cut = substr(cut, 1, h - 1)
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

    # NetworkManager must be up to change its connections. Without its list
    # of connections, each keyfile on the card would count as not loaded.
    nm_up=0
    for _ in $(seq 1 30); do
      if nmcli -t general status >/dev/null 2>&1; then nm_up=1; break; fi
      sleep 1
    done
    if [ "$nm_up" = 0 ]; then
      log "NetworkManager does not answer; the next start tries again"
      exit 0
    fi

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
      u=$(awk -F= '!found && $1 == "uuid" { print $2; found = 1 }' "$f")
      [ -n "$u" ] && [ -n "''${LOADED[$u]:-}" ] && continue
      stale+=("$f")
    done

    # Write the new keyfiles first. When not one can be written, the
    # converted networks stay.
    written=0
    for real in "''${!SCAN[@]}"; do
      body=$(keyfile "$real") || { log "no keyfile for $real"; continue; }
      u=$(awk -F= '!found && $1 == "uuid" { print $2; found = 1 }' <<< "$body")
      [ -n "$u" ] || { log "no keyfile for $real"; continue; }
      (umask 077; printf '%s\n' "$body" > "$dir/$u.nmconnection")
      written=$((written + 1))
    done
    if [ "$written" -eq 0 ] && [ "''${#SCAN[@]}" -gt 0 ]; then
      log "no keyfile could be written for ''${#SCAN[@]} networks; the converted networks stay"
      finish
    fi

    if [ "''${#old[@]}" -gt 0 ]; then
      nmcli connection delete "''${old[@]}" >/dev/null || log "could not delete the converted connections"
    fi
    if [ "''${#stale[@]}" -gt 0 ]; then
      rm -f "''${stale[@]}"
    fi
    nmcli connection reload
    log "replaced ''${#old[@]} converted connections and ''${#stale[@]} unread keyfiles with $written networks"
    finish
  '';
}
