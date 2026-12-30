# VM test of the places where pifinder-wifi-repair finds the Pi OS files.
# - /ext2_saved/image has wrong checksums, as btrfs-convert 5.10 can leave
#   it: the first 1 MiB and the 64 KiB at 64 MiB give an I/O error, and the
#   data on the card is correct. The repair reads the files from a repaired
#   copy of the image.
# - No source can be read: the repair does not mark itself as done.
# - Only a part of the files was kept: the repair uses that part.
# - The copy that the migration kept is complete: the repair uses it, not
#   the image, and deletes it.
#
#   nix build -L .#checks.x86_64-linux.migration-wifi-sources
{ pkgs, lib, ... }:
let
  repair = import ../../pkgs/wifi-repair.nix { inherit pkgs; };

  # The keyfile of the 2.6.4 converter for the network "Home" with the
  # password Sterren#2024: the password is cut at the '#'.
  converted = pkgs.writeText "Home.nmconnection" ''
    [connection]
    id=Home
    uuid=8c1b5f2a-0d7e-4a51-9b3c-1e2f3a4b5c71
    type=wifi
    autoconnect=true

    [wifi]
    mode=infrastructure
    ssid=72;111;109;101;

    [wifi-security]
    key-mgmt=wpa-psk
    psk="Sterren

    [ipv4]
    method=auto

    [ipv6]
    method=auto
  '';

  wpaConf = psk: pkgs.writeText "wpa_supplicant.conf" ''
    ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
    update_config=1
    country=be

    network={
    	ssid="Home"
    	psk="${psk}"
    	scan_ssid=1
    }
  '';

  # Puts the bytes of the ext4 image on the card at the place of a range of
  # /ext2_saved/image, without a change of the checksums. The arguments are
  # the first block (4 KiB) of the range in the file and its length. The
  # range can be in more than one extent.
  putRaw = pkgs.writeShellScript "put-raw" ''
    set -euo pipefail
    first=$1 count=$2
    filefrag -v -b4096 /ext2_saved/image \
      | awk '/^ *[0-9]+:/ { gsub(/\.\.|:/, " "); print $2, $4, $6 }' \
      | while read -r lstart pstart len; do
          a=$(( lstart > first ? lstart : first ))
          b=$(( lstart + len < first + count ? lstart + len : first + count ))
          [ "$a" -lt "$b" ] || continue
          phys=$(btrfs-map-logical -l $(( (pstart + a - lstart) * 4096 )) /dev/loop0 \
            | sed -n 's/.* physical \([0-9][0-9]*\) device .*/\1/p' | head -n 1)
          dd if=/tmp/old.img of=/dev/loop0 bs=4096 skip="$a" seek=$((phys / 4096)) \
            count=$((b - a)) conv=notrunc oflag=direct status=none
          echo "blocks $a to $b: on the card at $phys"
        done
  '';
