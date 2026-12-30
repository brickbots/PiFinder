{ config, lib, pkgs, ... }:
let
  boot-splash = import ./pkgs/boot-splash.nix { inherit pkgs; };
  check-root-mountable = pkgs.writeShellApplication {
    name = "check-root-mountable";
    runtimeInputs = with pkgs; [ coreutils gawk ];
    text = builtins.readFile ./pkgs/check-root-mountable.sh;
  };
in {
  options.pifinder = {
    devMode = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Enable development mode (NFS netboot support, etc.)";
    };
  };

  config = {
  # ---------------------------------------------------------------------------
  # Minimal system packages for migration troubleshooting
  # ---------------------------------------------------------------------------
  environment.systemPackages = with pkgs; [
    # nano over vim: 40MB smaller on a size-critical image (2GB boards must
    # hold the whole tarball in RAM during migration)
    nano
    htop
    btrfs-progs
    dosfstools
    parted
    file
    curl
  ];


  # ---------------------------------------------------------------------------
  # Binary substituters — Pi downloads pre-built paths, never compiles.
  # Two Attic caches on cache.pifinder.io (ADR 0037): pifinder-release
  # (retained release closures) and pifinder (dev/nightly). The first-boot
  # download below resolves its target from the update manifest's best available
  # channel (ADR 0039).
  # ---------------------------------------------------------------------------
  nix.settings = {
    experimental-features = [ "nix-command" "flakes" ];
    # Cap per-device download concurrency so one device does not saturate the
    # cache server's connection limit or exhaust Pi 4 RAM / SD card I/O.
    max-substitution-jobs = 4;
    http-connections = 8;
    # Nix adds this text to the User-Agent of each cache request, so the
    # cache logs show the first-boot download of a migration.
    user-agent-suffix = "PiFinder/migration";
    substituters = [
      "https://cache.pifinder.io/pifinder-release"
      "https://cache.pifinder.io/pifinder"
      "https://cache.nixos.org"
    ];
    trusted-public-keys = [
      # Attic cache signing keys (same values as nixos/services.nix); pifinder
      # restored to the original 8UU after the cutover rotation stranded the
      # fleet. Real keys — never ship a placeholder; invalid base64 aborts nix.
      "pifinder:8UU/O3oLkaJHHUyqEcPGl+9F1m4MqDca39Ewl49jBmE="
      "pifinder-release:WG/Fw1cIX7YpwfWrbWTP5eCzn3bz6AaicW5qKxLKpoM="
      "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
    ];
  };

  # Don't pull nixpkgs source into closure (~186 MB)
  nix.channel.enable = false;
  nix.registry = lib.mkForce {};
  nix.nixPath = lib.mkForce [];

  # nixos-rebuild-ng pulls in Python 3.13 (~110 MB) — not needed for migration
  system.disableInstallerTools = true;

  # Perl is included by default (~59 MB) — not needed for migration
  environment.defaultPackages = lib.mkForce [];

  # Strip NetworkManager VPN plugins (openconnect/stoken/gtk3 deps)
  networking.networkmanager.plugins = lib.mkForce [];

  # ---------------------------------------------------------------------------
  # SD card optimizations
  # ---------------------------------------------------------------------------
  boot.loader.generic-extlinux-compatible.configurationLimit = 2;

  nix.settings.auto-optimise-store = true;

  boot.tmp.useTmpfs = true;
  boot.tmp.tmpfsSize = "200M";

  services.journald.settings.Journal = {
    Storage = "volatile";
    RuntimeMaxUse = "50M";
  };

  zramSwap = {
    enable = true;
    memoryPercent = 50;
  };

  # The migration converts the root to btrfs on partition 2 (ADR 0039).
  fileSystems."/" = lib.mkDefault {
    device = "/dev/mmcblk0p2";
    fsType = "btrfs";
    options = [ "compress=zstd:1" "noatime" ];
  };

  # ---------------------------------------------------------------------------
  # First boot: download full PiFinder system from the binary cache and switch
  # ---------------------------------------------------------------------------
  systemd.services.pifinder-first-boot = {
    description = "Download full PiFinder NixOS system from the binary cache";
    # time-sync.target ordering pairs with the explicit clock-wait in the
    # script below — the Pi has no RTC, and TLS to the binary cache fails
    # while the clock is still in the past.
    after = [ "network-online.target" "time-sync.target" "nix-path-registration.service" "nix-daemon.service" ];
    wants = [ "time-sync.target" ];
    requires = [ "network-online.target" ];
    wantedBy = [ "multi-user.target" ];
    # No existence condition: the manifest is the primary source (ADR 0039) and
    # needs no local file. The baked first-boot-target, when present, is only
    # the offline fallback — the old ConditionPathExists on it silently skipped
    # the whole service when the tarball pipeline stopped baking the file.
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      TimeoutStartSec = "90min";
      # A failed download starts again after a minute, for as long as it
      # takes: a cable or a WiFi network can come later. Paths that are
      # already downloaded stay in the store.
      Restart = "on-failure";
      RestartSec = "60s";
    };
    # No start limit for the restarts above.
    unitConfig.StartLimitIntervalSec = 0;
    path = with pkgs; [ nix coreutils systemd curl jq gnugrep networkmanager util-linux iw ];
    script = ''
      set -euo pipefail

      # Keep a log on the card: the migration system's journal is in RAM
      # only, and the reboot below would lose it.
      mkdir -p /home/pifinder/PiFinder_data/logs
      exec > >(while IFS= read -r line; do printf '%s %s\n' "$(date -u +%FT%T)" "$line"; done \
        | tee -a /home/pifinder/PiFinder_data/logs/first-boot.log) 2>&1

      # Real-progress splash on the OLED, fed via a progress file: a number
      # (0-100) and the step label (A-Z and spaces, the splash font). The
      # splash exits at 100, so 100 comes only just before the reboot.
      PROGRESS_FILE=/run/pifinder-boot-progress
      echo "0 WAITING FOR CLOCK" > "$PROGRESS_FILE"
      ${boot-splash}/bin/boot-splash --progress "$PROGRESS_FILE" &
      SPLASH_PID=$!
      trap 'kill $SPLASH_PID 2>/dev/null || true' EXIT

      # The Pi has no RTC: at cold boot the clock starts in the past, so TLS
      # validation against the binary cache fails ("certificate is not yet
      # valid") and the download aborts. Wait for timesyncd to fix the clock.
      echo "Waiting for clock synchronization..."
      for _ in $(seq 1 120); do
        [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" = yes ] && break
        [ -e /run/systemd/timesync/synchronized ] && break
        sleep 1
      done
      echo "Clock: $(date -u)"

      # The state of the network, in the log on the card.
      network_state() {
        echo "--- network state"
        nmcli general status || true
        nmcli device || true
        nmcli -t -f NAME,TYPE,DEVICE connection show || true
        rfkill list || true
        iw reg get || true
        echo "---"
      }
      network_state

      # Without a network there is nothing to download. Wait for one, and
      # say so on the screen: a cable or a WiFi network can come later.
      online() {
        curl -sf --max-time 10 -o /dev/null https://cache.pifinder.io/pifinder-release/nix-cache-info \
          || curl -sf --max-time 10 -o /dev/null https://cache.nixos.org/nix-cache-info
      }
      # A baked-in target that is already complete in the store needs no
      # download (the migration-e2e test copies it there; QEMU has no network).
      baked_ready() {
        local t
        t=$(cat /var/lib/pifinder/first-boot-target 2>/dev/null) || return 1
        [ -n "$t" ] && nix-store --check-validity "$t" 2>/dev/null
      }
      waited=0
      until online || baked_ready; do
        if [ "$waited" -eq 0 ]; then
          echo "No network: waiting for a cable or a WiFi network"
          echo "0 NO NETWORK" > "$PROGRESS_FILE"
        fi
        waited=$((waited + 1))
        # Every 10 minutes, the state again.
        if [ $((waited % 30)) -eq 0 ]; then
          network_state
        fi
        sleep 20
      done
      if [ "$waited" -gt 0 ]; then
        echo "Network up after about $((waited * 20)) s"
        network_state
      fi

      # Resolve the full system from the update manifest — the same file the
      # on-device updater reads (ADR 0039). Migration rides the newest entry
      # in the best available channel: stable, then beta, then the unstable trunk.
      # Stable holds only releases, whose closures live in the retained
      # pifinder-release cache, so a resolved stable path can't be GC'd out from
      # under a published tarball. Falls back to the baked-in target if the
      # manifest can't be fetched.
      echo "0 FINDING NIXOS" > "$PROGRESS_FILE"
      MANIFEST_URL="https://raw.githubusercontent.com/brickbots/PiFinder/nixos-manifest/update-manifest.json"
      STORE_PATH=""
      # A few tries, because WiFi and DNS can still be settling. If all fail,
      # the baked-in target below is the fallback.
      MANIFEST_JSON=""
      for attempt in 1 2 3 4 5; do
        MANIFEST_JSON=$(curl -sf --max-time 15 "$MANIFEST_URL" 2>/dev/null) && break
        MANIFEST_JSON=""
        echo "Manifest fetch failed (attempt $attempt/5)"
        [ "$attempt" -lt 5 ] && sleep 20
      done
      if [ -n "$MANIFEST_JSON" ]; then
        # jq comma-stream encodes the priority order; first available, valid path
        # wins. TEMPORARY: the unstable trunk is pinned to source_ref "nixos"
        # because the NixOS line still lives on the nixos branch, not main. Drop
        # the source_ref guard once nixos becomes the mainline trunk (ADR 0039).
        STORE_PATH=$(printf '%s\n' "$MANIFEST_JSON" | jq -r '
          [ ( .channels.stable[]?,
              .channels.beta[]?,
              (.channels.unstable[]? | select(.kind == "trunk" and .source_ref == "nixos")) )
            | select(.available == true and ((.store_path // "") | startswith("/nix/store/")))
            | .store_path ] | .[0] // empty' 2>/dev/null)
        [ -n "$STORE_PATH" ] && echo "Resolved full system from manifest: $STORE_PATH"
      fi
      if [ -z "$STORE_PATH" ] || [[ "$STORE_PATH" != /nix/store/* ]]; then
        echo "Manifest unavailable or empty, falling back to baked-in target"
        [ -f /var/lib/pifinder/first-boot-target ] && \
          STORE_PATH=$(cat /var/lib/pifinder/first-boot-target)
      fi
      if [ -z "$STORE_PATH" ] || [[ "$STORE_PATH" != /nix/store/* ]]; then
        echo "ERROR: No valid store path found"
        exit 1
      fi

      # First-boot fetches the whole system, so per-path byte sizing would mean
      # tens of thousands of cache lookups — too slow. Count the paths to fetch
      # (one dry-run, timeout-bounded so it can't hang) and show a path-count
      # percentage on the splash. set +e keeps it advisory — never aborts.
      echo "Computing download size..."
      set +e
      TOTAL_PATHS=$(timeout 300 nix-store --realise --dry-run "$STORE_PATH" 2>&1 | grep -c '^  /nix/store/')
      [ "$TOTAL_PATHS" -gt 0 ] 2>/dev/null || TOTAL_PATHS=0
      set -e
      echo "Downloading full PiFinder system: $STORE_PATH ($TOTAL_PATHS paths)"
      echo "0 DOWNLOADING NIXOS" > "$PROGRESS_FILE"

      download() {
        COPIED=0
        nix build "$STORE_PATH" --max-jobs 0 2>&1 | while IFS= read -r line; do
          echo "$line"
          case "$line" in
            *"copying path "*)
              COPIED=$((COPIED + 1))
              if [ "$TOTAL_PATHS" -gt 0 ]; then
                PCT=$((COPIED * 100 / TOTAL_PATHS))
                [ "$PCT" -gt 98 ] && PCT=98
                echo "$PCT DOWNLOADING NIXOS" > "$PROGRESS_FILE"
              fi
              ;;
          esac
        done
      }
      # Paths that are already downloaded stay in the store, so each try
      # continues where the last one stopped. If all tries fail, the service
      # fails and starts again after a minute (Restart=); nothing is deleted.
      for attempt in 1 2 3; do
        download && break
        echo "Download failed (attempt $attempt/3)"
        network_state
        if [ "$attempt" -eq 3 ]; then
          exit 1
        fi
        sleep 60
      done
      echo "99 SETTING UP" > "$PROGRESS_FILE"

      # A system that cannot mount this card's root stops in the initrd,
      # before anything can roll it back. If the manifest's pick is such a
      # system (an older build from before the btrfs root), use the baked-in
      # target, which is built for this migration. If that fails too, stay
      # on the migration system; the service tries again at the next boot.
      if ! ${check-root-mountable}/bin/check-root-mountable "$STORE_PATH"; then
        BAKED=""
        [ -f /var/lib/pifinder/first-boot-target ] && BAKED=$(cat /var/lib/pifinder/first-boot-target)
        if [ -z "$BAKED" ] || [ "$BAKED" = "$STORE_PATH" ]; then
          echo "ERROR: not switching to $STORE_PATH"
          exit 1
        fi
        echo "Falling back to the baked-in target $BAKED"
        STORE_PATH=$BAKED
        MANIFEST_JSON=""
        for attempt in 1 2 3; do
          download && break
          echo "Download failed (attempt $attempt/3)"
          [ "$attempt" -eq 3 ] && exit 1
          sleep 60
        done
        if ! ${check-root-mountable}/bin/check-root-mountable "$STORE_PATH"; then
          echo "ERROR: not switching to $STORE_PATH"
          exit 1
        fi
      fi

      echo "Setting system profile..."
      nix-env -p /nix/var/nix/profiles/system --set "$STORE_PATH"

      # Record the device identity: the update UI hides the running build by
      # store path (current-build.json), and every later upgrade rewrites this
      # file. Label/version/channel come from the manifest entry we resolved;
      # a fallback-target install records just the store path.
      IDENTITY=$(printf '%s\n' "''${MANIFEST_JSON:-}" | jq -c --arg sp "$STORE_PATH" '
        [ .channels | to_entries[] | .key as $ch | .value[]?
          | select(.store_path == $sp)
          | {channel: $ch, label: .label, version: .version, store_path: .store_path} ]
        | .[0] // empty' 2>/dev/null)
      [ -n "$IDENTITY" ] || IDENTITY=$(jq -nc --arg sp "$STORE_PATH" '{store_path: $sp}')
      printf '%s\n' "$IDENTITY" > /var/lib/pifinder/current-build.json

      # Boot the camera the device had before the migration. The migration
      # init writes camera-type from the Pi OS config.txt; without it the full
      # system boots its base camera. Same steps as the upgrade's
      # activate_system: a camera with a specialisation activates that
      # specialisation, then set-extlinux-default from the new system points
      # the extlinux DEFAULT at the camera's entry.
      echo "Configuring bootloader..."
      CAMERA=""
      if [ -f /var/lib/pifinder/camera-type ]; then
        CAMERA=$(head -n 1 /var/lib/pifinder/camera-type | tr -d '[:space:]')
      fi
      if [ -n "$CAMERA" ] && [ -d "$STORE_PATH/specialisation/$CAMERA" ]; then
        echo "Camera $CAMERA: activating its specialisation"
        "$STORE_PATH/specialisation/$CAMERA/bin/switch-to-configuration" boot
      else
        "$STORE_PATH/bin/switch-to-configuration" boot
      fi
      if [ -n "$CAMERA" ] && [ -x "$STORE_PATH/sw/bin/set-extlinux-default" ]; then
        "$STORE_PATH/sw/bin/set-extlinux-default" "$CAMERA" || true
      fi

      echo "Removing first-boot trigger..."
      rm -f /var/lib/pifinder/first-boot-target

      echo "Cleaning up migration closure..."
      nix-env --delete-generations +2 -p /nix/var/nix/profiles/system || true
      nix-collect-garbage || true

      echo "Rebooting into full PiFinder system..."
      echo "100 RESTARTING" > "$PROGRESS_FILE"
      systemctl reboot
    '';
  };

  # ---------------------------------------------------------------------------
  # Polkit rules for NetworkManager control
  # ---------------------------------------------------------------------------
  security.polkit.extraConfig = ''
    polkit.addRule(function(action, subject) {
      if (subject.user == "pifinder") {
        if (action.id.indexOf("org.freedesktop.NetworkManager") == 0) {
          return polkit.Result.YES;
        }
        if (action.id == "org.freedesktop.login1.reboot" ||
            action.id == "org.freedesktop.login1.reboot-multiple-sessions" ||
            action.id == "org.freedesktop.login1.power-off" ||
            action.id == "org.freedesktop.login1.power-off-multiple-sessions") {
          return polkit.Result.YES;
        }
      }
    });
  '';

  # ---------------------------------------------------------------------------
  # Sudoers — minimal for migration
  # ---------------------------------------------------------------------------
  security.sudo.extraRules = [{
    users = [ "pifinder" ];
    commands = [
      { command = "/run/current-system/sw/bin/shutdown -r now"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/shutdown now"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/hostname *"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/avahi-set-host-name *"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl restart pifinder-first-boot.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl restart pifinder*"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl status *"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/journalctl *"; options = [ "NOPASSWD" ]; }
    ];
  }];

  # ---------------------------------------------------------------------------
  # Early boot splash
  # ---------------------------------------------------------------------------
  systemd.services.boot-splash = {
    description = "Early boot splash screen";
    wantedBy = [ "sysinit.target" ];
    after = [ "systemd-modules-load.service" ];
    wants = [ "systemd-modules-load.service" ];
    unitConfig.DefaultDependencies = false;
    serviceConfig = {
      Type = "oneshot";
      ExecStart = pkgs.writeShellScript "boot-splash-wait" ''
        for i in $(seq 1 40); do
          [ -e /dev/spidev0.0 ] && exec ${boot-splash}/bin/boot-splash --static
          sleep 0.25
        done
        echo "SPI device never appeared" >&2
        exit 1
      '';
    };
  };

  # ---------------------------------------------------------------------------
  # SSH access
  # ---------------------------------------------------------------------------
  services.openssh = {
    enable = true;
    settings = {
      PasswordAuthentication = true;
      PermitRootLogin = "no";
    };
  };

  # NetworkManager-wait-online adds ~10s to boot but is needed for
  # pifinder-first-boot to have internet. The first-boot script also retries
  # the manifest fetch and the download.
  systemd.services.NetworkManager-wait-online.serviceConfig.TimeoutStartSec = "30s";

  system.stateVersion = "24.11";
  }; # config
}
