{ pkgs, ... }:
let
  indi = import ./pkgs/indi.nix { inherit pkgs; };
  # udev helper: prints PIFINDER_MOUNT_PORT=1 when the tty is the mount port
  # in the file. The first argument is "vendor=" and the USB vendor id of
  # the tty. The other arguments are its device node and its links,
  # relative to /dev. With "auto" in the file, every USB serial tty is the
  # mount port, except a u-blox GPS (USB vendor id 1546).
  mountPort = pkgs.writeShellScript "pifinder-mount-port" ''
    vendor=''${1#vendor=}
    shift
    port=$(${pkgs.coreutils}/bin/head -n 1 /var/lib/pifinder/mount/usb 2>/dev/null) || exit 0
    [ -n "$port" ] || exit 0
    if [ "$port" = auto ]; then
      [ "$vendor" = 1546 ] && exit 0
      echo PIFINDER_MOUNT_PORT=1
      exit 0
    fi
    for name in "$@"; do
      case "$name" in
        /dev/*) path=$name ;;
        *) path=/dev/$name ;;
      esac
      if [ "$path" = "$port" ]; then
        echo PIFINDER_MOUNT_PORT=1
        exit 0
      fi
    done
  '';
in
{
  config = {
    # ---------------------------------------------------------------------------
    # INDI server for mount control
    # ---------------------------------------------------------------------------
    # indiserver runs only while mount control is on: PiFinder creates
    # /var/lib/pifinder/mount/enabled and starts the service, and removes
    # the file and stops the service when mount control goes off
    # (mount_service.py). The file persists, so the boot does the same.
    # indiserver starts with no driver. PiFinder starts the mount driver that
    # the user selects by writing "start <driver>" to the FIFO, and stops it
    # with "stop <driver>", so a driver change needs no restart of this
    # service. Port 7624 is not in the firewall, so only local clients can
    # connect.
    environment.systemPackages = [ indi ];

    # USB serial contention. Two services open a new USB serial port:
    # - ModemManager probes it with AT commands. PiFinder has no modem, and the
    #   probe can upset a mount controller, so ModemManager is off.
    # - gpsd hotplug (25-gpsd.rules) opens the generic USB-serial bridges
    #   (CP210x, ATEN, Prolific), and mount controllers use them too. While
    #   mount control is on with a USB connection, PiFinder writes the mount
    #   port to /var/lib/pifinder/mount/usb, for example /dev/ttyUSB0 or a
    #   /dev/serial/by-id link. This rule keeps gpsd off the tty with that
    #   name or link, so gpsd never probes the mount. A GPS on any other
    #   port still goes to gpsd. With the port "auto", PiFinder finds the
    #   mount at each connect, so the rule keeps gpsd off every USB serial
    #   tty except a u-blox GPS. The file persists, so the rule also holds
    #   at boot, before PiFinder starts.
    networking.modemmanager.enable = false;
    services.udev.extraRules = ''
      ACTION=="add|change", SUBSYSTEM=="tty", KERNEL=="ttyUSB*|ttyACM*", TEST=="/var/lib/pifinder/mount/usb", IMPORT{program}="${mountPort} vendor=$env{ID_VENDOR_ID} $devnode $links"
      ACTION=="add|change", SUBSYSTEM=="tty", ENV{PIFINDER_MOUNT_PORT}=="1", ENV{SYSTEMD_WANTS}=""
    '';
    systemd.tmpfiles.rules = [ "d /var/lib/pifinder/mount 0755 pifinder users -" ];

    security.sudo.extraRules = [{
      users = [ "pifinder" ];
      commands = [
        { command = "/run/current-system/sw/bin/systemctl start indiserver.service"; options = [ "NOPASSWD" ]; }
        { command = "/run/current-system/sw/bin/systemctl stop indiserver.service"; options = [ "NOPASSWD" ]; }
      ];
    }];

    systemd.services.indiserver = {
      description = "INDI server for mount control";
      wantedBy = [ "multi-user.target" ];
      unitConfig.ConditionPathExists = "/var/lib/pifinder/mount/enabled";
      # indiserver runs a driver by its name from PATH.
      path = [ indi ];
      serviceConfig = {
        User = "pifinder";
        # Mount drivers open USB serial ports.
        SupplementaryGroups = [ "dialout" ];
        RuntimeDirectory = "indi";
        ExecStartPre = "${pkgs.coreutils}/bin/mkfifo -m 0600 /run/indi/fifo";
        ExecStart = "${indi}/bin/indiserver -p 7624 -f /run/indi/fifo";
        Restart = "always";
        RestartSec = 5;
        # The drivers keep their config in ~/.indi, so the home stays
        # writable. They need the serial devices, so /dev stays as it is.
        NoNewPrivileges = true;
        ProtectSystem = "full";
        PrivateTmp = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectControlGroups = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        RestrictRealtime = true;
      };
    };

    # PiFinder reads the mount driver list from the INDI driver XML files.
    # The mount process starts the driver through the FIFO. While mount
    # control is off, the indiserver condition is false, and PiFinder
    # starts without it.
    systemd.services.pifinder.wants = [ "indiserver.service" ];
    systemd.services.pifinder.after = [ "indiserver.service" ];
    systemd.services.pifinder.environment = {
      INDI_DATA_DIR = "${indi}/share/indi";
      INDI_FIFO = "/run/indi/fifo";
    };
  };
}
