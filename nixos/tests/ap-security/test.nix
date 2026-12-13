# VM test of the access point security, with virtual radios
# (mac80211_hwsim). wlan0 is the PiFinder; wlan1 is the phone.
# - A device without the file ap-provision (an update or a migration) keeps
#   its open AP.
# - With the file (a new SD image), the boot makes a random name and a random
#   WPA2 passphrase, once. The phone connects with the passphrase, and does
#   not connect with a wrong one or without one.
# - sys_utils.Network, as the pifinder user, reads the passphrase, and changes
#   the name and the passphrase in the real NetworkManager. The special
#   characters survive, also after a reboot, when NixOS writes the AP profile
#   again.
# - The passphrase file is not readable for other users.
# - pifinder-set-wifi-country sets the country and refuses other text.
#
#   nix build -L .#checks.x86_64-linux.ap-security
{ pkgs, lib, ... }:
let
  python = pkgs.python313.withPackages (ps: with ps; [
    dbus-python
    pygobject3
    python-pam
    pytz
  ]);
  pythonSource = lib.fileset.toSource {
    root = ../../../python;
    fileset = lib.fileset.fileFilter (file: file.hasExt "py") ../../../python/PiFinder;
  };
  # utils.py checks that the repository root has an astro_data folder.
  source = pkgs.runCommand "pifinder-test-source" { } ''
    mkdir -p $out/astro_data
    cp -r ${pythonSource} $out/python
  '';
  # Runs Python code with "net", the Network of the device.
  with-network = pkgs.writeShellScriptBin "with-network" ''
    export PYTHONPATH=${source}/python
    export GI_TYPELIB_PATH=${lib.makeSearchPath "lib/girepository-1.0" [
      pkgs.networkmanager
      pkgs.glib.out
      pkgs.gobject-introspection
    ]}
    exec ${python}/bin/python -c "from PiFinder import sys_utils; net = sys_utils.Network(); $1"
  '';
  set-wifi-country = import ../../pkgs/set-wifi-country.nix { inherit pkgs; };
