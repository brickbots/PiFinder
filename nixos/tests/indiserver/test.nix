# VM test of nixos/indi.nix:
# - indiserver (the mount server, port 7625) runs only while
#   /var/lib/pifinder/mount/enabled exists (mount control on). The pifinder
#   user starts and stops it with sudo, as PiFinder does (mount_client/service.py).
# - indiserver starts with no driver, and a "start" line in the FIFO, written
#   by the pifinder user as PiFinder does, loads the telescope simulator.
# - indiserver-public (port 7624) shows only the PiFinder device. A fake
#   device on the PiFinder socket stands in for PiFinder. The relay connects
#   again after the device restarts.
# - The firewall: a client reaches port 7624, not port 7625. With the
#   Advanced > Mount Network file, which PiFinder creates as pifinder, the
#   client reaches port 7625 too, until the file goes.
# - USB contention: ModemManager is off, and the udev rule keeps gpsd hotplug
#   off the tty whose name or link is in /var/lib/pifinder/mount/usb (the
#   mount port), or off every USB serial tty except a GPS with a GPS name
#   with the port "auto". A second bridge with a GPS name is the USB GPS.
#   The test sends real udev events: udevadm test does not run the helper
#   program of the rule. QEMU emulates only an FTDI bridge, which
#   gpsd does not claim, so a test rule claims it the way 25-gpsd.rules
#   claims a CP210x. When gpsd already holds the port, the pifinder user
#   tells gpsd to close it (gpsdctl remove with sudo).
# - The search for the mount port (mount_client/port_search.py) runs as the
#   pifinder user. A third bridge has no GPS name and sends GPS data. The
#   search gives it to gpsd and returns the mount.
#
#   nix build -L .#checks.x86_64-linux.indiserver
{ pkgs, ... }:
let
  # The fake PiFinder device: it defines DRIVER_INFO for each getProperties, as
  # PiFinder does. indiserver keeps no properties for a client that comes later.
  deviceXml = pkgs.writeText "pifinder-device.xml" ''
    <defTextVector device="PiFinder" name="DRIVER_INFO" label="Driver Info" group="General Info" state="Idle" perm="ro" timeout="60">
      <defText name="DRIVER_NAME" label="Name">PiFinder</defText>
      <defText name="DRIVER_INTERFACE" label="Interface">1</defText>
    </defTextVector>
  '';
  # port_search.py needs only the Python standard library.
  searchPorts = pkgs.writeShellScript "search-ports" ''
    cd ${../../../python}
    exec ${pkgs.python3}/bin/python3 -B -c '
    import logging
    from PiFinder.mount_client.port_search import PortSearch
    logging.basicConfig(level=logging.INFO)
    print(*PortSearch().find())
    '
  '';
  answerDevice = pkgs.writeShellScript "answer-pifinder-device" ''
    while read -r line; do
      case "$line" in
        *getProperties*) ${pkgs.coreutils}/bin/cat ${deviceXml} ;;
      esac
    done
  '';
  fakeDevice = pkgs.writeShellScript "fake-pifinder-device" ''
    exec ${pkgs.socat}/bin/socat UNIX-LISTEN:/run/pifinder/indi.sock,fork,unlink-early \
      EXEC:${answerDevice}
  '';
  # A driver that writes the site and a slew to the journal.
  siteDriver = pkgs.writeShellScript "indi_site_driver" ''
    echo "Site location updated to Lat 51:25:00 - Long 4:52:00" >&2
    echo "slew to 12.5" >&2
    exec ${pkgs.coreutils}/bin/sleep 600
  '';
