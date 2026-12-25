# VM test of the WiFi scan for the Network page, with virtual radios
# (mac80211_hwsim). wlan0 is the PiFinder; hostapd on wlan1 is a home network.
# - In forced AP mode, the policy daemon scans before the AP comes up and
#   saves the networks to /run/pifinder-net-policy/wifi-scan.json.
# - Without forced AP, the scans of the grace period are saved.
# - While the AP is up, the file keeps the last scan.
# - sys_utils.Network, as the pifinder user, reads the file.
# - A network that is saved again replaces its old profile.
#
#   nix build -L .#checks.x86_64-linux.wifi-scan
{ pkgs, lib, ... }:
let
  inherit (import ../common/pifinder-python.nix { inherit pkgs lib; })
    python source typelibs with-network;
  home-ap = pkgs.writeText "hostapd.conf" ''
    interface=wlan1
    driver=nl80211
    ssid=HomeNet
    hw_mode=g
    channel=1
    wpa=2
    wpa_key_mgmt=WPA-PSK
    rsn_pairwise=CCMP
    wpa_passphrase=home-pass-word
  '';
in
{
  name = "wifi-scan";

  nodes.machine = { ... }: {
    imports = [ ../../networking.nix ];
    boot.kernelModules = [ "mac80211_hwsim" ];
    boot.extraModprobeConfig = "options mac80211_hwsim radios=2";
    networking.networkmanager.unmanaged = [ "interface-name:wlan1" "interface-name:eth*" ];
    virtualisation.vlans = [ ];
    # The NetworkManager module turns this on (wpa_supplicant over D-Bus);
    # qemu-vm.nix turns it off with mkVMOverride (priority 10).
    networking.wireless.enable = lib.mkOverride 9 true;
    environment.systemPackages = with pkgs; [ iw hostapd with-network ];
    users.users.pifinder = {
      isNormalUser = true;
      group = "users";
    };
    systemd.tmpfiles.rules = [
      "d /home/pifinder/PiFinder_data 0755 pifinder users -"
    ];
    # As pifinder-net-policy in nixos/services.nix, but started by the test.
    systemd.services.net-policy = {
      path = [ pkgs.iw ];
      environment = {
        PIFINDER_DATA = "/home/pifinder/PiFinder_data";
        PYTHONPATH = "${source}/python";
        GI_TYPELIB_PATH = typelibs;
      };
      serviceConfig = {
        RuntimeDirectory = "pifinder-net-policy";
        RuntimeDirectoryMode = "0755";
        RuntimeDirectoryPreserve = "yes";
        ExecStart = "${python}/bin/python -m PiFinder.net_policy";
      };
    };
  };

  testScript = ''
    import json

    SCAN = "/run/pifinder-net-policy/wifi-scan.json"
    MODE = "/home/pifinder/PiFinder_data/wifi_mode"

    def scan():
        return json.loads(machine.succeed(f"cat {SCAN}"))

    def ap_active():
        status, _ = machine.execute("nmcli -t -f NAME connection show --active | grep -qx PiFinder-AP")
        return status == 0

    machine.wait_for_unit("multi-user.target", timeout=1800)
    machine.wait_until_succeeds("nmcli -t -f DEVICE device | grep -qx wlan0", timeout=300)
    machine.succeed("ip link set wlan1 up")
    machine.succeed("hostapd -B ${home-ap}")
    # NetworkManager can start a scan before hostapd is up. wpa_supplicant then
    # joins the scan request of the daemon to that scan, which has no HomeNet.
    machine.wait_until_succeeds("nmcli -t -f SSID device wifi list --rescan yes | grep -qx HomeNet", timeout=120)

    with subtest("forced AP: a scan before the AP"):
        machine.succeed(f"echo AP > {MODE}")
        machine.succeed("systemctl start net-policy")
        machine.wait_until_succeeds(f"grep -q HomeNet {SCAN}", timeout=120)
        machine.wait_until_succeeds("nmcli -t -f NAME connection show --active | grep -qx PiFinder-AP", timeout=120)
        home = [n for n in scan()["networks"] if n["ssid"] == "HomeNet"]
        assert home and home[0]["password"], scan()
        machine.succeed("journalctl -u net-policy | grep -q 'scanning for WiFi networks before the AP comes up'")

    with subtest("the app reads the scan"):
        out = machine.succeed("su pifinder -c 'with-network \"print(net.get_last_scan()[\\\"networks\\\"][0][\\\"ssid\\\"])\"'")
        assert out.strip() == "HomeNet", out

    with subtest("a network saved again replaces its old profile"):
        machine.succeed("with-network \"net.add_wifi_network('HomeNet', 'WPA-PSK', 'wrong-pass-1')\"")
        machine.succeed("with-network \"net.add_wifi_network('HomeNet', 'WPA-PSK', 'home-pass-word')\"")
        names = machine.succeed("nmcli -t -f NAME connection show").split()
        assert names.count("HomeNet") == 1, names
        psk = machine.succeed("nmcli -s -g 802-11-wireless-security.psk connection show HomeNet")
        assert psk.strip() == "home-pass-word", psk
        # Without the profile, the last subtest has no client network to join.
        machine.succeed("nmcli connection delete HomeNet")

    with subtest("the AP keeps the last scan"):
        before = machine.succeed(f"stat -c %Y {SCAN}")
        machine.sleep(40)
        assert ap_active()
        assert machine.succeed(f"stat -c %Y {SCAN}") == before
        assert any(n["ssid"] == "HomeNet" for n in scan()["networks"])

    with subtest("no forced AP: the scans of the grace period"):
        machine.succeed("systemctl stop net-policy", f"rm -f {MODE} {SCAN}")
        machine.succeed("nmcli connection down PiFinder-AP")
        machine.succeed("systemctl start net-policy")
        machine.wait_until_succeeds(f"grep -q HomeNet {SCAN}", timeout=120)
        machine.wait_until_succeeds("nmcli -t -f NAME connection show --active | grep -qx PiFinder-AP", timeout=180)
  '';
}
