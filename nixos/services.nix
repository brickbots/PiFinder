{ config, lib, pkgs, pifinderPythonEnv, ... }:
let
  cfg = config.pifinder;
  cedar-detect = import ./pkgs/cedar-detect.nix { inherit pkgs; };
  pifinder-src = import ./pkgs/pifinder-src.nix { inherit pkgs; };
  boot-splash = import ./pkgs/boot-splash.nix { inherit pkgs; };
  uboot-sd = import ./pkgs/uboot-sd.nix { inherit pkgs; };
  # Recovery mode (ADR 0038). PiFinder.recovery_hold writes this file when
  # SQUARE is held at power-on; PiFinder.generations.RECOVERY_FLAG names it.
  recoveryFlag = "/run/pifinder-recovery-mode";
  # Below this free space on the root file system the SD card is full: the
  # app can fail to start, so pifinder-space-guard frees space at boot and
  # the watchdog names the cause.
  lowSpaceBytes = 256 * 1024 * 1024;
  # One diagnostics record per failure (ADR 0038, nixos/pkgs/diagnostics.nix).
  pifinder-diagnostics = import ./pkgs/diagnostics.nix { inherit pkgs; };
  pifinder-space-guard = import ./pkgs/space-guard.nix {
    inherit pkgs lowSpaceBytes;
    diagnostics = pifinder-diagnostics;
    bootSplash = boot-splash;
  };
  # The U-Boot boot counter (ADR 0038, nixos/pkgs/uboot-sd.nix): two files on
  # the FAT FIRMWARE partition. pifinder.bootcount is 4 bytes: magic 0xbd,
  # version 1, count, upgrade_available. pifinder-fallback.env names the
  # extlinux entry that U-Boot boots when the count passes its limit.
  #   arm <system>  count the next boots; fall back to the entry of <system>
  #   reset         stop counting (a healthy boot)
  #   armed         exit 0 if the counter counts
  # A U-Boot without the counter does not read these files.
  pifinder-bootcount = pkgs.writeShellScriptBin "pifinder-bootcount" ''
    set -euo pipefail
    export PATH=${lib.makeBinPath (with pkgs; [ coreutils gawk util-linux ])}
    FW=/boot/firmware
    COUNT=$FW/pifinder.bootcount
    FALLBACK=$FW/pifinder-fallback.env
    CONF=/boot/extlinux/extlinux.conf

    # Replace a file on the FAT partition: write a new file, then rename it.
    put() {
      cat > "$1.tmp"
      sync -f "$1.tmp"
      mv -f "$1.tmp" "$1"
      sync -f "$1"
    }
    state() {
      od -An -tu1 -N4 "$COUNT" 2>/dev/null | awk '{$1=$1; print}'
    }

    if ! mountpoint -q "$FW"; then
      echo "pifinder-bootcount: $FW is not mounted" >&2
      [ "''${1:-}" = armed ] && exit 1
      exit 0
    fi
    case "''${1:-}" in
      arm)
        PREVIOUS="''${2:?usage: pifinder-bootcount arm <system>}"
        # The generation entry (not nixos-default, which moves to the new
        # system) whose kernel command line starts <system>.
        LABEL=$(awk -v init="init=$PREVIOUS/init" '
          $1 == "LABEL" { label = $2 }
          $1 == "APPEND" && label != "nixos-default" {
            for (i = 2; i <= NF; i++) if ($i == init) { print label; exit }
          }' "$CONF")
        if [ -z "$LABEL" ]; then
          echo "pifinder-bootcount: no boot entry for $PREVIOUS; the counter stays off" >&2
          exit 0
        fi
        printf 'pxe_label_override=%s\n' "$LABEL" | put "$FALLBACK"
        printf '\275\001\000\001' | put "$COUNT"
        echo "pifinder-bootcount: counting boots; fallback entry $LABEL"
        ;;
      reset)
        if [ "$(state)" != "189 1 0 0" ]; then
          printf '\275\001\000\000' | put "$COUNT"
        fi
        rm -f "$FALLBACK"
        ;;
      armed)
        case "$(state)" in
          "189 1 "*" 1") exit 0 ;;
          *) exit 1 ;;
        esac
        ;;
      *)
        echo "usage: pifinder-bootcount arm <system> | reset | armed" >&2
        exit 2
        ;;
    esac
  '';
  # The camera switch scripts. Each specialisation has its own copy, so the
  # scripts get the base camera, not cfg.cameraType.
  cameraSwitch = import ./pkgs/camera-switch.nix {
    inherit pkgs;
    baseCamera = cfg.baseCameraType;
    inherit (config) isSpecialisation;
  };
  inherit (cameraSwitch) set-extlinux-default pifinder-switch-camera;
  # Password change for the web UI (via sudo). Takes one line on stdin, the
  # new password, and sets it for the pifinder user only.
  pifinder-set-password = pkgs.writeShellScriptBin "pifinder-set-password" ''
    set -euo pipefail
    IFS= read -r NEW_PASSWORD
    if [ -z "$NEW_PASSWORD" ]; then
      echo "empty password" >&2
      exit 1
    fi
    printf 'pifinder:%s\n' "$NEW_PASSWORD" | ${pkgs.shadow}/bin/chpasswd
  '';
  pifinder-set-wifi-country = import ./pkgs/set-wifi-country.nix { inherit pkgs; };
  nm-typelibs = import ./pkgs/nm-typelibs.nix { inherit pkgs; };
  # gpsd start script. GPSD_OPTIONS, OPTIONS and DEVICES come from
  # /etc/default/gpsd, as in the packaged gpsd.service. The GPS Baud Rate menu
  # writes gps_baud_rate to config.json. 115200 sets a fixed speed. All other
  # values keep GPSD_OPTIONS, which is the autobaud hunt unless gpsBaud is set.
  # The script writes the speed to /run/pifinder-gpsd/speed for the app.
  pifinder-gpsd-start = pkgs.writeShellScript "pifinder-gpsd-start" ''
    BAUD=$(${pkgs.jq}/bin/jq -r '.gps_baud_rate // empty' \
      /home/pifinder/PiFinder_data/config.json 2>/dev/null || true)
    if [ "$BAUD" = "115200" ]; then
      SPEED=115200
      SPEED_OPTIONS="-s 115200"
    else
      SPEED=auto
      SPEED_OPTIONS="''${GPSD_OPTIONS:-}"
    fi
    printf '%s\n' "$SPEED" > /run/pifinder-gpsd/speed || true
    # The option variables contain more than one word, so they are not quoted.
    exec ${pkgs.gpsd}/sbin/gpsd $SPEED_OPTIONS ''${OPTIONS:-} ''${DEVICES:-}
  '';
