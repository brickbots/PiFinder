# migration-wifi

Tests the WiFi of a device after the move from Pi OS. The Pi OS 2.6.4
converter writes wrong NetworkManager keyfiles for some networks: it cuts a
password at `#` and escapes `;` and `\` in a way that NetworkManager does not
read. `pifinder-wifi-repair` (`nixos/pkgs/wifi-repair.nix`, which runs
`python/PiFinder/wifi_repair.py`) writes the networks again from the old
`wpa_supplicant.conf`. The repair and the converter of Pi OS 2.6.5 read that
file and make each keyfile with one module, `python/PiFinder/pios_wifi.py`.
The rules for a name and a password are in `python/PiFinder/wifi_spec.py`.
The unit tests are `python/tests/test_pios_wifi.py`, `test_wifi_repair.py`
and `test_wifi_spec.py`. The repair reads the Pi OS file from
the copy that the Pi OS migration keeps in `/var/lib/pifinder/migrated-wifi`
(2.6.5 and later), else from the old ext4 image `/ext2_saved/image`.

The VMs use virtual WiFi radios (mac80211_hwsim). hostapd is the home
network.

| File | Role |
| --- | --- |
| `test.nix` | Check `migration-wifi`: AP fallback, a hidden network with `#` and `;` in its password, the repair, the country, WPA3, a hex SSID, and the AP when the home network goes away and comes back. |
| `random.nix` | Check `migration-wifi-random`: 1000 random networks with all printable ASCII characters and some non-ASCII names go through the real converter and the repair. Each must be exact, and 20 must connect. |
| `sources.nix` | Check `migration-wifi-sources`: the repair with each source of the Pi OS files. The old ext4 image has wrong checksums, as `btrfs-convert` 5.10 can leave it, and the repair reads a repaired copy. Also: no source, a part of the kept files, and the complete kept files. |
| `random_networks.py` | Writes the random networks and compares NetworkManager with the expected result. |
| `converter_2_6_4.py` | A copy of the 2.6.4 converter (`python/PiFinder/nixos_migration_wifi.py` on the brickbots `release` branch). |

    nix build -L .#checks.x86_64-linux.migration-wifi
    nix build -L .#checks.x86_64-linux.migration-wifi-random
    nix build -L .#checks.x86_64-linux.migration-wifi-sources
