{ config, lib, pkgs, ... }:
{
  imports = [ ./networkmanager-patch.nix ];

  networking = {
    hostName = "pifinder";
    networkmanager.enable = true;
    firewall = {
      checkReversePath = "loose";   # Allow multi-interface (WiFi + ethernet) on same subnet
      allowedUDPPorts = [ 53 67 ];  # DNS + DHCP for AP mode
      # Web UI and the LX200 server used by SkySafari/planetarium clients.
      allowedTCPPorts = [ 80 4030 ];
    };
  };

  # Robust time sync for the RTC-less Pi: NTP= servers are always tried (and
  # combined with any per-interface/DHCP servers), so a dead DHCP-advertised
  # NTP server can't block the clock. FallbackNTP alone is skipped whenever a
  # per-interface server is known — too fragile to rely on for first-boot
  # migration, which gates the binary-cache fetch on a synchronized clock.
  services.timesyncd.servers = [
    "0.pool.ntp.org"
    "1.pool.ntp.org"
    "2.pool.ntp.org"
    "3.pool.ntp.org"
  ];

  # dnsmasq for NetworkManager AP shared mode (DHCP for AP clients)
  services.dnsmasq.enable = false;  # NM manages its own dnsmasq instance
  environment.systemPackages = [ pkgs.dnsmasq ];

  # Wired ethernet with DHCP (autoconnect)
  environment.etc."NetworkManager/system-connections/Wired.nmconnection" = {
    text = ''
      [connection]
      id=Wired
      type=ethernet
      autoconnect=true

      [ipv4]
      method=auto

      [ipv6]
      method=auto
    '';
    mode = "0600";
  };

  # Pre-configured AP profile (activated on demand via nmcli)
  environment.etc."NetworkManager/system-connections/PiFinder-AP.nmconnection" = {
    text = ''
      [connection]
      id=PiFinder-AP
      type=wifi
      # Never self-start: NetworkManager would activate the AP instantly at
      # boot (own radio, no scan needed) and win the race against a client
      # network that still has to scan + associate, then stay on it. The AP is
      # brought up only on demand by pifinder-wifi-fallback below.
      autoconnect=false

      [wifi]
      mode=ap
      ssid=PiFinderAP
      band=bg
      channel=7

      [ipv4]
      method=shared
      address1=10.10.10.1/24

      [ipv6]
      method=disabled
    '';
    mode = "0600";
  };

  # The PiFinder-AP profile has autoconnect disabled, so NetworkManager joins
  # a known client network when one is reachable and never self-starts the AP.
  # AP-as-fallback policy (wired > wifi client > AP) is enforced by
  # pifinder-net-policy in services.nix (full system) or by
  # wifi-fallback-minimal.nix (migration image, no Python env) — this shared
  # module deliberately carries no fallback service so the two can differ.

  # ---------------------------------------------------------------------------
  # Avahi/mDNS for hostname discovery (<host>.local). It lives in this shared
  # networking module on purpose: BOTH the running system (commonModules) and
  # the migration build (migrationModules) import networking.nix, whereas
  # services.nix and device.nix are each only in one of those — so avahi must
  # not live in either alone or one system ends up with no mDNS at all.
  # ---------------------------------------------------------------------------
  services.avahi = {
    enable = true;
    # PiFinder's application listeners (including LX200) are IPv4-only and AP
    # mode disables IPv6. Do not advertise an unusable link-local AAAA address
    # ahead of the working IPv4 address to mobile clients.
    nssmdns4 = true;
    settings = {
      server.use-ipv6 = false;
      publish = {
        disable-publishing = false;
        publish-addresses = true;
        publish-domain = true;
        publish-workstation = true;
      };
    };
  };

  # avahi leaves /run/avahi-daemon/pid behind, and a stale pid file stops the
  # next start. The unit's sandbox drops CAP_DAC_OVERRIDE, and the directory
  # belongs to the avahi user, so a plain ExecStartPre cannot remove the file
  # ("Permission denied") and every restart fails. "+" runs this one command
  # with full privileges.
  systemd.services.avahi-daemon.serviceConfig.ExecStartPre =
    "+${pkgs.coreutils}/bin/rm -f /run/avahi-daemon/pid";

  # The names of the device: /var/lib/pifinder/host/name (the hostname) and
  # /var/lib/pifinder/ap/name (the access point). The app writes them as the
  # pifinder user, and boot services read them as root. They are not in
  # PiFinder_data: that folder is a guest Samba share, so a guest could put a
  # link to a root file there (ADR 0055).
  systemd.tmpfiles.rules = [
    "d /var/lib/pifinder/ap 0700 pifinder users -"
    "d /var/lib/pifinder/host 0755 pifinder users -"
  ];

  # Older versions, and the migration from Pi OS 2.6.x, keep the names in
  # PiFinder_data/hostname and PiFinder_data/ap_name. This moves them once.
  # It runs as pifinder, so a link in the share gives nothing that pifinder
  # cannot read.
  systemd.services.pifinder-names-move = {
    description = "Move the PiFinder names out of PiFinder_data";
    after = [ "systemd-tmpfiles-setup.service" ];
    before = [ "pifinder-hostname.service" "pifinder-ap-profile.service" ];
    wantedBy = [ "multi-user.target" ];
    unitConfig.ConditionPathExists = [
      "|/home/pifinder/PiFinder_data/hostname"
      "|/home/pifinder/PiFinder_data/ap_name"
    ];
    serviceConfig = {
      Type = "oneshot";
      User = "pifinder";
      Group = "users";
    };
    path = [ pkgs.coreutils ];
    script = ''
      move() { # <old> <new>
        if [ ! -L "$1" ] && [ -f "$1" ] && [ ! -e "$2" ]; then
          head -n 1 "$1" > "$2.tmp"
          mv -f "$2.tmp" "$2"
        fi
        rm -f "$1"
      }
      move /home/pifinder/PiFinder_data/hostname /var/lib/pifinder/host/name
      move /home/pifinder/PiFinder_data/ap_name /var/lib/pifinder/ap/name
    '';
  };

  # Apply the user-chosen hostname (survives NixOS rebuilds), overriding
  # networking.hostName above.
  systemd.services.pifinder-hostname = {
    description = "Apply PiFinder custom hostname";
    after = [ "avahi-daemon.service" "pifinder-names-move.service" ];
    wants = [ "avahi-daemon.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = pkgs.writeShellScript "apply-hostname" ''
        f=/var/lib/pifinder/host/name
        [ -f "$f" ] || exit 0
        name=$(cat "$f")
        [ -n "$name" ] || exit 0
        /run/current-system/sw/bin/hostname "$name"
        # avahi can still be starting up; give it time before a restart.
        for _ in $(seq 1 15); do
          out=$(/run/current-system/sw/bin/avahi-set-host-name "$name" 2>&1) && exit 0
          # avahi has this name already: networking.hostName is the default.
          case "$out" in *redundant*) exit 0 ;; esac
          echo "$out"
          sleep 1
        done
        /run/current-system/sw/bin/systemctl restart avahi-daemon.service
        /run/current-system/sw/bin/avahi-set-host-name "$name"
      '';
    };
  };

  # The name and the passphrase of the access point (ADR 0055). NixOS writes the AP
  # profile above again at each activation, so both live in files, and this
  # service puts them into the profile before NetworkManager reads it.
  #
  # - The name: the migration writes it from Pi OS's hostapd.conf.
  # - No passphrase file: the AP is open.
  #
  # A new SD image has the file ap-provision (flake.nix). The first boot
  # then makes a random name and a random passphrase for this device. An update
  # or a migration does not have that file, so it keeps the AP as it is.

  systemd.services.pifinder-ap-profile = {
    description = "Apply the PiFinder access point name and passphrase";
    before = [ "NetworkManager.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      UMask = "0077";
    };
    path = with pkgs; [ coreutils networkmanager ];
    script = ''
      profile=/etc/NetworkManager/system-connections/PiFinder-AP.nmconnection
      provision=/var/lib/pifinder/ap-provision
      name_file=/var/lib/pifinder/ap/name
      passphrase_file=/var/lib/pifinder/ap/passphrase

      random_chars() { # <count> <set for tr>
        LC_ALL=C tr -dc "$2" < /dev/urandom | head -c "$1"
      }
      store() { # <file> <text>
        tmp=$(mktemp "$1.XXXXXX")
        printf '%s\n' "$2" > "$tmp"
        chown pifinder:users "$tmp"
        mv -f "$tmp" "$1"
      }
      first_line() { # <file>
        [ ! -L "$1" ] && [ -f "$1" ] || return 0
        head -n 1 "$1" | tr -d '\r\n'
      }

      # The sets have no characters that look the same (0 O, 1 I l). Each
      # value is made only once, so a power loss here does no harm.
      if [ -e "$provision" ]; then
        if [ ! -s "$passphrase_file" ]; then
          new=$(random_chars 16 'a-hjkmnp-z2-9' | fold -w 4 | paste -sd - -)
          if [ "''${#new}" -ne 19 ]; then
            # Do not fall back to the unencrypted template when a passphrase was expected.
            rm -f "$profile"
            echo "no random passphrase"
            exit 1
          fi
          store "$passphrase_file" "$new"
        fi
        if [ -z "$(first_line "$name_file")" ]; then
          store "$name_file" "PiFinder-$(random_chars 5 'A-HJKMNP-Z2-9')"
        fi
        sync
        rm -f "$provision"
        echo "made a name and a passphrase for the access point"
      fi

      # nmcli writes the keyfile, so it escapes the special characters.
      set_profile() { # <property> <value> ...
        new=$(mktemp)
        if nmcli --offline connection modify "$@" < "$profile" > "$new"; then
          install -m 600 "$new" "$profile"
          rm -f "$new"
        else
          rm -f "$new"
          return 1
        fi
      }

      # WPA2 only. With management frame protection on, the WiFi chip of the
      # Pi refuses some clients.
      failed=0
      passphrase=$(first_line "$passphrase_file")
      if [ -n "$passphrase" ]; then
        if ! set_profile \
          802-11-wireless-security.key-mgmt wpa-psk \
          802-11-wireless-security.proto rsn \
          802-11-wireless-security.pairwise ccmp \
          802-11-wireless-security.group ccmp \
          802-11-wireless-security.pmf disable \
          802-11-wireless-security.psk "$passphrase"; then
          # Fail closed: never leave the open AP template behind when WPA2 was requested.
          rm -f "$profile"
          failed=1
        fi
      fi
      name=$(first_line "$name_file")
      if [ -n "$name" ] && [ -f "$profile" ]; then
        set_profile 802-11-wireless.ssid "$name" || failed=1
      fi
      exit "$failed"
    '';
  };

  # WiFi country. The WiFi chip offers only the channels of its region, so a
  # network on a channel outside the default region is not visible. The
  # migration writes the country of Pi OS to this file (pkgs/wifi-repair.nix),
  # and the Network page of the web interface writes it through
  # pifinder-set-wifi-country (services.nix).
  hardware.wirelessRegulatoryDatabase = true;
  systemd.services.pifinder-wifi-country = {
    description = "Apply the PiFinder WiFi country";
    before = [ "NetworkManager.service" ];
    wantedBy = [ "multi-user.target" ];
    unitConfig.ConditionPathExists = "/var/lib/pifinder/wifi-country";
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    path = with pkgs; [ coreutils iw ];
    script = ''
      country=$(head -n 1 /var/lib/pifinder/wifi-country | tr -d '[:space:]')
      [ -n "$country" ] || exit 0
      # cfg80211 loads with the WiFi driver, which can come after this unit.
      for _ in $(seq 1 30); do
        [ -e /sys/module/cfg80211 ] && break
        sleep 1
      done
      iw reg set "$country" || echo "iw reg set $country failed"
    '';
  };

  # Avahi watches interface/address changes itself, so it must remain running
  # while NetworkManager brings links up and down. Restarting it from a
  # dispatcher briefly withdraws the .local record and also resets a custom
  # runtime hostname to the static value above. NetworkManager must not manage
  # the hostname either, or it undoes pifinder-hostname's persisted value.
  networking.networkmanager.settings.main."hostname-mode" = "none";
}