in
{
  name = "indiserver";

  nodes.client = { pkgs, ... }: {
    environment.systemPackages = [ pkgs.netcat ];
  };

  nodes.machine = { pkgs, ... }: {
    imports = [ ../../indi.nix ];
    # services.nix makes this directory on the device.
    systemd.tmpfiles.rules = [ "d /run/pifinder 0755 pifinder users -" ];

    users.users.pifinder = {
      isNormalUser = true;
      extraGroups = [ "dialout" ];
    };

    virtualisation.qemu.options = [
      "-device qemu-xhci,id=xhci"
      "-chardev null,id=usbserial"
      "-chardev null,id=usbgps"
      "-chardev socket,id=usbplain,path=plain-gps.sock,server=on,wait=off"
      "-device usb-serial,bus=xhci.0,chardev=usbserial,always-plugged=on"
      "-device usb-serial,bus=xhci.0,chardev=usbgps,always-plugged=on,serial=GNSS1"
      "-device usb-serial,bus=xhci.0,chardev=usbplain,always-plugged=on,serial=PLAIN1"
    ];

    # gpsd as on the device: its own units, socket activation, hotplug.
    systemd.packages = [ pkgs.gpsd ];
    systemd.sockets.gpsd.wantedBy = [ "sockets.target" ];
    # The unit of gpsd 3.28 in NixOS 26.11 starts /usr/sbin/gpsd. On the
    # device, services.nix sets its own start script.
    systemd.services.gpsd.serviceConfig.ExecStart =
      [ "" "${pkgs.gpsd}/sbin/gpsd $GPSD_OPTIONS $OPTIONS $DEVICES" ];
    users.users.gpsd = {
      isSystemUser = true;
      group = "gpsd";
    };
    users.groups.gpsd = { };
    environment.systemPackages = [ pkgs.gpsd ];
    services.udev.packages = [
      (pkgs.writeTextDir "lib/udev/rules.d/25-test-gpsd-ftdi.rules" ''
        SUBSYSTEM=="tty", ATTRS{idVendor}=="0403", SYMLINK+="gps%n", TAG+="systemd", ENV{SYSTEMD_WANTS}+="gpsdctl@%k.service"
      '')
    ];
  };

  testScript = ''
    import socket
    import threading
    import time

    start_all()
    machine.wait_for_unit("multi-user.target")
    machine.wait_for_unit("indiserver-public.service")
    machine.wait_for_open_port(7624)
    # The two servers have the same protection options.
    for unit in ("indiserver", "indiserver-public"):
        machine.succeed(f"systemctl show -p NoNewPrivileges {unit} | grep -q yes")
        machine.succeed(f"systemctl show -p ProtectSystem {unit} | grep -q full")
    # Mount control off: the condition keeps the mount server off.
    machine.succeed("systemctl show -p ConditionResult indiserver | grep -q no")
    machine.fail("systemctl is-active indiserver")
    print(machine.succeed("stat -c '%U' /var/lib/pifinder/mount"))

    # Mount control on: PiFinder (as pifinder) creates the file and starts
    # the service with sudo.
    machine.succeed("su pifinder -c 'touch /var/lib/pifinder/mount/enabled'")
    machine.succeed("su pifinder -c 'sudo -n systemctl start indiserver.service'")
    machine.wait_for_unit("indiserver.service")
    machine.wait_for_open_port(7625)
    machine.succeed("test -p /run/indi/fifo")
    print(machine.succeed("stat -c '%U %a' /run/indi /run/indi/fifo"))

    # No driver yet.
    machine.fail("indi_getprop -t 2 -p 7625 'Telescope Simulator.CONNECTION.*'")

    machine.succeed(
        "su pifinder -c "
        "'echo start indi_simulator_telescope -n \\\"Telescope Simulator\\\" "
        "> /run/indi/fifo'"
    )
    machine.wait_until_succeeds(
        "indi_getprop -t 2 -p 7625 'Telescope Simulator.CONNECTION.*'", timeout=30
    )
    print(machine.succeed("indi_getprop -t 2 -p 7625 'Telescope Simulator.DRIVER_INFO.*'"))

    # The site of the user does not go to the journal.
    machine.succeed("su pifinder -c 'echo start ${siteDriver} > /run/indi/fifo'")
    machine.wait_until_succeeds("journalctl -u indiserver | grep 'slew to 12.5'")
    machine.succeed("su pifinder -c 'echo stop ${siteDriver} > /run/indi/fifo'")
    # The seconds are part of the pattern, so a time stamp does not match.
    machine.fail("journalctl -u indiserver | grep 51:25:00")

    # The public server shows the PiFinder device and not the mount.
    def start_device():
        machine.succeed("systemd-run --collect --uid=pifinder --unit=fake-device ${fakeDevice}")

    start_device()
    machine.wait_until_succeeds(
        "indi_getprop -t 2 -p 7624 'PiFinder.DRIVER_INFO.DRIVER_INTERFACE' | grep =1",
        timeout=30,
    )
    # A client that comes later sees it too.
    machine.succeed("indi_getprop -t 2 -p 7624 'PiFinder.DRIVER_INFO.*' | grep =1")
    machine.fail("indi_getprop -t 2 -p 7624 'Telescope Simulator.CONNECTION.*'")

    # A PiFinder restart: the relay connects to the new device.
    machine.succeed("systemctl stop fake-device")
    start_device()
    machine.wait_until_succeeds(
        "indi_getprop -t 2 -p 7624 'PiFinder.DRIVER_INFO.DRIVER_INTERFACE' | grep =1",
        timeout=30,
    )
    machine.succeed("systemctl is-active indiserver-public.service")

    # The firewall opens the public server only.
    client.succeed("nc -z -w 5 machine 7624")
    client.fail("nc -z -w 5 machine 7625")

    # Advanced > Mount Network.
    print(machine.succeed("stat -c '%U' /var/lib/pifinder/indi"))
    machine.succeed("su pifinder -c 'touch /var/lib/pifinder/indi/mount-network'")
    client.wait_until_succeeds("nc -z -w 5 machine 7625", timeout=30)
    client.succeed("nc -z -w 5 machine 7624")
    machine.succeed("su pifinder -c 'rm /var/lib/pifinder/indi/mount-network'")
    client.wait_until_fails("nc -z -w 5 machine 7625", timeout=30)
    # A firewall restart keeps the choice.
    machine.succeed("su pifinder -c 'touch /var/lib/pifinder/indi/mount-network'")
    client.wait_until_succeeds("nc -z -w 5 machine 7625", timeout=30)
    machine.succeed("systemctl restart firewall.service")
    client.succeed("nc -z -w 5 machine 7625")
    machine.succeed("rm /var/lib/pifinder/indi/mount-network")
    client.wait_until_fails("nc -z -w 5 machine 7625", timeout=30)

    # The PiFinder service gets the driver XML directory.
    print(machine.succeed("systemctl show -p Environment pifinder"))

    # Mount control off again: the service stops, and the file goes. The
    # public server keeps running.
    machine.succeed("su pifinder -c 'rm /var/lib/pifinder/mount/enabled'")
    machine.succeed("su pifinder -c 'sudo -n systemctl stop indiserver.service'")
    machine.fail("systemctl is-active indiserver")
    machine.succeed("systemctl is-active indiserver-public.service")
    # The pifinder user can start and stop only indiserver.
    machine.fail("su pifinder -c 'sudo -n systemctl stop sshd.service'")

    # USB contention.
    machine.fail("systemctl cat ModemManager.service")
    machine.wait_until_succeeds("test $(ls -d /dev/ttyUSB* | wc -l) = 3")
    machine.succeed("udevadm settle")
    gps = machine.succeed("readlink -f /dev/serial/by-id/*GNSS*").strip()
    plain_gps = machine.succeed("readlink -f /dev/serial/by-id/*PLAIN*").strip()
    ttys = {f"/dev/ttyUSB{n}" for n in range(3)}
    [mount] = ttys - {gps, plain_gps}
    print("mount:", mount, "gps:", gps, "plain gps:", plain_gps)

    # A real event: udevadm test does not run IMPORT{program}.
    def wants(device=mount):
        name = device.removeprefix("/dev/")
        machine.succeed(f"udevadm trigger --action=add --settle /sys/class/tty/{name}")
        out = machine.succeed(
            f"udevadm info -q property /sys/class/tty/{name} "
            "| grep -E '^(SYSTEMD_WANTS|PIFINDER_MOUNT_PORT)=' || true"
        )
        print("udev:", out.strip())
        return out

    def mount_port(port):
        machine.succeed(f"su pifinder -c 'echo {port} > /var/lib/pifinder/mount/usb'")

    # No USB mount: gpsd takes the bridge, for example for a USB GPS.
    assert "gpsdctl@" in wants()
    # The mount is on this port: gpsd stays off it.
    mount_port(mount)
    assert "gpsdctl@" not in wants()
    # The mount is on another port: gpsd takes this one.
    mount_port(gps)
    assert "gpsdctl@" in wants()
    # A link of the port works too.
    links = machine.succeed(f"udevadm info -q symlink -n {mount}").split()
    by_id = [f"/dev/{l}" for l in links if l.startswith("serial/by-id/")]
    print("by-id:", by_id)
    assert by_id
    by_path = [f"/dev/{l}" for l in links if l.startswith("serial/by-path/")]
    print("by-path:", by_path)
    assert by_path
    # After a good connect, the file has one of these links: gpsd stays off
    # the mount and takes the other device.
    for link in (by_id[0], *by_path):
        mount_port(link)
        assert "gpsdctl@" not in wants()
        assert "gpsdctl@" in wants(gps)
    # Auto: every USB serial tty except a GPS with a GPS name is the mount
    # port.
    mount_port("auto")
    assert "gpsdctl@" not in wants()
    assert "gpsdctl@" in wants(gps)
    machine.succeed("rm /var/lib/pifinder/mount/usb")
    assert "gpsdctl@" in wants()

    # gpsd holds the port from before, for example from a boot with mount
    # control off. gpsd opens a device only while a client watches. The
    # pifinder user tells gpsd to close the port, as PiFinder does when
    # mount control starts (mount_client/service.py).
    machine.succeed("systemd-run --unit=gps-watch $(command -v gpspipe) -w")
    machine.succeed(f"gpsdctl add {mount}")


    def holders(device):
        return f"find /proc/[0-9]*/fd -lname {device} 2>/dev/null | grep ."

    machine.wait_until_succeeds(holders(mount), timeout=60)
    machine.succeed(
        f"su pifinder -c 'sudo -n /run/current-system/sw/sbin/gpsdctl remove {mount}'"
    )
    machine.wait_until_fails(holders(mount), timeout=30)
    # The pifinder user can give only a tty to gpsd.
    machine.fail(
        "su pifinder -c 'sudo -n /run/current-system/sw/sbin/gpsdctl add /dev/vda'"
    )

    # The search for the mount port. gpsd holds the mount. The other GPS
    # has no GPS name, and gpsd does not have it.
    def send_gps_data():
        link = socket.socket(socket.AF_UNIX)
        link.connect(str(machine.state_dir / "plain-gps.sock"))
        while True:
            link.sendall(b"$GPGLL,4916.45,N,12311.12,W,225444,A,*1D\r\n")
            time.sleep(1)

    threading.Thread(target=send_gps_data, daemon=True).start()
    machine.succeed(f"gpsdctl add {mount}")
    machine.wait_until_succeeds(holders(mount), timeout=60)
    machine.execute(f"gpsdctl remove {plain_gps}")
    machine.wait_until_fails(holders(plain_gps), timeout=30)
    status, out = machine.execute("su pifinder -c ${searchPorts} 2>&1")
    print(out)
    assert status == 0
    ports = out.strip().splitlines()[-1].split()
    assert [machine.succeed(f"readlink -f {p}").strip() for p in ports] == [mount]
    machine.wait_until_succeeds(holders(plain_gps), timeout=60)
    machine.fail(holders(mount))
  '';
}
