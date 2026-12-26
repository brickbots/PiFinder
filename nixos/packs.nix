# Data packs on the device (ADR 0040).
#
# The pack list: /etc/pifinder/packs.json names the pack versions that this
# system was built with. The store paths are written without their string
# context, so the packs and their shards stay outside the system closure.
#
# pifinder-packs (python/PiFinder/pack_service.py) makes the profiles in
# /nix/var/nix/profiles/packs match the list and the selection. It runs once
# at boot (after the boot watchdog, so cold start and trial confirmation are
# not slowed by adoption or downloads), when NetworkManager brings a client
# link up with pending pack work, and when the app restarts it after a user
# downloads, retries or deletes a pack.
#
# The pack cache: CI uploads the packs and their shards to a public S3
# bucket, a plain binary cache signed with its own key. The device downloads
# the packs from there, so no pack data goes through cache.pifinder.io. The
# differ reads the same bucket to patch a changed shard.
{ config, lib, pkgs, pifinderPythonEnv, ... }:
let
  cfg = config.pifinder;
  storePath = drv: builtins.unsafeDiscardStringContext "${drv}";
  packEntry = name: pack: {
    inherit name;
    inherit (pack) inFullImage;
    inherit (pack.package) formatVersion bytes narSize;
    storePath = storePath pack.package;
    shards = lib.mapAttrsToList (shardName: shard:
      let info = pack.package.shardInfo.${shardName}; in {
        name = shardName;
        storePath = storePath shard;
        inherit (info) narHash narSize;
        earlier = map (old: old // { storePath = storePath old.storePath; })
          (info.earlier or [ ]);
      }) pack.package.shards;
  };
  packList = { packs = lib.mapAttrsToList packEntry cfg.packs; };
  packCacheOn = cfg.packCache.publicKey != "";
  serviceEnv =
    lib.optional (cfg.deltaUrl != "") "PIFINDER_DELTA_URL=${cfg.deltaUrl}"
    ++ lib.optional packCacheOn "PIFINDER_PACK_CACHE=${cfg.packCache.url}";
in {
  options.pifinder.packs = lib.mkOption {
    type = lib.types.attrsOf (lib.types.submodule {
      options = {
        package = lib.mkOption {
          type = lib.types.package;
          description = "The pack, from nixos/pkgs/data-pack.nix.";
        };
        inFullImage = lib.mkOption {
          type = lib.types.bool;
          default = false;
          description = "The full SD image has this pack installed.";
        };
      };
    });
    default = { };
    description = "The data packs that go with this system.";
  };

  options.pifinder.packCache = {
    url = lib.mkOption {
      type = lib.types.str;
      # The same bucket as .github/scripts/push_packs.sh.
      default = "https://pifinder-packs.s3.us-west-1.amazonaws.com";
      description = "The plain binary cache with the data packs.";
    };
    publicKey = lib.mkOption {
      type = lib.types.str;
      # The secret key is PACKS_SIGNING_KEY in the GitHub environment packs
      # of brickbots/PiFinder (ADR 0040).
      default = "pifinder-packs-1:QFIQKArux7Ht4WPGDhEv38csFiFyvEZs4M3mIJ5Zk6A=";
      description = ''
        The key that signs the pack cache, "pifinder-packs-1:<base64>".
        Empty: the device does not use the pack cache. Never set a
        placeholder: an invalid key stops every nix command.
      '';
    };
  };

  config = {
    environment.etc."pifinder/packs.json".text = builtins.toJSON packList;

    # Last in the order: only a pack path is in this cache, so a system
    # update asks it only for paths that the other caches do not have.
    nix.settings = lib.mkIf packCacheOn {
      substituters = [ "${cfg.packCache.url}?priority=60" ];
      trusted-public-keys = [ cfg.packCache.publicKey ];
    };

    systemd.services.pifinder-packs = {
      description = "PiFinder data packs";
      # multi-user.target in after: pifinder-watchdog runs after
      # multi-user.target, so naming both avoids an ordering cycle (services.nix).
      # Running after the watchdog keeps cold boot and trial confirmation fast.
      wantedBy = [ "multi-user.target" ];
      after = [ "multi-user.target" "pifinder-watchdog.service" "nix-daemon.socket" ];
      # Recovery mode (ADR 0038) changes nothing on the card.
      unitConfig.ConditionPathExists = "!/run/pifinder-recovery-mode";
      serviceConfig = {
        # simple: a 4 GB download must not block boot or systemctl transactions.
        Type = "simple";
        # Yield CPU and SD-card I/O to live observing (camera, solver, UI).
        Nice = 10;
        IOSchedulingClass = "idle";
        WorkingDirectory = "/home/pifinder/PiFinder/python";
        ExecStart = "${pifinderPythonEnv}/bin/python -m PiFinder.pack_service";
      } // lib.optionalAttrs (serviceEnv != [ ]) {
        Environment = serviceEnv;
      };
      # zstd applies the delta patches. The adoption on a migrated card
      # runs in sh, with unshare and mount from util-linux. systemd lets the
      # service check whether pifinder-upgrade.service is running.
      path = with pkgs; [ nix coreutils zstd util-linux bash systemd ];
    };

    # Retry pending data packs as soon as a client network comes up (e.g.
    # returning home after an offline field session), without polling on a
    # periodic timer during observing nights.
    networking.networkmanager.dispatcherScripts = [
      {
        source = pkgs.writeText "90-pifinder-packs" ''
          #!/bin/sh
          [ "$2" = "up" ] || exit 0
          # Skip access point links regardless of SSID or profile name.
          if [ -n "''${CONNECTION_UUID:-}" ] \
            && [ "$(${pkgs.networkmanager}/bin/nmcli -g 802-11-wireless.mode connection show uuid "$CONNECTION_UUID" 2>/dev/null || true)" = "ap" ]; then
            exit 0
          fi
          [ -e /run/pifinder-recovery-mode ] && exit 0
          SEL=/var/lib/pifinder/pack-selection.json
          [ -f "$SEL" ] && ${pkgs.gnugrep}/bin/grep -q ': *true' "$SEL" || exit 0
          UPG_STATE=$(${pkgs.systemd}/bin/systemctl is-active pifinder-upgrade.service 2>/dev/null || true)
          if [ "$UPG_STATE" = "activating" ] || [ "$UPG_STATE" = "active" ]; then
            exit 0
          fi
          STATUS=/run/pifinder/packs-status.json
          if [ -f "$STATUS" ] \
            && ! ${pkgs.gnugrep}/bin/grep -Eq '"state": *"(queued|adopting|checking|downloading|installing|failed|needs-space)"' "$STATUS"; then
            exit 0
          fi
          ${pkgs.systemd}/bin/systemctl start --no-block pifinder-packs.service || true
        '';
        type = "basic";
      }
    ];

    # The app restarts the service after it writes a new selection. The
    # restart also stops a download, so "Delete" takes effect at once.
    security.sudo.extraRules = [{
      users = [ "pifinder" ];
      commands = [{
        command = "/run/current-system/sw/bin/systemctl restart --no-block pifinder-packs.service";
        options = [ "NOPASSWD" ];
      }];
    }];
  };
}