in
{
  name = "ap-security";

  nodes.machine = { ... }: {
    imports = [ ../../networking.nix ];
    boot.kernelModules = [ "mac80211_hwsim" ];
    boot.extraModprobeConfig = "options mac80211_hwsim radios=2";
    networking.networkmanager.unmanaged = [ "interface-name:wlan1" "interface-name:eth*" ];
    virtualisation.vlans = [ ];
    # The NetworkManager module turns this on (wpa_supplicant over D-Bus);
    # qemu-vm.nix turns it off with mkVMOverride (priority 10).
    networking.wireless.enable = lib.mkOverride 9 true;
    environment.systemPackages = with pkgs; [ iw wpa_supplicant with-network set-wifi-country ];
    users.users.pifinder = {
      isNormalUser = true;
      group = "users";
    };
    systemd.tmpfiles.rules = [ "d /home/pifinder/PiFinder_data 0755 pifinder users -" ];
    # The rule of nixos/services.nix that lets the app use NetworkManager.
    security.polkit.extraConfig = ''
      polkit.addRule(function(action, subject) {
        if (subject.user == "pifinder" &&
            action.id.indexOf("org.freedesktop.NetworkManager") == 0) {
          return polkit.Result.YES;
        }
      });
    '';
  };

  testScript = ''
    import re
    import shlex

    PASSPHRASE = "/var/lib/pifinder/ap/passphrase"
    NAME = "/home/pifinder/PiFinder_data/ap_name"

    def ready():
        machine.wait_for_unit("multi-user.target", timeout=1800)
        machine.wait_until_succeeds("nmcli -t -f DEVICE device | grep -qx wlan0", timeout=300)
        machine.succeed("ip link set wlan1 up")

    def reboot():
        machine.succeed("sync")
        machine.shutdown()
        machine.start()
        ready()

    def ap_property(name):
        return machine.succeed(f"nmcli -s --escape no -g {name} connection show PiFinder-AP").rstrip("\n")

    def as_app(code):
        return machine.succeed(f"su pifinder -c {shlex.quote('with-network ' + shlex.quote(code))}").rstrip("\n")

    def ap_up():
        machine.wait_until_succeeds("nmcli connection up PiFinder-AP", timeout=300)

    # The phone tries to connect to the AP on wlan1.
    def phone_connects(name, passphrase, seconds=90):
        key = "key_mgmt=NONE"
        if passphrase is not None:
            key = f'key_mgmt=WPA-PSK\n  psk="{passphrase}"'
        conf = f'network={{\n  ssid="{name}"\n  {key}\n}}\n'
        machine.succeed(f"printf %s {shlex.quote(conf)} > /tmp/phone.conf")
        machine.succeed(
            "wpa_supplicant -i wlan1 -D nl80211 -c /tmp/phone.conf"
            " > /tmp/phone.log 2>&1 & echo $! > /run/phone.pid"
        )
        status, _ = machine.execute(
            f"timeout {seconds} sh -c 'until grep -q CTRL-EVENT-CONNECTED /tmp/phone.log;"
            " do sleep 1; done'"
        )
        machine.succeed("kill $(cat /run/phone.pid)")
        machine.wait_until_fails("kill -0 $(cat /run/phone.pid)", timeout=30)
        return status == 0

    ready()

    with subtest("no ap-provision file: the AP stays open"):
        assert ap_property("802-11-wireless.ssid") == "PiFinderAP"
        assert ap_property("802-11-wireless-security.key-mgmt") == ""
        machine.fail(f"test -e {PASSPHRASE}")
        assert as_app("print(net.get_ap_passphrase())") == "None"
        ap_up()
        assert phone_connects("PiFinderAP", None)

    with subtest("a new SD image: a random name and passphrase"):
        machine.succeed("touch /var/lib/pifinder/ap-provision")
        reboot()
        name = machine.succeed(f"cat {NAME}").strip()
        passphrase = machine.succeed(f"cat {PASSPHRASE}").strip()
        assert re.fullmatch(r"PiFinder-[A-HJKMNP-Z2-9]{5}", name), name
        assert re.fullmatch(r"([a-hjkmnp-z2-9]{4}-){3}[a-hjkmnp-z2-9]{4}", passphrase), passphrase
        machine.fail("test -e /var/lib/pifinder/ap-provision")
        assert ap_property("802-11-wireless.ssid") == name
        assert ap_property("802-11-wireless-security.psk") == passphrase
        assert ap_property("connection.autoconnect") == "no"
        assert ap_property("ipv4.addresses") == "10.10.10.1/24"

    with subtest("only the pifinder user reads the passphrase"):
        assert machine.succeed(f"stat -c '%a %U' {PASSPHRASE}").strip() == "600 pifinder"
        machine.fail(f"su nobody -s /bin/sh -c 'cat {PASSPHRASE}'")

    with subtest("the phone needs the passphrase"):
        ap_up()
        machine.wait_until_succeeds(f"iw dev wlan1 scan | grep -q 'SSID: {name}'", timeout=120)
        assert "RSN:" in machine.succeed("iw dev wlan1 scan")
        assert phone_connects(name, passphrase)
        assert not phone_connects(name, "wrong-passphrase", 40)
        assert not phone_connects(name, None, 40)

    with subtest("the app reads and changes the name and the passphrase"):
        assert as_app("print(net.get_ap_passphrase())") == passphrase
        assert as_app("print(net.set_access_point('Dob \\\\ 12;3'))") == "True"
        assert ap_property("802-11-wireless.ssid") == "Dob \\ 12;3"
        # A new name keeps the passphrase.
        assert as_app("print(net.get_ap_passphrase())") == passphrase
        assert as_app("print(net.set_access_point('Dob', ' #a;b\\\\c:d= '))") == "True"
        assert as_app("print(repr(net.get_ap_passphrase()))") == repr(" #a;b\\c:d= ")
        assert phone_connects("Dob", " #a;b\\c:d= ")
        assert as_app("print(net.set_access_point('Dob', 'short'))") == "False"
        assert machine.succeed(f"stat -c '%a %U' {PASSPHRASE}").strip() == "600 pifinder"

    with subtest("both survive a reboot"):
        reboot()
        assert ap_property("802-11-wireless.ssid") == "Dob"
        assert as_app("print(repr(net.get_ap_passphrase()))") == repr(" #a;b\\c:d= ")
        ap_up()
        assert phone_connects("Dob", " #a;b\\c:d= ")

    with subtest("the WiFi country"):
        machine.succeed("pifinder-set-wifi-country BE")
        machine.succeed("iw reg get | grep -q 'country BE'")
        assert as_app("print(net.get_wifi_country())") == "BE"
        machine.fail("pifinder-set-wifi-country 'B;'")
        machine.fail("pifinder-set-wifi-country")
        assert as_app("print(net.get_wifi_country())") == "BE"
  '';
}
