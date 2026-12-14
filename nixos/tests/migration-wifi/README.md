# migration-wifi

Tests the WiFi of a device after the move from Pi OS. The Pi OS 2.6.4
converter writes wrong NetworkManager keyfiles for some networks: it cuts a
password at `#` and escapes `;` and `\` in a way that NetworkManager does not
read. `pifinder-wifi-repair` (`nixos/pkgs/wifi-repair.nix`) writes the
networks again from the old `wpa_supplicant.conf`.

The VMs use virtual WiFi radios (mac80211_hwsim). hostapd is the home
network.

| File | Role |
| --- | --- |
| `test.nix` | Check `migration-wifi`: AP fallback, a hidden network with `#` and `;` in its password, the repair, the country, WPA3, a hex SSID, and the AP when the home network goes away and comes back. |
| `random.nix` | Check `migration-wifi-random`: 1000 random networks with all printable ASCII characters and some non-ASCII names go through the real converter and the repair. Each must be exact, and 20 must connect. |
| `random_networks.py` | Writes the random networks and compares NetworkManager with the expected result. |
| `converter_2_6_4.py` | A copy of the 2.6.4 converter (`python/PiFinder/nixos_migration_wifi.py` on the brickbots `release` branch). |

    nix build -L .#checks.x86_64-linux.migration-wifi
    nix build -L .#checks.x86_64-linux.migration-wifi-random
