# Minimal AP fallback for the migration image, which has no Python
# environment. The full system runs pifinder-net-policy (libnm daemon,
# services.nix) instead; this is a shell version of the same priority:
# wired > wifi client > AP.
#
# The migration system needs the internet for its download, so the AP only
# keeps the device reachable. While nobody uses the AP, the service drops it
# every PIFINDER_AP_RETRY_SECONDS so that NetworkManager can try the client
# networks again, as pifinder-net-policy does (net_policy_core.py).
#
# Each action goes to PiFinder_data/logs/network.log, because the journal of
# the migration system is in RAM only. When the AP does not come up, the log
# gets the state of the WiFi device.
{ pkgs, ... }:
{
  systemd.services.pifinder-wifi-fallback = {
    description = "Bring up PiFinder AP when offline (migration image)";
    after = [ "NetworkManager.service" ];
    wants = [ "NetworkManager.service" ];
    wantedBy = [ "multi-user.target" ];
    path = with pkgs; [ networkmanager coreutils gnugrep util-linux iw ];
    environment.PIFINDER_AP_RETRY_SECONDS = "300";
    serviceConfig.Type = "oneshot";
    script = ''
      logdir=/home/pifinder/PiFinder_data/logs
      mkdir -p "$logdir"
      log() { echo "$(date -u +%FT%T) wifi-fallback: $*" | tee -a "$logdir/network.log"; }
      retry_file=/run/pifinder-ap-retry
      modefile=/home/pifinder/PiFinder_data/wifi_mode

      # A soft-blocked radio or WiFi switched off in NetworkManager stops
      # both the client networks and the AP.
      rfkill unblock wifi || true
      nmcli radio wifi on || true

      eth_up() {
        nmcli -t -f TYPE,STATE device | grep -q '^ethernet:connected'
      }
      # A wifi CLIENT connection. Matching the device state alone would
      # count the AP itself as "connected" and make the AP sticky.
      wifi_client_up() {
        nmcli -t -f TYPE,NAME connection show --active \
          | grep '^802-11-wireless:' \
          | grep -qvx '802-11-wireless:PiFinder-AP'
      }
      ap_device() {
        nmcli -t -f DEVICE,NAME connection show --active \
          | grep ':PiFinder-AP$' | cut -d: -f1 || true
      }
      ap_stations() {
        iw dev "$1" station dump 2>/dev/null | grep -c '^Station' || true
      }
      # Give NetworkManager a grace period to land on something better.
      wait_for_network() {
        for _ in $(seq 1 45); do
          if eth_up || wifi_client_up; then
            return 0
          fi
          sleep 1
        done
        return 1
      }
      ap_up() {
        if nmcli connection up PiFinder-AP; then
          date +%s > "$retry_file"
          log "AP up"
        else
          log "AP did not come up"
          {
            nmcli general status
            nmcli device
            rfkill list
            iw reg get
          } >> "$logdir/network.log" 2>&1 || true
        fi
      }

      if [ -r "$modefile" ] && [ "$(cat "$modefile")" = "AP" ]; then
        [ -n "$(ap_device)" ] || ap_up
        exit 0
      fi

      if eth_up; then
        # The cable is enough. Dropping the AP frees the radio for a client
        # network.
        if [ -n "$(ap_device)" ]; then
          nmcli connection down PiFinder-AP || true
          log "cable connected, AP down"
        fi
        exit 0
      fi

      wifi_client_up && exit 0

      dev=$(ap_device)
      if [ -n "$dev" ]; then
        last=$(cat "$retry_file" 2>/dev/null || echo 0)
        now=$(date +%s)
        if [ "$(ap_stations "$dev")" -gt 0 ] \
          || [ $((now - last)) -lt "$PIFINDER_AP_RETRY_SECONDS" ]; then
          exit 0
        fi
        log "idle AP, trying the client networks"
        nmcli connection down PiFinder-AP || true
        date +%s > "$retry_file"
      fi

      if wait_for_network; then
        log "network up"
        exit 0
      fi
      log "no network after 45 s"
      ap_up
    '';
  };

  systemd.timers.pifinder-wifi-fallback = {
    description = "Periodically ensure WiFi falls back to AP when offline";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "30s";
      OnUnitActiveSec = "120s";
    };
  };
}
