# VM test of the WiFi scan for the Network page, with virtual radios
# (mac80211_hwsim). wlan0 is the PiFinder; hostapd on wlan1 is a home network.
# - In forced AP mode, the policy daemon scans before the AP comes up and
#   saves the networks to /run/pifinder/wifi-scan.json.
# - Without forced AP, the scans of the grace period are saved.
# - While the AP is up, the file keeps the last scan.
# - sys_utils.Network, as the pifinder user, reads the file.
#
#   nix build -L .#checks.x86_64-linux.wifi-scan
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
  typelibs = lib.makeSearchPath "lib/girepository-1.0" [
    pkgs.networkmanager
    pkgs.glib.out
    pkgs.gobject-introspection
  ];
  # Runs Python code with "net", the Network of the device.
  with-network = pkgs.writeShellScriptBin "with-network" ''
    export PYTHONPATH=${source}/python
    export GI_TYPELIB_PATH=${typelibs}
    exec ${python}/bin/python -c "from PiFinder import sys_utils; net = sys_utils.Network(); $1"
  '';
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
      "d /run/pifinder 0755 pifinder users -"
    ];
    # As pifinder-net-policy in nixos/services.nix, but started by the test.
    systemd.services.net-policy = {
      path = [ pkgs.iw ];
      environment = {
        PIFINDER_DATA = "/home/pifinder/PiFinder_data";
        PYTHONPATH = "${source}/python";
        GI_TYPELIB_PATH = typelibs;
      };
      serviceConfig.ExecStart = "${python}/bin/python -m PiFinder.net_policy";
    };
  };

  testScript = ''
    import json

    SCAN = "/run/pifinder/wifi-scan.json"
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

    with subtest("forced AP: a scan before the AP"):
        machine.succeed(f"echo AP > {MODE}")
        machine.succeed("systemctl start net-policy")
        machine.wait_until_succeeds(f"grep -q HomeNet {SCAN}", timeout=120)
        machine.wait_until_succeeds("nmcli -t -f NAME connection show --active | grep -qx PiFinder-AP", timeout=120)
        home = [n for n in scan()["networks"] if n["ssid"] == "HomeNet"]
        assert home and home[0]["secure"], scan()
        machine.succeed("journalctl -u net-policy | grep -q 'scanning for WiFi networks before the AP comes up'")

    with subtest("the app reads the scan"):
        out = machine.succeed("su pifinder -c 'with-network \"print(net.get_last_scan()[\\\"networks\\\"][0][\\\"ssid\\\"])\"'")
        assert out.strip() == "HomeNet", out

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
