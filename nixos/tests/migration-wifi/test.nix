# VM test of the WiFi of the migration system, with virtual radios
# (mac80211_hwsim). wlan0 is the PiFinder; hostapd on wlan1 is the home
# network.
# - No known network: the fallback brings up the PiFinder AP, and wlan1 sees
#   it.
# - A hidden WPA2 home network with '#' and ';' in its password, converted
#   the way the 2.6.4 migration does it (the password cut at the '#'), does
#   not connect. pifinder-wifi-repair reads the Pi OS
#   wpa_supplicant.conf from an ext4 image (/ext2_saved/image) and marks the
#   network hidden and sets the password again; then it connects. It also sets the country, the
#   priority, protected management frames off, SAE for a WPA3-only network
#   and finds a network with a hex SSID.
# - The home network goes away: the AP comes up. It comes back: the fallback
#   drops the idle AP and the client connects again.
#
#   nix build -L .#checks.x86_64-linux.migration-wifi
{ pkgs, lib, ... }:
let
  repair = import ../../pkgs/wifi-repair.nix { inherit pkgs; };

  # A keyfile as python/PiFinder/nixos_migration_wifi.py on Pi OS writes it.
  keyfile = { id, uuid, ssidBytes, psk }: ''
    [connection]
    id=${id}
    uuid=${uuid}
    type=wifi
    autoconnect=true

    [wifi]
    mode=infrastructure
    ssid=${ssidBytes}

    [wifi-security]
    key-mgmt=wpa-psk
    psk=${psk}

    [ipv4]
    method=auto

    [ipv6]
    method=auto
  '';
