{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
    # Only for the data packs (ADR 0040). The store path of a pack depends on
    # the nixpkgs that builds it, and devices download the pack by that path.
    # The fixed commit keeps the path equal to the one in the pack cache when
    # nixpkgs changes. A new commit here needs an "Upload data packs" run.
    nixpkgs-packs.url = "github:NixOS/nixpkgs/c56a87d8e41ce69bd2af57eb35dcc117a9dfca33";
    nixos-hardware = {
      url = "github:NixOS/nixos-hardware";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { self, nixpkgs, nixpkgs-packs, nixos-hardware, pyproject-nix, uv2nix, pyproject-build-systems, ... }: let
    # Flake inputs the python-env module needs, passed via specialArgs.
    pythonInputs = { inherit nixos-hardware pyproject-nix uv2nix pyproject-build-systems; };
    # The release version that the SD images record in current-build.json.
    # The release workflow sets PIFINDER_IMAGE_VERSION and builds the images
    # with --impure. A pure evaluation reads an empty string, and the image
    # then records only its store path. Only the image contents use this
    # value, so the system store paths do not change.
    imageVersion = builtins.getEnv "PIFINDER_IMAGE_VERSION";
    crossPkgsAarch64 = import nixpkgs {
      localSystem = "x86_64-linux";
      crossSystem = "aarch64-linux";
    };
    pifinderCrossKernel = import ./nixos/pkgs/pifinder-kernel.nix {
      pkgs = crossPkgsAarch64;
      inherit nixos-hardware;
    };
    # Headless config shared by all profiles
    headlessModule = { lib, ... }: {
      services.xserver.enable = false;
      security.polkit.enable = true;
      fonts.fontconfig.enable = false;
      documentation.enable = false;
      documentation.man.enable = false;
      documentation.nixos.enable = false;
      xdg.portal.enable = false;
      services.pipewire.enable = false;
      services.pulseaudio.enable = false;
      # The mkForce also removes the checksum modules that the NixOS btrfs
      # module adds, so they are listed here. Without crc32c, stage 1 cannot
      # mount the btrfs root. The names are the algorithm names that btrfs asks for.
      boot.initrd.availableKernelModules = lib.mkForce [
        "mmc_block" "usbhid" "usb_storage" "vc4"
        "crc32c" "xxhash64" "sha256" "blake2b-256"
        # systemd in stage 1 asks for it.
        "autofs"
      ];
    };

    # Shared modules for all PiFinder configurations
    commonModules = [
      nixos-hardware.nixosModules.raspberry-pi-4
      ./nixos/hardware.nix
      ./nixos/networking.nix
      ./nixos/first-password.nix
      ./nixos/file-share.nix
      ./nixos/services.nix
      ./nixos/indi.nix
      ./nixos/time.nix
      ./nixos/telemetry.nix
      ./nixos/stop-log.nix
      ./nixos/python-env.nix
      ./nixos/migration.nix
      ./nixos/packs.nix
      packsModule
      headlessModule
    ];

    # The packs that the full SD image has installed.
    fullPacks = config: nixpkgs.lib.filterAttrs (_: pack: pack.inFullImage) config.pifinder.packs;
    # The profile and the selection of each pack of the full image, as
    # pifinder-packs makes them (python/PiFinder/pack_service.py).
    fullImagePacks = config: let
      lib = nixpkgs.lib;
      packs = fullPacks config;
      selection = builtins.toJSON (lib.mapAttrs (_: _: true) packs);
    in ''
      mkdir -p ./files/nix/var/nix/profiles/packs
    '' + lib.concatStrings (lib.mapAttrsToList (name: pack: ''
      ln -s ${pack.package} ./files/nix/var/nix/profiles/packs/${name}-1-link
      ln -s ${name}-1-link ./files/nix/var/nix/profiles/packs/${name}
    '') packs) + ''
      echo '${selection}' > ./files/var/lib/pifinder/pack-selection.json
    '';

    # The data packs of each system (ADR 0040). inFullImage: the full SD
    # image has the pack installed.
    packsModule = {
      pifinder.packs.catalog-images = {
        package = dataPacks.catalog-images;
        inFullImage = true;
      };
      pifinder.packs.gaia-stars = {
        package = dataPacks.gaia-stars;
        inFullImage = true;
      };
    };

    # Migration profile — minimal bootable system, full config fetched on first boot
    migrationModules = [
      nixos-hardware.nixosModules.raspberry-pi-4
      ./nixos/hardware.nix
      ./nixos/networking.nix
      ./nixos/wifi-fallback-minimal.nix
      ./nixos/device.nix
      ./nixos/migration.nix
      headlessModule
    ];

    mkPifinderSystem = { includeSDImage ? false, kernel ? null, fullImage ? false }:
    nixpkgs.lib.nixosSystem {
      system = "aarch64-linux";
      # pifinderKernel must always be present in specialArgs: a NixOS module's
      # `arg ? default` formal is not honoured by the module system, so an
      # absent arg fails evaluation. null selects the natively-built patched
      # kernel; a non-null value injects a prebuilt (e.g. cross-built) one.
      specialArgs = pythonInputs // { pifinderKernel = kernel; };
      modules = commonModules ++ [
        {
          pifinder.devMode = false;
          # Delta prefetch for upgrades (pifinder-differ, ADR 0036).
          pifinder.deltaUrl = "https://deltas.pifinder.io";
        }
        # Camera specialisations — base is imx462 (default), specialisations for others
        ({ ... }: {
          specialisation = {
            imx296.configuration = { pifinder.cameraType = "imx296"; };
            imx477.configuration = { pifinder.cameraType = "imx477"; };
          };
        })
        ({ lib, ... }: {
          # Root is btrfs (see nixos/services.nix); vfat is the boot partition.
          boot.supportedFilesystems = lib.mkForce [ "vfat" "btrfs" ];
          boot.initrd.supportedFilesystems = lib.mkForce [ "btrfs" ];
          boot.loader.timeout = 0;
        })
      ] ++ nixpkgs.lib.optionals includeSDImage [
        ./nixos/sd-image.nix
        ({ config, pkgs, lib, ... }: {
          # The lean image has no data packs: each pack waits for "Get". The
          # full image has the packs with inFullImage in its store, with
          # their profiles and the selection (ADR 0040). Both have the same
          # system.
          #
          # current-build.json seeds the device's identity with its own store
          # path and, for a release image, its version (imageVersion). The
          # image system is not in the update manifest, so the manifest cannot
          # name its version. Every upgrade rewrites this file.
          sdImage.populateRootCommands = let
            currentBuild = { store_path = "${config.system.build.toplevel}"; }
              // lib.optionalAttrs (imageVersion != "") { version = imageVersion; };
          in ''
            mkdir -p ./files/home/pifinder/PiFinder_data
            mkdir -p ./files/var/lib/pifinder
            printf '%s\n' ${lib.escapeShellArg (builtins.toJSON currentBuild)} \
              > ./files/var/lib/pifinder/current-build.json
            # The first boot makes a random access point name and passphrase,
            # and deletes this file (pifinder-ap-profile in networking.nix).
            # The migration image does not have it: it has no Connect WiFi
            # screen that shows the passphrase.
            touch ./files/var/lib/pifinder/ap-provision
            # The same for the login password (nixos/first-password.nix).
            touch ./files/var/lib/pifinder/password-provision
          '' + lib.optionalString fullImage (fullImagePacks config);
          sdImage.storePaths = lib.optionals fullImage
            (map (pack: pack.package) (lib.attrValues (fullPacks config)));
          # nixos-hardware also sets this option with mkForce. At the same
          # priority the two scripts are joined, and its read-only copies stop
          # ours. The higher priority keeps only firmwareCommands.
          sdImage.populateFirmwareCommands = lib.mkOverride 40 firmwareCommands;
        })
      ] ++ nixpkgs.lib.optionals (!includeSDImage) [
        # Filesystem stub for closure builds (CI). Devices install these
        # builds, so root is the partition, not a label (see nixos/services.nix).
        ({ lib, ... }: {
          fileSystems."/" = {
            device = "/dev/mmcblk0p2";
            fsType = "btrfs";
            options = [ "compress=zstd:1" "noatime" ];
          };
          fileSystems."/boot/firmware" = {
            device = "/dev/disk/by-label/FIRMWARE";
            fsType = "vfat";
          };
        })
      ];
    };

    mkPifinderMigration = { includeSDImage ? false }: nixpkgs.lib.nixosSystem {
      system = "aarch64-linux";
      specialArgs = pythonInputs // { pifinderKernel = null; };
      modules = migrationModules ++ [
        { pifinder.devMode = false; }
        ({ lib, ... }: {
          # The migration converts the root to btrfs (ADR 0039).
          boot.supportedFilesystems = lib.mkForce [ "vfat" "btrfs" ];
          boot.initrd.supportedFilesystems = lib.mkForce [ "btrfs" ];
          boot.loader.timeout = 0;
        })
      ] ++ nixpkgs.lib.optionals includeSDImage [
        ./nixos/sd-image.nix
        ({ config, pkgs, lib, ... }: {
          sdImage.populateRootCommands = ''
            mkdir -p ./files/home/pifinder/PiFinder_data
            mkdir -p ./files/var/lib/pifinder
            # ADR 0039: last-ditch fallback for first-boot resolution when the
            # update manifest is unreachable. The manifest is the primary
            # source; this file is otherwise ignored and removed on success.
            # (The old closure-based tarball builder used to write it; the
            # image-based pipeline must bake it.)
            echo "${(mkPifinderSystem {}).config.system.build.toplevel}" \
              > ./files/var/lib/pifinder/first-boot-target
          '';
          # nixos-hardware also sets this option with mkForce. At the same
          # priority the two scripts are joined, and its read-only copies stop
          # ours. The higher priority keeps only firmwareCommands.
          sdImage.populateFirmwareCommands = lib.mkOverride 40 firmwareCommands;
        })
      ] ++ nixpkgs.lib.optionals (!includeSDImage) [
        # The migration tarball is built from this system (migrationTarball),
        # so root is the btrfs partition the migration makes (ADR 0039).
        ({ lib, ... }: {
          fileSystems."/" = {
            device = "/dev/mmcblk0p2";
            fsType = "btrfs";
            options = [ "compress=zstd:1" "noatime" ];
          };
          fileSystems."/boot/firmware" = {
            device = "/dev/disk/by-label/FIRMWARE";
            fsType = "vfat";
          };
        })
      ];
    };

    # Netboot configuration — NFS root, DHCP network in initrd
    mkPifinderNetboot = nixpkgs.lib.nixosSystem {
      system = "aarch64-linux";
      specialArgs = pythonInputs // { pifinderKernel = null; };
      modules = commonModules ++ [
        { pifinder.devMode = true; }
        {
          pifinder.cameraType = nixpkgs.lib.mkDefault "imx477";  # HQ camera for netboot dev
          pifinder.baseCameraType = "imx477";
        }
        # Camera specialisations for netboot (base is imx477)
        ({ ... }: {
          specialisation = {
            imx296.configuration = { pifinder.cameraType = "imx296"; };
            imx462.configuration = { pifinder.cameraType = "imx462"; };
          };
        })
        ({ lib, pkgs, ... }:
        let
          boot-splash = import ./nixos/pkgs/boot-splash.nix { inherit pkgs; };
        in {
          # Static passwd/group — NFS can't run activation scripts
          users.mutableUsers = false;
          # DNS for netboot (udhcpc doesn't configure resolvconf properly)
          networking.nameservers = [ "192.168.5.1" "8.8.8.8" ];
          boot.supportedFilesystems = lib.mkForce [ "vfat" "ext4" "nfs" ];
          boot.initrd.supportedFilesystems = [ "nfs" ];
          # Add SPI kernel module for early OLED splash
          boot.initrd.kernelModules = [ "spi_bcm2835" ];
          # Override the minimal module list from commonModules — add network drivers
          # Note: genet (RPi4 ethernet) is built into the kernel, not a module
          boot.initrd.availableKernelModules = lib.mkForce [
            "mmc_block" "usbhid" "usb_storage" "vc4" "autofs"
          ];
          # Static splash image, as early as possible
          boot.initrd.systemd.storePaths = [ "${boot-splash}/bin/boot-splash" ];
          boot.initrd.systemd.services.boot-splash = {
            description = "Show the static splash image";
            wantedBy = [ "initrd.target" ];
            after = [ "systemd-modules-load.service" ];
            unitConfig.DefaultDependencies = false;
            serviceConfig = {
              Type = "oneshot";
              ExecStart = "-${boot-splash}/bin/boot-splash --static";
            };
          };
          # Disable predictable interface names so eth0 works
          boot.kernelParams = [ "net.ifnames=0" "biosdevname=0" ];
          # DHCP on eth0 before the NFS root is mounted. The address stays
          # after stage 1, because the root file system needs it.
          boot.initrd.systemd.network = {
            enable = true;
            networks."10-eth0" = {
              matchConfig.Name = "eth0";
              networkConfig = {
                DHCP = "ipv4";
                KeepConfiguration = "yes";
              };
              linkConfig.RequiredForOnline = "routable";
            };
          };
          boot.initrd.network.flushBeforeStage2 = false;
          # NFS root filesystem - NFSv4 with disabled caching for Nix compatibility
          fileSystems."/" = {
            device = "192.168.5.12:/srv/nfs/pifinder";
            fsType = "nfs";
            options = [ "vers=4" "noac" "actimeo=0" ];
          };
          # Dummy /boot — not used for netboot but NixOS requires it
          fileSystems."/boot" = {
            device = "none";
            fsType = "tmpfs";
            neededForBoot = false;
          };
        })
      ];
    };
    # Custom u-boot variants
    pkgsAarch64 = import nixpkgs { system = "aarch64-linux"; };
    # Builds the data packs, and nothing else.
    pkgsPacks = import nixpkgs-packs { system = "aarch64-linux"; };
    # SD boot: straight to mmc extlinux, with the boot counter (ADR 0038).
    ubootSD = import ./nixos/pkgs/uboot-sd.nix { pkgs = pkgsAarch64; };
    # Netboot: PCI + DHCP + PXE
    ubootNetboot = pkgsAarch64.ubootRaspberryPi4_64bit.override {
      extraConfig = ''
        CONFIG_BOOTCOMMAND="pci enum; dhcp; pxe get; pxe boot"
      '';
    };

    configTxt = pkgsAarch64.writeText "config.txt" ''
      [pi3]
      kernel=u-boot-rpi3.bin

      [pi02]
      kernel=u-boot-rpi3.bin

      [pi4]
      kernel=u-boot-rpi4.bin
      enable_gic=1
      armstub=armstub8-gic.bin

      disable_overscan=1
      arm_boost=1

      # The firmware connects the CM4 USB 2 pins to the xhci controller.
      # The kernel DTB enables xhci through an overlay (nixos/hardware.nix).
      [cm4]
      otg_mode=1

      [all]
      arm_64bit=1
      enable_uart=1
      avoid_warnings=1

      # Rev 4: GPIO14 is the power-off kill line (ADR 0007). enable_uart=1
      # makes it UART TXD, and the first byte U-Boot prints cuts the power.
      # U-Boot needs enable_uart=1 (arch/arm/mach-bcm283x/Kconfig), and its
      # serial drivers check only GPIO15. So the firmware sets GPIO14 back to
      # an input, with the same pull-up as the board, before U-Boot starts.
      # U-Boot keeps a console, and no byte reaches the kill line. The kernel
      # side is the uart1 entry in the CM4 overlay (nixos/hardware.nix).
      [cm4]
      gpio=14=ip,pu
    '';

    # FAT firmware partition payload, shared by the SD images and the
    # migration tarball. Runs with a firmware/ directory in the cwd.
    firmwareCommands = let pkgs = pkgsAarch64; in ''
      (cd ${pkgs.raspberrypifw}/share/raspberrypi/boot && cp bootcode.bin fixup*.dat start*.elf $NIX_BUILD_TOP/firmware/)

      cp ${configTxt} firmware/config.txt

      # Pi3 files
      cp ${pkgs.ubootRaspberryPi3_64bit}/u-boot.bin firmware/u-boot-rpi3.bin
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2710-rpi-2-b.dtb firmware/
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2710-rpi-3-b.dtb firmware/
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2710-rpi-3-b-plus.dtb firmware/
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2710-rpi-cm3.dtb firmware/
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2710-rpi-zero-2.dtb firmware/
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2710-rpi-zero-2-w.dtb firmware/

      # Pi4 files
      cp ${ubootSD}/u-boot.bin firmware/u-boot-rpi4.bin
      # Boot counter off (magic 0xbd, version 1, count 0, upgrade_available 0).
      printf '\275\001\000\000' > firmware/pifinder.bootcount
      cp ${pkgs.raspberrypi-armstubs}/armstub8-gic.bin firmware/armstub8-gic.bin
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2711-rpi-4-b.dtb firmware/
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2711-rpi-400.dtb firmware/
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2711-rpi-cm4.dtb firmware/
      cp ${pkgs.raspberrypifw}/share/raspberrypi/boot/bcm2711-rpi-cm4s.dtb firmware/
    '';

    # Migration tarball, built straight from the minimal migration system's
    # closure (ADR 0039): boot/ is the FAT firmware payload, rootfs/ is the
    # btrfs root (store paths, their registration, extlinux + kernels in
    # /boot, and the first-boot fallback target). No SD image, no loop mount.
    migrationTarball = let
      pkgs = pkgsAarch64;
      cfg = (mkPifinderMigration {}).config;
      toplevel = cfg.system.build.toplevel;
      closure = pkgs.closureInfo { rootPaths = [ toplevel ]; };
    in pkgs.runCommand "pifinder-migration-tarball" {
      nativeBuildInputs = with pkgs.buildPackages; [ zstd gnutar ];
    } ''
      mkdir -p firmware files/boot files/nix/store
      ${firmwareCommands}

      ${cfg.boot.loader.generic-extlinux-compatible.populateCmd} -c ${toplevel} -d ./files/boot
      mkdir -p ./files/home/pifinder/PiFinder_data ./files/var/lib/pifinder
      # ADR 0039: last-ditch fallback for first-boot resolution when the
      # update manifest is unreachable.
      echo "${(mkPifinderSystem {}).config.system.build.toplevel}" \
        > ./files/var/lib/pifinder/first-boot-target

      xargs -a ${closure}/store-paths cp -a --target-directory=files/nix/store
      cp ${closure}/registration files/nix-path-registration

      mkdir -p pack
      mv firmware pack/boot
      mv files pack/rootfs
      mkdir -p $out
      tar --sort=name --owner=0 --group=0 --numeric-owner -C pack -cf - boot rootfs \
        | zstd -T0 -19 -o $out/pifinder-migration.tar.zst
    '';

    # Every tool in the dev shell, ruff included, comes from python/uv.lock
    # through uv2nix. uv stays available to edit the lock, but it must not
    # build its own .venv of wheels next to the Nix environment.
    uvShellEnv = pyPkgs: ''
      export PIFINDER_DEV_SHELL=1
      export UV_NO_SYNC=1
      export UV_PROJECT_ENVIRONMENT="${pyPkgs.devEnv}"
      export UV_PYTHON="${pyPkgs.devEnv}/bin/python"
      export UV_PYTHON_DOWNLOADS=never
    '';

    # Reproducible development environment for both desktop Linux and the
    # aarch64 PiFinder itself. Runtime-native bindings come from Nix, just as
    # they do in the systemd service; uv supplies the locked Python workspace.
    # The web variant adds the browser that the Selenium web tests drive.
    mkDevShell = { system, web ? false }: let
      pkgs = import nixpkgs {
        inherit system;
        # Same libcamera as the device, for picamera2.
        overlays = [ (import ./nixos/libcamera-overlay.nix) ];
      };
      pyPkgs = import ./nixos/pkgs/uv-python.nix {
        inherit pkgs pyproject-nix uv2nix pyproject-build-systems;
      };
      cedar-detect = import ./nixos/pkgs/cedar-detect.nix { inherit pkgs; };
      # The browser comes from nixpkgs without the libcamera overlay. With the
      # overlay, ffmpeg and SDL change, and chromium must build from source.
      browserPkgs = nixpkgs.legacyPackages.${system};
    in pkgs.mkShell {
      packages = [
        pyPkgs.devEnv
        pkgs.bashInteractive
        pkgs.uv
        pkgs.git
        pkgs.rsync
        pkgs.gobject-introspection
        pkgs.networkmanager
        pkgs.libcamera
        pkgs.gpsd
        cedar-detect
      ] ++ pkgs.lib.optionals web [
        browserPkgs.chromium
        browserPkgs.chromedriver
      ];
      shellHook = ''
        ${uvShellEnv pyPkgs}
        ${pkgs.lib.optionalString web "export CHROME_BINARY=${browserPkgs.chromium}/bin/chromium"}
        export PYTHONPATH="${pkgs.libcamera}/lib/python3.13/site-packages:$PYTHONPATH"
        export GI_TYPELIB_PATH="${import ./nixos/pkgs/nm-typelibs.nix { inherit pkgs; }}:$GI_TYPELIB_PATH"
        export LIBCAMERA_IPA_MODULE_PATH="${pkgs.libcamera}/lib/libcamera"
      '';
    };

    # A VM test on x86_64 that runs the app with its own Python environment.
    appVmTest = test: let
      pkgs = import nixpkgs {
        system = "x86_64-linux";
        overlays = [ (import ./nixos/libcamera-overlay.nix) ];
      };
      pyPkgs = import ./nixos/pkgs/uv-python.nix {
        inherit pkgs pyproject-nix uv2nix pyproject-build-systems;
      };
    in pkgs.testers.runNixOSTest (import test {
      inherit pkgs;
      inherit (pyPkgs) pifinderEnv;
    });

    # The data packs (ADR 0040): one per JSON shard list in nixos/pkgs/packs,
    # plus gaia-stars. Not in any system closure.
    dataPacks = let
      lib = nixpkgs.lib;
      packFiles = lib.filterAttrs (file: type: type == "regular" && lib.hasSuffix ".json" file)
        (builtins.readDir ./nixos/pkgs/packs);
    in (lib.mapAttrs' (file: _: lib.nameValuePair (lib.removeSuffix ".json" file)
      (import ./nixos/pkgs/data-pack.nix {
        pkgs = pkgsPacks;
        manifestFile = ./nixos/pkgs/packs + "/${file}";
      })) packFiles) // {
        gaia-stars = import ./nixos/pkgs/gaia-stars.nix { pkgs = pkgsPacks; };
      };

  in {
    inherit dataPacks;
    nixosConfigurations = {
      # SD card boot — camera baked into DT, switched via specialisations
      pifinder = mkPifinderSystem {};
      # Cache-compatible aarch64 userspace with a kernel cross-built on x86_64.
      pifinder-fast = mkPifinderSystem { kernel = pifinderCrossKernel; };
      # Migration — minimal bootable system, defers full system to first boot
      pifinder-migration = mkPifinderMigration {};
      # NFS netboot — for development on proxnix
      pifinder-netboot = mkPifinderNetboot;
    };
    images = {
      # Lean: the system and an empty PiFinder_data.
      pifinder = (mkPifinderSystem { includeSDImage = true; }).config.system.build.sdImage;
      pifinder-migration = (mkPifinderMigration { includeSDImage = true; }).config.system.build.sdImage;
      # Full: the lean image plus the packs with inFullImage.
      pifinder-full = (mkPifinderSystem {
        includeSDImage = true;
        fullImage = true;
      }).config.system.build.sdImage;
    };
    packages.aarch64-linux = {
      # The device's INDI, for the mount tests: nix shell .#indi
      indi = import ./nixos/pkgs/indi.nix { pkgs = pkgsAarch64; };
      migration-tarball = migrationTarball;
      uboot-sd = ubootSD;
      uboot-netboot = ubootNetboot;
      migration-boot-firmware = pkgsAarch64.runCommand "migration-boot-firmware" {} ''
        mkdir -p $out
        FW=${pkgsAarch64.raspberrypifw}/share/raspberrypi/boot

        # RPi firmware
        cp $FW/bootcode.bin $FW/fixup*.dat $FW/start*.elf $out/

        # Pi3 DTBs
        cp $FW/bcm2710-rpi-2-b.dtb $FW/bcm2710-rpi-3-b.dtb $FW/bcm2710-rpi-3-b-plus.dtb $out/
        cp $FW/bcm2710-rpi-cm3.dtb $FW/bcm2710-rpi-zero-2.dtb $FW/bcm2710-rpi-zero-2-w.dtb $out/

        # Pi4 DTBs
        cp $FW/bcm2711-rpi-4-b.dtb $FW/bcm2711-rpi-400.dtb $FW/bcm2711-rpi-cm4.dtb $FW/bcm2711-rpi-cm4s.dtb $out/

        # config.txt
        cp ${configTxt} $out/config.txt

        # u-boot binaries
        cp ${pkgsAarch64.ubootRaspberryPi3_64bit}/u-boot.bin $out/u-boot-rpi3.bin
        cp ${ubootSD}/u-boot.bin $out/u-boot-rpi4.bin

        # armstub
        cp ${pkgsAarch64.raspberrypi-armstubs}/armstub8-gic.bin $out/armstub8-gic.bin
      '';
    };

    packages.x86_64-linux.pifinder-kernel-cross = pifinderCrossKernel;
    # The same INDI for a developer desktop.
    packages.x86_64-linux.indi = import ./nixos/pkgs/indi.nix {
      pkgs = nixpkgs.legacyPackages.x86_64-linux;
    };

    # VM test of the indiserver service and its driver FIFO.
    checks.x86_64-linux.indiserver =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/indiserver/test.nix;
    # VM test of a second device that claims the address of the PiFinder.
    checks.x86_64-linux.arp-conflict =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/arp-conflict/test.nix;
    # VM test of the telemetry upload.
    checks.x86_64-linux.telemetry-log =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/telemetry-log/test.nix;

    # VM test of the GPS time path (gpsd -> chrony -> system clock).
    checks.x86_64-linux.chrony-gps =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/chrony-gps/test.nix;
    # VM test of the space guard that frees a full SD card at boot.
    checks.x86_64-linux.space-guard =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/space-guard/test.nix;
    # VM test of the full app with fake hardware. No workflow runs it.
    checks.x86_64-linux.update-cleanup =
      appVmTest ./nixos/tests/update-cleanup/test.nix;

    checks.x86_64-linux.app-smoke = appVmTest ./nixos/tests/app-smoke/test.nix;
    # VM test of the card health verdict on a real btrfs file system (ADR 0058).
    checks.x86_64-linux.card-health =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/card-health/test.nix;
    # VM test of the data packs on the device (ADR 0040).
    checks.x86_64-linux.packs =
      appVmTest ./nixos/tests/packs/test.nix;
    # VM test of the camera switch scripts with fake systems.
    checks.x86_64-linux.camera-switch =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/camera-switch/test.nix;
    # VM test of the record that each shutdown and restart writes.
    checks.x86_64-linux.stop-log =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/stop-log/test.nix;
    # VM test of the diagnostics record that each failure path writes.
    checks.x86_64-linux.diagnostics =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/diagnostics/test.nix;
    # VM test of the migration system WiFi: AP fallback and the repair of
    # the networks converted from Pi OS, with virtual radios.
    checks.x86_64-linux.migration-wifi =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/migration-wifi/test.nix;
    # VM test of the access point: its random name and passphrase on a new SD
    # image, and the change of both through sys_utils.
    checks.x86_64-linux.ap-security =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/ap-security/test.nix;
    # VM test of the WiFi scan that the Network page lists.
    checks.x86_64-linux.wifi-scan =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/wifi-scan/test.nix;
    # VM test of the SMB share and its login (ADR 0072).
    checks.x86_64-linux.file-share =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/file-share/test.nix;
    # VM test of the random login password on a new SD image.
    checks.x86_64-linux.first-password =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/first-password/test.nix;
    # The WiFi repair with 1000 random networks through the 2.6.4 converter.
    checks.x86_64-linux.migration-wifi-random =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/migration-wifi/random.nix;
    # The WiFi repair with each source of the Pi OS files, and an old ext4
    # image that has wrong checksums.
    checks.x86_64-linux.migration-wifi-sources =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/migration-wifi/sources.nix;

    # The Pi OS initramfs script that converts a card, with a power loss at
    # each step.
    checks.x86_64-linux.migration-init =
      nixpkgs.legacyPackages.x86_64-linux.testers.runNixOSTest ./nixos/tests/migration-init/test.nix;

    devShells = {
      x86_64-linux.default = mkDevShell { system = "x86_64-linux"; };
      x86_64-linux.web = mkDevShell { system = "x86_64-linux"; web = true; };
      aarch64-linux.default = mkDevShell { system = "aarch64-linux"; };
      aarch64-linux.web = mkDevShell { system = "aarch64-linux"; web = true; };
    };

    devShells.aarch64-darwin.default = let
      pkgs = import nixpkgs { system = "aarch64-darwin"; };
      pyPkgs = import ./nixos/pkgs/uv-python-darwin.nix {
        inherit pkgs pyproject-nix uv2nix pyproject-build-systems;
      };
      cedar-detect = import ./nixos/pkgs/cedar-detect.nix { inherit pkgs; };
    in pkgs.mkShell {
      packages = [ pyPkgs.devEnv pkgs.uv cedar-detect ];
      shellHook = uvShellEnv pyPkgs;
    };
  };
}
