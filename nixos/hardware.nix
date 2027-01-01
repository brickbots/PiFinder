{ config, lib, pkgs, nixos-hardware, pifinderKernel ? null, ... }:
let
  cfg = config.pifinder;

  # Camera overlay name mapping. imx462 deliberately uses the imx290 overlay:
  # that is the exact configuration PiFinder ships on Raspbian
  # (switch_camera.py writes "dtoverlay=imx290,clock-frequency=74250000"), so
  # the sony,imx290lqr driver path is field-proven on this sensor. The kernel
  # also ships imx462.dtbo (sony,imx462lqr, dedicated init registers) — an
  # untested-here alternative. The clock-frequency parameter is the part that
  # actually matters; see cameraClockDtbo below.
  cameraDriver = {
    imx296 = "imx296";
    imx462 = "imx290";
    imx477 = "imx477";
  }.${cfg.cameraType};

  # Compile DTS text to DTBO
  compileOverlay = name: dtsText: pkgs.deviceTree.compileDTS {
    name = "${name}-dtbo";
    dtsFile = pkgs.writeText "${name}.dts" dtsText;
  };

  # SPI0 — no nixos-hardware option, use custom overlay
  spi0Dtbo = compileOverlay "spi0" ''
    /dts-v1/;
    /plugin/;
    / { compatible = "brcm,bcm2711"; };
    &spi0 { status = "okay"; };
  '';

  # UART3 for the on-board GPS (published as /dev/gpsuart by udev)
  uart3Dtbo = compileOverlay "uart3" ''
    /dts-v1/;
    /plugin/;
    / { compatible = "brcm,bcm2711"; };
    &uart3 { status = "okay"; };
  '';

  # Bluetooth chip on UART0, GPIO30-33 (the same on the Pi 4B and the CM4).
  # The kernel DTB gives the port only TXD and RXD (GPIO32/33) and expects the
  # Pi firmware to add CTS and RTS (GPIO30/31) to bt_pins. U-Boot loads this
  # DTB from the card and does not copy that change, so the pins are set here.
  # Without them the port waits for CTS: each command to the chip times out
  # and hci0 does not start. See docs/adr/0070-bluetooth-devices.md.
  bluetoothUartDtbo = compileOverlay "bluetooth-uart" ''
    /dts-v1/;
    /plugin/;
    / { compatible = "brcm,bcm2711"; };
    &bt_pins {
      brcm,pins = <30 31>;
      brcm,function = <7 7>;  /* ALT3 = CTS0, RTS0 */
      brcm,pull = <2 0>;      /* CTS0 up, RTS0 none */
    };
  '';

  # Peripheral I2C (BNO055 IMU, rev-4 BQ25895 charger) as a bit-banged
  # i2c-gpio bus on the standard SDA/SCL pins (GPIO2/GPIO3). The BCM2711
  # hardware I2C block corrupts transfers when a slave stretches the clock
  # (a silicon bug; the BNO055 stretches routinely) — the previous
  # workaround, running &i2c1 at 10 kHz, only lowered the corruption odds
  # while making every IMU transaction ~10x slower. i2c-gpio implements
  # clock stretching per spec at ~60-100 kHz effective. &i2c1 is disabled
  # explicitly so the hardware block never claims the pins; the Python
  # side (PiFinder.i2c_bus.get_i2c) discovers this adapter through sysfs.
  i2cGpioDtbo = compileOverlay "i2c-gpio" ''
    /dts-v1/;
    /plugin/;
    / { compatible = "brcm,bcm2711"; };
    &i2c1 { status = "disabled"; };
    &{/} {
      i2c_gpio: i2c-gpio {
        compatible = "i2c-gpio";
        sda-gpios = <&gpio 2 6>;  /* GPIO_OPEN_DRAIN */
        scl-gpios = <&gpio 3 6>;  /* GPIO_OPEN_DRAIN */
        i2c-gpio,delay-us = <2>;
        #address-cells = <1>;
        #size-cells = <0>;
      };
    };
  '';

  # PWM: GPIO 13 (channel 1) keypad backlight + GPIO 12 (channel 0) rev-4
  # buzzer earcons. Both ALT0 (function 4): GPIO12 = PWM0_0, GPIO13 = PWM0_1.
  # Muxing GPIO12 unconditionally is safe — rev-3 boards leave it unconnected
  # and the sound process only spawns when the rev-4 charger is detected.
  pwmDtbo = compileOverlay "pwm" ''
    /dts-v1/;
    /plugin/;
    / { compatible = "brcm,bcm2711"; };
    &gpio {
      pwm_pins: pwm_pins {
        brcm,pins = <12 13>;
        brcm,function = <4 4>;  /* ALT0 = PWM0_0, PWM0_1 */
      };
    };
    &pwm {
      status = "okay";
      pinctrl-names = "default";
      pinctrl-0 = <&pwm_pins>;
    };
  '';

  # Rev-4 power-off latch (ADR 0007 on main): driving GPIO14 low trips the
  # LTC2954 and cuts power. The kernel's gpio-poweroff handler runs strictly
  # after filesystems are down, and only on a real power-off (reboot takes a
  # different path). Active-low; the board's hardware pull-up on GPIO14 holds
  # power on until the handler fires.
  #
  # Applied to the CM4 device tree only — see the fdtoverlay loop below.
  # Registering the handler REPLACES the firmware power-off path, it does not
  # add to it. On a Pi 4B (rev 3) nothing answers GPIO14, so the handler waits
  # out its 3 s timeout, logs a WARN backtrace and parks the kernel: the screen
  # keeps showing "Shutting Down" and the unit never halts. ADR 0007 called
  # that cosmetic and provisioned the overlay unconditionally; ADR 0034
  # supersedes it. Raspbian gates the same overlay with a [cm4] config.txt
  # filter; the equivalent here is the per-DTB overlay list, because u-boot
  # picks the DTB from the board revision at boot.
  #
  # The overlay also disables uart1, the mini UART on GPIO14/15. The tree
  # marks it okay and points stdout-path at it, so without this line the
  # kernel registers it as ttyS0 and as the default console, and a later
  # pinctrl change could make GPIO14 TXD again. The CM4 config.txt sets the
  # pin to an input for U-Boot (flake.nix).
  gpioPoweroffDtbo = compileOverlay "gpio-poweroff" ''
    /dts-v1/;
    /plugin/;
    / { compatible = "brcm,bcm2711"; };
    &{/} {
      power_ctrl: power_ctrl {
        compatible = "gpio-poweroff";
        gpios = <&gpio 14 1>;  /* GPIO_ACTIVE_LOW */
        timeout-ms = <3000>;
      };
    };
    &uart1 { status = "disabled"; };
  '';

  # USB host mode on the USB 2 pins of the SoC. These pins go to the USB-C
  # connector on a Pi 4B, and to the USB 2 pins of the CM4 module. Both
  # kernel DTBs disable both controllers for these pins. U-Boot boots with
  # FDTDIR, so the firmware DTB changes from config.txt do not reach the
  # kernel. The overlays below do the same changes.
  #
  # Pi 4B: the dwc2 controller in host mode. This is the Raspberry Pi dwc2
  # overlay with dr_mode=host, the setting that Raspbian writes to
  # config.txt ("dtoverlay=dwc2,dr_mode=host"). The new compatible string
  # selects the dwc2 driver instead of dwc_otg. The kernel has both drivers
  # built in.
  dwc2HostDtbo = compileOverlay "dwc2-host" ''
    /dts-v1/;
    /plugin/;
    / { compatible = "brcm,bcm2711"; };
    &usb {
      compatible = "brcm,bcm2835-usb";
      dr_mode = "host";
      g-np-tx-fifo-size = <32>;
      g-rx-fifo-size = <558>;
      g-tx-fifo-size = <512 512 512 512 512 256 256>;
      status = "okay";
    };
  '';

  # CM4: the xhci controller. "otg_mode=1" in the CM4 config.txt section
  # makes the firmware connect the USB 2 pins to xhci. The firmware also
  # enables the xhci node in its own DTB, which the kernel does not get.
  # This overlay enables the node in the DTB that the kernel gets. The
  # kernel has the generic-xhci platform driver built in.
  xhciDtbo = compileOverlay "xhci" ''
    /dts-v1/;
    /plugin/;
    / { compatible = "brcm,bcm2711"; };
    &xhci { status = "okay"; };
  '';

  # Camera overlay from kernel's DTB overlays directory
  cameraDtbo = "${config.boot.kernelPackages.kernel}/dtbs/overlays/${cameraDriver}.dtbo";

  # PiFinder's imx462 module has a 74.25 MHz oscillator, but the kernel's
  # imx290/imx462 overlays default the xclk to 37.125 MHz. Raspbian fixes this
  # with the overlay parameter "clock-frequency=74250000"; fdtoverlay cannot
  # apply overlay parameters (__overrides__), so without this the default
  # sneaks through and the driver programs INCKSEL/PLL for the wrong xclk —
  # the sensor enumerates on I2C but never delivers frames and libcamera
  # reports "Camera frontend has timed out" with an empty kernel log.
  # Override both places the Raspbian parameter writes: the fixed-clock node
  # (the driver's clk_set_rate must match its rate) and the sensor node
  # property (the driver selects the INCKSEL register set from it). Must be
  # applied after cameraDtbo: &cam_node is defined by the camera overlay and
  # resolves from its merged symbols.
  cameraClockDtbo = compileOverlay "imx462-xclk" ''
    /dts-v1/;
    /plugin/;
    / { compatible = "brcm,bcm2711"; };
    &cam1_clk { clock-frequency = <74250000>; };
    &cam_node { clock-frequency = <74250000>; };
  '';