in
{
  name = "migration-wifi";

  nodes.machine = { ... }: {
    imports = [ ../../networking.nix ../../wifi-fallback-minimal.nix ];
    boot.kernelModules = [ "mac80211_hwsim" ];
    boot.extraModprobeConfig = "options mac80211_hwsim radios=2";
    # wlan1 is the home network (hostapd). The test VLAN stays out of
    # NetworkManager, so no cable counts as connected.
    networking.networkmanager.unmanaged = [ "interface-name:wlan1" "interface-name:eth*" ];
    virtualisation.vlans = [ ];
    # The NetworkManager module turns this on (wpa_supplicant over D-Bus);
    # qemu-vm.nix turns it off with mkVMOverride (priority 10).
    networking.wireless.enable = lib.mkOverride 9 true;
    environment.systemPackages = with pkgs; [ hostapd iw e2fsprogs repair ];
    # The test runs the fallback itself.
    systemd.timers.pifinder-wifi-fallback.enable = false;
    systemd.services.pifinder-wifi-fallback.environment.PIFINDER_AP_RETRY_SECONDS = lib.mkForce "5";
    users.users.pifinder = {
      isNormalUser = true;
      group = "users";
    };
  };

  testScript = ''
    def active():
        return machine.succeed("nmcli -t -f NAME connection show --active")

    def wait_active(name, timeout=120):
        machine.wait_until_succeeds(
            f"nmcli -t -f NAME connection show --active | grep -qx '{name}'", timeout=timeout
        )

    # The home network: hostapd and a DHCP server on wlan1.
    def home_up():
        machine.succeed("hostapd -B -P /run/hostapd.pid /etc/home-ap.conf")
        machine.succeed("ip addr replace 192.168.77.1/24 dev wlan1")
        machine.succeed(
            "dnsmasq --port=0 --interface=wlan1 --bind-interfaces"
            " --dhcp-range=192.168.77.10,192.168.77.50,12h"
            " --pid-file=/run/home-dhcp.pid --dhcp-leasefile=/run/home-dhcp.leases"
        )

    def home_down():
        machine.succeed("kill $(cat /run/hostapd.pid) $(cat /run/home-dhcp.pid)")

    machine.wait_for_unit("multi-user.target")
    machine.succeed("ip link set wlan1 up")

    with subtest("no known network: the AP comes up and is visible"):
        wait_active("PiFinder-AP", timeout=150)
        machine.wait_until_succeeds("iw dev wlan1 scan | grep -q 'SSID: PiFinderAP'", timeout=60)
        machine.succeed("grep -q 'AP up' /home/pifinder/PiFinder_data/logs/network.log")

    machine.succeed(
        "cat > /etc/home-ap.conf <<'EOF'\n"
        "interface=wlan1\n"
        "driver=nl80211\n"
        "ssid=WimHome\n"
        "ignore_broadcast_ssid=1\n"
        "hw_mode=g\n"
        "channel=6\n"
        "wpa=2\n"
        "wpa_key_mgmt=WPA-PSK\n"
        "rsn_pairwise=CCMP\n"
        "wpa_passphrase=Sterren#2024;x\n"
        "EOF"
    )
    home_up()

    # The keyfiles of the migration, and the Pi OS files in the old ext4.
    machine.succeed(
        "install -m 600 ${pkgs.writeText "WimHome.nmconnection" (keyfile { id = "WimHome"; uuid = "8c1b5f2a-0d7e-4a51-9b3c-1e2f3a4b5c61"; ssidBytes = "87;105;109;72;111;109;101;"; psk = "\"Sterren"; })}"
        " /etc/NetworkManager/system-connections/WimHome.nmconnection"
    )
    machine.succeed(
        "install -m 600 ${pkgs.writeText "Wpa3Only.nmconnection" (keyfile { id = "Wpa3Only"; uuid = "8c1b5f2a-0d7e-4a51-9b3c-1e2f3a4b5c62"; ssidBytes = "87;112;97;51;79;110;108;121;"; psk = "other-pass"; })}"
        " /etc/NetworkManager/system-connections/Wpa3Only.nmconnection"
    )
    machine.succeed(
        "install -m 600 ${pkgs.writeText "Cafe.nmconnection" (keyfile { id = "Café"; uuid = "8c1b5f2a-0d7e-4a51-9b3c-1e2f3a4b5c63"; ssidBytes = "67;97;102;195;169;"; psk = "third-pass"; })}"
        " /etc/NetworkManager/system-connections/Cafe.nmconnection"
    )
    machine.succeed("nmcli connection reload")
    machine.succeed(
        "mkdir -p /tmp/old/etc/wpa_supplicant /tmp/old/etc/hostapd /ext2_saved"
        " && cat > /tmp/old/etc/wpa_supplicant/wpa_supplicant.conf <<'EOF'\n"
        "ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev\n"
        "update_config=1\n"
        "country=be\n"
        "\n"
        "network={\n"
        "\tssid=\"WimHome\"\n"
        "\tpsk=\"Sterren#2024;x\"\n"
        "\tscan_ssid=1\n"
        "\tkey_mgmt=WPA-PSK\n"
        "\tpriority=5\n"
        "}\n"
        "network={\n"
        "\tssid=\"Wpa3Only\"\n"
        "\tpsk=\"other-pass\"\n"
        "\tkey_mgmt=SAE\n"
        "}\n"
        "network={\n"
        "\tssid=436166c3a9\n"
        "\tpsk=\"third-pass\"\n"
        "\tscan_ssid=1\n"
        "}\n"
        "EOF\n"
        "printf 'country_code=US\\nssid=PiFinderAP\\n' > /tmp/old/etc/hostapd/hostapd.conf"
        " && mkfs.ext4 -q -F -d /tmp/old /ext2_saved/image 16M"
    )

    with subtest("NetworkManager does not read the converter's escape of ';'"):
        machine.succeed(
            "install -m 600 ${pkgs.writeText "Escaped.nmconnection" (keyfile { id = "Escaped"; uuid = "8c1b5f2a-0d7e-4a51-9b3c-1e2f3a4b5c64"; ssidBytes = "69;115;99;"; psk = "a\\;b\\\\c"; })}"
            " /etc/NetworkManager/system-connections/Escaped.nmconnection && nmcli connection reload"
        )
        # NetworkManager refuses the escaped value: the network has no password.
        out = machine.succeed("nmcli -s -g 802-11-wireless-security.psk connection show Escaped")
        assert out.strip() == "", out
        machine.succeed("nmcli connection delete Escaped || true")

    with subtest("the converted hidden network does not connect"):
        machine.succeed("nmcli connection down PiFinder-AP")
        machine.sleep(40)
        assert "WimHome" not in active(), active()

    with subtest("the repair completes the networks, and the hidden one connects"):
        out = machine.succeed("pifinder-wifi-repair 2>&1")
        print(out)
        machine.succeed("grep -qx BE /var/lib/pifinder/wifi-country")
        machine.succeed("iw reg get | grep -q 'country BE'")
        assert machine.succeed("nmcli -g 802-11-wireless.hidden connection show WimHome").strip() == "yes"
        assert machine.succeed("nmcli -s -g 802-11-wireless-security.psk connection show WimHome").strip() == "Sterren#2024;x"
        assert machine.succeed("nmcli -g 802-11-wireless-security.pmf connection show WimHome").strip() == "1"
        assert machine.succeed("nmcli -g connection.autoconnect-priority connection show WimHome").strip() == "5"
        assert machine.succeed("nmcli -g 802-11-wireless-security.key-mgmt connection show Wpa3Only").strip() == "sae"
        assert machine.succeed("nmcli -g 802-11-wireless.hidden connection show Café").strip() == "yes"
        machine.succeed("nmcli connection up WimHome")
        wait_active("WimHome")
        machine.succeed("systemctl start pifinder-wifi-fallback")
        assert "PiFinder-AP" not in active(), active()

    with subtest("the country service applies the country at boot"):
        machine.succeed("iw reg set US && systemctl restart pifinder-wifi-country")
        machine.succeed("iw reg get | grep -q 'country BE'")

    with subtest("the home network goes away: the AP comes up"):
        home_down()
        machine.wait_until_fails("nmcli -t -f NAME connection show --active | grep -qx WimHome", timeout=60)
        machine.succeed("systemctl start pifinder-wifi-fallback")
        wait_active("PiFinder-AP", timeout=30)

    with subtest("the home network comes back: the idle AP goes, the client connects"):
        home_up()
        machine.sleep(6)
        machine.succeed("systemctl start pifinder-wifi-fallback")
        wait_active("WimHome", timeout=30)
        assert "PiFinder-AP" not in active(), active()
        machine.succeed("grep -q 'idle AP, trying the client networks' /home/pifinder/PiFinder_data/logs/network.log")
  '';
}
