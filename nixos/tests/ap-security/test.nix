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
# - The hostname file moves out of PiFinder_data once. A link there to a root
#   file gives nothing.
# - pifinder-set-wifi-country sets the country and refuses other text.
#
#   nix build -L .#checks.x86_64-linux.ap-security
{ pkgs, lib, ... }:
let
  inherit (import ../common/pifinder-python.nix { inherit pkgs lib; }) with-network;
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
    NAME = "/var/lib/pifinder/ap/name"
    HOSTNAME = "/var/lib/pifinder/host/name"
    OLD_HOSTNAME = "/home/pifinder/PiFinder_data/hostname"
    OLD_AP_NAME = "/home/pifinder/PiFinder_data/ap_name"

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

    with subtest("the hostname moves out of PiFinder_data once"):
        machine.succeed(f"echo dob-old > {OLD_HOSTNAME}")
        machine.succeed(f"chown pifinder:users {OLD_HOSTNAME}")
        reboot()
        assert machine.succeed(f"cat {HOSTNAME}").strip() == "dob-old"
        assert machine.succeed(f"stat -c %U {HOSTNAME}").strip() == "pifinder"
        machine.fail(f"test -e {OLD_HOSTNAME}")
        assert machine.succeed("hostname").strip() == "dob-old"

    with subtest("the AP name of a migration moves out of PiFinder_data once"):
        machine.succeed(f"rm {NAME}")
        machine.succeed(f"echo PiFinderE2E > {OLD_AP_NAME}")
        machine.succeed(f"chown pifinder:users {OLD_AP_NAME}")
        reboot()
        assert machine.succeed(f"cat {NAME}").strip() == "PiFinderE2E"
        assert machine.succeed(f"stat -c %U {NAME}").strip() == "pifinder"
        machine.fail(f"test -e {OLD_AP_NAME}")
        assert ap_property("802-11-wireless.ssid") == "PiFinderE2E"

    with subtest("an old name does not replace a name in /var/lib/pifinder"):
        machine.succeed(f"echo Other > {OLD_AP_NAME}")
        machine.succeed(f"chown pifinder:users {OLD_AP_NAME}")
        reboot()
        assert machine.succeed(f"cat {NAME}").strip() == "PiFinderE2E"
        machine.fail(f"test -e {OLD_AP_NAME}")

    with subtest("a link in PiFinder_data gives nothing"):
        machine.succeed(f"rm {HOSTNAME} {NAME}")
        machine.succeed(f"ln -s /etc/shadow {OLD_HOSTNAME}")
        machine.succeed(f"ln -s /etc/shadow {OLD_AP_NAME}")
        reboot()
        machine.fail(f"test -e {HOSTNAME}")
        machine.fail(f"test -e {NAME}")
        machine.fail(f"test -L {OLD_HOSTNAME}")
        machine.fail(f"test -L {OLD_AP_NAME}")
        assert machine.succeed("hostname").strip() == "pifinder"
        assert ap_property("802-11-wireless.ssid") == "PiFinderAP"

    with subtest("the WiFi country"):
        machine.succeed("pifinder-set-wifi-country BE")
        machine.succeed("iw reg get | grep -q 'country BE'")
        assert as_app("print(net.get_wifi_country())") == "BE"
        machine.fail("pifinder-set-wifi-country 'B;'")
        machine.fail("pifinder-set-wifi-country")
        assert as_app("print(net.get_wifi_country())") == "BE"
  '';
}
