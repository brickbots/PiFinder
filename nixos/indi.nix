{ pkgs, ... }:
let
  indi = import ./pkgs/indi.nix { inherit pkgs; };
  # udev helper: prints PIFINDER_MOUNT_PORT=1 when the tty is the mount port
  # in the file. The first argument is "vendor=" and the USB vendor id of
  # the tty. The other arguments are its device node and its links,
  # relative to /dev. With "auto" in the file, every USB serial tty is the
  # mount port, except a u-blox GPS (USB vendor id 1546) and a device with
  # a GPS word in its by-id name (GPS_WORDS in mount_client/settings.py).
  # Other links do not count: gpsd gives a link "gps0" to each bridge that
  # it claims.
  mountPort = pkgs.writeShellScript "pifinder-mount-port" ''
    vendor=''${1#vendor=}
    shift
    port=$(${pkgs.coreutils}/bin/head -n 1 /var/lib/pifinder/mount/usb 2>/dev/null) || exit 0
    [ -n "$port" ] || exit 0
    if [ "$port" = auto ]; then
      [ "$vendor" = 1546 ] && exit 0
      shopt -s nocasematch
      for name in "$@"; do
        case "$name" in
          *serial/by-id/*u-blox* | *serial/by-id/*gps* | *serial/by-id/*gnss*) exit 0 ;;
        esac
      done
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
  # The socket of the PiFinder INDI device (python/PiFinder/telescope_server/indi_device.py).
  deviceSocket = "/run/pifinder/indi.sock";
  # Advanced > Mount Network (python/PiFinder/mount_client/network.py): PiFinder
  # creates this file, and the firewall then opens the mount server.
  mountNetworkDir = "/var/lib/pifinder/indi";
  mountNetworkFile = "${mountNetworkDir}/mount-network";
  # The driver that the public indiserver runs: a relay between indiserver
  # (stdin and stdout) and the PiFinder INDI device. socat waits until the
  # socket exists. A PiFinder restart closes the socket, and the loop
  # connects again, so indiserver keeps the driver.
  deviceRelay = pkgs.writeShellScriptBin "indi_pifinder" ''
    while true; do
      ${pkgs.socat}/bin/socat STDIO UNIX-CONNECT:${deviceSocket},forever,interval=2
      sleep 1
    done
  '';
  # The protection options of the two indiservers. The mount drivers keep
  # their config in ~/.indi, so the home stays writable. They need the
  # serial devices, so /dev stays as it is.
  serverProtection = {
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
in
{
  config = {
    # ---------------------------------------------------------------------------
    # INDI servers
    # ---------------------------------------------------------------------------
    # Two indiservers, because an indiserver shows every device to every
    # client:
    # - indiserver (port 7625, local only) runs the mount driver. PiFinder
    #   mount control is its only client.
    # - indiserver-public (port 7624, in the firewall) has only the PiFinder
    #   device. INDI clients such as SkySafari 7 see the plate-solve
    #   position there, and a GoTo goes through PiFinder mount control.
    # The two servers need different local sockets (-u), else the second
    # server exits.
    #
    # The mount indiserver runs only while mount control is on: PiFinder
    # creates /var/lib/pifinder/mount/enabled and starts the service, and
    # removes the file and stops the service when mount control goes off
    # (mount_client/service.py). The file persists, so the boot does the same.
    # It starts with no driver. PiFinder starts the mount driver that the
    # user selects by writing "start <driver>" to the FIFO, and stops it with
    # "stop <driver>", so a driver change needs no restart of this service.
    environment.systemPackages = [ indi ];
    networking.firewall.allowedTCPPorts = [ 7624 ];

    # Advanced > Mount Network: an advanced INDI client such as KStars/Ekos
    # can use the mount server (port 7625) directly. The rule is in the
    # firewall only while the marker file exists. The path unit reloads the
    # firewall when PiFinder creates or removes the file.
    networking.firewall.extraCommands = ''
      if [ -e ${mountNetworkFile} ]; then
        ip46tables -A nixos-fw -p tcp --dport 7625 -j nixos-fw-accept
      fi
    '';
    systemd.paths.pifinder-mount-network = {
      wantedBy = [ "multi-user.target" ];
      pathConfig = {
        PathChanged = mountNetworkDir;
        Unit = "pifinder-mount-network.service";
      };
    };
    systemd.services.pifinder-mount-network = {
      description = "Apply Advanced > Mount Network to the firewall";
      serviceConfig.Type = "oneshot";
      script = "${pkgs.systemd}/bin/systemctl reload firewall.service";
    };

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
    #   tty except a GPS with a GPS name. After a good connect, the file has
    #   the link of the mount device, and gpsd gets all other ports. The
    #   file persists, so the rule also holds
    #   at boot, before PiFinder starts. udev applies the rule only at
    #   plug-in, so gpsd can already hold the port, for example after a boot
    #   with mount control off. When mount control starts, PiFinder tells
    #   gpsd to close the mount port (gpsdctl remove, sudo rules below).
    #   The search for the mount port listens on the devices. It gives a
    #   device that sends GPS data to gpsd (gpsdctl add).
    networking.modemmanager.enable = false;
    services.udev.extraRules = ''
      ACTION=="add|change", SUBSYSTEM=="tty", KERNEL=="ttyUSB*|ttyACM*", TEST=="/var/lib/pifinder/mount/usb", IMPORT{program}="${mountPort} vendor=$env{ID_VENDOR_ID} $devnode $links"
      ACTION=="add|change", SUBSYSTEM=="tty", ENV{PIFINDER_MOUNT_PORT}=="1", ENV{SYSTEMD_WANTS}=""
    '';
    systemd.tmpfiles.rules = [
      "d /var/lib/pifinder/mount 0755 pifinder users -"
      "d ${mountNetworkDir} 0755 pifinder users -"
    ];

    security.sudo.extraRules = [{
      users = [ "pifinder" ];
      commands = [
        { command = "/run/current-system/sw/bin/systemctl start indiserver.service"; options = [ "NOPASSWD" ]; }
        { command = "/run/current-system/sw/bin/systemctl stop indiserver.service"; options = [ "NOPASSWD" ]; }
        { command = "/run/current-system/sw/sbin/gpsdctl add /dev/tty*"; options = [ "NOPASSWD" ]; }
        { command = "/run/current-system/sw/sbin/gpsdctl remove /dev/tty*"; options = [ "NOPASSWD" ]; }
      ];
    }];

    systemd.services.indiserver = {
      description = "INDI server for mount control";
      after = [ "pifinder-recovery-hold.service" ];
      wantedBy = [ "multi-user.target" ];
      # Mount control on, and not in recovery mode, which has no mount
      # control.
      unitConfig.ConditionPathExists = [
        "/var/lib/pifinder/mount/enabled"
        "!/run/pifinder-recovery-mode"
      ];
      # indiserver runs a driver by its name from PATH.
      path = [ indi ];
      serviceConfig = serverProtection // {
        User = "pifinder";
        # Mount drivers open USB serial ports.
        SupplementaryGroups = [ "dialout" ];
        RuntimeDirectory = "indi";
        ExecStartPre = "${pkgs.coreutils}/bin/mkfifo -m 0600 /run/indi/fifo";
        # -v: the journal gets each FIFO command, each driver start with
        # its process id, and each client connect, but no INDI traffic.
        # The log download of the web Logs page includes this journal.
        ExecStart = "${indi}/bin/indiserver -v -p 7625 -u /run/indi/mount -f /run/indi/fifo";
        # The journal does not get the lines that give the site (PCRE2, the
        # words of without_site() in PiFinder/location_log.py).
        LogFilterPatterns = ''~(?i)\b(lat|latitude|long?|longitude|elevation|location|site|lst)\b\D*\d'';
        Restart = "always";
        RestartSec = 5;
      };
    };

    systemd.services.indiserver-public = {
      description = "INDI server for INDI clients (PiFinder device)";
      after = [ "pifinder-recovery-hold.service" ];
      wantedBy = [ "multi-user.target" ];
      # Recovery mode has no INDI device.
      unitConfig.ConditionPathExists = "!/run/pifinder-recovery-mode";
      path = [ deviceRelay ];
      serviceConfig = serverProtection // {
        User = "pifinder";
        # Separate runtime directory so indiserver restarts cannot remove this
        # server's local socket and startup order does not race.
        RuntimeDirectory = "indi-public";
        ExecStart = "${indi}/bin/indiserver -p 7624 -u /run/indi-public/socket indi_pifinder";
        Restart = "always";
        RestartSec = 5;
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
      INDI_PORT = "7625";
      PIFINDER_INDI_SOCKET = deviceSocket;
    };
  };
}