in {
  options.pifinder = {
    devMode = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Enable development mode (NFS netboot support, etc.)";
    };

    gpsBaud = lib.mkOption {
      type = lib.types.nullOr lib.types.int;
      default = null;
      example = 115200;
      description = ''
        Fixed serial speed for gpsd (-s). null keeps gpsd's autobaud hunt,
        which handles both the rev-3 GPS and the v4 u-blox Gen10 (UBX at
        115200). Set it only to pin a known receiver and skip the hunt.
      '';
    };

    deltaUrl = lib.mkOption {
      type = lib.types.str;
      default = "";
      example = "https://deltas.pifinder.io";
      description = ''
        Base URL of the pifinder-differ delta server. When set, the upgrade
        prefetches byte-level patches against store paths the device already
        holds before letting nix download whole paths. Empty (the default)
        disables delta prefetch entirely; every failure while prefetching
        falls back to a normal binary-cache download.
      '';
    };
  };

  config = {
  # The watchdog runs after multi-user.target. A service that the target
  # wants and that runs after the watchdog must name multi-user.target in
  # "after" too; otherwise the order is a cycle and systemd deletes the job
  # at each boot, with only a line in the journal.
  assertions = let
    services = config.systemd.services;
    cycles = builtins.filter (name:
      let after = services.${name}.after or [ ]; in
      builtins.elem "pifinder-watchdog.service" after
      && !(builtins.elem "multi-user.target" after))
      (builtins.attrNames services);
  in [ {
    assertion = cycles == [ ];
    message = "Add multi-user.target to after of: ${lib.concatStringsSep ", " cycles}";
  } ];

  # ---------------------------------------------------------------------------
  # Packages without a use on the device
  # ---------------------------------------------------------------------------
  # An update downloads each package of the system, so packages without a use
  # stay out. The build fails when one of these comes back.
  # - source: the nixpkgs source, for the "nixpkgs" name of the nix command.
  # - gtk+3: a desktop program of gpsd.
  # - gst-plugins-base: a plugin of libcamera (libcamera-overlay.nix).
  nixpkgs.flake.setFlakeRegistry = false;
  nixpkgs.flake.setNixPath = false;
  nixpkgs.overlays = [
    (final: prev: { gpsd = prev.gpsd.override { guiSupport = false; }; })
  ];
  system.forbiddenDependenciesRegexes = [ "-source$" "-gtk\\+3" "-gst-plugins-base" ];
  # The device downloads finished systems, so the tools that install or build
  # NixOS stay out. nixos-version is a small script.
  system.disableInstallerTools = true;
  system.tools.nixos-version.enable = true;

  # ---------------------------------------------------------------------------
  # Camera switch wrapper (used by pifinder UI via sudo)
  # ---------------------------------------------------------------------------
  environment.systemPackages = with pkgs; [
    pifinder-switch-camera
    pifinder-set-password
    pifinder-set-wifi-country
    set-extlinux-default

    # Diagnostic tools for SSH troubleshooting
    htop
    nvi             # vi; vim is 46 MB
    tcpdump
    iftop
    lsof
    strace
    file
    dnsutils        # dig, nslookup
    curl
    usbutils        # lsusb
    pciutils        # lspci
    i2c-tools       # i2cdetect (sensor debugging)
    iotop
  ] ++ lib.optionals cfg.devMode [
    # On-device development only (excluded from the production image). Not used
    # by the NixOS image updater, which is manifest/store-path based (ADR 0037).
    git             # clone/pull a checkout to run live
    rsync           # sync a checkout from a desktop without re-copying everything
  ];



  # ---------------------------------------------------------------------------
  # Binary substituters — Pi downloads pre-built paths, never compiles.
  # Two Attic caches on cache.pifinder.io (ADR 0037):
  #   pifinder-release — tagged release closures, never garbage-collected, so a
  #                      device upgrading long after a release still resolves it.
  #   pifinder         — dev/nightly builds, short retention.
  # cache.nixos.org serves everything not built locally.
  # ---------------------------------------------------------------------------
  nix.settings = {
    experimental-features = [ "nix-command" "flakes" ];
    # Cap per-device download concurrency so one device does not saturate the
    # cache server's connection limit or exhaust Pi 4 RAM / SD card I/O.
    max-substitution-jobs = 4;
    http-connections = 8;
    # Nix adds this text to the User-Agent of each cache request, so the
    # cache logs can tell a device from a CI runner. The upgrade replaces it
    # with "PiFinder/<version>" (nixos_upgrade.identify_requests).
    user-agent-suffix = "PiFinder";
    substituters = [
      "https://cache.pifinder.io/pifinder-release"
      "https://cache.pifinder.io/pifinder"
      "https://cache.nixos.org"
    ];
    trusted-public-keys = [
      # Attic cache signing keys. pifinder is the original 8UU key: the S3
      # cutover briefly rotated it (Vkem), but nothing deployed trusted the new
      # key so the whole fleet was stranded — the cache and this config were
      # restored to 8UU. pifinder-release was minted fresh with the cutover (no
      # device trusted a release key before). Real keys — never swap one for a
      # placeholder; invalid base64 aborts every nix op and bricks upgrades.
      "pifinder:8UU/O3oLkaJHHUyqEcPGl+9F1m4MqDca39Ewl49jBmE="
      "pifinder-release:WG/Fw1cIX7YpwfWrbWTP5eCzn3bz6AaicW5qKxLKpoM="
      "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
    ];
  };

  # ---------------------------------------------------------------------------
  # SD card optimizations
  # ---------------------------------------------------------------------------

  # Keep 3 generations in the bootloader (matching the 3 kept by the upgrade),
  # so U-Boot bootcount fallback still finds the newest confirmed generation
  # even when the previous trial was unconfirmed.
  boot.loader.generic-extlinux-compatible.configurationLimit = 3;

  # No timer for the garbage collection, because a timer can start it during
  # an observation. The upgrade service collects garbage after each update
  # and when it needs space. pifinder-space-guard collects garbage at boot
  # when the card is almost full.
  nix.gc.automatic = false;
  # Disable store optimization on NFS (hard links cause issues)
  nix.settings.auto-optimise-store = !cfg.devMode;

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

  # Root is btrfs on the second partition of the SD card or eMMC, whatever
  # its label. A card that is still ext4 keeps the system it has until the
  # migration reformats it; the upgrade refuses a build it cannot mount.
  fileSystems."/" = lib.mkDefault {
    device = "/dev/mmcblk0p2";
    fsType = "btrfs";
    options = [ "compress=zstd:1" "noatime" ];
  };

  # ---------------------------------------------------------------------------
  # Tmpfiles — runtime directory for upgrade ref file
  # ---------------------------------------------------------------------------
  systemd.tmpfiles.rules = [
    "d /run/pifinder 0755 pifinder users -"
  ];

  # ---------------------------------------------------------------------------
  # PWM permissions setup for keypad backlight
  # ---------------------------------------------------------------------------
  systemd.services.pwm-permissions = {
    description = "Set PWM sysfs permissions for pifinder";
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      # Export PWM channels: 1 (GPIO 13, keypad backlight) and 0 (GPIO 12,
      # rev-4 buzzer — harmless no-op wiring on rev-3).
      for ch in 0 1; do
        if [ ! -d /sys/class/pwm/pwmchip0/pwm$ch ]; then
          echo $ch > /sys/class/pwm/pwmchip0/export || true
          sleep 0.5
        fi
      done
      # sysfs doesn't support chgrp, so make files world-writable
      chmod 0666 /sys/class/pwm/pwmchip0/export /sys/class/pwm/pwmchip0/unexport
      for ch in 0 1; do
        if [ -d /sys/class/pwm/pwmchip0/pwm$ch ]; then
          chmod 0666 /sys/class/pwm/pwmchip0/pwm$ch/{enable,period,duty_cycle,polarity}
        fi
      done
      # Red PWR LED — the app turns it off for night vision (sys_utils
      # set_power_led writes these directly, no sudo).
      if [ -d /sys/class/leds/PWR ]; then
        chmod 0666 /sys/class/leds/PWR/trigger /sys/class/leds/PWR/brightness
      fi
    '';
  };

  # ---------------------------------------------------------------------------
  # PiFinder source + data directory setup
  # ---------------------------------------------------------------------------
  system.activationScripts.pifinder-home = lib.stringAfter [ "users" ] ''
    # Create writable data directory
    mkdir -p /home/pifinder/PiFinder_data
    chown pifinder:users /home/pifinder/PiFinder_data

    # Symlink immutable source tree from Nix store
    # Database is opened read-only, so no need for writable copy
    PFHOME=/home/pifinder/PiFinder

    # Remove existing directory (not symlink) to allow symlink creation
    if [ -e "$PFHOME" ] && [ ! -L "$PFHOME" ]; then
      rm -rf "$PFHOME"
    fi

    # Create symlink to immutable Nix store path
    ln -sfT ${pifinder-src} "$PFHOME"
  '';

  # ---------------------------------------------------------------------------
  # Sudoers — pifinder user can start upgrade and restart services
  # ---------------------------------------------------------------------------
  # Polkit rules for pifinder user (D-Bus hostname changes, NetworkManager)
  security.polkit.extraConfig = ''
    polkit.addRule(function(action, subject) {
      if (subject.user == "pifinder") {
        // Allow hostname changes via systemd-hostnamed
        if (action.id == "org.freedesktop.hostname1.set-static-hostname" ||
            action.id == "org.freedesktop.hostname1.set-hostname") {
          return polkit.Result.YES;
        }
        // Allow NetworkManager control
        if (action.id.indexOf("org.freedesktop.NetworkManager") == 0) {
          return polkit.Result.YES;
        }
        // Allow reboot/shutdown via D-Bus (logind)
        if (action.id == "org.freedesktop.login1.reboot" ||
            action.id == "org.freedesktop.login1.reboot-multiple-sessions" ||
            action.id == "org.freedesktop.login1.power-off" ||
            action.id == "org.freedesktop.login1.power-off-multiple-sessions") {
          return polkit.Result.YES;
        }
      }
    });
  '';

  security.sudo.extraRules = [{
    users = [ "pifinder" ];
    commands = [
      { command = "/run/current-system/sw/bin/systemctl start --no-block pifinder-upgrade.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl start pifinder-upgrade.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl reset-failed pifinder-upgrade.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl restart pifinder.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl stop pifinder.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl start pifinder.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl restart gpsd.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl start --no-block pifinder-bluetooth.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl stop --no-block pifinder-bluetooth.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/systemctl restart avahi-daemon.service"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/avahi-set-host-name *"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/shutdown -r now"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/shutdown now"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/pifinder-set-password"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/pifinder-set-wifi-country *"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/hostname *"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/pifinder-switch-camera imx296"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/pifinder-switch-camera imx462"; options = [ "NOPASSWD" ]; }
      { command = "/run/current-system/sw/bin/pifinder-switch-camera imx477"; options = [ "NOPASSWD" ]; }
    ];
  }];

  # ---------------------------------------------------------------------------
  # Cedar Detect star detection gRPC server
  # ---------------------------------------------------------------------------
  # The solver gives images to cedar-detect through POSIX shared memory in
  # /dev/shm, owned by pifinder. pifinder is a normal user, so with the
  # default RemoveIPC=yes, logind deletes that memory when the last pifinder
  # login session ends (for example an SSH logout). The services hold no
  # login session. After the deletion, each solve uses the slower gRPC path
  # that sends the image inline. Raspbian sets the same value in
  # /etc/systemd/logind.conf.d/pifinder-removeipc.conf.
  services.logind.settings.Login.RemoveIPC = false;

  systemd.services.cedar-detect = {
    description = "Cedar Detect Star Detection Server";
    after = [ "basic.target" "pifinder-recovery-hold.service" ];
    wantedBy = [ "multi-user.target" ];
    # Recovery mode has no solver.
    unitConfig.ConditionPathExists = "!${recoveryFlag}";
    serviceConfig = {
      Type = "idle";
      User = "pifinder";
      ExecStart = "${cedar-detect}/bin/cedar-detect-server --port 50551";
      Restart = "on-failure";
      RestartSec = 5;
    };
  };

  # ---------------------------------------------------------------------------
  # Early boot splash — show static welcome image, pifinder overwrites when ready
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
  # Recovery hold (ADR 0038): SQUARE held at power-on starts recovery mode
  # ---------------------------------------------------------------------------
  # Scans the keypad once, early, as root. When SQUARE is held it writes
  # ${recoveryFlag} and shows "RECOVERY MODE" on the screen. pifinder.service
  # then starts the recovery app (PiFinder.recovery). The detection never
  # stops a normal boot: pifinder.service only "wants" this unit, the script
  # always exits 0, and the time limit stops a scan that hangs.
  systemd.services.pifinder-recovery-hold = {
    description = "PiFinder recovery hold (SQUARE at power-on)";
    wantedBy = [ "sysinit.target" ];
    # After the splash, so that the recovery message is not overwritten.
    after = [ "systemd-modules-load.service" "boot-splash.service" ];
    before = [ "pifinder.service" "cedar-detect.service" ];
    unitConfig.DefaultDependencies = false;
    path = [ boot-splash ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      TimeoutStartSec = 30;
      # The source in the store: /home is not needed this early.
      WorkingDirectory = "${pifinder-src}/python";
      ExecStart = "${pifinderPythonEnv}/bin/python -m PiFinder.recovery_hold";
    };
  };

  # ---------------------------------------------------------------------------
  # Space guard: a full SD card must not stop the app
  # ---------------------------------------------------------------------------
  # A download that fails on a full card leaves store paths that no
  # generation uses. With the card full, the app (and the recovery app) can
  # fail to start. When the free space is below lowSpaceBytes, this unit
  # deletes those paths and the delta work files before the app starts
  # (nixos/pkgs/space-guard.nix). The VM test is nixos/tests/space-guard.
  systemd.services.pifinder-space-guard = {
    description = "Free space on a full SD card before PiFinder starts";
    wantedBy = [ "multi-user.target" ];
    after = [ "local-fs.target" "nix-daemon.socket" "pifinder-recovery-hold.service" ];
    before = [ "pifinder.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      TimeoutStartSec = "15min";
      ExecStart = "${pifinder-space-guard}/bin/pifinder-space-guard";
    };
  };

  # ---------------------------------------------------------------------------
  # Main PiFinder application
  # ---------------------------------------------------------------------------
  systemd.services.pifinder = {
    description = "PiFinder";
    after = [ "basic.target" "cedar-detect.service" "gpsd.socket" "pifinder-recovery-hold.service" ];
    wants = [ "cedar-detect.service" "gpsd.socket" "pifinder-recovery-hold.service" ];
    wantedBy = [ "multi-user.target" ];
    path = let
      # Runtime paths not in the nix store — symlinks resolve at boot, not build time
      wrapperBins = pkgs.runCommand "wrapper-bins" {} ''
        mkdir -p $out
        ln -s /run/wrappers/bin $out/bin
      '';
      systemBins = pkgs.runCommand "system-bins" {} ''
        mkdir -p $out
        ln -s /run/current-system/sw/bin $out/bin
      '';
    # iw: the diagnostics report shows the WiFi country that the chip uses.
    in [ wrapperBins systemBins pkgs.gpsd pkgs.iw ];
    environment = {
      PIFINDER_HOME = "/home/pifinder/PiFinder";
      PIFINDER_DATA = "/home/pifinder/PiFinder_data";
      GI_TYPELIB_PATH = nm-typelibs;
      # libcamera Python bindings for picamera2
      PYTHONPATH = "${pkgs.libcamera}/lib/python3.13/site-packages";
      # libcamera IPA modules path
      LIBCAMERA_IPA_MODULE_PATH = "${pkgs.libcamera}/lib/libcamera";
    };
    serviceConfig = {
      # The app sends READY=1 once the UI is constructed and drawing
      # (utils.sd_notify in main.py). "active" therefore means "the screen is
      # live", which is what the boot watchdog's health check keys off — a
      # build that starts but never turns the screen on times out, restarts,
      # and fails its trial.
      Type = "notify";
      # Cold start on a Pi is ~30-60s (imports dominate); leave ample slack.
      TimeoutStartSec = 180;
      User = "pifinder";
      Group = "users";
      WorkingDirectory = "/home/pifinder/PiFinder/python";
      # In recovery mode the app is the Software screen alone
      # (PiFinder.recovery). exec keeps the PID, so READY=1 still comes
      # from the main process.
      ExecStart = pkgs.writeShellScript "pifinder-start" ''
        if [ -e ${recoveryFlag} ]; then
          exec ${pifinderPythonEnv}/bin/python -m PiFinder.recovery
        fi
        exec ${pifinderPythonEnv}/bin/python -m PiFinder.main
      '';
      # Allow binding to privileged ports (80 for web UI)
      AmbientCapabilities = "CAP_NET_BIND_SERVICE";
      Restart = "on-failure";
      RestartSec = 5;
    };
  };

  # ---------------------------------------------------------------------------
  # PiFinder Network Policy
  # ---------------------------------------------------------------------------
  # Enforces connectivity priority wired > wifi client > AP via libnm
  # (PiFinder/net_policy.py). Event-driven on NetworkManager state changes;
  # brings the AP up only as an offline fallback and periodically drops an
  # idle AP so NM can rejoin a client network. The migration image, which has
  # no Python env, uses wifi-fallback-minimal.nix instead.
  systemd.services.pifinder-net-policy = {
    description = "PiFinder network policy (wired > wifi client > AP)";
    after = [ "NetworkManager.service" ];
    wants = [ "NetworkManager.service" ];
    wantedBy = [ "multi-user.target" ];
    path = [ pkgs.iw ];
    environment = {
      PIFINDER_DATA = "/home/pifinder/PiFinder_data";
      GI_TYPELIB_PATH = nm-typelibs;
    };
    serviceConfig = {
      RuntimeDirectory = "pifinder-net-policy";
      RuntimeDirectoryMode = "0755";
      RuntimeDirectoryPreserve = "yes";
      WorkingDirectory = "/home/pifinder/PiFinder/python";
      ExecStart = "${pifinderPythonEnv}/bin/python -m PiFinder.net_policy";
      Restart = "always";
      RestartSec = 5;
    };
  };

  # ---------------------------------------------------------------------------
  # PiFinder NixOS Upgrade
  # ---------------------------------------------------------------------------
  # Downloads from binary caches, sets profile, updates bootloader, reboots.
  # No live switch-to-configuration — avoids killing running services.
  # The pifinder-watchdog handles rollback if the new generation fails to boot.
  systemd.services.pifinder-upgrade = {
    description = "PiFinder NixOS Upgrade";
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      WorkingDirectory = "/home/pifinder/PiFinder/python";
      ExecStart = "${pifinderPythonEnv}/bin/python -m PiFinder.nixos_upgrade --default-camera ${cfg.cameraType}";
    } // lib.optionalAttrs (cfg.deltaUrl != "") {
      Environment = [ "PIFINDER_DELTA_URL=${cfg.deltaUrl}" ];
    };
    # zstd applies delta patches (unused, harmless when deltaUrl is unset).
    # btrfs-progs takes the PiFinder_data snapshot before the switch.
    path = with pkgs; [ nix systemd coreutils zstd btrfs-progs set-extlinux-default pifinder-bootcount pifinder-diagnostics ];
  };

  # ---------------------------------------------------------------------------
  # Upgrade result report (ADR 0057)
  # ---------------------------------------------------------------------------
  # Sends the results of the last upgrades to the delta server, and with
  # Reports set to Full the diagnostics records of the failed ones. The upgrade
  # writes a report file only when the user set Reports to Upgrades or Full, so
  # this service does not start on other devices. An upgrade that fails starts
  # it. At a boot it runs after the watchdog, which confirms the new system or
  # goes back to the old one. A send that fails starts again 3 times, 10 minutes
  # apart. After that, the next boot sends the reports.
  systemd.services.pifinder-upgrade-report = lib.mkIf (cfg.deltaUrl != "") {
    description = "PiFinder upgrade result report";
    after = [ "multi-user.target" "pifinder-watchdog.service" ];
    wantedBy = [ "multi-user.target" ];
    unitConfig = {
      ConditionDirectoryNotEmpty = "/var/lib/pifinder/upgrade-reports";
      StartLimitIntervalSec = "2h";
      StartLimitBurst = 4;
    };
    serviceConfig = {
      Type = "oneshot";
      WorkingDirectory = "/home/pifinder/PiFinder/python";
      ExecStart = "${pifinderPythonEnv}/bin/python -m PiFinder.upgrade_report";
      Environment = [ "PIFINDER_DELTA_URL=${cfg.deltaUrl}" ];
      Restart = "on-failure";
      RestartSec = "10min";
    };
  };

  # ---------------------------------------------------------------------------
  # PiFinder Boot Health Watchdog — self-arming trial/commit
  # ---------------------------------------------------------------------------
  # A generation is on probation until it has passed a health check once
  # (recorded in confirmed-generations). Any boot of an UNCONFIRMED generation
  # is a trial — whether or not the (possibly older, marker-unaware) system
  # that installed it armed the trial marker. Protection never depends on the
  # previous build's code.
  #   - confirmed generation  -> never roll back, so a transient failure in
  #     the field can't cause a surprise downgrade
  #   - trial gen healthy     -> confirm it
  #   - trial gen unhealthy   -> write a diagnostics record (journald is
  #     volatile to spare the SD card; a failed boot is the one moment worth
  #     a write), leave a notice the app shows after reboot, show the failure
  #     splash, roll back (marker hint first, else newest other generation),
  #     reboot. With no rollback target at all, stay up for rescue instead of
  #     boot-looping.
  #   - confirmed gen whose app does not start -> write a diagnostics record
  #     and show the recovery advisory; no other action.
  #   - recovery boot (SQUARE held at power-on) -> check the recovery app
  #     only. A recovery app that fails goes to the newest confirmed
  #     generation that is not the running one.
  # A failure in stage 1 (the initrd) or a kernel panic restarts the Pi after
  # 10 s instead of waiting for ever. Each restart counts on the U-Boot boot
  # counter, so a trial generation that cannot boot falls back without a
  # hand on the power switch.
  boot.kernelParams = [ "boot.panic_on_fail" "panic=10" ];

  # Install the U-Boot of this build (nixos/pkgs/uboot-sd.nix) on the FAT
  # partition when the one there is different: devices installed before the
  # boot counter get it this way. Only from a confirmed generation, so the
  # system that installs it has booted well. The install writes a new file
  # and renames it, and keeps the replaced U-Boot as u-boot-rpi4.bin.old: a
  # U-Boot that does not start can then be put back with a card reader.
  systemd.services.pifinder-uboot-update = {
    description = "Install this build's U-Boot on the firmware partition";
    # multi-user.target in after: without it, "after the watchdog" (which
    # runs after multi-user.target) is an ordering cycle, and systemd deletes
    # this job at each boot. See pifinder-migration-cleanup in migration.nix.
    after = [ "multi-user.target" "pifinder-watchdog.service" ];
    wantedBy = [ "multi-user.target" ];
    # A recovery boot does not change the boot firmware.
    unitConfig.ConditionPathExists = "!${recoveryFlag}";
    serviceConfig.Type = "oneshot";
    path = with pkgs; [ coreutils diffutils gnugrep util-linux pifinder-bootcount ];
    script = ''
      set -euo pipefail
      FW=/boot/firmware
      NEW=${uboot-sd}/u-boot.bin
      DEST=$FW/u-boot-rpi4.bin
      mountpoint -q "$FW" || exit 0
      # Only replace a Pi 4 U-Boot that is there already.
      [ -f "$DEST" ] || exit 0
      cmp -s "$NEW" "$DEST" && exit 0
      CURRENT=$(readlink -f /run/current-system)
      if ! grep -qxF "$CURRENT" /var/lib/pifinder/confirmed-generations 2>/dev/null; then
        echo "$CURRENT is not confirmed yet; U-Boot stays as it is"
        exit 0
      fi
      # The new U-Boot must find the counter off when it first starts.
      pifinder-bootcount reset
      cp "$DEST" "$FW/u-boot-rpi4.bin.old"
      cp "$NEW" "$DEST.new"
      sync -f "$DEST.new"
      if ! cmp -s "$NEW" "$DEST.new"; then
        rm -f "$DEST.new"
        echo "the copy of U-Boot is not correct; U-Boot stays as it is" >&2
        exit 1
      fi
      mv -f "$DEST.new" "$DEST"
      sync -f "$DEST"
      echo "installed U-Boot from $NEW"
    '';
  };

  systemd.services.pifinder-watchdog = {
    description = "PiFinder Boot Health Watchdog";
    after = [ "multi-user.target" "pifinder.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    path = with pkgs; [ nix systemd coreutils jq gnugrep util-linux boot-splash pifinder-bootcount pifinder-diagnostics ];
    script = ''
      set -euo pipefail
      MARKER=/var/lib/pifinder/trial-generation.json
      CONFIRMED=/var/lib/pifinder/confirmed-generations
      DATA=/home/pifinder/PiFinder_data
      CURRENT=$(readlink -f /run/current-system)

      is_confirmed() {
        [ -f "$CONFIRMED" ] && grep -qxF "$1" "$CONFIRMED"
      }

      # Exit 0 when the SD card is full (pifinder-space-guard).
      card_full() {
        FREE=$(df --output=avail -B1 /nix/store | tail -n 1 | tr -d ' ')
        [ "$FREE" -lt ${toString lowSpaceBytes} ]
      }

      # Exit 0 when pifinder.service becomes active and stays up for 15 s
      # (not crash-looping), within $1 checks 5 s apart.
      app_healthy() {
        for i in $(seq 1 "$1"); do
          if systemctl is-active --quiet pifinder.service; then
            # Use monotonic timestamps so an NTP/GPS wall-clock step during
            # boot can neither confirm a crash-looping build early nor roll
            # back a healthy one.
            START_MONO_US=$(systemctl show pifinder.service --property=ExecMainStartTimestampMonotonic --value)
            read -r UP_SEC _ < /proc/uptime
            NOW_MONO=''${UP_SEC%%.*}
            if [ -n "$START_MONO_US" ] && [ "$START_MONO_US" -gt 0 ]; then
              START_MONO=$((START_MONO_US / 1000000))
              RUNNING_FOR=$((NOW_MONO - START_MONO))
              if [ "$RUNNING_FOR" -ge 15 ]; then
                echo "pifinder.service healthy (running ''${RUNNING_FOR}s)."
                return 0
              fi
            fi
          fi
          sleep 5
        done
        return 1
      }

      # Print the newest confirmed system that is not the running one: the
      # toplevel of a generation or one of its camera specialisations. A
      # generation that can boot the running system is skipped.
      newest_confirmed() {
        for GEN in $(ls -d /nix/var/nix/profiles/system-*-link 2>/dev/null | sort -t- -k2 -rn); do
          G=$(readlink -f "$GEN")
          SYSTEMS="$G"
          for S in "$G"/specialisation/*/; do
            [ -e "$S" ] || continue
            SYSTEMS="$SYSTEMS $(readlink -f "$S")"
          done
          SKIP=0
          for S in $SYSTEMS; do
            [ "$S" = "$CURRENT" ] && SKIP=1
          done
          [ "$SKIP" = 1 ] && continue
          for S in $SYSTEMS; do
            if is_confirmed "$S"; then
              echo "$S"
              return 0
            fi
          done
        done
        return 1
      }

      # Write the notice that the app shows after the reboot (the rollback
      # notice). $1: the failed system, $2: the rollback target (empty for
      # none), $3: the cause. The data folder is writable by the pifinder
      # user, so the file is written as pifinder: root never opens a path in
      # it, and a symlink there cannot redirect the write.
      write_notice() {
        TS=$(date +%Y%m%d-%H%M%S)
        runuser -u pifinder -- mkdir -p "$DATA" || true
        jq -n --arg failed "$1" --arg reverted_to "''${2:-none}" --arg at "$TS" --arg by "$3" \
          '{failed: $failed, reverted_to: $reverted_to, at: $at, by: $by}' \
          | runuser -u pifinder -- tee "$DATA/upgrade_failed.json" > /dev/null || true
        # The app deletes the notice. The upgrade report reads this file.
        echo "$3" > /var/lib/pifinder/rollback-cause || true
      }

      # Make $1 the boot default and reboot into it.
      boot_into() {
        echo "Rolling back to $1 and rebooting..."
        rm -f "$MARKER"
        # current-build.json was written for the (now failed) generation before
        # its reboot; left in place it makes the rolled-back system misreport
        # its identity (and the update UI mis-hide entries). Remove it. The app
        # then shows the label that build-labels.json has for the running
        # build, or the hash prefix of its store path (utils.get_version).
        rm -f /var/lib/pifinder/current-build.json
        nix-env -p /nix/var/nix/profiles/system --set "$1"
        "$1/bin/switch-to-configuration" boot || true
        systemctl reboot
      }

      if [ -e ${recoveryFlag} ]; then
        # Recovery mode (ADR 0038): SQUARE was held at power-on, and the app
        # is the Software screen alone. Its health check does not confirm a
        # trial and does not roll one back: the next normal boot does that.
        # A recovery app that fails its health check goes to the newest
        # confirmed generation that is not this one.
        echo "Recovery mode: waiting up to 120s for the recovery app..."
        if app_healthy 24; then
          exit 0
        fi
        TARGET=$(newest_confirmed || true)
        echo "ERROR: the recovery app is not healthy."
        pifinder-diagnostics recovery-failed "rollback target: ''${TARGET:-none}"
        write_notice "$CURRENT" "$TARGET" recovery
        systemctl stop pifinder.service || true
        # This watchdog does the rollback; U-Boot must not count on top of it.
        pifinder-bootcount reset || true
        if [ -z "$TARGET" ]; then
          echo "FATAL: no confirmed generation to roll back to; staying up for rescue (SSH)."
          boot-splash --message "RECOVERY" "FAILED" "NO ROLLBACK" "USE SSH OR REFLASH" || true
          exit 1
        fi
        boot-splash --message "RECOVERY" "FAILED" "ROLLING BACK" "PLEASE WAIT" || true
        boot_into "$TARGET"
        exit 0
      fi

      if is_confirmed "$CURRENT"; then
        # A counting boot counter on a confirmed generation: U-Boot fell back
        # to this entry because the trial generation did not come up three
        # times (it stopped before this watchdog could run), or the trial is
        # this same build. In the first case make this generation the default
        # again, so the next boot does not try the failed one.
        if pifinder-bootcount armed; then
          PROFILE=$(readlink -f /nix/var/nix/profiles/system)
          SAME=0
          [ "$PROFILE" = "$CURRENT" ] && SAME=1
          for S in "$PROFILE"/specialisation/*/; do
            [ -e "$S" ] || continue
            [ "$(readlink -f "$S")" = "$CURRENT" ] && SAME=1
          done
          if [ "$SAME" = 0 ]; then
            echo "U-Boot fell back to $CURRENT: $PROFILE did not boot. Making $CURRENT the default again."
            pifinder-diagnostics boot-fallback "$PROFILE did not boot; U-Boot started $CURRENT"
            write_notice "$PROFILE" "$CURRENT" "boot counter"
            rm -f /var/lib/pifinder/current-build.json
            nix-env -p /nix/var/nix/profiles/system --set "$CURRENT"
            "$CURRENT/bin/switch-to-configuration" boot || true
          fi
        fi
        pifinder-bootcount reset || true
        # Stale marker from an aborted/rolled-back upgrade attempt is harmless
        # here but must not survive to a later boot.
        rm -f "$MARKER"
        # Never ACT on a confirmed generation — but still REPORT (ADR 0005):
        # if the app can't start, the frozen splash gets replaced by an
        # advisory naming the recovery hold, so the escape hatch reveals
        # itself exactly when it is needed.
        echo "Generation already confirmed — report-only watch."
        for i in $(seq 1 24); do
          if systemctl is-active --quiet pifinder.service; then
            exit 0
          fi
          sleep 5
        done
        echo "Confirmed generation's app is not starting — showing recovery advisory (no action taken)."
        if card_full; then
          pifinder-diagnostics app-not-starting "confirmed generation; SD card full"
        else
          pifinder-diagnostics app-not-starting "confirmed generation"
        fi
        # The crash-looping app redraws its boot console between restarts, so
        # re-assert the advisory periodically (bounded — 30 min, then leave
        # the last draw standing) while bailing out if the app recovers.
        for i in $(seq 1 60); do
          if systemctl is-active --quiet pifinder.service; then
            exit 0
          fi
          if card_full; then
            boot-splash --message "PIFINDER" "FAILED TO START" "SD CARD FULL" "HOLD SQUARE" "AT POWER ON" "FOR RECOVERY" || true
          else
            boot-splash --message "PIFINDER" "FAILED TO START" "HOLD SQUARE" "AT POWER ON" "FOR RECOVERY" || true
          fi
          sleep 30
        done
        exit 0
      fi

      echo "Trial boot of unconfirmed generation $CURRENT: waiting up to 120s for pifinder.service..."
      if app_healthy 24; then
        echo "Confirming generation $CURRENT."
        mkdir -p "$(dirname "$CONFIRMED")"
        echo "$CURRENT" >> "$CONFIRMED"
        rm -f "$MARKER"
        pifinder-bootcount reset || true
        exit 0
      fi

      # ----- unhealthy: pick a rollback target ------------------------------
      # Marker hint (exact pre-upgrade system, specialisation included) first;
      # otherwise walk the profile, newest first, skipping any generation that
      # boots into this same failed build (directly or via a specialisation)
      # and preferring confirmed generations.
      TARGET=""
      if [ -f "$MARKER" ]; then
        HINT=$(jq -r '.previous // empty' "$MARKER" 2>/dev/null || true)
        if [ -n "$HINT" ] && [ -e "$HINT" ] && [ "$HINT" != "$CURRENT" ]; then
          TARGET="$HINT"
        fi
      fi
      if [ -z "$TARGET" ]; then
        FALLBACK=""
        for GEN in $(ls -d /nix/var/nix/profiles/system-*-link 2>/dev/null | sort -t- -k2 -rn); do
          G=$(readlink -f "$GEN")
          [ "$G" = "$CURRENT" ] && continue
          SKIP=0
          for S in "$G"/specialisation/*/; do
            [ -e "$S" ] || continue
            [ "$(readlink -f "$S")" = "$CURRENT" ] && SKIP=1 && break
          done
          [ "$SKIP" = 1 ] && continue
          # The ledger holds the system that ran: the camera specialisation
          # on a device with another camera than the base one.
          for S in "$G" "$G"/specialisation/*/; do
            [ -e "$S" ] || continue
            S=$(readlink -f "$S")
            if is_confirmed "$S"; then
              TARGET="$S"
              break
            fi
          done
          [ -n "$TARGET" ] && break
          [ -z "$FALLBACK" ] && FALLBACK="$G"
        done
        [ -z "$TARGET" ] && TARGET="$FALLBACK"
      fi

      # ----- diagnostics record -----------------------------------------------
      echo "ERROR: trial generation unhealthy."
      pifinder-diagnostics trial-rollback "rollback target: ''${TARGET:-none}"
      write_notice "$CURRENT" "$TARGET" trial

      # Stop the crash-looping app so the display is free for the failure
      # message (and so the reboot is clean).
      systemctl stop pifinder.service || true

      # This watchdog does the rollback; U-Boot must not count on top of it.
      pifinder-bootcount reset || true

      if [ -z "$TARGET" ]; then
        echo "FATAL: no rollback target exists — staying up for rescue (SSH) instead of boot-looping."
        boot-splash --message "UPDATE" "FAILED" "NO ROLLBACK" "USE SSH OR REFLASH" "HOLD SQ AT POWER ON" "FOR RECOVERY" || true
        exit 1
      fi

      boot-splash --message "UPDATE" "FAILED" "ROLLING BACK" "PLEASE WAIT" "HOLD SQ AT POWER ON" "FOR RECOVERY" || true

      boot_into "$TARGET"
    '';
  };

  # ---------------------------------------------------------------------------
  # GPSD for GPS receiver - full USB hotplug support
  # ---------------------------------------------------------------------------
  # Don't use services.gpsd module - it doesn't support hotplug.
  # Instead, use gpsd's own systemd units with socket activation.

  # Install gpsd's udev rules (25-gpsd.rules) for USB GPS auto-detection
  # Includes u-blox 5/6/7/8/9 and many other GPS receivers
  services.udev.packages = [ pkgs.gpsd ];

  # Install gpsd's systemd units (gpsd.service, gpsd.socket, gpsdctl@.service)
  systemd.packages = [ pkgs.gpsd ];

  # Enable socket activation - gpsd starts when something connects to port 2947
  systemd.sockets.gpsd = {
    wantedBy = [ "sockets.target" ];
  };

  # /etc/default/gpsd — same shape as upstream pi_config_files/gpsd.conf.
  # DEVICES opens the on-board UART GPS at startup via its stable udev name
  # (see hardware.nix — ttyAMA numbering shifts between kernels); USBAUTO lets
  # udev hotplug USB GPSes via gpsdctl. GPSD_SOCKET is intentionally omitted —
  # gpsd's default (/var/run/gpsd.sock) is already what we want.
  # -n reads the GPS with no client connected, so chrony (time.nix) gets GPS
  # time before PiFinder starts and while it is stopped.
  environment.etc."default/gpsd".text = ''
    DEVICES="/dev/gpsuart"
    GPSD_OPTIONS="-n${lib.optionalString (cfg.gpsBaud != null) " -s ${toString cfg.gpsBaud}"}"
    USBAUTO="true"
  '';

  # Start gpsd through pifinder-gpsd-start, so that it uses the speed from the
  # GPS Baud Rate menu. The app restarts gpsd after a change (sudo rule above).
  systemd.services.gpsd = {
    unitConfig.RequiresMountsFor = "/home/pifinder/PiFinder_data";
    serviceConfig = {
      RuntimeDirectory = "pifinder-gpsd";
      ExecStart = [ "" "${pifinder-gpsd-start}" ];
    };
  };

  # Ensure gpsd user/group exist (normally created by services.gpsd module)
  users.users.gpsd = {
    isSystemUser = true;
    group = "gpsd";
    description = "GPSD daemon user";
  };
  users.groups.gpsd = {};

  # Add the on-board UART GPS to gpsd (uart3 overlay, published as
  # /dev/gpsuart by udev — platform UARTs are not auto-detected the way USB
  # GPSes are). Started by udev via SYSTEMD_WANTS when the device appears
  # (see hardware.nix), so a unit without an on-board GPS never starts it
  # and USB-only setups still work through USBAUTO hotplug alone.
  systemd.services.gpsd-add-uart = {
    description = "Add UART GPS to gpsd";
    after = [ "gpsd.socket" "dev-gpsuart.device" ];
    requires = [ "gpsd.socket" ];
    # BindsTo ensures this stops if the GPS UART disappears
    bindsTo = [ "dev-gpsuart.device" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${pkgs.gpsd}/sbin/gpsdctl add /dev/gpsuart";
      # gpsdctl exits with 1 when gpsd already has the port from DEVICES. An
      # error that gpsdctl finds is in the journal.
      SuccessExitStatus = 1;
      ExecStop = "${pkgs.gpsd}/sbin/gpsdctl remove /dev/gpsuart";
    };
  };

  # ---------------------------------------------------------------------------
  # PAM service for PiFinder web UI password verification
  # ---------------------------------------------------------------------------
  security.pam.services.pifinder = {
    # Auth-only: no account/session management (avoids setuid and pam_lastlog2 errors)
    allowNullPassword = false;
    unixAuth = true;
    setLoginUid = false;
    updateWtmp = false;
  };

  # ---------------------------------------------------------------------------
  # Samba for file sharing (observation data, backups)
  # ---------------------------------------------------------------------------
  system.stateVersion = "24.11";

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

  # Avahi/mDNS + the PiFinder custom-hostname service live in nixos/device.nix
  # (single owner — this block used to be duplicated here and there).

  # Don't block boot waiting for network — NM still works, just async
  systemd.services.NetworkManager-wait-online.enable = false;

  services.samba = {
    enable = true;
    openFirewall = true;
    settings = {
      global = {
        workgroup = "WORKGROUP";
        security = "user";
        # Anonymous access, as on the original Raspbian PiFinder: unauthenticated
        # clients are mapped to the pifinder user, which owns the share, so no SMB
        # password is ever needed. (Samba's passdb is separate from the Unix login,
        # so "solveit" never authenticated SMB anyway.)
        "map to guest" = "bad user";
        "guest account" = "pifinder";
      };
      PiFinder_data = {
        path = "/home/pifinder/PiFinder_data";
        browseable = "yes";
        "read only" = "no";
        "guest ok" = "yes";
      };
    };
  };

  # Advertise the Samba share over mDNS so it appears in file-manager "Network"
  # browse views (Finder, Nautilus). Samba itself never publishes an
  # _smb._tcp record; Avahi (configured in networking.nix) does the DNS-SD.
  # Lives here, tied to the samba block, so only the device build advertises it.
  services.avahi.extraServiceFiles.smb = ''
    <?xml version="1.0" standalone='no'?>
    <!DOCTYPE service-group SYSTEM "avahi-service.dtd">
    <service-group>
      <name replace-wildcards="yes">%h</name>
      <service>
        <type>_smb._tcp</type>
        <port>445</port>
      </service>
    </service-group>
  '';
  }; # config
}