in
{
  name = "migration-wifi-sources";

  nodes.machine = { ... }: {
    imports = [ ../../networking.nix ];
    boot.kernelModules = [ "mac80211_hwsim" ];
    boot.extraModprobeConfig = "options mac80211_hwsim radios=1";
    boot.supportedFilesystems = [ "btrfs" ];
    virtualisation.vlans = [ ];
    virtualisation.diskSize = 2048;
    # The NetworkManager module turns this on (wpa_supplicant over D-Bus);
    # qemu-vm.nix turns it off with mkVMOverride (priority 10).
    networking.wireless.enable = lib.mkOverride 9 true;
    environment.systemPackages = with pkgs; [ btrfs-progs e2fsprogs iw repair ];
    users.users.pifinder = {
      isNormalUser = true;
      group = "users";
    };
  };

  testScript = ''
    LOG = "/home/pifinder/PiFinder_data/logs/network.log"

    def psk():
        return machine.succeed("nmcli -s -g 802-11-wireless-security.psk connection show Home").strip()

    def converted_network():
        machine.succeed(
            "rm -f /etc/NetworkManager/system-connections/*.nmconnection"
            " && install -m 600 ${converted} /etc/NetworkManager/system-connections/Home.nmconnection"
            " && nmcli connection reload"
        )
        assert psk() == '"Sterren', psk()

    machine.wait_for_unit("NetworkManager.service")

    # The old ext4 with the Pi OS files, 96 MiB.
    machine.succeed(
        "mkdir -p /tmp/old/etc/wpa_supplicant /tmp/old/etc/hostapd"
        " && cp ${wpaConf "Sterren#2024"} /tmp/old/etc/wpa_supplicant/wpa_supplicant.conf"
        " && printf 'country_code=US\\nssid=PiFinderAP\\n' > /tmp/old/etc/hostapd/hostapd.conf"
        " && head -c 70M /dev/urandom > /tmp/old/data"
        " && mkfs.ext4 -q -F -d /tmp/old /tmp/old.img 96M"
    )
    # The card: a btrfs with the image. The two ranges are written as empty
    # blocks, so their checksums are those of empty blocks. Then the real
    # bytes go to the card below the file system.
    machine.succeed(
        "truncate -s 1G /tmp/card.img && mkfs.btrfs -q /tmp/card.img"
        " && mkdir /ext2_saved && mount -o loop /tmp/card.img /ext2_saved"
        " && cp /tmp/old.img /ext2_saved/image"
        " && dd if=/dev/zero of=/ext2_saved/image bs=4096 count=256 conv=notrunc status=none"
        " && dd if=/dev/zero of=/ext2_saved/image bs=4096 seek=16384 count=16 conv=notrunc status=none"
        " && sync /ext2_saved/image && btrfs filesystem sync /ext2_saved"
    )
    print(machine.succeed("${putRaw} 0 256 && ${putRaw} 16384 16"))
    machine.succeed("sync && echo 3 > /proc/sys/vm/drop_caches && chattr +i /ext2_saved/image")

    with subtest("the image has wrong checksums: the repair reads a repaired copy"):
        machine.fail("dd if=/ext2_saved/image of=/dev/null bs=1M count=1 status=none")
        converted_network()
        out = machine.succeed("pifinder-wifi-repair 2>&1")
        print(out)
        assert "a repaired copy of /ext2_saved/image" in out, out
        assert psk() == "Sterren#2024", psk()
        assert machine.succeed("nmcli -g 802-11-wireless.hidden connection show Home").strip() == "yes"
        machine.succeed("grep -qx BE /var/lib/pifinder/wifi-country")
        machine.succeed("test -e /var/lib/pifinder/wifi-repaired")
        machine.succeed("test ! -e /ext2_saved/image.repaired")
        machine.wait_until_succeeds("! losetup -a | grep -q /ext2_saved/image", timeout=30)
        machine.succeed(f"grep -q 'wifi-repair: Pi OS WiFi files: a repaired copy' {LOG}")

    with subtest("no source can be read: the repair is not marked as done"):
        machine.succeed(
            "rm /var/lib/pifinder/wifi-repaired /var/lib/pifinder/wifi-country"
            " && chattr -i /ext2_saved/image && rm /ext2_saved/image"
            " && head -c 16M /dev/urandom > /ext2_saved/image"
        )
        converted_network()
        out = machine.succeed("pifinder-wifi-repair 2>&1")
        print(out)
        assert "cannot read the Pi OS files" in out, out
        assert psk() == '"Sterren', psk()
        machine.succeed("test ! -e /var/lib/pifinder/wifi-repaired")
        machine.succeed("test ! -e /ext2_saved/image.repaired")

    with subtest("only a part of the files was kept: the repair uses it"):
        machine.succeed(
            "install -d -m 700 /var/lib/pifinder/migrated-wifi"
            " && printf 'country_code=NL\\n' > /var/lib/pifinder/migrated-wifi/hostapd.conf"
        )
        out = machine.succeed("pifinder-wifi-repair 2>&1")
        print(out)
        assert "the incomplete copy" in out, out
        machine.succeed("grep -qx NL /var/lib/pifinder/wifi-country")
        assert psk() == '"Sterren', psk()
        machine.succeed("test -e /var/lib/pifinder/wifi-repaired")
        machine.succeed("test ! -e /var/lib/pifinder/migrated-wifi")

    with subtest("the kept copy is complete: the repair uses it, not the image"):
        machine.succeed(
            "rm /var/lib/pifinder/wifi-repaired"
            " && install -d -m 700 /var/lib/pifinder/migrated-wifi"
            " && install -m 600 ${wpaConf "kept#pass;1"} /var/lib/pifinder/migrated-wifi/wpa_supplicant.conf"
            " && touch /var/lib/pifinder/migrated-wifi/complete"
            " && rm /ext2_saved/image && cp /tmp/old.img /ext2_saved/image"
        )
        converted_network()
        out = machine.succeed("pifinder-wifi-repair 2>&1")
        print(out)
        assert "the copy that the migration kept" in out, out
        assert psk() == "kept#pass;1", psk()
        machine.succeed("grep -qx BE /var/lib/pifinder/wifi-country")
        machine.succeed("test -e /var/lib/pifinder/wifi-repaired")
        machine.succeed("test ! -e /var/lib/pifinder/migrated-wifi")

    with subtest("no kept copy: the repair reads a good image"):
        machine.succeed("rm /var/lib/pifinder/wifi-repaired")
        converted_network()
        out = machine.succeed("pifinder-wifi-repair 2>&1")
        print(out)
        assert "Pi OS WiFi files: /ext2_saved/image" in out, out
        assert psk() == "Sterren#2024", psk()
        machine.succeed("test ! -e /ext2_saved/image.repaired")
  '';
}
