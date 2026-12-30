# VM test of pifinder-wifi-repair with random networks.
#
# random_networks.py writes 1000 networks with random names and passwords,
# most with a character that broke the 2.6.4 converter ('#', ';', '\', '"').
# The real 2.6.4 converter (converter_2_6_4.py, a copy of
# python/PiFinder/nixos_migration_wifi.py on brickbots release) makes the
# keyfiles, as on a device. After pifinder-wifi-repair, NetworkManager must
# have each network once, with the exact name, password, key type, hidden
# flag and priority. Then a sample of the networks must connect to hostapd
# (mac80211_hwsim) with the same name and password.
#
#   nix build -L .#checks.x86_64-linux.migration-wifi-random
{ pkgs, lib, ... }:
let
  repair = import ../../pkgs/wifi-repair.nix { inherit pkgs; };
  seed = 20261212;
  count = 1000;
  connects = 20;
in
{
  name = "migration-wifi-random";

  nodes.machine = { ... }: {
    imports = [ ../../networking.nix ];
    boot.kernelModules = [ "mac80211_hwsim" ];
    boot.extraModprobeConfig = "options mac80211_hwsim radios=2";
    networking.networkmanager.unmanaged = [ "interface-name:wlan1" "interface-name:eth*" ];
    virtualisation.vlans = [ ];
    # qemu-vm.nix turns wpa_supplicant off with mkVMOverride (priority 10).
    networking.wireless.enable = lib.mkOverride 9 true;
    virtualisation.memorySize = 2048;
    environment.systemPackages = with pkgs; [ hostapd iw e2fsprogs python3 repair ];
    environment.etc."test/random_networks.py".source = ./random_networks.py;
    environment.etc."test/converter_2_6_4.py".source = ./converter_2_6_4.py;
  };

  testScript = ''
    import base64
    import hashlib
    import json
    import random

    def check(name):
        """Run the check in the VM; return (differences, summary, output)."""
        machine.succeed(
            # The driver shell stops at a failed command: keep its code.
            f"rc=0; python3 /etc/test/random_networks.py check /tmp/gen/expected.json"
            f" > /tmp/{name}.txt 2>&1 || rc=$?; echo $rc > /tmp/{name}.rc",
            timeout=3600,
        )
        out = machine.succeed(f"cat /tmp/{name}.txt")
        rc = int(machine.succeed(f"cat /tmp/{name}.rc").strip())
        lines = out.splitlines()
        return rc, (lines[-1] if lines else "(no output)"), out

    def put(path, text):
        data = base64.b64encode(text.encode()).decode()
        machine.succeed(f"echo {data} | base64 -d > {path}")

    machine.wait_for_unit("multi-user.target")
    machine.wait_until_succeeds("nmcli -t general status")

    with subtest("${toString count} random networks through the 2.6.4 converter"):
        machine.succeed(
            "mkdir -p /tmp/gen /tmp/keys"
            " && python3 /etc/test/random_networks.py gen ${toString seed} ${toString count} /tmp/gen"
            " && python3 /etc/test/converter_2_6_4.py --wpa-conf /tmp/gen/wpa_supplicant.conf --out /tmp/keys"
            " && install -m 600 /tmp/keys/* /etc/NetworkManager/system-connections/"
            " && nmcli connection reload"
        )
        rc, summary, out = check("before")
        print("before the repair:", summary)
        print(out[-3000:])
        assert rc == 1, "the converter got every network right; the test has no faults to find"

    with subtest("after the repair every network is right"):
        machine.succeed(
            "mkdir -p /tmp/old/etc/wpa_supplicant /ext2_saved"
            " && cp /tmp/gen/wpa_supplicant.conf /tmp/old/etc/wpa_supplicant/"
            " && mkfs.ext4 -q -F -d /tmp/old /ext2_saved/image 16M"
        )
        out = machine.succeed("{ time pifinder-wifi-repair; } 2>&1 | tail -n 8", timeout=3600)
        print(out)
        rc, summary, out = check("after")
        print("after the repair:", summary)
        print(out)
        assert rc == 0, "networks differ after the repair"

    expected = json.loads(machine.succeed("cat /tmp/gen/expected.json"))
    sample = random.Random(${toString seed}).sample(
        [e for e in expected if e["keymgmt"] in ("wpa-psk", "")], ${toString connects}
    )
    machine.succeed("ip link set wlan1 up && ip addr replace 192.168.77.1/24 dev wlan1")
    machine.succeed(
        "dnsmasq --port=0 --interface=wlan1 --bind-interfaces"
        " --dhcp-range=192.168.77.10,192.168.77.200,12h"
        " --pid-file=/run/home-dhcp.pid --dhcp-leasefile=/run/home-dhcp.leases"
    )

    for i, net in enumerate(sample):
        with subtest(f"connect {i + 1}/${toString connects}: {net['ssid']!r}"):
            ssid = net["ssid"].encode()
            conf = [
                "interface=wlan1",
                "driver=nl80211",
                "ssid2=" + ssid.hex(),
                "hw_mode=g",
                "channel=6",
            ]
            if net["hidden"]:
                conf.append("ignore_broadcast_ssid=1")
            if net["keymgmt"]:
                psk = net["psk"]
                if len(psk) != 64:
                    psk = hashlib.pbkdf2_hmac("sha1", psk.encode(), ssid, 4096, 32).hex()
                conf += ["wpa=2", "wpa_key_mgmt=WPA-PSK", "rsn_pairwise=CCMP", "wpa_psk=" + psk]
            put("/tmp/ap.conf", "\n".join(conf) + "\n")
            put("/tmp/ssid", net["ssid"])
            machine.succeed("hostapd -B -P /run/hostapd.pid /tmp/ap.conf")
            # The repair names each connection after its SSID.
            uuid = machine.succeed(
                "nmcli -t -f NAME,UUID connection show"
                " | python3 -c 'import sys; s=open(\"/tmp/ssid\").read(); "
                "sys.path.insert(0, \"/etc/test\"); import random_networks as r; "
                "print(next(f[1] for f in map(r.split_terse, sys.stdin.read().splitlines()) if f[0] == s))'"
            ).strip()
            machine.succeed(f"nmcli -w 60 connection up {uuid}")
            machine.succeed(f"nmcli connection down {uuid}")
            machine.succeed("kill $(cat /run/hostapd.pid)")
            machine.wait_until_fails("pgrep -x hostapd")
  '';
}