in {
  options.pifinder = {
    cameraType = lib.mkOption {
      type = lib.types.enum [ "imx296" "imx462" "imx477" ];
      default = "imx462";
      description = "Camera sensor type for PiFinder";
    };
    baseCameraType = lib.mkOption {
      type = lib.types.enum [ "imx296" "imx462" "imx477" ];
      default = "imx462";
      description = ''
        Camera of the base system. Each other camera has a specialisation
        that sets cameraType. A specialisation keeps this value, so the
        camera switch scripts know the base camera in each system.
      '';
    };
  };

  config = {
    assertions = [ {
      assertion = config.isSpecialisation || cfg.cameraType == cfg.baseCameraType;
      message = "pifinder.baseCameraType must equal pifinder.cameraType in the base system.";
    } ];

    # Scripted stage 1, as on NixOS 25.11. 26.05 defaults to the systemd
    # initrd; moving to it changes the early boot path and needs its own
    # device test. The netboot config also uses scripted-initrd options.
    boot.initrd.systemd.enable = false;

    # The nixos-hardware Raspberry Pi kernel expression fixes its patch list
    # after normal package overrides, so boot.kernelPatches cannot extend it.
    boot.kernelPackages = lib.mkForce (pkgs.linuxPackagesFor (
      if pifinderKernel != null then pifinderKernel else
      import ./pkgs/pifinder-kernel.nix { inherit pkgs nixos-hardware; }
    ));

    # BCM2711 device trees: Pi 4B (PiFinder rev 3) and CM4 (PiFinder v4).
    # The deviceTree.package override below processes exactly these two.
    hardware.deviceTree.filter = "bcm2711-rpi-*.dtb";
    # No explicit deviceTree.name: extlinux then emits FDTDIR instead of FDT,
    # and u-boot appends its board-detected ${fdtfile} to it — which on 64-bit
    # u-boot already carries the broadcom/ subdirectory prefix (DTB_DIR in
    # board/raspberrypi/rpi/rpi.c). One image thus boots the matching DTB on
    # both the 4B and the CM4. Rollback if a board fails to pick its DTB:
    # set hardware.deviceTree.name = "broadcom/<board>.dtb" to force FDT.
    hardware.deviceTree.name = null;

    # Firmware: the nixos-hardware Pi 4 module enables the full redistributable
    # set — linux-firmware alone is ~723MB uncompressed, 40% of the migration
    # tarball, for hardware this board doesn't have. The Pi 4 needs only the
    # Broadcom wifi/BT blobs (~10MB). Boot firmware (start.elf etc.) is
    # separate and unaffected (populateFirmwareCommands).
    hardware.enableRedistributableFirmware = lib.mkForce false;
    hardware.firmware = [ pkgs.raspberrypiWirelessFirmware ];

    # Bluetooth keyboards and remotes. The app pairs them over D-Bus
    # (PiFinder/bluetooth.py) and reads their keys through libinput.
    # With the BlueZ defaults nobody can find the PiFinder, and a pairing is only
    # possible while the Bluetooth screen is open.
    hardware.bluetooth.enable = true;

    # The chip has power only while its driver is loaded. Bluetooth is off by
    # default, so the driver does not load at boot. The app starts this unit
    # when the setting is On (PiFinder.sys_utils.set_bluetooth_power). BlueZ
    # and BlueALSA start when the adapter appears.
    boot.blacklistedKernelModules = [ "hci_uart" ];
    systemd.services.pifinder-bluetooth = {
      description = "PiFinder Bluetooth chip";
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = "${pkgs.kmod}/bin/modprobe hci_uart";
        ExecStop = "${pkgs.kmod}/bin/modprobe -r hci_uart";
      };
    };

    # Sound of Bluetooth headsets and speakers. BlueALSA makes each one an ALSA
    # device ("bluealsa") without a sound server or a user session. The app does
    # not use sound devices yet; without this service a headset cannot connect.
    # The unit and the D-Bus policy of the package need the bluealsa user.
    services.dbus.packages = [ pkgs.bluez-alsa ];
    systemd.packages = [ pkgs.bluez-alsa ];
    systemd.services.bluealsa = {
      wantedBy = [ "bluetooth.target" ];
      # a2dp-source: music and speech to a headset or speaker.
      # hfp-ag, hsp-ag: a call, which is the only mode with a microphone.
      serviceConfig.ExecStart = [
        ""
        "${pkgs.bluez-alsa}/bin/bluealsa -S -p a2dp-source -p hfp-ag -p hsp-ag"
      ];
    };
    users.users.bluealsa = { isSystemUser = true; group = "bluealsa"; };
    users.groups.bluealsa = { };
    environment.etc."alsa/conf.d/20-bluealsa.conf".source =
      "${pkgs.bluez-alsa}/etc/alsa/conf.d/20-bluealsa.conf";

    # I2C enabled (loads i2c-dev module, creates i2c group)
    hardware.i2c.enable = true;
    # The bit-banged bus driver (DT modalias autoload also works when built
    # as a module; listing it here makes the dependency explicit)
    boot.kernelModules = [ "i2c-gpio" ];

    # GPIO14 is the rev-4 power-off kill line (gpio-poweroff overlay above).
    # Its UART function is TXD, so nothing may drive serial console bytes onto
    # it (ADR 0007). On the CM4 the firmware sets the pin to an input and the
    # overlay disables uart1. No console= kernel param names a serial port
    # (nixos/sd-image.nix), and this keeps a getty off the PL011.
    systemd.services."serial-getty@ttyAMA0".enable = false;

    # Apply all DT overlays via fdtoverlay, bypassing NixOS apply_overlays.py
    # which rejects RPi camera overlays due to compatible string mismatch
    # (overlays declare "brcm,bcm2835" but kernel DTBs use "brcm,bcm2711")
    hardware.deviceTree.package = let
      kernelDtbs = config.hardware.deviceTree.dtbSource;
    in lib.mkForce (pkgs.runCommand "device-tree-with-overlays" {
      nativeBuildInputs = [ pkgs.dtc ];
    } ''
      mkdir -p $out/broadcom
      for dtb in ${kernelDtbs}/broadcom/bcm2711-rpi-4-b.dtb \
                 ${kernelDtbs}/broadcom/bcm2711-rpi-cm4.dtb; do
        # The power-off latch is rev-4 (CM4) hardware; on a 4B it hangs the
        # halt instead of cutting power. One image still serves both boards,
        # and a card moved between units picks the right tree at the next
        # boot. See the gpioPoweroffDtbo comment above and ADR 0034.
        # Each board also gets its own USB host overlay (see dwc2HostDtbo).
        case "$(basename $dtb)" in
          bcm2711-rpi-cm4.dtb)
            poweroffDtbo="${gpioPoweroffDtbo}"
            usbDtbo="${xhciDtbo}" ;;
          *)
            poweroffDtbo=""
            usbDtbo="${dwc2HostDtbo}" ;;
        esac
        fdtoverlay -i "$dtb" \
          -o "$out/broadcom/$(basename $dtb)" \
          ${i2cGpioDtbo} ${spi0Dtbo} ${uart3Dtbo} ${bluetoothUartDtbo} ${pwmDtbo} $poweroffDtbo $usbDtbo ${cameraDtbo} \
          ${lib.optionalString (cfg.cameraType == "imx462") cameraClockDtbo}
      done
    '');

    # udev rules for hardware access without root
    services.udev.extraRules = ''
      SUBSYSTEM=="spidev", GROUP="spi", MODE="0660"
      SUBSYSTEM=="i2c-dev", GROUP="i2c", MODE="0660"
      SUBSYSTEM=="pwm", GROUP="gpio", MODE="0660"
      SUBSYSTEM=="gpio", GROUP="gpio", MODE="0660"
      KERNEL=="gpiomem", GROUP="gpio", MODE="0660"
      # On-board GPS UART (uart3, fe201600 on BCM2711): the kernel's ttyAMA
      # numbering is not stable across versions, so match the DT node and
      # publish a fixed name for gpsd to open.
      SUBSYSTEM=="tty", KERNELS=="fe201600.serial", SYMLINK+="gpsuart", GROUP="dialout", MODE="0660", TAG+="systemd", ENV{SYSTEMD_WANTS}+="gpsd-add-uart.service"
      # DMA heap for libcamera/picamera2 (CMA memory allocation)
      SUBSYSTEM=="dma_heap", GROUP="video", MODE="0660"
    '';

    # Root has no password: nobody logs in as root. Root access is sudo from
    # the pifinder user (wheel, asks the pifinder password).
    users.users.root.hashedPassword = "!";
    users.users.pifinder = {
      isNormalUser = true;
      # MUST stay initialPassword (not hashedPassword): the web UI changes this
      # password at runtime via `sudo pifinder-set-password`
      # (sys_utils.change_password).
      # initialPassword applies only at account creation, so that change
      # persists; hashedPassword would re-enforce "solveit" on every activation
      # and silently revert the user's password on the next upgrade.
      initialPassword = "solveit";
      extraGroups = [ "wheel" "spi" "i2c" "gpio" "dialout" "video" "networkmanager" "systemd-journal" "input" "audio" ];
    };
    users.groups = {
      spi = {};
      i2c = {};
      gpio = {};
    };
  };
}
